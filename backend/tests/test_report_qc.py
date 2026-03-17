from services import report_qc


def test_report_qc_passes_well_formed_report_against_outline():
    outline = "## 1. Annotation\n## 2. Market\n## 3. Risk Factors\n## 4. Conclusions"
    report = (
        "## 1. Annotation\n\n"
        "Radiopharmaceutical launch readiness in Russia depends on patent breadth, GMP traceability, and regulatory timing. "
        "The annotation ties the evidence to commercialization constraints and gives a concise overview for decision makers [1].\n\n"
        "## 2. Market\n\n"
        "Market access depends on whether manufacturers can secure isotope supply, dossier harmonization, and procurement readiness. "
        "The section links patent families to manufacturing execution and regional regulatory guidance for Russia and the EAEU [1], [2].\n\n"
        "## 3. Risk Factors\n\n"
        "The main risks involve isotope supply interruptions, slower validation of localized manufacturing, and lagging procurement frameworks. "
        "These risks affect how quickly even a strong patent family can convert into reliable market access [1], [2].\n\n"
        "## 4. Conclusions\n\n"
        "The report concludes that launch timing depends on both defensible IP and operational readiness, not on patents alone [2].\n\n"
        "## 14. Библиография\n"
        "1. [Patent review](https://example.com/patents/lu177)\n"
        "2. [Regulatory guidance](https://example.com/regulation/eaeu-guidance)"
    )
    source_registry = {
        "sources": [
            {"source_id": "SRC-001", "primary_url": "https://example.com/patents/lu177"},
            {"source_id": "SRC-002", "primary_url": "https://example.com/regulation/eaeu-guidance"},
        ]
    }
    citation_compiler = {"bibliography_count": 2, "unknown_source_ids": []}

    qc = report_qc.evaluate_report_qc(
        report_text=report,
        outline_text=outline,
        source_registry_bundle=source_registry,
        citation_compiler_bundle=citation_compiler,
    )

    assert qc["overall_status"] == "passed"
    assert qc["blocking_checks"] == []


def test_report_qc_fails_on_placeholder_and_missing_bibliography():
    report = "## 1. Annotation\n\nThis text still contains entity[\"alias\", \"bad\"] and raw [SRC-001] markers."

    qc = report_qc.evaluate_report_qc(report_text=report)

    blocking_types = {issue["check_type"] for issue in qc["blocking_checks"]}
    assert qc["overall_status"] == "failed"
    assert "placeholder_leaks" in blocking_types
    assert "bibliography_presence" in blocking_types
