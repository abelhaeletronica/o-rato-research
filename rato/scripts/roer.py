#!/usr/bin/env python3
"""
Roer — pipeline de fichamento para Obsidian
===========================================
Uso:
    python rato/scripts/roer.py --modo indexar --pasta "textos roidos" --saida fichas/fichas-finais
    python rato/scripts/roer.py --modo completo --pasta "textos roidos" --saida fichas/fichas-finais --modelo qwen3:8b

Dependências:
    pip install requests pyyaml tqdm

O Ollama precisa estar rodando localmente (ollama serve).
Os chunks originais são indexados em SQLite FTS; embeddings ficam restritos às leituras brutas.
"""

from __future__ import annotations
import argparse
import sys
import json
import os
import re
import time
import math
import hashlib
import sqlite3
import threading
import unicodedata
import subprocess
import platform
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import requests
import yaml
from tqdm import tqdm

from orcamentos_roer import (
    MODELO_OLLAMA_PADRAO, ORCAMENTO_FICHA, ORCAMENTO_LEITURA, ORCAMENTO_SINTESE,
    TEMPERATURA_OLLAMA_PADRAO, MODELO_TERRA, ORCAMENTOS_SINTESE_OLLAMA_JSON,
    ORCAMENTOS_SINTESE_TERRA, ORCAMENTO_FICHA_TERRA,
)
from i18n_rato import adicionar_argumento_idioma, aplicar_idioma_cli, t

from openai_responses import (
    OPENAI_RESPONSES_URL, PRECOS_OPENAI, estimar_custo_texto, extrair_texto_openai,
    parametros_responses, solicitar_resposta,
)

from pdf_texto import verificar_markdown, sha256 as sha256_arquivo

from config_rato import (
    EMBEDDINGS_DIR_PADRAO,
    ENV_FILE_PADRAO,
    OLLAMA_EMBED_LEGACY_URL,
    OLLAMA_EMBED_URL,
    OLLAMA_GENERATE_URL as OLLAMA_URL,
    REPO_ROOT,
    SCRIPT_DIR,
    SQLITE_BUSCA_PADRAO,
    TEXTOS_ENTRADA_PADRAO,
    carregar_env_local,
)
from banco_rato import (
    ESPACO_VETORIAL_SQLITE, chunks_indexados, conectar_sqlite, criar_schema_fts,
    sincronizar_metadados_fts_documento, substituir_chunks_documento,
)
from documentos_rato import (
    anexar_jsonl, bloquear_arquivo, extrair_frontmatter, gravar_texto, renderizar_frontmatter,
)
from inferencia_rato import (
    FalhaGeracao,
    ollama_embeddings,
    ollama_gerar,
    openai_embeddings,
    openai_embeddings_lote,
)
from identidade_operacional import (
    garantir_schema_identidade,
    validar_papel,
    criar_obra,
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
            "chamadas_embedding": 0,
            "tokens_entrada": 0,
            "tokens_entrada_cache": 0,
            "tokens_saida": 0,
            "tokens_embedding": 0,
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
        self._schemas_inicializados: set[Path] = set()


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
            if chave is not None:
                ctx_execucao.respostas_contabilizadas.add(chave)
        alvo = ctx_execucao.uso_openai
        if tipo == "embedding":
            alvo["chamadas_embedding"] += 1
            alvo["tokens_embedding"] += int(uso.get("total_tokens") or uso.get("prompt_tokens") or 0)
        else:
            alvo["chamadas_texto"] += 1
            entrada = int(uso.get("input_tokens") or 0)
            saida = int(uso.get("output_tokens") or 0)
            detalhes = uso.get("input_tokens_details") or {}
            cache = int(detalhes.get("cached_tokens") or 0)
            alvo["tokens_entrada"] += entrada
            alvo["tokens_saida"] += saida
            alvo["tokens_entrada_cache"] += cache
            custo = estimar_custo_texto(modelo, entrada, cache, saida)
            if custo is None:
                ctx_execucao.custo_texto_usd = None
            elif ctx_execucao.custo_texto_usd is not None:
                ctx_execucao.custo_texto_usd += custo


def estimar_custo_openai(
    modelo_embedding: str, *, ctx_execucao: ContextoExecucao | None = None
) -> float | None:
    if ctx_execucao is None:
        return 0.0
    preco_embedding = PRECOS_OPENAI.get(modelo_embedding)
    uso = ctx_execucao.uso_openai
    custo_base = ctx_execucao.custo_texto_usd
    if custo_base is None or (uso["chamadas_embedding"] and not preco_embedding):
        return None
    custo = custo_base
    if uso["chamadas_embedding"]:
        custo += uso["tokens_embedding"] / 1_000_000 * preco_embedding["embedding"]
    return custo

# ─────────────────────────────────────────────
# CONFIGURAÇÕES
# ─────────────────────────────────────────────

OPENAI_EMBEDDINGS_URL = "https://api.openai.com/v1/embeddings"
CHUNK_MAX_WORDS  = 1200          # chunks menores preservam movimentos argumentativos
CHUNK_OVERLAP    = 220           # mais retomada para textos filosóficos e ensaísticos
TIMEOUT_SEGUNDOS = 600           # timeout por chamada ao Ollama
CACHE_DIR        = Path(".cache_indexador")  # evita re-processar chunks já feitos
MODELO_EMBEDDING_PADRAO = "bge-m3"
EMBEDDING_BATCH_SIZE = 6
EMBEDDING_MAX_CHARS = 5000
PASTAS_IGNORADAS_LOTE = {
    ".cache_indexador",
    ".embeddings",
    ".git",
    "__pycache__",
    "fichas",
    "rato",
}
STATUS_INTEGRIDADE_VALIDOS = {
    "bom-para-roer",
    "aceitavel-com-ressalvas",
    "ruim/duvidoso",
    "sem-integridade",
}


def listar_markdowns_para_roer(pasta: Path, recursivo: bool = False) -> list[Path]:
    """Lista Markdown de entrada, ignorando pastas geradas pelo próprio Rato."""
    padrao = "**/*.md" if recursivo else "*.md"
    return [
        caminho
        for caminho in sorted(pasta.glob(padrao))
        if caminho.is_file() and not any(parte in PASTAS_IGNORADAS_LOTE for parte in caminho.parts)
    ]


def status_integridade_markdown(caminho: Path) -> str:
    """Lê integridade-md.status do frontmatter, quando existir."""
    texto = caminho.read_text(encoding="utf-8", errors="replace")
    match = re.match(r"\A---\s*\n(.*?)\n---\s*\n?", texto, flags=re.DOTALL | re.MULTILINE)
    if not match:
        return "sem-integridade"
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        return "sem-integridade"
    if not isinstance(meta, dict):
        return "sem-integridade"
    integridade = meta.get("integridade-md") or {}
    if not isinstance(integridade, dict):
        return "sem-integridade"
    status = str(integridade.get("status") or "sem-integridade")
    return status if status in STATUS_INTEGRIDADE_VALIDOS else "sem-integridade"


def filtrar_por_integridade(arquivos: list[Path], status_desejados: list[str]) -> list[Path]:
    if not status_desejados:
        return arquivos
    desejados = set(status_desejados)
    return [
        caminho
        for caminho in arquivos
        if status_integridade_markdown(caminho) in desejados
    ]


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
        "tamanho":   len(corpo.split()),
        "rato_id":   meta.get("rato_id"),
        "obra_id":   meta.get("obra_id"),
        "documento_id": meta.get("documento_id"),
        "papel":     meta.get("papel", "outro"),
        "deriva_de_documento_id": meta.get("deriva_de_documento_id"),
    }


def identificar_documento_para_prompt(doc: dict) -> str:
    """Monta uma identificação curta para orientar o modelo sem poluir a ficha."""
    meta = doc.get("meta", {})
    titulo = doc.get("titulo") or doc["caminho"].stem
    autor = meta.get("author") or meta.get("authors")
    ano = meta.get("year") or meta.get("ano")
    lingua = meta.get("lingua") or meta.get("língua") or meta.get("language") or meta.get("lang") or meta.get("idioma")

    partes = []
    if autor:
        if isinstance(autor, list):
            autor = "; ".join(str(a) for a in autor)
        partes.append(str(autor))
    if ano:
        partes.append(str(ano))
    if lingua:
        partes.append(f"língua: {lingua}")

    return f"{titulo} — {', '.join(partes)}" if partes else titulo


# ─────────────────────────────────────────────
# 2. CHUNKING
# ─────────────────────────────────────────────

def quebrar_em_chunks(texto: str, max_palavras: int = CHUNK_MAX_WORDS,
                      sobreposicao: int = CHUNK_OVERLAP) -> list[str]:
    """
    Divide o texto em chunks por parágrafo, respeitando o limite de palavras.
    Adiciona sobreposição para manter contexto entre chunks.
    """
    paragrafos = [p.strip() for p in re.split(r"\n{2,}", texto) if p.strip()]
    chunks, atual, palavras_atual = [], [], 0

    for par in paragrafos:
        palavras_par = len(par.split())

        # Parágrafo sozinho já excede o limite — divide por frases
        if palavras_par > max_palavras:
            if atual:
                chunks.append("\n\n".join(atual))
                atual, palavras_atual = [], 0
            frases = re.split(r"(?<=[.!?])\s+", par)
            sub, sub_w = [], 0
            for frase in frases:
                fw = len(frase.split())
                if sub_w + fw > max_palavras and sub:
                    chunks.append(" ".join(sub))
                    sub, sub_w = [], 0
                sub.append(frase)
                sub_w += fw
            if sub:
                chunks.append(" ".join(sub))
            continue

        if palavras_atual + palavras_par > max_palavras and atual:
            chunks.append("\n\n".join(atual))
            # sobreposição: mantém os últimos N palavras no próximo chunk
            overlap_texto = " ".join(" ".join(atual).split()[-sobreposicao:])
            atual = [overlap_texto] if overlap_texto else []
            palavras_atual = len(overlap_texto.split())

        atual.append(par)
        palavras_atual += palavras_par

    if atual:
        chunks.append("\n\n".join(atual))

    return chunks or [texto]  # fallback: documento inteiro


# ─────────────────────────────────────────────
# 3. CACHE (evita re-processar)
# ─────────────────────────────────────────────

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


def cache_ler(chave: str, nome_arquivo: str = "") -> str | None:
    subpasta = CACHE_DIR / nome_arquivo if nome_arquivo else CACHE_DIR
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


def cache_salvar(chave: str, valor: str, nome_arquivo: str = ""):
    subpasta = CACHE_DIR / nome_arquivo if nome_arquivo else CACHE_DIR
    gravar_texto(subpasta / f"{chave}.txt", valor)




# ─────────────────────────────────────────────
# 5. AGENTE OLLAMA
# ─────────────────────────────────────────────

PROMPT_LEITURA_BRUTA = """\
Leia o trecho abaixo com atenção.

Não faça um resumo escolar.
Não tente explicar tudo.
Use apenas o que aparece no trecho.

A tarefa desta etapa é observar o trecho, não fechar a interpretação do texto inteiro.
Procure produzir matéria-prima útil para a consolidação posterior.

Perguntas de orientação:
- O que parece acontecer neste trecho?
- O que parece organizar o argumento local?
- Que ideia, relação ou passagem precisaria permanecer se 90% do trecho fosse apagado?
- O que é difícil, estranho, instável ou potencialmente central?
- Que autores, obras, exemplos ou casos são mobilizados?

Não confunda frequência com centralidade.
Um termo pode aparecer muitas vezes e ainda assim ser secundário.
Um conceito pode aparecer pouco e ainda assim organizar o trecho.

Prefira poucos elementos bem observados a listas longas.
Quando houver dúvida, marque como hipótese ou centralidade instável.
Não copie os enunciados do template na resposta.

Preserve termos técnicos importantes no idioma original quando necessário.
Se o trecho for bibliografia, agradecimentos, ficha catalográfica, lista de links ou notas editoriais, classifique como MATERIAL PARATEXTUAL.

Identificação do texto: "{titulo}".
Este é o trecho {parte_atual} de {total_partes}.

Formato obrigatório:

LEITURA-BRUTA:

MOVIMENTO:
o que parece acontecer ou se reorganizar neste trecho, com [Parte {parte_atual}]

CONCEITOS-ESTRUTURANTES:
poucos conceitos, relações ou problemas sem os quais o argumento local perderia sua forma, com [Parte {parte_atual}]

ZONAS-DENSAS:
passagens, ideias, tensões ou termos difíceis, estranhos, instáveis ou potencialmente centrais, com [Parte {parte_atual}]

REFERÊNCIAS:
autores, obras, exemplos, casos, imagens ou situações mobilizadas no trecho, se houver, com [Parte {parte_atual}]

PALAVRAS-CHAVE:
até 8 termos relevantes separados por vírgula

---
TRECHO:
{chunk}
"""

PROMPT_INTERMEDIARIO = """\
Você está aproximando leituras locais de um mesmo texto chamado "{titulo}".

As unidades abaixo cobrem: {escopo}.

Não tente fechar o sentido do texto inteiro.
Procure apenas o que retorna, o que se conecta e o que parece ganhar peso entre essas partes.

Formato obrigatório:

PARTES-COBERTAS:
liste as partes cobertas, por exemplo: [Parte 1], [Parte 2]

RECORRÊNCIAS:
conceitos, termos ou problemas que retornam entre as partes

RELAÇÕES:
relações conceituais que parecem ligar as partes

PASSAGENS-DENSAS:
frases ou ideias difíceis que parecem importantes

ZONAS-DE-BAIXA-CONFIANÇA:
conceitos ou relações ainda instáveis, mas possivelmente centrais

AUTORES-OBRAS:
preserve todos os autores e obras citados nas leituras anteriores, sem omitir nenhum

PALAVRAS-CHAVE-INTERMEDIARIAS:
termos relevantes separados por vírgula. Exemplo: environment, Umwelt, feedback

---
LEITURAS:
{leituras}
"""

