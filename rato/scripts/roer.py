#!/usr/bin/env python3
"""
Roer — pipeline de fichamento da biblioteca O Rato
===========================================
Uso:
    python rato/scripts/roer.py --modo leitura --pasta "textos-limpos" --saida fichas/fichas-finais
    python rato/scripts/roer.py --modo completo --pasta "textos-limpos" --saida fichas/fichas-finais --modelo qwen3:8b

Dependências:
    pip install requests pyyaml tqdm

O Ollama precisa estar rodando localmente (ollama serve).
A indexação textual e vetorial das fontes pertence ao Arrumar.
"""

from __future__ import annotations
import sys
import json
import re
import time
import hashlib
import sqlite3
import threading
import unicodedata
import subprocess
import platform
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import requests

from orcamentos_roer import (
    MODELO_OLLAMA_PADRAO, ORCAMENTO_FICHA, ORCAMENTO_LEITURA, ORCAMENTO_SINTESE,
    MAX_RODADAS_SINTESE, MODELO_TERRA, ORCAMENTOS_SINTESE_OLLAMA_JSON,
    ORCAMENTOS_SINTESE_TERRA, ORCAMENTO_FICHA_TERRA,
)
# Mantém os pontos de entrada usados pela Toca, ferramentas e testes históricos.
from prompts_roer import (
    PROMPT_LEITURA_BRUTA, PROMPT_CONDENSACAO, PROMPT_CONSOLIDAR,
    identificar_documento_para_prompt, condensacao_markdown, repetir_ficha_markdown,
)
import inferencia_roer
from inferencia_roer import (
    _eventos_documento, _registrar_evento_doc, registrar_etapa,
    validar_texto_modelo, descrever_falha_geracao,
)
import cache_roer
from cache_roer import assinatura_chamada, assinatura_inferencia, candidatos_cache, hash_chunk
from markdown_roer import (
    _assinatura_meta_ficha, _com_identidade_documental,
    _inscrever_proveniencia, _preparar_ficha_publicacao,
    chave_palavra_chave, limpar_e_deduplicar_palavras, limpar_e_deduplicar_tags,
    limpar_ficha, limpar_palavra_chave, limpar_tag,
    gerar_ficha_markdown as gerar_ficha_obsidian,
    gerar_leitura_bruta_markdown as gerar_leitura_bruta_obsidian,
)
from cli_roer import (
    executar as executar_cli, verificar_ollama, validar_destinos_comparacao,
    listar_markdowns_para_roer, filtrar_por_integridade, status_integridade_markdown,
    imprimir_resultado_documento, imprimir_resumo_lote, resumo_lote, status_ok, status_pulado,
    PASTAS_IGNORADAS_LOTE, STATUS_INTEGRIDADE_VALIDOS,
)

from openai_responses import (
    estimar_custo_texto, solicitar_resposta, tokens_uso,
)

from converter import verificar_markdown
from pdf_texto import localizar_pdf, sha256 as sha256_arquivo

from config_rato import (
    ENV_FILE_PADRAO,
    OLLAMA_GENERATE_URL as OLLAMA_URL,
    REPO_ROOT,
    SCRIPT_DIR,
    SQLITE_BUSCA_PADRAO,
    TEXTOS_ENTRADA_PADRAO,
)
from banco_rato import (
    abrir_indice_leitura, bloqueio_indice, conectar_sqlite,
)
from segmentacao_arrumar import CHUNK_MAX_WORDS, CHUNK_OVERLAP, quebrar_em_chunks
from documentos_rato import (
    anexar_jsonl, bloquear_arquivo, extrair_frontmatter, gravar_texto, hash_corpo_indexado as hash_texto_sqlite,
    partes_leitura_bruta, renderizar_frontmatter,
)
from inferencia_rato import (
    FalhaGeracao,
    ollama_gerar,
)
from identidade_operacional import (
    confirmar_publicacao_derivada,
    registrar_documento_derivado,
)


class ContextoExecucao:
    """Estado isolado de uma execução do Roer (custos, métricas e monitor)."""

    def __init__(
        self,
        monitor: object | None = None,
        uso_openai: dict[str, int] | None = None,
        custo_texto_usd: float | None = 0.0,
        metricas_etapas: list[dict] | None = None,
        log_eventos_uso: Path | None = None,
    ) -> None:
        self.monitor = monitor
        self.uso_openai = dict(uso_openai) if uso_openai is not None else {
            "chamadas_texto": 0,
            "tokens_entrada": 0,
            "tokens_entrada_cache": 0,
            "tokens_saida": 0,
            "dimensoes_embedding": 0,
        }
        self.custo_texto_usd = custo_texto_usd
        self.metricas_etapas = list(metricas_etapas) if metricas_etapas is not None else []
        self.uso_lock = threading.Lock()
        self.log_eventos_uso = log_eventos_uso
        self.execucao_id = uuid4().hex
        self.respostas_contabilizadas = set()
        self.falhas_registro_uso = 0
        self.metricas_lock = threading.Lock()
        self.sqlite_lock = threading.Lock()


class ContextoDocumento:
    """Estado isolado do processamento de um único documento no Roer."""

    def __init__(
        self,
        arquivo: str | None = None,
        execucao: ContextoExecucao | None = None,
        erro_integridade: str | None = None,
    ) -> None:
        self.arquivo = arquivo
        self.execucao = execucao
        self.erro_integridade = erro_integridade
        self.leituras_concluidas: set[int] = set()
        self.orcamentos_cache_openai: dict = {}
        self.ultima_etapa: dict = {}
        self.metricas_etapas: list[dict] = []


def registrar_uso_openai(
    dados: dict, tipo: str, modelo: str, *, ctx_execucao: ContextoExecucao | None = None
) -> None:
    if ctx_execucao is None:
        ctx_execucao = ContextoExecucao()
    uso = dados.get("usage") or {}
    with ctx_execucao.uso_lock:
        resposta_id = dados.get("id")
        chave = (tipo, resposta_id) if resposta_id else None
        if chave is not None and chave in ctx_execucao.respostas_contabilizadas:
            return
        if ctx_execucao.log_eventos_uso is not None:
            try:
                anexar_jsonl(ctx_execucao.log_eventos_uso, {
                    "tipo_registro": "evento_uso", "execucao_id": ctx_execucao.execucao_id,
                    "evento_id": uuid4().hex, "data": datetime.now().isoformat(timespec="seconds"),
                    "tipo": tipo, "modelo": modelo, "modelo_retornado": dados.get("model"),
                    "resposta_id": resposta_id, "status": dados.get("status"), "usage": uso,
                })
            except (OSError, ValueError, TypeError) as erro:
                ctx_execucao.falhas_registro_uso += 1
                print(f"Uso OpenAI recebido, mas não persistido: {erro}", file=sys.stderr)
        entrada, cache, saida = tokens_uso(uso)
        if chave is not None:
            ctx_execucao.respostas_contabilizadas.add(chave)
        alvo = ctx_execucao.uso_openai
        alvo["chamadas_texto"] += 1
        alvo["tokens_entrada"] += entrada
        alvo["tokens_saida"] += saida
        alvo["tokens_entrada_cache"] += cache
        custo = estimar_custo_texto(modelo, entrada, cache, saida)
        if custo is None:
            ctx_execucao.custo_texto_usd = None
        elif ctx_execucao.custo_texto_usd is not None:
            ctx_execucao.custo_texto_usd += custo

# ─────────────────────────────────────────────
# CONFIGURAÇÕES
# ─────────────────────────────────────────────

TIMEOUT_SEGUNDOS = 600           # timeout por chamada ao Ollama
CACHE_DIR        = Path(".cache_indexador")  # evita re-processar chunks já feitos

# ─────────────────────────────────────────────
# 1. LEITURA E METADADOS
# ─────────────────────────────────────────────

def extrair_titulo(texto: str, caminho: Path) -> str:
    """Tenta encontrar o primeiro H1; fallback para o nome do arquivo."""
    for linha in texto.splitlines():
        linha = linha.strip()
        if linha.startswith("# "):
            return linha[2:].strip()
    return caminho.stem.replace("-", " ").replace("_", " ").title()


def ler_arquivo(caminho: Path) -> dict:
    """Lê um .md e retorna um dicionário com tudo que precisamos."""
    texto_raw = caminho.read_text(encoding="utf-8", errors="replace")
    meta, corpo = extrair_frontmatter(texto_raw)
    titulo = meta.get("title") or extrair_titulo(corpo, caminho)
    tags   = meta.get("tags") or meta.get("keywords") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",")]

    return {
        "caminho":   caminho,
        "titulo":    titulo,
        "tags":      tags,
        "meta":      meta,
        "corpo":     corpo,
        "corpo_sha256": hash_texto_sqlite(corpo),
        "tamanho":   len(corpo.split()),
        "rato_id":   meta.get("rato_id"),
        "obra_id":   meta.get("obra_id"),
        "documento_id": meta.get("documento_id"),
        "papel":     meta.get("papel", "outro"),
        "deriva_de_documento_id": meta.get("deriva_de_documento_id"),
    }


# ─────────────────────────────────────────────
# 3. CACHE (evita re-processar)
# ─────────────────────────────────────────────

def cache_ler(chave: str, nome_arquivo: str = "") -> str | None:
    return cache_roer.cache_ler(CACHE_DIR, chave, nome_arquivo)


def cache_salvar(chave: str, valor: str, nome_arquivo: str = ""):
    cache_roer.cache_salvar(CACHE_DIR, chave, valor, nome_arquivo)


def ler_cache_valido(chave, nome_arquivo, tipo, assinatura):
    return cache_roer.ler_cache_valido(CACHE_DIR, chave, nome_arquivo, tipo, assinatura)


def salvar_cache_valido(chave, dados, nome_arquivo, assinatura):
    cache_roer.salvar_cache_valido(CACHE_DIR, chave, dados, nome_arquivo, assinatura)


def levantar_orcamentos_cache(nome_arquivo: str) -> dict:
    return cache_roer.levantar_orcamentos_cache(CACHE_DIR, nome_arquivo)


def preservar_resposta_diagnostica(chave, resposta, nome_arquivo, **opcoes) -> Path:
    return cache_roer.preservar_resposta_diagnostica(
        CACHE_DIR, chave, resposta, nome_arquivo, **opcoes,
    )


# ─────────────────────────────────────────────
# VALIDAÇÃO DO MARKDOWN
# ─────────────────────────────────────────────

SECOES_LEITURA_BRUTA = ["MOVIMENTO", "CONCEITOS-ESTRUTURANTES", "ZONAS-DENSAS", "REFERÊNCIAS", "PALAVRAS-CHAVE"]


FICHA_TITULOS_OBRIGATORIOS = [
    "**Movimento geral**",
    "**Rastros preservados**",
    "**Referências mobilizadas**",
    "**Perguntas abertas**",
    "**Riscos de redução**",
    "**Rastros para retomar mais tarde**",
]


def localizar_secoes(texto: str, rotulos: list[str], permitir_cabecalhos_markdown: bool):
    prefixo_markdown = r"(?:#{1,6}\s+)?" if permitir_cabecalhos_markdown else ""
    limite_rotulo = r"(?=\s*(?::|\*\*|__|$))" if permitir_cabecalhos_markdown else ""
    padroes = {
        rotulo: re.compile(
            r"^\s*" + prefixo_markdown + r"(?:\*\*|__)?\s*" + re.escape(rotulo) +
            limite_rotulo + r"\s*(?:\*\*|__)?\s*:?[ \t]*(?:\*\*|__)?[ \t]*(.*?)\s*$",
            re.IGNORECASE,
        ) for rotulo in rotulos
    }
    achados = []
    for linha_num, linha in enumerate(texto.splitlines()):
        for rotulo, padrao in padroes.items():
            match = padrao.match(linha)
            if match:
                achados.append((linha_num, rotulo, match.group(1)))
                break
    return achados


def extrair_secoes_obrigatorias(
    texto: str,
    rotulos: list[str],
    *,
    permitir_cabecalhos_markdown: bool = False,
    preservar_conteudo: bool = False,
) -> dict[str, str]:
    """Extrai títulos em linha própria, inclusive títulos Markdown equivalentes."""
    achados = localizar_secoes(texto, rotulos, permitir_cabecalhos_markdown)
    secoes = {}
    for i, (linha_num, rotulo, inline) in enumerate(achados):
        fim = achados[i + 1][0] if i + 1 < len(achados) else len(texto.splitlines())
        linhas = texto.splitlines()[linha_num + 1:fim]
        conteudo = "\n".join(([inline] if inline else []) + linhas)
        if preservar_conteudo:
            if rotulo in secoes:
                raise FalhaGeracao(f"Seção repetida no inventário: {rotulo}")
            secoes[rotulo] = conteudo.strip("\n")
        else:
            secoes[rotulo] = re.sub(r"(?m)^\s*---\s*$", "", conteudo).strip()
    return secoes


def _texto_sem_acentos(texto: str) -> str:
    decomposed = unicodedata.normalize("NFD", texto.casefold())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def conteudo_indica_ausencia(texto: str) -> bool:
    limpo = re.sub(r"\[Parte\s+\d+\]", " ", texto, flags=re.IGNORECASE)
    limpo = re.sub(r"[*_`#]", "", limpo)
    limpo = re.sub(r"\s+", " ", limpo).strip(" .;:,-—")
    normal = _texto_sem_acentos(limpo)
    return bool(re.fullmatch(
        r"(?:nao identificado|nao identificada|nao identificados|nao identificadas|"
        r"nenhum|nenhuma|nenhum identificado|nenhuma identificada|"
        r"nao ha(?: referencias| autores| obras| perguntas| questoes| palavras-chave)?|"
        r"sem referencias|sem autores|sem obras|sem perguntas|sem questoes|"
        r"nenhuma pergunta|nenhuma questao|nao se aplica|n/?a)", normal
    ))


