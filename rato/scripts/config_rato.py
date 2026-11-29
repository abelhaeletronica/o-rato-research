"""Configuração operacional e caminhos padrão compartilhados do Rato.

Este módulo não executa I/O nem altera ``os.environ`` durante a importação.
Constantes puras de modelos e orçamentos permanecem em ``orcamentos_roer.py``.
"""

from __future__ import annotations

import os
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
ENV_FILE_PADRAO = REPO_ROOT / "rato" / "chave.env"

TEXTOS_ENTRADA_PADRAO = Path("textos roidos")
PDFS_PADRAO = Path("fontes/PDF")
SQLITE_BUSCA_PADRAO = Path("rato/biblioteca_referencias.sqlite")
EMBEDDINGS_DIR_PADRAO = Path(".embeddings")

OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"
OLLAMA_EMBED_URL = "http://localhost:11434/api/embed"
OLLAMA_EMBED_LEGACY_URL = "http://localhost:11434/api/embeddings"


def carregar_env_local(caminho: Path = ENV_FILE_PADRAO) -> None:
    """Carrega variáveis KEY=VALUE sem sobrescrever variáveis já definidas no ambiente."""
    if not caminho.exists():
        return
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        chave = chave.strip()
        valor = valor.strip().strip('"').strip("'")
        if chave and chave not in os.environ:
            os.environ[chave] = valor
