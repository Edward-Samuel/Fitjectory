import json
import logging
import uuid

import requests
from django.conf import settings
from django.core.cache import cache as django_cache

logger = logging.getLogger(__name__)

MAX_RAG_CONTEXT_CHARS = 18000
MAX_RAG_ANSWER_CHARS = 2000


def is_configured():
    return bool(settings.RAG_API_BASE_URL)


def _headers():
    headers = {}
    if settings.RAG_API_KEY:
        headers["X-API-Key"] = settings.RAG_API_KEY
    return headers


def _url(path):
    return f"{settings.RAG_API_BASE_URL}{path}"


def ensure_rag_user(profile):
    if profile.rag_user_id:
        return profile.rag_user_id
    rag_user_id = f"st_{uuid.uuid4().hex}"
    profile.rag_user_id = rag_user_id
    if profile.pk:
        profile.save(update_fields=["rag_user_id"])
    return rag_user_id


def delete_document(profile, doc_id):
    if not is_configured() or not profile.rag_user_id or not doc_id:
        return False
    try:
        response = requests.delete(
            _url(f"/documents/{profile.rag_user_id}/{doc_id}"),
            headers=_headers(),
            timeout=(3, 15),
            allow_redirects=False,
        )
        return response.status_code in {200, 404}
    except requests.RequestException as error:
        logger.warning("RAG document delete failed (%s)", type(error).__name__)
        return False


def sync_resume(profile, *, text="", upload_info=None):
    """Index the user's resume (full binary file or pasted text) in RAG and replace old vectors."""
    if not is_configured():
        return ""
    rag_user_id = ensure_rag_user(profile)
    old_doc_id = profile.rag_resume_doc_id
    new_doc_id = ""
    try:
        if upload_info and upload_info.get("data"):
            response = requests.post(
                _url("/ingest/file"),
                data={"user_id": rag_user_id},
                files={
                    "file": (
                        upload_info["filename"],
                        upload_info["data"],
                        upload_info["content_type"],
                    )
                },
                headers=_headers(),
                timeout=(5, 45),
                allow_redirects=False,
            )
            response.raise_for_status()
            new_doc_id = str(response.json().get("doc_id") or "")[:128]
        elif text.strip():
            response = requests.post(
                _url("/ingest/text"),
                json={
                    "user_id": rag_user_id,
                    "text": text,
                    "label": "Resume",
                },
                headers=_headers(),
                timeout=(5, 45),
                allow_redirects=False,
            )
            response.raise_for_status()
            new_doc_id = str(response.json().get("doc_id") or "")[:128]
    except (requests.RequestException, ValueError, TypeError) as error:
        logger.warning("RAG resume indexing failed (%s)", type(error).__name__)
        return ""

    if old_doc_id and old_doc_id != new_doc_id:
        delete_document(profile, old_doc_id)

    profile.rag_resume_doc_id = new_doc_id
    if profile.pk:
        profile.save(update_fields=["rag_resume_doc_id"])
    logger.info("RAG resume indexed (doc_id=%s)", new_doc_id)
    return new_doc_id


def clear_resume(profile):
    if not profile.rag_resume_doc_id:
        return
    delete_document(profile, profile.rag_resume_doc_id)
    profile.rag_resume_doc_id = ""
    if profile.pk:
        profile.save(update_fields=["rag_resume_doc_id"])


def index_analysis(profile, analysis):
    """Store a compact text summary of a job skill-gap analysis in the user's RAG namespace."""
    if not is_configured():
        return ""
    rag_user_id = ensure_rag_user(profile)
    title = analysis.title or "Untitled job"
    total = analysis.result.get("total", 0)
    matched = analysis.result.get("matched", 0)
    lines = [
        f"Job Analysis: {title}",
        f"Company: {analysis.company or 'Unspecified'}",
        f"Date: {analysis.created.date().isoformat() if analysis.created else 'Unknown'}",
        f"Required-skill match: {matched} of {total}",
        "",
        "Skills Breakdown:",
    ]
    for row in analysis.result.get("rows", []):
        status = "Matched" if row.get("sources") else "Missing"
        reason = f" — {row['match_reason']}" if row.get("match_reason") else ""
        lines.append(f"- {row.get('skill', '')} ({row.get('level', '')}): {status}{reason}")
    if analysis.description:
        lines.extend(["", "Job Description Excerpt:", analysis.description[:4000]])

    label = f"Analysis: {title}"[:120]
    try:
        response = requests.post(
            _url("/ingest/text"),
            json={
                "user_id": rag_user_id,
                "text": "\n".join(lines),
                "label": label,
            },
            headers=_headers(),
            timeout=(5, 45),
            allow_redirects=False,
        )
        response.raise_for_status()
        doc_id = str(response.json().get("doc_id") or "")[:128]
    except (requests.RequestException, ValueError, TypeError) as error:
        logger.warning("RAG analysis indexing failed (%s)", type(error).__name__)
        return ""

    if doc_id and analysis.pk:
        analysis.rag_doc_id = doc_id
        analysis.save(update_fields=["rag_doc_id"])
    logger.info("RAG analysis indexed (doc_id=%s)", doc_id)
    return doc_id


