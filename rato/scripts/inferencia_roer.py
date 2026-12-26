"""Geração textual do Roer, validação de respostas e métricas por etapa."""
from __future__ import annotations

import time
from pathlib import Path

import requests

from cache_roer import assinatura_chamada, hash_chunk
from inferencia_rato import FalhaGeracao
from openai_responses import extrair_texto_openai, parametros_responses, tokens_uso


def _registrar_evento_doc(evento: dict, ctx_doc=None) -> None:
    if ctx_doc is None:
        return
    ctx_doc.metricas_etapas.append(evento)
    ctx_doc.ultima_etapa = evento
    if ctx_doc.execucao is not None:
        with ctx_doc.execucao.metricas_lock:
            ctx_doc.execucao.metricas_etapas.append(evento)


def _eventos_documento(ctx_doc) -> list[dict]:
    return [m.copy() for m in ctx_doc.metricas_etapas]


def _marcar_aviso_etapa(ctx_doc, aviso: str) -> None:
    if ctx_doc is None:
        return
    if ctx_doc.execucao is not None:
        with ctx_doc.execucao.metricas_lock:
            ctx_doc.ultima_etapa["aviso"] = aviso
            ctx_doc.ultima_etapa["estado_integridade"] = "requer_revisao"
    else:
        ctx_doc.ultima_etapa["aviso"] = aviso
        ctx_doc.ultima_etapa["estado_integridade"] = "requer_revisao"


def registrar_etapa(modelo: str, provedor: str, etapa: str, pedido: dict, resposta: dict,
                    inicio: float, resposta_visivel: str, tentativa: int,
                    inicio_monitor: float | None = None,
                    *, ctx_doc=None) -> None:
    uso = resposta.get("usage") or {}
    entrada, cache, saida = tokens_uso(uso)
    if not uso.get("input_tokens"):
        entrada = int(resposta.get("prompt_eval_count") or 0)
    if not uso.get("output_tokens"):
        saida = int(resposta.get("eval_count") or 0)
    monitor = ctx_doc.execucao.monitor if (ctx_doc is not None and ctx_doc.execucao is not None) else None
    evento = {
        "arquivo": ctx_doc.arquivo if ctx_doc is not None else None,
        "modelo": modelo, "provedor": provedor, "etapa": etapa,
        "parametros": pedido,
        "quantizacao": resposta.get("quantization") or resposta.get("model_info"),
        "contexto_configurado": (pedido.get("options") or pedido).get("num_ctx"),
        "tokens_entrada": entrada,
        "tokens_saida": saida,
        "tokens_raciocinio": int((uso.get("output_tokens_details") or {}).get("reasoning_tokens") or 0),
        "tokens_cache_entrada": cache,
        "motivo_fim": resposta.get("done_reason") or resposta.get("status"),
        "caracteres_resposta": len(resposta_visivel),
        "caracteres_raciocinio": len(resposta.get("thinking") or ""),
        "duracao_s": round(time.perf_counter() - inicio, 4),
        "tempo_carregamento_s": round((resposta.get("load_duration") or 0) / 1e9, 4),
        "tempo_prompt_s": round((resposta.get("prompt_eval_duration") or 0) / 1e9, 4),
        "tempo_geracao_s": round((resposta.get("eval_duration") or 0) / 1e9, 4),
        "tokens_por_segundo": round(
            saida
            / max((resposta.get("eval_duration") or 0) / 1e9, 0.000001), 3
        ) if (resposta.get("eval_duration") or uso.get("output_tokens")) else None,
        "memoria_pico_ollama_bytes": resposta.get("max_memory"),
        "metricas_sistema_etapa": (
            monitor.snapshot_etapa(inicio_monitor, time.perf_counter())
            if provedor == "ollama" and inicio_monitor is not None and monitor else None
        ),
        "tentativa": tentativa,
    }
    _registrar_evento_doc(evento, ctx_doc)


def validar_texto_modelo(texto: str, resposta: dict, provedor: str) -> tuple[str, list[str]]:
    if not texto.strip():
        detalhes = []
        if resposta.get("thinking"):
            detalhes.append("há raciocínio interno, mas não há resposta visível")
        motivo = resposta.get("done_reason") or resposta.get("status")
        if motivo:
            detalhes.append(f"motivo de encerramento: {motivo}")
        raise FalhaGeracao("Resposta vazia do modelo" + (f" ({'; '.join(detalhes)})" if detalhes else ""))
    avisos = []
    motivo = resposta.get("done_reason")
    if motivo in {"length", "max_output_tokens"} or resposta.get("status") == "incomplete":
        avisos.append(f"resposta potencialmente truncada ({motivo or resposta.get('status')})")
    if provedor == "ollama" and resposta.get("done") is False:
        raise FalhaGeracao("Resposta Ollama incompleta; resultado não será usado")
    if provedor == "openai" and resposta.get("status") != "completed":
        raise FalhaGeracao("Resposta OpenAI incompleta; resultado não será usado",
                           {"motivo_fim": resposta.get("incomplete_details"),
                            "caracteres_resposta": len(texto)})
    return texto.strip(), avisos


