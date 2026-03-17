from services.docx_ingest import ingest_docx_bytes


def test_ingest_docx_preserves_hyperlinks_and_sections(build_docx_fixture_bytes):
    result = ingest_docx_bytes(build_docx_fixture_bytes())

    assert result.hyperlinks == [
        {
            "text": "regulatory guidance",
            "url": "https://example.com/regulatory",
            "domain": "example.com",
        },
        {
            "text": "Source One",
            "url": "https://example.com/source-one",
            "domain": "example.com",
        },
        {
            "text": "Source Two",
            "url": "https://example.com/source-two",
            "domain": "example.com",
        },
    ]
    assert "[regulatory guidance](https://example.com/regulatory)" in result.normalized_text
    assert "## Extracted Links" in result.normalized_text
    assert result.sections == {"bibliography": True, "appendix": True, "sources": False}
