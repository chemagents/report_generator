from io import BytesIO
from zipfile import ZipFile

from services.exporter import export_docx


def test_export_docx_preserves_hyperlink_relationships():
    docx_bytes = export_docx("## 1. Annotation\n\nSee [Patent review](https://example.com/patents/lu177) for details.")

    with ZipFile(BytesIO(docx_bytes)) as archive:
        relationships = archive.read("word/_rels/document.xml.rels").decode("utf-8")
        document_xml = archive.read("word/document.xml").decode("utf-8")

    assert "https://example.com/patents/lu177" in relationships
    assert "w:hyperlink" in document_xml
