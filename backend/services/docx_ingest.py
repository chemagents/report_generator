from dataclasses import dataclass, field
from io import BytesIO
from urllib.parse import urlparse

from docx import Document
from docx.oxml.ns import qn


@dataclass(slots=True)
class DocxIngestResult:
    content: str
    normalized_text: str
    hyperlinks: list[dict]
    diagnostics: list[str] = field(default_factory=list)
    sections: dict[str, bool] = field(default_factory=dict)


def _paragraph_fragments(paragraph) -> tuple[list[dict], list[dict]]:
    fragments: list[dict] = []
    hyperlinks: list[dict] = []
    relationships = paragraph.part.rels

    for child in paragraph._p.iterchildren():
        if child.tag == qn("w:hyperlink"):
            rel_id = child.get(qn("r:id"))
            url = None
            if rel_id and rel_id in relationships:
                url = relationships[rel_id].target_ref
            text = "".join(node.text or "" for node in child.iter(qn("w:t")))
            if not text:
                continue
            fragments.append({"text": text, "url": url})
            if url:
                hyperlinks.append(
                    {
                        "text": text,
                        "url": url,
                        "domain": urlparse(url).netloc,
                    }
                )
            continue

        if child.tag == qn("w:r"):
            text = "".join(node.text or "" for node in child.iter(qn("w:t")))
            if text:
                fragments.append({"text": text, "url": None})

    return fragments, hyperlinks


def _render_fragments_markdown(fragments: list[dict]) -> str:
    rendered: list[str] = []
    for fragment in fragments:
        text = fragment["text"]
        url = fragment.get("url")
        if url:
            rendered.append(f"[{text}]({url})")
        else:
            rendered.append(text)
    return "".join(rendered).strip()


def _heading_level(style_name: str) -> int | None:
    if not style_name.startswith("Heading"):
        return None
    parts = style_name.split()
    if len(parts) < 2:
        return 2
    try:
        return max(1, min(int(parts[1]), 6))
    except ValueError:
        return 2


def _paragraph_to_markdown(paragraph) -> tuple[str, list[dict]]:
    fragments, hyperlinks = _paragraph_fragments(paragraph)
    if not fragments:
        return "", hyperlinks

    text = _render_fragments_markdown(fragments)
    if not text:
        return "", hyperlinks

    style_name = paragraph.style.name if paragraph.style is not None else ""
    heading_level = _heading_level(style_name)
    if heading_level is not None:
        return f"{'#' * heading_level} {text}", hyperlinks
    if style_name.startswith("List Bullet"):
        return f"- {text}", hyperlinks
    if style_name.startswith("List Number"):
        return f"1. {text}", hyperlinks
    return text, hyperlinks


def _update_section_flags(text: str, flags: dict[str, bool]) -> None:
    lowered = text.lower()
    if any(keyword in lowered for keyword in ("bibliography", "references", "литература", "библиограф")):
        flags["bibliography"] = True
    if any(keyword in lowered for keyword in ("appendix", "приложение")):
        flags["appendix"] = True
    if any(keyword in lowered for keyword in ("sources", "источники", "source appendix")):
        flags["sources"] = True


def ingest_docx_bytes(file_bytes: bytes) -> DocxIngestResult:
    document = Document(BytesIO(file_bytes))

    paragraphs: list[str] = []
    hyperlinks: list[dict] = []
    diagnostics: list[str] = []
    sections = {
        "bibliography": False,
        "appendix": False,
        "sources": False,
    }

    for paragraph in document.paragraphs:
        markdown_line, paragraph_links = _paragraph_to_markdown(paragraph)
        if not markdown_line:
            continue
        paragraphs.append(markdown_line)
        hyperlinks.extend(paragraph_links)
        _update_section_flags(markdown_line, sections)

    if document.tables:
        diagnostics.append(f"tables_detected:{len(document.tables)}")

    unique_links: list[dict] = []
    seen_urls: set[str] = set()
    for link in hyperlinks:
        url = link["url"]
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        unique_links.append(link)

    if unique_links:
        paragraphs.append("## Extracted Links")
        paragraphs.extend(
            f"- [{link['text'] or link['url']}]({link['url']})"
            for link in unique_links
        )

    normalized_text = "\n\n".join(paragraphs).strip()
    if not normalized_text:
        raise ValueError("The DOCX file did not contain readable paragraph text")

    return DocxIngestResult(
        content=normalized_text,
        normalized_text=normalized_text,
        hyperlinks=unique_links,
        diagnostics=diagnostics,
        sections=sections,
    )
