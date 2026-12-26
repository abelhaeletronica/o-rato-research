# Architecture and provenance

Caçar imports Markdown or converts external formats into a review area. The
researcher approves a source by moving it into `textos-limpos/`.

Arrumar is the writer of the retrieval indices. It maintains source identity P6,
SQLite/FTS5, structural metadata and documentary BGE-M3 JSONL. It also removes
stale retrieval entries after sources move or leave the approved area. A batch
operation can rebuild embeddings while preserving resumable checkpoints.

Roer reads approved sources, saves raw readings and canonical generation records,
and produces interpretive sheets. The imanent synthesis can retrieve relationships
and singularities inside the original using the Arrumar embeddings. The relational
stage retrieves other originals locally and gives verified text to the text model.
Models receive passages, not vector arrays. Raw readings remain available.

Farejar opens the retrieval index for reading. Lexical, dense semantic and hybrid
search operate on approved originals. Optional multivector comparison reranks a
bounded candidate set. Selecting and writing search sheets is separate from index maintenance.

Digerir retrieves dated notes, searches, sheets and optional research records into
a temporary SQLite FTS5 index. It does not add their vectors to the original-source
corpus. The optional GitHub dialogue freezes the selected evidence, preserves
comment versions and consolidates a conversation in `fichas/digerir/`.

P6 records live in `proveniencia/identidades/registro.jsonl`. SQLite contains a
projection. Documentary vector records identify a source version, policy and exact
character and UTF-8 byte intervals. Textual and vector source hashes are checked
when passages are recovered. Enlarged reading context is recorded separately from
the segment that contributed the retrieval score.

Reading parts and vector segments serve different purposes. Existing raw readings
are not invalidated by a vector segmentation change. Bibliographic metadata and
structural labels do not become lexical scoring text merely by being recorded.

Operational code is in `rato/scripts/`, automated tests in `tests/`, and tokenizer
resources in `rato/recursos/tokenizadores/`. The public package includes neither a
researcher's corpus nor operational databases, embeddings, caches or private settings.
The MCP server and publication infrastructure are maintained separately.
