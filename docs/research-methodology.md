# Research Methodology

O Rato is designed around a deliberate separation of responsibilities so that computational mediation in scholarly reading remains inspectable rather than opaque.

## Division of Responsibilities

1. **Python Infrastructure (Deterministic Control & Provenance)**
   - Splits documents into bounded chunks and assigns deterministic operational identifiers (`obra_id`, `documento_id`, `chunk_id`).
   - In the structured JSON pipeline of `roer.py`, enforces JSON Schemas (`contratos_roer.py`), output token budgets (`orcamentos_roer.py`), and structural provenance.
   - Renders `roer.py` Markdown artifacts deterministically from validated JSON objects (`registros_roer.py`); derived Markdown files remain ordinary editable files on disk rather than immutable artifacts.
   - Preserves rejected structured responses in `diagnosticos/` alongside validated outputs in `geracoes-canonicas/`.
   - Maintains explicit SQLite/FTS5 and JSONL vector indices.

2. **Language Models (Bounded Interpretive Proposals)**
   - In the structured `roer.py` pipeline, generate JSON proposals for per-part readings (`leitura`), intermediate round syntheses (`sintese`), and final consolidation (`ficha`) under JSON Schema constraints (`contratos_roer.py`).
   - In `escavar.py`, `digerir.py`, `farejar.py`, `limpar.py`, and the legacy Markdown mode of `roer.py`, generate free-form Markdown/text without JSON Schema validation.
   - Operate with Portuguese-language prompts and do **not** control chunk boundaries, provenance identifiers, file persistence, or index updates.

3. **Embedding Models (Geometric Similarity)**
   - Produce dense vector representations stored append-only in `.embeddings/`.
   - Support semantic and hybrid retrieval in `farejar.py` alongside lexical FTS5 search.
   - Vector proximity is treated as a finding aid, not as semantic proof or conceptual equivalence.

4. **The Researcher (Epistemic Judgment & Verification)**
   - Selects sources, curates bibliographic metadata, and chooses local vs. remote execution profiles.
   - Inspects `diagnosticos/`, `geracoes-canonicas/`, raw readings, and source texts (`textos roidos/`) to verify claims, attributions, and low-confidence zones (`zonas_de_baixa_confianca`).
   - Holds sole responsibility for scholarly interpretation, citation, and epistemic validation.

## Structural Validity vs. Interpretive Fidelity

In the structured JSON pipeline of `roer.py`, O Rato enforces **structural validity** (schema compliance, required fields, non-empty required sections, and traceable generation signatures) and **technical provenance** (hashing inputs, models, prompts, and scopes). Other modules (`escavar.py`, `digerir.py`, `farejar.py`, `limpar.py`) do not apply JSON Schema validation.

**Structural compliance and technical provenance do not certify interpretive fidelity.** A schema-valid reading or synthesis may still omit nuance, misread an argument, or hallucinate emphasis. O Rato's intermediate inscriptions exist specifically to make such discrepancies observable and auditable by the researcher.
