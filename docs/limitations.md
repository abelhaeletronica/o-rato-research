# Limitations & Scope

## 1. Platform & OS Constraints

- **macOS ARM64 (Verified):** Tested on `macOS-27.2.1-arm64-arm-64bit` with Python `3.12.13` and SQLite `3.53.1` (FTS5 enabled).
- **Linux (Unvalidated):** Likely compatible with standard POSIX environments, but a clean installation and end-to-end test run on Linux have not been performed for `v0.1.0`.
- **Windows (Native Unsupported):**
  - `documentos_rato.py` and `test_persistencia_roer.py` import POSIX `fcntl` directly.
  - `rato/scripts/rato.sh` is a Bash script.
  - Resource telemetry in `roer.py` invokes macOS-specific commands (`sysctl vm.swapusage`, `memory_pressure`).

## 2. Language of Prompts & Interfaces

- The interactive `Toca` launcher, `rato.sh`, and CLI help/primary user messages in `roer.py`, `farejar.py`, `escavar.py`, `digerir.py`, `limpar.py`, `converter.py`, and `catalogar.py` support English (`en`, default) and Portuguese (`pt`).
- All internal prompts, JSON Schema field names, CLI flags, internal diagnostic causes (`causa`/`estado`), secondary progress logs inside deep batch pipelines, and auxiliary utility scripts (`identificadores_bibliograficos.py`, `explorar_bibliografia.py`, `inventario_documental.py`, `pdf_texto.py`) remain in **Portuguese**, preserving exact compatibility with the validated contracts and generation signatures.
- Public documentation (`README.md`, `docs/`) is provided in English without altering or translating the underlying Portuguese prompts.

### Glossary of Remaining Portuguese Messages & Document Sections

| Portuguese Term / Message | English Meaning | Where It Appears |
|---|---|---|
| `· Etapa: leitura_0001` / `ficha_final` | Stage: `leitura_0001` / `ficha_final` | `roer.py` terminal progress |
| `· Progresso de leitura: X/Y partes` | Reading progress: X/Y parts | `roer.py` terminal progress |
| `✓ ... reutilizada do cache` / `registro canônico reaproveitado` | Reused from cache / canonical record reused | `roer.py` resume output |
| `INCOMPLETO: ... Contrato ficha/leitura` | Incomplete: structural schema contract rejection | `roer.py` status / diagnostic |
| `Indexacao concluida: N novos...` | Indexing complete: N new, updated, skipped, errors | `farejar.py indexar` summary |
| `LEITURA_*.md` / `FICHA_*.md` / `## Parte N` | Raw reading / final research note / Part N | Published Markdown artifacts |
| `CONCEITOS-ESTRUTURANTES` / `ZONAS-DENSAS` | Structuring concepts / dense zones | Structured output sections |

## 3. Offline Tests vs. Operational Provider Validation

- The unit tests in `rato/scripts/tests/` run completely offline using temporary directories (`tempfile`) and mocked HTTP transports. Each test verifies only the specific invariant or contract it targets (SQLite/FTS5 indexing, schema validation, resume semantics, CLI composition, or i18n) without requiring a documentary corpus, Ollama, or OpenAI credentials.
- Operational behavior with real local models (Ollama) or remote APIs (OpenAI Responses API) depends on external server availability, model behavior, context limits, output token budgets, and user-provided credentials, and is not covered by the offline unit test suite.

## 4. Optional Dependencies & External Tools

- `converter.py` requires `docling` (listed in `requirements-optional.txt`) to convert PDFs into Markdown.
- `limpar.py` optionally uses `wordninja` for heuristic word segmentation.
- `roer.py` optionally uses `psutil` for process memory telemetry.
- Resource sampling in `roer.py` records periodic samples (every 3 seconds) rather than continuous peak hardware profiling.

## 5. Interpretive & Legal Boundaries

- As detailed in [Research Methodology](research-methodology.md), JSON Schema validation and canonical records verify structural conformance, not scholarly truth.
- The `GPL-3.0-or-later` license governs only the O Rato software; users are responsible for copyright, privacy, and licensing compliance of their own documentary corpora and generated outputs.
