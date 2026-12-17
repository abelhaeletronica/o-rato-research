# Metadata in the FTS5 index and IDF weighting in BM25

Supplementary material on the retrieval technologies implemented in O-Rato. The experiment investigates the mathematical consequences of one decision about how the searchable corpus is constituted — whether provenance metadata are part of the lexical index — and how that interacts with IDF weighting in BM25. It does not aim to show the superiority of any search configuration.

The experiment is a deterministic case study on a synthetic corpus of eight records. It is not a statistical experiment; no inference beyond this corpus is claimed.

## Contents

| Path | What it is |
|---|---|
| `original/experimento_bm25_fatorial.py` | The audited script, byte for byte. Never modified. |
| `results/resultados_bm25_fatorial_sqlite-3.53.1.csv` | Results produced in the audit environment (Python 3.12.13, SQLite 3.53.1, macOS arm64). |
| `results/resultados_bm25_fatorial_sqlite-3.46.1.csv` | Results verified by Gepetito (Python 3.13.5, SQLite 3.46.1). See "Provenance of the two CSVs". |
| `audit/parecer-01…04` | The four audit opinions, in Portuguese, as issued on 2026-12-17. Publication versions: local file paths and references to unpublished material were edited and marked with `[…]`. |
| `audit/sondagem_sensibilidade.py` and `.saida.txt` | Probe used as evidence for the first opinion (not part of the published experiment). |
| `supplementary/comparar_csv.py`, `saida_comparacao_csv.txt` | Field-by-field comparison of two result CSVs with a ULP tolerance for `score_fts5`. |
| `supplementary/gerar_empates.py`, `empates.csv` | Table of exact ties derived from the results (the CSV itself is not altered). |
| `SHA256SUMS` | Checksums of the original script and the two CSVs. |

## Design

**Corpus.** Eight records `(titulo, caminho, tipo, texto)`; the same records in every treatment. Some titles and texts repeat across records (records 1 and 4 share a text, as do 3 and 5), so exact ties are a property of the corpus.

**Factors (2 × 2).**

| Config | Metadata (`titulo`, `caminho`, `tipo`) in the index | IDF in the score | Score source |
|---|---|---|---|
| A | indexed | applied | native `bm25()`; the script's formula reproduces it (`math.isclose`, `rel_tol=1e-10`) |
| B | indexed | replaced by 1 | script's own reimplementation; no native reference |
| C | `UNINDEXED` | applied | native `bm25()`; reproduced as for A |
| D | `UNINDEXED` | replaced by 1 | script's own reimplementation; no native reference |

**Queries.** `"memoria"`, `"memoria" OR "barro"`, `"memoria" OR "vidro"`.

**BM25.** `k1 = 1.2`, `b = 0.75`, tokenizer `unicode61` (which removes diacritics: `Memória` → `memoria`). Term frequencies and record lengths come from `fts5vocab(…, instance)`; lengths sum all **indexed** columns, exactly as native `bm25()` does.

## What the results demonstrate, and what remains a hypothesis

| Statement | Status |
|---|---|
| Indexing metadata changes the **set** of retrieved records (e.g. records 2 and 3 match `memoria` only through the title in A and B). | Demonstrated, by construction. |
| Indexing metadata changes the **ordering** (e.g. in `memoria OR barro`, record 4 leads record 1 in A and B, but the two tie exactly in C and D). | Demonstrated on this corpus. |
| The score does not distinguish occurrences in metadata from occurrences in the body text. | Demonstrated for `bm25()` **without column weights** — for all of its parts (IDF, term frequency, record length), not only the IDF. |
| In A, the queried term `memoria` appears in 4 of 8 records, so its IDF is `log 1 = 0`, raised to FTS5's floor of 1e-6; the order is then decided by negligible differences. | Demonstrated, and **dependent on N = 8**: adding one neutral record removes the effect (`audit/sondagem_sensibilidade.saida.txt`). It is a boundary case of the floor, not a gradual attenuation. |
| "IDF does not change the set of retrieved records." | A logical property of `MATCH` (boolean); not an empirical finding. |
| "IDF attenuates the effects of metadata repetition in general." | **Not demonstrated.** Open hypothesis. |

## Declarations to make when reporting the experiment

1. FTS5 floors the IDF at 1e-6 (`max(1e-6, log((N − df + .5) / (df + .5)))`) and returns the score with inverted sign (lower is better). The script reproduces both.
2. Configurations B and D are the script's own reimplementation without IDF; they have no native FTS5 counterpart, so their magnitudes are not comparable with A and C — only their orderings are.
3. Ties. The `rank` column orders by `(score, id)`: the tie-break by `id` is the script's choice; SQLite does not guarantee an order among ties. There are 14 groups of exactly tied records (`supplementary/empates.csv`).
4. The result for A is specific to a corpus of N = 8 in which the term reaches df = N/2.
5. Versions of SQLite and Python, and the hashes of the CSVs (below).