PROMPT_CONSOLIDAR = """\
Você está consolidando rastros de leitura de um texto chamado "{titulo}".

Não use conhecimento externo.
Não transforme hipótese em certeza.
Não tente produzir uma interpretação definitiva.
Não tente tornar o texto mais coerente, sistemático ou conclusivo do que ele parece ser.

A tarefa desta etapa não é decidir o que é mais importante no texto.
A tarefa é reorganizar em prosa os rastros encontrados nas leituras-brutas para que possam ser reencontrados mais tarde.

Imagine alguém retornando a esta ficha daqui a dois anos.
O objetivo não é substituir o texto original.
O objetivo é reavivar algo que possa ter sido esquecido.

Não confunda recorrência com centralidade.
Um termo pode aparecer muitas vezes e ainda assim ser secundário.
Um conceito pode aparecer pouco e ainda assim merecer preservação.

Não ranqueie conceitos.
Não escolha uma tese central.
Não transforme a ficha em resumo escolar.
Não apresente conclusões fechadas.

Quando houver dúvida:
- preserve a dúvida;
- indique a incerteza;
- não feche a interpretação.

Use exatamente os títulos abaixo.
Toda afirmação substantiva deve manter referência [Parte N] quando a parte puder ser identificada.

Formato obrigatório:

**Movimento geral**
Descreva em prosa o percurso do texto.

Acompanhe o movimento das partes sem reduzir o texto a uma tese única.
Procure mostrar o que parece acontecer, que problemas surgem, que deslocamentos ocorrem e que questões ganham ou perdem presença ao longo da leitura.

**Rastros preservados**
Percorra o material de leitura fornecido, com atenção especial às zonas densas ou passagens densas e às palavras-chave.

Não decida quais são os conceitos mais importantes.
Não descarte elementos apenas porque aparecem pouco.
Não transforme as zonas densas em explicações definitivas.

Procure preservar:
- conceitos, relações ou problemas que aparecem no material de leitura fornecido;
- passagens difíceis, estranhas ou instáveis;
- autores, obras, exemplos, casos, imagens ou situações registradas no material de leitura fornecido;
- termos técnicos no idioma original quando forem relevantes;
- tensões que ainda não precisam ser resolvidas;
- elementos que parecem merecer retorno futuro.

Escreva em parágrafos curtos.
Apresente os rastros preservados em blocos de prosa fragmentária, sem usar conectivos de conclusão ou pacificação como "portanto", "dessa forma" ou "com isso".
Cada parágrafo pode reunir rastros próximos, mas sem forçar uma síntese única.
Use referências [Parte N].

**Referências mobilizadas**
Reorganize em prosa os autores, obras, exemplos, casos, imagens ou situações citadas no material de leitura fornecido.
Não omita uma referência registrada no material fornecido apenas porque ela parece lateral.

Não agrupe tudo numa lista genérica.
Quando a função da referência estiver clara, indique como ela participa do trecho.
Quando não estiver clara, preserve apenas o rastro e indique a incerteza.

Use referências [Parte N].

**Perguntas abertas**
Registre perguntas que permanecem após a leitura.

Prefira perguntas geradas pelo próprio texto ou pelas zonas densas.
Não responda às perguntas.

**Riscos de redução**
Indique como o texto poderia ser achatado por uma leitura rápida.

O que provavelmente se perderia nessa redução?
Use referências [Parte N] quando possível.

**Rastros para retomar mais tarde**
Liste poucos elementos que podem merecer retorno futuro.

Podem ser conceitos, autores, passagens, tensões, perguntas ou relações ainda pouco claras.
Não explique excessivamente.
Preserve-os como rastros de investigação.

PALAVRAS-CHAVE-FINAIS:
termos relevantes separados por vírgula. Exemplo: ensaio, reificação, anacronismo, crítica imanente

---
MATERIAL DE LEITURA:
{leitura_bruta}
"""


SECOES_LEITURA_BRUTA = ["MOVIMENTO", "CONCEITOS-ESTRUTURANTES", "ZONAS-DENSAS", "REFERÊNCIAS", "PALAVRAS-CHAVE"]


GRUPO_MAX_PARTES = 3
MAX_UNIDADES_FINAIS = 3
MAX_RODADAS_SINTESE = 6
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


def _registrar_evento_doc(evento: dict, ctx_doc: ContextoDocumento | None = None) -> None:
    if ctx_doc is None:
        return
    ctx_doc.metricas_etapas.append(evento)
    ctx_doc.ultima_etapa = evento
    if ctx_doc.execucao is not None:
        with ctx_doc.execucao.metricas_lock:
            ctx_doc.execucao.metricas_etapas.append(evento)


def _eventos_documento(ctx_doc: ContextoDocumento) -> list[dict]:
    return [m.copy() for m in ctx_doc.metricas_etapas]


