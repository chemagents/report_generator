from services import citations


def test_build_source_graph_strips_reference_section_and_placeholders(load_fixture_text):
    raw_text = load_fixture_text("raw_artifact_result.md") + "\n\n## Source References\n1. [Source](https://example.com/regulation/eaeu-guidance)"

    source_graph = citations.build_source_graph(raw_text)

    assert "entity[" not in source_graph["clean_body_text"]
    assert source_graph["reference_section_text"].startswith("## Source References")
    assert len(source_graph["sources"]) >= 1


def test_compile_report_with_citations_builds_deterministic_bibliography(load_fixture_text):
    source_graph = citations.build_source_graph(load_fixture_text("good_research_result.md"))
    registry = citations.build_source_registry(
        [
            {
                "research_result_id": 101,
                "question_id": 7,
                "clean_body_text": source_graph["clean_body_text"],
                "source_graph": source_graph,
            }
        ]
    )

    report_text = (
        "## 1. Annotation\n\n"
        "Radiopharmaceutical launch readiness depends on patent coverage and GMP alignment [SRC-001, SRC-002].\n\n"
        "## 2. Conclusions\n\n"
        "Market execution also depends on manufacturing readiness [SRC-003]."
    )
    compiled = citations.compile_report_with_citations(report_text, registry)

    assert compiled["ordered_source_ids"] == ["SRC-001", "SRC-002", "SRC-003"]
    assert "[1, 2]" in compiled["compiled_text"]
    assert "[3]" in compiled["compiled_text"]
    assert "## 14. Библиография" in compiled["compiled_text"]
    assert "https://example.com/patents/lu177" in compiled["compiled_text"]
