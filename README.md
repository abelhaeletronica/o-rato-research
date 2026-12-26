# O Rato — An Experimental Infrastructure for Researchers

O Rato is an experimental research instrument for documentary interpretation,
retrieval and reflection on a research trajectory. This experimental release is **v0.2.0**.
Citation metadata and archival identifiers are provided below.

## Workflow

1. **Caçar** converts or imports a source into Markdown for human review.
2. **Arrumar** indexes approved originals with SQLite FTS5 and local BGE-M3.
3. **Roer** generates raw readings and an interpretive sheet. It can relate parts
   of the same original and retrieve passages from other approved originals.
4. **Farejar** offers lexical, semantic and hybrid searches with source verification.
5. **Digerir** reflects on dated research records using a temporary lexical index.
   Optional dialogue through a configured private GitHub issue preserves the exchange.

Only approved originals in `textos-limpos/` feed the operational retrieval index.
Generated sheets can become sources through a new import and approval cycle.
The former Escavar interpretation is integrated into the Roer sheet.

## Installation and first use

Python 3.12+ and a POSIX platform are required. The current operational environment
is macOS. A complete installation on other operating systems remains unverified.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r rato/scripts/requirements-roer.txt -r rato/scripts/requirements-pdf.txt
PYTHONPATH=rato/scripts python -B -m unittest discover -s tests
python rato/scripts/arrumar.py iniciar --executar
python rato/scripts/importar_markdown.py --help
```

Initialize only a new, empty library. Review an imported Markdown in
`textos-por-limpar/`, then move it to `textos-limpos/` to approve it. Run Arrumar
before Roer. Follow [installation](docs/installation.md) for the complete sequence.
Optional PDF conversion requires the PDF dependencies and an external Docling installation.

## Retrieval and segmentation

BGE-M3 embeddings are local. Flexible segments group paragraphs around 500 words,
with a target range of 150–900 words, no overlap and a ceiling of 2048 tokenizer
tokens. Structural boundaries and token limits can produce shorter segments.
The verified tokenizer is bundled in `rato/recursos/tokenizadores/`.
JSONL records retain exact source intervals and hashes. FTS5 also indexes complete
originals for document-level lexical ranking.

## Documentation and reproducible examples

- [Architecture and provenance](docs/architecture.md)
- [Installation](docs/installation.md)
- [Configuration and privacy](docs/configuration.md)
- [Research methodology](docs/research-methodology.md)
- [Limitations](docs/limitations.md)
- [Three offline examples](examples/README.md)

The examples use original synthetic texts and simulated model responses. They do
not require a corpus, API keys, a GitHub account or an inference service.

## License and academic attribution

Software is distributed under [GPL-3.0-or-later](LICENSE).
Copyright (C) 2026 Gustavo Teodoro de Assis. Academic authorship and ORCID remain
in [CITATION.cff](CITATION.cff). The BGE-M3 tokenizer has separate upstream notices
in its resource directory. Synthetic examples are covered by `examples/LICENSE-DATA`.
A software license does not grant rights to the documents processed by users.

The [concept DOI](https://doi.org/10.5281/zenodo.25093574) identifies the project series.
The previously published v0.1.1 has [version DOI 10.5281/zenodo.25093575](https://doi.org/10.5281/zenodo.25093575).
The archived **v0.2.0** has [version DOI 10.5281/zenodo.25664934](https://doi.org/10.5281/zenodo.25664934).
Citation metadata on the main branch refers to this verified archive; the release tag remains unchanged.

The previously published [BM25/FTS5 metadata-and-IDF experiment](experiments/bm25-fts5-metadata-idf/README.md)
and its audit records are retained as academic supplementary material.

[Historical source snapshots](legacy-scripts/README.md) remain available as
academic primary documents. They are separate from the operational scripts.
