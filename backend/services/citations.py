import math
import re
from collections.abc import Iterable
from collections import defaultdict
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse


URL_RE = re.compile(r"https?://[^\s)\]>\"']+")
MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
INLINE_CITE_RE = re.compile(r"\[cite:([^\]]+)\]")
PROVIDER_REF_RE = re.compile(r"turn\d+(?:search|view|news)\d+|turn\d+", re.IGNORECASE)
SOURCE_ID_TOKEN_RE = re.compile(r"SRC[- ]?(\d{1,4})", re.IGNORECASE)
SOURCE_CITATION_RE = re.compile(r"\[((?:[^\]]*SRC[^\]]*))\]", re.IGNORECASE)
PAREN_SOURCE_CITATION_RE = re.compile(r"\(((?:[^\)]*SRC[^\)]*))\)", re.IGNORECASE)
NUMERIC_CITATION_RE = re.compile(r"\[(?:\d+(?:\s*,\s*\d+)*)\]")
ENTITY_PLACEHOLDER_RE = re.compile(r"entity\[\s*\"[^\"]+\"\s*,\s*\"([^\"]+)\"(?:\s*,\s*\"[^\"]*\")?\s*\]", re.IGNORECASE)
TRACKING_QUERY_PARAMS = {
    "fbclid",
    "gclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
    "source",
}
REFERENCE_HEADINGS = {
    "source references",
    "references",
    "bibliography",
    "библиография",
    "литература",
    "список источников",
    "список использованных источников",
    "приложение с ссылками",
    "extracted links",
}
TOKEN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]{3,}")


def _unique_strings(items: Iterable[str]) -> list[str]:
    unique_items: list[str] = []
    seen: set[str] = set()
    for item in items:
        normalized = item.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        unique_items.append(normalized)
    return unique_items


def normalize_url(url: str | None) -> str | None:
    if not url:
        return None
    value = url.strip()
    if not value:
        return None
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"}:
        return value

    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    query_pairs = []
    for key, raw_value in parse_qsl(parsed.query, keep_blank_values=True):
        lowered = key.lower()
        if lowered.startswith("utm_") or lowered in TRACKING_QUERY_PARAMS:
            continue
        query_pairs.append((key, raw_value))
    query = urlencode(query_pairs, doseq=True)
    return urlunparse((scheme, netloc, path, "", query, ""))


def normalize_source_id(value: str | None) -> str | None:
    if not value:
        return None
    match = SOURCE_ID_TOKEN_RE.search(value)
    if not match:
        return None
    return f"SRC-{int(match.group(1)):03d}"


def _normalize_heading_title(raw_title: str) -> str:
    title = raw_title.strip().lower()
    title = re.sub(r"^\d+[\.)\s-]*", "", title)
    title = re.sub(r"\s+/\s+", " / ", title)
    title = re.sub(r"\s+", " ", title)
    return title.strip(" :-")


def split_research_text(text: str) -> tuple[str, str]:
    heading_matches = list(re.finditer(r"(?m)^#{1,6}\s+(.+)$", text))
    for match in heading_matches:
        normalized_title = _normalize_heading_title(match.group(1))
        if normalized_title in REFERENCE_HEADINGS:
            return text[:match.start()].rstrip(), text[match.start():].strip()
        if normalized_title.startswith("14. bibliography") or normalized_title.startswith("14. библиография"):
            return text[:match.start()].rstrip(), text[match.start():].strip()
        if "библиография" in normalized_title and len(normalized_title) < 80:
            return text[:match.start()].rstrip(), text[match.start():].strip()
        if "source references" in normalized_title and len(normalized_title) < 80:
            return text[:match.start()].rstrip(), text[match.start():].strip()
        if "список использованных источников" in normalized_title and len(normalized_title) < 120:
            return text[:match.start()].rstrip(), text[match.start():].strip()
    return text.strip(), ""


