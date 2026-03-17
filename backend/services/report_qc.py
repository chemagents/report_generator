import re
from collections import Counter

from services import citations


NUMERIC_CITATION_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
BIBLIOGRAPHY_ITEM_RE = re.compile(r"(?m)^(\d+)\.\s+(.+)$")
TOP_LEVEL_HEADING_RE = re.compile(r"(?m)^##\s+(.+)$")
MARKDOWN_LINK_TARGET_RE = re.compile(r"\]\((https?://[^)\s]+)\)")
HTML_TAG_RE = re.compile(r"</?([A-Za-z0-9]+)(?:\s[^>]*)?>")
PLACEHOLDER_PATTERNS = (
    ("entity_placeholder", re.compile(r"entity\[", re.IGNORECASE)),
    ("provider_turn_marker", re.compile(r"turn\d+(?:search|view|news)\d+", re.IGNORECASE)),
    ("inline_cite_marker", re.compile(r"\[cite:[^\]]+\]", re.IGNORECASE)),
    ("raw_source_id", re.compile(r"\[(?:[^\]]*SRC-[0-9]{3}[^\]]*)\]", re.IGNORECASE)),
    ("material_placeholder", re.compile(r"(?:материал|material)\s+\d+\s+(?:из|of)\s+\d+", re.IGNORECASE)),
    ("critique_block", re.compile(r"(?:self-critique|самокритика|critique)", re.IGNORECASE)),
)
ALLOWED_HTML_TAGS = {"sub", "sup", "br"}
SUPPLEMENTAL_OUTLINE_HEADING_TOKENS = (
    "пробелы данных",
    "следующие исследовательские вопросы",
    "source appendix",
    "приложение с ссылками",
)


def _normalize_heading(value: str) -> str:
    normalized = value.strip().lower()
    normalized = re.sub(r"^\d+[\.)\s-]*", "", normalized)
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized.strip(" :-")


def _extract_outline_headings(outline_text: str) -> list[str]:
    headings = [_normalize_heading(match.group(1)) for match in TOP_LEVEL_HEADING_RE.finditer(outline_text or "")]
    filtered_headings = []
    for heading in headings:
        if not heading:
            continue
        if any(token in heading for token in SUPPLEMENTAL_OUTLINE_HEADING_TOKENS):
            continue
        filtered_headings.append(heading)
    return filtered_headings


def _heading_present(outline_heading: str, body_headings: list[str]) -> bool:
    if outline_heading in body_headings:
        return True
    if "библиография" in outline_heading:
        return any("библиография" in body_heading for body_heading in body_headings)
    return False


def _extract_body_headings(body_text: str) -> list[str]:
    headings = [_normalize_heading(match.group(1)) for match in TOP_LEVEL_HEADING_RE.finditer(body_text or "")]
    return [heading for heading in headings if heading]


def _extract_sections(body_text: str) -> list[dict]:
    matches = list(TOP_LEVEL_HEADING_RE.finditer(body_text or ""))
    if not matches:
        stripped = (body_text or "").strip()
        return [{"title": "", "content": stripped}] if stripped else []

    sections: list[dict] = []
    for index, match in enumerate(matches):
        start = match.start()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body_text)
        block = body_text[start:end].strip()
        lines = block.splitlines()
        content = "\n".join(lines[1:]).strip() if len(lines) > 1 else ""
        sections.append({"title": match.group(1).strip(), "content": content})
    return sections


def _extract_citation_numbers(text: str) -> list[int]:
    numbers: list[int] = []
    for match in NUMERIC_CITATION_RE.finditer(text or ""):
        for raw_number in match.group(1).split(","):
            stripped = raw_number.strip()
            if stripped.isdigit():
                numbers.append(int(stripped))
    return numbers


def _extract_bibliography_items(bibliography_text: str) -> list[dict]:
    items: list[dict] = []
    for match in BIBLIOGRAPHY_ITEM_RE.finditer(bibliography_text or ""):
        item_text = match.group(2).strip()
        urls = MARKDOWN_LINK_TARGET_RE.findall(item_text)
        if not urls:
            urls = citations.URL_RE.findall(item_text)
        items.append(
            {
                "number": int(match.group(1)),
                "text": item_text,
                "urls": urls,
            }
        )
    return items