def validar_conteudo_secao(secoes: dict[str, str], rotulo: str,
                           permite_ausencia: bool = False) -> None:
    if rotulo not in secoes:
        raise FalhaGeracao(f"Seção obrigatória ausente: {rotulo}")
    valor = secoes[rotulo].strip()
    if not valor:
        raise FalhaGeracao(f"Seção obrigatória vazia: {rotulo}")
    if permite_ausencia and conteudo_indica_ausencia(valor):
        return
    if conteudo_indica_ausencia(valor):
        raise FalhaGeracao(f"Ausência não prevista pelo formato da seção: {rotulo}")


def validar_palavras_chave(valores: list[str] | str, maximo: int | None,
                           rotulo: str, permite_ausencia: bool = True) -> None:
    texto = ", ".join(valores) if isinstance(valores, list) else valores
    if not texto.strip():
        raise FalhaGeracao(f"Seção de palavras-chave vazia: {rotulo}")
    if permite_ausencia and conteudo_indica_ausencia(texto):
        return
    termos = [re.sub(r"^[*`_\-\s]+|[*`_\-\s]+$", "", t) for t in texto.split(",")]
    if any(not termo for termo in termos):
        raise FalhaGeracao(f"Palavras-chave devem ser separadas por vírgulas: {rotulo}")
    if maximo is not None and len(termos) > maximo:
        raise FalhaGeracao(f"{rotulo} excede o limite de {maximo} termos")


def _secoes_leitura_validas(texto: str, parte: int) -> dict[str, str]:
    rotulos = ["LEITURA-BRUTA", *SECOES_LEITURA_BRUTA]
    secoes = extrair_secoes_obrigatorias(
        texto, rotulos, permitir_cabecalhos_markdown=True, preservar_conteudo=True,
    )
    if "LEITURA-BRUTA" not in secoes:
        raise FalhaGeracao("Seção obrigatória ausente: LEITURA-BRUTA")
    rotulo_parte = r"\b(?:partes?|parts?|trechos?)"
    for match in re.finditer(
        rotulo_parte + r"[ \t]+(\d+)([ \t]*(?:[-–—/,]|\ba\b|\be\b|\bto\b|\band\b)[ \t]*\d+)?",
        texto, re.IGNORECASE,
    ):
        if int(match[1]) != parte or match[2]:
            raise FalhaGeracao(f"Atribuição de parte contraditória ou ambígua: {match[0]}")
    for marcador in re.findall(r"\[\s*" + rotulo_parte + r"[ \t]+([^\]\n]*)\]", texto, re.IGNORECASE):
        if not re.fullmatch(r"[ \t]*\d+[ \t]*", marcador):
            raise FalhaGeracao("Marcador de parte ambíguo")
    for rotulo in SECOES_LEITURA_BRUTA:
        conteudo = re.sub(r"\[Parte\s+\d+\]", "", secoes.get(rotulo, ""), flags=re.IGNORECASE)
        if rotulo in secoes and not re.search(r"\w", conteudo):
            raise FalhaGeracao(f"Seção obrigatória vazia: {rotulo}")
        validar_conteudo_secao(secoes, rotulo, permite_ausencia=rotulo in {"REFERÊNCIAS", "PALAVRAS-CHAVE"})
    secoes["PALAVRAS-CHAVE"] = re.sub(r"(?m)^\s*---\s*$", "", secoes["PALAVRAS-CHAVE"]).strip()
    validar_palavras_chave(secoes["PALAVRAS-CHAVE"], None, "PALAVRAS-CHAVE")
    return secoes


def validar_leitura_parcial(texto: str, parte: int) -> list[str]:
    secoes = _secoes_leitura_validas(texto, parte)
    for rotulo in SECOES_LEITURA_BRUTA[:-1]:
        if not re.search(rf"\[Parte\s+{parte}\]", secoes[rotulo], re.IGNORECASE):
            raise FalhaGeracao(f"Seção {rotulo} sem marcador [Parte {parte}]")
    return [termo.strip() for termo in secoes["PALAVRAS-CHAVE"].strip().split(",")]


def normalizar_leitura_parcial(resposta: str, parte: int) -> tuple[str, list[str], dict]:
    """Aplicar apenas a uma resposta concluída de um pedido de parte única verificado."""
    texto = resposta.strip()
    secoes = _secoes_leitura_validas(texto, parte)
    insercoes = [
        (linha, rotulo) for linha, rotulo, _ in localizar_secoes(texto, SECOES_LEITURA_BRUTA, True)
        if rotulo != "PALAVRAS-CHAVE"
        and not re.search(rf"\[Parte\s+{parte}\]", secoes[rotulo], re.IGNORECASE)
    ]
    if insercoes:
        linhas = texto.splitlines(keepends=True)
        for linha, _ in reversed(insercoes):
            linhas.insert(linha + 1, f"[Parte {parte}]\n")
        texto = "".join(linhas)
    termos = validar_leitura_parcial(texto, parte)
    ajustes = {}
    if insercoes:
        ajustes["marcadores_inseridos"] = [rotulo for _, rotulo in insercoes]
    if len(termos) > 8:
        ajustes["palavras_chave_acima_da_orientacao"] = {"quantidade": len(termos), "orientacao": 8}
    return texto, termos, ajustes


def validar_sintese_intermediaria(texto: str, unidades: list[tuple[str, str]]) -> None:
    """Contrato legado: leitura de resultados históricos, sem nova geração."""
    rotulos = ["PARTES-COBERTAS", "RECORRÊNCIAS", "RELAÇÕES", "PASSAGENS-DENSAS",
               "ZONAS-DE-BAIXA-CONFIANÇA", "AUTORES-OBRAS", "PALAVRAS-CHAVE-INTERMEDIARIAS"]
    secoes = extrair_secoes_obrigatorias(texto, rotulos)
    for rotulo in rotulos[:-1]:
        validar_conteudo_secao(secoes, rotulo, permite_ausencia=(rotulo == "AUTORES-OBRAS"))
    esperadas = set(partes_em_unidades(unidades))
    encontradas = {int(n) for n in re.findall(r"\[Parte\s+(\d+)\]", secoes["PARTES-COBERTAS"])}
    if encontradas != esperadas:
        raise FalhaGeracao(
            f"PARTES-COBERTAS divergente: esperadas {sorted(esperadas)}, encontradas {sorted(encontradas)}"
        )
    validar_conteudo_secao(secoes, "PALAVRAS-CHAVE-INTERMEDIARIAS", permite_ausencia=True)
    validar_palavras_chave(secoes["PALAVRAS-CHAVE-INTERMEDIARIAS"], None,
                           "PALAVRAS-CHAVE-INTERMEDIARIAS")


def validar_condensacao_markdown(texto: str, unidades: list[tuple[str, str]]) -> None:
    entrada = "\n\n---\n\n".join(f"{rotulo}\n{conteudo}" for rotulo, conteudo in unidades)
    if len(texto.encode("utf-8")) >= len(entrada.encode("utf-8")):
        raise FalhaGeracao("Condensação sem redução de volume")
    rotulos = ["PARTES-COBERTAS", "MOVIMENTO", "CONCEITOS-ESTRUTURANTES",
               "ZONAS-DENSAS", "REFERÊNCIAS", "PALAVRAS-CHAVE"]
    secoes = extrair_secoes_obrigatorias(texto, rotulos)
    if set(secoes) != set(rotulos):
        raise FalhaGeracao("Condensação sem as cinco dimensões e a cobertura")
    esperadas = set(partes_em_unidades(unidades))
    declaradas = {int(n) for n in re.findall(r"\[Parte\s+(\d+)\]", secoes["PARTES-COBERTAS"])}
    if declaradas != esperadas:
        raise FalhaGeracao("Partes declaradas divergentes na condensação")
    for rotulo in rotulos[1:]:
        entrada_partes = set()
        for identificador, conteudo in unidades:
            origem = extrair_secoes_obrigatorias(conteudo, rotulos[1:]).get(rotulo, "")
            if origem.strip() and not conteudo_indica_ausencia(origem):
                partes_origem = {int(n) for n in re.findall(r"\[Parte\s+(\d+)\]", origem)}
                if not partes_origem:
                    partes_origem = {int(n) for n in re.findall(r"\[Parte\s+(\d+)\]", identificador)}
                entrada_partes.update(partes_origem)
        saida = secoes[rotulo]
        if entrada_partes and (not saida.strip() or conteudo_indica_ausencia(saida)):
            raise FalhaGeracao(f"Dimensão perdida na condensação: {rotulo}")
        saida_partes = {int(n) for n in re.findall(r"\[Parte\s+(\d+)\]", saida)}
        if entrada_partes != saida_partes or not saida_partes <= esperadas:
            raise FalhaGeracao(f"Atribuições divergentes na condensação: {rotulo}")


class MonitorRecursos:
    """Amostragem leve; máximos são observados por polling, não picos absolutos."""
    def __init__(self, intervalo: float = 3.0):
        self.intervalo = intervalo
        self.parar = threading.Event()
        self._amostras = []
        self._amostras_lock = threading.Lock()
        self.dados = {"tipo_medida": "amostragem periódica; máximos observados não são picos garantidos",
                      "sistema": platform.platform(), "amostras": 0, "rss_ollama_runner_max_bytes": None,
                      "swap_inicial_bytes": None, "swap_max_bytes": None, "swap_final_bytes": None,
                      "pressao_memoria_inicial": None, "pressao_memoria_max_free_percent": None,
                      "pressao_memoria_final": None, "ollama_ps": None}
        self.thread = threading.Thread(target=self._amostrar, daemon=True)

    def _swap(self) -> int | None:
        try:
            proc = subprocess.run(["sysctl", "vm.swapusage"], capture_output=True, text=True, timeout=1)
            match = re.search(r"used\s*=\s*([\d.]+)([MG])", proc.stdout)
            if match:
                return int(float(match.group(1)) * (1024 ** (2 if match.group(2) == "M" else 3)))
        except (OSError, subprocess.TimeoutExpired):
            pass
        return None

    def _amostrar(self):
        inicial = self._swap()
        self.dados["swap_inicial_bytes"] = inicial
        self.dados["swap_max_bytes"] = inicial
        pressao = self._amostrar_pressao("inicial")
        self._guardar_amostra(time.perf_counter(), inicial, None, pressao, None)
        while not self.parar.wait(self.intervalo):
            instante = time.perf_counter()
            self.dados["amostras"] += 1
            atual = self._swap()
            if atual is not None:
                anterior = self.dados["swap_max_bytes"]
                self.dados["swap_max_bytes"] = max(atual, anterior or atual)
            rss_atual = None
            try:
                import psutil
                for processo in psutil.process_iter(["name", "memory_info"]):
                    nome = (processo.info.get("name") or "").lower()
                    if "ollama" in nome:
                        rss = processo.info["memory_info"].rss
                        rss_atual = max(rss, rss_atual or rss)
                        anterior = self.dados["rss_ollama_runner_max_bytes"]
                        self.dados["rss_ollama_runner_max_bytes"] = max(rss, anterior or rss)
            except Exception:
                self.dados["rss_ollama_runner_max_bytes"] = None
            pressao = self._amostrar_pressao("amostra")
            modelos = None
            try:
                response = requests.get("http://localhost:11434/api/ps", timeout=1)
                response.raise_for_status()
                modelos = response.json().get("models")
                self.dados["ollama_ps"] = modelos
            except (requests.RequestException, ValueError):
                self.dados["ollama_ps"] = None
            self._guardar_amostra(instante, atual, rss_atual, pressao, modelos)

    def _guardar_amostra(self, instante: float, swap: int | None, rss: int | None,
                         pressao: int | None, modelos: list | None) -> None:
        with self._amostras_lock:
            self._amostras.append({"instante": instante, "swap_bytes": swap,
                                   "rss_ollama_processo_bytes": rss,
                                   "memoria_livre_percent": pressao, "ollama_ps": modelos})
            if len(self._amostras) > 10000:
                del self._amostras[:len(self._amostras) - 10000]

    def _amostrar_pressao(self, fase: str) -> int | None:
        try:
            result = subprocess.run(["memory_pressure"], capture_output=True, text=True, timeout=2)
            match = re.search(r"System-wide memory free percentage:\s*(\d+)%", result.stdout)
            percent = int(match.group(1)) if match else None
            if fase == "inicial":
                self.dados["pressao_memoria_inicial"] = percent
            elif fase == "final":
                self.dados["pressao_memoria_final"] = percent
            elif percent is not None:
                anterior = self.dados["pressao_memoria_max_free_percent"]
                self.dados["pressao_memoria_max_free_percent"] = max(percent, anterior or percent)
            return percent
        except (OSError, subprocess.TimeoutExpired):
            return None

    def start(self):
        self.thread.start()
        return self

    def snapshot(self) -> dict:
        return dict(self.dados)

    def marcar(self) -> float:
        return time.perf_counter()

    def snapshot_etapa(self, inicio: float, fim: float) -> dict:
        with self._amostras_lock:
            amostras = [dict(a) for a in self._amostras
                        if inicio <= a["instante"] <= fim]
        swaps = [a["swap_bytes"] for a in amostras if a["swap_bytes"] is not None]
        rss = [a["rss_ollama_processo_bytes"] for a in amostras
               if a["rss_ollama_processo_bytes"] is not None]
        livre = [a["memoria_livre_percent"] for a in amostras
                 if a["memoria_livre_percent"] is not None]
        modelos = next((a["ollama_ps"] for a in reversed(amostras) if a["ollama_ps"] is not None), None)
        return {
            "metodo": "amostragem periódica dentro do intervalo da etapa; máximos observados, não picos garantidos",
            "amostras": len(amostras),
            "rss_ollama_processo_bytes_max_observado": max(rss) if rss else None,
            "swap_usado_bytes_inicio": swaps[0] if swaps else None,
            "swap_usado_bytes_max_observado": max(swaps) if swaps else None,
            "swap_usado_bytes_fim": swaps[-1] if swaps else None,
            "memoria_livre_percent_inicio": livre[0] if livre else None,
            "memoria_livre_percent_min_observado": min(livre) if livre else None,
            "memoria_livre_percent_fim": livre[-1] if livre else None,
            "ollama_ps_observado": modelos,
            "disponibilidade": "observado" if amostras else "sem_amostras_no_intervalo",
        }

    def close(self) -> dict:
        self.parar.set()
        self.thread.join(timeout=self.intervalo + 1)
        self.dados["swap_final_bytes"] = self._swap()
        self._amostrar_pressao("final")
        return self.dados


