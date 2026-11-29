# Installation & Dependencies

## Prerequisites

- **Python:** `3.12+` (verified on Python `3.12.13`). Python `3.9` is not supported due to `dict | None` type unions and `zip(..., strict=True)`.
- **SQLite with FTS5:** Required by `banco_rato.py` and `farejar.py`.
- **Operating System:** macOS ARM64 is verified. Linux is expected to work (POSIX `fcntl` + Bash) but has not yet been validated for `v0.1.0`. Native Windows is unsupported.
- **External Services (for real inference, not required for unit tests):**
  - [Ollama](https://ollama.com/) running locally (default `http://localhost:11434`) for local LLM and embedding models.
  - An OpenAI API key for remote inference/embeddings (`OPENAI_API_KEY`).

## Clean Virtual Environment Setup

Create an isolated virtual environment in the repository root (`.venv` is automatically detected by `rato/scripts/rato.sh`):

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
```

### 1. Core Dependencies (`requirements-roer.txt`)

Required for `roer.py`, `farejar.py`, `escavar.py`, `digerir.py`, `limpar.py`, `catalogar.py`, `rato_toca.py`, and shared infrastructure:

```bash
pip install -r rato/scripts/requirements-roer.txt
```

| Package | Constraint | Verified Version (`v0.1.0`) | License |
|---|---|---|---|
| `jsonschema` | `>=4.18,<5` | `4.26.0` | MIT |
| `requests` | `>=2.31,<3` | `2.34.2` | Apache-2.0 |
| `PyYAML` | `>=6.0,<7` | `6.0.4` | MIT |
| `rich` | `>=13.0,<15` | `14.3.4` | MIT |
| `tqdm` | `>=4.66,<5` | `4.70.1` | MPL-2.0 AND MIT |

### 2. PDF Preflight & Manipulation (`requirements-pdf.txt`)

Required for `pdf_texto.py` and `converter.py`:

```bash
pip install -r rato/scripts/requirements-pdf.txt
```

| Package | Constraint | Verified Version (`v0.1.0`) | License |
|---|---|---|---|
| `pypdf` | `>=6.19,<7` | `6.21.4` | BSD-3-Clause |
| `fonttools` | `>=4.65,<5` | `4.69.1` | MIT |
| `pypdfium2` | `>=5.13,<6` | `5.15.2` | BSD-3-Clause / Apache-2.0 |
| `pillow` | `>=10.0,<13` | `12.3.0` | MIT-CMU |

> [!NOTE]
> `pillow` is explicitly required because `pdf_texto.py` calls `Bitmap.to_pil()` from `pypdfium2` to compare rendered PDF page bitmaps, and `pypdfium2` does not declare `pillow` as a mandatory install dependency.

### 3. Optional Components (`requirements-optional.txt`)

Install only if needed:

- `docling>=2.0` (MIT): PDF-to-Markdown conversion in `converter.py`.
- `psutil>=5.9` (BSD-3-Clause): Subprocess memory telemetry in `roer.py`.
- `wordninja>=2.0` (MIT): Heuristic word splitting during Markdown cleanup in `limpar.py`.

## Verifying SQLite FTS5 & Running Offline Tests

Verify that Python's `sqlite3` module supports `FTS5`:

```bash
python -c "import sqlite3; c = sqlite3.connect(':memory:'); c.execute('CREATE VIRTUAL TABLE t USING fts5(body)'); print('SQLite', sqlite3.sqlite_version, 'FTS5 OK')"
```

Run the full offline unit test suite (no documentary corpus, Ollama server, or API keys required; all network calls are mocked in tests):

```bash
PYTHONPATH=rato/scripts python -m unittest discover -s rato/scripts/tests
```

On macOS ARM64 (`Python 3.12.13`, `SQLite 3.53.1`), all `238` unit tests pass with `requirements-roer.txt` and `requirements-pdf.txt` installed.
