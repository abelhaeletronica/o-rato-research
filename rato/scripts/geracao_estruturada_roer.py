"""Transporte das respostas estruturadas, com uma chamada por etapa."""

from __future__ import annotations

import time

import requests

from config_rato import OLLAMA_GENERATE_URL
from inferencia_rato import FalhaGeracao, ollama_gerar
from openai_responses import extrair_texto_openai, solicitar_resposta


def gerar(
    prompt,
    esquema,
    assinatura,
    *,
    provedor,
    modelo,
    etapa,
    ctx_doc=None,
    timeout: int = 600,
    ollama_url: str = OLLAMA_GENERATE_URL,
    solicitar_fn=None,
    registrar_uso_fn=None,
    validar_texto_fn=None,
    registrar_etapa_fn=None,
):
    inicio = time.perf_counter()
    execucao = getattr(ctx_doc, "execucao", None)
    monitor = getattr(execucao, "monitor", None)
    marca = monitor.marcar() if monitor else None
    dados = {}
    texto = ""
    try:
        if provedor == "openai":
            payload = {
                **{k: v for k, v in assinatura.items() if k != "endpoint"},
                "input": prompt,
                "store": False,
                "text": {
                    "format": {
                        "type": "json_schema",
                        "name": etapa,
                        "strict": True,
                        "schema": esquema,
                    }
                },
            }
            dados = (solicitar_fn or solicitar_resposta)(payload, timeout)
            if registrar_uso_fn is not None:
                registrar_uso_fn(dados, "texto", modelo, ctx_execucao=execucao)
            texto = extrair_texto_openai(dados)
            if dados.get("status") != "completed":
                motivo = (dados.get("incomplete_details") or {}).get("reason")
                raise ValueError(f"OpenAI encerrou com {dados.get('status')}: {motivo or dados.get('error')}")
            if any(
                item.get("type") == "refusal"
                for saida in dados.get("output", [])
                for item in saida.get("content", [])
            ):
                raise ValueError("OpenAI recusou a geração")
            parametros = {k: v for k, v in payload.items() if k != "input"}
        else:
            options = assinatura["options"]
            think = assinatura["think"] if "think" in assinatura else None
            dados = ollama_gerar(
                prompt,
                modelo,
                options=options,
                think=think,
                format=esquema,
                timeout=timeout,
                url=ollama_url,
            )
            texto = dados.get("response") or ""
            if dados.get("done") is not True or dados.get("done_reason") != "stop":
                raise ValueError(f"Ollama encerrou com {dados.get('done_reason')}")
            parametros = {**options, **({"think": think} if think is not None else {})}
        if validar_texto_fn is not None:
            validar_texto_fn(texto, dados, provedor)
        if registrar_etapa_fn is not None:
            registrar_etapa_fn(modelo, provedor, etapa, parametros, dados, inicio, texto, 1, marca, ctx_doc=ctx_doc)
        return texto, dados
    except (requests.RequestException, ValueError, FalhaGeracao) as erro:
        falha = FalhaGeracao(str(erro))
        falha.registro.update({
            "resposta_provedor": dados,
            "texto_bruto": texto,
            "duracao_s": time.perf_counter() - inicio,
        })
        raise falha from erro