def chamar_ollama(
    prompt: str, modelo: str, tentativas: int = 3, num_predict: int = ORCAMENTO_LEITURA,
    num_ctx: int = 8192, temperature: float = 0.2, etapa: str = "texto",
    think: bool | None = None, *, ctx_doc: ContextoDocumento | None = None,
) -> str:
    return inferencia_roer.chamar_ollama(
        prompt, modelo, tentativas, num_predict, num_ctx, temperature, etapa, think,
        ctx_doc=ctx_doc, gerar=ollama_gerar, timeout=TIMEOUT_SEGUNDOS, url=OLLAMA_URL,
        diagnosticar=preservar_resposta_diagnostica,
    )


def chamar_openai(
    prompt: str, modelo: str, tentativas: int = 1, num_predict: int = ORCAMENTO_LEITURA,
    temperature: float = 0.2, etapa: str = "texto", *, ctx_doc: ContextoDocumento | None = None,
) -> str:
    return inferencia_roer.chamar_openai(
        prompt, modelo, num_predict, temperature, etapa, ctx_doc=ctx_doc,
        solicitar=solicitar_resposta, timeout=TIMEOUT_SEGUNDOS,
        registrar_uso=registrar_uso_openai, diagnosticar=preservar_resposta_diagnostica,
    )


def _gerar_texto(prompt, provedor, modelo, *, num_predict, num_ctx, temperature, etapa, think, ctx_doc):
    if provedor == "openai":
        return chamar_openai(prompt, modelo, num_predict=num_predict, temperature=temperature, etapa=etapa, ctx_doc=ctx_doc)
    return chamar_ollama(
        prompt,
        modelo,
        num_predict=num_predict,
        num_ctx=num_ctx,
        temperature=temperature,
        etapa=etapa,
        think=think,
        ctx_doc=ctx_doc,
    )


def chamar_modelo_leitura(
    prompt: str,
    provedor: str,
    modelo: str,
    num_predict: int = ORCAMENTO_LEITURA,
    temperature: float = 0.2,
    etapa: str = "leitura",
    think: bool | None = None,
    *,
    ctx_doc: ContextoDocumento | None = None,
    num_ctx: int = 8192,
) -> str:
    return _gerar_texto(prompt, provedor, modelo, num_predict=num_predict, num_ctx=num_ctx,
                         temperature=temperature, etapa=etapa, think=think, ctx_doc=ctx_doc)


def chamar_modelo_ficha(
    prompt: str,
    provedor: str,
    modelo: str,
    num_predict: int = ORCAMENTO_FICHA,
    num_ctx: int = 16384,
    temperature: float = 0.5,
    etapa: str = "consolidacao",
    think: bool | None = None,
    *,
    ctx_doc: ContextoDocumento | None = None,
) -> str:
    return _gerar_texto(prompt, provedor, modelo, num_predict=num_predict, num_ctx=num_ctx,
                         temperature=temperature, etapa=etapa, think=think, ctx_doc=ctx_doc)


def validar_entrada_unidades(unidades: list[tuple[str, str]]) -> None:
    if not unidades:
        raise FalhaGeracao("Síntese sem unidades de origem")
    vazias = [rotulo for rotulo, texto in unidades if not isinstance(texto, str) or not texto.strip()]
    if vazias:
        raise FalhaGeracao(f"Síntese bloqueada: unidades vazias ({', '.join(vazias)})")


def etapa_atual_tem_aviso(*, ctx_doc: ContextoDocumento | None = None) -> bool:
    evento = ctx_doc.ultima_etapa if ctx_doc is not None else {}
    return bool(evento.get("aviso"))


def registrar_etapa_validada(etapa: str, *, ctx_doc: ContextoDocumento | None = None) -> None:
    evento = ctx_doc.ultima_etapa if ctx_doc is not None else {}
    if evento.get("etapa") == etapa and not evento.get("aviso"):
        evento["estado_integridade"] = "concluido"


def registrar_cache(
    etapa: str, modelo: str, caracteres: int, assinatura: dict, *, ctx_doc: ContextoDocumento | None = None
) -> None:
    evento = {"arquivo": ctx_doc.arquivo if ctx_doc is not None else None, "etapa": etapa,
              "modelo": modelo, "provedor": "cache", "recuperado_do_cache": True,
              "caracteres_resposta": caracteres, "estado_integridade": "concluido",
              "assinatura_inferencia": assinatura}
    _registrar_evento_doc(evento, ctx_doc)
    print(f"    ✓ {etapa}: reutilizada do cache (integridade concluída)")


def anunciar_etapa(etapa: str, detalhe: str = "") -> None:
    sufixo = f" — {detalhe}" if detalhe else ""
    print(f"    · Etapa: {etapa}{sufixo}")


def registrar_progresso_leitura(
    parte: int, total: int, cache: bool = False, *, ctx_doc: ContextoDocumento | None = None
) -> None:
    if ctx_doc is None:
        ctx_doc = ContextoDocumento()
    ctx_doc.leituras_concluidas.add(parte)
    lidas = ctx_doc.leituras_concluidas
    origem = "cache válido" if cache else "gerada e validada"
    print(f"    ✓ leitura {parte}/{total}: {origem} ({len(lidas)}/{total} concluídas)")


def avisar_ajustes_leitura(parte: int, ajustes: dict) -> None:
    if ajustes.get("marcadores_inseridos"):
        print(f"    · Parte {parte}: marcadores normalizados em " + ", ".join(ajustes["marcadores_inseridos"]))
    excesso = ajustes.get("palavras_chave_acima_da_orientacao")
    if excesso:
        print(f"    ! Parte {parte}: {excesso['quantidade']} palavras-chave; orientação de até 8. Todos os termos foram preservados.")


def _definir_erro_doc(ctx_doc: ContextoDocumento | None, mensagem: str) -> None:
    if ctx_doc is not None:
        ctx_doc.erro_integridade = mensagem


def resumir_chunk(
    chunk: str, modelo: str, titulo: str, parte_atual: int, total_partes: int,
    nome_arquivo: str = "", provedor_leitura: str = "ollama",
    somente_cache: bool = False,
    orcamento_openai: int = ORCAMENTO_LEITURA,
    contexto_ollama: int = 8192,
    orcamento_ollama: int = ORCAMENTO_LEITURA,
    experimental: bool = False,
    think: bool | None = None,
    *,
    ctx_doc: ContextoDocumento | None = None,
) -> tuple[str, list[str]]:
    ctx_doc = ctx_doc or ContextoDocumento(arquivo=nome_arquivo or None, execucao=ContextoExecucao())
    anunciar_etapa("leitura parcial", f"parte {parte_atual}/{total_partes}")
    anunciar_etapa("leitura", f"parte {parte_atual}/{total_partes}")
    prompt = PROMPT_LEITURA_BRUTA.format(titulo=titulo, parte_atual=parte_atual,
                                         total_partes=total_partes, chunk=chunk)
    limite = orcamento_openai if provedor_leitura == "openai" else orcamento_ollama
    parametros = {"num_predict": limite, "temperature": 0.2}
    if provedor_leitura != "openai":
        parametros["num_ctx"] = contexto_ollama
    configuracao = assinatura_chamada(provedor_leitura, modelo, "leitura", think=think, **parametros)
    chave = hash_chunk(chunk, f"{provedor_leitura}:{modelo}", prompt, configuracao)
    for chave_cache, assinatura_cache in candidatos_cache(chunk, prompt, configuracao, ctx_doc=ctx_doc):
        cached = ler_cache_valido(chave_cache, nome_arquivo, "leitura", assinatura_cache)
        if not cached:
            continue
        try:
            validar_leitura_parcial(cached["resumo"], parte_atual)
            validar_palavras_chave(cached["palavras_chave"], None, "PALAVRAS-CHAVE")
            avisar_ajustes_leitura(parte_atual, cached.get("ajustes_leitura", {}))
            registrar_cache("leitura", f"{provedor_leitura}:{modelo}", len(cached["resumo"]), assinatura_cache, ctx_doc=ctx_doc)
            registrar_progresso_leitura(parte_atual, total_partes, cache=True, ctx_doc=ctx_doc)
            return cached["resumo"], cached["palavras_chave"]
        except FalhaGeracao as erro:
            preservar_resposta_diagnostica(
                chave_cache, cached["resumo"], nome_arquivo, tipo="rejeitada",
                etapa="leitura_cache", causa=str(erro), ctx_doc=ctx_doc,
            )
    if somente_cache:
        raise FalhaGeracao(f"Retomada interrompida: leitura {parte_atual}/{total_partes} sem cache válido")
    try:
        if provedor_leitura == "ollama":
            from capacidade_leitura_roer import verificar_leitura
            verificar_leitura(chunk, prompt, provedor_leitura, modelo, contexto_ollama, limite,
                             experimental=experimental)
        resposta = chamar_modelo_leitura(prompt, provedor_leitura, modelo, num_predict=limite, num_ctx=contexto_ollama, etapa="leitura", think=think, ctx_doc=ctx_doc)
    except FalhaGeracao as erro:
        msg = f"leitura parte {parte_atual}/{total_partes}: {descrever_falha_geracao(erro)}"
        _definir_erro_doc(ctx_doc, msg)
        print(f"    ✗ leitura parte {parte_atual}/{total_partes}: {msg}")
        raise
    leitura = resposta.strip()
    if not leitura:
        erro = FalhaGeracao(f"Leitura da parte {parte_atual} vazia")
        msg = f"leitura parte {parte_atual}/{total_partes}: resposta vazia"
        _definir_erro_doc(ctx_doc, msg)
        print(f"    ✗ {msg}")
        raise erro
    if etapa_atual_tem_aviso(ctx_doc=ctx_doc):
        preservar_resposta_diagnostica(chave, resposta, nome_arquivo, ctx_doc=ctx_doc)
        erro = FalhaGeracao(f"Leitura da parte {parte_atual} truncada; resultado preservado para diagnóstico, sem cache válido")
        msg = f"leitura parte {parte_atual}/{total_partes}: {descrever_falha_geracao(erro)}"
        _definir_erro_doc(ctx_doc, msg)
        print(f"    ✗ leitura parte {parte_atual}/{total_partes}: {msg}")
        raise erro
    try:
        leitura, palavras_chave, ajustes = normalizar_leitura_parcial(resposta, parte_atual)
    except FalhaGeracao as erro:
        preservar_resposta_diagnostica(
            chave, resposta, nome_arquivo, tipo="rejeitada", etapa="leitura",
            causa=str(erro), ctx_doc=ctx_doc,
        )
        msg = f"leitura parte {parte_atual}/{total_partes}: {descrever_falha_geracao(erro)}"
        _definir_erro_doc(ctx_doc, msg)
        print(f"    ✗ leitura parte {parte_atual}/{total_partes}: {msg}")
        raise
    dados = {"resumo": leitura, "palavras_chave": palavras_chave}
    if ajustes:
        dados.update(resposta_original=resposta, ajustes_leitura=ajustes)
    salvar_cache_valido(chave, dados, nome_arquivo, configuracao)
    avisar_ajustes_leitura(parte_atual, ajustes)
    registrar_etapa_validada("leitura", ctx_doc=ctx_doc)
    registrar_progresso_leitura(parte_atual, total_partes, ctx_doc=ctx_doc)
    return leitura, palavras_chave


