# Phase 1 Migration Plan

## Scope

- Extend `research_results` with provenance fields for normalized text, artifact references, archive state, extraction state, relevance state, checksum, and warnings.
- Add report-traceability tables: `report_runs`, `report_run_sources`, `report_artifacts`, and `quality_check_results`.
- Keep legacy `reports.content` and `reports.score_details` readable while new writes also persist structured provenance artifacts.

## Migration Strategy

1. Run `Base.metadata.create_all()` so new tables are created on startup.
2. Run an idempotent schema patch for existing `research_results` rows:
   - add missing provenance columns with `ALTER TABLE`
   - backfill `normalized_text` from legacy `content`
   - backfill default `mime_type`, archive status, citation status, topic status, and empty warnings
3. Create query indexes for the new provenance tables.
4. Leave legacy report rows in place; read paths fall back to legacy fields when structured artifacts are not present.

## Backfill Notes

- Existing research rows gain provenance defaults but do not invent missing raw-artifact paths.
- Existing reports remain readable even if they were created before `report_runs` existed.
- New synthesis, revision, and scoring flows write structured report runs and artifacts immediately.

## Follow-up Work

- Phase 2 should start persisting original uploaded/share artifacts into `original_artifact_path`.
- Phase 3+ should populate `quality_check_results` and replace provisional status defaults with real review outcomes.
