"""Transporte, extração e estimativa de custo da Responses API do Rato."""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

import requests

from documentos_rato import anexar_jsonl
from orcamentos_roer import MODELO_TERRA

OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"
LOG_OPERACOES = Path(__file__).resolve().parents[1] / "logs" / "uso-openai-modulos.jsonl"

# USD por milhão de tokens. Tarifas do Terra verificadas em 2026-11-27.
PRECOS_OPENAI = {
    MODELO_TERRA: {"entrada": 1.00, "entrada_cache": 0.05, "saida": 5.00},
    "gpt-5-mini": {"entrada": 0.25, "entrada_cache": 0.025, "saida": 2.00},
}


def extrair_texto_openai(dados: dict) -> str:
    if isinstance(dados.get("output_text"), str):
        return dados["output_text"].strip()
    partes: list[str] = []
    for item in dados.get("output", []) or []:
        for conteudo in item.get("content", []) or []:
            texto = conteudo.get("text")
            if isinstance(texto, str):
                partes.append(texto)
    return "\n".join(partes).strip()



def parametros_responses(modelo: str, limite: int, temperature: float | None = None) -> dict:
    parametros = {"model": modelo, "max_output_tokens": limite, "store": False}
    if modelo.startswith("gpt-5"):
        parametros["reasoning"] = {"effort": "minimal"}
    if temperature is not None and modelo != MODELO_TERRA:
        parametros["temperature"] = temperature
    return parametros


def solicitar_resposta(payload: dict, timeout: int) -> dict:
    chave = os.environ.get("OPENAI_API_KEY")
    if not chave:
        raise RuntimeError("OPENAI_API_KEY não configurada no ambiente")
    resposta = requests.post(
        OPENAI_RESPONSES_URL, json=payload, timeout=timeout,
        headers={"Authorization": f"Bearer {chave}", "Content-Type": "application/json"},
    )
    resposta.raise_for_status()
    dados = resposta.json()
    if not isinstance(dados, dict):
        raise ValueError("Resposta OpenAI com formato inesperado")
    return dados


def estimar_custo_texto(modelo: str, entrada: int, cache: int, saida: int) -> float | None:
    preco = PRECOS_OPENAI.get(modelo)
    if not preco or "entrada" not in preco:
        return None
    longo = modelo == MODELO_TERRA and entrada > 272_000
    custo_entrada = max(0, entrada - cache) * preco["entrada"] + cache * preco["entrada_cache"]
    custo_saida = saida * preco["saida"]
    return (custo_entrada * (2 if longo else 1) + custo_saida * (1.5 if longo else 1)) / 1_000_000


def tokens_uso(uso: dict) -> tuple[int, int, int]:
    """Entrada total, parcela em cache e saída, na ordem de estimar_custo_texto."""
    detalhes = uso.get("input_tokens_details") or {}
    return (int(uso.get("input_tokens") or 0), int(detalhes.get("cached_tokens") or 0),
            int(uso.get("output_tokens") or 0))


def registrar_chamada(dados: dict, modelo: str, operacao: str, limite: int, tentativa: int) -> None:
    uso = dados.get("usage")
    custo = None
    if isinstance(uso, dict) and all(isinstance(uso.get(k), int) for k in ("input_tokens", "output_tokens")):
        custo = estimar_custo_texto(modelo, *tokens_uso(uso))
    evento = {
        "data": datetime.now().isoformat(timespec="seconds"), "operacao": operacao,
        "modelo": modelo, "modelo_retornado": dados.get("model"),
        "resposta_id": dados.get("id"), "status": dados.get("status"),
        "incomplete_details": dados.get("incomplete_details"),
        "max_output_tokens": limite, "tentativa": tentativa, "usage": uso,
        "custo_estimado_usd": custo,
    }
    try:
        anexar_jsonl(LOG_OPERACOES, evento)
    except (OSError, ValueError, TypeError) as erro:
        print(f"Uso OpenAI não pôde ser registrado: {erro}", file=sys.stderr)


def gerar_texto(prompt: str, modelo: str, limite: int, *, operacao: str, teto_retentativa: int) -> str:
    """Aceita texto concluído; permite uma única ampliação após corte por tokens."""
    for tentativa in (1, 2):
        payload = {**parametros_responses(modelo, limite), "input": prompt}
        try:
            dados = solicitar_resposta(payload, timeout=600)
        except (requests.RequestException, ValueError) as erro:
            registrar_chamada({"status": "erro_transporte"}, modelo, operacao, limite, tentativa)
            raise RuntimeError(f"Resposta OpenAI indisponível: {erro}") from erro
        texto = extrair_texto_openai(dados)
        status = dados.get("status")
        motivo = (dados.get("incomplete_details") or {}).get("reason")
        truncado = motivo == "max_output_tokens" or dados.get("done_reason") in ("length", "max_output_tokens")
        registrar_chamada(dados, modelo, operacao, limite, tentativa)
        if status == "completed" and not truncado and texto:
            return texto
        if truncado and tentativa == 1 and limite < teto_retentativa:
            limite = teto_retentativa
            print(f"Resposta OpenAI truncada; nova tentativa com teto de {limite} tokens.", file=sys.stderr)
            continue
        if status == "completed" and not truncado:
            raise RuntimeError("Resposta OpenAI sem texto visível")
        raise RuntimeError(f"Resposta OpenAI não concluída ({motivo or dados.get('done_reason') or status or 'estado desconhecido'})")
