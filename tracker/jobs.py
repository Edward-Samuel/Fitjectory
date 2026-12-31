from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
import logging
from urllib.parse import urlsplit

import requests
from django.conf import settings
from django.core.cache import cache as django_cache
from django.db.models import Q
from django.utils import timezone

from tracker import rag
from tracker.forms import ROLES
from tracker.gemini import (
    AIUnavailableError, MAX_SOURCE_CHARS, classify_jobs_experience,
    classify_jobs_visa, rank_jobs_with_resume,
)
from tracker.job_feeds import fetch_free_jobs
from tracker.models import Analysis, JobSearchCache
from tracker.skills import profile_digest, profile_sources

logger = logging.getLogger(__name__)

MARKET_CODES = {
    "India": "in",
    "Dubai": "ae",
    "Singapore": "sg",
    "United States": "us",
    "United Kingdom": "gb",
    "Canada": "ca",
    "Germany": "de",
    "Australia": "au",
}
FRESH_FOR = timedelta(days=1)
STALE_FOR = timedelta(days=7)
MISSING_KEY = "In-app job search is unavailable. Use the Indeed or LinkedIn searches below."


class QuotaExceeded(Exception):
    pass


def field(row, key, limit=200):
    value = row.get(key)
    return value.strip()[:limit] if isinstance(value, str) else ""


def apply_link(row):
    url = field(row, "job_apply_link", 2000)
    try:
        parsed = urlsplit(url)
        if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username:
            return url
    except ValueError:
        pass
    return ""


EMPLOYMENT_LABELS = {
    "FULLTIME": "Full-time",
    "CONTRACTOR": "Contract",
    "PARTTIME": "Part-time",
    "INTERN": "Internship",
}
EXPERIENCE_PREFIX = {
    "internship": "intern",
    "entry": "junior",
    "mid": "mid level",
    "senior": "senior",
}


def _format_employment_type(row):
    raw = field(row, "job_employment_type", 40)
    if not raw and isinstance(row.get("job_employment_types"), list) and row["job_employment_types"]:
        first = row["job_employment_types"][0]
        raw = first.strip()[:40] if isinstance(first, str) else ""
    if not raw:
        return ""
    return EMPLOYMENT_LABELS.get(raw.upper(), raw.replace("_", " ").title())


CURRENCY_SYMBOLS = {
    "USD": "$",
    "CAD": "CA$",
    "AUD": "A$",
    "SGD": "S$",
    "GBP": "£",
    "EUR": "€",
    "INR": "₹",
    "JPY": "¥",
    "AED": "AED ",
}
COUNTRY_CURRENCIES = {
    "US": "USD",
    "CA": "CAD",
    "AU": "AUD",
    "SG": "SGD",
    "GB": "GBP",
    "UK": "GBP",
    "DE": "EUR",
    "FR": "EUR",
    "NL": "EUR",
    "IE": "EUR",
    "IN": "INR",
    "JP": "JPY",
    "AE": "AED",
}


def _format_salary_num(value):
    try:
        num = float(value)
    except (TypeError, ValueError):
        return ""
    if num <= 0:
        return ""
    if num.is_integer():
        return f"{int(num):,}"
    return f"{num:,.2f}".rstrip("0").rstrip(".")


def _format_salary(row):
    low = _format_salary_num(row.get("job_min_salary"))
    high = _format_salary_num(row.get("job_max_salary"))
    if not low and not high:
        return ""
    currency = field(row, "job_salary_currency", 10).upper()
    if not currency:
        country = field(row, "job_country", 10).upper()
        currency = COUNTRY_CURRENCIES.get(country, "")
    symbol = CURRENCY_SYMBOLS.get(currency, f"{currency} " if currency else "")
    period = field(row, "job_salary_period", 20).lower()
    span = f"{low}–{high}" if low and high and low != high else (low or high)
    suffix = f" / {period}" if period else ""
    return f"{symbol}{span}{suffix}"[:80]


def _format_experience(row):
    exp = row.get("job_required_experience")
    if not isinstance(exp, dict):
        return ""
    if exp.get("no_experience_required"):
        return "No exp required"
    months = exp.get("required_experience_in_months")
    try:
        months_val = float(months) if months is not None else 0
    except (TypeError, ValueError):
        months_val = 0
    if months_val <= 0:
        return ""
    if months_val < 12:
        return f"{int(round(months_val))}+ mos exp"
    years = months_val / 12
    return f"{years:.1f}".rstrip("0").rstrip(".") + "+ yrs exp"