def consolidar_unidades(
    titulo: str,
    unidades: list[tuple[str, str]],
    rodada: int,
    grupo_num: int,
    modelo: str,
    nome_arquivo: str = "",
    provedor: str = "ollama",
    orcamentos_openai: tuple[int, ...] = (ORCAMENTO_SINTESE,),
    retomar_na_rodada: int = 1,
    somente_cache_sinteses: bool = False,
    think: bool | None = None,
    limite_contexto: int | None = None,
    *,
    ctx_doc: ContextoDocumento | None = None,
) -> str:
    """Condensa cinco dimensões de unidades adjacentes, sem nova análise."""
    ctx_doc = ctx_doc or ContextoDocumento(arquivo=nome_arquivo or None, execucao=ContextoExecucao())
    anunciar_etapa("condensação intermediária", f"rodada {rodada}, grupo {grupo_num}")
    validar_entrada_unidades(unidades)
    texto, prompt = condensacao_markdown(titulo, unidades)
    from fluxo_estruturado_roer import escolher_consolidacao
    rodada_historica = provedor == "openai" and rodada < retomar_na_rodada
    limite = ORCAMENTO_SINTESE
    if provedor == "openai" and not rodada_historica:
        limite = orcamentos_openai[min(rodada, len(orcamentos_openai)) - 1]
    configuracao = assinatura_chamada(provedor, modelo, f"condensacao_r{rodada}_g{grupo_num}",
                                      num_predict=limite, temperature=0.2,
                                      num_ctx=16384 if provedor != "openai" else None, think=think)
    chave = hash_chunk(f"rodada-{rodada}-grupo-{grupo_num}\n{texto}",
                       f"{provedor}:{modelo}", prompt, configuracao)
    for chave_cache, assinatura_cache in candidatos_cache(f"rodada-{rodada}-grupo-{grupo_num}\n{texto}", prompt, configuracao, ctx_doc=ctx_doc):
        cached = ler_cache_valido(chave_cache, nome_arquivo, "condensacao", assinatura_cache)
        if not cached:
            continue
        try:
            validar_condensacao_markdown(cached["resumo"], unidades)
            registrar_cache("condensacao_intermediaria", f"{provedor}:{modelo}", len(cached["resumo"]), assinatura_cache, ctx_doc=ctx_doc)
            print(f"    ✓ condensação rodada {rodada} grupo {grupo_num}: cache validado")
            return cached["resumo"]
        except FalhaGeracao as erro:
            preservar_resposta_diagnostica(
                chave_cache, cached["resumo"], nome_arquivo, tipo="rejeitada",
                etapa="condensacao_intermediaria_cache", causa=str(erro), ctx_doc=ctx_doc,
            )

    if rodada_historica or somente_cache_sinteses:
        raise FalhaGeracao(f"Retomada interrompida: condensação rodada {rodada}, grupo {grupo_num} sem cache válido de {limite} tokens")
    if escolher_consolidacao("auto", provedor, modelo, prompt, limite,
                            limite_contexto=limite_contexto, esquema={}) != "direta":
        raise FalhaGeracao("Condensação excede o contexto confirmado")
    try:
        resposta = chamar_modelo_ficha(
        prompt,
        provedor,
        modelo,
        num_predict=limite,
        num_ctx=16384,
        temperature=0.2,
        etapa=f"condensacao_r{rodada}_g{grupo_num}",
        think=think,
        ctx_doc=ctx_doc,
        )
    except FalhaGeracao as erro:
        msg = f"condensação rodada {rodada} grupo {grupo_num}: {descrever_falha_geracao(erro)}"
        _definir_erro_doc(ctx_doc, msg)
        print(f"    ✗ condensação intermediária: {msg}")
        raise
    if etapa_atual_tem_aviso(ctx_doc=ctx_doc):
        preservar_resposta_diagnostica(chave, resposta, nome_arquivo, ctx_doc=ctx_doc)
        erro = FalhaGeracao("Condensação intermediária truncada; resultado não armazenado como válido")
        msg = f"condensação rodada {rodada} grupo {grupo_num}: {descrever_falha_geracao(erro)}"
        _definir_erro_doc(ctx_doc, msg)
        print(f"    ✗ condensação intermediária: {msg}")
        raise erro
    try:
        validar_condensacao_markdown(resposta, unidades)
    except FalhaGeracao as erro:
        preservar_resposta_diagnostica(
            chave, resposta, nome_arquivo, tipo="rejeitada", etapa="condensacao_intermediaria",
            causa=str(erro), ctx_doc=ctx_doc,
        )
        msg = f"condensação rodada {rodada} grupo {grupo_num}: {descrever_falha_geracao(erro)}"
        _definir_erro_doc(ctx_doc, msg)
        print(f"    ✗ condensação intermediária: {msg}")
        raise
    salvar_cache_valido(chave, {"resumo": resposta}, nome_arquivo, configuracao)
    registrar_etapa_validada("condensacao_intermediaria", ctx_doc=ctx_doc)
    print(f"    ✓ condensação rodada {rodada} grupo {grupo_num}: contrato cumprido")
    return resposta


def partes_em_unidades(unidades: list[tuple[str, str]]) -> list[int]:
    """Extrai as Partes originais citadas em rótulos e conteúdos."""
    texto = "\n".join([f"{rotulo}\n{conteudo}" for rotulo, conteudo in unidades])
    partes = [int(p) for p in re.findall(r"\[Parte\s+(\d+)\]", texto)]
    return sorted(set(partes))


def formatar_partes_cobertas(partes: list[int]) -> str:
    if not partes:
        return "não identificado"
    return ", ".join([f"[Parte {p}]" for p in partes])


def compactar_unidades_restantes(unidades: list[tuple[str, str]]) -> str:
    """Monta as unidades finais preservando cobertura explícita de partes."""
    blocos = []
    for rotulo, conteudo in unidades:
        partes = [int(p) for p in re.findall(r"\[Parte\s+(\d+)\]", f"{rotulo}\n{conteudo}")]
        blocos.append(
            f"{rotulo}\nPARTES-COBERTAS: {formatar_partes_cobertas(sorted(set(partes)))}\n{conteudo}"
        )
    return "\n\n---\n\n".join(blocos)


def verificar_cobertura_sintese(entrada: list[tuple[str, str]], saida: str) -> None:
    """Exige rastreabilidade textual mínima, sem tratar citações como prova semântica."""
    validar_entrada_unidades(entrada)
    esperadas = partes_em_unidades(entrada)
    rotulos = ["PARTES-COBERTAS", "RECORRÊNCIAS", "RELAÇÕES", "PASSAGENS-DENSAS",
               "ZONAS-DE-BAIXA-CONFIANÇA", "AUTORES-OBRAS", "PALAVRAS-CHAVE-INTERMEDIARIAS"]
    secoes = extrair_secoes_obrigatorias(saida, rotulos)
    presentes = sorted(set(int(x) for x in re.findall(r"\[Parte\s+(\d+)\]", secoes.get("PARTES-COBERTAS", ""))))
    faltantes = sorted(set(esperadas) - set(presentes))
    excedentes = sorted(set(presentes) - set(esperadas))
    if faltantes or excedentes:
        raise FalhaGeracao(
            "PARTES-COBERTAS divergente: faltantes=" + str(faltantes) +
            ", excedentes=" + str(excedentes)
        )


def reduzir_leituras_em_rodadas(
    titulo: str,
    leituras: list[str],
    modelo: str,
    nome_arquivo: str = "",
    provedor: str = "ollama",
    orcamentos_openai: tuple[int, ...] = (ORCAMENTO_SINTESE,),
    retomar_na_rodada: int = 1,
    somente_cache_sinteses: bool = False,
    think: bool | None = None,
    limite_contexto: int | None = None,
    orcamento_ficha_openai: int = ORCAMENTO_FICHA,
    *,
    ctx_doc: ContextoDocumento | None = None,
) -> str:
    """Reduz leituras em rodadas pequenas antes da ficha final."""
    unidades = [(f"[Parte {i + 1}]", leitura) for i, leitura in enumerate(leituras)]
    validar_entrada_unidades(unidades)
    rodada = 1
    from fluxo_estruturado_roer import escolher_consolidacao
    from tokens_locais_roer import contar
    limite_ficha = orcamento_ficha_openai if provedor == "openai" else ORCAMENTO_FICHA
    def ficha_cabe(itens):
        pedido = PROMPT_CONSOLIDAR.format(titulo=titulo,
                   leitura_bruta=compactar_unidades_restantes(itens))
        return escolher_consolidacao("auto", provedor, modelo, pedido, limite_ficha,
                                     limite_contexto=limite_contexto, esquema={}) == "direta"

    while not ficha_cabe(unidades) and rodada <= MAX_RODADAS_SINTESE:
        plano = []
        i = 0
        while i < len(unidades):
            limite_saida = (orcamentos_openai[min(rodada, len(orcamentos_openai)) - 1]
                            if provedor == "openai" else ORCAMENTO_SINTESE)
            melhor = i + 1
            for fim in range(i + 2, len(unidades) + 1):
                candidato = unidades[i:fim]
                _, pedido = condensacao_markdown(titulo, candidato)
                cabecalho = ("PARTES-COBERTAS:\nMOVIMENTO:\nCONCEITOS-ESTRUTURANTES:\n"
                             "ZONAS-DENSAS:\nREFERÊNCIAS:\nPALAVRAS-CHAVE:\n")
                saida_estimada, _ = contar(cabecalho + "\n".join(c for _, c in candidato),
                                           provedor, modelo)
                if (escolher_consolidacao("auto", provedor, modelo, pedido, limite_saida,
                        limite_contexto=limite_contexto, esquema={}) != "direta"
                        or saida_estimada > limite_saida):
                    break
                melhor = fim
            plano.append(unidades[i:melhor])
            i = melhor
        if len(plano) >= len(unidades):
            raise FalhaGeracao(f"Condensação R{rodada}: nenhuma redução viável com o orçamento de saída")
        novas_unidades = []
        for grupo in plano:
            if len(grupo) == 1:
                novas_unidades.extend(grupo)
                continue
            grupo_num = len(novas_unidades) + 1
            partes_cobertas = partes_em_unidades(grupo)
            resumo_grupo = consolidar_unidades(
                titulo=titulo,
                unidades=grupo,
                rodada=rodada,
                grupo_num=grupo_num,
                modelo=modelo,
                nome_arquivo=nome_arquivo,
                provedor=provedor,
                orcamentos_openai=orcamentos_openai,
                retomar_na_rodada=retomar_na_rodada,
                somente_cache_sinteses=somente_cache_sinteses,
                think=think,
                limite_contexto=limite_contexto,
                ctx_doc=ctx_doc,
            )
            validar_condensacao_markdown(resumo_grupo, grupo)
            rotulo = (
                f"[Condensação R{rodada}G{grupo_num} - "
                f"{formatar_partes_cobertas(partes_cobertas)}]"
            )
            novas_unidades.append((rotulo, resumo_grupo))
            print(f"    -> Rodada {rodada}: grupo {grupo_num}/{len(plano)} consolidado")
        if (len(novas_unidades) >= len(unidades) or
                len(compactar_unidades_restantes(novas_unidades).encode("utf-8")) >=
                len(compactar_unidades_restantes(unidades).encode("utf-8"))):
            raise FalhaGeracao(f"Condensação R{rodada}: volume não reduzido")
        unidades = novas_unidades
        rodada += 1

    if not ficha_cabe(unidades):
        raise FalhaGeracao("Limite de rodadas de condensação atingido")

    return compactar_unidades_restantes(unidades)


def ficha_valida(ficha: str, total_partes: int = 0,
                 palavras_chave: list[str] | str | None = None) -> bool:
    """Confere o molde e as referências explicitamente pedidas."""
    return not diagnosticar_ficha_invalida(ficha, palavras_chave, total_partes)


def diagnosticar_ficha_invalida(ficha: str, palavras_chave: list[str] | str | None,
                                total_partes: int = 0) -> str:
    for titulo in FICHA_TITULOS_OBRIGATORIOS:
        if not re.search(rf"^[ \t]*{re.escape(titulo)}[ \t]*$", ficha, re.MULTILINE):
            return f"seção obrigatória ausente: {titulo.strip('*')}"
    rotulos = [titulo.strip("*") for titulo in FICHA_TITULOS_OBRIGATORIOS]
    secoes = extrair_secoes_obrigatorias(ficha, rotulos)
    for rotulo in rotulos:
        if rotulo not in secoes:
            return f"seção obrigatória ausente: {rotulo}"
        if not secoes[rotulo].strip():
            return f"seção sem conteúdo: {rotulo}"
        if conteudo_indica_ausencia(secoes[rotulo]) and rotulo not in {
            "Referências mobilizadas", "Perguntas abertas"
        }:
            return f"ausência não permitida na seção: {rotulo}"
    if palavras_chave is None or not str(palavras_chave).strip():
        return "seção obrigatória ausente ou sem conteúdo: PALAVRAS-CHAVE-FINAIS"
    try:
        validar_palavras_chave(palavras_chave, None, "PALAVRAS-CHAVE-FINAIS")
    except FalhaGeracao as erro:
        return descrever_falha_geracao(erro)
    if total_partes:
        for rotulo in ("Rastros preservados", "Referências mobilizadas"):
            if rotulo == "Referências mobilizadas" and conteudo_indica_ausencia(secoes[rotulo]):
                continue
            partes = re.findall(r"\[Parte\s+(\d+)\]", secoes[rotulo])
            if not any(1 <= int(parte) <= total_partes for parte in partes):
                return f"seção sem referência a uma parte do texto: {rotulo}"
    return ""


ROTULO_PALAVRAS_CHAVE_FINAIS = "PALAVRAS-CHAVE-FINAIS:"
_ROTULO_FINAL = re.compile(r"PALAVRAS-CHAVE-FINAIS\s*:", re.IGNORECASE)
_ROTULO_FINAL_ALTERNATIVO = re.compile(
    r"^[ \t]*(termos relevantes separados por vírgula[ \t]*:)", re.IGNORECASE | re.MULTILINE,
)


def normalizar_rotulo_palavras_chave_finais(resposta: str) -> tuple[str, dict | None]:
    """Corrige apenas um rótulo conhecido, isolado na última linha com conteúdo."""
    rotulos = list(_ROTULO_FINAL_ALTERNATIVO.finditer(resposta))
    if len(rotulos) != 1 or _ROTULO_FINAL.search(resposta):
        return resposta, None
    rotulo = rotulos[0]
    lista = resposta[rotulo.end():].strip()
    fim_narrativo = resposta.rfind(FICHA_TITULOS_OBRIGATORIOS[-1], 0, rotulo.start())
    if not lista or "\n" in lista or "\r" in lista or fim_narrativo < 0:
        return resposta, None
    inicio, fim = rotulo.span(1)
    return (resposta[:inicio] + ROTULO_PALAVRAS_CHAVE_FINAIS + resposta[fim:],
            {"rotulo_original": rotulo[1], "rotulo_normalizado": ROTULO_PALAVRAS_CHAVE_FINAIS})


def separar_ficha_e_palavras_chave(resposta: str) -> tuple[str, str | None]:
    rotulos = list(_ROTULO_FINAL.finditer(resposta))
    ficha, palavras_chave = resposta, None
    if len(rotulos) == 1 and not _ROTULO_FINAL_ALTERNATIVO.search(resposta):
        rotulo = rotulos[0]
        ficha = resposta[:rotulo.start()]
        palavras_chave = resposta[rotulo.end():].strip()
    return limpar_ficha(ficha.replace("FICHA:", "").strip()), palavras_chave


def dados_cache_ficha(resposta: str, original: str, ajuste: dict | None) -> dict:
    dados = {"resumo": resposta, "resposta_sha256": hashlib.sha256(resposta.encode("utf-8")).hexdigest()}
    if ajuste:
        dados.update(resposta_original=original,
                     resposta_original_sha256=hashlib.sha256(original.encode("utf-8")).hexdigest(),
                     ajuste_rotulo_palavras_chave=ajuste)
    return dados


