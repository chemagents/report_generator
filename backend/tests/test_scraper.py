import json

import pytest

from services import scraper


def _wrap_enqueue_payload(payload: dict) -> str:
    encoded = json.dumps(json.dumps(payload))[1:-1]
    return f"<html><body><script>self.__next_f.enqueue(\"{encoded}\")</script></body></html>"


class _FakeResponse:
    def __init__(self, text: str):
        self.text = text

    def raise_for_status(self) -> None:
        return None


class _FakeAsyncClient:
    def __init__(self, html: str, *args, **kwargs):
        self._html = html

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, url: str, headers: dict[str, str]):
        return _FakeResponse(self._html)


@pytest.mark.asyncio
async def test_scrape_chatgpt_share_preserves_citations(load_fixture_json, monkeypatch):
    payload = load_fixture_json("good_share_payload.json")
    html = _wrap_enqueue_payload(payload)
    monkeypatch.setattr(scraper.httpx, "AsyncClient", lambda *args, **kwargs: _FakeAsyncClient(html, *args, **kwargs))

    result = await scraper.scrape_chatgpt_share("https://chatgpt.com/share/example")

    assert result.extractor_version == "chatgpt_share_v2"
    assert result.citation_extraction_status == "extracted"
    assert "[cite:turn1search0]" in result.content
    assert "## Source References" in result.normalized_text
    assert result.citation_bundle is not None
    assert len(result.citation_bundle["grouped_reference_items"]) == 2
    assert result.citation_bundle["grouped_reference_items"][0]["primary_url"] == "https://example.com/patents/lu177"
    assert result.raw_snapshot["share_url"] == "https://chatgpt.com/share/example"
