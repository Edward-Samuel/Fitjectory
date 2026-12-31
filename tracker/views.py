from hashlib import sha256
import json
import logging
import re
from urllib.parse import urlencode

import requests
from authlib.integrations.base_client import OAuthError
from authlib.jose.errors import JoseError
from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.cache import cache as django_cache
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from tracker.forms import JobForm, JobURLForm, MARKETS, ProfileForm, ROLES, SearchForm, Signup
from tracker.gemini import AIUnavailableError, MAX_SOURCE_CHARS, extract_requirements
from tracker.help_chat import answer_question
from tracker.job_urls import JobURLUnavailable, job_from_url
from tracker.jobs import MISSING_KEY, ranked_jobs, refresh_search, search_cache_keys, usable
from tracker.models import Analysis, Connection, JobSearchCache, Profile, ProfileDocument
from tracker.providers import github_evidence, github_profile, oauth
from tracker import rag
from tracker.ratelimit import allow_request
from tracker.skills import compare, evidence, profile_digest

logger = logging.getLogger(__name__)


def signup(request):
    form = Signup(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        login(request, form.save())
        return redirect("home")
    return render(request, "auth.html", {"form": form, "title": "Create your account"})


def _profile_documents(user):
    docs = (
        ProfileDocument.objects.filter(user=user)
        .defer("data")
    )
    return {doc.kind: doc for doc in docs}


def _confirmed_skills(profile):
    return [line.strip() for line in (profile.skills or "").splitlines() if line.strip()]


def _safe_profile_evidence(request, profile, *, refresh=False):
    if not refresh and not profile.resume.strip() and not profile.skills.strip():
        return evidence(profile), ""
    digest = profile_digest(profile)
    cache_hit = not refresh and profile.evidence_digest == digest and isinstance(profile.ai_evidence, dict)
    if cache_hit:
        return profile.ai_evidence, ""
    cooldown_key = f"profile-extract-cooldown:{request.user.pk}"
    if not refresh and django_cache.get(cooldown_key):
        return {}, "AI skill extraction is temporarily unavailable."
    if not allow_request(request.user.pk, "profile_extract"):
        return {}, "Too many profile AI extraction requests right now. Please wait a few minutes."
    try:
        extracted = evidence(profile, refresh=refresh)
    except AIUnavailableError:
        django_cache.set(cooldown_key, 1, timeout=30)
        return {}, "AI skill extraction is temporarily unavailable."
    django_cache.delete(cooldown_key)
    return extracted, ""


def _save_document(user, kind, upload_info):
    ProfileDocument.objects.update_or_create(
        user=user,
        kind=kind,
        defaults={
            "filename": upload_info["filename"],
            "content_type": upload_info["content_type"],
            "size": upload_info["size"],
            "data": upload_info["data"],
        },
    )


INDEED_HOSTS = {
    "India": "in.indeed.com",
    "Dubai": "ae.indeed.com",
    "Singapore": "sg.indeed.com",
    "United States": "www.indeed.com",
    "United Kingdom": "uk.indeed.com",
    "Canada": "ca.indeed.com",
    "Germany": "de.indeed.com",
    "Australia": "au.indeed.com",
}


@login_required
def home(request):
    profile, _ = Profile.objects.get_or_create(user=request.user)
    action = request.POST.get("action")
    search = SearchForm(
        request.POST if action == "search" else None,
        initial={
            "role": profile.custom_role or ROLES.get(profile.role, "AI/ML Engineer"),
            "market": profile.custom_market or profile.market,
            "experience_level": profile.experience_level,
            "employment_type": profile.employment_type,
            "use_resume": profile.search_with_resume,
        },
    )
    job = JobForm(request.POST if action == "job" else None)
    job_url = JobURLForm(request.POST if action == "job_url" else None)
    notice = request.session.pop("notice", "")
    profile_evidence, evidence_notice = _safe_profile_evidence(request, profile)
    if evidence_notice and not notice:
        notice = evidence_notice
    if action == "search" and search.is_valid():
        profile.role = search.cleaned_data["role"]
        profile.custom_role = search.cleaned_data["custom_role"]
        profile.market = search.cleaned_data["market"]
        profile.custom_market = search.cleaned_data["custom_market"]
        profile.experience_level = search.cleaned_data["experience_level"]
        profile.employment_type = search.cleaned_data["employment_type"]
        profile.search_with_resume = bool(search.cleaned_data["use_resume"])
        profile.save(update_fields=[
            "role", "custom_role", "market", "custom_market",
            "experience_level", "employment_type", "search_with_resume",
        ])
        refresh_search(
            profile.role,
            profile.market,
            custom_role=profile.custom_role,
            custom_market=profile.custom_market,
            experience_level=profile.experience_level,
            employment_type=profile.employment_type,
        )
        return redirect("home")
    if action == "job" and job.is_valid():
        return review(request, job)
    if action == "job_url" and job_url.is_valid():
        url = job_url.cleaned_data["url"]
        try:
            listing, job_key = job_from_url(url)
            imported = JobForm({
                "description": listing["description"], "title": listing["title"],
                "company": listing["company"], "url": url if len(url) <= 200 else "",
            })
            if imported.is_valid():
                return review(request, imported, job_key=job_key)
        except JobURLUnavailable as error:
            message = str(error) or "Could not read the posting. Paste its job description below."
            job_url.add_error("url", message)
        else:
            job_url.add_error("url", "Could not read the posting. Paste its job description below.")
    cache_role, cache_market, query, market = search_cache_keys(
        profile.role, profile.market, profile.custom_role, profile.custom_market,
        profile.experience_level, profile.employment_type,
    )
    indeed_host = INDEED_HOSTS.get(market, "www.indeed.com")
    cache = JobSearchCache.objects.filter(role=cache_role, market=cache_market).first()
    has_results = bool(usable(cache))
    docs = _profile_documents(request.user)
    has_profile_text = bool(profile.resume.strip() or profile.skills.strip())
    return render(request, "home.html", {
        "listing_cache": cache, "has_results": has_results,
        "listings": ranked_jobs(
            request.user,
            cache.jobs,
            profile=profile,
            use_resume=profile.search_with_resume,
        ) if has_results else [],
        "search_error": (cache.error if cache and cache.error else
                         MISSING_KEY if not settings.JSEARCH_API_KEY and not settings.ENABLE_FREE_JOB_FEEDS else ""),
        "search": search, "role_options": list(ROLES.values()), "market_options": MARKETS,
        "job": job, "job_url": job_url,
        "evidence_count": len(profile_evidence),
        "resume_ranked": bool(profile.search_with_resume and has_profile_text),
        "resume_doc": docs.get("resume"),
        "has_profile_text": has_profile_text,
        "indeed_url": f"https://{indeed_host}/jobs?" + urlencode({"q": query, "l": market}),
        "linkedin_search_url": "https://www.linkedin.com/jobs/search/?" +
                        urlencode({"keywords": query, "location": market}),
        "history": Analysis.objects.filter(user=request.user).order_by("-created"),
        "notice": notice,
    })


@login_required
def profile_view(request):
    profile, _ = Profile.objects.get_or_create(user=request.user)
    profile_form = ProfileForm(
        request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None,
        initial={
            "linkedin_url": profile.linkedin_url,
            "github_url": profile.github_url,
        },
    )
    if request.method == "POST" and profile_form.is_valid():
        previous_digest = profile_digest(profile)
        data = profile_form.cleaned_data
        resume_upload = data["resume_file"]
        profile.linkedin_url = data["linkedin_url"]
        profile.github_url = data["github_url"]
        fields = ["linkedin_url", "github_url"]
        if resume_upload:
            profile.resume = resume_upload["text"]
            fields.append("resume")
        new_digest = profile_digest(profile)
        content_changed = new_digest != previous_digest
        if content_changed:
            profile.ai_evidence = {}
            profile.evidence_digest = ""
            fields.extend(["ai_evidence", "evidence_digest"])
        with transaction.atomic():
            profile.save(update_fields=fields)
            if resume_upload:
                _save_document(request.user, "resume", resume_upload)
            elif data["remove_resume_file"]:
                ProfileDocument.objects.filter(user=request.user, kind="resume").delete()
        if rag.is_configured():
            if resume_upload:
                rag.sync_resume(profile, upload_info=resume_upload)
            elif data["remove_resume_file"] and not profile.resume.strip():
                rag.clear_resume(profile)
        if content_changed:
            _, extract_notice = _safe_profile_evidence(request, profile, refresh=True)
            if extract_notice:
                request.session["notice"] = f"Profile saved. {extract_notice}"
            elif resume_upload and resume_upload.get("truncated"):
                request.session["notice"] = (
                    f"Profile saved. Your uploaded file exceeded {MAX_SOURCE_CHARS:,} characters; "
                    f"only the first {MAX_SOURCE_CHARS:,} characters are used for AI matching."
                )
            else:
                request.session["notice"] = "Profile saved."
        elif resume_upload and resume_upload.get("truncated"):
            request.session["notice"] = (
                f"Profile saved. Your uploaded file exceeded {MAX_SOURCE_CHARS:,} characters; "
                f"only the first {MAX_SOURCE_CHARS:,} characters are used for AI matching."
            )
        else:
            request.session["notice"] = "Profile saved."
        return redirect("profile")

    connections = {item.provider: item for item in Connection.objects.filter(user=request.user)}
    docs = _profile_documents(request.user)
    notice = request.session.pop("notice", "")
    profile_evidence, evidence_notice = _safe_profile_evidence(request, profile)
    if evidence_notice and not notice:
        notice = evidence_notice
    confirmed_skills = _confirmed_skills(profile)
    confirmed_keys = {skill.casefold() for skill in confirmed_skills}
    raw_public = request.session.get("public_github_skills", {}).get(profile.github_url, {})
    public_github_skills = {
        skill: repos for skill, repos in raw_public.items() if skill.casefold() not in confirmed_keys
    }
    github_conn = connections.get("github")
    github_suggestions = {
        skill: repos for skill, repos in (github_conn.suggestions if github_conn else {}).items()
        if skill.casefold() not in confirmed_keys
    }
    return render(request, "profile.html", {
        "profile_form": profile_form,
        "evidence": profile_evidence,
        "confirmed_skills": confirmed_skills,
        "resume_doc": docs.get("resume"),
        "has_resume_text": bool(profile.resume.strip()),
        "github": github_conn,
        "github_suggestions": github_suggestions,
        "linkedin": connections.get("linkedin"),
        "github_configured": bool(settings.GITHUB_CLIENT_ID and settings.GITHUB_CLIENT_SECRET),
        "linkedin_configured": bool(settings.LINKEDIN_CLIENT_ID and settings.LINKEDIN_CLIENT_SECRET),
        "github_url": profile.github_url,
        "public_github_skills": public_github_skills,
        "linkedin_url": profile.linkedin_url,
        "notice": notice,
    })


@login_required
@require_POST
def remove_resume(request):
    with transaction.atomic():
        profile = get_object_or_404(Profile.objects.select_for_update(), user=request.user)
        ProfileDocument.objects.filter(user=request.user, kind="resume").delete()
        profile.resume = ""
        profile.ai_evidence = {}
        profile.evidence_digest = ""
        profile.save(update_fields=["resume", "ai_evidence", "evidence_digest"])
    if rag.is_configured():
        rag.clear_resume(profile)
    if profile.skills.strip():
        _safe_profile_evidence(request, profile, refresh=True)
    request.session["notice"] = "Resume removed."
    return redirect("profile")


@login_required
def download_document(request, kind):
    if kind != "resume":
        raise Http404
    doc = get_object_or_404(ProfileDocument, user=request.user, kind=kind)
    response = HttpResponse(bytes(doc.data), content_type=doc.content_type)
    safe_name = re.sub(r'[^a-zA-Z0-9._ -]+', "_", doc.filename).strip(" .") or f"{kind}.pdf"
    response["Content-Disposition"] = f'attachment; filename="{safe_name}"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


def review(request, job, *, submitted=False, job_key=""):
    description = job.cleaned_data["description"]
    digest = sha256(description.encode()).hexdigest()
    salt = f"requirements-review:{request.user.pk}"
    token = request.POST.get("extraction", "")
    error = ""
    status = 200
    if submitted:
        rows = []
        try:
            extraction = signing.loads(token, salt=salt, max_age=3600)
            if extraction["digest"] == digest:
                rows = extraction["rows"]
                job_key = extraction.get("job_key", "")
        except signing.BadSignature:
            pass
    else:
        if not allow_request(request.user.pk, "extract"):
            rows = []
            error = "Too many AI extraction requests right now. Please wait a few minutes and try again."
            status = 429
        else:
            try:
                rows = extract_requirements(description)
            except AIUnavailableError:
                rows = []
                error = (
                    "AI requirement extraction is temporarily unavailable. "
                    "Add the requirements manually below or try again shortly."
                )
        token = signing.dumps(
            {"digest": digest, "rows": rows, "job_key": job_key}, salt=salt, compress=True,
        )
    quotes = {row["skill"].casefold(): row["quote"] for row in rows}
    text = "\n".join(f"{row['level']} | {row['skill']}" for row in rows)
    if submitted:
        text = request.POST.get("requirements", "")
        parsed_rows = {}
        for line in text.splitlines():
            if not line.strip():
                continue
            level, _, skill = (part.strip() for part in line.partition("|"))
            if level not in {"Required", "Preferred", "Unspecified"} or not skill or len(skill) > 100:
                error = "Use one requirement per line in the format shown."
                break
            key = skill.casefold()
            parsed_rows[key] = {"skill": skill, "level": level, "quote": quotes.get(key, "")}
        if len(text) > 10000 or len(parsed_rows) > 100:
            error = "Enter up to 100 requirements within 10,000 characters."
        if not parsed_rows and not error:
            error = "Add a requirement or paste a description with more detail."
        if not error and not allow_request(request.user.pk, "compare"):
            error = "Too many AI matching requests right now. Please wait a few minutes and try again."
            status = 429
        if not error:
            profile, _ = Profile.objects.get_or_create(user=request.user)
            try:
                result = compare(parsed_rows.values(), profile)
            except AIUnavailableError:
                error = "AI skill matching is temporarily unavailable. Please try again shortly."
                status = 503
            else:
                analysis = Analysis.objects.create(
                    user=request.user, job_key=job_key, **job.cleaned_data, result=result,
                )
                if rag.is_configured():
                    rag.index_analysis(profile, analysis)
                return redirect("analysis", pk=analysis.pk)
    return render(
        request, "review.html",
        {"job": job, "requirements": text, "error": error, "extraction": token},
        status=status,
    )


@login_required
@require_POST
def analyze(request):
    job = JobForm(request.POST)
    if not job.is_valid():
        return render(request, "review.html", {
            "job": job, "requirements": request.POST.get("requirements", ""),
            "extraction": request.POST.get("extraction", ""),
        }, status=400)
    return review(request, job, submitted=True)


@login_required
def analysis(request, pk):
    item = get_object_or_404(Analysis, pk=pk, user=request.user)
    notice = request.session.pop("notice", "")
    return render(request, "analysis.html", {"item": item, "notice": notice})


@login_required
@require_POST
def rerun(request, pk):
    item = get_object_or_404(Analysis, pk=pk, user=request.user)
    if not allow_request(request.user.pk, "compare"):
        request.session["notice"] = "Too many AI matching requests right now. Please wait a few minutes and try again."
        return redirect("analysis", pk=item.pk)
    profile, _ = Profile.objects.get_or_create(user=request.user)
    try:
        result = compare(item.result["rows"], profile)
    except AIUnavailableError:
        request.session["notice"] = "AI skill matching is temporarily unavailable. Please try again shortly."
        return redirect("analysis", pk=item.pk)
    updated = Analysis.objects.create(
        user=request.user, title=item.title, company=item.company, url=item.url,
        description=item.description, job_key=item.job_key, result=result,
    )
    if rag.is_configured():
        rag.index_analysis(profile, updated)
    return redirect("analysis", pk=updated.pk)


@login_required
@require_POST
def delete_analysis(request, pk):
    item = get_object_or_404(Analysis, pk=pk, user=request.user)
    if item.rag_doc_id:
        profile = Profile.objects.filter(user=request.user).first()
        if profile:
            rag.delete_document(profile, item.rag_doc_id)
    item.delete()
    request.session["notice"] = "Analysis removed from history."
    return redirect("home")


@login_required
def export_analysis(request, pk):
    item = get_object_or_404(Analysis, pk=pk, user=request.user)
    title = item.title or "Job skill comparison"
    lines = [f"# {title}"]
    if item.company:
        lines.append(f"\n**Company:** {item.company}")
    if item.url:
        lines.append(f"\n**Listing:** {item.url}")
    total = item.result.get("total", 0)
    matched = item.result.get("matched", 0)
    if total:
        pct = round((matched / total) * 100)
        lines.append(f"\n**Required-skill coverage:** {matched} of {total} ({pct}%)")
    else:
        lines.append("\n**Required-skill coverage:** No required skills listed.")
    lines.extend([
        "",
        "| Skill | Requirement | Status | Evidence / Reasoning |",
        "| --- | --- | --- | --- |",
    ])
    for row in item.result.get("rows", []):
        sources = ", ".join(row.get("sources") or [])
        status = f"Matched ({sources})" if sources else "No evidence found"
        detail_parts = []
        if row.get("match_reason"):
            detail_parts.append(row["match_reason"])
        if row.get("evidence_quote"):
            detail_parts.append(f'"{row["evidence_quote"]}"')
        detail = " — ".join(detail_parts).replace("|", "\\|").replace("\n", " ")
        skill = row.get("skill", "").replace("|", "\\|")
        lines.append(f"| {skill} | {row.get('level', '')} | {status} | {detail} |")
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "analysis"
    response = HttpResponse("\n".join(lines) + "\n", content_type="text/markdown; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{slug[:50]}.md"'
    return response


def provider_client(provider):
    if provider not in {"github", "linkedin"}:
        raise Http404
    return oauth.create_client(provider)


@login_required
@require_POST
def connect(request, provider):
    client = provider_client(provider)
    if not client.client_id or not client.client_secret:
        request.session["notice"] = f"{provider.title()} connection is unavailable until configured."
        return redirect("profile")
    callback = request.build_absolute_uri(reverse("callback", args=[provider]))
    try:
        return client.authorize_redirect(request, callback)
    except (OAuthError, requests.RequestException):
        request.session["notice"] = "The provider is unavailable. Try again shortly."
        return redirect("profile")


def _authorize_linkedin(client, request):
    # LinkedIn OpenID Connect omits the nonce claim from its id_token.
    # Enforce CSRF state verification, exchange the code, and validate the
    # ID token signature/iss/aud/exp via JWKS without requiring nonce.
    error = request.GET.get("error")
    if error:
        raise OAuthError(error=error, description=request.GET.get("error_description"))
    state = request.GET.get("state")
    code = request.GET.get("code")
    state_data = client.framework.get_state_data(request.session, state)
    client.framework.clear_state_data(request.session, state)
    if not state or not state_data:
        raise OAuthError(error="mismatching_state", description="Invalid OAuth state.")
    params = client._format_state_params(state_data, {"code": code, "state": state})
    token = client.fetch_access_token(**params)
    if "id_token" in token:
        token["userinfo"] = client.parse_id_token(token, nonce=None, leeway=120)
    return token


@login_required
def callback(request, provider):
    client = provider_client(provider)
    try:
        if provider == "linkedin":
            token = _authorize_linkedin(client, request)
        else:
            token = client.authorize_access_token(request)
        suggestions = {}
        if provider == "github":
            remote = github_profile(client, token)
            subject, name = str(remote["id"]), remote["login"]
            try:
                suggestions = github_evidence(name)
            except (requests.RequestException, AIUnavailableError):
                request.session["notice"] = "GitHub linked. AI repository skill analysis is temporarily unavailable."
        else:
            remote = token.get("userinfo") or client.userinfo(token=token)
            subject, name = remote["sub"], remote.get("name") or "LinkedIn account"
        Connection.objects.update_or_create(
            user=request.user, provider=provider,
            defaults={"subject": subject, "name": name[:255], "suggestions": suggestions},
        )
    except IntegrityError:
        request.session["notice"] = "That provider account is already linked."
    except (OAuthError, JoseError, requests.RequestException, ValueError, KeyError) as error:
        logger.warning("%s OAuth callback failed (%s): %s", provider, type(error).__name__, error)
        request.session["notice"] = "Connection could not be completed. You can retry or continue."
    return redirect("profile")


@login_required
@require_POST
def disconnect(request, provider):
    provider_client(provider)
    Connection.objects.filter(user=request.user, provider=provider).delete()
    return redirect("profile")


@login_required
@require_POST
def delete_account(request):
    if request.POST.get("confirm") != "on":
        return redirect("profile")
    with transaction.atomic():
        request.user.delete()
    logout(request)
    return redirect("login")


@login_required
def job_detail(request, cache_id, job_key):
    cache = get_object_or_404(JobSearchCache, pk=cache_id)
    listing = next((job for job in cache.jobs if job["key"] == job_key), None) if usable(cache) else None
    if listing is None:
        raise Http404("This listing is no longer in the cached search results.")
    form = JobForm({
        "title": listing["title"], "company": listing["company"],
        "description": listing["description"],
        "url": listing["url"] if len(listing["url"]) <= 200 else "",
    })
    can_analyze = form.is_valid()
    if "url" in form.errors:
        form = JobForm({**form.data, "url": ""})
        can_analyze = form.is_valid()
    if request.method == "POST" and can_analyze:
        return review(request, form, job_key=listing["key"])
    return render(request, "job_detail.html", {"listing": listing, "can_analyze": can_analyze})


@login_required
@require_POST
def import_github(request):
    profile = get_object_or_404(Profile, user=request.user)
    if profile.github_url:
        if not allow_request(request.user.pk, "github_import"):
            request.session["notice"] = "Too many GitHub imports right now. Please wait a few minutes and try again."
            return redirect("profile")
        username = profile.github_url.rsplit("/", 1)[-1]
        try:
            suggestions = github_evidence(username)
        except requests.RequestException:
            request.session["notice"] = "Could not load public GitHub repositories. Check the profile URL or try again later."
        except AIUnavailableError:
            request.session["notice"] = "AI GitHub skill extraction is temporarily unavailable. Please try again shortly."
        else:
            request.session["public_github_skills"] = {profile.github_url: suggestions}
            if not suggestions:
                request.session["notice"] = "No skills were found in the public repositories."
    return redirect("profile")


@login_required
@require_POST
def confirm_github_skills(request):
    source = request.POST.get("source", "public")
    with transaction.atomic():
        profile = get_object_or_404(Profile.objects.select_for_update(), user=request.user)
        if source == "oauth":
            connection = Connection.objects.filter(user=request.user, provider="github").first()
            suggestions = connection.suggestions if connection else {}
        else:
            suggestions = request.session.get("public_github_skills", {}).get(profile.github_url, {})
        selected = set(request.POST.getlist("github_skills"))
        current = profile.skills.splitlines()
        confirmed = {skill.strip().casefold() for skill in current if skill.strip()}
        additions = [skill for skill in suggestions if skill in selected and skill.casefold() not in confirmed]
        if additions:
            updated = "\n".join(current + additions)
            if len(updated) > 5000:
                request.session["notice"] = "Your confirmed skills are full. Remove unused skills and try again."
            else:
                profile.skills = updated
                profile.ai_evidence = {}
                profile.evidence_digest = ""
                profile.save(update_fields=["skills", "ai_evidence", "evidence_digest"])
                if source != "oauth":
                    added_keys = {skill.casefold() for skill in additions}
                    remaining = {
                        skill: repos for skill, repos in suggestions.items()
                        if skill.casefold() not in added_keys
                    }
                    request.session["public_github_skills"] = {profile.github_url: remaining}
                request.session["notice"] = "Selected GitHub skills added to your profile."
    return redirect("profile")


@login_required
@require_POST
def remove_github_skill(request):
    target = request.POST.get("skill", "").strip()
    if target:
        with transaction.atomic():
            profile = get_object_or_404(Profile.objects.select_for_update(), user=request.user)
            kept = [
                line.strip() for line in (profile.skills or "").splitlines()
                if line.strip() and line.strip().casefold() != target.casefold()
            ]
            updated = "\n".join(kept)
            if updated != profile.skills:
                profile.skills = updated
                profile.ai_evidence = {}
                profile.evidence_digest = ""
                profile.save(update_fields=["skills", "ai_evidence", "evidence_digest"])
                request.session["notice"] = f"Removed {target} from confirmed GitHub skills."
    return redirect("profile")


@login_required
@require_POST
def help_chat(request):
    question = request.POST.get("question", "").strip()
    if not question or len(question) > 250:
        return JsonResponse({"error": "Enter a question up to 250 characters."}, status=400)
    if not allow_request(request.user.pk, "help_chat"):
        return JsonResponse({"error": "Too many help requests. Please wait a minute."}, status=429)
    raw_history = request.POST.get("history", "")
    history = []
    if raw_history and len(raw_history) <= 10000:
        try:
            history = json.loads(raw_history)
        except ValueError:
            history = []
    use_resume = request.POST.get("use_resume", "1") != "0"
    answer = None
    source = "nvidia"
    if use_resume and rag.is_configured():
        profile, _ = Profile.objects.get_or_create(user=request.user)
        answer = rag.ask_rag_chat(profile, question)
        if answer:
            source = "rag"
    if not answer:
        answer = answer_question(question, history=history)
    return JsonResponse({"answer": answer, "source": source}, status=200 if answer else 503)


@login_required
@require_POST
def help_chat_clear(request):
    profile = Profile.objects.filter(user=request.user).first()
    if profile and rag.is_configured():
        rag.clear_rag_chat(profile)
    return JsonResponse({"cleared": True})