def consolidar_resumos(
    titulo: str,
    leituras: list[str],
    modelo: str,
    nome_arquivo: str = "",
    provedor_ficha: str = "ollama",
    orcamentos_openai: tuple[int, ...] = (ORCAMENTO_SINTESE,),
    retomar_na_rodada: int = 1,
    somente_cache_sinteses: bool = False,
    orcamento_ficha_openai: int = ORCAMENTO_FICHA,
    think_sintese: bool | None = None,
    think_ficha: bool | None = None,
    temperatura_ficha_ollama: float = 0.5,
    limite_contexto: int | None = None,
    *,
    ctx_doc: ContextoDocumento | None = None,
) -> tuple[str, list[str]]:
    """Consolida leituras-brutas diretamente numa ficha de rastros para releitura."""
    ctx_doc = ctx_doc or ContextoDocumento(arquivo=nome_arquivo or None, execucao=ContextoExecucao())
    anunciar_etapa("consolidação da ficha", "validando seções obrigatórias")
    validar_entrada_unidades([(f"[Parte {i + 1}]", leitura) for i, leitura in enumerate(leituras)])
    texto_integral = "\n\n---\n\n".join(
        f"[Parte {i + 1}]\n{leitura}" for i, leitura in enumerate(leituras))
    from fluxo_estruturado_roer import escolher_consolidacao
    limite_ficha = orcamento_ficha_openai if provedor_ficha == "openai" else ORCAMENTO_FICHA
    pedido_integral = PROMPT_CONSOLIDAR.format(titulo=titulo, leitura_bruta=texto_integral)
    direta = escolher_consolidacao("auto", provedor_ficha, modelo, pedido_integral,
                                  limite_ficha, limite_contexto=limite_contexto,
                                  esquema={}) == "direta"
    if not direta:
        texto_leitura_bruta = reduzir_leituras_em_rodadas(
            titulo=titulo,
            leituras=leituras,
            modelo=modelo,
            nome_arquivo=nome_arquivo,
            provedor=provedor_ficha,
            orcamentos_openai=orcamentos_openai,
            retomar_na_rodada=retomar_na_rodada,
            somente_cache_sinteses=somente_cache_sinteses,
            think=think_sintese,
            limite_contexto=limite_contexto,
            orcamento_ficha_openai=orcamento_ficha_openai,
            ctx_doc=ctx_doc,
        )
    else:
        texto_leitura_bruta = texto_integral

    prompt = PROMPT_CONSOLIDAR.format(
        titulo=titulo,
        leitura_bruta=texto_leitura_bruta,
    )
    limite = orcamento_ficha_openai if provedor_ficha == "openai" else ORCAMENTO_FICHA
    temperatura = temperatura_ficha_ollama if provedor_ficha == "ollama" else 0.5
    tentativas = [("ficha_final", prompt)]
    if provedor_ficha != "openai":
        prompt_retry = repetir_ficha_markdown(prompt, FICHA_TITULOS_OBRIGATORIOS)
        tentativas.append(("ficha_final_retentativa", prompt_retry))

    chaves = {}
    for etapa, pedido in tentativas:
        assinatura = assinatura_chamada(
            provedor_ficha, modelo, etapa, num_predict=limite, temperature=temperatura,
            num_ctx=16384 if provedor_ficha != "openai" else None, think=think_ficha,
        )
        chave = hash_chunk(str(len(leituras)), f"{provedor_ficha}:{modelo}", pedido, assinatura)
        chaves[etapa] = (chave, assinatura)
        for chave_cache, assinatura_cache in candidatos_cache(str(len(leituras)), pedido, assinatura, ctx_doc=ctx_doc):
            entrada = ler_cache_valido(chave_cache, nome_arquivo, "ficha", assinatura_cache)
            if entrada is None:
                continue
            texto = entrada["resumo"]
            if entrada.get("resposta_sha256") != hashlib.sha256(texto.encode("utf-8")).hexdigest():
                continue
            if ajuste := entrada.get("ajuste_rotulo_palavras_chave"):
                original = entrada.get("resposta_original")
                if (not isinstance(original, str) or
                        hashlib.sha256(original.encode("utf-8")).hexdigest() != entrada.get("resposta_original_sha256")):
                    continue
                if normalizar_rotulo_palavras_chave_finais(original) != (texto, ajuste):
                    continue
            ficha, palavras_chave = separar_ficha_e_palavras_chave(texto)
            if ficha_valida(ficha, total_partes=len(leituras), palavras_chave=palavras_chave):
                registrar_cache("ficha_final", f"{provedor_ficha}:{modelo}", len(texto), assinatura_cache, ctx_doc=ctx_doc)
                return ficha, [termo.strip() for termo in (palavras_chave or "").split(",") if termo.strip()]

    for etapa, pedido in tentativas:
        try:
            original = chamar_modelo_ficha(
                pedido, provedor_ficha, modelo, num_predict=limite, num_ctx=16384,
                temperature=temperatura, etapa=etapa, think=think_ficha, ctx_doc=ctx_doc,
            )
        except FalhaGeracao as erro:
            if etapa == "ficha_final_retentativa":
                msg = f"nova tentativa da ficha final: {descrever_falha_geracao(erro)}"
                _definir_erro_doc(ctx_doc, msg)
                print(f"    ✗ {msg}")
            raise
        resposta, ajuste = normalizar_rotulo_palavras_chave_finais(original)
        ficha, palavras_chave = separar_ficha_e_palavras_chave(resposta)
        causa = diagnosticar_ficha_invalida(ficha, palavras_chave, len(leituras))
        chave, assinatura = chaves[etapa]
        if not causa:
            if not etapa_atual_tem_aviso(ctx_doc=ctx_doc):
                salvar_cache_valido(chave, dados_cache_ficha(resposta, original, ajuste),
                                    nome_arquivo, assinatura)
            elif provedor_ficha == "ollama":
                preservar_resposta_diagnostica(
                    chave, original, nome_arquivo, etapa=etapa,
                    causa=ctx_doc.ultima_etapa["aviso"], assinatura=assinatura, ctx_doc=ctx_doc,
                )
            if ajuste:
                evento = ctx_doc.ultima_etapa
                if evento.get("etapa") == etapa:
                    if ctx_doc.execucao is not None:
                        with ctx_doc.execucao.metricas_lock:
                            evento["ajuste_rotulo_palavras_chave"] = ajuste
                    else:
                        evento["ajuste_rotulo_palavras_chave"] = ajuste
                print(f"    · Ficha final: rótulo {ajuste['rotulo_original']!r} normalizado para "
                      f"{ajuste['rotulo_normalizado']}")
            registrar_etapa_validada(etapa, ctx_doc=ctx_doc)
            print("    ✓ ficha final: contrato mínimo cumprido")
            return ficha, [termo.strip() for termo in (palavras_chave or "").split(",") if termo.strip()]
        preservar_resposta_diagnostica(
            chave, original, nome_arquivo, tipo="rejeitada", etapa=etapa, causa=causa,
            assinatura=assinatura, ctx_doc=ctx_doc,
        )
        if etapa == "ficha_final" and len(tentativas) > 1:
            print(f"    ! ficha final: contrato mínimo não cumprido ({causa}); nova tentativa local")
            continue
        _definir_erro_doc(ctx_doc, f"ficha final: {causa}")
        print(f"    ✗ ficha final: contrato mínimo não cumprido ({causa})")
        if provedor_ficha == "openai":
            raise FalhaGeracao("Ficha final inválida; nova chamada paga não iniciada automaticamente",
                               {"etapa": "ficha_final", "estado_integridade": "incompleto"})
        raise FalhaGeracao("Ficha final não passou na validação estrutural")


def validar_leitura_bruta(
    texto: str, fonte: Path, registros: list[dict] | None = None,
) -> tuple[list[str], list[str], list[int]]:
    """Confere a origem e a sequência das partes antes de publicar ou reutilizar a leitura."""
    from identidade_documental.frontmatter import hash_integral_confere

    meta, corpo = extrair_frontmatter(texto)
    if meta.get("tipo") != "leitura-bruta":
        raise ValueError("Informe um Markdown de leitura bruta do Roer.")
    if (meta.get("arquivo-original") != fonte.name
            or hash_integral_confere(fonte.read_bytes(), meta.get("fonte-sha256")) is None):
        raise ValueError("A proveniência da leitura bruta não coincide com a fonte atual.")

    blocos = re.split(r"\n---\n\n## Parte (\d+)\n\n", "\n" + corpo)
    numeros = [int(n) for n in blocos[1::2]]
    if not numeros or numeros != list(range(1, len(numeros) + 1)):
        raise ValueError("As partes devem estar presentes uma única vez e em ordem.")
    if meta.get("chunks-processados") != len(numeros):
        raise ValueError("O número de partes diverge dos metadados da leitura.")
    if registros is not None:
        if len(registros) != len(numeros) or any(
            registro["identidade"]["partes_fornecidas"] != [parte]
            for parte, registro in enumerate(registros, 1)
        ):
            raise ValueError("Ordem ou escopo das leituras estruturadas divergente")
    leituras = [parte.strip() for parte in blocos[2::2]]
    if registros is None:
        for numero, leitura in enumerate(leituras, 1):
            validar_leitura_parcial(leitura, numero)
    return leituras, meta.get("palavras-chave") or [], meta.get("palavras-por-chunk") or []


def carregar_leitura_bruta_processada(
    leitura_path: Path, *, fonte: Path | None = None,
) -> tuple[list[str], list[str], list[int]]:
    """Na retomada do Roer, valida a leitura contra a fonte antes de reutilizá-la."""
    texto = leitura_path.read_text(encoding="utf-8")
    if fonte is not None:
        return validar_leitura_bruta(texto, fonte)
    meta, corpo = extrair_frontmatter(texto)
    leituras = partes_leitura_bruta(corpo)
    palavras_chave = meta.get("palavras-chave", []) or []
    chunk_words = meta.get("palavras-por-chunk", []) or []
    return leituras, palavras_chave, chunk_words


# ─────────────────────────────────────────────
# 6. PIPELINE PRINCIPAL
# ─────────────────────────────────────────────


def _dependencias_fluxo_estruturado():
    from fluxo_estruturado_roer import DependenciasFluxo

    return DependenciasFluxo(
        assinatura_chamada=assinatura_chamada,
        anunciar_etapa=anunciar_etapa,
        registrar_cache=registrar_cache,
        registrar_etapa_validada=registrar_etapa_validada,
        validar_texto_modelo=validar_texto_modelo,
        registrar_etapa=registrar_etapa,
        registrar_uso_openai=registrar_uso_openai,
        solicitar_resposta=solicitar_resposta,
        consolidar_unidades=consolidar_unidades,
        formatar_partes_cobertas=formatar_partes_cobertas,
        max_rodadas_sintese=MAX_RODADAS_SINTESE,
        timeout_segundos=TIMEOUT_SEGUNDOS,
        ollama_url=OLLAMA_URL,
    )


def _verificar_preflight_documento(
    caminho: Path,
    leitura_path: Path,
    saida_path: Path,
    pasta_leituras: Path,
    modo: str,
    formato_saida: str,
    forcar: bool,
) -> tuple[str, str, bool, dict | None]:
    """Valida origem e atualidade antes de pular ou permitir publicação."""
    def falha(causa, etapa):
        return formato_saida, modo, forcar, {
            "repetir_comando": False,
            "arquivo": caminho.name, "status": f"ERRO: {causa}",
            "estado_integridade": "incompleto", "etapas_concluidas": [],
            "etapas_pendentes": [etapa], "causa": causa, "indexada": False,
        }

    origem = str(caminho.resolve())
    integridade_path = pasta_leituras / ".integridade" / f"{caminho.stem}.json"
    try:
        derivados = {
            destino: extrair_frontmatter(destino.read_text(encoding="utf-8"))[0]
            for destino in (leitura_path, saida_path) if destino.exists()
        }
        estado_anterior = {}
        if integridade_path.exists():
            try:
                estado_anterior = json.loads(integridade_path.read_text(encoding="utf-8"))
                if not isinstance(estado_anterior, dict):
                    estado_anterior = {"estado_integridade": "incompleto"}
            except (OSError, ValueError):
                estado_anterior = {"estado_integridade": "incompleto"}
        if formato_saida == "auto":
            meta_leitura = derivados.get(leitura_path)
            formato_saida = (
                "markdown" if meta_leitura is not None
                and meta_leitura.get("formato-geracao") != "json_schema" else "json"
            )
        for destino, meta_derivado in (*derivados.items(), (integridade_path, estado_anterior)):
            caminho_registrado = meta_derivado.get("fonte-caminho")
            nome_registrado = meta_derivado.get("arquivo-original")
            if (caminho_registrado and caminho_registrado != origem
                    or nome_registrado and nome_registrado != caminho.name):
                return falha(f"{destino.name} pertence a outra fonte. Use destinos separados.", "origem dos derivados")
        fonte_bytes = caminho.read_bytes()
        fonte_sha = hashlib.sha256(fonte_bytes).hexdigest()
        meta, corpo = extrair_frontmatter(fonte_bytes.decode("utf-8"))
        corpo_sha = hash_texto_sqlite(corpo)
    except (OSError, ValueError, AttributeError, TypeError) as erro:
        return falha(f"leitura da fonte ou dos derivados: {erro}", "origem dos derivados")

    def verificar_atualidade(hash_atual):
        for destino, meta_derivado in derivados.items():
            corpo_publicado = meta_derivado.get("fonte-conteudo-sha256")
            publicado = meta_derivado.get("fonte-sha256")
            if not publicado:
                return falha(f"Atualidade indeterminada em {destino.name}: sem hash histórico. "
                             "O --forcar preserva arquivos sem origem comprovada. Para uma nova leitura, "
                             "use Completo na Toca e aceite criar uma versão de comparação. "
                             "Para aproveitar a leitura antiga, é preciso validar e migrar o par.", "atualidade dos derivados")
            if corpo_publicado:
                atual = corpo_publicado == corpo_sha
            else:
                # Hash integral legado: o ficheiro igual, ou igual exceto pela
                # linha doc_uid inscrita depois (verificação explícita, sem recálculo).
                from identidade_documental.frontmatter import hash_integral_confere
                atual = publicado == hash_atual or (
                    hash_integral_confere(fonte_bytes, publicado) == "integral_sem_doc_uid")
            if not atual and (not forcar
                                            or (modo == "fichar" and destino == leitura_path)
                                            or meta_derivado.get("fonte-caminho") != origem):
                return falha(f"Derivado desatualizado: {destino.name}. Use destinos separados ou "
                             "--forcar em modo completo para uma origem confirmada.", "atualidade dos derivados")
        return None

    pendencia = verificar_atualidade(fonte_sha)
    if pendencia:
        return pendencia
    try:
        pdf = localizar_pdf(caminho, meta, REPO_ROOT)
        conversao = meta.get("conversao") if isinstance(meta.get("conversao"), dict) else {}
        pdf_registrado = conversao.get("pdf-sha256")
        if pdf is not None and pdf_registrado and sha256_arquivo(pdf) != pdf_registrado:
            raise ValueError("PDF de origem diverge do SHA-256 declarado")
    except Exception as erro:
        return falha(f"origem PDF: {erro}", "origem documental")
    if sha256_arquivo(caminho) != fonte_sha:
        return falha("Markdown modificado durante a verificação", "atualidade da fonte")

    retomar = estado_anterior.get("estado_integridade") in {"incompleto", "requer_revisao"}
    vai_publicar = forcar or retomar or (
        modo == "completo" and (leitura_path not in derivados or saida_path not in derivados)
    )
    if vai_publicar:
        destinos_gravaveis = {
            "completo": (leitura_path, saida_path),
            "leitura": (leitura_path,),
            "fichar": (saida_path,),
        }[modo]
        for destino in destinos_gravaveis:
            if destino in derivados and derivados[destino].get("fonte-caminho") != origem:
                return falha(f"Origem por caminho não confirmada para {destino.name}. "
                             "Use destinos separados.", "origem dos derivados")
        forcar = forcar or retomar
    if modo == "completo" and saida_path.exists() and leitura_path.exists() and not forcar:
        return formato_saida, modo, forcar, {
            "arquivo": caminho.name, "status": "pulado (já existe)",
            "estado_integridade": "pulado", "etapas_concluidas": ["ficha", "leitura"],
            "etapas_pendentes": [], "indexada": False, "causa": "saídas já existentes",
        }
    if modo == "leitura" and leitura_path.exists() and not forcar:
        return formato_saida, modo, forcar, {
            "arquivo": caminho.name, "status": "pulado (leitura já existe)",
            "estado_integridade": "pulado", "etapas_concluidas": ["leitura"],
            "etapas_pendentes": [], "indexada": False, "causa": "leitura já existente",
        }
    if modo == "fichar" and saida_path.exists() and not forcar:
        return formato_saida, modo, forcar, {
            "arquivo": caminho.name, "status": "pulado (ficha já existe)",
            "estado_integridade": "pulado", "etapas_concluidas": ["leitura"],
            "etapas_pendentes": [], "indexada": False, "causa": "ficha já existente",
        }
    return formato_saida, modo, forcar, None