def search_cache_keys(
    role, market, custom_role="", custom_market="", experience_level="", employment_type="",
):
    clean_role = " ".join((custom_role or "").split())
    clean_market = " ".join((custom_market or "").split())
    clean_exp = (experience_level or "").strip()
    clean_emp = (employment_type or "").strip()
    base_role = clean_role or ROLES.get(role, "AI/ML Engineer")
    prefix = EXPERIENCE_PREFIX.get(clean_exp, "")
    if prefix and prefix not in base_role.casefold():
        role_query = f"{prefix} {base_role}"
    else:
        role_query = base_role
    if clean_role or clean_exp or clean_emp:
        cache_role = f"q:{sha256(f'{base_role.casefold()}|{clean_exp}|{clean_emp}'.encode()).hexdigest()[:24]}"
    else:
        cache_role = role
    cache_market = f"m:{sha256(clean_market.casefold().encode()).hexdigest()[:24]}" if clean_market else market
    market_query = clean_market or market
    return cache_role, cache_market, role_query, market_query


def fetch_jobs(role_query, market_query, *, employment_type=""):
    location = "Dubai, United Arab Emirates" if market_query == "Dubai" else market_query
    if market_query.casefold() == "remote":
        query_text = f"remote {role_query} jobs"
    else:
        query_text = f"{role_query} jobs in {location}"
    params = {"query": query_text, "language": "en", "num_pages": 1}
    if employment_type:
        params["employment_types"] = employment_type
    if country := MARKET_CODES.get(market_query):
        params["country"] = country
    response = requests.get(
        "https://api.openwebninja.com/jsearch/search-v2",
        headers={"x-api-key": settings.JSEARCH_API_KEY},
        params=params,
        timeout=(4, 15), allow_redirects=False,
    )
    if response.status_code in {402, 429}:
        raise QuotaExceeded
    response.raise_for_status()
    payload = response.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    rows = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Unexpected JSearch response")
    jobs = {}
    for row in rows[:10]:
        if not isinstance(row, dict):
            continue
        identifier = field(row, "job_id", 500)
        title = field(row, "job_title")
        if identifier and title:
            key = sha256(identifier.encode()).hexdigest()
            description = field(row, "job_description", 30000)
            description = description.replace("\r\n", "\n").replace("\r", "\n").strip()
            options = row.get("apply_options")
            alternate_urls = [
                apply_link({"job_apply_link": option.get("apply_link")})
                for option in options[:20] if isinstance(option, dict)
            ] if isinstance(options, list) else []
            jobs.setdefault(key, {
                "key": key, "title": title, "company": field(row, "employer_name"),
                "location": field(row, "job_location") or field(row, "job_city"),
                "description": description,
                "url": apply_link(row), "alternate_urls": [url for url in alternate_urls if url],
                "publisher": field(row, "job_publisher"),
                "employment_type": _format_employment_type(row),
                "is_remote": bool(row.get("job_is_remote")),
                "salary": _format_salary(row),
                "experience": _format_experience(row),
            })
    return _enrich_metadata(list(jobs.values()))


def _enrich_metadata(job_list):
    if not job_list:
        return job_list
    need_visa = any(not item.get("visa_sponsorship") for item in job_list)
    missing_exp = [item for item in job_list if not item.get("experience")]
    visa_map = {}
    exp_map = {}
    if need_visa and missing_exp:
        with ThreadPoolExecutor(max_workers=2) as pool:
            visa_future = pool.submit(classify_jobs_visa, job_list)
            exp_future = pool.submit(classify_jobs_experience, missing_exp)
            visa_map = visa_future.result()
            exp_map = exp_future.result()
    elif need_visa:
        visa_map = classify_jobs_visa(job_list)
    elif missing_exp:
        exp_map = classify_jobs_experience(missing_exp)

    for item in job_list:
        if not item.get("visa_sponsorship") and (visa := visa_map.get(item["key"])):
            item["visa_sponsorship"] = visa
        if not item.get("experience") and (exp := exp_map.get(item["key"])):
            item["experience"] = exp
    return job_list


def _merge_jobs(primary, secondary, limit=25):
    merged = []
    seen_keys = set()
    seen_sigs = set()
    for item in list(primary) + list(secondary):
        key = item.get("key")
        sig = (
            item.get("company", "").casefold(),
            item.get("title", "").casefold(),
        )
        if key in seen_keys or (sig[0] and sig in seen_sigs):
            continue
        seen_keys.add(key)
        if sig[0]:
            seen_sigs.add(sig)
        merged.append(item)
        if len(merged) >= limit:
            break
    return merged


