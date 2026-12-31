# Fitjectory

Search Indeed and LinkedIn for AI/ML or software development roles in India, Dubai, or Singapore. Paste a job description, review its extracted requirements, and compare them against your saved resume and confirmed skills.

## Run locally

Use Python 3.10 or later.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

Open http://localhost:8000 and create an account. Use the same hostname throughout an OAuth flow. Local development defaults to SQLite. To use PostgreSQL, create the database and set `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, and `POSTGRES_PORT` before migrating.

## Account connections

- Create a GitHub OAuth App with callback `http://localhost:8000/connect/github/callback/`. Set `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET`.
- Enable Sign In with LinkedIn using OpenID Connect in your LinkedIn app. Register `http://localhost:8000/connect/linkedin/callback/` as its redirect URL and set `LINKEDIN_CLIENT_ID` and `LINKEDIN_CLIENT_SECRET`. Use the registered HTTPS deployment URL when deploying.
- Resume upload, job search links, and matching work independently of provider credentials. Uploaded resume files (PDF or DOCX, up to 5 MB) are stored persistently in PostgreSQL (`ProfileDocument`) alongside extracted text (up to 25,000 characters used for AI extraction and matching), and can be downloaded or removed on `/profile/`. Downloads require authentication and verify ownership.

For deployment, use HTTPS, set `DJANGO_DEBUG=0`, set a strong `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, and `DJANGO_CSRF_TRUSTED_ORIGINS` (comma-separated HTTPS origins, e.g. `https://your-app.example.com`). Run `python manage.py migrate && python manage.py createcachetable && python manage.py collectstatic --noinput`, then start with `gunicorn` (configured in `Procfile` using `tracker/wsgi.py`). PostgreSQL deployments automatically use Django's `DatabaseCache` (`tracker_cache_table`) for shared rate limiting and job lookup caching, or set `REDIS_URL` to use Redis instead. Optional HTTPS flags: `DJANGO_SSL_REDIRECT` (default `1` when `DJANGO_DEBUG=0`) and `DJANGO_HSTS_SECONDS` (default `31536000`). Run `python manage.py test` to check the workflow.

## Neon PostgreSQL

Create a Neon project and copy its PostgreSQL connection string from **Connect**. Set it as the Django host's `DATABASE_URL` secret, then run `python manage.py migrate` against that database. The app requires SSL for this URL. `DATABASE_URL` takes precedence over the individual `POSTGRES_*` settings. Leave both unset for local SQLite. Migrations create the schema in Neon. Existing SQLite records require a separate data transfer.

## AI-powered extraction, matching, and help

Create a Gemini API key in Google AI Studio. Set `GEMINI_API_KEY` in the Django server environment. Optionally set `GEMINI_MODEL` to override the default `gemma-4-31b-it`.

All skill intelligence uses Gemini with structured JSON output and no regex or rule-based skill fallback:
- **Job-description extraction:** Extracts and normalizes skills, classifies requirement levels (`Required`, `Preferred`, `Unspecified`), and verifies returned quotes verbatim against the description.
- **Profile evidence extraction:** Identifies and normalizes skills from uploaded/pasted resumes and confirmed GitHub skills (legacy LinkedIn text/PDF columns remain untouched in the database for backwards compatibility but are not sent to AI). Extracted results are cached per profile content hash to avoid redundant calls.
- **Semantic skill-gap matching:** Compares job requirements semantically against the user's profile sources (e.g., matching `K8s` with `Kubernetes`), returning concise match reasoning and verbatim evidence quotes from matched profile text. Source labels are validated against non-empty profile sources and coverage percentages are computed in Python from the per-row results.
- **GitHub skill discovery:** Fetches public repository READMEs in parallel and extracts skills with Gemini, validating returned links against fetched repository URLs. Users can confirm skills from either public URL scans or OAuth-linked GitHub suggestions.

Models are ordered from highest allocated quota (RPD/RPM) to lowest: `gemma-4-31b-it` (primary, 14.4K RPD), followed by `gemma-4-26b-a4b-it` (14.4K RPD), `gemini-3.5-flash-lite` (500 RPD), `gemini-3.1-flash-lite` (500 RPD), `gemini-2.5-flash-lite` (20 RPD, 10 RPM), `gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-3-flash`, `gemini-4-hydrogen`, `gemini-helium`, and `gemini-4-helium` (20 RPD, 5 RPM). On transient errors (`404`, `429`, `500`, `502`, `503`, `504`, `response schema rejected`, or timeout) it advances down the list. Set `GEMINI_FALLBACK_MODELS` to a comma-separated model list to change the order, or set it to an empty value to disable model fallback. If `GEMINI_API_KEY` is missing or all models are unavailable, the UI reports AI unavailability instead of falling back to regex matching. Token usage is logged via `usage_metadata`, and per-user rate limits protect extraction, matching, GitHub import, and help-chat quotas.