def retrieve_resume_context(profile, query, *, k=6):
    """Retrieve top-k semantically relevant chunks from the user's RAG namespace."""
    if not is_configured() or not profile.rag_user_id or not query.strip():
        return ""
    try:
        response = requests.post(
            _url("/documents/retrieve"),
            json={"user_id": profile.rag_user_id, "query": query[:2000], "k": max(1, min(int(k), 12))},
            headers=_headers(),
            timeout=(3, 15),
            allow_redirects=False,
        )
        if response.status_code in {404, 405}:
            return ""
        response.raise_for_status()
        chunks = response.json().get("chunks")
        if not isinstance(chunks, list):
            return ""
        texts = [
            chunk.get("text", "").strip()
            for chunk in chunks
            if isinstance(chunk, dict) and isinstance(chunk.get("text"), str) and chunk.get("text", "").strip()
        ]
        logger.info("RAG retrieved %d chunk(s)", len(texts))
        return "\n\n---\n\n".join(texts)[:MAX_RAG_CONTEXT_CHARS]
    except (requests.RequestException, ValueError, TypeError) as error:
        logger.warning("RAG retrieval unavailable (%s)", type(error).__name__)
        return ""


def _ensure_session(profile):
    if profile.rag_session_id and profile.rag_session_id.startswith(profile.rag_user_id):
        return profile.rag_session_id
    response = requests.post(
        _url("/history/sessions"),
        json={"user_id": profile.rag_user_id},
        headers=_headers(),
        timeout=(3, 15),
        allow_redirects=False,
    )
    response.raise_for_status()
    session_id = str(response.json().get("session_id") or "")[:128]
    if not session_id:
        raise ValueError("Missing session_id from RAG service")
    profile.rag_session_id = session_id
    if profile.pk:
        profile.save(update_fields=["rag_session_id"])
    return session_id


def ask_rag_chat(profile, question):
    """Query the RAG chatbot SSE endpoint and return the assembled plain-text answer."""
    if not is_configured():
        return None
    cooldown_key = "rag-chat-cooldown"
    if django_cache.get(cooldown_key):
        return None
    try:
        rag_user_id = ensure_rag_user(profile)
        session_id = _ensure_session(profile)
        response = requests.post(
            _url("/chat/stream"),
            json={
                "user_id": rag_user_id,
                "session_id": session_id,
                "message": question,
            },
            headers=_headers(),
            timeout=(4, 18),
            stream=True,
            allow_redirects=False,
        )
        response.raise_for_status()
        tokens = []
        with response:
            for raw_line in response.iter_lines(decode_unicode=True):
                if not raw_line or not raw_line.startswith("data:"):
                    continue
                payload_text = raw_line[5:].strip()
                if not payload_text:
                    continue
                payload = json.loads(payload_text)
                if payload.get("error"):
                    logger.warning("RAG stream returned error")
                    return None
                if token := payload.get("token"):
                    tokens.append(str(token))
                if payload.get("done"):
                    break
        answer = "".join(tokens).strip()[:MAX_RAG_ANSWER_CHARS]
        if answer:
            logger.info("RAG chat completed (chars=%d)", len(answer))
        return answer or None
    except (requests.RequestException, ValueError, TypeError) as error:
        logger.warning("RAG chat unavailable (%s)", type(error).__name__)
        django_cache.set(cooldown_key, 1, timeout=60)
        return None


def clear_rag_chat(profile):
    if not is_configured() or not profile.rag_user_id or not profile.rag_session_id:
        return False
    try:
        response = requests.post(
            _url("/history/clear"),
            json={"user_id": profile.rag_user_id, "session_id": profile.rag_session_id},
            headers=_headers(),
            timeout=(3, 10),
            allow_redirects=False,
        )
        return response.status_code == 200
    except requests.RequestException as error:
        logger.warning("RAG chat clear failed (%s)", type(error).__name__)
        return False