def refresh_search(
    role, market, *, custom_role="", custom_market="", experience_level="", employment_type="",
):
    use_jsearch = bool(settings.JSEARCH_API_KEY)
    use_free = bool(getattr(settings, "ENABLE_FREE_JOB_FEEDS", True))
    if not use_jsearch and not use_free:
        logger.warning("Job search skipped: JSEARCH_API_KEY unset and ENABLE_FREE_JOB_FEEDS disabled")
        return
    cache_role, cache_market, role_query, market_query = search_cache_keys(
        role, market, custom_role, custom_market, experience_level, employment_type,
    )
    now = timezone.now()
    cached, _ = JobSearchCache.objects.get_or_create(role=cache_role, market=cache_market)
    lease = now + timedelta(minutes=1)
    claimed = JobSearchCache.objects.filter(pk=cached.pk).filter(
        Q(retry_at__isnull=True) | Q(retry_at__lte=now),
    ).update(retry_at=lease)
    if not claimed:
        return
    target = JobSearchCache.objects.filter(pk=cached.pk, retry_at=lease)
    free_jobs, free_ok = ([], False)
    if use_free:
        free_jobs, free_ok = fetch_free_jobs(
            role_query, market_query, employment_type=employment_type,
        )
        if free_jobs:
            _enrich_metadata(free_jobs)

    jsearch_jobs = []
    jsearch_error = ""
    jsearch_retry = None
    if use_jsearch and not free_jobs:
        try:
            jsearch_jobs = fetch_jobs(role_query, market_query, employment_type=employment_type)
        except QuotaExceeded:
            logger.warning("JSearch quota exceeded (role=%s, market=%s)", cache_role, cache_market)
            jsearch_error = "Job search quota or request limit reached."
            jsearch_retry = now + timedelta(days=1)
        except (requests.RequestException, ValueError) as error:
            status = getattr(getattr(error, "response", None), "status_code", None)
            logger.warning("JSearch fetch failed (%s, status=%s, role=%s, market=%s)",
                           type(error).__name__, status, cache_role, cache_market)
            jsearch_error = "Job search is temporarily unavailable."
            jsearch_retry = now + timedelta(minutes=15)

    combined = _merge_jobs(free_jobs, jsearch_jobs)
    free_sources = sorted({j.get("publisher", "") for j in free_jobs if j.get("publisher")})
    logger.info(
        "Job search completed (role=%r, market=%r, employment_type=%r, jsearch=%d, free_feeds_enabled=%s, free=%d, total=%d, free_sources=%s)",
        role_query,
        market_query,
        employment_type or "any",
        len(jsearch_jobs),
        use_free,
        len(free_jobs),
        len(combined),
        ",".join(free_sources) if free_sources else "none",
    )
    if combined or (use_jsearch and not jsearch_error) or (use_free and free_ok):
        target.update(
            jobs=combined,
            fetched_at=timezone.now(),
            error="" if combined else jsearch_error,
            retry_at=None,
        )
    else:
        target.update(
            error=jsearch_error or "Job search is temporarily unavailable.",
            retry_at=jsearch_retry or (now + timedelta(minutes=15)),
        )


def usable(cache):
    return cache and cache.fetched_at and cache.fetched_at > timezone.now() - STALE_FOR


def _ai_job_fits(user, jobs, profile):
    sources = profile_sources(profile)
    if not jobs or not any(v.strip() for v in sources.values()):
        return {}
    jobs_hash = sha256(
        "|".join(f"{j.get('key', '')}:{len(j.get('description', ''))}" for j in jobs).encode()
    ).hexdigest()[:20]
    cache_key = f"job-fit:{user.pk}:{profile_digest(profile)[:20]}:{jobs_hash}"
    cached = django_cache.get(cache_key)
    if isinstance(cached, dict):
        return cached
    if rag.is_configured() and profile.rag_resume_doc_id:
        query = ", ".join(job.get("title", "") for job in jobs if job.get("title"))[:1500]
        rag_context = rag.retrieve_resume_context(profile, query, k=6)
        if rag_context:
            base_resume = sources["Resume"].strip()
            if not base_resume:
                sources["Resume"] = rag_context
            elif len(base_resume) >= MAX_SOURCE_CHARS or any(
                chunk not in base_resume for chunk in rag_context.split("\n\n---\n\n")
            ):
                sources["Resume"] = (
                    f"{base_resume[:12000]}\n\n[Retrieved Resume Context]\n{rag_context}"
                )[:MAX_SOURCE_CHARS]
    try:
        fits = rank_jobs_with_resume(jobs, sources)
    except AIUnavailableError:
        return {}
    if fits:
        django_cache.set(cache_key, fits, timeout=86400)
    return fits


def ranked_jobs(user, jobs, *, profile=None, use_resume=False):
    descriptions = {job["key"]: job["description"] for job in jobs}
    scores = {}
    if descriptions:
        analyses = Analysis.objects.filter(user=user, job_key__in=descriptions).order_by("-created", "-pk")
        for item in analyses.iterator():
            if item.job_key not in scores and item.description == descriptions[item.job_key]:
                total = item.result["total"]
                scores[item.job_key] = item.result["matched"] / total if total else None
    fits = _ai_job_fits(user, jobs, profile) if use_resume and profile else {}

    def sort_key(job):
        key = job["key"]
        exact = scores.get(key)
        if exact is not None:
            return (0, -exact)
        fit = fits.get(key, {}).get("score")
        if fit is not None:
            return (1, -(fit / 100.0))
        return (2, 0)

    ranked = sorted(jobs, key=sort_key)
    return [{
        **job,
        "match_percent": (
            round(scores[job["key"]] * 100) if scores.get(job["key"]) is not None else None
        ),
        "fit_percent": fits.get(job["key"], {}).get("score"),
        "fit_reason": fits.get(job["key"], {}).get("reason", ""),
    } for job in ranked]
