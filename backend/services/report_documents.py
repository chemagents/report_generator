import re


TOP_LEVEL_NUMBERED_HEADING_RE = re.compile(r"(?m)^##\s+(\d+)\.\s+.+$")
SUPPLEMENTAL_SECTION_NUMBERS = {13, 15}


def _section_ranges(text: str) -> list[dict]:
    matches = list(TOP_LEVEL_NUMBERED_HEADING_RE.finditer(text or ""))
    sections: list[dict] = []
    for index, match in enumerate(matches):
        number = int(match.group(1))
        start = match.start()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections.append({"number": number, "start": start, "end": end})
    return sections


def split_report_and_supplement(
    report_text: str,
    *,
    critique_text: str = "",
    source_appendix_text: str = "",
) -> tuple[str, str, dict[int, str]]:
    text = (report_text or "").strip()
    if not text:
        return "", "", {}

    extracted_sections: dict[int, str] = {}
    kept_parts: list[str] = []
    cursor = 0
    for section in _section_ranges(text):
        if section["number"] not in SUPPLEMENTAL_SECTION_NUMBERS:
            continue
        if cursor < section["start"]:
            kept_parts.append(text[cursor:section["start"]])
        extracted_sections[section["number"]] = text[section["start"]:section["end"]].strip()
        cursor = section["end"]
    kept_parts.append(text[cursor:])

    main_report_text = "".join(kept_parts).strip()
    main_report_text = re.sub(r"\n{3,}", "\n\n", main_report_text).strip()

    supplement_parts: list[str] = []
    section_13 = extracted_sections.get(13)
    if section_13:
        supplement_parts.append(section_13)

    critique = (critique_text or "").strip()
    if critique:
        supplement_parts.append(f"## Критика отчета\n\n{critique}")

    section_15 = extracted_sections.get(15)
    appendix = section_15 or (source_appendix_text or "").strip()
    if appendix:
        supplement_parts.append(appendix)

    if not supplement_parts:
        return main_report_text, "", extracted_sections

    supplement_text = "# Дополнительные материалы к отчету\n\n" + "\n\n".join(supplement_parts)
    supplement_text = re.sub(r"\n{3,}", "\n\n", supplement_text).strip()
    return main_report_text, supplement_text, extracted_sections
