"""Contagem local do tokenizer do Qwen instalado pelo Ollama.

Sem o tokenizer correspondente, conserva o teto por bytes UTF-8.
"""

from functools import lru_cache
import json
import os
from pathlib import Path

from orcamentos_roer import MODELO_OLLAMA_PADRAO


@lru_cache(maxsize=1)
def _tokenizer_qwen():
    try:
        from tokenizers import Tokenizer
    except ImportError:
        return None
    raiz = Path(os.environ.get("OLLAMA_MODELS", Path.home() / ".ollama/models"))
    manifesto = raiz / "manifests/registry.ollama.ai/library/qwen3.5/9b"
    try:
        camadas = json.loads(manifesto.read_text(encoding="utf-8"))["layers"]
        for camada in camadas:
            if camada.get("mediaType") != "application/vnd.ollama.image.json":
                continue
            algoritmo, separador, valor = camada["digest"].partition(":")
            if algoritmo != "sha256" or not separador or len(valor) != 64:
                continue
            blob = raiz / "blobs" / f"sha256-{valor}"
            dados = json.loads(blob.read_text(encoding="utf-8"))
            if isinstance(dados, dict) and "model" in dados and "pre_tokenizer" in dados:
                return Tokenizer.from_file(str(blob))
    except (OSError, KeyError, ValueError, TypeError):
        return None
    return None


def contar(texto, provedor, modelo):
    """Conta com o tokenizer instalado ou devolve o limite por bytes."""
    tokenizer = _tokenizer_qwen() if (provedor, modelo) == ("ollama", MODELO_OLLAMA_PADRAO) else None
    if tokenizer is None:
        return len(texto.encode("utf-8")), False
    return len(tokenizer.encode(texto, add_special_tokens=False).ids), True
