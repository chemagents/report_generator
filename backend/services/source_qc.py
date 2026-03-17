import re


REVIEWABLE_STATUSES = {"accepted", "warning", "needs_review", "rejected"}
SYNTHESIS_READY_STATUSES = {"accepted", "warning"}
TOKEN_RE = re.compile(r"[A-Za-z\u0400-\u04FF0-9]{4,}")
PLACEHOLDER_PATTERNS = (
    ("entity_placeholder", re.compile(r"entity\[", re.IGNORECASE), "needs_review"),
    ("provider_turn_marker", re.compile(r"turn\d+(?:search|view|news)\d+", re.IGNORECASE), "needs_review"),
    ("inline_cite_marker", re.compile(r"\[cite:[^\]]+\]", re.IGNORECASE), "needs_review"),
    ("critique_block", re.compile(r"===\s*[^\n]*(?:critique|kritika)", re.IGNORECASE), "needs_review"),
    ("material_placeholder", re.compile(r"material\s+\d+\s+of\s+\d+", re.IGNORECASE), "warning"),
)


def _tokenize(text: str) -> set[str]:
    return {token.lower() for token in TOKEN_RE.findall(text) if len(token) >= 4}


def _count_cyrillic(text: str) -> int:
    return sum(1 for char in text if 0x0400 <= ord(char) <= 0x04FF)


def _count_latin(text: str) -> int:
    return sum(1 for char in text if "a" <= char.lower() <= "z")


def _issue(code: str, severity: str, message: str, **details) -> dict[str, object]:
    payload: dict[str, object] = {
        "code": code,
        "severity": severity,
        "message": message,
    }
    if details:
        payload["details"] = details
    return payload


def _topic_status(overlap_count: int, overlap_ratio: float, severe_relevance_issue: bool) -> str:
    if severe_relevance_issue:
        return "needs_review"
    if overlap_count >= 4 or overlap_ratio >= 0.1:
        return "accepted"
    if overlap_count >= 2 or overlap_ratio >= 0.05:
        return "warning"
    return "needs_review"


def _overall_status(issues: list[dict]) -> str:
    severities = {issue["severity"] for issue in issues}
    if "rejected" in severities:
        return "rejected"
    if "needs_review" in severities:
        return "needs_review"
    if "warning" in severities:
        return "warning"
    return "accepted"


def evaluate_source_qc(
    *,
    project_theme: str,
    question_text: str,
    source_type: str,
    clean_body_text: str,
    source_graph: dict | None,
    duplicate_result_ids: list[int] | None = None,
) -> dict:
    body_text = (clean_body_text or "").strip()
    source_graph = source_graph or {}
    segments = source_graph.get("segments") or []
    mentions = source_graph.get("mentions") or []
    sources = source_graph.get("sources") or []
    duplicate_result_ids = duplicate_result_ids or []

    char_count = len(body_text)
    word_count = len(body_text.split())
    segment_count = len(segments)
    linked_sources = [source for source in sources if source.get("primary_url")]
    cited_segment_count = len({mention.get("segment_index") for mention in mentions if mention.get("segment_index") is not None})
    project_tokens = _tokenize(project_theme)
    question_tokens = _tokenize(question_text)
    body_tokens = _tokenize(body_text)
    query_tokens = project_tokens | question_tokens
    overlap_tokens = sorted(query_tokens & body_tokens)
    overlap_count = len(overlap_tokens)
    overlap_ratio = overlap_count / max(len(query_tokens), 1)
    cyrillic_chars = _count_cyrillic(body_text)
    latin_chars = _count_latin(body_text)
    cyrillic_ratio = cyrillic_chars / max(cyrillic_chars + latin_chars, 1)

    issues: list[dict] = []
    placeholder_hits: list[str] = []

    if duplicate_result_ids:
        issues.append(
            _issue(
                "duplicate_exact",
                "rejected",
                "Exact duplicate of another research result in this project.",
                duplicate_result_ids=duplicate_result_ids,
            )
        )

    if char_count < 300 or word_count < 50:
        issues.append(_issue("body_too_short", "rejected", "Research body is too short for synthesis."))
    elif char_count < 1200 or segment_count < 4:
        issues.append(_issue("body_sparse", "warning", "Research body is present but still sparse."))

    if not linked_sources:
        issues.append(_issue("no_linked_sources", "needs_review", "No linked sources were extracted from this result."))
    elif cited_segment_count == 0:
        issues.append(
            _issue(
                "sources_not_mapped_to_body",
                "warning",
                "Sources exist but are not mapped to specific body segments.",
            )
        )

    for code, pattern, severity in PLACEHOLDER_PATTERNS:
        if pattern.search(body_text):
            placeholder_hits.append(code)
            issues.append(_issue(code, severity, f"Potential unresolved generator artifact detected: {code}."))

    severe_relevance_issue = False
    if overlap_count < 2 and char_count >= 800:
        severe_relevance_issue = True
        issues.append(
            _issue(
                "low_relevance",
                "needs_review",
                "Body text has weak lexical overlap with the project theme and question.",
                overlap_tokens=overlap_tokens[:12],
            )
        )
    elif overlap_count < 4:
        issues.append(
            _issue(
                "weak_relevance",
                "warning",
                "Body text only partially overlaps with the project theme and question.",
                overlap_tokens=overlap_tokens[:12],
            )
        )

    if cyrillic_ratio < 0.2 and latin_chars > 200:
        issues.append(
            _issue(
                "language_mismatch",
                "warning",
                "Body text is dominated by non-Cyrillic content and may need review.",
            )
        )

    recommended_status = _overall_status(issues)
    topic_relevance_status = _topic_status(overlap_count, overlap_ratio, severe_relevance_issue)

    return {
        "version": "source_qc_v1",
        "recommended_status": recommended_status,
        "topic_relevance_status": topic_relevance_status,
        "summary": [issue["message"] for issue in issues] or ["Source passes automatic QA checks."],
        "issues": issues,
        "checks": {
            "source_type": source_type,
            "char_count": char_count,
            "word_count": word_count,
            "segment_count": segment_count,
            "linked_source_count": len(linked_sources),
            "cited_segment_count": cited_segment_count,
            "duplicate_result_ids": duplicate_result_ids,
            "placeholder_hits": placeholder_hits,
            "query_token_count": len(query_tokens),
            "overlap_count": overlap_count,
            "overlap_ratio": round(overlap_ratio, 4),
            "cyrillic_ratio": round(cyrillic_ratio, 4),
        },
    }