def _issue(check_type: str, status: str, message: str, **details) -> dict:
    payload: dict[str, object] = {
        "check_type": check_type,
        "status": status,
        "message": message,
    }
    if details:
        payload["details"] = details
    return payload


def _table_issues(report_text: str) -> list[dict]:
    issues: list[dict] = []
    table_group: list[str] = []
    for line in (report_text or "").splitlines() + [""]:
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|"):
            table_group.append(stripped)
            continue
        if len(table_group) >= 2:
            pipe_counts = {row.count("|") for row in table_group}
            if len(pipe_counts) > 1:
                issues.append(
                    _issue(
                        "table_structure",
                        "warning",
                        "Detected a markdown table with inconsistent column counts.",
                    )
                )
        table_group = []
    return issues


def _html_tag_issues(report_text: str) -> list[dict]:
    disallowed_tags = sorted({match.group(1).lower() for match in HTML_TAG_RE.finditer(report_text or "") if match.group(1).lower() not in ALLOWED_HTML_TAGS})
    if not disallowed_tags:
        return []
    return [
        _issue(
            "raw_html_tags",
            "warning",
            "Detected raw HTML tags outside the allowed inline chemistry set.",
            tags=disallowed_tags,
        )
    ]


def evaluate_report_qc(
    *,
    report_text: str,
    outline_text: str = "",
    source_registry_bundle: dict | None = None,
    citation_compiler_bundle: dict | None = None,
) -> dict:
    body_text, bibliography_text = citations.strip_generated_bibliography(report_text or "")
    body_word_count = len((body_text or "").split())
    top_level_headings = _extract_body_headings(body_text)
    outline_headings = _extract_outline_headings(outline_text)
    body_sections = _extract_sections(body_text)
    citation_numbers = _extract_citation_numbers(body_text)
    cited_number_set = sorted(set(citation_numbers))
    bibliography_items = _extract_bibliography_items(bibliography_text)
    bibliography_numbers = [item["number"] for item in bibliography_items]
    bibliography_url_count = sum(1 for item in bibliography_items if item["urls"])
    issues: list[dict] = []

    if not body_text.strip():
        issues.append(_issue("body_presence", "failed", "Report body is empty."))

    if not top_level_headings:
        issues.append(_issue("section_presence", "failed", "No top-level report sections were detected."))
    elif len(top_level_headings) < 4:
        issues.append(
            _issue(
                "section_presence",
                "warning",
                "Report has unusually few top-level sections.",
                section_count=len(top_level_headings),
            )
        )

    if outline_headings:
        missing_outline_sections = [heading for heading in outline_headings if not _heading_present(heading, top_level_headings)]
        if missing_outline_sections:
            issues.append(
                _issue(
                    "outline_alignment",
                    "warning",
                    "Some outline sections are missing from the final report headings.",
                    missing_sections=missing_outline_sections,
                )
            )

    placeholder_hits = [code for code, pattern in PLACEHOLDER_PATTERNS if pattern.search(report_text or "")]
    if placeholder_hits:
        issues.append(
            _issue(
                "placeholder_leaks",
                "failed",
                "Detected unresolved placeholders or leaked generator artifacts in the report.",
                placeholder_hits=placeholder_hits,
            )
        )

    if not bibliography_text.strip():
        issues.append(_issue("bibliography_presence", "failed", "Report is missing the bibliography section."))
    elif not bibliography_items:
        issues.append(_issue("bibliography_presence", "failed", "Bibliography section exists but contains no numbered entries."))

    if bibliography_items:
        expected_numbers = list(range(1, len(bibliography_items) + 1))
        if bibliography_numbers != expected_numbers:
            issues.append(
                _issue(
                    "bibliography_numbering",
                    "failed",
                    "Bibliography numbering is not sequential.",
                    actual_numbers=bibliography_numbers,
                    expected_numbers=expected_numbers,
                )
            )

        missing_bibliography_numbers = sorted(set(cited_number_set) - set(bibliography_numbers))
        if missing_bibliography_numbers:
            issues.append(
                _issue(
                    "citation_numbering",
                    "failed",
                    "Inline citations reference bibliography numbers that do not exist.",
                    missing_numbers=missing_bibliography_numbers,
                )
            )

        orphan_bibliography_numbers = sorted(set(bibliography_numbers) - set(cited_number_set))
        if orphan_bibliography_numbers:
            issues.append(
                _issue(
                    "bibliography_coverage",
                    "warning",
                    "Bibliography contains entries that are never cited in the report body.",
                    orphan_numbers=orphan_bibliography_numbers,
                )
            )

        if bibliography_url_count == 0:
            issues.append(
                _issue(
                    "bibliography_urls",
                    "warning",
                    "Bibliography entries do not include any explicit URLs.",
                )
            )

    if body_word_count >= 250 and not cited_number_set:
        issues.append(
            _issue(
                "body_citations",
                "failed",
                "Report body is long enough to require citations, but no inline bibliography references were found.",
            )
        )

    cite_free_sections = [
        section["title"]
        for section in body_sections
        if len(section.get("content", "").split()) >= 80 and not _extract_citation_numbers(section.get("content", ""))
    ]
    if cite_free_sections:
        status = "failed" if len(cite_free_sections) >= max(3, len(body_sections) // 2 or 1) else "warning"
        issues.append(
            _issue(
                "section_evidence",
                status,
                "Some report sections do not contain any inline citations.",
                sections=cite_free_sections,
            )
        )

    if citation_compiler_bundle:
        expected_bibliography_count = citation_compiler_bundle.get("bibliography_count")
        if isinstance(expected_bibliography_count, int) and bibliography_items and expected_bibliography_count != len(bibliography_items):
            issues.append(
                _issue(
                    "compiler_alignment",
                    "failed",
                    "Final bibliography length does not match citation compiler output.",
                    expected_bibliography_count=expected_bibliography_count,
                    actual_bibliography_count=len(bibliography_items),
                )
            )
        unknown_source_ids = citation_compiler_bundle.get("unknown_source_ids") or []
        if unknown_source_ids:
            issues.append(
                _issue(
                    "unknown_source_ids",
                    "warning",
                    "Citation compiler encountered source IDs that were not present in the source registry.",
                    unknown_source_ids=unknown_source_ids,
                )
            )

    if source_registry_bundle and bibliography_items:
        registry_urls = {
            normalized
            for source in source_registry_bundle.get("sources", [])
            for normalized in (citations.normalize_url(source.get("primary_url")),)
            if normalized
        }
        bibliography_urls = {
            normalized
            for item in bibliography_items
            for normalized in (citations.normalize_url(url) for url in item["urls"])
            if normalized
        }
        unmatched_urls = sorted(bibliography_urls - registry_urls)
        if unmatched_urls:
            issues.append(
                _issue(
                    "source_registry_alignment",
                    "warning",
                    "Some bibliography URLs do not match the stored source registry.",
                    unmatched_urls=unmatched_urls[:20],
                )
            )

    issues.extend(_table_issues(report_text))
    issues.extend(_html_tag_issues(report_text))

    status_counter = Counter(issue["status"] for issue in issues)
    if status_counter.get("failed"):
        overall_status = "failed"
    elif status_counter.get("warning"):
        overall_status = "warning"
    else:
        overall_status = "passed"

    return {
        "version": "report_qc_v1",
        "overall_status": overall_status,
        "summary": {
            "failed": status_counter.get("failed", 0),
            "warning": status_counter.get("warning", 0),
            "passed": max(0, 6 - len(issues)),
        },
        "checks": issues,
        "blocking_checks": [issue for issue in issues if issue["status"] == "failed"],
        "metrics": {
            "body_word_count": body_word_count,
            "top_level_section_count": len(top_level_headings),
            "inline_citation_count": len(citation_numbers),
            "unique_inline_citation_count": len(cited_number_set),
            "bibliography_count": len(bibliography_items),
            "bibliography_url_count": bibliography_url_count,
        },
    }
