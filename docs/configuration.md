# Configuration, privacy and optional integrations

Paths are relative to the project root. Originals under review are in
`textos-por-limpar/`, approved originals in `textos-limpos/`, generated work in
`fichas/`, and the active database at `rato/biblioteca_referencias.sqlite`.
Documentary vectors are in `.embeddings-documentais/`. Caches and local integration
settings are in `.rato/`. These are user data and are excluded from the public package.

## Text generation and local retrieval

BGE-M3 indexing and query embeddings use Ollama locally. OpenAI is used for text
generation when the researcher selects a remote provider. Do not configure OpenAI
embeddings for the operational corpus. Model names are configurable operational
profiles, and access to a named model is an external requirement.

Copy `rato/chave.env.example` to `rato/chave.env` if needed and set the API key
locally, or supply `OPENAI_API_KEY` through the environment. Never commit the filled
file. Loading the file does not overwrite existing environment variables.

Selecting a remote text provider sends the chosen source passages, prompts and
context to that provider and may incur costs. Raw responses and usage records can
be persisted locally. Provenance checks do not make a remote provider local.
The core can use local text models when the corresponding Ollama models are available.

## Digerir through a private GitHub issue

This optional integration is disabled until `.rato/configuracao/github.json` is
configured. No account or private repository identifier is shipped as a default.
Authenticate GitHub CLI separately. The `dialogo` section requires `repositorio`,
`repo_id`, `conta_id`, `dono_id`, `issue_id` and `numero`. Obtain the numeric identifiers
from your own authenticated GitHub account, repository and issue. No credentials
belong in this JSON file. The repository must be private, and the authenticated
account must match the configured researcher account.

Post `#digerir` on the first line, optional `De: YYYY-MM-DD` and `Até: YYYY-MM-DD`
lines, and the research question. Later comments continue the conversation. Post
`#fichar` alone to request the final consideration and save the dialogue. Each
interpretive turn authorizes sending the frozen evidence and relevant dialogue
to the configured remote text provider. Private repository participants can read it.

`python rato/scripts/dialogo_digerir.py verificar` checks your settings.
On macOS, `instalar` installs a user LaunchAgent that polls every two minutes while
the session is active and the library is mounted. It does not wake a sleeping Mac.
Closing or locking the issue pauses processing. Reopening can process pending comments.
Only one conversation is active in the configured issue. Edits do not trigger a new turn.

A separate optional `sala` section has `repositorio` and `numero` for importing a
research discussion into the local timeline. `RATO_PESQUISA` can point to a local
research-notes repository. Existing credentials and private records stay local.

## Language

Use `--idioma en|pt` or `RATO_IDIOMA`. Presentation language does not translate
source documents, generated content, schema names or prompts.

For example, after replacing every placeholder and numeric ID with your own values,
create this local file. The numbers below are illustrative and are not defaults.

```json
{
  "dialogo": {
    "repositorio": "OWNER/PRIVATE_REPOSITORY",
    "repo_id": 1,
    "conta_id": 1,
    "dono_id": 1,
    "issue_id": 1,
    "numero": 1
  }
}
```

GitHub CLI can report identifiers using `gh api user --jq .id`,
`gh api repos/OWNER/REPOSITORY --jq .id`, and
`gh api repos/OWNER/REPOSITORY/issues/NUMBER --jq .id`.
Never add your filled configuration to source control.

## Optional multivector comparison

The isolated process `motor_multivetores.py` requires an inference environment
with NumPy, PyTorch and FlagEmbedding, plus a local BGE-M3 model directory
containing the ColBERT projection weights. Set `RATO_FLAG_PYTHON` to that
environment's Python executable and `RATO_BGE_M3` to that model directory.
The process runs offline after dependencies and weights have been installed
separately. These weights are not part of this package. The three synthetic
examples exercise lexical and dense retrieval; they do not load this backend.
