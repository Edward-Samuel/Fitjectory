import http.client
import ipaddress
import json
import logging
import re
import socket
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

import requests
from django.conf import settings
from django.core.cache import cache as response_cache

from tracker.jobs import field, usable
from tracker.models import JobSearchCache

logger = logging.getLogger(__name__)

MAX_PAGE = 2 * 1024 * 1024


class JobURLUnavailable(ValueError):
    pass


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self.script = None
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("type") == "application/ld+json":
            self.script = []
        if tag in {"p", "br", "li", "div", "section", "h2", "h3", "h4"}:
            self.text.append("\n")

    def handle_data(self, data):
        if self.script is not None:
            self.script.append(data)
        self.text.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.script is not None:
            self.scripts.append("".join(self.script))
            self.script = None


def postings(value):
    pending = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            if node.get("@type") == "JobPosting" or (
                isinstance(node.get("@type"), list) and "JobPosting" in node["@type"]
            ):
                yield node
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)


def text_field(value, size):
    return value.strip()[:size].strip() if isinstance(value, str) else ""


def extract_posting(html):
    parser = PageParser()
    parser.feed(html)
    for script in parser.scripts:
        try:
            data = json.loads(script)
        except (ValueError, RecursionError):
            continue
        for posting in postings(data):
            description = PageParser()
            description.feed(text_field(posting.get("description"), MAX_PAGE))
            text = text_field("".join(description.text), 30000)
            if len(text) >= 40:
                company = posting.get("hiringOrganization")
                return {
                    "title": text_field(posting.get("title"), 200),
                    "company": text_field(company.get("name"), 200) if isinstance(company, dict) else "",
                    "description": text,
                }
    raise JobURLUnavailable


def read_public_page(url):
    for _ in range(4):
        parsed = urlsplit(url)
        host = parsed.hostname
        if parsed.scheme not in {"http", "https"} or not host or parsed.username is not None:
            raise JobURLUnavailable
        port = 443 if parsed.scheme == "https" else 80
        if parsed.port not in {None, port}:
            raise JobURLUnavailable
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ips = [ipaddress.ip_address(item[4][0]) for item in addresses]
        if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
            raise JobURLUnavailable
        connection_class = (http.client.HTTPSConnection if port == 443
                            else http.client.HTTPConnection)
        connection = connection_class(host, port, timeout=4)
        # Pin the socket to a checked address while retaining the hostname for TLS.
        connection._create_connection = lambda address, timeout, source: socket.create_connection(
            (str(ips[0]), address[1]), timeout, source,
        )
        try:
            path = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
            if parsed.query:
                path += "?" + quote(parsed.query, safe="/?%:@!$&'()*+,;=-._~")
            connection.request("GET", path, headers={
                "User-Agent": "Fitjectory/1.0", "Accept": "text/html, application/xhtml+xml",
            })
            response = connection.getresponse()
            if response.status in {301, 302, 303, 307, 308} and response.getheader("Location"):
                url = urljoin(url, response.getheader("Location"))
                continue
            if response.status != 200 or response.headers.get_content_type() not in {
                "text/html", "application/xhtml+xml",
            }:
                raise JobURLUnavailable
            content = response.read(MAX_PAGE + 1)
            if len(content) > MAX_PAGE:
                raise JobURLUnavailable
            return content.decode("utf-8", errors="replace")
        finally:
            connection.close()
    raise JobURLUnavailable


def linkedin_job_id(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        match = re.fullmatch(r"/jobs/view/(?:[^/]+-)?([0-9]+)/?", parsed.path)
        if match:
            return match[1]
    return None


def lookup_linkedin_job(job_id):
    cache_key = f"linkedin-job-detail:{job_id}"
    result = response_cache.get(cache_key)
    if result is not None:
        return result or None
    try:
        response = requests.get(
            "https://api.openwebninja.com/realtime-linkedin-data/job-details",
            params={"job_id": job_id},
            headers={"x-api-key": settings.JSEARCH_API_KEY},
            timeout=(3, 8), allow_redirects=False,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as error:
        status = getattr(getattr(error, "response", None), "status_code", None)
        logger.warning("LinkedIn job lookup failed (%s, status=%s, job_id=%s)",
                       type(error).__name__, status, job_id)
        raise JobURLUnavailable(
            "LinkedIn job lookup is temporarily unavailable. Paste the description below."
        ) from error
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise JobURLUnavailable("LinkedIn job lookup returned an unreadable response. Paste the description below.")
    for row in rows:
        if not isinstance(row, dict) or str(row.get("job_uid")) != job_id:
            continue
        description = field(row, "job_description", 30000)
        if len(description) >= 40:
            result = {
                "title": field(row, "job_title"), "company": field(row, "employer_name"),
                "description": description,
            }
            response_cache.set(cache_key, result, timeout=3600)
            return result
    response_cache.set(cache_key, {}, timeout=300)
    return None


def job_from_url(url):
    linkedin_id = linkedin_job_id(url)
    # Prefer listings already available through the licensed search feed.
    for cache in JobSearchCache.objects.exclude(fetched_at=None):
        if usable(cache):
            for job in cache.jobs:
                if len(job["description"]) < 40:
                    continue
                candidates = [job["url"], *job.get("alternate_urls", [])]
                if any(candidate == url or (
                    linkedin_id and linkedin_job_id(candidate) == linkedin_id
                ) for candidate in candidates):
                    return job, job["key"]
    if linkedin_id and settings.JSEARCH_API_KEY:
        listing = lookup_linkedin_job(linkedin_id)
        if listing:
            return listing, ""
        raise JobURLUnavailable("The provider returned no description for this LinkedIn job. Paste it below.")
    if linkedin_id:
        raise JobURLUnavailable(
            "Direct LinkedIn job lookup is disabled. Paste the job description below to compare it."
        )
    host = urlsplit(url).hostname or ""
    if any(host == domain or host.endswith("." + domain) for domain in ("linkedin.com", "indeed.com")):
        raise JobURLUnavailable(
            "This job is unavailable in the search cache. Paste its description below to compare it."
        )
    try:
        return extract_posting(read_public_page(url)), ""
    except (OSError, http.client.HTTPException, ValueError) as error:
        logger.warning("Public job URL fetch failed (%s)", type(error).__name__)
        raise JobURLUnavailable from error
