import io
import re

import markdown
from weasyprint import HTML
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT


MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def markdown_to_html(md_content: str) -> str:
    """Convert markdown to styled HTML for PDF generation."""
    html_body = markdown.markdown(
        md_content,
        extensions=["tables", "toc", "fenced_code", "nl2br"],
    )
    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
    @page {{
        size: A4;
        margin: 2.5cm;
    }}
    body {{
        font-family: 'Times New Roman', Times, serif;
        font-size: 12pt;
        line-height: 1.6;
        color: #333;
    }}
    h1 {{
        font-size: 24pt;
        margin-top: 2em;
        border-bottom: 2px solid #333;
        padding-bottom: 0.3em;
    }}
    h2 {{
        font-size: 18pt;
        margin-top: 1.5em;
        border-bottom: 1px solid #999;
        padding-bottom: 0.2em;
    }}
    h3 {{
        font-size: 14pt;
        margin-top: 1.2em;
    }}
    table {{
        border-collapse: collapse;
        width: 100%;
        margin: 1em 0;
    }}
    th, td {{
        border: 1px solid #ddd;
        padding: 8px;
        text-align: left;
    }}
    th {{
        background-color: #f2f2f2;
        font-weight: bold;
    }}
    blockquote {{
        border-left: 4px solid #ccc;
        margin: 1em 0;
        padding: 0.5em 1em;
        color: #666;
    }}
    a {{
        color: #0a58ca;
        text-decoration: underline;
    }}
    .references {{
        font-size: 10pt;
    }}
    sub {{
        font-size: 0.75em;
        vertical-align: sub;
    }}
    sup {{
        font-size: 0.75em;
        vertical-align: super;
    }}