### AI help assistant

Set `NVIDIA_API_KEY` (and optionally `NVIDIA_CHAT_MODEL`) to enable the multi-turn in-app help chat widget. All questions (plus the last 6 sanitized conversation turns) are sent directly to the configured chat model with app usage instructions only—no user profile data or regex topic interception. For lower latency on simple Q&A, override `NVIDIA_CHAT_MODEL` with a fast non-reasoning instruct model available on your NVIDIA endpoint.

## Optional RAG backend integration (`RAG-based-chatbot`)

Set `RAG_API_BASE_URL` to your FastAPI RAG service (for example `https://rag-chatbot-api-1g9h.onrender.com`), and optionally `RAG_API_KEY` (sent as `X-API-Key`). When configured:
- Uploaded resumes (full PDF/DOCX binary) or pasted resume text are mirrored to the user's isolated Pinecone namespace (`st_<uuid>`) via `/ingest/file` or `/ingest/text`; replacing or removing a resume deletes the old vectors via `/documents/{user_id}/{doc_id}`.
- Saved/rerun job skill-gap analyses are indexed via `/ingest/text` and deleted from Pinecone when removed from history.
- Skill-gap matching calls `POST /documents/retrieve` to enrich `Resume` context with semantically relevant chunks from the entire uploaded document (useful beyond 25,000 characters).
- The chat widget tries the RAG backend's `/chat/stream` (Firestore session) first and falls back to NVIDIA if the RAG backend is asleep or unavailable. Clicking **Clear** also clears the Firestore chat session via `/help-chat/clear/`.

## LinkedIn profile link

Save a personal LinkedIn profile URL as a reference on `/profile/`. Basic account details (name and account ID) come from the optional LinkedIn OpenID Connect connection.

## In-app job search

In-app job search combines free public job feeds and direct employer ATS boards with optional JSearch results:
- **No-key public feeds** (enabled by default via `ENABLE_FREE_JOB_FEEDS=1`): **Jobs Every Hour**, **Jobicy**, **Himalayas**, **Remote OK**, **Youth4work** (India), and **Arbeitnow** (Europe/UK & remote), plus direct employer ATS feeds from **Greenhouse** (`ATS_GREENHOUSE_BOARDS`), **Lever** (`ATS_LEVER_SITES`), and **Ashby** (`ATS_ASHBY_BOARDS`).
- **Optional JSearch enrichment**: Subscribe to the [JSearch Free plan](https://www.openwebninja.com/api/jsearch) in the OpenWeb Ninja portal and set `JSEARCH_API_KEY` in the Django server environment or local `.env`. If `JSEARCH_API_KEY` is omitted or hits its monthly quota, the free public feeds and ATS boards continue serving results.

Run `python manage.py migrate` to add the search cache and job-analysis association. Existing profiles and analyses are preserved.

Click **Search jobs** to load up to ten results for the selected role and market. Search results are shared across users and refreshed on demand after 24 hours. If the provider fails, the dashboard can show cached listings up to seven days old. Detail pages reuse the cached search data. Ranked scores are private and reflect the user's latest saved analysis of that listing. Listings with no required skills have no percentage.

The provider documents support for India (`in`), the UAE (`ae`, queried as Dubai), and Singapore (`sg`), and caps the free plan at 200 requests per month. [OpenWeb Ninja's terms](https://www.openwebninja.com/terms) allow API data in broader products subject to original-source rights and terms, and restrict redistribution as a competing standalone dataset or API.

### Import uncached LinkedIn job links

To enable direct import by numeric LinkedIn job ID, subscribe to the separate [OpenWeb Ninja Real-Time LinkedIn Data Free plan](https://www.openwebninja.com/api/real-time-linkedin-data) using the same OpenWeb Ninja account as JSearch. Both job-data endpoints use `JSEARCH_API_KEY`. LinkedIn account linking uses its own OAuth credentials. The dashboard checks its JSearch cache first and offers manual entry when the provider has no description or is unavailable.