def _preparar_documento_e_contexto(
    caminho: Path,
    *,
    modelo: str,
    modelo_consolidacao: str,
    provedor_leitura: str,
    provedor_ficha: str,
    reutilizar_orcamentos_openai: bool,
    ctx_doc: ContextoDocumento,
) -> tuple[dict, str, str]:
    ctx_doc.orcamentos_cache_openai = (
        levantar_orcamentos_cache(caminho.stem) if reutilizar_orcamentos_openai else {}
    )
    doc = ler_arquivo(caminho)
    doc["modelo"] = modelo
    doc["provedor_leitura"] = provedor_leitura
    doc["provedor_ficha"] = provedor_ficha
    doc["modelo_consolidacao"] = modelo_consolidacao or modelo
    titulo_prompt = identificar_documento_para_prompt(doc)
    return doc, titulo_prompt, caminho.stem


def _executar_fase_leitura(
    doc: dict,
    caminho: Path,
    leitura_path: Path,
    titulo_prompt: str,
    nome_cache: str,
    *,
    estruturado: bool,
    retomar_markdown: bool,
    modo: str,
    somente_cache_leituras: bool,
    somente_cache_sinteses: bool,
    retomar_na_rodada: int,
    chunk_palavras: int,
    chunk_sobreposicao: int,
    provedor_leitura: str,
    provedor_ficha: str,
    modelo: str,
    orcamento_leitura_openai: int,
    contexto_leitura_ollama: int,
    orcamento_leitura_ollama: int,
    leitura_experimental: bool,
    think_leitura: bool | None,
    registros,
    deps_fluxo,
    ctx_doc: ContextoDocumento,
) -> tuple[list[str], list[int], list[str], list[str], list[dict], str, dict | None]:
    """Executa leitura/retomada e prepara a projeção da leitura bruta."""
    registros_leitura: list[dict] = []
    chunks: list[str] = []
    chunk_words: list[int] = []
    leituras: list[str] = []
    todas_kw: list[str] = []
    leitura_conteudo = ""

    if estruturado:
        from contratos_roer import render_leitura
        from fluxo_estruturado_roer import leitura_json

        chunks = quebrar_em_chunks(doc["corpo"], max_palavras=chunk_palavras,
                                  sobreposicao=chunk_sobreposicao)
        doc["segmentacao"] = {"max_palavras": chunk_palavras, "sobreposicao": chunk_sobreposicao}
        chunk_words = [len(chunk.split()) for chunk in chunks]
        todas_kw = list(doc["tags"])
        for parte, chunk in enumerate(chunks, 1):
            if retomar_markdown:
                leitura, kw = resumir_chunk(
                    chunk, modelo, titulo_prompt, parte, len(chunks), nome_cache, provedor_leitura,
                    somente_cache=True, orcamento_openai=orcamento_leitura_openai,
                    contexto_ollama=contexto_leitura_ollama, orcamento_ollama=orcamento_leitura_ollama, think=think_leitura,
                    experimental=leitura_experimental,
                    ctx_doc=ctx_doc,
                )
            else:
                limite = orcamento_leitura_openai if provedor_leitura == "openai" else orcamento_leitura_ollama
                registro = leitura_json(
                    deps_fluxo, registros, titulo_prompt, chunk, parte, len(chunks), provedor_leitura, modelo,
                    limite, think_leitura, modo == "fichar" or somente_cache_leituras
                    or somente_cache_sinteses or retomar_na_rodada > 1,
                    ctx_doc=ctx_doc, contexto_ollama=contexto_leitura_ollama,
                    experimental=leitura_experimental,
                )
                registros_leitura.append(registro)
                objeto = registro["resultado"]["objeto"]
                leitura, kw = render_leitura(objeto, parte), objeto["palavras_chave"]
            leituras.append(leitura)
            todas_kw.extend(kw)
            print(f"    · Progresso de leitura: {parte}/{len(chunks)} partes")
        if not leituras:
            raise FalhaGeracao("Nenhuma leitura disponível")
        if registros_leitura:
            doc["formato_geracao"] = "json_schema"
            doc["data_publicacao"] = registros_leitura[-1]["resultado"]["data"]
        if modo != "fichar":
            leitura_conteudo = gerar_leitura_bruta_obsidian(doc, leituras, todas_kw, len(chunks), chunk_words)
    elif modo == "fichar":
        if not leitura_path.exists():
            return chunks, chunk_words, leituras, todas_kw, registros_leitura, leitura_conteudo, {
                "arquivo": caminho.name, "status": "ERRO: leitura bruta não encontrada; rode --modo leitura primeiro",
                "estado_integridade": "incompleto", "etapas_concluidas": [],
                "etapas_pendentes": ["leitura bruta"],
                "causa": "leitura bruta não encontrada; execute --modo leitura e depois --modo fichar",
                "indexada": False,
            }
        leituras, _, chunk_words = carregar_leitura_bruta_processada(leitura_path, fonte=caminho)
        validar_entrada_unidades([(f"[Parte {i + 1}]", texto) for i, texto in enumerate(leituras)])
    else:
        chunks = quebrar_em_chunks(
            doc["corpo"],
            max_palavras=chunk_palavras,
            sobreposicao=chunk_sobreposicao,
        )
        doc["segmentacao"] = {"max_palavras": chunk_palavras, "sobreposicao": chunk_sobreposicao}
        chunk_words = [len(chunk.split()) for chunk in chunks]
        todas_kw = list(doc["tags"])
        total_partes = len(chunks)
        for i, chunk in enumerate(chunks, start=1):
            leitura, kw = resumir_chunk(
                chunk=chunk,
                modelo=modelo,
                titulo=titulo_prompt,
                parte_atual=i,
                total_partes=total_partes,
                nome_arquivo=nome_cache,
                provedor_leitura=provedor_leitura,
                orcamento_openai=orcamento_leitura_openai,
                contexto_ollama=contexto_leitura_ollama, orcamento_ollama=orcamento_leitura_ollama,
                experimental=leitura_experimental,
                think=think_leitura,
                somente_cache=somente_cache_leituras or somente_cache_sinteses or (
                    retomar_na_rodada > 1 and provedor_ficha == "openai"
                ),
                ctx_doc=ctx_doc,
            )
            leituras.append(leitura)
            print(f"    · Progresso de leitura: {len(leituras)}/{total_partes} partes")
            todas_kw.extend(kw)
        validar_entrada_unidades([(f"[Parte {i + 1}]", texto) for i, texto in enumerate(leituras)])
        if len(leituras) != total_partes:
            raise FalhaGeracao(f"Leitura incompleta: {len(leituras)}/{total_partes} partes")

        leitura_conteudo = gerar_leitura_bruta_obsidian(doc, leituras, todas_kw, len(chunks), chunk_words)
        if (somente_cache_leituras and leitura_path.exists()
                and carregar_leitura_bruta_processada(leitura_path)[0] == leituras):
            leitura_conteudo = leitura_path.read_text(encoding="utf-8")

    return chunks, chunk_words, leituras, todas_kw, registros_leitura, leitura_conteudo, None


def _executar_fase_ficha(
    doc: dict,
    titulo_prompt: str,
    leituras: list[str],
    registros_leitura: list[dict],
    nome_cache: str,
    chunk_words: list[int],
    *,
    estruturado: bool,
    provedor_ficha: str,
    modelo: str,
    modelo_consolidacao: str,
    orcamentos_openai: tuple[int, ...],
    orcamentos_locais: tuple[int, ...],
    orcamento_ficha_openai: int,
    think_sintese: bool | None,
    think_ficha: bool | None,
    temperatura_ficha_ollama: float,
    retomar_markdown: bool,
    somente_cache_sinteses: bool,
    retomar_na_rodada: int,
    registros,
    deps_fluxo,
    ctx_doc: ContextoDocumento,
    limite_contexto_consolidacao: int | None = None,
    ficha_generativa_legada: bool = False,
) -> str:
    """Monta a ficha; a consolidação generativa permanece disponível por opção."""
    interno = doc.pop("plano_interno", None)
    if interno is not None:
        from sintese_imanente import metadados
        doc["sintese_interna"] = metadados(interno)
    if interno is None and not ficha_generativa_legada and estruturado:
        from contratos_roer import montar_ficha_leituras
        ficha_texto, kw_final, data_ficha = montar_ficha_leituras(registros_leitura, len(leituras))
        doc["formato_geracao"] = "json_schema"
        doc["estrategia_consolidacao"] = "programatica_f1"
        doc["data_publicacao"] = data_ficha
    elif interno is None and not ficha_generativa_legada:
        raise ValueError("Ficha programática exige leituras JSON canônicas; use --ficha-generativa-legada para Markdown")
    elif estruturado:
        from fluxo_estruturado_roer import sintetizar_e_fichar

        ficha_texto, kw_final, data_ficha, estrategia_efetiva = sintetizar_e_fichar(
            deps_fluxo, registros, titulo_prompt, leituras, registros_leitura, nome_cache,
            provedor_ficha, modelo_consolidacao or modelo,
            orcamentos_openai if provedor_ficha == "openai" else orcamentos_locais,
            orcamento_ficha_openai if provedor_ficha == "openai" else ORCAMENTO_FICHA,
            think_sintese, think_ficha, temperatura_ficha_ollama if provedor_ficha == "ollama" else 0.5,
            legado=retomar_markdown, somente_cache_sinteses=somente_cache_sinteses,
            retomar=retomar_na_rodada, ctx_doc=ctx_doc,
            limite_contexto=limite_contexto_consolidacao, interno=interno,
        )
        doc["formato_geracao"] = "json_schema"
        doc["estrategia_consolidacao"] = (
            "direta" if estrategia_efetiva == "direta" else "condensacao")
        if interno is not None:
            doc["estrategia_consolidacao"] = "imanente_bge_" + doc["estrategia_consolidacao"]
        doc["data_publicacao"] = data_ficha
    else:
        ficha_texto, kw_final = consolidar_resumos(
            titulo_prompt,
            leituras,
            modelo_consolidacao or modelo,
            nome_cache,
            provedor_ficha=provedor_ficha,
            orcamentos_openai=orcamentos_openai,
            retomar_na_rodada=retomar_na_rodada,
            somente_cache_sinteses=somente_cache_sinteses,
            orcamento_ficha_openai=orcamento_ficha_openai,
            think_sintese=think_sintese,
            think_ficha=think_ficha,
            temperatura_ficha_ollama=temperatura_ficha_ollama,
            limite_contexto=limite_contexto_consolidacao,
            ctx_doc=ctx_doc,
        )
    return gerar_ficha_obsidian(doc, ficha_texto, kw_final, len(leituras), chunk_words)


