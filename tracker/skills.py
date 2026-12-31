from hashlib import sha256

from tracker.gemini import MAX_SOURCE_CHARS, compare_skills, extract_profile_evidence
from tracker import rag

VERSION = 5


def profile_sources(profile):
    return {
        "Resume": profile.resume or "",
        "Confirmed profile skill": profile.skills or "",
    }


def profile_digest(profile):
    sources = profile_sources(profile)
    hasher = sha256()
    hasher.update(f"v{VERSION}\0".encode("utf-8"))
    for label, content in sources.items():
        hasher.update(label.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(content.strip().encode("utf-8"))
        hasher.update(b"\0")
    return hasher.hexdigest()


def evidence(profile, *, refresh=False):
    sources = profile_sources(profile)
    if not any(content.strip() for content in sources.values()):
        if profile.pk and (profile.ai_evidence or profile.evidence_digest):
            profile.ai_evidence = {}
            profile.evidence_digest = ""
            profile.save(update_fields=["ai_evidence", "evidence_digest"])
        return {}

    digest = profile_digest(profile)
    if not refresh and profile.evidence_digest == digest and isinstance(profile.ai_evidence, dict):
        return profile.ai_evidence

    extracted = extract_profile_evidence(sources)
    if profile.pk:
        profile.ai_evidence = extracted
        profile.evidence_digest = digest
        profile.save(update_fields=["ai_evidence", "evidence_digest"])
    return extracted


def compare(rows, profile):
    rows_list = list(rows)
    sources = profile_sources(profile)
    if rows_list and rag.is_configured() and profile.rag_resume_doc_id:
        query = ", ".join(row["skill"] for row in rows_list[:50])
        rag_context = rag.retrieve_resume_context(profile, query, k=6)
        if rag_context:
            base_resume = sources["Resume"].strip()
            if not base_resume:
                sources["Resume"] = rag_context
            elif len(base_resume) >= MAX_SOURCE_CHARS or any(
                chunk not in base_resume for chunk in rag_context.split("\n\n---\n\n")
            ):
                # Combine top resume text with unique retrieved chunks (covers content > 25k chars).
                sources["Resume"] = (
                    f"{base_resume[:12000]}\n\n[Retrieved Resume Context]\n{rag_context}"
                )[:MAX_SOURCE_CHARS]
    matches = compare_skills(rows_list, sources)
    ranked = []
    for idx, row in enumerate(rows_list):
        info = matches.get(idx, {})
        ranked.append({
            **row,
            "sources": info.get("sources", []),
            "match_reason": info.get("reason", ""),
            "evidence_quote": info.get("evidence_quote", ""),
        })
    order = {"Required": 0, "Preferred": 1, "Unspecified": 2}
    ranked.sort(key=lambda row: (order[row["level"]], bool(row["sources"]), row["skill"]))
    required = [row for row in ranked if row["level"] == "Required"]
    return {
        "rows": ranked,
        "total": len(required),
        "matched": sum(bool(row["sources"]) for row in required),
        "version": VERSION,
    }
