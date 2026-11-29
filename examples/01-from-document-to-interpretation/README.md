# Experiment 01 — From Document to Interpretation

## Objective

Demonstrate O Rato's full documentary pipeline (`roer.processar_documento`) on an original synthetic Markdown document (`source/collective_earthwork_memory.md`), from chunking and per-part reading to intermediate synthesis, final research note publication, and canonical provenance recording.

## Procedure

1. Copies the synthetic document into an isolated `textos roidos/` folder.
2. Runs `roer.processar_documento` in `completo` mode (`chunk_palavras=90`, `chunk_sobreposicao=15`) with `fluxo_estruturado_roer.gerar` and `roer.chamar_embeddings` mocked offline and network sockets blocked.
3. Splits the text into multiple parts, runs structured readings, intermediate syntheses (`sintese_r1_*`), and `ficha_final`, indexes SQLite FTS5, and writes embeddings.

## Reproduction

```bash
PYTHONPATH=rato/scripts .venv/bin/python examples/01-from-document-to-interpretation/run.py
# Or inspect generated artifacts in a new or empty directory:
PYTHONPATH=rato/scripts .venv/bin/python examples/01-from-document-to-interpretation/run.py --workdir /tmp/rato-exp01
```

## Inspecting Artifacts (`--workdir /tmp/rato-exp01`)

- `fichas/leituras-brutas/LEITURA_*.md`: Published raw per-part readings.
- `fichas/fichas-finais/FICHA_*.md`: Final synthesized research note.
- `fichas/leituras-brutas/geracoes-canonicas/*.json`: Canonical validated JSON records, raw provider responses, hashes, and generation signatures (`v3`).
- `fichas/inventarios-documentais/*.json`: Standalone documentary inventory exported from the reading.
- `rato/biblioteca_referencias.sqlite` & `.embeddings/`: Indexed chunks and vector store.

## Limitations

Model outputs and embedding vectors are simulated in memory; this experiment validates pipeline orchestration and inscription persistence, not empirical LLM or embedding quality.
