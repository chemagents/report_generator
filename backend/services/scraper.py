import json
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

CITATION_MARKER_RE = re.compile(r"\ue200cite\ue202([^\ue201]+)\ue201")
URL_RE = re.compile(r"https?://[^\s)\]>\"']+")


@dataclass(slots=True)
class StructuredScrapeResult:
    content: str
    normalized_text: str
    mime_type: str
    extractor_version: str
    citation_extraction_status: str
    diagnostics: list[str] = field(default_factory=list)
    citation_bundle: dict | None = None
    raw_snapshot: dict | list | str | None = None
    raw_snapshot_mime_type: str | None = None
    raw_snapshot_extension: str | None = None


def _http_headers() -> dict[str, str]:
    return {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.9",
    }


def _decode_enqueue_payload(script: str):
    match = re.search(r"\.enqueue\(\"(.+)\"\)", script)
    if not match:
        return None
    decoded = json.loads('"' + match.group(1) + '"')
    return json.loads(decoded)


def _iter_nested_json(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _iter_nested_json(child)
        return
    if isinstance(value, list):
        for item in value:
            yield from _iter_nested_json(item)
        return
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                return
            yield from _iter_nested_json(parsed)


def _extract_citation_markers(text: str) -> list[str]:
    return [match.group(1).strip() for match in CITATION_MARKER_RE.finditer(text)]


def _preserve_citation_markers(text: str) -> str:
    text = CITATION_MARKER_RE.sub(lambda match: f" [cite:{match.group(1).strip()}] ", text)
    text = re.sub(r"[\ue200-\ue2ff]+", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _unique_strings(items: list[str]) -> list[str]:
    unique_items: list[str] = []
    seen: set[str] = set()
    for item in items:
        normalized = item.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        unique_items.append(normalized)
    return unique_items


def _collect_urls(value) -> list[str]:
    urls: list[str] = []
    if isinstance(value, str):
        urls.extend(URL_RE.findall(value))
        return _unique_strings(urls)
    if isinstance(value, dict):
        for item in value.values():
            urls.extend(_collect_urls(item))
        return _unique_strings(urls)
    if isinstance(value, list):
        for item in value:
            urls.extend(_collect_urls(item))
        return _unique_strings(urls)
    return []


def _extract_title(reference: dict, fallback: str) -> str:
    for key in ("title", "display_title", "name", "source", "label"):
        value = reference.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return fallback


def _normalize_safe_urls(safe_urls) -> list[dict]:
    items: list[dict] = []
    for index, entry in enumerate(safe_urls or [], start=1):
        if isinstance(entry, str):
            items.append(
                {
                    "index": index,
                    "title": entry,
                    "primary_url": entry,
                    "urls": [entry],
                    "domain": urlparse(entry).netloc,
                    "marker": None,
                    "raw": entry,
                }
            )
            continue
        if isinstance(entry, dict):
            urls = _collect_urls(entry)
            if not urls:
                continue
            title = _extract_title(entry, urls[0])
            items.append(
                {
                    "index": index,
                    "title": title,
                    "primary_url": urls[0],
                    "urls": urls,
                    "domain": urlparse(urls[0]).netloc,
                    "marker": None,
                    "raw": entry,
                }
            )
    return items


def _normalize_content_references(content_references, safe_urls, markers: list[str]) -> tuple[list[dict], list[dict]]:
    reference_items: list[dict] = []
    for index, reference in enumerate(content_references or [], start=1):
        if not isinstance(reference, dict):
            continue
        urls = _collect_urls(reference)
        title = _extract_title(reference, urls[0] if urls else f"Reference {index}")
        reference_items.append(
            {
                "index": index,
                "title": title,
                "primary_url": urls[0] if urls else None,
                "urls": urls,
                "domain": urlparse(urls[0]).netloc if urls else "",
                "marker": markers[index - 1] if index - 1 < len(markers) else None,
                "raw": reference,
            }
        )

    if not reference_items:
        reference_items = _normalize_safe_urls(safe_urls)

    grouped: list[dict] = []
    grouped_by_url: dict[str, dict] = {}
    for item in reference_items:
        key = item["primary_url"] or f"reference-{item['index']}"
        existing = grouped_by_url.get(key)
        if existing is None:
            grouped_item = {
                "title": item["title"],
                "primary_url": item["primary_url"],
                "urls": list(item["urls"]),
                "domain": item["domain"],
                "markers": [item["marker"]] if item["marker"] else [],
                "reference_indexes": [item["index"]],
            }
            grouped_by_url[key] = grouped_item
            grouped.append(grouped_item)
            continue
        existing["urls"] = _unique_strings(existing["urls"] + item["urls"])
        if item["marker"] and item["marker"] not in existing["markers"]:
            existing["markers"].append(item["marker"])
        if item["index"] not in existing["reference_indexes"]:
            existing["reference_indexes"].append(item["index"])

    return reference_items, grouped


def _render_reference_section(grouped_reference_items: list[dict]) -> str:
    if not grouped_reference_items:
        return ""

    lines = ["## Source References"]
    for index, item in enumerate(grouped_reference_items, start=1):
        title = item["title"]
        primary_url = item["primary_url"]
        markers = ", ".join(item["markers"])
        if primary_url:
            lines.append(f"{index}. [{title}]({primary_url})")
        else:
            lines.append(f"{index}. {title}")
        if markers:
            lines.append(f"   - citation markers: {markers}")
        extra_urls = [url for url in item["urls"] if url != primary_url]
        if extra_urls:
            lines.append(f"   - related URLs: {', '.join(extra_urls)}")
    return "\n".join(lines)


async def scrape_chatgpt_share(url: str) -> StructuredScrapeResult:
    diagnostics: list[str] = []
    async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as client:
        response = await client.get(url, headers=_http_headers())
        response.raise_for_status()
        html = response.text

    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, re.DOTALL)
    diagnostics.append(f"script_count:{len(scripts)}")

    stream_payloads = []
    for script in scripts:
        try:
            payload = _decode_enqueue_payload(script)
        except Exception:
            continue
        stream_payloads.append(payload)

    diagnostics.append(f"stream_payload_count:{len(stream_payloads)}")

    mapping_candidate = None
    for payload in stream_payloads:
        for candidate in _iter_nested_json(payload):
            if "report_message" in candidate:
                report_message = candidate["report_message"]
                content_parts = report_message.get("content", {}).get("parts", [])
                report_text = "\n\n".join(part for part in content_parts if isinstance(part, str)).strip()
                if len(report_text) < 100:
                    continue
                metadata = report_message.get("metadata") or {}
                content_references = metadata.get("content_references") or []
                safe_urls = metadata.get("safe_urls") or []
                markers = _extract_citation_markers(report_text)
                reference_items, grouped_reference_items = _normalize_content_references(content_references, safe_urls, markers)
                preserved_report_text = _preserve_citation_markers(report_text)
                references_section = _render_reference_section(grouped_reference_items)
                normalized_text = preserved_report_text
                if references_section:
                    normalized_text = f"{preserved_report_text}\n\n{references_section}".strip()

                citation_bundle = {
                    "share_url": url,
                    "content_references": content_references,
                    "safe_urls": safe_urls,
                    "citation_markers": markers,
                    "reference_items": reference_items,
                    "grouped_reference_items": grouped_reference_items,
                    "extraction_diagnostics": diagnostics,
                }
                raw_snapshot = {
                    "share_url": url,
                    "report_message": report_message,
                }
                return StructuredScrapeResult(
                    content=preserved_report_text,
                    normalized_text=normalized_text,
                    mime_type="text/markdown",
                    extractor_version="chatgpt_share_v2",
                    citation_extraction_status="extracted" if grouped_reference_items else "not_found",
                    diagnostics=diagnostics,
                    citation_bundle=citation_bundle,
                    raw_snapshot=raw_snapshot,
                    raw_snapshot_mime_type="application/json",
                    raw_snapshot_extension=".json",
                )
            if "mapping" in candidate and mapping_candidate is None:
                mapping_candidate = candidate["mapping"]

    if mapping_candidate is not None:
        assistant_text = _extract_from_mapping(mapping_candidate)
        return StructuredScrapeResult(
            content=assistant_text,
            normalized_text=assistant_text,
            mime_type="text/plain",
            extractor_version="chatgpt_mapping_v2",
            citation_extraction_status="not_found",
            diagnostics=diagnostics + ["fallback:mapping"],
            raw_snapshot={"share_url": url, "mapping": mapping_candidate},
            raw_snapshot_mime_type="application/json",
            raw_snapshot_extension=".json",
        )

    raise ValueError(
        "Could not extract structured conversation content from the shared link. "
        "The page structure may have changed. Try pasting the text directly."
    )


def _extract_from_mapping(mapping: dict) -> str:
    assistant_texts = []
    for node in mapping.values():
        message = node.get("message")
        if not message:
            continue
        if message.get("author", {}).get("role") != "assistant":
            continue
        parts = message.get("content", {}).get("parts", [])
        for part in parts:
            if isinstance(part, str) and len(part) > 100:
                assistant_texts.append(_preserve_citation_markers(part))

    if not assistant_texts:
        raise ValueError("No assistant messages found in conversation")

    return max(assistant_texts, key=len)


async def scrape_claude_share(url: str) -> StructuredScrapeResult:
    diagnostics: list[str] = []
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        response = await client.get(url, headers=_http_headers())
        response.raise_for_status()
        html = response.text

    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, re.DOTALL)
    diagnostics.append(f"script_count:{len(scripts)}")
    for script in scripts:
        if '"assistant"' not in script or len(script) <= 1000:
            continue
        try:
            data = json.loads(script)
        except json.JSONDecodeError:
            continue
        text = _find_longest_text(data)
        if text and len(text) > 100:
            return StructuredScrapeResult(
                content=text,
                normalized_text=text,
                mime_type="text/plain",
                extractor_version="claude_share_v1",
                citation_extraction_status="not_found",
                diagnostics=diagnostics,
                raw_snapshot=data,
                raw_snapshot_mime_type="application/json",
                raw_snapshot_extension=".json",
            )

    raise ValueError(
        "Could not extract content from Claude shared link. "
        "Try pasting the text directly."
    )


def _find_longest_text(obj, depth=0) -> str:
    if depth > 10:
        return ""
    if isinstance(obj, str):
        return obj
    longest = ""
    if isinstance(obj, dict):
        for value in obj.values():
            text = _find_longest_text(value, depth + 1)
            if len(text) > len(longest):
                longest = text
    elif isinstance(obj, list):
        for item in obj:
            text = _find_longest_text(item, depth + 1)
            if len(text) > len(longest):
                longest = text
    return longest


async def scrape_url(url: str) -> StructuredScrapeResult:
    if "chatgpt.com" in url or "chat.openai.com" in url:
        return await scrape_chatgpt_share(url)
    if "claude.ai" in url:
        return await scrape_claude_share(url)

    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        response = await client.get(url, headers=_http_headers())
        response.raise_for_status()
        html = response.text

    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text).strip()
    return StructuredScrapeResult(
        content=text,
        normalized_text=text,
        mime_type="text/plain",
        extractor_version="generic_url_v1",
        citation_extraction_status="not_applicable",
        diagnostics=[f"fetched_domain:{urlparse(url).netloc}"],
        raw_snapshot=html,
        raw_snapshot_mime_type="text/html",
        raw_snapshot_extension=".html",
    )
