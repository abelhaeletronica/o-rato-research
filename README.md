# O Rato — An Experimental Research Infrastructure for the Technologies of Finding

[![DOI — all versions](https://zenodo.org/badge/DOI/10.5281/zenodo.25093574.svg)](https://doi.org/10.5281/zenodo.25093574)

**O Rato** is an experimental research software project exploring how computational technologies participate in documentary interpretation, knowledge retrieval, and the production of scholarly knowledge.

Rather than treating retrieval and interpretation as transparent operations, O Rato makes their intermediate inscriptions, transformations, and dependencies available for inspection.

> [!NOTE]
> **Pre-release / Experimental Status (`v0.1.1`):** O Rato is a research instrument under active development associated with the forthcoming article *The Technologies of Finding*. Module names, CLI flags, internal schemas, and prompts are preserved in Portuguese as used in the research workflow.

## Core Capabilities

O Rato organizes documentary processing into explicit, inspectable stages:

1. **Ingestion & PDF Preflight (`pdf_texto.py`, `converter.py`, `limpar.py`, `catalogar.py`)**: Inspects PDF text layers conservatively without modifying source PDFs, converts documents to Markdown (via external `docling` when installed), normalizes extracted text, and catalogs bibliographic metadata in YAML frontmatter.
2. **Structured Reading & Synthesis (`roer.py`, `fluxo_estruturado_roer.py`, `contratos_roer.py`, `registros_roer.py`)**: Splits Markdown documents into chunks, performs per-part structured readings, runs multi-round intermediate syntheses when needed, validates outputs against JSON Schemas (`jsonschema`), persists canonical generation records (`geracoes-canonicas/`) and rejection diagnostics (`diagnosticos/`), and exports Markdown readings and summary sheets.
3. **Abstraction & Cross-Document Synthesis (`escavar.py`, `digerir.py`)**: Extracts conditions of abstraction from raw readings (`escavar.py`) and performs cross-document thematic synthesis (`digerir.py`).
4. **Indexing & Retrieval (`farejar.py`, `banco_rato.py`, `embeddings_store.py`)**: Indexes documents and chunks into SQLite with FTS5 (`rato/biblioteca_referencias.sqlite`), stores additive JSONL vector embeddings (`.embeddings/`), and supports textual, semantic, and hybrid search.
5. **Interactive Terminal Interface (`rato_toca.py`, `rato.sh`)**: Provides a unified terminal menu (`Toca`) and CLI wrapper delegating execution to each module with explicit operational profiles (`perfis_rato.py`, `orcamentos_roer.py`).

## Quick Start

```bash
# 1. Create and activate an isolated Python 3.12+ virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 2. Install core and PDF dependencies
pip install -r rato/scripts/requirements-roer.txt -r rato/scripts/requirements-pdf.txt

# 3. Run the offline unit test suite (no corpus or API keys required)
PYTHONPATH=rato/scripts python -m unittest discover -s rato/scripts/tests

# 4. Inspect available CLI commands (English by default; use --idioma pt for Portuguese)
./rato/scripts/rato.sh ajuda
```

Both the interactive terminal launcher (`Toca`) and the main CLI modules (`roer.py`, `farejar.py`, `escavar.py`, `digerir.py`, `limpar.py`, `converter.py`, `catalogar.py`) support **English (`en`, default)** and **Portuguese (`pt`)** via `--idioma en|pt`, `RATO_IDIOMA=en|pt`, or option `[7]` in the Toca main menu. Module names, CLI flags, prompts, JSON schemas, and internal states remain unchanged in Portuguese.

For local LLM and embedding inference, O Rato connects to an external [Ollama](https://ollama.com/) server (default `http://localhost:11434`). For remote API inference, copy `rato/chave.env.example` to `rato/chave.env` and set `OPENAI_API_KEY`.

## Documentation

- [Installation & Dependencies](docs/installation.md) — Python environment, verified dependency versions, SQLite FTS5 check, and platform support.
- [Architecture & Provenance](docs/architecture.md) — Module responsibilities, canonical records, operational identity, and retrieval layers.
- [Configuration & Credentials](docs/configuration.md) — Operational profiles, `chave.env`, environment variables, and remote API privacy notice.
- [Research Methodology](docs/research-methodology.md) — Division of labor between Python code, LLMs, embeddings, and the researcher.
- [Limitations & Scope](docs/limitations.md) — Platform constraints, Portuguese prompts, structural vs. interpretive validity, and known boundaries.

## Platform Support

| Platform | Status | Notes |
|---|---|---|
| **macOS (ARM64)** | Verified | Tested on Python `3.12.13` and SQLite `3.53.1` with FTS5 (`238` offline unit tests passing). |
| **Linux** | Unvalidated | Expected to be compatible (POSIX `fcntl` and Bash), but not yet tested in a clean installation for `v0.1.0`. |
| **Windows (native)** | Unsupported | `documentos_rato.py` requires POSIX `fcntl`, `rato.sh` requires Bash, and `roer.py` uses macOS telemetry (`sysctl`, `memory_pressure`). |

## License & Authorship

- **Software License:** [GNU General Public License, version 3 or any later version (`GPL-3.0-or-later`)](LICENSE). Copyright (C) 2026 Gustavo Teodoro de Assis.
- **Corpus and User Outputs:** The GPLv3 license applies strictly to the O Rato software source code. It does **not** automatically apply to documentary corpora processed by users or to readings, sheets, indexes, or embeddings generated with the tool; users remain responsible for respecting the rights and licenses of their source materials.
- **Citation:** See [CITATION.cff](CITATION.cff) for software citation metadata. The badge above points to the all-versions Concept DOI [10.5281/zenodo.25093574](https://doi.org/10.5281/zenodo.25093574); the `v0.1.1` release has the version-specific DOI [10.5281/zenodo.25093575](https://doi.org/10.5281/zenodo.25093575). The earlier, manually created `v0.1.0` deposit remains available under [10.5281/zenodo.24660579](https://doi.org/10.5281/zenodo.24660579) (Concept DOI [10.5281/zenodo.24660578](https://doi.org/10.5281/zenodo.24660578)). Starting with `v0.1.1`, releases are archived automatically through the GitHub–Zenodo integration.
