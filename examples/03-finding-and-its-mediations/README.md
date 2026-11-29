# Experiment 03 — Finding and Its Mediations

## Objective

Contrast **lexical retrieval** (`farejar.buscar_textual` via SQLite FTS5) and **simulated vector retrieval** (`farejar.buscar_semantica_jsonl` via JSONL cosine similarity) over three short synthetic notes on materiality, collective labor, and fiscal ledgers.

## Procedure

1. Indexes `notes_earth.md`, `notes_clay_collective.md`, and `notes_masonry_ledger.md` into SQLite FTS5 using `farejar.cmd_indexar` and verifies `chunks_fts` usage via `EXPLAIN QUERY PLAN`.
2. Writes explicit 3D synthetic vectors (marked `"proveniencia_vetores": "sintetico_ilustrativo_sem_modelo_real"`) into `.embeddings/ollama/bge-m3/synthetic_fixture.jsonl`.
3. Queries `"rammed earth"` with both mechanisms:
   - **Lexical (`FTS5`):** Matches only `notes_earth.md` because it contains the exact tokens `"rammed"` and `"earth"`.
   - **Simulated Vector (`cosine`):** Ranks `notes_earth.md`, `notes_clay_collective.md`, and `notes_masonry_ledger.md` by synthetic cosine similarity, surfacing `notes_clay_collective.md` even though it never uses the words `"rammed"` or `"earth"`.

## Reproduction

```bash
PYTHONPATH=rato/scripts .venv/bin/python examples/03-finding-and-its-mediations/run.py
# Or inspect SQLite and JSONL artifacts in a new or empty directory:
PYTHONPATH=rato/scripts .venv/bin/python examples/03-finding-and-its-mediations/run.py --workdir /tmp/rato-exp03
```

## Inspecting Artifacts (`--workdir /tmp/rato-exp03`)

- `rato/biblioteca_referencias.sqlite`: SQLite database with `documentos`, `chunks`, and `chunks_fts` (FTS5) tables.
- `.embeddings/ollama/bge-m3/synthetic_fixture.jsonl`: Additive JSONL vector records.

## Limitations

The 3D vectors in `run.py` are hand-crafted synthetic fixtures used strictly to illustrate geometric ranking mechanics. They do **not** represent empirical embedding model quality or semantic accuracy.
