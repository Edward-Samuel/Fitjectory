"""Free public job search APIs and direct employer ATS feed adapters."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
import logging
import re
from urllib.parse import urlsplit

import requests
from django.conf import settings
from django.core.cache import cache as django_cache

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT = (4, 10)
USER_AGENT = "Fitjectory/1.0"

EMPLOYMENT_MAP = {
    "FULLTIME": ("full", "full-time", "full time", "full_time", "permanent"),
    "CONTRACTOR": ("contract", "contractor", "freelance"),
    "PARTTIME": ("part", "part-time", "part time", "part_time"),
    "INTERN": ("intern", "internship"),
}

MARKET_HINTS = {
    "India": ("india", "bengaluru", "bangalore", "hyderabad", "pune", "mumbai", "delhi", "ncr", "chennai", "coimbatore", "noida", "gurgaon", "gurugram"),
    "Dubai": ("dubai", "uae", "united arab emirates", "abu dhabi"),
    "Singapore": ("singapore",),
    "United States": ("united states", "usa", "u.s.", "us", "san francisco", "new york", "seattle", "austin", "boston", "california", "remote - us", "us remote"),
    "United Kingdom": ("united kingdom", "uk", "u.k.", "london", "manchester", "edinburgh"),
    "Canada": ("canada", "toronto", "vancouver", "montreal", "ottawa"),
    "Germany": ("germany", "deutschland", "berlin", "munich", "münchen", "hamburg", "frankfurt"),
    "Australia": ("australia", "sydney", "melbourne", "brisbane"),
    "Remote": ("remote", "anywhere", "worldwide", "distributed"),
}

ROLE_STOPWORDS = {
    "engineer", "developer", "and", "or", "the", "a", "an", "in", "for", "of",
    "senior", "junior", "mid", "level", "intern", "lead", "staff", "principal",
    "software", "development",
}


class _HTMLTextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self._parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"p", "br", "li", "div", "section", "h1", "h2", "h3", "h4"}:
            self._parts.append("\n")

    def handle_data(self, data):
        self._parts.append(data)

    def get_text(self):
        raw = unescape("".join(self._parts))
        lines = [line.strip() for line in raw.splitlines()]
        cleaned = "\n".join(line for line in lines if line)
        return re.sub(r"\n{3,}", "\n\n", cleaned).strip()[:6000]


def clean_html(value):
    if not isinstance(value, str) or not value.strip():
        return ""
    if "<" not in value and ">" not in value:
        return unescape(value).replace("\r\n", "\n").replace("\r", "\n").strip()[:30000]
    parser = _HTMLTextExtractor()
    parser.feed(value)
    parser.close()
    return parser.get_text()


def safe_url(value):
    if not isinstance(value, str):
        return ""
    url = value.strip()[:2000]
    try:
        parsed = urlsplit(url)
        if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username:
            return url
    except ValueError:
        pass
    return ""


def _text(value, limit=200):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _make_key(source, raw_id, url, title, company):
    seed = f"{source}:{raw_id or url or f'{company}|{title}'}"
    return sha256(seed.encode()).hexdigest()


def _format_salary_range(low, high, currency="", period=""):
    def fmt(val):
        try:
            num = float(val)
        except (TypeError, ValueError):
            return ""
        if num <= 0:
            return ""
        return f"{int(num):,}" if num.is_integer() else f"{num:,.2f}".rstrip("0").rstrip(".")

    low_s, high_s = fmt(low), fmt(high)
    if not low_s and not high_s:
        return ""
    span = f"{low_s}–{high_s}" if low_s and high_s and low_s != high_s else (low_s or high_s)
    prefix = f"{currency.upper()} " if currency else ""
    suffix = f" / {period.lower()}" if period else ""
    return f"{prefix}{span}{suffix}"[:80]


def _normalize_job(
    *,
    source,
    raw_id="",
    title="",
    company="",
    location="",
    description="",
    url="",
    employment_type="",
    is_remote=False,
    salary="",
    experience="",
    visa_sponsorship="",
):
    clean_title = _text(title, 200)
    if not clean_title:
        return None
    clean_company = _text(company, 200)
    clean_url = safe_url(url)
    item = {
        "key": _make_key(source, raw_id, clean_url, clean_title, clean_company),
        "title": clean_title,
        "company": clean_company,
        "location": _text(location, 200),
        "description": clean_html(description),
        "url": clean_url,
        "alternate_urls": [],
        "publisher": source,
        "employment_type": _text(employment_type, 40),
        "is_remote": bool(is_remote),
        "salary": _text(salary, 80),
        "experience": _text(experience, 80),
    }
    if visa_sponsorship:
        item["visa_sponsorship"] = visa_sponsorship
    return item


def _cached_get(cache_key, ttl_seconds, url, *, params=None):
    cached = django_cache.get(cache_key)
    if cached is not None:
        return cached
    resp = requests.get(
        url,
        params=params,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=REQUEST_TIMEOUT,
        allow_redirects=False,
    )
    resp.raise_for_status()
    data = resp.json()
    raw_len = len(getattr(resp, "content", b"") or b"")
    if raw_len <= 1_500_000:
        django_cache.set(cache_key, data, timeout=ttl_seconds)
    return data


def _has_word(text, term):
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", text))


def _role_keywords(role_query):
    tokens = re.findall(r"[a-z0-9+#]+", (role_query or "").lower())
    specific = [t for t in tokens if t not in ROLE_STOPWORDS and len(t) > 1]
    base = specific or [t for t in tokens if len(t) > 1]
    expanded = list(base)
    if "ai" in base or "ml" in base or "aiml" in base:
        expanded.extend([
            "artificial intelligence", "machine learning", "genai", "gen ai",
            "llm", "deep learning", "nlp", "computer vision", "data scientist",
        ])
    return list(dict.fromkeys(expanded))


def _matches_filters(job, role_keywords, market_query, employment_type, role_query=""):
    title = (job.get("title") or "").lower()
    if role_keywords and not any(_has_word(title, kw) for kw in role_keywords):
        return False

    rq = (role_query or "").lower()
    if (_has_word(rq, "engineer") or _has_word(rq, "developer")) and not _has_word(rq, "manager"):
        if any(_has_word(title, bad) for bad in (
            "product manager", "project manager", "program manager",
            "hr", "human resources", "recruiter", "talent acquisition",
            "account executive", "sales", "marketing",
        )):
            return False

    if _has_word(rq, "junior") or _has_word(rq, "entry"):
        if any(_has_word(title, senior) for senior in (
            "senior", "sr", "staff", "principal", "lead", "head",
            "director", "vp", "manager", "architect", "ii", "iii", "iv",
        )):
            return False
    elif _has_word(rq, "intern"):
        if not any(_has_word(title, kw) for kw in ("intern", "internship", "graduate", "early career")):
            return False
    elif _has_word(rq, "senior"):
        if any(_has_word(title, kw) for kw in ("intern", "internship", "junior", "entry level")):
            return False

    if employment_type:
        emp_text = job.get("employment_type", "").lower()
        hints = EMPLOYMENT_MAP.get(employment_type.upper(), ())
        if emp_text and hints and not any(h in emp_text for h in hints):
            return False

    market_lower = (market_query or "").strip().lower()
    if not market_lower:
        return True
    if market_lower == "remote":
        return bool(job.get("is_remote")) or "remote" in job.get("location", "").lower()

    loc_text = f"{job.get('location', '')} {job.get('title', '')}".lower()
    hints = MARKET_HINTS.get(market_query) or (market_lower,)
    if any(h in loc_text for h in hints):
        return True
    if job.get("is_remote") and any(w in loc_text for w in ("anywhere", "worldwide", "global")):
        return True
    return False


def _fetch_jobs_every_hour(role_query, market_query):
    feed = "remote" if (market_query or "").strip().lower() == "remote" else "latest"
    data = _cached_get(
        f"free-feed:jeh:{feed}",
        3600,
        f"https://jobseveryhour.com/api/v1/{feed}.json",
    )
    rows = data.get("jobs", data) if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    items = []
    for row in rows[:150]:
        if not isinstance(row, dict):
            continue
        loc = row.get("location") or row.get("country") or ""
        item = _normalize_job(
            source="Jobs Every Hour",
            raw_id=str(row.get("id") or row.get("slug") or ""),
            title=row.get("title") or row.get("position") or "",
            company=row.get("company") or row.get("company_name") or "",
            location=loc,
            description=row.get("description") or row.get("summary") or "",
            url=row.get("url") or row.get("apply_url") or row.get("job_url") or "",
            employment_type=row.get("employment_type") or row.get("job_type") or "",
            is_remote=bool(row.get("remote") or row.get("is_remote") or "remote" in str(loc).lower()),
            salary=row.get("salary") or "",
        )
        if item:
            items.append(item)
    return items


def _fetch_jobicy(role_query, market_query):
    keywords = _role_keywords(role_query)
    tag = keywords[0] if keywords else "python"
    data = _cached_get(
        f"free-feed:jobicy:{tag}",
        1800,
        "https://jobicy.com/api/jobs",
        params={"count": 50, "tag": tag},
    )
    rows = data.get("jobs", []) if isinstance(data, dict) else []
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        job_type = row.get("jobType")
        if isinstance(job_type, list):
            job_type = ", ".join(str(x) for x in job_type if x)
        salary = _format_salary_range(
            row.get("annualSalaryMin") or row.get("salaryMin"),
            row.get("annualSalaryMax") or row.get("salaryMax"),
            row.get("salaryCurrency") or "USD",
            "year",
        )
        item = _normalize_job(
            source="Jobicy",
            raw_id=str(row.get("id") or ""),
            title=row.get("jobTitle") or "",
            company=row.get("companyName") or "",
            location=row.get("jobGeo") or "Remote",
            description=row.get("jobDescription") or row.get("jobExcerpt") or "",
            url=row.get("url") or "",
            employment_type=str(job_type or ""),
            is_remote=True,
            salary=salary,
            experience=row.get("jobLevel") or "",
        )
        if item:
            items.append(item)
    return items


def _fetch_himalayas(role_query, market_query):
    data = _cached_get(
        "free-feed:himalayas:latest",
        7200,
        "https://himalayas.app/jobs/api",
        params={"limit": 50},
    )
    rows = data.get("jobs", []) if isinstance(data, dict) else []
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        restrictions = row.get("locationRestrictions") or []
        loc = ", ".join(str(r) for r in restrictions if r) if isinstance(restrictions, list) else str(restrictions)
        salary = _format_salary_range(
            row.get("minSalary"), row.get("maxSalary"), row.get("currency") or "USD", "year",
        )
        item = _normalize_job(
            source="Himalayas",
            raw_id=str(row.get("guid") or row.get("id") or ""),
            title=row.get("title") or "",
            company=row.get("companyName") or "",
            location=loc or "Remote",
            description=row.get("description") or row.get("excerpt") or "",
            url=row.get("applicationLink") or row.get("guid") or "",
            employment_type=row.get("employmentType") or "",
            is_remote=True,
            salary=salary,
            experience=", ".join(row.get("seniority", [])) if isinstance(row.get("seniority"), list) else "",
        )
        if item:
            items.append(item)
    return items


def _fetch_remote_ok(role_query, market_query):
    data = _cached_get("free-feed:remoteok", 3600, "https://remoteok.com/api")
    if not isinstance(data, list):
        return []
    items = []
    for row in data[1:120]:
        if not isinstance(row, dict) or not row.get("position"):
            continue
        salary = _format_salary_range(row.get("salary_min"), row.get("salary_max"), "USD", "year")
        item = _normalize_job(
            source="Remote OK",
            raw_id=str(row.get("id") or row.get("slug") or ""),
            title=row.get("position") or "",
            company=row.get("company") or "",
            location=row.get("location") or "Remote",
            description=row.get("description") or "",
            url=row.get("apply_url") or row.get("url") or "",
            is_remote=True,
            salary=salary,
        )
        if item:
            items.append(item)
    return items


def _fetch_youth4work(role_query, market_query):
    city = ""
    if market_query and market_query.lower() != "india":
        city = market_query
    body = {"query": role_query or "Python", "page": 1}
    if city:
        body["city"] = city
    cache_key = f"free-feed:y4w:{sha256(f'{role_query}|{city}'.encode()).hexdigest()[:16]}"
    cached = django_cache.get(cache_key)
    if cached is None:
        resp = requests.post(
            "https://mcp.youth4work.com/api/v1/public/tools/search_jobs",
            json=body,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=REQUEST_TIMEOUT,
            allow_redirects=False,
        )
        resp.raise_for_status()
        cached = resp.json()
        django_cache.set(cache_key, cached, timeout=1800)

    rows = []
    if isinstance(cached, dict):
        rows = cached.get("jobs") or cached.get("results") or cached.get("data") or []
    elif isinstance(cached, list):
        rows = cached
    items = []
    for row in rows[:30]:
        if not isinstance(row, dict):
            continue
        item = _normalize_job(
            source="Youth4work",
            raw_id=str(row.get("id") or row.get("job_id") or ""),
            title=row.get("title") or row.get("job_title") or "",
            company=row.get("company") or row.get("company_name") or "",
            location=row.get("location") or row.get("city") or "India",
            description=row.get("description") or row.get("summary") or "",
            url=row.get("url") or row.get("apply_url") or "",
            employment_type=row.get("type") or row.get("employment_type") or "",
            is_remote="remote" in str(row.get("type") or row.get("location") or "").lower(),
            salary=row.get("salary") or "",
            experience=row.get("experience") or "",
        )
        if item:
            items.append(item)
    return items


def _fetch_arbeitnow(role_query, market_query):
    data = _cached_get(
        "free-feed:arbeitnow:p1",
        3600,
        "https://www.arbeitnow.com/api/job-board-api",
    )
    rows = data.get("data", []) if isinstance(data, dict) else []
    items = []
    for row in rows[:100]:
        if not isinstance(row, dict):
            continue
        job_types = row.get("job_types")
        emp_type = ", ".join(str(x) for x in job_types if x) if isinstance(job_types, list) else ""
        item = _normalize_job(
            source="Arbeitnow",
            raw_id=str(row.get("slug") or ""),
            title=row.get("title") or "",
            company=row.get("company_name") or "",
            location=row.get("location") or "",
            description=row.get("description") or "",
            url=row.get("url") or "",
            employment_type=emp_type,
            is_remote=bool(row.get("remote")),
            visa_sponsorship="Visa sponsorship" if row.get("visa_sponsorship") else "",
        )
        if item:
            items.append(item)
    return items


def _fetch_greenhouse_board(board_token):
    data = _cached_get(
        f"free-feed:gh:{board_token}",
        3600,
        f"https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs",
        params={"content": "true"},
    )
    rows = data.get("jobs", []) if isinstance(data, dict) else []
    items = []
    company_name = board_token.replace("-", " ").title()
    for row in rows[:80]:
        if not isinstance(row, dict):
            continue
        loc = row.get("location")
        loc_name = loc.get("name", "") if isinstance(loc, dict) else str(loc or "")
        item = _normalize_job(
            source="Greenhouse",
            raw_id=f"{board_token}:{row.get('id', '')}",
            title=row.get("title") or "",
            company=company_name,
            location=loc_name,
            description=row.get("content") or "",
            url=row.get("absolute_url") or "",
            is_remote="remote" in loc_name.lower(),
        )
        if item:
            items.append(item)
    return items


def _fetch_lever_site(site):
    data = _cached_get(
        f"free-feed:lever:{site}",
        3600,
        f"https://api.lever.co/v0/postings/{site}",
        params={"mode": "json"},
    )
    if not isinstance(data, list):
        return []
    items = []
    company_name = site.replace("-", " ").title()
    for row in data[:80]:
        if not isinstance(row, dict):
            continue
        cats = row.get("categories") if isinstance(row.get("categories"), dict) else {}
        loc_name = cats.get("location") or ""
        emp_type = cats.get("commitment") or ""
        desc = row.get("descriptionPlain") or row.get("description") or ""
        lists = row.get("lists")
        if isinstance(lists, list):
            extra = "\n".join(
                f"{sec.get('text', '')}\n{sec.get('content', '')}"
                for sec in lists if isinstance(sec, dict)
            )
            desc = f"{desc}\n{extra}".strip()
        item = _normalize_job(
            source="Lever",
            raw_id=f"{site}:{row.get('id', '')}",
            title=row.get("text") or "",
            company=company_name,
            location=loc_name,
            description=desc,
            url=row.get("hostedUrl") or row.get("applyUrl") or "",
            employment_type=emp_type,
            is_remote="remote" in f"{loc_name} {row.get('workplaceType', '')}".lower(),
        )
        if item:
            items.append(item)
    return items


def _fetch_ashby_board(board_name):
    data = _cached_get(
        f"free-feed:ashby:{board_name}",
        3600,
        f"https://api.ashbyhq.com/posting-api/job-board/{board_name}",
        params={"includeCompensation": "true"},
    )
    rows = data.get("jobs", []) if isinstance(data, dict) else []
    items = []
    company_name = board_name.replace("-", " ").title()
    for row in rows[:80]:
        if not isinstance(row, dict):
            continue
        loc_name = row.get("location") or ""
        comp = row.get("compensation")
        salary = ""
        if isinstance(comp, dict):
            salary = _text(comp.get("compensationTierSummary") or "", 80)
        item = _normalize_job(
            source="Ashby",
            raw_id=f"{board_name}:{row.get('id', '')}",
            title=row.get("title") or "",
            company=company_name,
            location=loc_name,
            description=row.get("descriptionPlain") or row.get("descriptionHtml") or "",
            url=row.get("jobUrl") or row.get("applyUrl") or "",
            employment_type=row.get("employmentType") or "",
            is_remote=bool(row.get("isRemote")) or "remote" in loc_name.lower(),
            salary=salary,
        )
        if item:
            items.append(item)
    return items


def _fetch_dev_global_jobs(role_query, market_query):
    country_map = {
        "india": "in",
        "dubai": "ae",
        "singapore": "sg",
        "united states": "us",
        "united kingdom": "gb",
        "canada": "ca",
        "germany": "de",
        "australia": "au",
    }
    market_lower = (market_query or "").strip().lower()
    keywords = _role_keywords(role_query)
    params = {"limit": 100}
    if keywords:
        params["search"] = " ".join(keywords[:3])
    if market_lower == "remote":
        params["category"] = "remote"
    elif code := country_map.get(market_lower):
        params["country"] = code
    elif market_lower:
        params["city"] = market_query

    cache_sig = sha256(f"{market_lower}|{params.get('search', '')}".encode()).hexdigest()[:16]
    data = _cached_get(f"free-feed:dgj:{cache_sig}", 1800, "https://devglobaljobs.com/api/v1/jobs", params=params)
    rows = (
        data.get("jobs") or data.get("data") or []
        if isinstance(data, dict)
        else (data if isinstance(data, list) else [])
    )
    items = []
    for row in rows[:100]:
        if not isinstance(row, dict):
            continue
        loc = row.get("location") or ", ".join(
            part for part in (row.get("city"), row.get("country")) if isinstance(part, str) and part.strip()
        )
        company = row.get("company")
        if isinstance(company, dict):
            company = company.get("name") or ""
        item = _normalize_job(
            source="Dev Global Jobs",
            raw_id=str(row.get("id") or row.get("_id") or row.get("slug") or ""),
            title=row.get("title") or "",
            company=company or row.get("company_name") or row.get("employer") or "",
            location=loc or "",
            description=row.get("description") or row.get("summary") or "",
            url=row.get("url") or row.get("apply_url") or row.get("job_url") or "",
            employment_type=row.get("employment_type") or row.get("job_type") or "",
            is_remote=bool(row.get("remote") or row.get("is_remote") or "remote" in str(loc).lower()),
            salary=row.get("salary") or _format_salary_range(
                row.get("salary_min"), row.get("salary_max"), row.get("currency") or "",
            ),
        )
        if item:
            items.append(item)
    return items


def _fetch_remotive(role_query, market_query):
    keywords = _role_keywords(role_query)
    search_term = keywords[0] if keywords else ""
    params = {"limit": 100}
    if search_term:
        params["search"] = search_term
    data = _cached_get(
        f"free-feed:remotive:{search_term}",
        3600,
        "https://remotive.com/api/remote-jobs",
        params=params,
    )
    rows = data.get("jobs", []) if isinstance(data, dict) else []
    items = []
    for row in rows[:100]:
        if not isinstance(row, dict):
            continue
        loc = row.get("candidate_required_location") or "Remote"
        item = _normalize_job(
            source="Remotive",
            raw_id=str(row.get("id") or ""),
            title=row.get("title") or "",
            company=row.get("company_name") or "",
            location=loc,
            description=row.get("description") or "",
            url=row.get("url") or "",
            employment_type=row.get("job_type") or "",
            is_remote=True,
            salary=row.get("salary") or "",
        )
        if item:
            items.append(item)
    return items


def _fetch_recruitee_company(company):
    data = _cached_get(
        f"free-feed:recruitee:{company}",
        3600,
        f"https://{company}.recruitee.com/api/offers",
    )
    rows = data.get("offers", []) if isinstance(data, dict) else []
    items = []
    company_name = company.replace("-", " ").title()
    for row in rows[:80]:
        if not isinstance(row, dict):
            continue
        loc = row.get("location") or ", ".join(
            p for p in (row.get("city"), row.get("country")) if isinstance(p, str) and p.strip()
        )
        item = _normalize_job(
            source="Recruitee",
            raw_id=f"{company}:{row.get('id', '')}",
            title=row.get("title") or "",
            company=company_name,
            location=loc or "",
            description=row.get("description") or row.get("requirements") or "",
            url=row.get("careers_url") or row.get("url") or "",
            employment_type=row.get("employment_type_code") or "",
            is_remote=bool(row.get("remote")) or "remote" in str(loc).lower(),
        )
        if item:
            items.append(item)
    return items


def _fetch_smartrecruiters_company(company):
    data = _cached_get(
        f"free-feed:sr:{company}",
        3600,
        f"https://api.smartrecruiters.com/v1/companies/{company}/postings",
        params={"limit": 80},
    )
    rows = data.get("content", []) if isinstance(data, dict) else []
    items = []
    company_name = company.replace("-", " ").title()
    for row in rows[:80]:
        if not isinstance(row, dict):
            continue
        loc_obj = row.get("location") if isinstance(row.get("location"), dict) else {}
        loc = ", ".join(
            p for p in (loc_obj.get("city"), loc_obj.get("country")) if isinstance(p, str) and p.strip()
        )
        emp = row.get("typeOfEmployment") if isinstance(row.get("typeOfEmployment"), dict) else {}
        pid = str(row.get("id") or "")
        item = _normalize_job(
            source="SmartRecruiters",
            raw_id=f"{company}:{pid}",
            title=row.get("name") or "",
            company=(row.get("company") or {}).get("name") if isinstance(row.get("company"), dict) else company_name,
            location=loc,
            description="",
            url=f"https://jobs.smartrecruiters.com/{company}/{pid}" if pid else "",
            employment_type=emp.get("label") or "",
            is_remote=bool(loc_obj.get("remote")) or "remote" in loc.lower(),
        )
        if item:
            items.append(item)
    return items


def _fetch_workable_company(company):
    data = _cached_get(
        f"free-feed:workable:{company}",
        3600,
        f"https://apply.workable.com/api/v1/widget/accounts/{company}",
    )
    rows = data.get("jobs", []) if isinstance(data, dict) else []
    items = []
    company_name = company.replace("-", " ").title()
    for row in rows[:80]:
        if not isinstance(row, dict):
            continue
        loc = ", ".join(
            p for p in (row.get("city"), row.get("country")) if isinstance(p, str) and p.strip()
        )
        item = _normalize_job(
            source="Workable",
            raw_id=f"{company}:{row.get('shortcode') or row.get('id') or ''}",
            title=row.get("title") or "",
            company=company_name,
            location=loc,
            description=row.get("department") or "",
            url=row.get("url") or row.get("shortlink") or "",
            employment_type=row.get("employment_type") or "",
            is_remote=bool(row.get("telecommuting")) or "remote" in loc.lower(),
        )
        if item:
            items.append(item)
    return items


def _fetch_usajobs(role_query):
    api_key = getattr(settings, "USAJOBS_API_KEY", "")
    user_agent = getattr(settings, "USAJOBS_USER_AGENT", "")
    if not api_key or not user_agent:
        return []
    keywords = _role_keywords(role_query)
    kw = " ".join(keywords[:3]) if keywords else role_query
    cache_sig = sha256(kw.encode()).hexdigest()[:16]
    cache_key = f"free-feed:usajobs:{cache_sig}"
    data = django_cache.get(cache_key)
    if data is None:
        resp = requests.get(
            "https://data.usajobs.gov/api/search",
            params={"Keyword": kw, "ResultsPerPage": 25},
            headers={
                "Authorization-Key": api_key,
                "User-Agent": user_agent,
                "Accept": "application/json",
            },
            timeout=REQUEST_TIMEOUT,
            allow_redirects=False,
        )
        resp.raise_for_status()
        data = resp.json()
        django_cache.set(cache_key, data, 1800)

    items = []
    rows = ((data.get("SearchResult") or {}).get("SearchResultItems") or []) if isinstance(data, dict) else []
    for entry in rows[:25]:
        desc_obj = entry.get("MatchedObjectDescriptor") if isinstance(entry, dict) else None
        if not isinstance(desc_obj, dict):
            continue
        remun = desc_obj.get("PositionRemuneration") or []
        salary = ""
        if isinstance(remun, list) and remun and isinstance(remun[0], dict):
            salary = _format_salary_range(
                remun[0].get("MinimumRange"),
                remun[0].get("MaximumRange"),
                "USD",
                remun[0].get("RateIntervalCode") or "",
            )
        apply_uris = desc_obj.get("ApplyURI") or []
        summary = ((desc_obj.get("UserArea") or {}).get("Details") or {}).get("JobSummary") or ""
        loc = desc_obj.get("PositionLocationDisplay") or ""
        item = _normalize_job(
            source="USAJOBS",
            raw_id=str(entry.get("MatchedObjectId") or ""),
            title=desc_obj.get("PositionTitle") or "",
            company=desc_obj.get("OrganizationName") or "US Federal Government",
            location=loc,
            description=summary,
            url=apply_uris[0] if isinstance(apply_uris, list) and apply_uris else (desc_obj.get("PositionURI") or ""),
            is_remote="remote" in str(loc).lower(),
            salary=salary,
        )
        if item:
            items.append(item)
    return items


def _fetch_arbeitsagentur(role_query):
    api_key = getattr(settings, "ARBEITSAGENTUR_API_KEY", "")
    if not api_key:
        return []
    keywords = _role_keywords(role_query)
    kw = " ".join(keywords[:3]) if keywords else role_query
    cache_sig = sha256(kw.encode()).hexdigest()[:16]
    cache_key = f"free-feed:arbeitsagentur:{cache_sig}"
    data = django_cache.get(cache_key)
    if data is None:
        resp = requests.get(
            "https://jobsuche.api.bund.dev/pc/v6/jobs",
            params={"was": kw, "wo": "Deutschland", "size": 25},
            headers={"X-API-Key": api_key, "Accept": "application/json"},
            timeout=REQUEST_TIMEOUT,
            allow_redirects=False,
        )
        resp.raise_for_status()
        data = resp.json()
        django_cache.set(cache_key, data, 1800)

    items = []
    rows = data.get("stellenangebote", []) if isinstance(data, dict) else []
    for row in rows[:25]:
        if not isinstance(row, dict):
            continue
        ort_obj = row.get("arbeitsort") if isinstance(row.get("arbeitsort"), dict) else {}
        loc = ", ".join(p for p in (ort_obj.get("ort"), ort_obj.get("land")) if isinstance(p, str) and p.strip())
        hash_id = str(row.get("hashId") or row.get("refnr") or "")
        item = _normalize_job(
            source="Arbeitsagentur",
            raw_id=hash_id,
            title=row.get("titel") or row.get("beruf") or "",
            company=row.get("arbeitgeber") or "",
            location=loc or "Germany",
            description=row.get("beruf") or "",
            url=row.get("externeUrl") or (f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{hash_id}" if hash_id else ""),
            is_remote="remote" in loc.lower(),
        )
        if item:
            items.append(item)
    return items


LOCATION_ATS_BOARDS = {
    "india": (
        ("lever", "meesho"),
        ("lever", "cred"),
        ("greenhouse", "stripe"),
        ("greenhouse", "databricks"),
        ("greenhouse", "cloudflare"),
    ),
    "dubai": (
        ("greenhouse", "careem"),
        ("smartrecruiters", "DeliveryHero"),
        ("greenhouse", "scaleai"),
        ("greenhouse", "cloudflare"),
        ("greenhouse", "databricks"),
    ),
    "singapore": (
        ("greenhouse", "stripe"),
        ("greenhouse", "wise"),
        ("greenhouse", "cloudflare"),
        ("greenhouse", "databricks"),
        ("greenhouse", "airbnb"),
    ),
    "united states": (
        ("greenhouse", "anthropic"),
        ("ashby", "openai"),
        ("greenhouse", "stripe"),
        ("greenhouse", "databricks"),
        ("lever", "palantir"),
    ),
    "united kingdom": (
        ("greenhouse", "monzo"),
        ("greenhouse", "wise"),
        ("greenhouse", "anthropic"),
        ("ashby", "elevenlabs"),
        ("lever", "palantir"),
    ),
    "canada": (
        ("ashby", "cohere"),
        ("greenhouse", "stripe"),
        ("greenhouse", "databricks"),
        ("greenhouse", "cloudflare"),
        ("greenhouse", "gitlab"),
    ),
    "germany": (
        ("greenhouse", "celonis"),
        ("greenhouse", "n26"),
        ("smartrecruiters", "BoschGroup"),
        ("smartrecruiters", "DeliveryHero"),
        ("greenhouse", "cloudflare"),
    ),
    "australia": (
        ("greenhouse", "cloudflare"),
        ("greenhouse", "stripe"),
        ("greenhouse", "databricks"),
        ("greenhouse", "gitlab"),
        ("greenhouse", "figma"),
    ),
    "remote": (
        ("greenhouse", "gitlab"),
        ("ashby", "posthog"),
        ("ashby", "linear"),
        ("greenhouse", "vercel"),
        ("ashby", "perplexity"),
    ),
}

ATS_FETCHERS = {
    "greenhouse": ("Greenhouse", _fetch_greenhouse_board),
    "lever": ("Lever", _fetch_lever_site),
    "ashby": ("Ashby", _fetch_ashby_board),
    "recruitee": ("Recruitee", _fetch_recruitee_company),
    "smartrecruiters": ("SmartRecruiters", _fetch_smartrecruiters_company),
    "workable": ("Workable", _fetch_workable_company),
}


def _select_fetchers(role_query, market_query):
    market_lower = (market_query or "").strip().lower()
    tasks = [
        ("Jobs Every Hour", lambda: _fetch_jobs_every_hour(role_query, market_query)),
        ("Dev Global Jobs", lambda: _fetch_dev_global_jobs(role_query, market_query)),
    ]
    if market_lower in {"india", "bengaluru", "bangalore", "hyderabad", "pune", "mumbai", "delhi", "chennai", "coimbatore"}:
        tasks.append(("Youth4work", lambda: _fetch_youth4work(role_query, market_query)))
    if market_lower in {"germany", "united kingdom", "remote"}:
        tasks.append(("Arbeitnow", lambda: _fetch_arbeitnow(role_query, market_query)))
    if market_lower == "germany" and getattr(settings, "ARBEITSAGENTUR_API_KEY", ""):
        tasks.append(("Arbeitsagentur", lambda: _fetch_arbeitsagentur(role_query)))
    if market_lower in {"united states", "remote", ""} and getattr(settings, "USAJOBS_API_KEY", "") and getattr(settings, "USAJOBS_USER_AGENT", ""):
        tasks.append(("USAJOBS", lambda: _fetch_usajobs(role_query)))
    if market_lower == "remote" or not market_lower:
        tasks.extend([
            ("Jobicy", lambda: _fetch_jobicy(role_query, market_query)),
            ("Himalayas", lambda: _fetch_himalayas(role_query, market_query)),
            ("Remote OK", lambda: _fetch_remote_ok(role_query, market_query)),
            ("Remotive", lambda: _fetch_remotive(role_query, market_query)),
        ])
    else:
        tasks.extend([
            ("Jobicy", lambda: _fetch_jobicy(role_query, market_query)),
            ("Remotive", lambda: _fetch_remotive(role_query, market_query)),
        ])

    configured_ats = (
        [("greenhouse", b) for b in getattr(settings, "ATS_GREENHOUSE_BOARDS", ())]
        + [("lever", s) for s in getattr(settings, "ATS_LEVER_SITES", ())]
        + [("ashby", b) for b in getattr(settings, "ATS_ASHBY_BOARDS", ())]
        + [("recruitee", c) for c in getattr(settings, "ATS_RECRUITEE_COMPANIES", ())]
        + [("smartrecruiters", c) for c in getattr(settings, "ATS_SMARTRECRUITERS_COMPANIES", ())]
        + [("workable", c) for c in getattr(settings, "ATS_WORKABLE_COMPANIES", ())]
    )
    ats_targets = configured_ats or list(
        LOCATION_ATS_BOARDS.get(market_lower, LOCATION_ATS_BOARDS["remote"])
    )
    for ats_kind, slug in ats_targets:
        label, fn = ATS_FETCHERS[ats_kind]
        tasks.append((f"{label}:{slug}", lambda f=fn, s=slug: f(s)))
    return tasks


def fetch_free_jobs(role_query, market_query, *, employment_type="", limit=20):
    """Fetch, filter, and deduplicate jobs from free public feeds and ATS boards."""
    tasks = _select_fetchers(role_query, market_query)
    keywords = _role_keywords(role_query)
    raw_items = []
    any_ok = False

    with ThreadPoolExecutor(max_workers=3) as pool:
        future_map = {pool.submit(fn): name for name, fn in tasks}
        for future in as_completed(future_map):
            name = future_map[future]
            try:
                batch = future.result()
                any_ok = True
                raw_items.extend(batch)
            except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
                logger.warning("Free job feed %s failed (%s)", name, type(exc).__name__)

    deduped = []
    seen_keys = set()
    seen_signatures = set()
    for item in raw_items:
        if not _matches_filters(item, keywords, market_query, employment_type, role_query=role_query):
            continue
        sig = (
            item.get("company", "").casefold(),
            item.get("title", "").casefold(),
            item.get("location", "").casefold(),
        )
        if item["key"] in seen_keys or (sig[0] and sig in seen_signatures):
            continue
        seen_keys.add(item["key"])
        if sig[0]:
            seen_signatures.add(sig)
        deduped.append(item)
        if len(deduped) >= limit:
            break

    return deduped, any_ok
