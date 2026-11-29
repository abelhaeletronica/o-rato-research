"""Mecanismos compartilhados de comunicação com Ollama e geração de embeddings.

Preserva ``openai_responses.py`` para geração na Responses API e delega a cada
consumidor suas políticas próprias de retentativa, validação e telemetria.
"""

from __future__ import annotations

import os
import time
from typing import Any, Callable

import requests

from config_rato import (
    OLLAMA_EMBED_LEGACY_URL,
    OLLAMA_EMBED_URL,
    OLLAMA_GENERATE_URL,
)

OPENAI_EMBEDDINGS_URL = "https://api.openai.com/v1/embeddings"


class FalhaGeracao(RuntimeError):
    def __init__(self, mensagem: str, registro: dict | None = None):
        super().__init__(mensagem)
        self.registro = registro or {}


def ollama_gerar(
    prompt: str,
    modelo: str,
    *,
    options: dict[str, Any] | None = None,
    think: bool | None = None,
    format: dict[str, Any] | str | None = None,
    timeout: int = 600,
    url: str = OLLAMA_GENERATE_URL,
) -> dict[str, Any]:
    """Executa uma chamada síncrona a ``/api/generate`` preservando parâmetros opcionais."""
    payload: dict[str, Any] = {
        "model": modelo,
        "prompt": prompt,
        "stream": False,
    }
    if options is not None:
        payload["options"] = options
    if think is not None:
        payload["think"] = think
    if format is not None:
        payload["format"] = format

    resposta = requests.post(url, json=payload, timeout=timeout)
    resposta.raise_for_status()
    dados = resposta.json()
    if not isinstance(dados, dict):
        raise ValueError("Resposta Ollama em formato inesperado")
    return dados


def ollama_embeddings_legado(
    textos: list[str],
    modelo: str,
    *,
    timeout: int = 600,
    url_legado: str = OLLAMA_EMBED_LEGACY_URL,
    post_fn: Callable[..., Any] | None = None,
) -> list[list[float]]:
    """Fallback para ``/api/embeddings``, gerando um embedding por chamada."""
    post = post_fn or requests.post
    embeddings: list[list[float]] = []
    for texto in textos:
        resposta = post(url_legado, json={"model": modelo, "prompt": texto}, timeout=timeout)
        resposta.raise_for_status()
        embedding = resposta.json().get("embedding")
        if not isinstance(embedding, list):
            raise RuntimeError("Resposta de embedding legado em formato inesperado")
        embeddings.append(embedding)
    return embeddings


