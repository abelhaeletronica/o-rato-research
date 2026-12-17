# Historical scripts

This directory preserves source-code snapshots as primary documents of the development of O-Rato. They are archival copies, not the executable version of the project.

## `2026-05-30/221946/farejar.py`

- **Original script:** `rato/scripts/farejar.py` in the O-Rato development workspace.
- **Preserved source:** Visual Studio Code local file history, entry `zZN0.py` for that script. The source copy was read from `~/Library/Application Support/Code/User/History/78206225/zZN0.py`.
- **Documentary timestamp:** 2026-05-30 22:19:46, Europe/Lisbon, as recorded in the editor's `entries.json`. This is the timestamp of the preserved editor entry, not proof of an execution at that time.
- **Function:** command-line indexing and retrieval of passages from a local academic library. This version supports textual search and embedding-based similarity over JSONL or SQLite records; its `farejar` command presents retrieved results without a generative interpretation step.
- **SHA-256 of the preserved source and this copy:** `b97c7910c14b26ee7bddf979f86bda286ab0d00809d8ff449d5de3dfd84f7882`.

The file was copied byte for byte. Its code was not updated to current dependencies or behavior.

## Related retrospective experiment

In the preserved `2026-05-30/221946/farejar.py`, the `chunks_fts` table is created with the columns `titulo`, `caminho`, `tipo` and `texto`, all indexed; passages are ranked with `bm25(chunks_fts)` without column weights, and text queries are built as quoted terms joined by `OR`. A **retrospective experiment carried out on 2026-12-17** examines the consequences of this configuration — metadata in the lexical index and IDF weighting — on a synthetic corpus of eight records: [`../experiments/bm25-fts5-metadata-idf/`](../experiments/bm25-fts5-metadata-idf/README.md). The experiment is not a record of any run made when this snapshot was written, and it does not alter the snapshot.
