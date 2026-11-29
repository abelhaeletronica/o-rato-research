# Reproducible Examples & Experiments

This directory contains three self-contained, offline, reproducible experiments demonstrating O Rato's core mechanisms using **original synthetic documents** and **simulated model/embedding responses**.

> [!IMPORTANT]
> **Simulated vs. Empirical Results:** None of these examples call a live LLM or embedding server, and none require API keys or a documentary corpus. They exist to demonstrate O Rato's deterministic orchestration, structural validation, canonical provenance records, resume behavior, and retrieval mechanics—not to evaluate empirical model quality.

## Synthetic Corpus Provenance & Licensing (`CC0 1.0` vs. `GPL-3.0-or-later`)

- **Origin & Purpose:** All Markdown fixtures under `examples/*/source/` are original synthetic texts authored specifically for these reproducible experiments with language-model assistance under author review. They do **not** reproduce, adapt, or translate any third-party copyrighted works, and none are derived from the private research corpus.
- **No Real Bibliographic Citations:** Placeholder metadata such as `Synthetic Research Fixture` is strictly synthetic and must not be read as a real bibliographic publication.
- **Separate Data License (`CC0 1.0`):** The synthetic experimental text fixtures (`examples/*/source/`) are dedicated to the public domain under **CC0 1.0 Universal** (see [LICENSE-DATA](LICENSE-DATA)), to the extent of the rights held by the author, whereas the O Rato software and Python scripts remain licensed under **`GPL-3.0-or-later`** (see [../LICENSE](../LICENSE)).

## Available Experiments

1. **[01 — From Document to Interpretation](01-from-document-to-interpretation/README.md)**
   Runs `roer.processar_documento` end-to-end on a multi-part synthetic Markdown text (chunking, per-part reading, intermediate synthesis, final research note, canonical records in `geracoes-canonicas/`, and documentary inventory).
2. **[02 — Interrupted Interpretation](02-interrupted-interpretation/README.md)**
   Simulates a structural contract rejection during `ficha_final`, inspects the preserved diagnostic in `diagnosticos/` and valid canonical records in `geracoes-canonicas/`, and resumes the run without regenerating already-validated stages.
3. **[03 — Finding and Its Mediations](03-finding-and-its-mediations/README.md)**
   Contrasts lexical search (`farejar.py buscar --busca palavras` over SQLite FTS5) with simulated vector search (`farejar.py buscar --busca conceitual` over `.embeddings/` JSONL), making explicit how each mediation surfaces different traces.

## Running All Examples Offline

From the repository root (`o-rato-public`), using the isolated virtual environment:

```bash
PYTHONPATH=rato/scripts .venv/bin/python examples/01-from-document-to-interpretation/run.py
PYTHONPATH=rato/scripts .venv/bin/python examples/02-interrupted-interpretation/run.py
PYTHONPATH=rato/scripts .venv/bin/python examples/03-finding-and-its-mediations/run.py
```

Each script runs in a fresh temporary directory by default (or in a user-specified `--workdir`) so repeated runs are clean and reproducible.
