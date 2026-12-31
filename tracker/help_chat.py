import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

HELP_CONTEXT = (
    "You are Fitjectory's help assistant. Answer only questions about using Fitjectory. "
    "Give concise plain-text instructions. If the help information does not answer the question, "
    "say so. You have no access to the user's account or data. "
    "Job search: Choose a preset role or enter any custom role, choose a market or enter any custom location, "
    "and click Search jobs. Open a listing and click "
    "Find Skill Gaps, or paste a listing URL or job description into Analyze a job. "
    "Profile: Open Your profile to upload a text-based PDF or DOCX resume up to 5 MB. "
    "Save a GitHub profile URL to find public repository skills, then confirm suggestions to add them. "
    "Link your GitHub and LinkedIn accounts under Connected accounts. "
    "Matching: Review and save extracted requirements. The score is the percentage of required "
    "skills supported by profile evidence. Open past comparisons in Analysis history to rerun, "
    "export as Markdown, or delete them."
)

MAX_HISTORY_TURNS = 6
MAX_HISTORY_CONTENT = 500


def sanitize_history(raw_history):
    if not isinstance(raw_history, list):
        return []
    messages = []
    for item in raw_history[-MAX_HISTORY_TURNS:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role in {"user", "assistant"} and isinstance(content, str):
            text = content.strip()[:MAX_HISTORY_CONTENT]
            if text:
                messages.append({"role": role, "content": text})
    return messages


def answer_question(question, history=None):
    if not settings.NVIDIA_API_KEY:
        return None
    messages = [
        {"role": "system", "content": HELP_CONTEXT},
        *sanitize_history(history),
        {"role": "user", "content": question},
    ]
    try:
        response = requests.post(
            "https://integrate.api.nvidia.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {settings.NVIDIA_API_KEY}"},
            json={
                "model": settings.NVIDIA_CHAT_MODEL,
                "messages": messages,
                "stream": False,
                "max_tokens": 1024,
            },
            timeout=(4, 25),
            allow_redirects=False,
        )
        response.raise_for_status()
        payload = response.json()
        answer = payload["choices"][0]["message"]["content"]
        usage = payload.get("usage") if isinstance(payload, dict) else None
        if isinstance(usage, dict):
            logger.info(
                "NVIDIA help chat completed (model=%s, prompt_tokens=%s, output_tokens=%s, total_tokens=%s)",
                settings.NVIDIA_CHAT_MODEL,
                usage.get("prompt_tokens"),
                usage.get("completion_tokens"),
                usage.get("total_tokens"),
            )
        else:
            logger.info("NVIDIA help chat completed (model=%s)", settings.NVIDIA_CHAT_MODEL)
    except (requests.RequestException, ValueError, TypeError, KeyError, IndexError) as error:
        status = getattr(getattr(error, "response", None), "status_code", None)
        logger.warning("NVIDIA help chat unavailable (%s, status=%s)", type(error).__name__, status)
        return None
    if isinstance(answer, str):
        return answer.strip()[:2000] or None
    return None
