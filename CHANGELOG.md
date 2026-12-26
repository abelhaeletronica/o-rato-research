# Changelog

## [0.2.0] — 2026-12-26

- Assign source indexing and local BGE-M3 production to Arrumar.
- Retrieve approved originals with complete-document FTS5 and documentary vectors.
- Add flexible paragraphs and sentence boundaries with zero vector overlap.
- Preserve source hashes, intervals, approval and resumable generation records.
- Distinguish imanent and relational interpretation in Roer and integrate Escavar.
- Add temporal Digerir interpretation and optional private-issue conversation.
- Add empty-library initialization and batch corpus reindexing.
- Move automated tests to the repository root and tokenizer resources to their operational directory.
- Refresh synthetic examples, privacy defaults and installation documentation.

Earlier releases and their academic citation records remain part of the public
project history. See the prior v0.1.1 DOI in the project README.


All notable changes to the public edition of **O Rato** are documented in this file.

## [Unreleased]

### Added

- Added `experiments/bm25-fts5-metadata-idf/`, a **retrospective experiment carried out on 2026-12-17**, on how including provenance metadata in the FTS5 lexical index, and weighting by IDF, affect which fragments are retrieved and how they are ordered. It uses a synthetic corpus of eight records and mirrors the index schema (`titulo`, `caminho`, `tipo`, `texto`) and the unweighted `bm25()` ranking of Farejar as preserved in `legacy-scripts/2026-05-30/221946/farejar.py`. It is not a record of any run made at that time. The directory preserves the audited script and its results (produced with two SQLite versions) unmodified, together with checksums, audit opinions (in Portuguese) and supplementary material. See its [README](experiments/bm25-fts5-metadata-idf/README.md).

## [0.1.1] - 2026-12-11

### Added

- Preserved the first available Visual Studio Code local-history snapshot of `farejar.py` (`zZN0.py`, 2026-05-30 22:19:46 Europe/Lisbon) at `legacy-scripts/2026-05-30/221946/farejar.py`, byte for byte.
- Added `legacy-scripts/README.md` with the snapshot's provenance, function, documentary timestamp, and SHA-256 checksum.
- Added `.zenodo.json` with software metadata aligned with `CITATION.cff`. Its initial version relation to the manually created deposit was subsequently removed after that deposit was withdrawn.

### Changed

- Updated citation metadata to version `0.1.1` and, after automatic Zenodo archiving, recorded its version-specific DOI [10.5281/zenodo.25093575](https://doi.org/10.5281/zenodo.25093575). The badge now points to the all-versions Concept DOI [10.5281/zenodo.25093574](https://doi.org/10.5281/zenodo.25093574).

The earlier `v0.1.0` deposit was created manually (DOI `10.5281/zenodo.24660579`; Concept DOI `10.5281/zenodo.24660578`) and was later voluntarily withdrawn in favor of the GitHub-integrated series. Automatic GitHub–Zenodo archiving began with `v0.1.1`. The withdrawn deposit's `isNewVersionOf` relation was removed from `.zenodo.json` so future releases do not inherit it.

## [0.1.0] - 2026-11-29

Initial public release of O Rato as an experimental research infrastructure associated with the forthcoming article *The Technologies of Finding*.

### Added

- Public source distribution of the modular pipeline (`roer.py`, `farejar.py`, `escavar.py`, `digerir.py`, `limpar.py`, `catalogar.py`, `converter.py`, `pdf_texto.py`, `rato_toca.py`) and shared infrastructure (`config_rato.py`, `banco_rato.py`, `documentos_rato.py`, `embeddings_store.py`, `identidade_operacional.py`, `inferencia_rato.py`, `openai_responses.py`, `contratos_roer.py`, `fluxo_estruturado_roer.py`, `geracao_estruturada_roer.py`, `registros_roer.py`, `perfis_rato.py`, `orcamentos_roer.py`, `inventario_documental.py`, `identificadores_bibliograficos.py`, `explorar_bibliografia.py`).
- Offline unit test suite (`238` tests in `rato/scripts/tests/`) operating with temporary directories and mocked network transports.
- Separated dependency manifests: `rato/scripts/requirements-roer.txt` (core), `rato/scripts/requirements-pdf.txt` (PDF/OCR preflight including `pillow`), and `rato/scripts/requirements-optional.txt` (`docling`, `psutil`, `wordninja`).
- Credential template (`rato/chave.env.example`) and public `.gitignore` excluding local credentials, corpora, SQLite databases, caches, embeddings, and logs.
- Public English documentation (`README.md`, `docs/`) and `GPL-3.0-or-later` licensing (`LICENSE`, `CITATION.cff`).
- Bilingual (`en`/`pt`, defaulting to `en`) terminal interface via stdlib-only `i18n_rato.py`, covering `rato_toca.py`, `rato.sh`, and CLI help/user-facing messages across the main operational modules (`roer.py`, `farejar.py`, `escavar.py`, `digerir.py`, `limpar.py`, `converter.py`, `catalogar.py`) while preserving Portuguese module names, flags, prompts, schemas, signatures, and internal states.

### Changed (Public Edition Packaging)

- Replaced the personal Python virtual environment fallback in `rato/scripts/rato.sh` with a generic repository-local `.venv/bin/python` lookup.
- Excluded private development logs, private benchmark audit scripts, and internal remote-access documentation from the public distribution.
