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



class FalhaGeracao(RuntimeError):
    def __init__(self, mensagem: str, registro: dict | None = None):
        super().__init__(mensagem)
        self.registro = registro or {}


def verificar_ollama(modelo: str) -> bool:
    """Confere a disponibilidade do modelo local antes de iniciar uma leitura."""
    try:
        resposta = requests.get(OLLAMA_GENERATE_URL.rsplit("/", 1)[0] + "/tags", timeout=5)
        resposta.raise_for_status()
        modelos = [item["name"] for item in resposta.json()["models"]]
    except (requests.RequestException, ValueError, KeyError, TypeError) as erro:
        print(f"Não foi possível consultar os modelos do Ollama: {erro}")
        return False
    if modelo in modelos or f"{modelo}:latest" in modelos:
        return True
    print(f"Modelo '{modelo}' não encontrado. Modelos disponíveis: {modelos}")
    print(f"Execute: ollama pull {modelo}")
    return False


def texto_ollama_completo(dados: dict, *, contexto: int | None = None) -> str:
    """Extrai texto de uma resposta única, recusando sinais de truncamento."""
    if dados.get("done") is False or dados.get("done_reason") == "length":
        raise FalhaGeracao("O Ollama interrompeu a geração antes de concluir a resposta.")
    if contexto and (dados.get("prompt_eval_count") or 0) >= contexto - 1:
        raise FalhaGeracao("A leitura atingiu o limite de contexto do Ollama.")
    texto = dados.get("response")
    if not isinstance(texto, str) or not texto.strip():
        raise FalhaGeracao("O Ollama retornou uma resposta vazia.")
    return texto.strip()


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
    truncar: bool | None = None,
    permitir_legado: bool = True,
) -> list[list[float]]:
    """Gera embeddings para um lote no Ollama; divide o lote ou usa endpoint legado se necessário."""
    post = post_fn or requests.post
    dormir = sleep_fn or time.sleep
    payload = {"model": modelo, "input": textos}
    if truncar is not None:
        payload["truncate"] = truncar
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
                truncar=truncar, permitir_legado=permitir_legado,
            )
            + ollama_embeddings_lote(
                textos[meio:], modelo, tentativas=tentativas, timeout=timeout,
                url=url, url_legado=url_legado, post_fn=post_fn, sleep_fn=sleep_fn,
                truncar=truncar, permitir_legado=permitir_legado,
            )
        )

    if not permitir_legado:
        raise RuntimeError(f"Ollama /api/embed falhou sem fallback potencialmente truncante: {ultimo_erro}")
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