def _fonte_catalogada(doc, banco):
    """Confere a identidade do Arrumar sem criar tabelas nem resegmentar o original."""
    from contextlib import closing
    from config_rato import raiz_da_base_ativa
    from arrumar_vetorial import fonte_aprovada, fonte_atual

    caminho = Path(doc["caminho"])
    raiz = raiz_da_base_ativa(banco)
    with closing(abrir_indice_leitura(banco)) as conn:
        if raiz is not None:
            fonte = fonte_atual(conn, fonte_aprovada(raiz, caminho))
            if fonte["obra_id"] is not None:
                obra = conn.execute("SELECT rato_id FROM obras WHERE id=?", (fonte["obra_id"],)).fetchone()
                if not obra or fonte["rato_id"] not in (None, obra[0]):
                    raise ValueError("Identidade da obra diverge da fonte aprovada no Arrumar.")
                fonte["rato_id"] = obra[0]
        else:
            # Catálogos isolados não possuem necessariamente a projeção P6.
            linha = conn.execute("""
                SELECT d.id AS documento_id, d.obra_id, d.hash, o.rato_id
                FROM documentos d LEFT JOIN obras o ON o.id=d.obra_id
                WHERE d.caminho=? AND d.papel='fonte_textual'
            """, (str(caminho),)).fetchone()
            if linha is None:
                raise ValueError("Fonte ausente do catálogo. Execute o Arrumar antes de roer.")
            fonte = dict(linha)
    if fonte["hash"] != hash_texto_sqlite(doc["corpo"]) or ler_arquivo(caminho)["corpo"] != doc["corpo"]:
        raise ValueError("Original alterado. Atualize o Arrumar antes de roer.")
    for campo in ("documento_id", "obra_id", "rato_id", "doc_uid"):
        valor = doc.get(campo) or doc["meta"].get(campo)
        if valor is not None and campo in fonte and valor != fonte[campo]:
            raise ValueError(f"{campo} diverge do catálogo do Arrumar.")
    return fonte


def _publicar_sem_indexacao(destino, conteudo, proveniencia):
    conteudo = _com_identidade_documental(destino, conteudo)
    if extrair_frontmatter(conteudo)[0].get("papel") == "ficha":
        conteudo = _preparar_ficha_publicacao(destino, conteudo)
    novo, _ = _inscrever_proveniencia(conteudo, proveniencia)
    if destino.exists():
        anterior = destino.read_text(encoding="utf-8")
        if anterior == novo:
            return
        meta, _ = extrair_frontmatter(anterior)
        if meta.get("documento_id") is not None:
            raise FalhaGeracao(f"{destino.name} já possui identidade no banco; use outro destino "
                               "ou registre os derivados no catálogo.")
    gravar_texto(destino, novo)