def strip_inline_cite_markers(text: str) -> str:
    cleaned = INLINE_CITE_RE.sub("", text)
    cleaned = ENTITY_PLACEHOLDER_RE.sub(lambda match: match.group(1).strip(), cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n[ \t]+", "\n", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r" +([,.;:])", r"\1", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def split_segments(text: str) -> list[dict]:
    segments: list[dict] = []
    cursor = 0
    segment_index = 1
    for raw_chunk in re.split(r"\n{2,}", text):
        if not raw_chunk.strip():
            continue
        start = text.find(raw_chunk, cursor)
        end = start + len(raw_chunk)
        cursor = end
        stripped = raw_chunk.strip()
        segment_type = "paragraph"
        if stripped.startswith("#"):
            segment_type = "heading"
        elif stripped.startswith("|"):
            segment_type = "table"
        elif re.match(r"^(?:-|\*|\d+[\.)])\s+", stripped):
            segment_type = "list"
        segments.append(
            {
                "segment_index": segment_index,
                "segment_type": segment_type,
                "start_char": start,
                "end_char": end,
                "text": stripped,
            }
        )
        segment_index += 1
    return segments


def _segment_index_for_offset(segments: list[dict], offset: int) -> int | None:
    for segment in segments:
        if segment["start_char"] <= offset <= segment["end_char"]:
            return segment["segment_index"]
    if not segments:
        return None
    return segments[-1]["segment_index"]


def _extract_provider_refs(value) -> list[str]:
    if isinstance(value, list):
        tokens: list[str] = []
        for item in value:
            tokens.extend(_extract_provider_refs(item))
        return _unique_strings(tokens)
    if not isinstance(value, str):
        return []
    return _unique_strings(match.group(0) for match in PROVIDER_REF_RE.finditer(value))


def _ensure_source(source_index: dict[str, dict], key: str, source: dict) -> dict:
    existing = source_index.get(key)
    if existing is not None:
        existing["urls"] = _unique_strings(existing["urls"] + source.get("urls", []))
        existing["canonical_urls"] = _unique_strings(existing["canonical_urls"] + source.get("canonical_urls", []))
        existing["provider_ref_ids"] = _unique_strings(existing["provider_ref_ids"] + source.get("provider_ref_ids", []))
        return existing
    source_index[key] = source
    return source


def _source_title(primary_url: str | None, title: str | None, fallback_label: str) -> str:
    value = (title or "").strip()
    if value:
        return value
    if primary_url:
        return primary_url
    return fallback_label


def build_source_graph(text: str, citation_bundle: dict | None = None) -> dict:
    marked_body_text, reference_section_text = split_research_text(text)
    clean_body_text = strip_inline_cite_markers(marked_body_text)
    marked_segments = split_segments(marked_body_text)
    clean_segments = split_segments(clean_body_text)
    sources: list[dict] = []
    source_index: dict[str, dict] = {}
    source_by_local_id: dict[str, dict] = {}
    mentions: list[dict] = []
    diagnostics: list[str] = []

    grouped_reference_items = []
    safe_urls = []
    if citation_bundle:
        grouped_reference_items = citation_bundle.get("grouped_reference_items") or []
        safe_urls = citation_bundle.get("safe_urls") or []

    if grouped_reference_items:
        provider_ref_to_sources: dict[str, list[str]] = defaultdict(list)
        marker_key_to_sources: dict[str, list[str]] = defaultdict(list)
        for index, item in enumerate(grouped_reference_items, start=1):
            urls = _unique_strings([url for url in item.get("urls", []) if isinstance(url, str)])
            primary_url = item.get("primary_url") if isinstance(item.get("primary_url"), str) else None
            if primary_url and primary_url not in urls:
                urls.insert(0, primary_url)
            canonical_urls = _unique_strings(
                [normalized for normalized in (normalize_url(url) for url in urls) if normalized]
            )
            canonical_primary_url = normalize_url(primary_url) if primary_url else (canonical_urls[0] if canonical_urls else None)
            local_source_id = f"LOCAL-{index:03d}"
            source_type = "url" if primary_url or urls else "entity"
            provider_refs = _extract_provider_refs(item.get("markers") or [])
            source = {
                "local_source_id": local_source_id,
                "source_type": source_type,
                "title": _source_title(primary_url, item.get("title"), f"Source {index}"),
                "primary_url": primary_url,
                "canonical_primary_url": canonical_primary_url,
                "urls": urls,
                "canonical_urls": canonical_urls,
                "domain": (item.get("domain") or urlparse(primary_url).netloc) if primary_url else (item.get("domain") or ""),
                "provider_ref_ids": provider_refs,
                "reference_indexes": item.get("reference_indexes") or [],
                "mention_count": 0,
            }
            sources.append(source)
            source_by_local_id[local_source_id] = source
            key = canonical_primary_url or f"entity:{source['title'].strip().lower()}"
            _ensure_source(source_index, key, source)
            for ref in provider_refs:
                provider_ref_to_sources[ref].append(local_source_id)
            for marker_value in item.get("markers") or []:
                marker_key = "|".join(_extract_provider_refs(marker_value))
                if marker_key:
                    marker_key_to_sources[marker_key].append(local_source_id)

        for match_index, match in enumerate(INLINE_CITE_RE.finditer(marked_body_text), start=1):
            provider_refs = _extract_provider_refs(match.group(1))
            marker_key = "|".join(provider_refs)
            mapped_source_ids = _unique_strings(marker_key_to_sources.get(marker_key, []))
            if not mapped_source_ids:
                mapped_source_ids = _unique_strings(
                    local_source_id
                    for provider_ref in provider_refs
                    for local_source_id in provider_ref_to_sources.get(provider_ref, [])
                )
            if not mapped_source_ids:
                diagnostics.append(f"unmapped_marker:{match.group(1)}")
                continue
            segment_index = _segment_index_for_offset(marked_segments, match.start())
            for local_source_id in mapped_source_ids:
                source_by_local_id[local_source_id]["mention_count"] += 1
                mentions.append(
                    {
                        "mention_id": f"MENTION-{match_index:04d}-{local_source_id}",
                        "local_source_id": local_source_id,
                        "provider_ref_ids": provider_refs,
                        "segment_index": segment_index,
                        "start_char": match.start(),
                        "end_char": match.end(),
                        "resolution_level": "span",
                        "confidence": 1.0,
                    }
                )

        seen_safe_urls = {source.get("canonical_primary_url") for source in sources if source.get("canonical_primary_url")}
        for safe_index, safe_url in enumerate(safe_urls, start=1):
            canonical_url = normalize_url(safe_url) if isinstance(safe_url, str) else None
            if not canonical_url or canonical_url in seen_safe_urls:
                continue
            local_source_id = f"SAFE-{safe_index:03d}"
            source = {
                "local_source_id": local_source_id,
                "source_type": "url",
                "title": safe_url,
                "primary_url": safe_url,
                "canonical_primary_url": canonical_url,
                "urls": [safe_url],
                "canonical_urls": [canonical_url],
                "domain": urlparse(safe_url).netloc,
                "provider_ref_ids": [],
                "reference_indexes": [],
                "mention_count": 0,
            }
            sources.append(source)
            source_by_local_id[local_source_id] = source
            seen_safe_urls.add(canonical_url)

    else:
        source_counter = 0
        markdown_spans: list[tuple[int, int]] = []
        for segment in clean_segments:
            segment_text = segment["text"]
            for match in MARKDOWN_LINK_RE.finditer(segment_text):
                url = match.group(2)
                canonical_url = normalize_url(url)
                if not canonical_url:
                    continue
                source_counter += 1
                local_source_id = f"LOCAL-{source_counter:03d}"
                source = _ensure_source(
                    source_index,
                    f"url:{canonical_url}",
                    {
                        "local_source_id": local_source_id,
                        "source_type": "url",
                        "title": match.group(1).strip() or url,
                        "primary_url": url,
                        "canonical_primary_url": canonical_url,
                        "urls": [url],
                        "canonical_urls": [canonical_url],
                        "domain": urlparse(url).netloc,
                        "provider_ref_ids": [],
                        "reference_indexes": [],
                        "mention_count": 0,
                    },
                )
                if source not in sources:
                    sources.append(source)
                source["mention_count"] += 1
                source_by_local_id[source["local_source_id"]] = source
                mentions.append(
                    {
                        "mention_id": f"MENTION-{len(mentions) + 1:04d}",
                        "local_source_id": source["local_source_id"],
                        "provider_ref_ids": [],
                        "segment_index": segment["segment_index"],
                        "start_char": segment["start_char"] + match.start(),
                        "end_char": segment["start_char"] + match.end(),
                        "resolution_level": "span",
                        "confidence": 0.95,
                    }
                )
                markdown_spans.append((segment["start_char"] + match.start(), segment["start_char"] + match.end()))

        for segment in clean_segments:
            segment_text = segment["text"]
            for match in URL_RE.finditer(segment_text):
                absolute_start = segment["start_char"] + match.start()
                absolute_end = segment["start_char"] + match.end()
                if any(start <= absolute_start < end for start, end in markdown_spans):
                    continue
                url = match.group(0)
                canonical_url = normalize_url(url)
                if not canonical_url:
                    continue
                source_counter += 1
                local_source_id = f"LOCAL-{source_counter:03d}"
                source = _ensure_source(
                    source_index,
                    f"url:{canonical_url}",
                    {
                        "local_source_id": local_source_id,
                        "source_type": "url",
                        "title": url,
                        "primary_url": url,
                        "canonical_primary_url": canonical_url,
                        "urls": [url],
                        "canonical_urls": [canonical_url],
                        "domain": urlparse(url).netloc,
                        "provider_ref_ids": [],
                        "reference_indexes": [],
                        "mention_count": 0,
                    },
                )
                if source not in sources:
                    sources.append(source)
                source["mention_count"] += 1
                source_by_local_id[source["local_source_id"]] = source
                mentions.append(
                    {
                        "mention_id": f"MENTION-{len(mentions) + 1:04d}",
                        "local_source_id": source["local_source_id"],
                        "provider_ref_ids": [],
                        "segment_index": segment["segment_index"],
                        "start_char": absolute_start,
                        "end_char": absolute_end,
                        "resolution_level": "span",
                        "confidence": 0.9,
                    }
                )

    if reference_section_text and not grouped_reference_items:
        for match in MARKDOWN_LINK_RE.finditer(reference_section_text):
            url = match.group(2)
            canonical_url = normalize_url(url)
            if not canonical_url:
                continue
            key = f"url:{canonical_url}"
            existing = source_index.get(key)
            if existing is None:
                local_source_id = f"LOCAL-{len(sources) + 1:03d}"
                existing = {
                    "local_source_id": local_source_id,
                    "source_type": "url",
                    "title": match.group(1).strip() or url,
                    "primary_url": url,
                    "canonical_primary_url": canonical_url,
                    "urls": [url],
                    "canonical_urls": [canonical_url],
                    "domain": urlparse(url).netloc,
                    "provider_ref_ids": [],
                    "reference_indexes": [],
                    "mention_count": 0,
                }
                source_index[key] = existing
                source_by_local_id[local_source_id] = existing
                sources.append(existing)
            mentions.append(
                {
                    "mention_id": f"MENTION-{len(mentions) + 1:04d}",
                    "local_source_id": existing["local_source_id"],
                    "provider_ref_ids": [],
                    "segment_index": None,
                    "start_char": None,
                    "end_char": None,
                    "resolution_level": "reference_section",
                    "confidence": 0.6,
                }
            )

        seen_reference_urls = {normalize_url(match.group(2)) for match in MARKDOWN_LINK_RE.finditer(reference_section_text)}
        for match in URL_RE.finditer(reference_section_text):
            url = match.group(0)
            canonical_url = normalize_url(url)
            if not canonical_url or canonical_url in seen_reference_urls:
                continue
            key = f"url:{canonical_url}"
            existing = source_index.get(key)
            if existing is None:
                local_source_id = f"LOCAL-{len(sources) + 1:03d}"
                existing = {
                    "local_source_id": local_source_id,
                    "source_type": "url",
                    "title": url,
                    "primary_url": url,
                    "canonical_primary_url": canonical_url,
                    "urls": [url],
                    "canonical_urls": [canonical_url],
                    "domain": urlparse(url).netloc,
                    "provider_ref_ids": [],
                    "reference_indexes": [],
                    "mention_count": 0,
                }
                source_index[key] = existing
                source_by_local_id[local_source_id] = existing
                sources.append(existing)
            mentions.append(
                {
                    "mention_id": f"MENTION-{len(mentions) + 1:04d}",
                    "local_source_id": existing["local_source_id"],
                    "provider_ref_ids": [],
                    "segment_index": None,
                    "start_char": None,
                    "end_char": None,
                    "resolution_level": "reference_section",
                    "confidence": 0.6,
                }
            )

    mentioned_source_ids = {mention["local_source_id"] for mention in mentions}
    for source in sources:
        if source["local_source_id"] in mentioned_source_ids:
            continue
        mentions.append(
            {
                "mention_id": f"MENTION-{len(mentions) + 1:04d}",
                "local_source_id": source["local_source_id"],
                "provider_ref_ids": source.get("provider_ref_ids") or [],
                "segment_index": None,
                "start_char": None,
                "end_char": None,
                "resolution_level": "document_only",
                "confidence": 0.4,
            }
        )

    return {
        "version": "source_graph_v1",
        "marked_body_text": marked_body_text,
        "clean_body_text": clean_body_text,
        "reference_section_text": reference_section_text,
        "segments": clean_segments,
        "sources": sources,
        "mentions": mentions,
        "diagnostics": diagnostics,
    }


def build_source_registry(prepared_results: list[dict]) -> dict:
    registry: list[dict] = []
    registry_by_key: dict[str, dict] = {}
    local_to_global: dict[tuple[int, str], str] = {}

    for result in prepared_results:
        source_graph = result["source_graph"]
        result_id = result["research_result_id"]
        question_id = result["question_id"]
        active_local_source_ids = {
            mention["local_source_id"]
            for mention in source_graph.get("mentions", [])
            if mention.get("segment_index") is not None
        }
        if not active_local_source_ids:
            active_local_source_ids = {source["local_source_id"] for source in source_graph.get("sources", [])}
        for source in source_graph.get("sources", []):
            if source["local_source_id"] not in active_local_source_ids:
                continue
            if not source.get("primary_url") and not source.get("canonical_primary_url"):
                continue
            canonical_primary_url = source.get("canonical_primary_url")
            title = (source.get("title") or "").strip()
            key = canonical_primary_url or f"entity:{title.lower()}"
            entry = registry_by_key.get(key)
            if entry is None:
                source_id = f"SRC-{len(registry) + 1:03d}"
                entry = {
                    "source_id": source_id,
                    "source_type": source.get("source_type") or ("url" if canonical_primary_url else "entity"),
                    "title": title or source.get("primary_url") or source_id,
                    "primary_url": source.get("primary_url"),
                    "canonical_primary_url": canonical_primary_url,
                    "urls": list(source.get("urls") or []),
                    "canonical_urls": list(source.get("canonical_urls") or []),
                    "domain": source.get("domain") or "",
                    "research_result_ids": [result_id],
                    "question_ids": [question_id],
                    "local_refs": [
                        {
                            "research_result_id": result_id,
                            "local_source_id": source["local_source_id"],
                        }
                    ],
                }
                registry.append(entry)
                registry_by_key[key] = entry
            else:
                entry["urls"] = _unique_strings(entry["urls"] + list(source.get("urls") or []))
                entry["canonical_urls"] = _unique_strings(
                    entry["canonical_urls"] + list(source.get("canonical_urls") or [])
                )
                if result_id not in entry["research_result_ids"]:
                    entry["research_result_ids"].append(result_id)
                if question_id not in entry["question_ids"]:
                    entry["question_ids"].append(question_id)
                entry["local_refs"].append(
                    {
                        "research_result_id": result_id,
                        "local_source_id": source["local_source_id"],
                    }
                )
                if not entry["primary_url"] and source.get("primary_url"):
                    entry["primary_url"] = source.get("primary_url")
                if not entry["canonical_primary_url"] and canonical_primary_url:
                    entry["canonical_primary_url"] = canonical_primary_url
                if entry["title"].startswith("Source ") and title:
                    entry["title"] = title

            local_to_global[(result_id, source["local_source_id"])] = entry["source_id"]

    result_segments: list[dict] = []
    for result in prepared_results:
        source_graph = result["source_graph"]
        result_id = result["research_result_id"]
        segment_sources: dict[int, set[str]] = defaultdict(set)
        for mention in source_graph.get("mentions", []):
            local_key = (result_id, mention["local_source_id"])
            source_id = local_to_global.get(local_key)
            if not source_id:
                continue
            if mention.get("segment_index") is not None:
                segment_sources[mention["segment_index"]].add(source_id)

        segments: list[dict] = []
        for segment in source_graph.get("segments", []):
            source_ids = sorted(segment_sources.get(segment["segment_index"], set()))
            segments.append(
                {
                    "segment_index": segment["segment_index"],
                    "segment_type": segment["segment_type"],
                    "text": segment["text"],
                    "source_ids": source_ids,
                }
            )

        result_segments.append(
            {
                "question_id": result["question_id"],
                "research_result_id": result_id,
                "clean_body_text": source_graph.get("clean_body_text") or result.get("clean_body_text") or "",
                "segments": segments,
            }
        )

    return {
        "version": "source_registry_v1",
        "sources": registry,
        "result_segments": result_segments,
    }


def render_synthesis_bundle(source_registry_bundle: dict) -> str:
    lines = [
        "РЕЕСТР ИСТОЧНИКОВ (используй только эти source IDs в тексте отчета):",
    ]
    for source in source_registry_bundle.get("sources", []):
        line = f"- {source['source_id']} | {source['title']}"
        if source.get("primary_url"):
            line += f" | {source['primary_url']}"
        lines.append(line)

    lines.append("")
    lines.append("ФРАГМЕНТЫ ИССЛЕДОВАТЕЛЬСКИХ МАТЕРИАЛОВ:")
    for result in source_registry_bundle.get("result_segments", []):
        lines.append(
            f"=== МАТЕРИАЛ question_id={result['question_id']} result_id={result['research_result_id']} ==="
        )
        for segment in result.get("segments", []):
            text = (segment.get("text") or "").strip()
            if not text:
                continue
            source_label = ", ".join(segment.get("source_ids") or []) or "NONE"
            lines.append(
                f"[SEG {result['research_result_id']}.{segment['segment_index']:03d} | sources: {source_label}]"
            )
            lines.append(text)
            lines.append("")
    return "\n".join(lines).strip()


def strip_generated_bibliography(report_text: str) -> tuple[str, str]:
    for match in re.finditer(r"(?m)^##\s+(.+)$", report_text):
        normalized_title = _normalize_heading_title(match.group(1))
        if normalized_title.startswith("14. bibliography") or normalized_title.startswith("14. библиография"):
            return report_text[:match.start()].rstrip(), report_text[match.start():].strip()
        if normalized_title in {"библиография", "bibliography", "список источников", "список использованных источников"}:
            return report_text[:match.start()].rstrip(), report_text[match.start():].strip()
        if "библиография" in normalized_title and len(normalized_title) < 120:
            return report_text[:match.start()].rstrip(), report_text[match.start():].strip()
    return report_text.strip(), ""


def strip_numeric_citations(text: str) -> str:
    stripped = NUMERIC_CITATION_RE.sub("", text)
    stripped = re.sub(r"[ \t]{2,}", " ", stripped)
    stripped = re.sub(r"\n{3,}", "\n\n", stripped)
    return stripped.strip()


def _tokenize(text: str) -> set[str]:
    return {token.lower() for token in TOKEN_RE.findall(text) if len(token) >= 3}


def _normalize_source_citation_text(value: str) -> list[str]:
    tokens = _unique_strings(
        normalized
        for normalized in (normalize_source_id(raw.group(0)) for raw in SOURCE_ID_TOKEN_RE.finditer(value))
        if normalized
    )
    return tokens


def _score_text_overlap(paragraph_tokens: set[str], evidence_tokens: set[str]) -> float:
    if not paragraph_tokens or not evidence_tokens:
        return 0.0
    overlap = len(paragraph_tokens & evidence_tokens)
    if overlap == 0:
        return 0.0
    return overlap / math.sqrt(len(paragraph_tokens) * len(evidence_tokens))


def _paragraph_needs_citation(paragraph: str) -> bool:
    stripped = paragraph.strip()
    if not stripped:
        return False
    if stripped.startswith("#"):
        return False
    if stripped.startswith("|"):
        return False
    if re.match(r"^(?:-|\*|\d+[\.)])\s+", stripped):
        return False
    return len(stripped) >= 80


def _inject_citation(paragraph: str, source_ids: list[str]) -> str:
    if not source_ids:
        return paragraph
    citation = f" [{', '.join(source_ids)}]"
    paragraph = paragraph.rstrip()
    if paragraph.endswith(('.', '!', '?', ':', ';')):
        return f"{paragraph}{citation}"
    return f"{paragraph}{citation}"


def _build_evidence_index(source_registry_bundle: dict) -> list[dict]:
    evidence_index: list[dict] = []
    for result in source_registry_bundle.get("result_segments", []):
        for segment in result.get("segments", []):
            if not segment.get("source_ids"):
                continue
            tokens = _tokenize(segment.get("text") or "")
            if not tokens:
                continue
            evidence_index.append(
                {
                    "research_result_id": result["research_result_id"],
                    "segment_index": segment["segment_index"],
                    "source_ids": segment["source_ids"],
                    "tokens": tokens,
                }
            )
    return evidence_index


def compile_report_with_citations(report_text: str, source_registry_bundle: dict) -> dict:
    body_text, removed_bibliography = strip_generated_bibliography(report_text)
    body_text = PAREN_SOURCE_CITATION_RE.sub(r"[\1]", body_text)
    evidence_index = _build_evidence_index(source_registry_bundle)
    automatic_assignments: list[dict] = []
    uncited_paragraph_indexes: list[int] = []
    rewritten_blocks: list[str] = []

    blocks = [block for block in re.split(r"\n{2,}", body_text.strip()) if block.strip()]
    for block_index, block in enumerate(blocks, start=1):
        rewritten = block.strip()
        existing_source_ids = _normalize_source_citation_text(rewritten)
        if existing_source_ids or not _paragraph_needs_citation(rewritten):
            rewritten_blocks.append(rewritten)
            if not existing_source_ids and _paragraph_needs_citation(rewritten):
                uncited_paragraph_indexes.append(block_index)
            continue

        paragraph_tokens = _tokenize(rewritten)
        scored_segments = []
        for evidence in evidence_index:
            score = _score_text_overlap(paragraph_tokens, evidence["tokens"])
            if score <= 0.11:
                continue
            scored_segments.append((score, evidence))
        scored_segments.sort(key=lambda item: item[0], reverse=True)

        selected_source_ids: list[str] = []
        for score, evidence in scored_segments[:3]:
            for source_id in evidence["source_ids"]:
                if source_id not in selected_source_ids:
                    selected_source_ids.append(source_id)
                if len(selected_source_ids) >= 3:
                    break
            if len(selected_source_ids) >= 3:
                break

        if selected_source_ids:
            rewritten = _inject_citation(rewritten, selected_source_ids)
            automatic_assignments.append(
                {
                    "paragraph_index": block_index,
                    "source_ids": selected_source_ids,
                    "scores": [round(score, 4) for score, _ in scored_segments[:3]],
                }
            )
        else:
            uncited_paragraph_indexes.append(block_index)
        rewritten_blocks.append(rewritten)

    body_with_source_ids = "\n\n".join(rewritten_blocks).strip()
    registry_map = {source["source_id"]: source for source in source_registry_bundle.get("sources", [])}
    ordered_source_ids: list[str] = []
    unknown_source_ids: list[str] = []

    def replace_source_citation(match: re.Match[str]) -> str:
        normalized_source_ids = _normalize_source_citation_text(match.group(1))
        valid_source_ids: list[str] = []
        for source_id in normalized_source_ids:
            if source_id not in registry_map:
                if source_id not in unknown_source_ids:
                    unknown_source_ids.append(source_id)
                continue
            if source_id not in valid_source_ids:
                valid_source_ids.append(source_id)
            if source_id not in ordered_source_ids:
                ordered_source_ids.append(source_id)
        if not valid_source_ids:
            return ""
        numbers = [str(ordered_source_ids.index(source_id) + 1) for source_id in valid_source_ids]
        return f"[{', '.join(numbers)}]"

    compiled_body = SOURCE_CITATION_RE.sub(replace_source_citation, body_with_source_ids)
    bibliography_lines = ["## 14. Библиография"]
    for index, source_id in enumerate(ordered_source_ids, start=1):
        source = registry_map[source_id]
        title = (source.get("title") or "").strip()
        primary_url = source.get("primary_url")
        if primary_url:
            label = title if title and title != primary_url else primary_url
            bibliography_lines.append(f"{index}. [{label}]({primary_url})")
        else:
            bibliography_lines.append(f"{index}. {title or source_id}")

    compiled_text = compiled_body.strip()
    if ordered_source_ids:
        compiled_text = f"{compiled_text}\n\n" + "\n".join(bibliography_lines)

    return {
        "compiled_text": compiled_text.strip(),
        "body_with_source_ids": body_with_source_ids,
        "removed_bibliography": removed_bibliography,
        "ordered_source_ids": ordered_source_ids,
        "unknown_source_ids": unknown_source_ids,
        "automatic_assignments": automatic_assignments,
        "uncited_paragraph_indexes": uncited_paragraph_indexes,
        "bibliography_count": len(ordered_source_ids),
    }
