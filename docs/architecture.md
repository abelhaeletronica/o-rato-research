# Architecture & Provenance

O Rato is organized as a set of composable Python CLI modules under `rato/scripts/`, unified by an interactive terminal launcher (`rato_toca.py` / `rato.sh`) and shared infrastructure modules.

## Module Overview

### Pipeline & User-Facing Modules

- `converter.py` & `pdf_texto.py`: Conservative PDF text-layer preflight (`pdf_texto.py`, never alters source PDFs) and Markdown conversion (`converter.py`, delegating to external `docling`).
- `limpar.py`: Structural and typographic normalization of extracted Markdown, with optional local LLM assistance.
- `catalogar.py`: Bibliographic metadata extraction and YAML frontmatter cataloging.
- `roer.py`: Main reading, chunking, multi-round synthesis, summary sheet generation, and incremental resume pipeline.
- `escavar.py`: Extraction of conditions of abstraction from raw readings.
- `digerir.py`: Cross-document thematic synthesis across readings/sheets.
- `farejar.py`: Indexing (`atualizar-indice`), conceptualization (`atualizar-conceitos`), and textual/semantic/hybrid search over the SQLite/FTS5 database and JSONL vector store.
- `rato_toca.py` & `rato.sh`: Interactive TUI menu (`Toca`) and shell entry point.

### Shared Infrastructure

- `config_rato.py`: Relative default paths (`textos roidos/`, `fontes/PDF/`, `rato/biblioteca_referencias.sqlite`, `.embeddings/`), local Ollama endpoints, and `carregar_env_local()`.
- `orcamentos_roer.py` & `perfis_rato.py`: Pure model constants, token output budgets, operational profiles, and CLI command composition.
- `inferencia_rato.py` & `openai_responses.py`: Shared HTTP transports for Ollama (`/api/generate`, `/api/embed`, `/api/embeddings`) and the OpenAI Responses API (including usage/cost logging).
- `documentos_rato.py`: YAML frontmatter parsing/serialization, atomic file writes, and POSIX `fcntl` file locking.

### Structured Generation, Canonical Records & Provenance

- `contratos_roer.py`: JSON Schemas (`jsonschema`) and deterministic Markdown projection for `leitura` (part reading), `sintese` (intermediate synthesis), and `ficha` (final sheet).
- `geracao_estruturada_roer.py` & `fluxo_estruturado_roer.py`: Single-call structured transport and orchestration of reading, synthesis, and final sheet stages, including retries and resume logic.
- `registros_roer.py`: Persists canonical generation records in `geracoes-canonicas/` (independent of the legacy v2 cache `.cache_indexador/`). Each record stores the validated JSON object, content hash, raw provider response, provider metadata, generation signature (`v3`), and Python-assigned scope. Rejected model outputs are written to `diagnosticos/` and excluded from resume.
- `identidade_operacional.py`: Computes deterministic operational identities (`obra_id`, `documento_id`, `chunk_id`) and publication provenance, supporting legacy documents without `obra_id` (`legado`).
- `inventario_documental.py`: Exports standalone documentary inventories from raw readings.
- `identificadores_bibliograficos.py` & `explorar_bibliografia.py`: Conservative extraction of DOIs/ISBNs/identifiers and read-only external lookup via OpenAlex and Crossref APIs.

### Persistence & Retrieval Layers

- `banco_rato.py`: Shared SQLite connection, schema management, metadata synchronization, and FTS5 virtual table indexing (`rato/biblioteca_referencias.sqlite`).
- `embeddings_store.py`: Additive JSONL vector storage (`.embeddings/`), decoupled from search and provider calls.
- `farejar.py`: Combines FTS5 lexical matching with cosine similarity over stored embeddings for textual, semantic, and hybrid retrieval.