</style>
</head>
<body>
{html_body}
</body>
</html>"""


def export_pdf(md_content: str) -> bytes:
    """Convert markdown report to PDF bytes."""
    html = markdown_to_html(md_content)
    return HTML(string=html).write_pdf()


def export_docx(md_content: str) -> bytes:
    """Convert markdown report to DOCX bytes."""
    doc = Document()

    # Page margins
    for section in doc.sections:
        section.top_margin = Cm(2.5)
        section.bottom_margin = Cm(2.5)
        section.left_margin = Cm(2.5)
        section.right_margin = Cm(2.5)

    # Default style
    style = doc.styles["Normal"]
    style.font.name = "Times New Roman"
    style.font.size = Pt(12)
    style.paragraph_format.space_after = Pt(6)
    style.paragraph_format.line_spacing = 1.5

    lines = md_content.split("\n")
    i = 0
    table_rows = []

    def _flush_table():
        """Write accumulated table rows into a docx table."""
        nonlocal table_rows
        if not table_rows:
            return
        # Parse rows, skip separator row (contains ---)
        parsed = []
        for row_text in table_rows:
            cells = [c.strip() for c in row_text.strip("|").split("|")]
            if cells and not all(re.match(r"^[-:\s]+$", c) for c in cells):
                parsed.append(cells)
        table_rows = []
        if len(parsed) < 1:
            return
        ncols = max(len(r) for r in parsed)
        tbl = doc.add_table(rows=len(parsed), cols=ncols)
        tbl.style = "Table Grid"
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        for ri, row_cells in enumerate(parsed):
            for ci, val in enumerate(row_cells):
                if ci < ncols:
                    cell = tbl.cell(ri, ci)
                    cell.text = val
                    for p in cell.paragraphs:
                        p.style = doc.styles["Normal"]
                        for run in p.runs:
                            run.font.size = Pt(10)
                    # Bold header row
                    if ri == 0:
                        for run in cell.paragraphs[0].runs:
                            run.bold = True
        doc.add_paragraph()  # spacing after table

    while i < len(lines):
        line = lines[i]

        # Table row
        if line.strip().startswith("|") and "|" in line.strip()[1:]:
            table_rows.append(line)
            i += 1
            continue
        else:
            _flush_table()

        stripped = line.strip()

        # Headings
        if stripped.startswith("#"):
            level = len(stripped) - len(stripped.lstrip("#"))
            text = stripped.lstrip("#").strip()
            heading_level = min(level, 4)
            doc.add_heading(text, level=heading_level)
            i += 1
            continue

        # Horizontal rule
        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", stripped):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(12)
            p.paragraph_format.space_after = Pt(12)
            run = p.add_run("─" * 60)
            run.font.color.rgb = RGBColor(0xCC, 0xCC, 0xCC)
            run.font.size = Pt(8)
            i += 1
            continue

        # Empty line
        if not stripped:
            i += 1
            continue

        # Bullet / numbered list
        if re.match(r"^(\*|-|\d+[\.\)])\s", stripped):
            match = re.match(r"^(\*|-|\d+[\.\)])\s(.*)", stripped)
            bullet_text = match.group(2) if match else stripped
            p = doc.add_paragraph(style="List Bullet")
            _add_rich_text(p, bullet_text)
            i += 1
            continue

        # Regular paragraph — collect continuation lines
        para_lines = [stripped]
        i += 1
        while i < len(lines):
            next_line = lines[i].strip()
            if not next_line or next_line.startswith("#") or next_line.startswith("|") or \
               re.match(r"^(\*|-|\d+[\.\)])\s", next_line) or \
               re.match(r"^(-{3,}|\*{3,}|_{3,})$", next_line):
                break
            para_lines.append(next_line)
            i += 1

        p = doc.add_paragraph()
        _add_rich_text(p, " ".join(para_lines))

    _flush_table()

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _add_hyperlink(paragraph, url: str, text: str):
    part = paragraph.part
    rel_id = part.relate_to(url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", is_external=True)

    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), rel_id)

    run = OxmlElement("w:r")
    run_props = OxmlElement("w:rPr")

    color = OxmlElement("w:color")
    color.set(qn("w:val"), "0A58CA")
    run_props.append(color)

    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    run_props.append(underline)

    run.append(run_props)
    text_element = OxmlElement("w:t")
    text_element.text = text
    run.append(text_element)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)


def _add_formatted_text(paragraph, text: str):
    """Add text to a paragraph, handling **bold**, *italic*, <sub> and <sup> inline."""
    # Split on bold/italic markers
    parts = re.split(r"(\*\*\*.*?\*\*\*|\*\*.*?\*\*|\*.*?\*)", text)
    for part in parts:
        bold = False
        italic = False
        if part.startswith("***") and part.endswith("***"):
            part = part[3:-3]
            bold = True
            italic = True
        elif part.startswith("**") and part.endswith("**"):
            part = part[2:-2]
            bold = True
        elif part.startswith("*") and part.endswith("*"):
            part = part[1:-1]
            italic = True

        # Second pass: split on <sub>/<sup> tags
        sub_sup_parts = re.split(r"(<sub>.*?</sub>|<sup>.*?</sup>)", part)
        for sp in sub_sup_parts:
            sub_match = re.match(r"<sub>(.*?)</sub>", sp)
            sup_match = re.match(r"<sup>(.*?)</sup>", sp)
            content = sub_match.group(1) if sub_match else sup_match.group(1) if sup_match else sp
            if not content:
                continue
            run = paragraph.add_run(content)
            run.bold = bold
            run.italic = italic
            if sub_match:
                run.font.subscript = True
            elif sup_match:
                run.font.superscript = True


def _add_rich_text(paragraph, text: str):
    cursor = 0
    for match in MARKDOWN_LINK_RE.finditer(text):
        if match.start() > cursor:
            _add_formatted_text(paragraph, text[cursor:match.start()])
        _add_hyperlink(paragraph, match.group(2), match.group(1))
        cursor = match.end()
    if cursor < len(text):
        _add_formatted_text(paragraph, text[cursor:])
