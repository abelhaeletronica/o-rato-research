#!/usr/bin/env python3
"""
digerir.py — Modo Digestão do Ecossistema Rato
Identifica tensões, incômodos, contradições e perguntas persistentes.
Recusa consenso. Abraça opacidade.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from config_rato import (
    OLLAMA_GENERATE_URL as OLLAMA_API_URL,
    REPO_ROOT, SAIDA_DIGERIR,
    SQLITE_BUSCA_PADRAO,
    carregar_env_local,
)
from banco_rato import FONTE_APROVADA_SQL, abrir_indice_leitura
from contextlib import closing
from documentos_rato import extrair_frontmatter, gravar_texto, montar_markdown
from i18n_rato import adicionar_argumento_idioma, aplicar_idioma_cli, t
from inferencia_rato import FalhaGeracao, ollama_gerar, texto_ollama_completo
from prompts_digerir import gerar_prompt_digestao
from openai_responses import gerar_texto
from orcamentos_roer import MODELO_TERRA

import requests

# Configuração de caminhos
DB_PATH = REPO_ROOT / SQLITE_BUSCA_PADRAO
DIGESTOES_DIR = REPO_ROOT / SAIDA_DIGERIR

# Configuração Ollama
OLLAMA_MODEL = "qwen3:14b"
OLLAMA_TIMEOUT_SEGUNDOS = int(os.environ.get("RATO_OLLAMA_TIMEOUT", "900"))
OLLAMA_TENTATIVAS = int(os.environ.get("RATO_OLLAMA_TENTATIVAS", "2"))
OPENAI_MODEL = MODELO_TERRA


def carregar_arquivos(caminhos: list[str]) -> str:
    """
    Modo Fricção Consciente: Lê arquivos .md e remove frontmatter.
    """
    recortes = []
    for caminho_str in caminhos:
        caminho = Path(caminho_str)
        if not caminho.exists():
            print(f"⚠ Aviso: arquivo não encontrado: {caminho}", file=sys.stderr)
            continue

        try:
            conteudo = caminho.read_text(encoding="utf-8")
            _, corpo = extrair_frontmatter(conteudo, strip_corpo=False)
            recortes.append(f"## {caminho.name}\n\n{corpo.lstrip(chr(10))}")
        except Exception as e:
            print(f"✗ Erro ao ler {caminho}: {e}", file=sys.stderr)
            continue

    return "\n\n---\n\n".join(recortes) if recortes else ""


def _consultar_fontes(sql, parametros=()):
    """O banco pode conter trechos históricos de fichas. Filtre antes do limite."""
    with closing(abrir_indice_leitura(DB_PATH)) as conn:
        return conn.execute(sql.format(fonte=FONTE_APROVADA_SQL), parametros).fetchall()


def extrair_temas_persistentes(
    dias: int,
) -> str:
    """
    Busca documentos com `atualizado_em` nos últimos N dias.
    Extrai tags/palavras-chave de meta_json.
    Retorna termos que aparecem mais de uma vez.
    """
    # Data limite
    data_limite = (datetime.now() - timedelta(days=dias)).isoformat()

    # Buscar documentos recentes
    rows = _consultar_fontes(
        """
        SELECT meta_json FROM documentos d
        WHERE atualizado_em >= ? AND {fonte}
        ORDER BY atualizado_em DESC
        """,
        (data_limite,),
    )

    if not rows:
        return "Nenhum documento atualizado nos últimos {} dias.".format(dias)

    # Extrair e contar termos
    contador_termos: dict[str, int] = {}
    for (meta_json_str,) in rows:
        try:
            meta = json.loads(meta_json_str)
            tags = meta.get("tags", []) or []
            palavras_chave = meta.get("palavras-chave", []) or []

            termos = tags + palavras_chave
            for termo in termos:
                contador_termos[termo] = contador_termos.get(termo, 0) + 1
        except json.JSONDecodeError:
            continue

    # Isolar termos recorrentes (> 1 ocorrência)
    temas_recorrentes = {
        k: v for k, v in contador_termos.items() if v > 1
    }

    if not temas_recorrentes:
        return "Nenhuma recorrência observada nos últimos {} dias.".format(dias)

    # Formatação
    linhas = []
    for tema, count in sorted(
        temas_recorrentes.items(), key=lambda x: x[1], reverse=True
    ):
        linhas.append(f"- **{tema}** ({count}x)")

    return "\n".join(linhas)


def extrair_perguntas_orfas() -> str:
    """
    Busca chunks que contenham '?' e palavras-chave
    como "pergunta", "aberta", "emergente" ou linhas com '-'.
    Limita a 15 resultados.
    """
    # Padrões de busca
    rows = _consultar_fontes(
        """
        SELECT c.texto FROM chunks c JOIN documentos d ON d.id = c.documento_id
        WHERE (c.texto LIKE '%?%'
           OR c.texto LIKE '%pergunta%'
           OR c.texto LIKE '%aberta%'
           OR c.texto LIKE '%emergente%')
          AND {fonte}
        LIMIT 15
        """,
    )

    if not rows:
        return "Nenhuma pergunta órfã detectada."

    # Extrair trechos significativos
    trechos = []
    for (texto,) in rows:
        # Limita a 200 caracteres por trecho
        trecho = texto.strip()[:200]
        if trecho:
            trechos.append(f"> {trecho}")

    return "\n".join(trechos)


def extrair_recortes_ponto_cego(dias: int) -> str:
    """
    Modo Ponto Cego: Busca os 4 chunks mais recentes
    (ordenados por atualizado_em de seus documentos).
    """
    # Data limite
    data_limite = (datetime.now() - timedelta(days=dias)).isoformat()

    rows = _consultar_fontes(
        """
        SELECT c.texto, d.titulo, d.atualizado_em
        FROM chunks c
        JOIN documentos d ON c.documento_id = d.id
        WHERE d.atualizado_em >= ? AND {fonte}
        ORDER BY d.atualizado_em DESC
        LIMIT 4
        """,
        (data_limite,),
    )

    if not rows:
        return ""

    # Formatação
    recortes = []
    for texto, titulo, data in rows:
        trecho = texto.strip()[:400]  # Limita a 400 caracteres
        recortes.append(f"**{titulo}** ({data})\n\n{trecho}")

    return "\n\n---\n\n".join(recortes)


def chamar_ollama(
    prompt: str,
    modelo: str = OLLAMA_MODEL,
    timeout: int = OLLAMA_TIMEOUT_SEGUNDOS,
    tentativas: int = OLLAMA_TENTATIVAS,
) -> str | None:
    """
    Faz requisição POST síncrona para Ollama.
    stream: False para resposta completa.
    """
    ultimo_erro: requests.exceptions.RequestException | None = None
    for tentativa in range(1, tentativas + 1):
        try:
            data = ollama_gerar(prompt, modelo, timeout=timeout, url=OLLAMA_API_URL)
            return texto_ollama_completo(data)
        except (FalhaGeracao, ValueError) as erro:
            print(f"✗ {erro}", file=sys.stderr)
            return None

        except requests.exceptions.ConnectionError:
            print(
                "✗ Erro: Não conseguiu conectar ao Ollama em localhost:11434",
                file=sys.stderr,
            )
            return None
        except requests.exceptions.Timeout as e:
            ultimo_erro = e
            print(
                f"✗ Erro: Requisição ao Ollama expirou após {timeout}s "
                f"(tentativa {tentativa}/{tentativas})",
                file=sys.stderr,
            )
        except requests.exceptions.RequestException as e:
            ultimo_erro = e
            print(
                f"✗ Erro na requisição ao Ollama "
                f"(tentativa {tentativa}/{tentativas}): {e}",
                file=sys.stderr,
            )

        if tentativa < tentativas:
            time.sleep(3 * tentativa)

    print(f"✗ Ollama falhou após {tentativas} tentativa(s): {ultimo_erro}", file=sys.stderr)
    return None


def chamar_openai(prompt: str, modelo: str, *, operacao: str = "digerir") -> str | None:
    try:
        return gerar_texto(prompt, modelo, 5000, operacao=operacao, teto_retentativa=10000)
    except RuntimeError as erro:
        print(f"✗ {erro}", file=sys.stderr)
        return None


def chamar_modelo(
    prompt: str,
    provedor: str,
    modelo: str,
    timeout_ollama: int = OLLAMA_TIMEOUT_SEGUNDOS,
    *, operacao: str = "digerir",
) -> str | None:
    if provedor == "openai":
        return chamar_openai(prompt, modelo, operacao=operacao)
    return chamar_ollama(prompt, modelo, timeout=timeout_ollama)


def salvar_digestao(conteudo: str, provedor: str, modelo: str) -> Path:
    agora = datetime.now()
    data = agora.date().isoformat()
    arquivo = DIGESTOES_DIR / f"digestao_{agora:%Y-%m-%d_%H%M%S_%f}.md"
    frontmatter = {
        "titulo": f"Digestão: {data}",
        "tipo": "digestao",
        "data": data,
        "modo": "digestao",
        "provedor": provedor,
        "modelo": modelo,
    }
    gravar_texto(arquivo, montar_markdown(frontmatter, conteudo))
    return arquivo


def preparar_prompt(args) -> str:
    temas = perguntas = ""
    if not args.arquivos:
        print(t("digerir.msg.dig_1"), file=sys.stderr)
        temas = extrair_temas_persistentes(args.dias)
        print(t("digerir.msg.dig_2"), file=sys.stderr)
        perguntas = extrair_perguntas_orfas()
    if args.arquivos:
        print(t("digerir.msg.dig_3_arq"), file=sys.stderr)
        recortes = carregar_arquivos(args.arquivos)
    else:
        print(t("digerir.msg.dig_3_ponto"), file=sys.stderr)
        recortes = extrair_recortes_ponto_cego(args.dias)
    if not recortes.strip():
        raise ValueError("Nenhum texto disponível para análise.")
    return gerar_prompt_digestao(temas, perguntas, recortes)


def main() -> None:
    carregar_env_local()
    aplicar_idioma_cli()
    parser = argparse.ArgumentParser(
        description="O Rato — Digestão"
    )
    parser.add_argument("--modo", choices=["digestao"], help=argparse.SUPPRESS)
    parser.add_argument(
        "--arquivos",
        nargs="+",
        default=[],
        help=t("digerir.cli.arquivos"),
    )
    parser.add_argument(
        "--dias",
        type=int,
        default=30,
        help=t("digerir.cli.dias"),
    )
    parser.add_argument(
        "--salvar",
        action="store_true",
        help=t("digerir.cli.salvar"),
    )
    parser.add_argument("--provedor", choices=("ollama", "openai"), default="ollama", help=t("digerir.cli.provedor"))
    parser.add_argument("--modelo", default="", help=t("digerir.cli.modelo"))
    parser.add_argument(
        "--timeout-ollama",
        type=int,
        default=OLLAMA_TIMEOUT_SEGUNDOS,
        help=t("digerir.cli.timeout", padrao=OLLAMA_TIMEOUT_SEGUNDOS),
    )
    adicionar_argumento_idioma(parser)

    args = parser.parse_args()
    if args.timeout_ollama <= 0:
        parser.error(t("digerir.err.timeout"))

    modelo = args.modelo or (OPENAI_MODEL if args.provedor == "openai" else OLLAMA_MODEL)

    print(t("digerir.msg.modo_digestao"), file=sys.stderr)

    try:
        prompt = preparar_prompt(args)
    except (ValueError, sqlite3.Error) as erro:
        parser.error(str(erro))
    etapa = "digerir.msg.dig_4"
    print(t(etapa, provedor=args.provedor, modelo=modelo), file=sys.stderr)
    resultado = chamar_modelo(prompt, args.provedor, modelo, args.timeout_ollama, operacao="digerir.digestao")
    if not resultado or not resultado.strip():
        sys.exit(1)
    if args.salvar:
        arquivo = salvar_digestao(resultado, args.provedor, modelo)
        print(t("digerir.msg.dig_salva", arquivo=arquivo), file=sys.stderr)
    else:
        delim = "═" * 80
        print(f"\n{delim}\n{resultado}\n{delim}\n")


if __name__ == "__main__":
    main()