def _marcar_aviso_etapa(ctx_doc: ContextoDocumento | None, aviso: str) -> None:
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
                    *, ctx_doc: ContextoDocumento | None = None) -> None:
    uso = resposta.get("usage") or {}
    monitor = ctx_doc.execucao.monitor if (ctx_doc is not None and ctx_doc.execucao is not None) else None
    evento = {
        "arquivo": ctx_doc.arquivo if ctx_doc is not None else None,
        "modelo": modelo, "provedor": provedor, "etapa": etapa,
        "parametros": pedido,
        "quantizacao": resposta.get("quantization") or resposta.get("model_info"),
        "contexto_configurado": (pedido.get("options") or pedido).get("num_ctx"),
        "tokens_entrada": int(uso.get("input_tokens") or resposta.get("prompt_eval_count") or 0),
        "tokens_saida": int(uso.get("output_tokens") or resposta.get("eval_count") or 0),
        "tokens_raciocinio": int((uso.get("output_tokens_details") or {}).get("reasoning_tokens") or 0),
        "tokens_cache_entrada": int((uso.get("input_tokens_details") or {}).get("cached_tokens") or 0),
        "motivo_fim": resposta.get("done_reason") or resposta.get("status"),
        "caracteres_resposta": len(resposta_visivel),
        "caracteres_raciocinio": len(resposta.get("thinking") or ""),
        "duracao_s": round(time.perf_counter() - inicio, 4),
        "tempo_carregamento_s": round((resposta.get("load_duration") or 0) / 1e9, 4),
        "tempo_prompt_s": round((resposta.get("prompt_eval_duration") or 0) / 1e9, 4),
        "tempo_geracao_s": round((resposta.get("eval_duration") or 0) / 1e9, 4),
        "tokens_por_segundo": round(
            int(uso.get("output_tokens") or resposta.get("eval_count") or 0)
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


def chamar_ollama(
    prompt: str, modelo: str, tentativas: int = 3, num_predict: int = ORCAMENTO_LEITURA,
    num_ctx: int = 8192, temperature: float = 0.2, etapa: str = "texto",
    think: bool | None = None, *, ctx_doc: ContextoDocumento | None = None,
) -> str:
    options = {"temperature": temperature, "num_predict": num_predict, "num_ctx": num_ctx}
    parametros_registro = dict(options)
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
            dados = ollama_gerar(
                prompt,
                modelo,
                options=options,
                think=think,
                timeout=TIMEOUT_SEGUNDOS,
                url=OLLAMA_URL,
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
                    arquivo = Path(_arquivo_doc(ctx_doc) or "").stem
                    assinatura = assinatura_chamada(
                        "ollama", modelo, etapa, num_predict=num_predict, temperature=temperature,
                        num_ctx=num_ctx, think=think,
                    )
                    chave = hash_chunk("", f"ollama:{modelo}", prompt, assinatura)
                    preservar_resposta_diagnostica(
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
    prompt: str, modelo: str, tentativas: int = 1, num_predict: int = ORCAMENTO_LEITURA,
    temperature: float = 0.2, etapa: str = "texto", *, ctx_doc: ContextoDocumento | None = None,
) -> str:
    payload = {**parametros_responses(modelo, num_predict, temperature), "input": prompt}
    inicio = time.perf_counter()
    ctx_exec = ctx_doc.execucao if ctx_doc is not None else None
    try:
        dados = solicitar_resposta(payload, TIMEOUT_SEGUNDOS)
        registrar_uso_openai(dados, "texto", modelo, ctx_execucao=ctx_exec)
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
            destino = preservar_resposta_diagnostica(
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
                              "tokens_entrada": (locals().get("dados", {}).get("usage") or {}).get("input_tokens"),
                              "tokens_saida": (locals().get("dados", {}).get("usage") or {}).get("output_tokens"),
                              "tokens_raciocinio": ((locals().get("dados", {}).get("usage") or {}).get("output_tokens_details") or {}).get("reasoning_tokens"),
                              "caracteres_resposta": len(extrair_texto_openai(locals().get("dados", {}))),
                              "motivo_fim": locals().get("dados", {}).get("status")})
        raise
    except (requests.RequestException, ValueError) as erro:
        raise FalhaGeracao(f"OpenAI falhou. Nova chamada não será iniciada automaticamente: {erro}",
                           {"modelo": modelo, "provedor": "openai", "etapa": etapa}) from erro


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
) -> str:
    if provedor == "openai":
        return chamar_openai(prompt, modelo, num_predict=num_predict, temperature=temperature, etapa=etapa, ctx_doc=ctx_doc)
    return chamar_ollama(prompt, modelo, num_predict=num_predict, temperature=temperature, etapa=etapa, think=think, ctx_doc=ctx_doc)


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


def assinatura_chamada(provedor: str, modelo: str, etapa: str, *,
                       num_predict: int, temperature: float,
                       num_ctx: int | None = None, think: bool | None = None) -> dict:
    """Gera a identidade de cache com os mesmos argumentos do adaptador de modelo."""
    return assinatura_inferencia(provedor, modelo, etapa, num_predict, temperature, num_ctx, think=think)


def chamar_ollama_embeddings(textos: list[str], modelo: str) -> list[list[float]]:
    """Gera embeddings em sublotes para evitar estouro no Ollama."""
    return ollama_embeddings(
        textos,
        modelo,
        batch_size=EMBEDDING_BATCH_SIZE,
        timeout=TIMEOUT_SEGUNDOS,
        url=OLLAMA_EMBED_URL,
        url_legado=OLLAMA_EMBED_LEGACY_URL,
        post_fn=requests.post,
        sleep_fn=time.sleep,
    )


def chamar_openai_embeddings(
    textos: list[str], modelo: str, tentativas: int = 3, *, ctx_execucao: ContextoExecucao | None = None
) -> list[list[float]]:
    """Divide pedidos por orçamento conservador de bytes UTF-8 (tokens <= bytes)."""
    def _enviar_lote(sub: list[str], m: str, t: int) -> list[list[float]]:
        if ctx_execucao is not None:
            return chamar_openai_embeddings_lote(sub, m, t, ctx_execucao=ctx_execucao)
        return chamar_openai_embeddings_lote(sub, m, t)

    return openai_embeddings(
        textos,
        modelo,
        tentativas=tentativas,
        lote_fn=_enviar_lote,
    )


def chamar_openai_embeddings_lote(
    textos: list[str], modelo: str, tentativas: int = 3, *, ctx_execucao: ContextoExecucao | None = None
) -> list[list[float]]:
    """Envia um sublote e preserva o diagnóstico de erros HTTP permanentes."""
    ctx_exec = ctx_execucao or ContextoExecucao()

    def _registrar(corpo_resposta: dict, embeddings: list[list[float]]) -> None:
        registrar_uso_openai(corpo_resposta, "embedding", modelo, ctx_execucao=ctx_exec)
        if embeddings:
            ctx_exec.uso_openai["dimensoes_embedding"] = len(embeddings[0])

    return openai_embeddings_lote(
        textos,
        modelo,
        tentativas=tentativas,
        timeout=TIMEOUT_SEGUNDOS,
        url=OPENAI_EMBEDDINGS_URL,
        ao_registrar=_registrar,
        post_fn=requests.post,
        sleep_fn=time.sleep,
    )


def chamar_embeddings(
    textos: list[str], provedor: str, modelo: str, *, ctx_execucao: ContextoExecucao | None = None
) -> list[list[float]]:
    if provedor == "openai":
        return chamar_openai_embeddings(textos, modelo, ctx_execucao=ctx_execucao)
    return chamar_ollama_embeddings(textos, modelo)


def preparar_texto_embedding(texto: str, limite: int = EMBEDDING_MAX_CHARS) -> str:
    """Limita textos longos para caber no contexto do modelo de embedding."""
    texto = texto.strip()
    if len(texto) <= limite:
        return texto
    inicio = int(limite * 0.7)
    fim = limite - inicio
    return texto[:inicio].rstrip() + "\n[...]\n" + texto[-fim:].lstrip()


def conectar_sqlite_busca(db_path: Path) -> sqlite3.Connection:
    """Abre o banco de busca textual e garante o schema FTS."""
    conn = conectar_sqlite(db_path, criar_diretorio=True)
    criar_schema_sqlite_busca(conn)
    return conn


def criar_schema_sqlite_busca(conn: sqlite3.Connection) -> None:
    """Schema compatível com o farejar.py para busca textual em chunks."""
    criar_schema_fts(conn, incluir_aprendizados=False)


def hash_texto_sqlite(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def indexar_chunks_sqlite(doc: dict, chunks: list[str], db_path: Path) -> Path:
    """Indexa os chunks originais em SQLite FTS, sem gerar embeddings."""
    conn = conectar_sqlite_busca(db_path)
    caminho = str(doc["caminho"])
    corpo = doc.get("corpo", "")
    doc_hash = hash_texto_sqlite(corpo)
    agora = datetime.now().isoformat(timespec="seconds")
    meta = dict(doc.get("meta", {}))
    meta.pop(ESPACO_VETORIAL_SQLITE, None)
    preservar_vetores = False

    try:
        conn.execute("BEGIN IMMEDIATE")
        existente = conn.execute(
            "SELECT id, hash, meta_json FROM documentos WHERE caminho = ?",
            (caminho,),
        ).fetchone()

        if existente:
            documento_id = existente["id"]
            anteriores = chunks_indexados(conn, documento_id)
            preservar_vetores = any(linha["embedding_json"] is not None for linha in anteriores)
            if preservar_vetores:
                identidade_anterior = [(linha["parte"], linha["texto"], linha["hash"]) for linha in anteriores]
                identidade_nova = [(parte, texto, hash_texto_sqlite(texto))
                                   for parte, texto in enumerate(chunks, 1)]
                if identidade_anterior != identidade_nova:
                    raise RuntimeError("Conflito de granularidade: o índice SQLite contém embeddings; "
                                       "os chunks e vetores existentes foram preservados.")
                espaco = json.loads(existente["meta_json"]).get(ESPACO_VETORIAL_SQLITE)
                if espaco is not None:
                    meta[ESPACO_VETORIAL_SQLITE] = espaco
            conn.execute(
                """
                UPDATE documentos
                   SET titulo = ?, tipo = ?, hash = ?, palavras = ?, meta_json = ?, atualizado_em = ?,
                       obra_id = COALESCE(?, obra_id), papel = COALESCE(?, papel),
                       deriva_de_documento_id = COALESCE(?, deriva_de_documento_id),
                       identidade_status = COALESCE(?, identidade_status)
                 WHERE id = ?
                """,
                (
                    doc["titulo"],
                    "referencia",
                    doc_hash,
                    len(corpo.split()),
                    json.dumps(meta, ensure_ascii=False),
                    agora,
                    doc.get("obra_id"),
                    validar_papel(doc["papel"]) if doc.get("papel") else None,
                    doc.get("deriva_de_documento_id"),
                    "confirmada" if doc.get("obra_id") is not None else None,
                    documento_id,
                ),
            )
        else:
            conn.commit()
            obra_id = doc.get("obra_id")
            rato_id = doc.get("rato_id")
            papel = doc.get("papel")
            if obra_id is None:
                obra_id, rato_id = criar_obra(conn)
                papel = "fonte_textual"
                identidade_status = "confirmada"
            else:
                papel = validar_papel(papel)
                identidade_status = "confirmada"
            cur = conn.execute(
                """
                INSERT INTO documentos (
                    caminho, titulo, tipo, hash, palavras, meta_json, atualizado_em,
                    obra_id, papel, deriva_de_documento_id, identidade_status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    caminho,
                    doc["titulo"],
                    "referencia",
                    doc_hash,
                    len(corpo.split()),
                    json.dumps(meta, ensure_ascii=False),
                    agora,
                    obra_id,
                    papel or "outro",
                    doc.get("deriva_de_documento_id"),
                    identidade_status,
                ),
            )
            documento_id = cur.lastrowid

        if existente:
            identidade = conn.execute(
                "SELECT obra_id, papel FROM documentos WHERE id = ?", (documento_id,)
            ).fetchone()
            if identidade and identidade["obra_id"] is not None:
                doc["obra_id"] = identidade["obra_id"]
                doc["papel"] = identidade["papel"]

        # A fonte nova é a única criação automática nesta etapa. Documentos
        # já existentes sem identidade permanecem legados e não são migrados.
        if not existente and doc.get("obra_id") is None:
            doc["obra_id"] = obra_id
            doc["rato_id"] = rato_id
            doc["papel"] = "fonte_textual"
        doc["documento_id"] = documento_id
        if doc.get("obra_id") is not None and not doc.get("rato_id"):
            row = conn.execute("SELECT rato_id FROM obras WHERE id = ?", (doc["obra_id"],)).fetchone()
            if row:
                doc["rato_id"] = row["rato_id"]

        if preservar_vetores:
            sincronizar_metadados_fts_documento(
                conn, documento_id=documento_id, titulo=doc["titulo"], tipo="referencia",
            )
        else:
            substituir_chunks_documento(
                conn,
                documento_id=documento_id,
                caminho=caminho,
                titulo=doc["titulo"],
                tipo="referencia",
                chunks=chunks,
                hash_fn=hash_texto_sqlite,
            )

        conn.commit()
    finally:
        conn.close()

    return db_path


def gerar_embeddings_documento(
    doc: dict,
    leituras: list[str],
    pasta_embeddings: Path,
    modelo_embedding: str,
    provedor_embedding: str = "ollama",
    *,
    ctx_doc: ContextoDocumento | None = None,
) -> Path:
    """Gera embeddings em lote apenas para leituras brutas."""
    from embeddings_store import bloquear_jsonl, identidade, validar_vetor

    pasta_embeddings.mkdir(parents=True, exist_ok=True)
    saida = pasta_embeddings / f"{doc['caminho'].stem}.jsonl"
    if not leituras:
        raise ValueError("Nenhuma leitura para gerar embeddings")

    registros_sem_embedding = []
    textos = []
    data = datetime.now().strftime("%Y-%m-%d")
    for i, leitura in enumerate(leituras, start=1):
        texto_embedding = preparar_texto_embedding(leitura)
        registros_sem_embedding.append({
            "caminho": str(doc["caminho"]),
            "titulo": doc["titulo"],
            "parte": i,
            "tipo": "leitura-bruta",
            "provedor_embedding": provedor_embedding,
            "modelo_embedding": modelo_embedding,
            "data_indexacao": data,
            "texto": texto_embedding,
            "texto_hash": hashlib.md5(leitura.encode()).hexdigest(),
            "texto_embedding_hash": hashlib.md5(texto_embedding.encode()).hexdigest(),
            "texto_embedding_chars": len(texto_embedding),
            "texto_truncado_para_embedding": len(texto_embedding) < len(leitura.strip()),
            "palavras": len(leitura.split()),
        })
        registros_sem_embedding[-1]["papel"] = "leitura"
        for campo in ("rato_id", "obra_id", "documento_id", "deriva_de_documento_id"):
            if doc.get(campo) is not None:
                registros_sem_embedding[-1][campo] = doc[campo]
        textos.append(texto_embedding)

    ctx_exec = ctx_doc.execucao if ctx_doc is not None else None
    with bloquear_jsonl(saida):
        dimensoes = None
        if saida.exists():
            with saida.open(encoding="utf-8") as existente:
                for linha in existente:
                    if not linha.strip():
                        continue
                    anterior = json.loads(linha)
                    if anterior.get("embeddings_adicionais"):
                        raise RuntimeError("JSONL possui embeddings adicionais; regeneracao recusada para nao apaga-los. Use --backfill-jsonl.")
                    origem = anterior.get("provedor_embedding")
                    modelo = anterior.get("modelo_embedding")
                    if origem is None and modelo == "bge-m3":
                        origem = "ollama"
                    if (origem, modelo) != (provedor_embedding, modelo_embedding):
                        raise ValueError("JSONL pertence a outro espaço vetorial")
                    caminho_anterior = anterior.get("caminho") or anterior.get("arquivo")
                    if not caminho_anterior or Path(caminho_anterior).resolve() != doc["caminho"].resolve():
                        raise ValueError("JSONL pertence a outra fonte ou não identifica a origem")
                    vetor = anterior.get("embedding")
                    if dimensoes is None and isinstance(vetor, list) and vetor:
                        dimensoes = len(vetor)
                    if dimensoes is not None and isinstance(vetor, list) and vetor and len(vetor) != dimensoes:
                        raise ValueError("JSONL existente possui dimensões incompatíveis")

        parametros = {"ctx_execucao": ctx_exec} if ctx_exec is not None else {}
        embeddings = chamar_embeddings(textos, provedor_embedding, modelo_embedding, **parametros)
        if not isinstance(embeddings, list) or len(embeddings) != len(registros_sem_embedding):
            raise ValueError("Quantidade de embeddings divergente")
        if dimensoes is None:
            dimensoes = len(embeddings[0]) if isinstance(embeddings[0], list) else 0
        linhas = []
        for registro, embedding in zip(registros_sem_embedding, embeddings, strict=True):
            validar_vetor(embedding, dimensoes)
            registro["chunk_id"], registro["texto_sha256"] = identidade(registro)
            registro["embedding"] = embedding
            linhas.append(json.dumps(registro, ensure_ascii=False, allow_nan=False) + "\n")
        gravar_texto(saida, "".join(linhas))

    return saida


def ler_cache_valido(chave: str, nome_arquivo: str, tipo: str,
                     assinatura: dict) -> dict | None:
    conteudo = cache_ler(chave, nome_arquivo)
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
    if not isinstance(dados.get("resumo"), str) or not dados["resumo"].strip():
        return None
    if tipo == "leitura" and "palavras_chave" not in dados:
        dados["palavras_chave"] = []
    if tipo == "leitura" and not isinstance(dados.get("palavras_chave"), list):
        return None
    return dados


def levantar_orcamentos_cache(nome_arquivo: str) -> dict:
    orcamentos = {}
    for arquivo in (CACHE_DIR / nome_arquivo).glob("*.txt"):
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


def candidatos_cache(texto: str, prompt: str, assinatura: dict, *, ctx_doc: ContextoDocumento | None = None):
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


def salvar_cache_valido(chave: str, dados: dict, nome_arquivo: str,
                        assinatura: dict) -> None:
    texto = dados.get("resumo")
    if not isinstance(texto, str) or not texto.strip():
        raise FalhaGeracao("Resultado vazio não pode ser guardado no cache")
    envelope = {"status": "ok", "cache_schema": 2,
                "assinatura_inferencia": assinatura, **dados}
    cache_salvar(chave, json.dumps(envelope, ensure_ascii=False), nome_arquivo)


def validar_entrada_unidades(unidades: list[tuple[str, str]]) -> None:
    if not unidades:
        raise FalhaGeracao("Síntese sem unidades de origem")
    vazias = [rotulo for rotulo, texto in unidades if not isinstance(texto, str) or not texto.strip()]
    if vazias:
        raise FalhaGeracao(f"Síntese bloqueada: unidades vazias ({', '.join(vazias)})")


def etapa_atual_tem_aviso(*, ctx_doc: ContextoDocumento | None = None) -> bool:
    evento = ctx_doc.ultima_etapa if ctx_doc is not None else {}
    return bool(evento.get("aviso"))


def preservar_resposta_diagnostica(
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
    ctx_doc: ContextoDocumento | None = None,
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
    subpasta = CACHE_DIR / nome_arquivo / ".diagnosticos"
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


def registrar_progresso_leitura(
    parte: int, total: int, cache: bool = False, *, ctx_doc: ContextoDocumento | None = None
) -> None:
    if ctx_doc is None:
        ctx_doc = ContextoDocumento()
    ctx_doc.leituras_concluidas.add(parte)
    lidas = ctx_doc.leituras_concluidas
    origem = "cache válido" if cache else "gerada e validada"
    print(f"    ✓ leitura {parte}/{total}: {origem} ({len(lidas)}/{total} concluídas)")


def imprimir_resultado_documento(resultado: dict) -> None:
    arquivo = resultado.get("arquivo", "documento")
    estado = resultado.get("estado_integridade")
    status = resultado.get("status", "")
    etapas = resultado.get("etapas_concluidas", [])
    pendentes = resultado.get("etapas_pendentes", [])
    indexada = "sim" if resultado.get("indexada") else "não"
    print(f"\n  Integridade: {estado or ('pulado' if status_pulado(status) else 'incompleto')}")
    print(f"  Etapas concluídas: {', '.join(etapas) if etapas else 'nenhuma'}")
    print(f"  Etapas pendentes: {', '.join(pendentes) if pendentes else 'nenhuma'}")
    if resultado.get("causa"):
        print(f"  Motivo: {resultado['causa']}")
    print(f"  Ficha indexada: {indexada}")
    if estado in {"incompleto", "requer_revisao"}:
        print("  Retomada: repita o mesmo comando; etapas válidas do cache serão reaproveitadas.")
    elif status_pulado(status):
        print(f"  Motivo: {resultado.get('causa', status)}")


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
    think: bool | None = None,
    *,
    ctx_doc: ContextoDocumento | None = None,
) -> tuple[str, list[str]]:
    ctx_doc = ctx_doc or ContextoDocumento(arquivo=nome_arquivo or None, execucao=ContextoExecucao())
    anunciar_etapa("leitura parcial", f"parte {parte_atual}/{total_partes}")
    anunciar_etapa("leitura", f"parte {parte_atual}/{total_partes}")
    prompt = PROMPT_LEITURA_BRUTA.format(titulo=titulo, parte_atual=parte_atual,
                                         total_partes=total_partes, chunk=chunk)
    limite = orcamento_openai if provedor_leitura == "openai" else ORCAMENTO_LEITURA
    parametros = {"num_predict": limite, "temperature": 0.2}
    if provedor_leitura != "openai":
        parametros["num_ctx"] = 8192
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
        resposta = chamar_modelo_leitura(prompt, provedor_leitura, modelo, num_predict=limite, etapa="leitura", think=think, ctx_doc=ctx_doc)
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
    *,
    ctx_doc: ContextoDocumento | None = None,
) -> str:
    """Consolida poucas unidades adjacentes numa síntese intermediária."""
    ctx_doc = ctx_doc or ContextoDocumento(arquivo=nome_arquivo or None, execucao=ContextoExecucao())
    anunciar_etapa("síntese intermediária", f"rodada {rodada}, grupo {grupo_num}")
    validar_entrada_unidades(unidades)
    escopo = f"{unidades[0][0]} a {unidades[-1][0]}"
    texto = "\n\n---\n\n".join(
        [f"{rotulo}\n{conteudo}" for rotulo, conteudo in unidades]
    )
    prompt = PROMPT_INTERMEDIARIO.format(
        titulo=titulo,
        escopo=escopo,
        leituras=texto,
    )
    rodada_historica = provedor == "openai" and rodada < retomar_na_rodada
    limite = ORCAMENTO_SINTESE
    if provedor == "openai" and not rodada_historica:
        limite = orcamentos_openai[min(rodada, len(orcamentos_openai)) - 1]
    configuracao = assinatura_chamada(provedor, modelo, "sintese_intermediaria",
                                      num_predict=limite, temperature=0.2,
                                      num_ctx=16384 if provedor != "openai" else None, think=think)
    chave = hash_chunk(f"rodada-{rodada}-grupo-{grupo_num}\n{texto}",
                       f"{provedor}:{modelo}", prompt, configuracao)
    for chave_cache, assinatura_cache in candidatos_cache(f"rodada-{rodada}-grupo-{grupo_num}\n{texto}", prompt, configuracao, ctx_doc=ctx_doc):
        cached = ler_cache_valido(chave_cache, nome_arquivo, "sintese", assinatura_cache)
        if not cached:
            continue
        try:
            validar_sintese_intermediaria(cached["resumo"], unidades)
            verificar_cobertura_sintese(unidades, cached["resumo"])
            registrar_cache("sintese_intermediaria", f"{provedor}:{modelo}", len(cached["resumo"]), assinatura_cache, ctx_doc=ctx_doc)
            print(f"    ✓ síntese rodada {rodada} grupo {grupo_num}: contrato validado no cache")
            return cached["resumo"]
        except FalhaGeracao as erro:
            preservar_resposta_diagnostica(
                chave_cache, cached["resumo"], nome_arquivo, tipo="rejeitada",
                etapa="sintese_intermediaria_cache", causa=str(erro), ctx_doc=ctx_doc,
            )

    if rodada_historica or somente_cache_sinteses:
        raise FalhaGeracao(f"Retomada interrompida: síntese rodada {rodada}, grupo {grupo_num} sem cache válido de {limite} tokens")
    try:
        resposta = chamar_modelo_ficha(
        prompt,
        provedor,
        modelo,
        num_predict=limite,
        num_ctx=16384,
        temperature=0.2,
        etapa="sintese_intermediaria",
        think=think,
        ctx_doc=ctx_doc,
        )
    except FalhaGeracao as erro:
        msg = f"síntese rodada {rodada} grupo {grupo_num}: {descrever_falha_geracao(erro)}"
        _definir_erro_doc(ctx_doc, msg)
        print(f"    ✗ síntese intermediária: {msg}")
        raise
    if etapa_atual_tem_aviso(ctx_doc=ctx_doc):
        preservar_resposta_diagnostica(chave, resposta, nome_arquivo, ctx_doc=ctx_doc)
        erro = FalhaGeracao("Síntese intermediária truncada; resultado não armazenado como válido")
        msg = f"síntese rodada {rodada} grupo {grupo_num}: {descrever_falha_geracao(erro)}"
        _definir_erro_doc(ctx_doc, msg)
        print(f"    ✗ síntese intermediária: {msg}")
        raise erro
    try:
        validar_sintese_intermediaria(resposta, unidades)
        verificar_cobertura_sintese(unidades, resposta)
    except FalhaGeracao as erro:
        preservar_resposta_diagnostica(
            chave, resposta, nome_arquivo, tipo="rejeitada", etapa="sintese_intermediaria",
            causa=str(erro), ctx_doc=ctx_doc,
        )
        msg = f"síntese rodada {rodada} grupo {grupo_num}: {descrever_falha_geracao(erro)}"
        _definir_erro_doc(ctx_doc, msg)
        print(f"    ✗ síntese intermediária: {msg}")
        raise
    salvar_cache_valido(chave, {"resumo": resposta}, nome_arquivo, configuracao)
    registrar_etapa_validada("sintese_intermediaria", ctx_doc=ctx_doc)
    print(f"    ✓ síntese rodada {rodada} grupo {grupo_num}: contrato mínimo cumprido")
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
    *,
    ctx_doc: ContextoDocumento | None = None,
) -> str:
    """Reduz leituras em rodadas pequenas antes da ficha final."""
    unidades = [(f"[Parte {i + 1}]", leitura) for i, leitura in enumerate(leituras)]
    validar_entrada_unidades(unidades)
    rodada = 1

    while len(unidades) > MAX_UNIDADES_FINAIS and rodada <= MAX_RODADAS_SINTESE:
        novas_unidades = []
        total_grupos = -(-len(unidades) // GRUPO_MAX_PARTES)
        for i in range(0, len(unidades), GRUPO_MAX_PARTES):
            grupo = unidades[i:i + GRUPO_MAX_PARTES]
            grupo_num = i // GRUPO_MAX_PARTES + 1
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
                ctx_doc=ctx_doc,
            )
            if "PARTES-COBERTAS:" not in resumo_grupo:
                resumo_grupo = (
                    f"PARTES-COBERTAS:\n{formatar_partes_cobertas(partes_cobertas)}\n\n"
                    + resumo_grupo
                )
            verificar_cobertura_sintese(grupo, resumo_grupo)
            rotulo = (
                f"[Síntese R{rodada}G{grupo_num} - "
                f"{formatar_partes_cobertas(partes_cobertas)}]"
            )
            novas_unidades.append((rotulo, resumo_grupo))
            print(f"    -> Rodada {rodada}: grupo {grupo_num}/{total_grupos} consolidado")
        unidades = novas_unidades
        rodada += 1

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


def separar_ficha_e_palavras_chave(resposta: str) -> tuple[str, str | None]:
    partes = re.split(r"PALAVRAS-CHAVE-FINAIS\s*:", resposta, maxsplit=1, flags=re.IGNORECASE)
    ficha = partes[0].replace("FICHA:", "").strip()
    palavras_chave = partes[1].strip() if len(partes) > 1 else None
    return limpar_ficha(ficha), palavras_chave

def consolidar_resumos(
    titulo: str,
    leituras: list[str],
    modelo: str,
    nome_arquivo: str = "",
    modelo_embedding: str = "",
    provedor_ficha: str = "ollama",
    orcamentos_openai: tuple[int, ...] = (ORCAMENTO_SINTESE,),
    retomar_na_rodada: int = 1,
    somente_cache_sinteses: bool = False,
    orcamento_ficha_openai: int = ORCAMENTO_FICHA,
    think_sintese: bool | None = None,
    think_ficha: bool | None = None,
    temperatura_ficha_ollama: float = 0.5,
    *,
    ctx_doc: ContextoDocumento | None = None,
) -> tuple[str, list[str]]:
    """Consolida leituras-brutas diretamente numa ficha de rastros para releitura."""
    ctx_doc = ctx_doc or ContextoDocumento(arquivo=nome_arquivo or None, execucao=ContextoExecucao())
    anunciar_etapa("consolidação da ficha", "validando seções obrigatórias")
    validar_entrada_unidades([(f"[Parte {i + 1}]", leitura) for i, leitura in enumerate(leituras)])
    if len(leituras) > MAX_UNIDADES_FINAIS:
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
            ctx_doc=ctx_doc,
        )
    else:
        texto_leitura_bruta = "\n\n---\n\n".join(
            [f"[Parte {i + 1}]\n{r}" for i, r in enumerate(leituras)]
        )

    # Pipeline mínimo: para textos pré-curados, a ficha final nasce diretamente
    # das leituras-brutas. As camadas de redução intermediária, estrutura,
    # ressonância e vizinhança semântica ficam preservadas no arquivo,
    # mas não são chamadas aqui.
    estrutura_texto = ""
    ressonancias = ""
    vizinhancas_semanticas = ""
    prompt = PROMPT_CONSOLIDAR.format(
        titulo=titulo,
        leitura_bruta=texto_leitura_bruta,
    )
    limite = orcamento_ficha_openai if provedor_ficha == "openai" else ORCAMENTO_FICHA
    temperatura = temperatura_ficha_ollama if provedor_ficha == "ollama" else 0.5
    tentativas = [("ficha_final", prompt)]
    if provedor_ficha != "openai":
        titulos_obrigatorios = ", ".join(FICHA_TITULOS_OBRIGATORIOS)
        prompt_retry = (
            "A resposta anterior não seguiu o molde. Refaça do zero.\n"
            f"Comece obrigatoriamente com {FICHA_TITULOS_OBRIGATORIOS[0]} e use todos os títulos pedidos: {titulos_obrigatorios}.\n"
            "Não escreva Resumo, Análise, Conclusão, Parte 1, Parte 2 ou títulos com ###.\n\n"
            "Para este texto longo, cite explicitamente partes do início, do meio e do fim.\n"
            "Não concentre a ficha em apenas uma ou duas partes.\n\n"
            + prompt
        )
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
            ficha, palavras_chave = separar_ficha_e_palavras_chave(texto)
            if ficha_valida(ficha, total_partes=len(leituras), palavras_chave=palavras_chave):
                registrar_cache("ficha_final", f"{provedor_ficha}:{modelo}", len(texto), assinatura_cache, ctx_doc=ctx_doc)
                return ficha, [termo.strip() for termo in (palavras_chave or "").split(",") if termo.strip()]

    resposta = chamar_modelo_ficha(
        prompt,
        provedor_ficha,
        modelo,
        num_predict=limite,
        num_ctx=16384,
        temperature=temperatura,
        etapa="ficha_final",
        think=think_ficha,
        ctx_doc=ctx_doc,
    )
    ficha, palavras_chave = separar_ficha_e_palavras_chave(resposta)
    chave_diagnostico = hashlib.sha256(
        f"{provedor_ficha}\0{modelo}\0{prompt}".encode("utf-8")
    ).hexdigest()
    etapa_resposta = "ficha_final"

    if not ficha_valida(ficha, total_partes=len(leituras), palavras_chave=palavras_chave) and provedor_ficha == "openai":
        causa = diagnosticar_ficha_invalida(ficha, palavras_chave, len(leituras))
        preservar_resposta_diagnostica(
            chave_diagnostico, resposta, nome_arquivo, tipo="rejeitada",
            etapa=etapa_resposta, causa=causa, ctx_doc=ctx_doc,
        )
        _definir_erro_doc(ctx_doc, f"ficha final: {causa}")
        print(f"    ✗ ficha final: contrato mínimo não cumprido ({causa})")
        raise FalhaGeracao("Ficha final inválida; nova chamada paga não iniciada automaticamente",
                           {"etapa": "ficha_final", "estado_integridade": "incompleto"})
    if not ficha_valida(ficha, total_partes=len(leituras), palavras_chave=palavras_chave):
        print("    ! ficha final: contrato mínimo não cumprido; nova tentativa local")
        try:
            resposta = chamar_modelo_ficha(
                prompt_retry,
                provedor_ficha,
                modelo,
                num_predict=ORCAMENTO_FICHA,
                num_ctx=16384,
                temperature=temperatura,
                etapa="ficha_final_retentativa",
                think=think_ficha,
                ctx_doc=ctx_doc,
            )
            etapa_resposta = "ficha_final_retentativa"
        except FalhaGeracao as erro:
            msg = f"nova tentativa da ficha final: {descrever_falha_geracao(erro)}"
            _definir_erro_doc(ctx_doc, msg)
            print(f"    ✗ {msg}")
            raise
        ficha, palavras_chave = separar_ficha_e_palavras_chave(resposta)

    if not ficha_valida(ficha, total_partes=len(leituras), palavras_chave=palavras_chave):
        causa = diagnosticar_ficha_invalida(ficha, palavras_chave, len(leituras))
        preservar_resposta_diagnostica(
            chave_diagnostico, resposta, nome_arquivo, tipo="rejeitada",
            etapa=etapa_resposta, causa=causa, ctx_doc=ctx_doc,
        )
        erro = FalhaGeracao("Ficha final não passou na validação estrutural")
        _definir_erro_doc(ctx_doc, "ficha final: " + causa)
        print(f"    ✗ ficha final: {ctx_doc.erro_integridade}")
        raise erro
    if not etapa_atual_tem_aviso(ctx_doc=ctx_doc):
        chave, assinatura = chaves[etapa_resposta]
        salvar_cache_valido(chave, {
            "resumo": resposta,
            "resposta_sha256": hashlib.sha256(resposta.encode("utf-8")).hexdigest(),
        }, nome_arquivo, assinatura)
    registrar_etapa_validada(etapa_resposta, ctx_doc=ctx_doc)
    print("    ✓ ficha final: contrato mínimo cumprido")
    return ficha, [termo.strip() for termo in (palavras_chave or "").split(",") if termo.strip()]

def limpar_palavra_chave(palavra: str, *, preservar_pontuacao: bool = False) -> str:
    """Remove marcas de parte e pontuação solta de palavras-chave."""
    palavra = re.sub(r"\[Parte\s+\d+\]", "", palavra, flags=re.IGNORECASE)
    palavra = palavra.strip().strip("-*`'\". <>")
    lixo_prompt = [
        "até 8 termos",
        "até 12 termos",
        "termos específicos separados",
        "sem numeração",
        "exemplo de formato",
        "termos relevantes separados por vírgula",
    ]
    if any(lixo in palavra.lower() for lixo in lixo_prompt):
        return ""
    palavra = re.sub(r"\s+", " ", palavra)
    palavra = re.split(
        r"\n|Resumo de cada parte|Evidências|Inferências|Palavras-chave",
        palavra,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip()
    lixo_modelo = (
        "note", "nota:", "marquei", "não foi possível", "nao foi possivel",
        "parece ambígu", "parece ambigu", "quando parecer", "observação", "observacao",
    )
    if any(fragmento in palavra.lower() for fragmento in lixo_modelo):
        return ""
    if len(palavra) > 60 or len(palavra.split()) > 6:
        return ""
    if not preservar_pontuacao and re.search(r"[.!?;:]", palavra):
        return ""
    return palavra


def limpar_ficha(ficha: str) -> str:
    """Remove sobras comuns de saída conversacional do modelo."""
    ficha = re.sub(r"\(Parte\s+(\d+)\)", r"[Parte \1]", ficha)
    cortes = [
        r"\n\s*PALAVRAS-CHAVE-FINAIS\s*:",
        r"\n\s*\*\*PALAVRAS-CHAVE-FINAIS\*\*\s*:",
        r"\n\s*\*\*Resumo de cada parte:\*\*",
        r"\n\s*Resumo de cada parte:",
        r"\n\s*###\s*\[Parte\s+\d+\]",
        r"\n\s*###\s*Conclusão",
        r"\n\s*###\s*Dúvidas Abertas",
        r"\n\s*\*\*Palavras-chave:\*\*",
        r"\n\s*\*\*Evidências e Inferências para a Pesquisa\*\*",
    ]
    for padrao in cortes:
        match = re.search(padrao, ficha, flags=re.IGNORECASE)
        if match:
            ficha = ficha[: match.start()]
            break

    linhas_limpas = []
    for linha in ficha.splitlines():
        texto = linha.strip()
        if texto in {"****", "**", "---"}:
            continue
        if texto.lower().startswith(("este esboço", "essa ficha", "esta ficha")):
            continue
        linhas_limpas.append(linha)
    return "\n".join(linhas_limpas).strip()


def limpar_tag(tag: str) -> str:
    """Normaliza uma palavra-chave para tag simples de Obsidian."""
    tag = limpar_palavra_chave(tag)
    if not tag:
        return ""
    tag = tag.strip().lower()
    tag = re.sub(r"[^\w\s-]", "", tag, flags=re.UNICODE)
    tag = re.sub(r"\s+", "-", tag)
    tag = re.sub(r"-{2,}", "-", tag)
    return tag.strip("-")


def chave_palavra_chave(valor: str) -> str:
    """Cria chave sem acentos, espaços ou hífens para deduplicação semântica simples."""
    valor = unicodedata.normalize("NFKD", valor.casefold())
    valor = "".join(c for c in valor if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "", valor)


def limpar_e_deduplicar_palavras(valores: list[str], limite: int | None = None, *,
                                 preservar_pontuacao: bool = False) -> list[str]:
    resultado: list[str] = []
    vistas: set[str] = set()
    for valor in valores:
        limpo = limpar_palavra_chave(valor, preservar_pontuacao=preservar_pontuacao)
        chave = chave_palavra_chave(limpo)
        if not limpo or not chave or chave in vistas:
            continue
        vistas.add(chave)
        resultado.append(limpo)
        if limite is not None and len(resultado) >= limite:
            break
    return resultado


def limpar_e_deduplicar_tags(valores: list[str], limite: int | None = None) -> list[str]:
    resultado: list[str] = []
    vistas: set[str] = set()
    for valor in valores:
        tag = limpar_tag(valor)
        chave = chave_palavra_chave(tag)
        if not tag or not chave or chave in vistas:
            continue
        vistas.add(chave)
        resultado.append(tag)
        if limite is not None and len(resultado) >= limite:
            break
    return resultado


# ─────────────────────────────────────────────
# 5. EXPORTADOR OBSIDIAN
# ─────────────────────────────────────────────

def gerar_leitura_bruta_obsidian(doc: dict, leituras: list[str],
                                  palavras_chave: list[str], n_chunks: int,
                                  chunk_words: list[int]) -> str:
    """Gera o Markdown da leitura bruta, separada da ficha interpretativa."""
    palavras_chave_limpas = limpar_e_deduplicar_palavras(palavras_chave, 16)
    tags_final = limpar_e_deduplicar_tags(doc["tags"] + palavras_chave_limpas, 16)
    data = doc.get("data_publicacao") or datetime.now().strftime("%Y-%m-%d")
    frontmatter = {
        "titulo":           doc["titulo"],
        "arquivo-original": doc["caminho"].name,
        "fonte-caminho":     str(doc["caminho"].resolve()),
        "fonte-sha256": sha256_arquivo(doc["caminho"]),
        "tipo":             "leitura-bruta",
        "tags":             tags_final,
        "palavras-chave":   palavras_chave_limpas,
        "tamanho-palavras": doc["tamanho"],
        "chunks-processados": n_chunks,
        "palavras-por-chunk": chunk_words,
        "data-indexacao":   data,
        "provedor-leitura": doc.get("provedor_leitura", "ollama"),
        "modelo-leitura":   doc.get("modelo", "qwen3:8b"),
        "modelo-ollama":    doc.get("modelo", "qwen3:8b") if doc.get("provedor_leitura", "ollama") == "ollama" else "",
        "provedor-ficha":   doc.get("provedor_ficha", "ollama"),
        "modelo-ficha": doc.get("modelo_consolidacao", doc.get("modelo", "qwen3:8b")),
        "modelo-consolidacao": doc.get("modelo_consolidacao", doc.get("modelo", "qwen3:8b")),
        "provedor-embedding": doc.get("provedor_embedding", ""),
        "modelo-embedding": doc.get("modelo_embedding", ""),
        "revisao-humana":   False,
    }
    if doc.get("formato_geracao"):
        frontmatter["formato-geracao"] = doc["formato_geracao"]
    frontmatter["papel"] = "leitura"
    for campo in ("rato_id", "obra_id", "documento_id", "deriva_de_documento_id"):
        if doc.get(campo) is not None:
            frontmatter[campo] = doc[campo]
    for campo in ("author", "authors", "year", "doi", "url", "journal", "tipo", "instituicao"):
        if campo in doc["meta"] and campo != "tipo":
            frontmatter[campo] = doc["meta"][campo]
    yaml_str = renderizar_frontmatter(frontmatter) + "\n"
    partes = "\n\n---\n\n".join(
        [f"## Parte {i+1}\n\n{leitura.strip()}" for i, leitura in enumerate(leituras)]
    )

    return f"""---
{yaml_str}---

# Leitura bruta · {doc["titulo"]}

> Extração fiel gerada automaticamente por pipeline {doc.get("provedor_leitura", "ollama")} · {data}
> Arquivo original: `{doc["caminho"].name}` · {doc["tamanho"]} palavras · {n_chunks} chunk(s)

---

{partes}
"""


def gerar_ficha_obsidian(doc: dict, ficha: str, palavras_chave: list[str],
                          n_chunks: int, chunk_words: list[int]) -> str:
    """Gera o conteúdo Markdown da ficha Obsidian."""
    palavras_chave_limpas = limpar_e_deduplicar_palavras(
        palavras_chave, preservar_pontuacao=doc.get("formato_geracao") == "json_schema",
    )
    tags_final = limpar_e_deduplicar_tags(doc["tags"])

    data = doc.get("data_publicacao") or datetime.now().strftime("%Y-%m-%d")
    frontmatter = {
        "titulo":           doc["titulo"],
        "arquivo-original": doc["caminho"].name,
        "fonte-caminho":     str(doc["caminho"].resolve()),
        "fonte-sha256": sha256_arquivo(doc["caminho"]),
        "tags":             tags_final,
        "palavras-chave":   palavras_chave_limpas,
        "tamanho-palavras": doc["tamanho"],
        "chunks-processados": n_chunks,
        "palavras-por-chunk": chunk_words,
        "data-indexacao":   data,
        "provedor-leitura": doc.get("provedor_leitura", "ollama"),
        "modelo-leitura":   doc.get("modelo", "qwen3:8b"),
        "provedor-ficha":   doc.get("provedor_ficha", "ollama"),
        "modelo-ficha": doc.get("modelo_consolidacao", doc.get("modelo", "qwen3:8b")),
        "modelo-ollama":    doc.get("modelo", "qwen3:8b") if doc.get("provedor_leitura", "ollama") == "ollama" else "",
        "modelo-consolidacao": doc.get("modelo_consolidacao", doc.get("modelo", "qwen3:8b")),
        "provedor-embedding": doc.get("provedor_embedding", ""),
        "modelo-embedding": doc.get("modelo_embedding", ""),
        "revisao-humana":   False,
    }
    if doc.get("formato_geracao"):
        frontmatter["formato-geracao"] = doc["formato_geracao"]
    frontmatter["papel"] = "ficha"
    for campo in ("rato_id", "obra_id", "documento_id", "deriva_de_documento_id"):
        if doc.get(campo) is not None:
            frontmatter[campo] = doc[campo]

    # Adiciona metadados originais se existirem
    for campo in ("author", "authors", "year", "doi", "url", "journal", "tipo", "instituicao"):
        if campo in doc["meta"]:
            frontmatter[campo] = doc["meta"][campo]

    yaml_str  = renderizar_frontmatter(frontmatter) + "\n"
    alvos = limpar_e_deduplicar_tags(tags_final + palavras_chave_limpas, 6)
    links_str = " ".join(f"[[{t}]]" for t in alvos)

    return f"""---
{yaml_str}---

# {doc["titulo"]}

> Ficha gerada automaticamente por pipeline {doc.get("provedor_ficha", "ollama")} · {data}
> Arquivo original: `{doc["caminho"].name}` · {doc["tamanho"]} palavras · {n_chunks} chunk(s)

---

{ficha}

---

## Tags e Conexões

{links_str}
"""


def carregar_leitura_bruta_processada(leitura_path: Path) -> tuple[list[str], list[str], list[int]]:
    """Lê uma leitura bruta já gerada e recupera partes/palavras-chave."""
    texto = leitura_path.read_text(encoding="utf-8")
    meta, corpo = extrair_frontmatter(texto)
    partes = re.split(r"\n---\n\n## Parte\s+\d+\n\n", "\n" + corpo)
    leituras = [p.strip() for p in partes[1:] if p.strip()]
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
        max_unidades_finais=MAX_UNIDADES_FINAIS,
        max_rodadas_sintese=MAX_RODADAS_SINTESE,
        grupo_max_partes=GRUPO_MAX_PARTES,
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
    *,
    destino_embeddings: Path | None = None,
) -> tuple[str, str, bool, dict | None]:
    """Valida origem e atualidade antes de pular ou permitir publicação."""
    def falha(causa, etapa):
        return formato_saida, modo, forcar, {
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
        if destino_embeddings is not None and destino_embeddings.exists():
            with destino_embeddings.open(encoding="utf-8") as arquivo:
                origens = {json.loads(linha).get("caminho") for linha in arquivo if linha.strip()}
            if not origens or None in origens:
                return falha(f"Origem não confirmada para {destino_embeddings.name}. "
                             "Use destinos separados.", "origem dos embeddings")
            if any(str(Path(item).resolve()) != origem for item in origens):
                return falha(f"{destino_embeddings.name} pertence a outra fonte. "
                             "Use destinos separados.", "origem dos embeddings")
        fonte_sha = sha256_arquivo(caminho)
    except (OSError, ValueError, AttributeError, TypeError) as erro:
        return falha(f"leitura da fonte ou dos derivados: {erro}", "origem dos derivados")

    def verificar_atualidade(hash_atual):
        for destino, meta_derivado in derivados.items():
            publicado = meta_derivado.get("fonte-sha256")
            if not publicado:
                return falha(f"Atualidade indeterminada em {destino.name}: sem hash histórico. "
                             "Use destinos separados.", "atualidade dos derivados")
            if publicado != hash_atual and (not forcar
                                            or (modo == "fichar" and destino == leitura_path)
                                            or meta_derivado.get("fonte-caminho") != origem):
                return falha(f"Derivado desatualizado: {destino.name}. Use destinos separados ou "
                             "--forcar em modo completo para uma origem confirmada.", "atualidade dos derivados")
        return None

    pendencia = verificar_atualidade(fonte_sha)
    if pendencia:
        return pendencia
    try:
        meta, _ = extrair_frontmatter(caminho.read_text(encoding="utf-8"))
    except (OSError, UnicodeError) as erro:
        return falha(f"leitura da fonte: {erro}", "origem dos derivados")
    try:
        verificar_markdown(caminho, meta, REPO_ROOT)
    except Exception as erro:
        return falha(f"verificação PDF: {erro}", "verificação do Markdown")
    try:
        fonte_verificada = sha256_arquivo(caminho)
    except OSError as erro:
        return falha(f"releitura da fonte: {erro}", "origem dos derivados")
    if fonte_verificada != fonte_sha:
        pendencia = verificar_atualidade(fonte_verificada)
        if pendencia:
            return pendencia

    retomar = estado_anterior.get("estado_integridade") in {"incompleto", "requer_revisao"}
    vai_publicar = forcar or retomar or (
        modo == "completo" and (leitura_path not in derivados or saida_path not in derivados)
    )
    if vai_publicar:
        destinos_gravaveis = {
            "completo": (leitura_path, saida_path),
            "indexar": (leitura_path,),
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
    if modo == "indexar" and leitura_path.exists() and not forcar:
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
    modelo_embedding: str,
    provedor_embedding: str,
    gerar_embeddings: bool,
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
    doc["modelo_embedding"] = modelo_embedding if gerar_embeddings else ""
    doc["provedor_embedding"] = provedor_embedding if gerar_embeddings else ""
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
        chunk_words = [len(chunk.split()) for chunk in chunks]
        todas_kw = list(doc["tags"])
        for parte, chunk in enumerate(chunks, 1):
            if retomar_markdown:
                leitura, kw = resumir_chunk(
                    chunk, modelo, titulo_prompt, parte, len(chunks), nome_cache, provedor_leitura,
                    somente_cache=True, orcamento_openai=orcamento_leitura_openai, think=think_leitura,
                    ctx_doc=ctx_doc,
                )
            else:
                limite = orcamento_leitura_openai if provedor_leitura == "openai" else ORCAMENTO_LEITURA
                registro = leitura_json(
                    deps_fluxo, registros, titulo_prompt, chunk, parte, len(chunks), provedor_leitura, modelo,
                    limite, think_leitura, modo == "fichar" or somente_cache_leituras
                    or somente_cache_sinteses or retomar_na_rodada > 1,
                    ctx_doc=ctx_doc,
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
                "arquivo": caminho.name, "status": "ERRO: leitura bruta não encontrada; rode --modo indexar primeiro",
                "estado_integridade": "incompleto", "etapas_concluidas": [],
                "etapas_pendentes": ["leitura bruta"],
                "causa": "leitura bruta não encontrada; execute --modo indexar e depois --modo fichar",
                "indexada": False,
            }
        leituras, _, chunk_words = carregar_leitura_bruta_processada(leitura_path)
        validar_entrada_unidades([(f"[Parte {i + 1}]", texto) for i, texto in enumerate(leituras)])
        esperadas = int((extrair_frontmatter(leitura_path.read_text(encoding="utf-8"))[0].get("chunks-processados") or 0))
        if esperadas and len(leituras) != esperadas:
            raise FalhaGeracao(f"Leitura bruta incompleta: {len(leituras)}/{esperadas} partes")
    else:
        chunks = quebrar_em_chunks(
            doc["corpo"],
            max_palavras=chunk_palavras,
            sobreposicao=chunk_sobreposicao,
        )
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
    modelo_embedding: str,
    gerar_embeddings: bool,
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
) -> str:
    """Consolida leituras em sínteses/ficha final e renderiza o Markdown da ficha."""
    if estruturado:
        from fluxo_estruturado_roer import sintetizar_e_fichar

        ficha_texto, kw_final, data_ficha = sintetizar_e_fichar(
            deps_fluxo, registros, titulo_prompt, leituras, registros_leitura, nome_cache,
            provedor_ficha, modelo_consolidacao or modelo,
            orcamentos_openai if provedor_ficha == "openai" else orcamentos_locais,
            orcamento_ficha_openai if provedor_ficha == "openai" else ORCAMENTO_FICHA,
            think_sintese, think_ficha, temperatura_ficha_ollama if provedor_ficha == "ollama" else 0.5,
            legado=retomar_markdown, somente_cache_sinteses=somente_cache_sinteses,
            retomar=retomar_na_rodada, ctx_doc=ctx_doc,
        )
        doc["formato_geracao"] = "json_schema"
        doc["data_publicacao"] = data_ficha
    else:
        ficha_texto, kw_final = consolidar_resumos(
            titulo_prompt,
            leituras,
            modelo_consolidacao or modelo,
            nome_cache,
            modelo_embedding if gerar_embeddings else "",
            provedor_ficha=provedor_ficha,
            orcamentos_openai=orcamentos_openai,
            retomar_na_rodada=retomar_na_rodada,
            somente_cache_sinteses=somente_cache_sinteses,
            orcamento_ficha_openai=orcamento_ficha_openai,
            think_sintese=think_sintese,
            think_ficha=think_ficha,
            temperatura_ficha_ollama=temperatura_ficha_ollama,
            ctx_doc=ctx_doc,
        )
    return gerar_ficha_obsidian(doc, ficha_texto, kw_final, len(leituras), chunk_words)


def _garantir_banco_inicializado(sqlite_busca_path: Path, ctx_doc: ContextoDocumento) -> None:
    """Inicializa schema FTS e identidade uma única vez por execução e banco."""
    if ctx_doc.execucao is None:
        conectar_sqlite_busca(sqlite_busca_path).close()
        return
    chave = sqlite_busca_path.resolve()
    with ctx_doc.execucao.sqlite_lock:
        if chave not in ctx_doc.execucao._schemas_inicializados:
            conectar_sqlite_busca(sqlite_busca_path).close()
            ctx_doc.execucao._schemas_inicializados.add(chave)


_CAMPOS_PROVENIENCIA = ("rato_id", "obra_id", "documento_id", "deriva_de_documento_id")


def _inscrever_proveniencia(conteudo, proveniencia):
    meta, corpo = extrair_frontmatter(conteudo, strip_corpo=False)
    atual = {campo: meta.pop(campo) for campo in _CAMPOS_PROVENIENCIA if campo in meta}
    meta.update(proveniencia)
    texto = conteudo if atual == proveniencia else f"---\n{renderizar_frontmatter(meta)}\n---\n{corpo}"
    return texto, meta


def _publicar_sem_indexacao(destino, conteudo, proveniencia):
    novo, _ = _inscrever_proveniencia(conteudo, proveniencia)
    if destino.exists():
        anterior = destino.read_text(encoding="utf-8")
        if anterior == novo:
            return
        meta, _ = extrair_frontmatter(anterior)
        if meta.get("documento_id") is not None:
            raise FalhaGeracao(f"{destino.name} já possui identidade no banco; use outro destino "
                               "ou publique com indexação.")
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


def _publicar_derivado(conn, destino, doc, conteudo, papel, pai, rato_id):
    documento_id = registrar_documento_derivado(
        conn, caminho=str(destino), titulo=doc["titulo"], corpo=None,
        obra_id=int(doc["obra_id"]), papel=papel, deriva_de_documento_id=pai,
    )
    proveniencia = dict(rato_id=rato_id, obra_id=doc["obra_id"], documento_id=documento_id,
                       deriva_de_documento_id=pai)
    texto, meta = _inscrever_proveniencia(conteudo, proveniencia)
    esperado = texto.encode("utf-8")
    # Uma republicação interrompida mantém o ID e o último hash confirmado.
    conn.execute(
        "UPDATE documentos SET identidade_status = 'pendente' WHERE id = ?",
        (documento_id,),
    )
    conn.commit()
    gravar_texto(destino, texto)
    publicado = destino.read_bytes()
    if publicado != esperado:
        raise FalhaGeracao(f"Conteúdo publicado diverge do documento preparado: {destino.name}")
    confirmar_publicacao_derivada(conn, documento_id, publicado, meta)
    return proveniencia


def _publicar_derivados_indexados(doc, chunks, leitura_path, leitura_conteudo,
                                 saida_path, conteudo, banco, ctx_doc):
    from contextlib import closing, nullcontext

    _garantir_banco_inicializado(banco, ctx_doc)
    lock = ctx_doc.execucao.sqlite_lock if ctx_doc.execucao is not None else nullcontext()
    with lock:
        # Um campo ausente na fonte não substitui o papel já atribuído pelo banco.
        if "papel" not in doc["meta"]:
            doc.pop("papel", None)
        indexar_chunks_sqlite(doc=doc, chunks=chunks, db_path=banco)
        fonte_documento_id = doc.get("documento_id")
        if fonte_documento_id is not None and doc.get("obra_id") is not None:
            with closing(conectar_sqlite(banco, criar_diretorio=False)) as conn:
                rato_id = conn.execute("SELECT rato_id FROM obras WHERE id = ?", (doc["obra_id"],)).fetchone()
                if rato_id is None:
                    raise FalhaGeracao("Obra SQLite inexistente; publicação interrompida.")
                identidade_leitura = _publicar_derivado(
                    conn, leitura_path, doc, leitura_conteudo, "leitura", fonte_documento_id, rato_id[0],
                )
                if conteudo is not None:
                    _publicar_derivado(conn, saida_path, doc, conteudo, "ficha",
                                       identidade_leitura["documento_id"], rato_id[0])
                return identidade_leitura
        _publicar_sem_indexacao(leitura_path, leitura_conteudo, {})
        if conteudo is not None:
            _publicar_sem_indexacao(saida_path, conteudo, {})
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


def processar_documento(caminho: Path, pasta_saida: Path, pasta_leituras: Path,
                         modelo: str,
                         modelo_consolidacao: str = "",
                         provedor_ficha: str = "ollama",
                         pasta_embeddings: Path | None = None,
                         modelo_embedding: str = "",
                         provedor_embedding: str = "ollama",
                         gerar_embeddings: bool = True,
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
                         ctx_execucao: ContextoExecucao | None = None) -> dict:
    """Processa um único .md e salva leitura bruta + ficha. Retorna status."""
    pasta_saida.mkdir(parents=True, exist_ok=True)
    pasta_leituras.mkdir(parents=True, exist_ok=True)
    saida_path = pasta_saida / f"FICHA_{caminho.stem}.md"
    leitura_path = pasta_leituras / f"LEITURA_{caminho.stem}.md"
    if retomar_markdown and (formato_saida != "json" or modo != "fichar"):
        raise ValueError("A ponte histórica exige JSON em modo fichar")

    destino_embeddings = (
        pasta_embeddings / f"{caminho.stem}.jsonl"
        if modo != "fichar" and gerar_embeddings and modelo_embedding and pasta_embeddings is not None
        else None
    )
    destinos = [leitura_path, saida_path]
    if destino_embeddings is not None:
        destinos.append(destino_embeddings)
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
            destino_embeddings=destino_embeddings,
        )
        if retorno_preflight is not None:
            return retorno_preflight

        ctx_doc = ContextoDocumento(arquivo=caminho.name, execucao=ctx_execucao)
        try:
            doc, titulo_prompt, nome_cache = _preparar_documento_e_contexto(
                caminho,
                modelo=modelo,
                modelo_consolidacao=modelo_consolidacao,
                provedor_leitura=provedor_leitura,
                provedor_ficha=provedor_ficha,
                modelo_embedding=modelo_embedding,
                provedor_embedding=provedor_embedding,
                gerar_embeddings=gerar_embeddings,
                reutilizar_orcamentos_openai=reutilizar_orcamentos_openai,
                ctx_doc=ctx_doc,
            )

            estruturado = formato_saida == "json"
            registros = None
            deps_fluxo = None
            if estruturado:
                from registros_roer import RegistrosRoer

                registros = RegistrosRoer(pasta_leituras.parent / "geracoes-canonicas", caminho)
                deps_fluxo = _dependencias_fluxo_estruturado()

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

            from inventario_documental import preservar_inventario

            indexar = modo != "fichar" and indexar_sqlite and sqlite_busca_path is not None
            if not indexar and modo != "fichar":
                _registrar_integridade(caminho, pasta_leituras, "incompleto", eventos_leitura)
                _publicar_sem_indexacao(leitura_path, leitura_conteudo, {})
            if not indexar and (not estruturado or modo != "fichar"):
                preservar_inventario(
                    leitura_path, caminho, pasta_leituras.parent / "inventarios-documentais",
                    registros=registros_leitura if estruturado else None,
                )

            if modo == "indexar":
                if indexar:
                    _registrar_integridade(caminho, pasta_leituras, "incompleto", eventos_leitura)
                    proveniencia = _publicar_derivados_indexados(
                        doc, chunks, leitura_path, leitura_conteudo, saida_path, None, sqlite_busca_path, ctx_doc,
                    )
                    preservar_inventario(leitura_path, caminho, pasta_leituras.parent / "inventarios-documentais",
                                         registros=registros_leitura if estruturado else None)
                else:
                    proveniencia = {}
                if gerar_embeddings and modelo_embedding and pasta_embeddings is not None:
                    doc_embedding = {k: v for k, v in doc.items() if k not in _CAMPOS_PROVENIENCIA}
                    gerar_embeddings_documento(doc_embedding | proveniencia, leituras, pasta_embeddings,
                                               modelo_embedding, provedor_embedding, ctx_doc=ctx_doc)
                _registrar_integridade(caminho, pasta_leituras, "concluido", eventos_leitura)
                return {"arquivo": caminho.name, "status": "ok", "chunks": len(leituras),
                        "estado_integridade": "concluido", "etapas_concluidas": ["leitura"],
                        "etapas_pendentes": [], "indexada": bool(indexar_sqlite or gerar_embeddings)}

            conteudo = _executar_fase_ficha(
                doc, titulo_prompt, leituras, registros_leitura, nome_cache, chunk_words,
                estruturado=estruturado,
                provedor_ficha=provedor_ficha,
                modelo=modelo,
                modelo_consolidacao=modelo_consolidacao,
                modelo_embedding=modelo_embedding,
                gerar_embeddings=gerar_embeddings,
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
            )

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
                return {"arquivo": caminho.name, "status": "INCOMPLETO: saída truncada; revisar antes de indexar",
                        "chunks": len(leituras), "estado_integridade": estado,
                        "etapas_concluidas": ["leitura", "ficha"], "etapas_pendentes": pendentes,
                        "causa": "limite de geração atingido ou resposta truncada", "indexada": False}

            _registrar_integridade(caminho, pasta_leituras, "incompleto", eventos)
            if indexar:
                proveniencia = _publicar_derivados_indexados(
                    doc, chunks, leitura_path, leitura_conteudo, saida_path, conteudo, sqlite_busca_path, ctx_doc,
                )
                preservar_inventario(leitura_path, caminho, pasta_leituras.parent / "inventarios-documentais",
                                     registros=registros_leitura if estruturado else None)
            else:
                proveniencia = (_proveniencia_fichar(sqlite_busca_path, caminho, leitura_path, doc["corpo"], leituras)
                                if modo == "fichar" else {})
                _publicar_sem_indexacao(saida_path, conteudo, proveniencia)
            if modo == "completo" and gerar_embeddings and modelo_embedding and pasta_embeddings is not None:
                doc_embedding = {k: v for k, v in doc.items() if k not in _CAMPOS_PROVENIENCIA}
                gerar_embeddings_documento(doc_embedding | proveniencia, leituras, pasta_embeddings,
                                           modelo_embedding, provedor_embedding, ctx_doc=ctx_doc)

            _registrar_integridade(caminho, pasta_leituras, estado, eventos)
            return {"arquivo": caminho.name, "status": "ok", "chunks": len(leituras),
                    "estado_integridade": estado,
                    "etapas_concluidas": ["leitura", "ficha"], "etapas_pendentes": [],
                    "indexada": bool(modo == "completo" and (indexar_sqlite or gerar_embeddings))}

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


def verificar_ollama(modelo: str):
    """Verifica se o Ollama está rodando e o modelo disponível."""
    try:
        r = requests.get("http://localhost:11434/api/tags", timeout=5)
        modelos = [m["name"] for m in r.json().get("models", [])]
        if not any(modelo in m for m in modelos):
            print(f"⚠️  Modelo '{modelo}' não encontrado. Modelos disponíveis: {modelos}")
            print(f"   Execute: ollama pull {modelo}")
            return False
        return True
    except requests.ConnectionError:
        print("❌ Ollama não está rodando. Execute: ollama serve")
        return False


def status_ok(status: str) -> bool:
    return status.startswith("ok")


def status_pulado(status: str) -> bool:
    return "pulado" in status


def resumo_lote(resultados: list[dict]) -> dict:
    resumo = {"concluidos": [], "incompletos": [], "revisao": [], "pulados": [], "problemas": []}
    for resultado in resultados:
        arquivo = resultado.get("arquivo", "documento")
        estado = resultado.get("estado_integridade")
        if status_pulado(resultado.get("status", "")) or estado == "pulado":
            resumo["pulados"].append(arquivo)
        elif estado == "requer_revisao":
            resumo["revisao"].append(arquivo)
            resumo["problemas"].append((arquivo, resultado.get("causa") or resultado.get("status", "requer revisão")))
        elif estado == "incompleto" or not status_ok(resultado.get("status", "")):
            resumo["incompletos"].append(arquivo)
            resumo["problemas"].append((arquivo, resultado.get("causa") or resultado.get("status", "incompleto")))
        else:
            resumo["concluidos"].append(arquivo)
    return resumo


def imprimir_resumo_lote(resultados: list[dict]) -> None:
    resumo = resumo_lote(resultados)
    print("\nResumo do lote:")
    print(f"  concluídos: {len(resumo['concluidos'])} | incompletos: {len(resumo['incompletos'])} | "
          f"requerem revisão: {len(resumo['revisao'])} | pulados: {len(resumo['pulados'])}")
    if resumo["problemas"]:
        print("  Documentos com problemas:")
        for arquivo, causa in resumo["problemas"]:
            print(f"    • {arquivo}: {causa}")
        print("  Retomada: repita o mesmo comando; as etapas válidas do cache serão reaproveitadas.")


def main():
    inicio_execucao = time.perf_counter()
    aplicar_idioma_cli()
    parser = argparse.ArgumentParser(description=t("roer.cli.desc"))
    parser.add_argument("--pasta",    default=str(TEXTOS_ENTRADA_PADRAO), help=t("roer.cli.pasta"))
    parser.add_argument("--saida", help=t("roer.cli.saida"))
    parser.add_argument("--backfill-jsonl", type=Path, help=t("roer.cli.backfill_jsonl"))
    parser.add_argument("--backfill-limite", type=int, default=5, help=t("roer.cli.backfill_lim"))
    parser.add_argument("--backfill-lote", type=int, default=5, help=t("roer.cli.backfill_lote"))
    parser.add_argument("--backfill-dimensoes", type=int, help=t("roer.cli.backfill_dim"))
    parser.add_argument("--leituras", default="fichas/leituras-brutas", help=t("roer.cli.leituras"))
    parser.add_argument("--modelo",   default=MODELO_OLLAMA_PADRAO, help=t("roer.cli.modelo"))
    parser.add_argument("--provedor-leitura", choices=("ollama", "openai"), default="ollama", help=t("roer.cli.prov_leitura"))
    parser.add_argument("--modelo-openai", default="gpt-6.1-terra", help=t("roer.cli.mod_openai"))
    parser.add_argument("--env-file", default=str(ENV_FILE_PADRAO), help=t("roer.cli.env_file"))
    parser.add_argument("--provedor-ficha", choices=("ollama", "openai"), default="ollama", help=t("roer.cli.prov_ficha"))
    parser.add_argument("--modelo-ficha-openai", default="gpt-6.1-terra", help=t("roer.cli.mod_ficha_openai"))
    parser.add_argument("--modelo-consolidacao", default=MODELO_OLLAMA_PADRAO, help=t("roer.cli.mod_cons"))
    parser.add_argument("--modelo-embedding", default=MODELO_EMBEDDING_PADRAO, help=t("roer.cli.mod_emb"))
    parser.add_argument("--provedor-embedding", choices=("ollama", "openai"), default="ollama", help=t("roer.cli.prov_emb"))
    parser.add_argument("--embeddings", default=str(EMBEDDINGS_DIR_PADRAO), help=t("roer.cli.embeddings"))
    parser.add_argument("--sqlite", default=str(SQLITE_BUSCA_PADRAO), help=t("roer.cli.sqlite"))
    parser.add_argument("--chunk-palavras", type=int, default=CHUNK_MAX_WORDS, help=t("roer.cli.chunk_palavras"))
    parser.add_argument("--chunk-sobreposicao", type=int, default=CHUNK_OVERLAP, help=t("roer.cli.chunk_sobrep"))
    parser.add_argument("--sem-embeddings", action="store_true", help=t("roer.cli.sem_emb"))
    parser.add_argument("--sem-sqlite", action="store_true", help=t("roer.cli.sem_sqlite"))
    parser.add_argument("--modo", choices=("completo", "indexar", "fichar"), default="completo", help=t("roer.cli.modo"))
    parser.add_argument("--workers",  type=int, default=1,  help=t("roer.cli.workers"))
    parser.add_argument("--forcar",   action="store_true",  help=t("roer.cli.forcar"))
    parser.add_argument("--limite",   type=int, default=0,  help=t("roer.cli.limite"))
    parser.add_argument("--arquivo",  default="",           help=t("roer.cli.arquivo"))
    parser.add_argument("--recursivo", action="store_true", help=t("roer.cli.recursivo"))
    parser.add_argument("--dry-run", action="store_true", help=t("roer.cli.dry_run"))
    parser.add_argument(
        "--integridade",
        nargs="+",
        choices=sorted(STATUS_INTEGRIDADE_VALIDOS),
        default=[],
        help=t("roer.cli.integridade"),
    )
    parser.add_argument("--orcamento-sintese-openai", nargs="+", type=int,
                        metavar="TOKENS", help=t("roer.cli.orc_sint_openai"))
    parser.add_argument("--retomar-sintese-openai-na-rodada", type=int, default=1,
                        metavar="RODADA", help=t("roer.cli.retomar_rodada", orc=ORCAMENTO_SINTESE))
    parser.add_argument("--orcamento-ficha-openai", type=int,
                        metavar="TOKENS", help=t("roer.cli.orc_ficha_openai"))
    parser.add_argument("--retomar-apenas-ficha-final", action="store_true",
                        help=t("roer.cli.retomar_ficha"))
    parser.add_argument("--orcamento-leitura-openai", type=int, default=ORCAMENTO_LEITURA,
                        metavar="TOKENS", help=t("roer.cli.orc_leitura_openai"))
    parser.add_argument("--reutilizar-orcamentos-openai", action="store_true",
                        help=t("roer.cli.reutilizar_orc"))
    for etapa in ("leitura", "sintese", "ficha"):
        parser.add_argument(f"--think-{etapa}-ollama", choices=("padrao", "on", "off"),
                            help=t("roer.cli.think", etapa=etapa))
    parser.add_argument("--temperatura-ficha-ollama", type=float)
    parser.add_argument("--somente-cache-leituras", action="store_true",
                        help=t("roer.cli.somente_cache"))
    parser.add_argument("--formato-geracao", choices=("auto", "json", "markdown"), default="auto",
                        help=t("roer.cli.formato"))
    parser.add_argument("--retomar-markdown-para-json", action="store_true",
                        help=t("roer.cli.retomar_md_json"))
    parser.add_argument("--orcamento-sintese-ollama", type=int, nargs="+", metavar="TOKENS",
                        help=t("roer.cli.orc_sint_ollama"))
    parser.add_argument("--logs", type=Path, default=SCRIPT_DIR.parent / "logs")
    adicionar_argumento_idioma(parser)
    args = parser.parse_args()
    if args.retomar_markdown_para_json:
        if args.modo != "fichar" or not args.arquivo or args.formato_geracao == "markdown":
            parser.error(t("roer.err.retomar_md_json"))
        args.formato_geracao = "json"
    terra = args.provedor_ficha == "openai" and args.modelo_ficha_openai == MODELO_TERRA
    if args.orcamento_sintese_openai is None:
        args.orcamento_sintese_openai = ORCAMENTOS_SINTESE_TERRA if terra else (ORCAMENTO_SINTESE,)
    if args.orcamento_ficha_openai is None:
        args.orcamento_ficha_openai = ORCAMENTO_FICHA_TERRA if terra else ORCAMENTO_FICHA
    orcamentos_locais = tuple(args.orcamento_sintese_ollama or ORCAMENTOS_SINTESE_OLLAMA_JSON)
    if any(limite <= 0 for limite in orcamentos_locais):
        parser.error(t("roer.err.orc_local"))
    pensar = {"padrao": None, "on": True, "off": False}
    if args.temperatura_ficha_ollama is not None and not 0 <= args.temperatura_ficha_ollama <= 2:
        parser.error(t("roer.err.temp"))
    if args.think_leitura_ollama not in (None, "padrao") and args.provedor_leitura != "ollama":
        parser.error(t("roer.err.think_leitura"))
    if args.provedor_ficha != "ollama" and (
        args.think_sintese_ollama not in (None, "padrao")
        or args.think_ficha_ollama not in (None, "padrao")
        or args.temperatura_ficha_ollama not in (None, 0.5)
    ):
        parser.error(t("roer.err.params_ollama"))
    leitura_nova = args.provedor_leitura == "ollama" and args.modelo == MODELO_OLLAMA_PADRAO
    consolidacao_nova = (args.provedor_ficha == "ollama"
                         and (args.modelo_consolidacao or args.modelo) == MODELO_OLLAMA_PADRAO)
    args.think_leitura_ollama = args.think_leitura_ollama or ("off" if leitura_nova else "padrao")
    args.think_sintese_ollama = args.think_sintese_ollama or ("off" if consolidacao_nova else "padrao")
    args.think_ficha_ollama = args.think_ficha_ollama or ("off" if consolidacao_nova else "padrao")
    if args.temperatura_ficha_ollama is None:
        args.temperatura_ficha_ollama = TEMPERATURA_OLLAMA_PADRAO if consolidacao_nova else 0.5
    if args.orcamento_leitura_openai <= 0:
        parser.error(t("roer.err.orc_leitura"))
    if args.orcamento_ficha_openai <= 0:
        parser.error(t("roer.err.orc_ficha"))
    if args.retomar_apenas_ficha_final and (not args.arquivo or args.modo != "completo"):
        parser.error(t("roer.err.retomar_ficha"))
    if any(n <= 0 for n in args.orcamento_sintese_openai):
        parser.error(t("roer.err.orc_sint"))
    if not 1 <= args.retomar_sintese_openai_na_rodada <= MAX_RODADAS_SINTESE:
        parser.error(t("roer.err.rodada_intervalo"))
    if args.retomar_sintese_openai_na_rodada > 1 and (
        args.provedor_ficha != "openai" or not args.arquivo or args.modo == "indexar"
    ):
        parser.error(t("roer.err.rodada_openai"))

    carregar_env_local(Path(args.env_file))
    ctx_exec = ContextoExecucao(log_eventos_uso=args.logs / "uso-openai-eventos.jsonl")

    if args.backfill_jsonl:
        from embeddings_store import backfill
        if not args.backfill_dimensoes:
            parser.error(t("roer.err.backfill_dim"))
        try:
            resultado = backfill(
                args.backfill_jsonl, args.provedor_embedding, args.modelo_embedding,
                args.backfill_dimensoes,
                lambda textos, provedor, modelo: chamar_embeddings(
                    textos, provedor, modelo, ctx_execucao=ctx_exec,
                ),
                limite=args.backfill_limite, lote=args.backfill_lote, dry_run=args.dry_run,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            parser.exit(1, f"Backfill interrompido: {exc}\nLotes anteriores permanecem gravados; repita para retomar.\n")
        print(json.dumps(resultado, ensure_ascii=False))
        return int(bool(ctx_exec.falhas_registro_uso))
    if not args.saida:
        parser.error("--saida e obrigatorio fora do backfill")

    pasta_entrada = Path(args.pasta)
    if not pasta_entrada.is_dir():
        parser.error(f"Pasta de entrada não encontrada: {pasta_entrada}")
    pasta_saida   = Path(args.saida)
    pasta_leituras = Path(args.leituras)
    pasta_embeddings = Path(args.embeddings) / args.provedor_embedding / args.modelo_embedding
    sqlite_busca_path = Path(args.sqlite)
    pasta_saida.mkdir(parents=True, exist_ok=True)
    pasta_leituras.mkdir(parents=True, exist_ok=True)
    if not args.sem_embeddings:
        pasta_embeddings.mkdir(parents=True, exist_ok=True)

    # Seleção de arquivos antes das verificações para permitir prévia sem acionar modelos.
    if args.arquivo:
        nome = args.arquivo if args.arquivo.endswith(".md") else f"{args.arquivo}.md"
        alvo = pasta_entrada / nome
        if not alvo.is_file():
            parser.error(f"Arquivo não encontrado: {alvo}")
        arquivos = [alvo]
        arquivos = filtrar_por_integridade(arquivos, args.integridade)
        if not arquivos:
            print("Nenhum arquivo corresponde ao filtro de integridade informado.")
            return
    else:
        arquivos = listar_markdowns_para_roer(pasta_entrada, recursivo=args.recursivo)
        arquivos = filtrar_por_integridade(arquivos, args.integridade)
        if not arquivos:
            print(f"Nenhum .md encontrado em {pasta_entrada}")
            return
        if args.limite:
            arquivos = arquivos[:args.limite]

    por_stem = {}
    for caminho in arquivos:
        # Os destinos são compartilhados pelo lote, inclusive em volumes que ignoram caixa.
        por_stem.setdefault(unicodedata.normalize("NFC", caminho.stem).casefold(), []).append(caminho)
    colisoes = [", ".join(map(str, grupo)) for grupo in por_stem.values() if len(grupo) > 1]
    if colisoes:
        parser.error("documentos com o mesmo nome de saída: " + "; ".join(colisoes))

    if args.dry_run:
        print(f"\n📚 {len(arquivos)} arquivo(s) selecionado(s)")
        if args.integridade:
            print(f"🩺 Integridade: {', '.join(args.integridade)}")
        if args.recursivo:
            print("📁 Busca de Markdown: recursiva")
        print("\nArquivos:")
        for caminho in arquivos:
            try:
                exibicao = caminho.relative_to(pasta_entrada)
            except ValueError:
                exibicao = caminho
            print(f"  - {exibicao}")
        return

    # Verificação inicial
    modelo_leitura = args.modelo_openai if args.provedor_leitura == "openai" else args.modelo
    modelo_ficha = args.modelo_ficha_openai if args.provedor_ficha == "openai" else (args.modelo_consolidacao or args.modelo)
    formato = args.formato_geracao
    if formato == "auto":
        aprovados = {"ollama": MODELO_OLLAMA_PADRAO, "openai": MODELO_TERRA}
        if (modelo_leitura != aprovados[args.provedor_leitura]
                or (args.modo != "indexar" and modelo_ficha != aprovados[args.provedor_ficha])):
            formato = "markdown"
    if (args.modo in {"completo", "indexar"} and args.provedor_leitura == "ollama"
            and not args.somente_cache_leituras and not verificar_ollama(args.modelo)):
        return 2
    if args.modo in {"completo", "indexar"} and args.provedor_leitura == "openai" and not os.environ.get("OPENAI_API_KEY"):
        print("❌ OPENAI_API_KEY não configurada. Defina no ambiente ou em --env-file.")
        return 2
    if args.modo in {"completo", "indexar"} and not args.sem_embeddings and args.provedor_embedding == "ollama" and not verificar_ollama(args.modelo_embedding):
        return 2
    if args.modo in {"completo", "indexar"} and not args.sem_embeddings and args.provedor_embedding == "openai" and not os.environ.get("OPENAI_API_KEY"):
        print("❌ OPENAI_API_KEY não configurada. Defina no ambiente ou em --env-file.")
        return 2
    if args.modo in {"completo", "fichar"} and args.provedor_ficha == "ollama" and modelo_ficha and not verificar_ollama(modelo_ficha):
        return 2
    if args.modo in {"completo", "fichar"} and args.provedor_ficha == "openai" and not os.environ.get("OPENAI_API_KEY"):
        print("❌ OPENAI_API_KEY não configurada. Defina no ambiente ou em --env-file.")
        return 2

    print(f"\n📚 {len(arquivos)} arquivo(s) encontrado(s)")
    modelo_embedding = "desativado" if args.sem_embeddings or args.modo == "fichar" else f"{args.provedor_embedding}:{args.modelo_embedding}"
    print(
        f"🤖 Leitura: {args.provedor_leitura}:{modelo_leitura} | Embeddings: {modelo_embedding} | "
        f"Ficha: {args.provedor_ficha}:{modelo_ficha} | Workers: {args.workers}"
    )
    print(f"🧩 Chunk max words: {args.chunk_palavras} | Chunk overlap: {args.chunk_sobreposicao}")
    print("🧠 Pipeline mínimo: leituras-brutas → ficha final")
    print(f"⚙️  Modo: {args.modo}")
    if args.integridade:
        print(f"🩺 Integridade: {', '.join(args.integridade)}")
    if args.recursivo:
        print("📁 Busca de Markdown: recursiva")
    print(f"📝 Leituras: {pasta_leituras} | Fichas: {pasta_saida}\n")
    if not args.sem_embeddings and args.modo != "fichar":
        print(f"🧭 Embeddings: {pasta_embeddings}\n")
    if not args.sem_sqlite and args.modo != "fichar":
        print(f"🔎 Busca textual SQLite: {sqlite_busca_path}\n")
    print("🧠 Memória conceitual: desativada no roer.py\n")

    resultados = []
    monitor_exec = None
    usa_ollama = args.provedor_leitura == "ollama" or args.provedor_ficha == "ollama"
    if usa_ollama:
        try:
            monitor_exec = MonitorRecursos().start()
        except (RuntimeError, OSError):
            monitor_exec = None
    ctx_exec.monitor = monitor_exec

    # Workers > 1 só faz sentido se tiveres GPU ou muita RAM
    if args.workers == 1:
        for arq in tqdm(arquivos, desc="Processando", unit="doc"):
            r = processar_documento(
                arq,
                pasta_saida,
                pasta_leituras,
                modelo_leitura,
                modelo_ficha,
                args.provedor_ficha,
                pasta_embeddings,
                args.modelo_embedding,
                args.provedor_embedding,
                not args.sem_embeddings,
                sqlite_busca_path,
                not args.sem_sqlite,
                args.modo,
                args.forcar,
                args.chunk_palavras,
                args.chunk_sobreposicao,
                args.provedor_leitura,
                tuple(args.orcamento_sintese_openai),
                args.retomar_sintese_openai_na_rodada,
                args.retomar_apenas_ficha_final,
                args.orcamento_ficha_openai,
                args.orcamento_leitura_openai,
                args.reutilizar_orcamentos_openai,
                pensar[args.think_leitura_ollama],
                pensar[args.think_sintese_ollama],
                pensar[args.think_ficha_ollama],
                args.temperatura_ficha_ollama,
                args.somente_cache_leituras,
                formato, orcamentos_locais, args.retomar_markdown_para_json,
                ctx_execucao=ctx_exec,
            )
            resultados.append(r)
            status = "✅" if status_ok(r["status"]) else ("⏭️" if status_pulado(r["status"]) else "❌")
            tqdm.write(f"  {status} {r['arquivo']} — {r['status']}")
            imprimir_resultado_documento(r)
    else:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futuros = {
                pool.submit(
                    processar_documento,
                    arq,
                    pasta_saida,
                    pasta_leituras,
                    modelo_leitura,
                    modelo_ficha,
                    args.provedor_ficha,
                    pasta_embeddings,
                    args.modelo_embedding,
                    args.provedor_embedding,
                    not args.sem_embeddings,
                    sqlite_busca_path,
                    not args.sem_sqlite,
                    args.modo,
                    args.forcar,
                    args.chunk_palavras,
                    args.chunk_sobreposicao,
                    args.provedor_leitura,
                    tuple(args.orcamento_sintese_openai),
                    args.retomar_sintese_openai_na_rodada,
                    args.retomar_apenas_ficha_final,
                    args.orcamento_ficha_openai,
                    args.orcamento_leitura_openai,
                    args.reutilizar_orcamentos_openai,
                    pensar[args.think_leitura_ollama],
                    pensar[args.think_sintese_ollama],
                    pensar[args.think_ficha_ollama],
                    args.temperatura_ficha_ollama,
                    args.somente_cache_leituras,
                    formato, orcamentos_locais, args.retomar_markdown_para_json,
                    ctx_execucao=ctx_exec,
                ): arq
                for arq in arquivos
            }
            for fut in tqdm(as_completed(futuros), total=len(futuros), desc="Processando"):
                r = fut.result()
                resultados.append(r)
                status = "✅" if status_ok(r["status"]) else ("⏭️" if status_pulado(r["status"]) else "❌")
                tqdm.write(f"  {status} {r['arquivo']} — {r['status']}")
                imprimir_resultado_documento(r)

    metricas_recursos = ctx_exec.monitor.close() if ctx_exec.monitor else None
    ctx_exec.monitor = None

    # Relatório final
    resumo = resumo_lote(resultados)
    ok = len(resumo["concluidos"])
    pulados = len(resumo["pulados"])
    revisao = len(resumo["revisao"])
    incompletos = len(resumo["incompletos"])
    erros = revisao + incompletos
    partes_processadas = sum(int(r.get("chunks", 0)) for r in resultados if status_ok(r["status"]))
    duracao = time.perf_counter() - inicio_execucao
    custo_estimado = estimar_custo_openai(args.modelo_embedding, ctx_execucao=ctx_exec)

    log_dir = args.logs
    log_dir.mkdir(parents=True, exist_ok=True)
    registro_execucao = {
        "data": datetime.now().isoformat(timespec="seconds"), "modo": args.modo,
        "documentos": [{"arquivo": r["arquivo"], "status": r["status"],
                        "estado_integridade": r.get("estado_integridade"), "chunks": r.get("chunks", 0)}
                       for r in resultados],
        "modelos": {"leitura": f"{args.provedor_leitura}:{modelo_leitura}",
                    "ficha": f"{args.provedor_ficha}:{modelo_ficha}"},
        "metricas_etapas": list(ctx_exec.metricas_etapas),
        "metricas_recursos": metricas_recursos,
        "custos_openai_estimados_usd": round(custo_estimado, 8) if custo_estimado is not None else None,
    }
    with (log_dir / "roer-integridade.jsonl").open("a", encoding="utf-8") as arquivo_log:
        arquivo_log.write(json.dumps(registro_execucao, ensure_ascii=False) + "\n")

    print(f"\n{'─'*50}")
    print(f"✅ Concluídos: {ok}  ⚠️  Revisão: {revisao}  ❌ Incompletos: {incompletos}  ⏭️  Pulados: {pulados}")
    if resumo["problemas"]:
        imprimir_resumo_lote(resultados)
    print(f"🧩 Partes processadas: {partes_processadas}")
    print(f"📁 Leituras salvas em: {pasta_leituras.resolve()}")
    print(f"📁 Fichas salvas em: {pasta_saida.resolve()}")
    print("🧠 Memória conceitual: desativada no roer.py")
    print(f"⏱️  Tempo total: {int(duracao // 60)}m {int(duracao % 60)}s")

    uso_exec = ctx_exec.uso_openai
    if uso_exec["chamadas_texto"] or uso_exec["chamadas_embedding"]:
        print(
            f"🌐 OpenAI: {uso_exec['chamadas_texto']} chamada(s) de texto + "
            f"{uso_exec['chamadas_embedding']} de embeddings"
        )
        print(
            f"🔢 Tokens: entrada {uso_exec['tokens_entrada']} | "
            f"saída {uso_exec['tokens_saida']} | embeddings {uso_exec['tokens_embedding']}"
        )
        if custo_estimado is None:
            print("💵 Custo estimado: indisponível para um dos modelos escolhidos")
        else:
            print(f"💵 Custo estimado: US$ {custo_estimado:.6f}")

        registro_uso = {
            "tipo_registro": "resumo_derivado", "execucao_id": ctx_exec.execucao_id,
            "eventos": ctx_exec.log_eventos_uso.name, "falhas_registro_uso": ctx_exec.falhas_registro_uso,
            "data": datetime.now().isoformat(timespec="seconds"),
            "modo": args.modo,
            "documentos_processados": ok,
            "partes_processadas": partes_processadas,
            "duracao_segundos": round(duracao, 2),
            "provedor_leitura": args.provedor_leitura,
            "modelo_leitura": modelo_leitura,
            "provedor_ficha": args.provedor_ficha,
            "modelo_ficha": modelo_ficha,
            "provedor_embedding": args.provedor_embedding,
            "modelo_embedding": args.modelo_embedding,
            **uso_exec,
            "custo_estimado_usd": round(custo_estimado, 8) if custo_estimado is not None else None,
            "metricas_recursos": metricas_recursos,
        }
        anexar_jsonl(log_dir / "uso-openai.jsonl", registro_uso)
        print(f"🧾 Uso registrado em: {(log_dir / 'uso-openai.jsonl').resolve()}")

    problemas = [r for r in resultados if r.get("estado_integridade") in {"incompleto", "requer_revisao"}]
    if problemas:
        print("\nDocumentos que exigem atenção:")
        for r in problemas:
            causa = r.get("causa") or r.get("status")
            print(f"  • {r['arquivo']}: {r.get('estado_integridade')} — {causa}")
        print("Repita o mesmo comando para retomar; etapas válidas do cache serão reutilizadas.")


    return int(bool(erros or ctx_exec.falhas_registro_uso))


if __name__ == "__main__":
    raise SystemExit(main())
