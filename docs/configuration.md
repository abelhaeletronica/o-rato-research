# Configuration & Credentials

## Default Directory Layout

All operational paths in `rato/scripts/config_rato.py` are relative to the repository root:

| Path | Purpose |
|---|---|
| `fontes/PDF/` | Source PDF documents |
| `textos roidos/` | Cleaned Markdown texts ready for `roer.py` and `farejar.py` |
| `fichas/` | Generated raw readings, canonical records (`geracoes-canonicas/`), diagnostics (`diagnosticos/`), and final sheets |
| `rato/biblioteca_referencias.sqlite` | SQLite + FTS5 search database |
| `.embeddings/` | Additive JSONL embedding files |
| `.cache_indexador/` | Legacy v2 stage cache |
| `rato/logs/` | Execution integrity and API usage logs (`.jsonl`) |
| `rato/chave.env` | Local credentials file (git-ignored; never commit) |

## Credentials Setup

O Rato never ships with API keys or tokens. To configure remote OpenAI inference or embeddings:

1. Copy the template file:
   ```bash
   cp rato/chave.env.example rato/chave.env
   ```
2. Edit `rato/chave.env` and set `OPENAI_API_KEY=...`, or export `OPENAI_API_KEY` directly in your shell environment.

`config_rato.carregar_env_local()` reads `KEY=VALUE` pairs from `rato/chave.env` **without overwriting** variables already set in `os.environ`.

> [!WARNING]
> **Remote API Privacy, Defaults & Cost Notice:**
> - **Provider defaults:** In the interactive `Toca` menu, `ROER`, `ESCAVAR`, `DIGERIR`, and conceptual writing in `FAREJAR` default to the `openai` profile unless you select `ollama` or `hibrido`. In direct CLI invocations, `roer.py`, `escavar.py`, and `digerir.py` default to `ollama`, whereas `farejar.py conceituar` defaults to `openai` for `--provedor-chat` and `--provedor-relacoes`.
> - **Transmitted content:** When using remote providers (OpenAI Responses API or OpenAI embeddings), document chunks, prompts, search queries, and—in `farejar.py` relation evaluation—source file paths (`caminho` / `arquivo_jsonl`) are transmitted over the network to the external provider. Use local Ollama models if your corpus or local paths must remain strictly offline.
> - **Token budgets, retries & cost estimates:** Output token caps (`orcamentos_roer.py`), bounded retries on structural rejection or truncation, and local cost estimates (`openai_responses.py`, logged to `rato/logs/*.jsonl`) are approximate operational controls—not official provider billing. Prompts and raw model responses are also persisted locally in `geracoes-canonicas/` and `diagnosticos/`.

## Interface Language (`en` / `pt`)

The public edition defaults to **English (`en`)** for the interactive `Toca` menu, `rato/scripts/rato.sh`, and CLI help/user-facing messages across the main operational modules (`roer.py`, `farejar.py`, `escavar.py`, `digerir.py`, `limpar.py`, `converter.py`, `catalogar.py`).

Language selection follows the precedence `--idioma en|pt` > `RATO_IDIOMA` environment variable > active `Toca` session > `en` default. Changing the interface language affects only terminal presentation and never alters source text handling, prompts, JSON schemas, generation signatures, or produced documents.

## Local Inference (Ollama)

By default, `config_rato.py` expects an Ollama server at:

- `http://localhost:11434/api/generate`
- `http://localhost:11434/api/embed`

Operational profiles in `perfis_rato.py` and `orcamentos_roer.py` define model defaults, output token budgets, context sizes, temperatures, and `think` parameters for local and remote runs, and can be overridden via CLI flags.