def ollama_embeddings_lote(
    textos: list[str],
    modelo: str,
    *,
    tentativas: int = 3,
    timeout: int = 600,
    url: str = OLLAMA_EMBED_URL,
    url_legado: str = OLLAMA_EMBED_LEGACY_URL,
    post_fn: Callable[..., Any] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> list[list[float]]:
    """Gera embeddings para um lote no Ollama; divide o lote ou usa endpoint legado se necessário."""
    post = post_fn or requests.post
    dormir = sleep_fn or time.sleep
    payload = {"model": modelo, "input": textos}
    ultimo_erro: Exception | None = None
    for tentativa in range(tentativas):
        try:
            resposta = post(url, json=payload, timeout=timeout)
            resposta.raise_for_status()
            dados = resposta.json()
            embeddings = dados.get("embeddings")
            if embeddings is None and "embedding" in dados:
                embeddings = [dados["embedding"]]
            if not isinstance(embeddings, list) or len(embeddings) != len(textos):
                raise RuntimeError("Resposta de embeddings em formato inesperado")
            return embeddings
        except (requests.RequestException, RuntimeError) as exc:
            ultimo_erro = exc
            if tentativa < tentativas - 1:
                dormir(3 * (tentativa + 1))

    if len(textos) > 1:
        meio = len(textos) // 2
        return (
            ollama_embeddings_lote(
                textos[:meio], modelo, tentativas=tentativas, timeout=timeout,
                url=url, url_legado=url_legado, post_fn=post_fn, sleep_fn=sleep_fn,
            )
            + ollama_embeddings_lote(
                textos[meio:], modelo, tentativas=tentativas, timeout=timeout,
                url=url, url_legado=url_legado, post_fn=post_fn, sleep_fn=sleep_fn,
            )
        )

    try:
        return ollama_embeddings_legado(textos, modelo, timeout=timeout, url_legado=url_legado, post_fn=post_fn)
    except requests.RequestException as exc:
        raise RuntimeError(f"Ollama falhou ao gerar embedding: {ultimo_erro or exc}") from exc


def ollama_embeddings(
    textos: list[str],
    modelo: str,
    *,
    batch_size: int = 6,
    tentativas: int = 3,
    timeout: int = 600,
    url: str = OLLAMA_EMBED_URL,
    url_legado: str = OLLAMA_EMBED_LEGACY_URL,
    post_fn: Callable[..., Any] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> list[list[float]]:
    embeddings: list[list[float]] = []
    for i in range(0, len(textos), batch_size):
        lote = textos[i:i + batch_size]
        embeddings.extend(
            ollama_embeddings_lote(
                lote, modelo, tentativas=tentativas, timeout=timeout,
                url=url, url_legado=url_legado, post_fn=post_fn, sleep_fn=sleep_fn,
            )
        )
    return embeddings


def openai_embeddings_lote(
    textos: list[str],
    modelo: str,
    *,
    tentativas: int = 3,
    timeout: int = 600,
    url: str = OPENAI_EMBEDDINGS_URL,
    ao_registrar: Callable[[dict[str, Any], list[list[float]]], None] | None = None,
    post_fn: Callable[..., Any] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> list[list[float]]:
    """Envia um sublote de embeddings OpenAI preservando diagnóstico de erros HTTP permanentes."""
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY não configurada no ambiente")
    post = post_fn or requests.post
    dormir = sleep_fn or time.sleep
    ultimo_erro: Exception | None = None
    for tentativa in range(tentativas):
        try:
            resposta = post(
                url,
                json={"model": modelo, "input": textos},
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                timeout=timeout,
            )
            if 400 <= resposta.status_code < 500 and resposta.status_code not in {408, 429}:
                try:
                    erro = resposta.json().get("error", {})
                    mensagem = erro.get("message", "") if isinstance(erro, dict) else str(erro)
                except ValueError:
                    mensagem = "Resposta sem diagnóstico JSON"
                raise ValueError(f"HTTP {resposta.status_code}: {mensagem or 'Pedido recusado pela OpenAI'}")
            resposta.raise_for_status()
            corpo_resposta = resposta.json()
            break
        except ValueError as exc:
            raise RuntimeError(f"OpenAI falhou ao gerar embeddings: {exc}") from exc
        except (requests.RequestException, RuntimeError) as exc:
            ultimo_erro = exc
            if tentativa < tentativas - 1:
                dormir(3 * (tentativa + 1))
    else:
        raise RuntimeError(f"OpenAI falhou ao gerar embeddings: {ultimo_erro}")
    # Depois de um HTTP bem-sucedido, validação e contabilização não
    # pertencem à política de retentativa do transporte.
    embeddings = []
    try:
        dados = sorted(corpo_resposta.get("data", []), key=lambda item: item.get("index", 0))
        if [item.get("index") for item in dados] != list(range(len(textos))):
            raise RuntimeError("Indices de embeddings OpenAI invalidos")
        vetores = [item.get("embedding") for item in dados]
        if len(vetores) != len(textos) or not all(isinstance(v, list) for v in vetores):
            raise RuntimeError("Resposta de embeddings OpenAI em formato inesperado")
        embeddings = vetores
    finally:
        if ao_registrar is not None:
            ao_registrar(corpo_resposta, embeddings)
    return embeddings


def openai_embeddings(
    textos: list[str],
    modelo: str,
    *,
    tentativas: int = 3,
    lote_fn: Callable[[list[str], str, int], list[list[float]]] | None = None,
    **kwargs: Any,
) -> list[list[float]]:
    """Divide pedidos OpenAI por orçamento conservador de bytes UTF-8 (tokens <= bytes)."""
    lotes: list[list[str]] = []
    lote: list[str] = []
    tamanho = 0
    for indice, texto in enumerate(textos):
        tamanho_texto = len(texto.encode("utf-8"))
        if not texto.strip():
            raise RuntimeError(f"Entrada de embedding {indice + 1} vazia")
        if tamanho_texto > 8192:
            raise RuntimeError(
                f"Entrada de embedding {indice + 1} excede o limite conservador de 8192 bytes UTF-8; reduza o texto"
            )
        if lote and (tamanho + tamanho_texto > 200_000 or len(lote) >= 2048):
            lotes.append(lote)
            lote = []
            tamanho = 0
        lote.append(texto)
        tamanho += tamanho_texto
    if lote:
        lotes.append(lote)
    enviar = lote_fn or (lambda sub, m, t: openai_embeddings_lote(sub, m, tentativas=t, **kwargs))
    embeddings: list[list[float]] = []
    for sublote in lotes:
        embeddings.extend(enviar(sublote, modelo, tentativas))
    return embeddings
