import json
import sys
from io import BytesIO
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from database import Base, get_db
from main import app as real_app
from services import report_exports, research_archive, source_artifacts

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _add_hyperlink(paragraph, url: str, text: str) -> None:
    rel_id = paragraph.part.relate_to(
        url,
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
        is_external=True,
    )
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), rel_id)
    run = OxmlElement("w:r")
    text_element = OxmlElement("w:t")
    text_element.text = text
    run.append(text_element)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)


@pytest.fixture
def load_fixture_text():
    def _loader(name: str) -> str:
        return (FIXTURES_DIR / name).read_text(encoding="utf-8")

    return _loader


@pytest.fixture
def load_fixture_json():
    def _loader(name: str):
        return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))

    return _loader


@pytest.fixture
def build_docx_fixture_bytes():
    def _builder() -> bytes:
        document = Document()
        document.add_heading("Deep Research Export", level=1)
        paragraph = document.add_paragraph("Радиофармпрепараты выходят на рынок только когда launch readiness depends on ")
        _add_hyperlink(paragraph, "https://example.com/regulatory", "regulatory guidance")
        paragraph.add_run(" and traceable clinical evidence for Russia and the EAEU.")
        document.add_heading("Bibliography", level=2)
        bibliography_paragraph = document.add_paragraph()
        _add_hyperlink(bibliography_paragraph, "https://example.com/source-one", "Source One")
        document.add_heading("Appendix", level=2)
        appendix_paragraph = document.add_paragraph()
        _add_hyperlink(appendix_paragraph, "https://example.com/source-two", "Source Two")

        output = BytesIO()
        document.save(output)
        return output.getvalue()

    return _builder


@pytest_asyncio.fixture
async def db_session_factory(tmp_path):
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    engine = create_async_engine(database_url, echo=False)
    async_session = async_sessionmaker(engine, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    try:
        yield async_session
    finally:
        await engine.dispose()


@pytest.fixture
def test_app(db_session_factory, tmp_path, monkeypatch):
    archive_dir = tmp_path / "research_sources"
    artifact_dir = tmp_path / "source_artifacts"
    export_dir = tmp_path / "report_exports"
    for folder in (archive_dir, artifact_dir, export_dir):
        folder.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(research_archive, "RESEARCH_ARCHIVE_DIR", archive_dir)
    monkeypatch.setattr(source_artifacts, "SOURCE_ARTIFACT_DIR", artifact_dir)
    monkeypatch.setattr(report_exports, "REPORT_EXPORT_DIR", export_dir)

    async def override_get_db():
        async with db_session_factory() as session:
            yield session

    real_app.dependency_overrides[get_db] = override_get_db
    yield real_app
    real_app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def client(test_app: FastAPI):
    transport = httpx.ASGITransport(app=test_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client