def descrever_falha_geracao(erro: Exception) -> str:
    mensagem = str(erro)
    minuscula = mensagem.casefold()
    if mensagem.startswith("Resposta OpenAI incompleta"):
        return mensagem
    if "resposta vazia do modelo" in minuscula:
        return ("resposta vazia; houve raciocínio interno, mas nenhum texto visível"
                if "raciocínio interno" in minuscula else "resposta vazia")
    if "truncad" in minuscula or "max_output_tokens" in minuscula or "limite de geração" in minuscula:
        return "limite de geração atingido ou resposta truncada"
    if "seção obrigatória vazia:" in minuscula:
        return "seção sem conteúdo: " + mensagem.split(":", 1)[1].strip()
    if "seção obrigatória ausente:" in minuscula:
        return "seção obrigatória ausente: " + mensagem.split(":", 1)[1].strip()
    if "seção de palavras-chave vazia:" in minuscula:
        return "seção sem conteúdo: " + mensagem.split(":", 1)[1].strip()
    if "palavras-chave devem ser separadas" in minuscula:
        return "requisito estrutural não cumprido: palavras-chave vazias ou malformadas"
    if "excede o limite" in minuscula:
        return "requisito estrutural não cumprido: " + mensagem
    if "partes-cobertas divergente:" in minuscula:
        return "marcadores de partes ausentes ou divergentes"
    if "sem marcador [parte" in minuscula:
        return "marcador de parte obrigatório ausente: " + mensagem.rsplit(" ", 1)[-1]
    if "marcadores sem conteúdo textual associado:" in minuscula:
        return "marcadores de partes sem conteúdo associado: " + mensagem.split(":", 1)[1].strip()
    if "ficha final inválida" in minuscula or "ficha final não passou" in minuscula:
        return "uma ou mais seções obrigatórias da ficha estão ausentes ou sem conteúdo"
    return mensagem


def chamar_ollama(
    prompt, modelo, tentativas, num_predict, num_ctx, temperature, etapa, think,
    *, ctx_doc, gerar, timeout, url, diagnosticar,
) -> str:
    options = {"temperature": temperature, "num_predict": num_predict, "num_ctx": num_ctx}
    parametros_registro = dict(options)
    formato = {"format": "json"} if etapa == "relacional" else {}
    parametros_registro.update(formato)
    if think is not None:
        parametros_registro["think"] = think
    parametros_registro["thinking_mode"] = "backend_default" if think is None else ("on" if think else "off")
    ultimo_erro: Exception | None = None
    registro_erro_final: dict = {}
    for tentativa in range(tentativas):
        inicio = time.perf_counter()
        monitor = ctx_doc.execucao.monitor if (ctx_doc is not None and ctx_doc.execucao is not None) else None
        inicio_monitor = monitor.marcar() if monitor else None
        dados = {}
        try:
            dados = gerar(
                prompt,
                modelo,
                options=options,
                think=think,
                timeout=timeout,
                url=url,
                **formato,
            )
            texto, avisos = validar_texto_modelo(dados.get("response", ""), dados, "ollama")
            registrar_etapa(modelo, "ollama", etapa, parametros_registro, dados, inicio,
                            texto, tentativa + 1, inicio_monitor, ctx_doc=ctx_doc)
            for aviso in avisos:
                _marcar_aviso_etapa(ctx_doc, aviso)
            return texto
        except (requests.RequestException, ValueError, FalhaGeracao) as erro:
            ultimo_erro = erro
            if isinstance(erro, FalhaGeracao):
                dados_erro = dados
                erro.registro.update({
                    "tokens_entrada": int(dados_erro.get("prompt_eval_count") or 0),
                    "tokens_saida": int(dados_erro.get("eval_count") or 0),
                    "caracteres_raciocinio": len(dados_erro.get("thinking") or ""),
                    "motivo_fim": dados_erro.get("done_reason"),
                    "duracao_s": round(time.perf_counter() - inicio, 4),
                })
                erro.registro.setdefault("modelo", modelo)
                erro.registro.setdefault("provedor", "ollama")
                erro.registro.setdefault("etapa", etapa)
                erro.registro.setdefault("parametros", parametros_registro)
                erro.registro.setdefault("tentativa", tentativa + 1)
                if etapa in {"ficha_final", "ficha_final_retentativa"} and "response" in dados:
                    arquivo = Path((ctx_doc.arquivo if ctx_doc is not None else None) or "").stem
                    assinatura = assinatura_chamada(
                        "ollama", modelo, etapa, num_predict=num_predict, temperature=temperature,
                        num_ctx=num_ctx, think=think,
                    )
                    chave = hash_chunk("", f"ollama:{modelo}", prompt, assinatura)
                    diagnosticar(
                        chave, dados.get("response") or "", arquivo, tipo="geracao_rejeitada",
                        etapa=etapa, causa=descrever_falha_geracao(erro),
                        assinatura=assinatura, geracao=erro.registro, ctx_doc=ctx_doc,
                    )
            if monitor and inicio_monitor is not None:
                registro_erro = getattr(erro, "registro", {})
                registro_erro["metricas_sistema_etapa"] = monitor.snapshot_etapa(
                    inicio_monitor, time.perf_counter()
                )
                registro_erro_final = registro_erro
                if isinstance(erro, FalhaGeracao):
                    erro.registro = registro_erro
            elif isinstance(erro, FalhaGeracao):
                registro_erro_final = erro.registro
            if tentativa < tentativas - 1:
                causa = descrever_falha_geracao(erro)
                print(f"    ! {etapa}: nova tentativa {tentativa + 2}/{tentativas} após {causa}")
                time.sleep(3 * (tentativa + 1))
    raise FalhaGeracao(f"Ollama falhou após {tentativas} tentativas: {ultimo_erro}",
                       {"modelo": modelo, "provedor": "ollama", "etapa": etapa,
                        "parametros": parametros_registro, **registro_erro_final})


