# Installation and a new library

Use Python 3.12+ on a POSIX platform. SQLite must support FTS5. Install into a
virtual environment from the repository root:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r rato/scripts/requirements-roer.txt -r rato/scripts/requirements-pdf.txt
python -c "import sqlite3; c=sqlite3.connect(':memory:'); c.execute('CREATE VIRTUAL TABLE t USING fts5(body)'); print('FTS5 OK')"
PYTHONPATH=rato/scripts python -B -m unittest discover -s tests
```

For PDF conversion, additionally install `rato/scripts/requirements-pdf.txt` and
configure the external Docling executable. Markdown import does not require Docling.

Create a new library, with no documents in its input directories and no existing database:

```sh
python rato/scripts/arrumar.py iniciar --executar
python rato/scripts/importar_markdown.py /path/to/your/source.md
```

Review the imported file in `textos-por-limpar/`, including its frontmatter. Move it
to `textos-limpos/` to approve that version. The import operation has already
registered its identity in the review area. Then update the textual index:

```sh
python rato/scripts/arrumar.py texto
python rato/scripts/farejar.py buscar "your question" --busca palavras
```

For local semantic retrieval, install and start Ollama independently and obtain
the `bge-m3` model through its normal installation workflow. Then index an approved original:

```sh
python rato/scripts/arrumar.py indexar-original --documento textos-limpos/source.md --executar
python rato/scripts/farejar.py buscar "your question" --busca hibrida
```

For all approved originals, use `arrumar.py reindexar-corpus --executar`. Repeat the
same command after interruption to reuse complete, current records and valid
checkpoints. The summary is `.rato/arrumar/reindexacao.json`. Sources without current
P6 approval are reported as excluded. This does not generate reading sheets.

Initialize refuses existing databases and P6 registries. It is not a migration or
reset command. Keep your own backup before migrating an existing research library.
Use `rato/scripts/rato.sh ajuda` and each module's `--help` for available options.
