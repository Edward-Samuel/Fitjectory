import time

from django.core.cache import cache

RATE_LIMITS = {
    "help_chat": (20, 60),       # 20 requests / minute
    "extract": (15, 300),        # 15 job extractions / 5 minutes
    "compare": (15, 300),        # 15 skill comparisons / 5 minutes
    "github_import": (5, 300),   # 5 GitHub imports / 5 minutes
    "profile_extract": (10, 300), # 10 profile AI extractions / 5 minutes
}


def allow_request(user_id, bucket):
    limit, window = RATE_LIMITS[bucket]
    slot = int(time.time()) // window
    key = f"ratelimit:{bucket}:{user_id}:{slot}"
    if cache.add(key, 1, timeout=window + 5):
        return True
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window + 5)
        return True
    return count <= limit