## Reproducibility

```bash
python3 -I original/experimento_bm25_fatorial.py   # writes the CSV next to the script
cd supplementary && python3 -I comparar_csv.py ../results/<csv-A> ../results/<csv-B>
```

Run the script from a **copy** in a temporary directory: it writes `resultados_bm25_fatorial.csv` beside itself.

| Item | Bytes | MD5 | SHA-256 |
|---|---|---|---|
| Script | 3281 | `c623821ff64b5c33a9ebce466c19b7b0` | `af4047e77110f147fdf2415b1e6ce40bf488b1820213002fe7ee01766c5084ed` |
| CSV, SQLite 3.53.1 | 24751 | `7bab08c5be04980b8c915f28e6c38e22` | `f6836fd554b0274d21b92c9844ee7a52f3103ccd2ac58765d0675a649fee14ad` |
| CSV, SQLite 3.46.1 | 24731 | `e7b32c0304f51b9e89a872c98afd6c6c` | `332579cc75d696085943bc4d96023f512d5775bf4f2fd327763c6fd8f1975666` |

Both runs are deterministic and the scripts are identical. The two CSVs differ in **28 of 2,880 cells, all in `score_fts5`, each by 1 ULP** (relative error ≤ 1.28e-16). The `score` column computed in Python, `rank`, `tf`, `df`, IDF values, lengths, retrieved sets and the native ordering (including the 14 tie groups) are identical. The 20-byte size difference is exactly the extra trailing digit in 20 of those 28 values. The difference is confined to the value returned by SQLite's native `bm25()`; whether it comes from the SQLite version or from the platform (e.g. fused multiply-add on different architectures) was **not isolated**. For reproduction tests, compare with `comparar_csv.py` (exact on every column except `score_fts5`, ≤ 2 ULP there) rather than by file hash.

### Provenance of the two CSVs

- The 3.53.1 CSV is the file produced from the original script (identical to the file kept by the authors).
- The 3.46.1 CSV is the file Gepetito verified. It was reconstructed from a text copy and written here with CRLF line terminators (the `csv` module's default). The result matches the MD5, SHA-256 and size Gepetito declared, so it is byte-identical to the verified file. Python 3.13.5 and SQLite 3.46.1 are as reported by Gepetito and were not independently verified; the platform was not reported.

## Recommendations and their status

Classification from the audit (see `audit/parecer-04-classificacao-das-recomendacoes.md`):

| Item | Category | Status |
|---|---|---|
| Declare the 1e-6 floor, inverted sign, and B/D as reimplementations | Indispensable | Done in this README; to be carried into any write-up |
| Declare ties and the `id` tie-break (in the text or the CSV) | Indispensable | Done here and in `supplementary/empates.csv`; no new column added to the CSV (that would alter the script and the hashes) |
| Restate the IDF conclusion as specific to the N = 8 corpus | Indispensable | **Pending in the write-up** |
| Do not present "IDF does not alter the retrieved set" as an empirical finding | Indispensable | **Pending in the write-up** |
| Record software versions and hashes; compare `score_fts5` with tolerance | Indispensable | Done here (table above, `comparar_csv.py`) |
| Sweep over N | Optional if the conclusion is restricted; indispensable if kept in general terms | Not added to the experiment; `audit/sondagem_sensibilidade.py` exists as audit evidence only |
| Column-weights condition (`bm25(t, w…)`) | Optional | Not added; one illustrative run is in the audit probe |
| Remove duplicated records; restructure the CSV; parameterized queries; separate title/path/type | Optional | Not done (would change the audited script) |

## Relation to the historical Farejar

The eight editor-history versions of `farejar.py` recorded on 2026-05-30 (not included in this directory) create `chunks_fts` with the columns `titulo, caminho, tipo, texto` (all indexed), rank with `bm25(chunks_fts)` without weights, and build queries as quoted terms joined by `OR`. This matches configuration A/B of the experiment. The eight versions agree on these points, so the correspondence does not depend on which of them is taken as reference.

## Limitations to state when reporting

- Synthetic corpus, N = 8, three queries; no statistical generalization.
- Conclusions hold for FTS5 `bm25()` with `k1 = 1.2`, `b = 0.75`, tokenizer `unicode61` with diacritics removed, and a scheme in which metadata share terms with the body text.
- Only the scoring mechanics are examined, not relevance judgments.
- The real Rato corpus was not evaluated; ecological validity is untested.
- Constant tokens from metadata (`md`, `referencia`, and the single letters from the path) lengthen every record and flatten length normalization; "metadata" is a bundle of changes, not a single isolated variable.
