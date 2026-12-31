from concurrent.futures import ThreadPoolExecutor

import requests
from authlib.integrations.django_client import OAuth
from django.conf import settings

from tracker.gemini import extract_github_skills

oauth = OAuth()
oauth.register(
    "github",
    client_id=settings.GITHUB_CLIENT_ID,
    client_secret=settings.GITHUB_CLIENT_SECRET,
    authorize_url="https://github.com/login/oauth/authorize",
    access_token_url="https://github.com/login/oauth/access_token",
    api_base_url="https://api.github.com/",
)
oauth.register(
    "linkedin",
    client_id=settings.LINKEDIN_CLIENT_ID,
    client_secret=settings.LINKEDIN_CLIENT_SECRET,
    server_metadata_url="https://www.linkedin.com/oauth/.well-known/openid-configuration",
    client_kwargs={
        "scope": "openid profile",
        "token_endpoint_auth_method": "client_secret_post",
    },
)


def github_profile(client, token):
    response = client.get("user", token=token, timeout=8)
    response.raise_for_status()
    return response.json()


def _fetch_repo_entry(repo):
    readme_text = ""
    try:
        readme = requests.get(
            f"https://api.github.com/repos/{repo['full_name']}/readme",
            headers={"Accept": "application/vnd.github.raw+json"}, timeout=3, stream=True,
        )
        with readme:
            if readme.ok:
                chunk = next(readme.iter_content(6000), b"")
                readme_text = chunk.decode("utf-8", errors="replace")
    except requests.RequestException:
        pass
    return {
        "url": repo["html_url"],
        "name": repo.get("name") or "",
        "language": repo.get("language") or "",
        "description": (repo.get("description") or "")[:500],
        "readme": readme_text,
    }


def github_evidence(login):
    response = requests.get(
        f"https://api.github.com/users/{login}/repos",
        params={"sort": "updated", "per_page": 10, "type": "owner"}, timeout=5,
    )
    response.raise_for_status()
    candidates = [repo for repo in response.json() if not repo["fork"] and not repo["private"]]
    if not candidates:
        return {}
    with ThreadPoolExecutor(max_workers=min(5, len(candidates))) as pool:
        repos = list(pool.map(_fetch_repo_entry, candidates))
    return extract_github_skills(repos)
