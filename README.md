# Fitjectory

Fitjectory helps you discover job openings across public feeds and company career boards, rank roles against your resume, and compare job descriptions against your verified skills using AI.

**Live app:** [https://fitjectory.onrender.com](https://fitjectory.onrender.com)

## Features

- **Multi-source job search:** Searches free public job feeds and location-specific employer ATS boards in parallel, with optional JSearch fallback. Filter by role, location, experience level, and job type.
- **AI resume fit ranking:** Scores openings against your uploaded resume, GitHub skills, and profile evidence using Gemini Decision models with generative model fallback.
- **Skill-gap analysis:** Extracts `Required` and `Preferred` skills from any job posting URL or pasted description and compares them semantically against your profile with verbatim evidence quotes.
- **Persistent profile:** Stores your uploaded PDF or DOCX resume (up to 5 MB), extracted skills, and optional GitHub and LinkedIn OAuth links in PostgreSQL.
- **AI help assistant:** Provides multi-turn app and resume guidance through an optional RAG backend with NVIDIA NIM fallback.

## Before you begin

Install the following tools:

- Python 3.10 or later
- Git

## Run locally

Follow these steps to run Fitjectory on your machine with SQLite:

1. Clone the repository and enter the project directory:

   ```bash
   git clone https://github.com/Edward-Samuel/Fitjectory.git
   cd Fitjectory
   ```

2. Create and activate a virtual environment, then install dependencies:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

3. Create a `.env` file in the project root with your configuration:

   ```env
   DJANGO_DEBUG=1
   DJANGO_SECRET_KEY=REPLACE_WITH_A_RANDOM_SECRET
   DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
   GEMINI_API_KEY=YOUR_GEMINI_API_KEY
   ```

   Replace `REPLACE_WITH_A_RANDOM_SECRET` with a random string and `YOUR_GEMINI_API_KEY` with a key from Google AI Studio. See [Environment variables](#environment-variables) for optional database, job feed, OAuth, and RAG settings.

4. Apply database migrations and start the development server:

   ```bash
   python manage.py migrate
   python manage.py runserver
   ```

5. Open `http://localhost:8000` in your browser and create an account.

To verify your setup, run the test suite:

```bash
DATABASE_URL= python manage.py test
```

## Environment variables

Fitjectory reads configuration from environment variables or a local `.env` file.

### Core and database

The following variables control Django runtime and database storage:

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `DJANGO_DEBUG` | No | `1` | Set to `0` in production. |
| `DJANGO_SECRET_KEY` | Yes in prod | Dev fallback | Signing key for sessions and CSRF tokens. |
| `DJANGO_ALLOWED_HOSTS` | Yes in prod | `localhost,127.0.0.1` | Comma-separated hostnames allowed to serve the app. |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | No | Derived from hosts | Comma-separated HTTPS origins when `DJANGO_DEBUG=0`. |
| `DATABASE_URL` | No | SQLite | PostgreSQL connection URL with SSL (`postgres://...`). |
| `REDIS_URL` | No | Database or local cache | Optional Redis URL for shared caching and rate limits. |

### AI models and chat

The following variables configure Gemini extraction, decision scoring, and help chat:

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `GEMINI_API_KEY` | Yes for AI | Empty | Google AI Studio key for extraction, matching, and ranking. |
| `GEMINI_MODEL` | No | `gemma-4-31b-it` | Primary generative model for structured JSON tasks. |
| `GEMINI_FALLBACK_MODELS` | No | Built-in list | Comma-separated fallback models on transient errors. |
| `GEMINI_DECISION_MODELS` | No | `gemini-decision-2,gemini-decision-1` | Models for job fit scoring, visa, and experience checks. |
| `NVIDIA_API_KEY` | No | Empty | Enables the AI help chat widget. |
| `NVIDIA_CHAT_MODEL` | No | `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` | Model used by the NVIDIA chat fallback. |
| `RAG_API_BASE_URL` | No | Empty | Base URL of your FastAPI RAG service for resume indexing and chat. |
| `RAG_API_KEY` | No | Empty | API key sent as `X-API-Key` to the RAG service. |

### Job search and OAuth

The following variables enable optional job search providers and account linking:

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `ENABLE_FREE_JOB_FEEDS` | No | `1` | Set to `0` to disable free public feeds and ATS boards. |
| `JSEARCH_API_KEY` | No | Empty | OpenWeb Ninja key for JSearch fallback and LinkedIn URL import. |
| `USAJOBS_API_KEY` | No | Empty | Optional API key for US federal listings via USAJOBS. |
| `USAJOBS_USER_AGENT` | No | Empty | Email address registered with your USAJOBS API key. |
| `ARBEITSAGENTUR_API_KEY` | No | Empty | Optional client ID (such as `jobboerse-jobsuche`) for Germany. |
| `GITHUB_CLIENT_ID` | No | Empty | GitHub OAuth app client ID (`/connect/github/callback/`). |
| `GITHUB_CLIENT_SECRET` | No | Empty | GitHub OAuth app client secret. |
| `LINKEDIN_CLIENT_ID` | No | Empty | LinkedIn OpenID Connect client ID (`/connect/linkedin/callback/`). |
| `LINKEDIN_CLIENT_SECRET` | No | Empty | LinkedIn OpenID Connect client secret. |

You can also override default ATS company slugs with `ATS_GREENHOUSE_BOARDS`, `ATS_LEVER_SITES`, `ATS_ASHBY_BOARDS`, `ATS_RECRUITEE_COMPANIES`, `ATS_SMARTRECRUITERS_COMPANIES`, and `ATS_WORKABLE_COMPANIES`. When left unset, Fitjectory queries a built-in list of verified boards tailored to the selected market.

## How job search works

1. **Primary feeds:** Fitjectory queries Jobs Every Hour, Dev Global Jobs, Remotive, Jobicy, Himalayas, Remote OK, Youth4work (India), Arbeitnow (Europe/UK), optional government feeds (USAJOBS and Arbeitsagentur), and top company ATS boards for your selected location in parallel.
2. **Filtering and fallback:** Results are filtered by role keywords, experience level, job type, and location. If free feeds return no matching listings and `JSEARCH_API_KEY` is set, Fitjectory falls back to JSearch.
3. **Enrichment and ranking:** Decision models classify visa sponsorship and fill missing experience levels, then score listings against your resume when **Use my resume context** is enabled.

## Deploy to production

Fitjectory includes both a [Dockerfile](Dockerfile) and a [Procfile](Procfile) for container or Python buildpack hosts such as Render.

1. Push your code to GitHub and create a web service pointing to the `main` branch.
2. Set `DJANGO_DEBUG=0`, a strong `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DATABASE_URL`, and your API keys in the host's environment settings.
3. Use the following build and start commands (or deploy directly with the `Dockerfile`):

   ```bash
   # Build
   pip install -r requirements.txt && python manage.py collectstatic --noinput

   # Start
   python manage.py migrate --noinput && python manage.py createcachetable && gunicorn tracker.wsgi:application --bind 0.0.0.0:$PORT --workers 2 --timeout 60
   ```

4. Register your production OAuth callback URLs (`https://YOUR_HOST/connect/github/callback/` and `https://YOUR_HOST/connect/linkedin/callback/`) in your GitHub and LinkedIn developer settings.