def _proveniencia_fichar(banco, fonte, leitura, corpo_fonte, leituras):
    """Consulta somente leitura e herda apenas um vínculo documental confirmado."""
    if banco is None or not banco.is_file() or not leitura.is_file():
        return {}
    from contextlib import closing

    with closing(sqlite3.connect(banco.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        try:
            row = conn.execute(
                """
                SELECT o.rato_id, l.obra_id, l.id, l.hash, f.hash
                  FROM documentos l JOIN documentos f ON f.id = l.deriva_de_documento_id
                  JOIN obras o ON o.id = l.obra_id AND o.id = f.obra_id
                 WHERE l.caminho = ? AND f.caminho = ? AND l.papel = 'leitura'
                   AND f.papel = 'fonte_textual' AND l.identidade_status = 'confirmada'
                   AND f.identidade_status = 'confirmada'
                """, (str(leitura), str(fonte)),
            ).fetchone()
        except sqlite3.OperationalError:
            return {}
    if row and row[3] == sha256_arquivo(leitura) and row[4] == hash_texto_sqlite(corpo_fonte):
        publicadas, _, _ = carregar_leitura_bruta_processada(leitura)
        if [texto.strip() for texto in publicadas] == [texto.strip() for texto in leituras]:
            return dict(rato_id=row[0], obra_id=row[1], deriva_de_documento_id=row[2])
    return {}


def _publicar_derivado(conn, destino, doc, conteudo, papel, pai, rato_id,
                      *, estado_pai_esperado=None):
    from identidade_documental.producao import uid_para_destino
    from identidade_documental.contrato import novo_doc_uid

    anterior = conn.execute("SELECT id, meta_json FROM documentos WHERE caminho = ?", (str(destino),)).fetchone()
    reservado = json.loads(anterior["meta_json"] or "{}").get("doc_uid") if anterior else None
    uid = reservado or (uid_para_destino(destino) if destino.exists() else novo_doc_uid())
    conteudo = _com_identidade_documental(destino, conteudo, uid)
    if papel == "ficha":
        conteudo = _preparar_ficha_publicacao(destino, conteudo)
    documento_id = registrar_documento_derivado(
        conn, caminho=str(destino), titulo=doc["titulo"], corpo=None,
        obra_id=int(doc["obra_id"]), papel=papel, deriva_de_documento_id=pai,
        meta={"doc_uid": uid} if uid else None,
    )
    proveniencia = dict(rato_id=rato_id, obra_id=doc["obra_id"], documento_id=documento_id,
                       deriva_de_documento_id=pai)
    texto, meta = _inscrever_proveniencia(conteudo, proveniencia)
    esperado = texto.encode("utf-8")
    # Uma republicação interrompida mantém o ID e o último hash confirmado.
    conn.execute("UPDATE documentos SET identidade_status = 'pendente' WHERE id = ?", (documento_id,))
    conn.commit()
    gravar_texto(destino, texto)
    publicado = destino.read_bytes()
    if publicado != esperado:
        raise FalhaGeracao(f"Conteúdo publicado diverge do documento preparado: {destino.name}")
    confirmar_publicacao_derivada(conn, documento_id, publicado, meta)
    if uid is not None:
        from identidade_documental.operacao import confirmar_derivacao
        confirmar_derivacao(conn, documento_id, pai, estado_pai_esperado=estado_pai_esperado)
    return proveniencia


def _publicar_derivados(doc, leitura_path, leitura_conteudo,
                        saida_path, conteudo, banco, ctx_doc):
    from contextlib import closing, nullcontext

    lock = ctx_doc.execucao.sqlite_lock if ctx_doc.execucao is not None else nullcontext()
    with lock, bloqueio_indice(banco):
        fonte = _fonte_catalogada(doc, banco)
        if fonte["obra_id"] is not None:
            if not fonte["rato_id"]:
                raise FalhaGeracao("Obra SQLite inexistente; publicação interrompida.")
            doc = dict(doc, obra_id=fonte["obra_id"])
            with closing(conectar_sqlite(banco, criar_diretorio=False)) as conn:
                identidade_leitura = _publicar_derivado(
                    conn, leitura_path, doc, leitura_conteudo, "leitura", fonte["documento_id"], fonte["rato_id"],
                    estado_pai_esperado=doc["corpo_sha256"],
                )
                if conteudo is not None:
                    _, corpo_leitura = extrair_frontmatter(leitura_conteudo)
                    _publicar_derivado(conn, saida_path, doc, conteudo, "ficha",
                                       identidade_leitura["documento_id"], fonte["rato_id"],
                                       estado_pai_esperado=hash_texto_sqlite(corpo_leitura))
                return identidade_leitura
        _publicar_sem_indexacao(leitura_path, leitura_conteudo, {})
        if conteudo is not None:
            _publicar_sem_indexacao(saida_path, conteudo, {})
        # Fontes legadas sem obra não reservam linhas para os derivados.
        # A sincronização registra a identidade material no P6.
        from identidade_documental.operacao import sincronizar_indice_ativo
        if not sincronizar_indice_ativo(banco):
            raise FalhaGeracao("Derivados gravados, mas a sincronização P6 falhou.")
        return {}


def _registrar_diagnostico_falha_documento(
    caminho: Path,
    pasta_leituras: Path,
    erro: Exception,
    ctx_doc: ContextoDocumento,
) -> dict:
    eventos = _eventos_documento(ctx_doc)
    if isinstance(erro, FalhaGeracao) and erro.registro:
        eventos.append({"resultado": "falha", **erro.registro})
    diagnostico = {"arquivo": caminho.name, "fonte-caminho": str(caminho.resolve()), "estado_integridade": "incompleto",
                   "erro": str(erro), "metricas_etapas": eventos}
    diagnostico_dir = pasta_leituras / ".integridade"
    diagnostico_dir.mkdir(parents=True, exist_ok=True)
    gravar_texto(diagnostico_dir / f"{caminho.stem}.json",
                 json.dumps(diagnostico, ensure_ascii=False, indent=2))
    eventos = _eventos_documento(ctx_doc)
    concluidas = sorted({m.get("etapa") + (" (cache)" if m.get("recuperado_do_cache") else "")
                         for m in eventos if m.get("etapa") and m.get("estado_integridade") == "concluido"})
    causa = ctx_doc.erro_integridade or descrever_falha_geracao(erro)
    return {"arquivo": caminho.name, "status": f"INCOMPLETO: {erro}", "estado_integridade": "incompleto",
            "etapas_concluidas": concluidas, "etapas_pendentes": ["concluir a etapa que falhou"],
            "causa": causa, "indexada": False}


def _completar_relacoes(caminho, leitura, ficha, db, provedor, modelo, ctx_doc, *, comparar=False):
    """Etapa retomável. Uma falha não invalida a interpretação já concluída."""
    from contextlib import closing
    from relacoes_roer import compor

    resultado = dict(arquivo=caminho.name, etapas_concluidas=["leitura", "ficha"], indexada=not comparar)
    try:
        anterior = ficha.read_text(encoding="utf-8")
        meta, corpo = extrair_frontmatter(anterior, strip_corpo=False)
        if not meta.get("geracao-corpo-sha256") or not meta.get("geracao-meta-sha256"):
            raise ValueError("Ficha sem assinaturas de geração. Preserve a ficha antiga.")
        # Recusar alterações humanas ambíguas antes da chamada ao provedor.
        sem_notas = re.split(r"(?m)^## Notas do investigador\s*$", corpo, maxsplit=1)[0]
        _preparar_ficha_publicacao(ficha, f"---\n{renderizar_frontmatter(meta)}\n---\n{sem_notas}")
        leitura_sha = sha256_arquivo(leitura)
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            vinculo = conn.execute("""
                SELECT f.obra_id, l.id, o.rato_id FROM documentos f
                JOIN documentos l ON l.id=f.deriva_de_documento_id AND l.obra_id=f.obra_id
                JOIN documentos d ON d.id=l.deriva_de_documento_id AND d.obra_id=f.obra_id
                JOIN obras o ON o.id=f.obra_id
                WHERE f.caminho=? AND l.caminho=? AND d.caminho=? AND l.hash=?
                  AND f.papel='ficha' AND l.papel='leitura' AND d.papel='fonte_textual'
                  AND l.identidade_status='confirmada' AND f.identidade_status='confirmada'
            """, (str(ficha), str(leitura), str(caminho), leitura_sha)).fetchone()
        if not vinculo:
            # Originais já presentes no Arrumar podem não ter obra_id operacional.
            # Preservar nesse caso a publicação sem reserva SQLite usada pelo Roer.
            meta_leitura = extrair_frontmatter(leitura.read_text(encoding="utf-8"))[0]
            if (meta.get("documento_id") is not None or meta_leitura.get("documento_id") is not None
                    or any(m.get("fonte-caminho") != str(caminho.resolve())
                           or m.get("fonte-conteudo-sha256") != meta.get("fonte-conteudo-sha256")
                           for m in (meta, meta_leitura))):
                raise ValueError("Vínculo entre original, leitura e ficha não confirmado.")

        def gerar(prompt):
            resposta = chamar_modelo_ficha(prompt, provedor, modelo, num_predict=3200,
                                           temperature=0.2, etapa="relacional", think=False, ctx_doc=ctx_doc)
            if ctx_doc.ultima_etapa.get("aviso"):
                raise FalhaGeracao("Resposta relacional truncada ou com aviso.")
            return resposta

        print(f"Leitura relacional · BGE-M3 local · interpretação {provedor}/{modelo}")
        novo = compor(anterior, Path.cwd().resolve(), db, caminho, provedor, modelo, gerar)
        from contextlib import nullcontext
        with (nullcontext() if comparar else bloqueio_indice(db)):
            if ficha.read_text(encoding="utf-8") != anterior or sha256_arquivo(leitura) != leitura_sha:
                raise ValueError("Leitura ou ficha alterada durante a geração.")
            if comparar and vinculo:
                raise ValueError("A comparação exige destinos sem vínculo no índice.")
            if vinculo:
                obra, pai, rato_id = vinculo
                corpo_leitura = extrair_frontmatter(leitura.read_text(encoding="utf-8"))[1]
                with closing(conectar_sqlite(db, criar_diretorio=False)) as conn:
                    _publicar_derivado(conn, ficha, dict(obra_id=obra, titulo=meta["titulo"]), novo,
                                       "ficha", pai, rato_id, estado_pai_esperado=hash_texto_sqlite(corpo_leitura))
            else:
                _publicar_sem_indexacao(ficha, novo, {})
        resultado["etapas_concluidas"].append("relacional")
        print(f"Leitura relacional registrada em {ficha}")
        return dict(resultado, status="ok", estado_integridade="concluido", etapas_pendentes=[])
    except Exception as erro:
        return dict(resultado, status="INCOMPLETO: leitura relacional", causa=str(erro),
                    estado_integridade="incompleto", etapas_pendentes=["relacional"])


def processar_documento(caminho: Path, pasta_saida: Path, pasta_leituras: Path,
                         modelo: str,
                         modelo_consolidacao: str = "",
                         provedor_ficha: str = "ollama",
                         sqlite_busca_path: Path | None = None,
                         indexar_sqlite: bool = True,
                         modo: str = "completo",
                         forcar: bool = False,
                         chunk_palavras: int = CHUNK_MAX_WORDS,
                         chunk_sobreposicao: int = CHUNK_OVERLAP,
                         provedor_leitura: str = "ollama",
                         orcamentos_openai: tuple[int, ...] = (ORCAMENTO_SINTESE,),
                         retomar_na_rodada: int = 1,
                         somente_cache_sinteses: bool = False,
                         orcamento_ficha_openai: int = ORCAMENTO_FICHA,
                         orcamento_leitura_openai: int = ORCAMENTO_LEITURA,
                         reutilizar_orcamentos_openai: bool = False,
                         think_leitura: bool | None = None,
                         think_sintese: bool | None = None,
                         think_ficha: bool | None = None,
                         temperatura_ficha_ollama: float = 0.5,
                         somente_cache_leituras: bool = False,
                         formato_saida: str = "markdown",
                         orcamentos_locais: tuple[int, ...] = ORCAMENTOS_SINTESE_OLLAMA_JSON,
                         retomar_markdown: bool = False,
                         ctx_execucao: ContextoExecucao | None = None,
                         etapa_retomada_openai: str | None = None,
                         orcamento_retomada_openai: int | None = None,
                         limite_contexto_consolidacao: int | None = None,
                         contexto_leitura_ollama: int = 8192,
                         orcamento_leitura_ollama: int = ORCAMENTO_LEITURA,
                         ficha_generativa_legada: bool = False,
                         relacional: bool = False, provedor_relacional: str = "ollama",
                         somente_relacional: bool = False, comparar: bool = False,
                         sintese_imanente: bool = False, reusar_comparacao: str | None = None) -> dict:
    """Processa um único .md e salva leitura bruta + ficha. Retorna status."""
    if modo == "indexar":  # Alias histórico para a leitura bruta.
        modo = "leitura"
    if comparar:
        validar_destinos_comparacao(pasta_leituras, pasta_saida)
        if modo != "completo" or forcar:
            raise ValueError("Comparação exige modo completo sem --forcar.")
        indexar_sqlite = False
    if somente_relacional:
        if forcar:
            raise ValueError("A atualização relacional não admite reprocessamento forçado.")
        relacional = True
    if relacional:
        if modo != "completo" or (not indexar_sqlite and not comparar) or sqlite_busca_path is None:
            raise ValueError("A leitura relacional exige modo completo e índice documental.")
        if provedor_relacional not in ("openai", "ollama"):
            raise ValueError("Provedor relacional inválido.")
        modelo_relacional = MODELO_OLLAMA_PADRAO if provedor_relacional == "ollama" else MODELO_TERRA
        if provedor_ficha == provedor_relacional and modelo_consolidacao:
            modelo_relacional = modelo_consolidacao
    pasta_saida.mkdir(parents=True, exist_ok=True)
    pasta_leituras.mkdir(parents=True, exist_ok=True)
    saida_path = pasta_saida / f"FICHA_{caminho.stem}.md"
    leitura_path = pasta_leituras / f"LEITURA_{caminho.stem}.md"
    if retomar_markdown and (formato_saida != "json" or modo != "fichar"):
        raise ValueError("A ponte histórica exige JSON em modo fichar")

    destinos = [leitura_path, saida_path]
    # A trava cobre o preflight e a publicação. Ordenar os destinos
    # evita inversão de locks em execuções com sobreposição parcial.
    locks = set()
    for destino in destinos:
        nome = unicodedata.normalize("NFC", destino.name).casefold()
        chave = hashlib.sha256(nome.encode("utf-8")).hexdigest()
        locks.add(destino.parent.resolve() / ".locks-roer" / (chave + ".lock"))
    with ExitStack() as trancas:
        for lock in sorted(locks):
            trancas.enter_context(bloquear_arquivo(lock))
        formato_saida, modo, forcar, retorno_preflight = _verificar_preflight_documento(
            caminho, leitura_path, saida_path, pasta_leituras, modo, formato_saida, forcar,
        )
        if retorno_preflight is not None:
            if relacional and status_pulado(retorno_preflight["status"]):
                return _completar_relacoes(caminho, leitura_path, saida_path, sqlite_busca_path,
                                            provedor_relacional, modelo_relacional,
                                            ContextoDocumento(arquivo=caminho.name, execucao=ctx_execucao), comparar=comparar)
            return retorno_preflight
        if somente_relacional:
            return dict(arquivo=caminho.name, status="INCOMPLETO: leitura relacional",
                        estado_integridade="incompleto", etapas_concluidas=[],
                        etapas_pendentes=["relacional"], indexada=False,
                        causa="É preciso ter leitura bruta e ficha imanente atuais. Use Retomar ou Imanente.")

        ctx_doc = ContextoDocumento(arquivo=caminho.name, execucao=ctx_execucao)
        try:
            doc, titulo_prompt, nome_cache = _preparar_documento_e_contexto(
                caminho,
                modelo=modelo,
                modelo_consolidacao=modelo_consolidacao,
                provedor_leitura=provedor_leitura,
                provedor_ficha=provedor_ficha,
                reutilizar_orcamentos_openai=reutilizar_orcamentos_openai,
                ctx_doc=ctx_doc,
            )

            registrar = modo != "fichar" and indexar_sqlite and sqlite_busca_path is not None
            if indexar_sqlite and sqlite_busca_path is not None:
                fonte = _fonte_catalogada(doc, sqlite_busca_path)
                for campo in ("documento_id", "obra_id", "rato_id", "doc_uid"):
                    if campo in fonte:
                        doc[campo] = fonte[campo]

            estruturado = formato_saida == "json"
            registros = None
            deps_fluxo = None
            if estruturado:
                from registros_roer import RegistrosRoer

                registros = RegistrosRoer(pasta_leituras.parent / "geracoes-canonicas", caminho)
                if reusar_comparacao:
                    if not comparar or not sintese_imanente or not re.fullmatch(r"biblioteca|\d{8}-\d{6}-\d{6}", reusar_comparacao):
                        raise ValueError("Origem de comparação inválida.")
                    origem = (Path("fichas") if reusar_comparacao == "biblioteca"
                              else Path(".rato/comparacoes") / reusar_comparacao)
                    pasta = RegistrosRoer(origem / "geracoes-canonicas", caminho).pasta
                    if pasta.resolve() != Path.cwd() / pasta or pasta.resolve() == registros.pasta.resolve():
                        raise ValueError("Use uma comparação de origem independente e sem links.")
                    registros.leituras_externas = pasta
                    somente_cache_leituras = True
                    doc["comparacao_origem"] = reusar_comparacao
                    print(f"Leituras exclusivas do cache de {reusar_comparacao}")
                registros.etapa_retomada = etapa_retomada_openai
                registros.orcamento_retomada = orcamento_retomada_openai
                deps_fluxo = _dependencias_fluxo_estruturado()

            if sintese_imanente:
                from sintese_imanente import recuperar
                if not estruturado or sqlite_busca_path is None or modo == "leitura":
                    raise ValueError("A síntese imanente exige leitura estruturada e o índice do Arrumar.")
                partes = quebrar_em_chunks(doc["corpo"], chunk_palavras, chunk_sobreposicao)
                doc["plano_interno"] = recuperar(doc, partes, sqlite_busca_path)
            chunks, chunk_words, leituras, _, registros_leitura, leitura_conteudo, retorno_leitura = _executar_fase_leitura(
                doc, caminho, leitura_path, titulo_prompt, nome_cache,
                estruturado=estruturado,
                retomar_markdown=retomar_markdown,
                modo=modo,
                somente_cache_leituras=somente_cache_leituras,
                somente_cache_sinteses=somente_cache_sinteses,
                retomar_na_rodada=retomar_na_rodada,
                chunk_palavras=chunk_palavras,
                chunk_sobreposicao=chunk_sobreposicao,
                provedor_leitura=provedor_leitura,
                provedor_ficha=provedor_ficha,
                modelo=modelo,
                orcamento_leitura_openai=orcamento_leitura_openai,
                contexto_leitura_ollama=contexto_leitura_ollama,
                orcamento_leitura_ollama=orcamento_leitura_ollama,
                leitura_experimental=(chunk_palavras != CHUNK_MAX_WORDS or
                                      chunk_sobreposicao != CHUNK_OVERLAP or
                                      contexto_leitura_ollama != 8192 or
                                      orcamento_leitura_ollama != ORCAMENTO_LEITURA),
                think_leitura=think_leitura,
                registros=registros,
                deps_fluxo=deps_fluxo,
                ctx_doc=ctx_doc,
            )
            if retorno_leitura is not None:
                return retorno_leitura

            eventos_leitura = _eventos_documento(ctx_doc)
            if any(m.get("aviso") for m in eventos_leitura):
                _registrar_integridade(caminho, pasta_leituras, "requer_revisao", eventos_leitura)
                return {"arquivo": caminho.name, "status": "INCOMPLETO: leitura truncada; retomada disponível pelo cache",
                        "chunks": len(leituras), "estado_integridade": "requer_revisao",
                        "etapas_concluidas": ["leitura"], "etapas_pendentes": ["revisar leitura truncada"],
                        "causa": "limite de geração atingido ou resposta truncada", "indexada": False}

            if modo != "fichar":
                validar_leitura_bruta(leitura_conteudo, caminho, registros_leitura if estruturado else None)

            if not registrar and modo != "fichar":
                _registrar_integridade(caminho, pasta_leituras, "incompleto", eventos_leitura)
                _publicar_sem_indexacao(leitura_path, leitura_conteudo, {})

            if modo == "leitura":
                if registrar:
                    _registrar_integridade(caminho, pasta_leituras, "incompleto", eventos_leitura)
                    _publicar_derivados(
                        doc, leitura_path, leitura_conteudo, saida_path, None, sqlite_busca_path, ctx_doc,
                    )
                _registrar_integridade(caminho, pasta_leituras, "concluido", eventos_leitura)
                return {"arquivo": caminho.name, "status": "ok", "chunks": len(leituras),
                        "estado_integridade": "concluido", "etapas_concluidas": ["leitura"],
                        "etapas_pendentes": [], "indexada": registrar}

            conteudo = _executar_fase_ficha(
                doc, titulo_prompt, leituras, registros_leitura, nome_cache, chunk_words,
                estruturado=estruturado,
                provedor_ficha=provedor_ficha,
                modelo=modelo,
                modelo_consolidacao=modelo_consolidacao,
                orcamentos_openai=orcamentos_openai,
                orcamentos_locais=orcamentos_locais,
                orcamento_ficha_openai=orcamento_ficha_openai,
                think_sintese=think_sintese,
                think_ficha=think_ficha,
                temperatura_ficha_ollama=temperatura_ficha_ollama,
                retomar_markdown=retomar_markdown,
                somente_cache_sinteses=somente_cache_sinteses,
                retomar_na_rodada=retomar_na_rodada,
                registros=registros,
                deps_fluxo=deps_fluxo,
                ctx_doc=ctx_doc,
                limite_contexto_consolidacao=limite_contexto_consolidacao,
                ficha_generativa_legada=ficha_generativa_legada,
            )

            if sintese_imanente and sha256_arquivo(caminho) != doc["sintese_interna"]["fonte_sha256"]:
                raise ValueError("Original alterado durante a síntese imanente.")
            eventos = _eventos_documento(ctx_doc)
            estado = "requer_revisao" if any(m.get("aviso") for m in eventos) else "concluido"
            if estado == "requer_revisao":
                _registrar_integridade(caminho, pasta_leituras, estado, eventos)
                diagnostico_dir = pasta_leituras / ".integridade"
                diagnostico_dir.mkdir(parents=True, exist_ok=True)
                gravar_texto(diagnostico_dir / f"{caminho.stem}.ficha-candidata.md", conteudo)
                if any(m.get("etapa") == "ficha_final" for m in eventos):
                    pendentes = ["revisar ficha"]
                else:
                    pendentes = ["revisar a etapa truncada"]
                return {"arquivo": caminho.name, "status": "INCOMPLETO: saída truncada; revisar antes de publicar",
                        "chunks": len(leituras), "estado_integridade": estado,
                        "etapas_concluidas": ["leitura", "ficha"], "etapas_pendentes": pendentes,
                        "causa": "limite de geração atingido ou resposta truncada", "indexada": False}

            _registrar_integridade(caminho, pasta_leituras, "incompleto", eventos)
            if registrar:
                _publicar_derivados(
                    doc, leitura_path, leitura_conteudo, saida_path, conteudo, sqlite_busca_path, ctx_doc,
                )
            else:
                proveniencia = (_proveniencia_fichar(sqlite_busca_path, caminho, leitura_path, doc["corpo"], leituras)
                                if modo == "fichar" else {})
                _publicar_sem_indexacao(saida_path, conteudo, proveniencia)
            _registrar_integridade(caminho, pasta_leituras, estado, eventos)
            if relacional:
                resultado = _completar_relacoes(caminho, leitura_path, saida_path, sqlite_busca_path,
                                                 provedor_relacional, modelo_relacional, ctx_doc, comparar=comparar)
                return dict(resultado, chunks=len(leituras))
            return {"arquivo": caminho.name, "status": "ok", "chunks": len(leituras),
                    "estado_integridade": estado,
                    "etapas_concluidas": ["leitura", "ficha"], "etapas_pendentes": [],
                    "indexada": registrar}

        except Exception as e:
            return _registrar_diagnostico_falha_documento(caminho, pasta_leituras, e, ctx_doc)

        finally:
            ctx_doc.orcamentos_cache_openai = {}


def _registrar_integridade(caminho: Path, pasta_leituras: Path, estado: str, eventos: list[dict]) -> None:
    """Grava telemetria por documento sem armazenar prompt ou conteúdo de pensamento."""
    diagnostico_dir = pasta_leituras / ".integridade"
    diagnostico_dir.mkdir(parents=True, exist_ok=True)
    diagnostico = {"arquivo": caminho.name, "fonte-caminho": str(caminho.resolve()), "estado_integridade": estado,
                   "registrado_em": datetime.now().isoformat(timespec="seconds"),
                   "metricas_etapas": eventos}
    gravar_texto(diagnostico_dir / f"{caminho.stem}.json",
                 json.dumps(diagnostico, ensure_ascii=False, indent=2))


def main():
    return executar_cli(
        criar_contexto=ContextoExecucao,
        criar_monitor=MonitorRecursos,
        verificar_ollama=verificar_ollama,
        processar_documento=processar_documento,
    )


if __name__ == "__main__":
    raise SystemExit(main())
