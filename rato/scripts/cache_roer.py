"""Assinaturas, persistência do cache v2 e diagnósticos do Roer."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from config_rato import OLLAMA_GENERATE_URL as OLLAMA_URL
from documentos_rato import gravar_texto
from inferencia_rato import FalhaGeracao
from openai_responses import OPENAI_RESPONSES_URL, parametros_responses


def assinatura_inferencia(provedor: str, modelo: str, etapa: str, num_predict: int,
                          temperature: float, num_ctx: int | None = None,
                          modo_raciocinio: str | None = None,
                          parametros_adicionais: dict | None = None, *, think: bool | None = None) -> dict:
    """Descreve os parâmetros efetivos da requisição, sem incluir prompt ou segredo."""
    if provedor == "openai":
        payload = {"endpoint": OPENAI_RESPONSES_URL,
                   **parametros_responses(modelo, num_predict, temperature)}
    else:
        opcoes = {"temperature": temperature, "num_predict": num_predict,
                  "num_ctx": num_ctx if num_ctx is not None else 8192}
        if parametros_adicionais:
            opcoes.update(parametros_adicionais)
        payload = {"endpoint": OLLAMA_URL, "model": modelo, "stream": False,
                   "options": opcoes,
                   "thinking_mode": modo_raciocinio or "backend_default"}
        if think is not None:
            payload["think"] = think
            payload["thinking_mode"] = "on" if think else "off"
    return {"cache_schema": 2, "provedor": provedor, "modelo": modelo,
            "etapa": etapa, "requisicao": payload}


def hash_chunk(texto: str, modelo: str, prompt_template: str,
               parametros: dict | None = None) -> str:
    """Gera chave isolada por conteúdo, prompt, modelo e configuração de inferência."""
    conteudo = {"modelo": modelo, "prompt": prompt_template, "texto": texto,
                "parametros_inferencia": parametros}
    serializado = json.dumps(conteudo, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serializado.encode()).hexdigest()


def cache_ler(diretorio: Path, chave: str, nome_arquivo: str = "") -> str | None:
    subpasta = diretorio / nome_arquivo if nome_arquivo else diretorio
    arquivo = subpasta / f"{chave}.txt"
    if not arquivo.exists():
        return None
    try:
        dados = json.loads(arquivo.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(dados, dict):
        return None
    if dados.get("status") not in (None, "ok"):
        return None
    # Compatibilidade com cache legado, que guarda o JSON estruturado da etapa.
    texto = dados.get("texto")
    if texto is None and "resumo" in dados:
        texto = json.dumps(dados, ensure_ascii=False)
    return texto if isinstance(texto, str) and texto.strip() else None


def cache_salvar(diretorio: Path, chave: str, valor: str, nome_arquivo: str = ""):
    subpasta = diretorio / nome_arquivo if nome_arquivo else diretorio
    gravar_texto(subpasta / f"{chave}.txt", valor)


def assinatura_chamada(provedor: str, modelo: str, etapa: str, *,
                       num_predict: int, temperature: float,
                       num_ctx: int | None = None, think: bool | None = None) -> dict:
    """Gera a identidade de cache com os mesmos argumentos do adaptador de modelo."""
    return assinatura_inferencia(provedor, modelo, etapa, num_predict, temperature, num_ctx, think=think)


def ler_cache_valido(diretorio: Path, chave: str, nome_arquivo: str, tipo: str,
                     assinatura: dict) -> dict | None:
    conteudo = cache_ler(diretorio, chave, nome_arquivo)
    if conteudo is None:
        return None
    try:
        dados = json.loads(conteudo)
    except ValueError:
        return None
    if not isinstance(dados, dict):
        return None
    if dados.get("status") != "ok" or dados.get("cache_schema") != 2:
        return None
    assinatura_salva = dados.get("assinatura_inferencia")
    if assinatura_salva != assinatura:
        return None
    if "resumo" not in dados and isinstance(dados.get("texto"), str):
        try:
            dados = json.loads(dados["texto"])
        except ValueError:
            dados = {"resumo": dados["texto"]}
    if not isinstance(dados, dict):
        return None
    if not isinstance(dados.get("resumo"), str) or not dados["resumo"].strip():
        return None
    if tipo == "leitura" and "palavras_chave" not in dados:
        dados["palavras_chave"] = []
    if tipo == "leitura" and not isinstance(dados.get("palavras_chave"), list):
        return None
    return dados


def levantar_orcamentos_cache(diretorio: Path, nome_arquivo: str) -> dict:
    orcamentos = {}
    for arquivo in (diretorio / nome_arquivo).glob("*.txt"):
        try:
            entrada = json.loads(arquivo.read_text(encoding="utf-8"))
            assinatura = entrada["assinatura_inferencia"]
            if assinatura["provedor"] != "openai":
                continue
            limite = assinatura["requisicao"]["max_output_tokens"]
            if type(limite) is int and limite > 0:
                orcamentos.setdefault((assinatura["modelo"], assinatura["etapa"]), set()).add(limite)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return orcamentos


def candidatos_cache(texto: str, prompt: str, assinatura: dict, *, ctx_doc=None):
    provedor = assinatura["provedor"]
    modelo = assinatura["modelo"]
    chave = hash_chunk(texto, f"{provedor}:{modelo}", prompt, assinatura)
    yield chave, assinatura
    if provedor == "openai":
        anteriores = ctx_doc.orcamentos_cache_openai if ctx_doc is not None else {}
        requisicao = assinatura["requisicao"]
        for limite in sorted(anteriores.get((modelo, assinatura["etapa"]), ()), reverse=True):
            if limite != requisicao["max_output_tokens"]:
                anterior = {**assinatura, "requisicao": {**requisicao, "max_output_tokens": limite}}
                yield hash_chunk(texto, f"{provedor}:{modelo}", prompt, anterior), anterior


def salvar_cache_valido(diretorio: Path, chave: str, dados: dict, nome_arquivo: str,
                        assinatura: dict) -> None:
    texto = dados.get("resumo")
    if not isinstance(texto, str) or not texto.strip():
        raise FalhaGeracao("Resultado vazio não pode ser guardado no cache")
    envelope = {"status": "ok", "cache_schema": 2,
                "assinatura_inferencia": assinatura, **dados}
    cache_salvar(diretorio, chave, json.dumps(envelope, ensure_ascii=False), nome_arquivo)


def preservar_resposta_diagnostica(
    diretorio: Path,
    chave: str,
    resposta: str,
    nome_arquivo: str,
    *,
    tipo: str = "truncado",
    etapa: str = "",
    causa: str = "",
    api: dict | None = None,
    assinatura: dict | None = None,
    geracao: dict | None = None,
    ctx_doc=None,
) -> Path:
    metadados = {
        "arquivo": nome_arquivo,
        "cache_key": chave,
        "tipo": tipo,
        "etapa": etapa or None,
        "causa": causa or None,
        "data": datetime.now().isoformat(timespec="seconds"),
        "cache_valido": False,
        "resposta_sha256": hashlib.sha256(resposta.encode("utf-8")).hexdigest(),
    }
    if assinatura is not None:
        metadados["assinatura_inferencia"] = assinatura
        evento = geracao if geracao is not None else (ctx_doc.ultima_etapa if ctx_doc is not None else {})
        if evento.get("etapa") == etapa:
            metadados["geracao"] = {
                campo: evento[campo] for campo in (
                    "motivo_fim", "tokens_entrada", "tokens_saida", "caracteres_resposta", "tentativa", "aviso",
                ) if campo in evento
            }
    if api is not None:
        metadados["api"] = api
    subpasta = diretorio / nome_arquivo / ".diagnosticos"
    subpasta.mkdir(parents=True, exist_ok=True)
    destino = subpasta / f"{chave}.{tipo}.txt"
    # O nome histórico é reservado exclusivamente. As demais tentativas
    # recebem um sufixo próprio, sem compartilhar o texto nem o JSON.
    reserva = destino.with_suffix(".reserva")
    try:
        reserva.touch(exist_ok=False)
    except FileExistsError:
        reserva = None
    try:
        if reserva is None or destino.exists() or destino.with_suffix(".json").exists():
            destino = subpasta / f"{chave}.{uuid4().hex}.{tipo}.txt"
        metadados["resposta"] = destino.name
        bruto_meta = json.dumps(metadados, ensure_ascii=False, indent=2)
        gravar_texto(destino, resposta)
        # O JSON é publicado só depois do texto correspondente.
        gravar_texto(destino.with_suffix(".json"), bruto_meta)
    finally:
        if reserva is not None:
            reserva.unlink()
    return destino
