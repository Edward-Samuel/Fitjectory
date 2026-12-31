import importlib.util
import os
from pathlib import Path

import dj_database_url
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / '.env')
DEBUG = os.getenv("DJANGO_DEBUG", "1") == "1"
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "local-development-only" if DEBUG else "")
ALLOWED_HOSTS = [h.strip() for h in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [o.strip() for o in os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()]
if not CSRF_TRUSTED_ORIGINS and not DEBUG:
    CSRF_TRUSTED_ORIGINS = [
        f"https://{h.lstrip('.')}"
        for h in ALLOWED_HOSTS
        if h not in {"localhost", "127.0.0.1", "*"}
    ]
ROOT_URLCONF = "tracker.urls"
WSGI_APPLICATION = "tracker.wsgi.application"
INSTALLED_APPS = [
    "django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sessions",
    "django.contrib.staticfiles", "tracker",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    *(["whitenoise.middleware.WhiteNoiseMiddleware"]
      if importlib.util.find_spec("whitenoise") is not None else []),
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
    ]},
}]
DATABASES = {"default": {
    "ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "local.sqlite3",
}}
USING_POSTGRES = False
if database_url := os.getenv("DATABASE_URL"):
    DATABASES["default"] = dj_database_url.parse(
        database_url, ssl_require=True, conn_max_age=0,
    )
    USING_POSTGRES = True
elif os.getenv("POSTGRES_DB"):
    DATABASES["default"] = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["POSTGRES_DB"],
        "USER": os.getenv("POSTGRES_USER", "postgres"),
        "PASSWORD": os.getenv("POSTGRES_PASSWORD", ""),
        "HOST": os.getenv("POSTGRES_HOST", "localhost"),
        "PORT": os.getenv("POSTGRES_PORT", "5432"),
    }
    USING_POSTGRES = True

if redis_url := os.getenv("REDIS_URL"):
    CACHES = {"default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": redis_url,
    }}
elif USING_POSTGRES:
    CACHES = {"default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "tracker_cache_table",
    }}
else:
    CACHES = {"default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
    }}
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{name}"}
    for name in ("UserAttributeSimilarityValidator", "MinimumLengthValidator",
                 "CommonPasswordValidator", "NumericPasswordValidator")
]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
TIME_ZONE = os.getenv("DJANGO_TIME_ZONE", "UTC")
USE_TZ = True
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = os.getenv("DJANGO_SSL_REDIRECT", "1") == "1"
    SECURE_HSTS_SECONDS = int(os.getenv("DJANGO_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
FILE_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemma-4-31b-it")
GEMINI_FALLBACK_MODELS = tuple(
    model.strip() for model in os.getenv(
        "GEMINI_FALLBACK_MODELS",
        "gemma-4-26b-a4b-it,gemini-3.5-flash-lite,gemini-3.1-flash-lite,"
        "gemini-2.5-flash-lite,gemini-3.8-flash,gemini-3.6-flash,gemini-3-flash,"
        "gemini-4-hydrogen,gemini-helium,gemini-4-helium",
    ).split(",") if model.strip()
)
GEMINI_DECISION_MODELS = tuple(
    model.strip() for model in os.getenv(
        "GEMINI_DECISION_MODELS",
        "gemini-decision-2,gemini-decision-1",
    ).split(",") if model.strip()
)

JSEARCH_API_KEY = os.getenv("JSEARCH_API_KEY", "")
ENABLE_FREE_JOB_FEEDS = os.getenv("ENABLE_FREE_JOB_FEEDS", "1").strip().lower() in {
    "1", "true", "yes", "on",
}
ATS_GREENHOUSE_BOARDS = tuple(
    board.strip() for board in os.getenv("ATS_GREENHOUSE_BOARDS", "").split(",") if board.strip()
)
ATS_LEVER_SITES = tuple(
    site.strip() for site in os.getenv("ATS_LEVER_SITES", "").split(",") if site.strip()
)
ATS_ASHBY_BOARDS = tuple(
    board.strip() for board in os.getenv("ATS_ASHBY_BOARDS", "").split(",") if board.strip()
)
ATS_RECRUITEE_COMPANIES = tuple(
    c.strip() for c in os.getenv("ATS_RECRUITEE_COMPANIES", "").split(",") if c.strip()
)
ATS_SMARTRECRUITERS_COMPANIES = tuple(
    c.strip() for c in os.getenv("ATS_SMARTRECRUITERS_COMPANIES", "").split(",") if c.strip()
)
ATS_WORKABLE_COMPANIES = tuple(
    c.strip() for c in os.getenv("ATS_WORKABLE_COMPANIES", "").split(",") if c.strip()
)
USAJOBS_API_KEY = os.getenv("USAJOBS_API_KEY", "").strip()
USAJOBS_USER_AGENT = os.getenv("USAJOBS_USER_AGENT", "").strip()
ARBEITSAGENTUR_API_KEY = os.getenv("ARBEITSAGENTUR_API_KEY", "").strip()

NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY", "")
NVIDIA_CHAT_MODEL = os.getenv("NVIDIA_CHAT_MODEL", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning")

GITHUB_CLIENT_ID = os.getenv("GITHUB_CLIENT_ID", "")
GITHUB_CLIENT_SECRET = os.getenv("GITHUB_CLIENT_SECRET", "")
LINKEDIN_CLIENT_ID = os.getenv("LINKEDIN_CLIENT_ID", "")
LINKEDIN_CLIENT_SECRET = os.getenv("LINKEDIN_CLIENT_SECRET", "")

RAG_API_BASE_URL = os.getenv("RAG_API_BASE_URL", "").strip().rstrip("/")
RAG_API_KEY = os.getenv("RAG_API_KEY", "").strip()

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {
            "format": "[%(asctime)s] %(levelname)s %(name)s: %(message)s",
            "datefmt": "%Y-%m-%d %H:%M:%S",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
        },
    },
    "loggers": {
        "tracker": {
            "handlers": ["console"],
            "level": os.getenv("DJANGO_LOG_LEVEL", "INFO"),
            "propagate": False,
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "WARNING",
    },
}
