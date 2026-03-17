# Phase 2 Artifact Storage Policy

## Storage layout

- Original research inputs are stored under `backend/data/source_artifacts/`.
- Normalized research archives remain under `backend/data/research_sources/`.
- Both locations use stable per-project folders named `project_<id>_<slug>`.

## Artifact kinds

- `original_input`: raw uploaded file, pasted text snapshot, fetched HTML, or extracted share JSON snapshot.
- `normalized_text`: the derived markdown/text used by synthesis.
- `citation_bundle`: extracted source URLs, citation metadata, and diagnostics.
- `ingestion_metadata`: filename, extractor version, diagnostics, and byte-count metadata.

## Result-level provenance

- `research_results.original_artifact_path` points to the stored raw input artifact.
- `research_results.archive_path` points to the normalized research archive used for later review/backfill.
- `research_results.checksum` prefers the raw artifact checksum when available; otherwise it falls back to normalized text.

## Operational notes

- Raw artifact persistence should happen before report synthesis so evidence is preserved even if later steps fail.
- Archive failures are surfaced in `archive_status` and can be retried through the API.