def chamar_openai(
    prompt, modelo, num_predict, temperature, etapa,
    *, ctx_doc, solicitar, timeout, registrar_uso, diagnosticar,
) -> str:
    payload = {**parametros_responses(modelo, num_predict, temperature), "input": prompt}
    inicio = time.perf_counter()
    ctx_exec = ctx_doc.execucao if ctx_doc is not None else None
    dados = {}
    try:
        dados = solicitar(payload, timeout)
        registrar_uso(dados, "texto", modelo, ctx_execucao=ctx_exec)
        if dados.get("status") == "incomplete":
            parcial = extrair_texto_openai(dados)
            detalhes = dados.get("incomplete_details")
            motivo = (detalhes or {}).get("reason")
            mensagem = "Resposta OpenAI incompleta antes da validação estrutural"
            if motivo:
                mensagem += f" (motivo da API: {motivo})"
            registrar_etapa(modelo, "openai", etapa, payload, dados, inicio, parcial, 1, ctx_doc=ctx_doc)
            if ctx_doc is not None:
                ctx_doc.ultima_etapa["incomplete_details"] = detalhes
            meta = {campo: dados[campo] for campo in (
                "id", "model", "status", "incomplete_details", "usage", "error", "created_at",
            ) if campo in dados}
            meta["max_output_tokens_solicitado"] = num_predict
            arquivo = Path((ctx_doc.arquivo if ctx_doc is not None else None) or "").stem
            chave = hash_chunk("", f"openai:{modelo}", prompt, {"max_output_tokens": num_predict})
            destino = diagnosticar(
                chave, parcial, arquivo, tipo="openai_incomplete", etapa=etapa,
                causa=mensagem, api=meta, ctx_doc=ctx_doc,
            )
            erro = FalhaGeracao(mensagem, {"incomplete_details": detalhes,
                                          "resposta_diagnostica": str(destino)})
            raise erro
        texto, avisos = validar_texto_modelo(extrair_texto_openai(dados), dados, "openai")
        registrar_etapa(modelo, "openai", etapa, payload, dados, inicio, texto, 1, ctx_doc=ctx_doc)
        for aviso in avisos:
            _marcar_aviso_etapa(ctx_doc, aviso)
        return texto
    except FalhaGeracao as erro:
        erro.registro.update({"modelo": modelo, "provedor": "openai", "etapa": etapa,
                              "duracao_s": round(time.perf_counter() - inicio, 4),
                              "tokens_entrada": (dados.get("usage") or {}).get("input_tokens"),
                              "tokens_saida": (dados.get("usage") or {}).get("output_tokens"),
                              "tokens_raciocinio": ((dados.get("usage") or {}).get("output_tokens_details") or {}).get("reasoning_tokens"),
                              "caracteres_resposta": len(extrair_texto_openai(dados)),
                              "motivo_fim": dados.get("status")})
        raise
    except (requests.RequestException, ValueError) as erro:
        raise FalhaGeracao(f"OpenAI falhou. Nova chamada não será iniciada automaticamente: {erro}",
                           {"modelo": modelo, "provedor": "openai", "etapa": etapa}) from erro
