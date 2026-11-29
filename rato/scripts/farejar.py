#!/usr/bin/env python3
"""
Farejar rastros na biblioteca local
===================================

Uso básico:
    python3 rato/scripts/farejar.py indexar --pasta "textos roidos"
    python3 rato/scripts/farejar.py buscar "reparo manutenção cuidado" --busca conceitual
    python3 rato/scripts/farejar.py buscar "argila cuidado" --busca palavras
    python3 rato/scripts/farejar.py buscar "gesto material" --busca hibrida
    python3 rato/scripts/farejar.py conceituar "gesto material" --busca hibrida
    python3 rato/scripts/farejar.py aprender "Jackson: tratar repair como cuidado material, não só sustentabilidade"

Dependências:
    pip install requests pyyaml

O comando buscar apenas retorna rastros.
O comando conceituar usa os rastros para gerar uma ficha conceitual.
Busca conceitual usa embeddings em .embeddings/*.jsonl.
Busca por palavras usa SQLite FTS em rato/biblioteca_referencias.sqlite.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from inferencia_rato import ollama_embeddings_lote, ollama_gerar, openai_embeddings_lote
from openai_responses import gerar_texto
from orcamentos_roer import MODELO_TERRA

import requests

from identidade_operacional import garantir_schema_identidade, mesma_obra_identificada
from i18n_rato import adicionar_argumento_idioma, aplicar_idioma_cli, t


from config_rato import (
    EMBEDDINGS_DIR_PADRAO,
    ENV_FILE_PADRAO,
    OLLAMA_EMBED_LEGACY_URL,
    OLLAMA_EMBED_URL,
    OLLAMA_GENERATE_URL,
    SQLITE_BUSCA_PADRAO as DB_PADRAO,
    TEXTOS_ENTRADA_PADRAO,
    carregar_env_local,
)
from embeddings_store import validar_vetor
from banco_rato import (
    ESPACO_VETORIAL_SQLITE, chunks_indexados,
    conectar_sqlite,
    criar_schema_fts,
    sincronizar_metadados_fts_documento,
    substituir_chunks_documento,
)
from documentos_rato import extrair_frontmatter, montar_markdown

MODELO_EMBEDDING_PADRAO = "bge-m3"
OPENAI_EMBEDDINGS_URL = "https://api.openai.com/v1/embeddings"
CHUNK_MAX_WORDS = 650
CHUNK_OVERLAP = 80

PROMPT_AVALIAR_RELACOES = """\
Você recebeu trechos recuperados por proximidade semântica em uma biblioteca de pesquisa.
Responda diretamente em Markdown. Não inclua cadeia de pensamento.

Consulta do leitor:
"{consulta}"

Sua tarefa NÃO é assumir que os trechos dizem a mesma coisa.
Sua tarefa é comparar cuidadosamente os trechos e avaliar se a proximidade semântica é conceitualmente produtiva.

Regras:
- Diferencie relação textual de inferência do leitor.
- Não atribua a um autor conceitos que aparecem apenas em outro trecho.
- Não force equivalências.
- Se a relação for fraca ou acidental, diga claramente.
- Use os identificadores [Trecho N] para sustentar suas afirmações.
- Prefira formular ressonâncias parciais, tensões e deslocamentos em vez de sínteses totalizantes.

Formato obrigatório:

# Avaliando relações

## Consulta
{consulta}

## Eixo de ressonância
<qual problema, gesto ou campo comum parece aproximar os trechos; cite [Trecho N]>

## Conceitos compartilhados
- <conceito> — <como aparece nos trechos> [Trecho N]

## Ressonâncias parciais
- <conceito/imagem/processo A> ↔ <conceito/imagem/processo B> — <por que ressoam sem serem idênticos> [Trecho N]

## Tensões e diferenças
- <diferença importante entre os trechos> [Trecho N]

## Deslocamentos possíveis para a pesquisa
- Hipótese: <aproximação possível para a pesquisa do leitor>
  Origem: inferência do leitor
  Grau de confiança: <baixo/médio/alto>

## Risco de forçar a relação
<onde a comparação pode exagerar, apagar diferenças ou criar falsa equivalência>

## Perguntas geradas
- <pergunta útil para continuar a pesquisa>

## Trechos mais relevantes
- [Trecho N] <arquivo ou título> — similaridade: <valor>

---
TRECHOS RECUPERADOS:
{trechos}
"""


@dataclass
class Documento:
    caminho: Path
    titulo: str
    tipo: str
    corpo: str
    meta: dict


def conectar(db_path: Path) -> sqlite3.Connection:
    conn = conectar_sqlite(db_path, criar_diretorio=False)
    criar_schema(conn)
    return conn


def criar_schema(conn: sqlite3.Connection) -> None:
    criar_schema_fts(conn, incluir_aprendizados=True)


def extrair_titulo(corpo: str, caminho: Path, meta: dict) -> str:
    for campo in ("titulo", "title"):
        if meta.get(campo):
            return str(meta[campo]).strip()
    for linha in corpo.splitlines():
        linha = linha.strip()
        if linha.startswith("# "):
            return linha[2:].strip()
    return caminho.stem.replace("-", " ").replace("_", " ").title()


def ler_documento(caminho: Path) -> Documento:
    texto = caminho.read_text(encoding="utf-8", errors="replace")
    meta, corpo = extrair_frontmatter(texto)
    tipo = "ficha" if caminho.name.startswith("FICHA_") or caminho.parent.name == "fichas" else "referencia"
    titulo = extrair_titulo(corpo, caminho, meta)
    return Documento(caminho=caminho, titulo=titulo, tipo=tipo, corpo=corpo, meta=meta)


def hash_texto(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def quebrar_em_chunks(texto: str, max_palavras: int = CHUNK_MAX_WORDS) -> list[str]:
    paragrafos = [p.strip() for p in re.split(r"\n{2,}", texto) if p.strip()]
    chunks: list[str] = []
    atual: list[str] = []
    palavras_atual = 0

    for paragrafo in paragrafos:
        palavras = len(paragrafo.split())
        if palavras_atual + palavras > max_palavras and atual:
            chunks.append("\n\n".join(atual))
            overlap = " ".join(" ".join(atual).split()[-CHUNK_OVERLAP:])
            atual = [overlap] if overlap else []
            palavras_atual = len(overlap.split())
        atual.append(paragrafo)
        palavras_atual += palavras

    if atual:
        chunks.append("\n\n".join(atual))
    return chunks or [texto]


def embedding_ollama(texto: str, modelo: str) -> list[float] | None:
    try:
        return ollama_embeddings_lote(
            [texto],
            modelo,
            tentativas=1,
            timeout=600,
            url=OLLAMA_EMBED_URL,
            url_legado=OLLAMA_EMBED_LEGACY_URL,
            post_fn=requests.post,
        )[0]
    except (requests.RequestException, RuntimeError, ValueError):
        return None


def embedding_openai(texto: str, modelo: str) -> list[float] | None:
    if not os.environ.get("OPENAI_API_KEY"):
        print("ERRO ao gerar embedding OpenAI: OPENAI_API_KEY não configurada.")
        return None
    try:
        return openai_embeddings_lote(
            [texto],
            modelo,
            tentativas=1,
            timeout=600,
            url=OPENAI_EMBEDDINGS_URL,
            post_fn=requests.post,
        )[0]
    except RuntimeError as exc:
        print(
            f"ERRO ao gerar embedding OpenAI com {modelo}: "
            f"falha de comunicação ({type(exc.__cause__ or exc).__name__})."
        )
        return None


def gerar_embedding(texto: str, provedor: str, modelo: str) -> list[float] | None:
    if provedor == "openai":
        return embedding_openai(texto, modelo)
    return embedding_ollama(texto, modelo)


def _estado_indexado(conn, caminho):
    documento = conn.execute(
        """
        SELECT id, hash, titulo, tipo, meta_json, obra_id, papel,
               deriva_de_documento_id, identidade_status
          FROM documentos WHERE caminho = ?
        """,
        (str(caminho),),
    ).fetchone()
    return documento, chunks_indexados(conn, documento["id"]) if documento else []


def _vetor_indexado(bruto, dimensoes=None):
    try:
        vetor = json.loads(bruto) if bruto is not None else None
        validar_vetor(vetor, dimensoes if dimensoes is not None else
                      (len(vetor) if isinstance(vetor, list) else 0))
        return vetor
    except (ValueError, TypeError, OverflowError):
        return None


def _preparar_vetores(conn, chunks, anteriores, espaco, modelo):
    if espaco is not None and not isinstance(espaco, dict):
        raise ValueError("Identidade inválida do espaço vetorial SQLite.")
    dimensoes = espaco.get("dimensoes") if espaco else None
    if dimensoes is not None and (type(dimensoes) is not int or dimensoes <= 0):
        raise ValueError("Dimensão inválida do espaço vetorial SQLite.")
    validos = {}
    for linha in anteriores:
        vetor = _vetor_indexado(linha["embedding_json"], dimensoes)
        if vetor is not None:
            validos[(linha["parte"], linha["texto"], linha["hash"])] = vetor
    if validos and (dimensoes is None or (espaco.get("provedor"), espaco.get("modelo")) != ("ollama", modelo)):
        raise ValueError("Não é possível confirmar o mesmo espaço vetorial para os embeddings existentes.")
    faltam = {}
    vetores = []
    for parte, texto in enumerate(chunks, 1):
        vetor = validos.get((parte, texto, hash_texto(texto)))
        if vetor is None:
            if conn.in_transaction:
                raise RuntimeError("A geração de embeddings exige uma conexão sem transação ativa.")
            obtido = embedding_ollama(texto[:6000], modelo)
            try:
                validar_vetor(obtido, dimensoes if dimensoes is not None else
                              (len(obtido) if isinstance(obtido, list) else 0))
            except (ValueError, OverflowError):
                faltam[parte] = None
            else:
                dimensoes = len(obtido)
                vetor = obtido
                faltam[parte] = vetor
        vetores.append(vetor)
    return vetores, faltam, {"provedor": "ollama", "modelo": modelo, "dimensoes": dimensoes}


def inserir_documento(conn: sqlite3.Connection, doc: Documento, modelo_embedding: str | None) -> str:
    doc_hash = hash_texto(doc.corpo)
    existente, anteriores = _estado_indexado(conn, doc.caminho)
    corpo_igual = bool(existente and existente["hash"] == doc_hash and anteriores)
    meta = {chave: valor for chave, valor in doc.meta.items() if chave != ESPACO_VETORIAL_SQLITE}
    meta_anterior = json.loads(existente["meta_json"]) if existente else {}
    espaco = meta_anterior.pop(ESPACO_VETORIAL_SQLITE, None)
    metadados_iguais = bool(
        existente
        and (existente["titulo"], existente["tipo"], meta_anterior) == (doc.titulo, doc.tipo, meta)
        and all(meta.get(campo) is None or existente[campo] == meta[campo]
                for campo in ("obra_id", "papel", "deriva_de_documento_id"))
        and (meta.get("obra_id") is None or existente["identidade_status"] == "confirmada")
    )
    chunks = [linha["texto"] for linha in anteriores] if corpo_igual else quebrar_em_chunks(doc.corpo)
    vetores, faltam = None, {}
    if modelo_embedding and (not corpo_igual or metadados_iguais):
        if corpo_igual and any(linha["parte"] != parte or linha["hash"] != hash_texto(linha["texto"])
                               for parte, linha in enumerate(anteriores, 1)):
            raise RuntimeError("Identidade dos chunks armazenados divergente.")
        vetores, faltam, espaco = _preparar_vetores(conn, chunks, anteriores, espaco, modelo_embedding)
    elif not corpo_igual:
        espaco = None
    if espaco is not None:
        meta[ESPACO_VETORIAL_SQLITE] = espaco
    if corpo_igual and metadados_iguais and not faltam:
        return "pulado"

    conn.execute("SAVEPOINT farejar_doc")
    try:
        if _estado_indexado(conn, doc.caminho) != (existente, anteriores):
            raise RuntimeError("Documento ou chunks alterados durante a preparação; repita a indexação.")
        status = _persistir_documento(conn, doc, doc_hash, existente, corpo_igual,
                                     meta, chunks, vetores, faltam)
        conn.execute("RELEASE SAVEPOINT farejar_doc")
    except BaseException:
        conn.execute("ROLLBACK TO SAVEPOINT farejar_doc")
        conn.execute("RELEASE SAVEPOINT farejar_doc")
        raise
    return "incompleto" if any(vetor is None for vetor in faltam.values()) else status


def _persistir_documento(conn, doc, doc_hash, existente, corpo_igual, meta, chunks, vetores, faltam):
    meta_json = json.dumps(meta, ensure_ascii=False)
    meta_obra_id = doc.meta.get("obra_id")
    meta_papel = doc.meta.get("papel")
    meta_deriva = doc.meta.get("deriva_de_documento_id")
    meta_status = "confirmada" if meta_obra_id is not None else None
    if existente:
        documento_id = existente["id"]
        conn.execute(
            f"""
            UPDATE documentos
               SET titulo = ?, tipo = ?, hash = ?, palavras = ?, meta_json = ?, atualizado_em = ?,
                   obra_id = COALESCE(?, obra_id), papel = COALESCE(?, papel),
                   deriva_de_documento_id = COALESCE(?, deriva_de_documento_id),
                   identidade_status = COALESCE(?, identidade_status)
             WHERE id = ?
            """,
            (
                doc.titulo,
                doc.tipo,
                doc_hash,
                len(doc.corpo.split()),
                meta_json,
                datetime.now().isoformat(timespec="seconds"),
                meta_obra_id, meta_papel, meta_deriva, meta_status,
                documento_id,
            ),
        )
        status = "atualizado"
        if corpo_igual:
            sincronizar_metadados_fts_documento(
                conn,
                documento_id=documento_id,
                titulo=doc.titulo,
                tipo=doc.tipo,
            )
            for parte, vetor in faltam.items():
                if vetor is not None:
                    conn.execute(
                        "UPDATE chunks SET embedding_json = ? WHERE documento_id = ? AND parte = ?",
                        (json.dumps(vetor), documento_id, parte),
                    )
            return status
    else:
        cur = conn.execute(
            """
            INSERT INTO documentos (
                caminho, titulo, tipo, hash, palavras, meta_json, atualizado_em,
                obra_id, papel, deriva_de_documento_id, identidade_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(doc.caminho),
                doc.titulo,
                doc.tipo,
                doc_hash,
                len(doc.corpo.split()),
                meta_json,
                datetime.now().isoformat(timespec="seconds"),
                meta_obra_id, meta_papel or ("ficha" if doc.tipo == "ficha" else "outro"), meta_deriva, meta_status or "legado",
            ),
        )
        documento_id = cur.lastrowid
        status = "indexado"

    preparados = iter(vetores) if vetores is not None else None
    substituir_chunks_documento(
        conn,
        documento_id=documento_id,
        caminho=str(doc.caminho),
        titulo=doc.titulo,
        tipo=doc.tipo,
        chunks=chunks,
        hash_fn=hash_texto,
        embedding_fn=(lambda _: next(preparados)) if preparados is not None else None,
    )

    return status


def arquivos_markdown(pasta: Path) -> list[Path]:
    ignorar = {
        ".cache_indexador",
        ".embeddings",
        ".git",
        "__pycache__",
        "fichas",
        "leituras-brutas",
        "rato",
        "relacoes",
    }
    arquivos = []
    for caminho in pasta.rglob("*.md"):
        if any(parte in ignorar for parte in caminho.parts):
            continue
        arquivos.append(caminho)
    return sorted(arquivos)


def cmd_indexar(args: argparse.Namespace) -> None:
    conn = conectar(args.db)
    arquivos = arquivos_markdown(args.pasta)
    contagem = {"indexado": 0, "atualizado": 0, "pulado": 0, "incompleto": 0, "erro": 0}

    for caminho in arquivos:
        try:
            status = inserir_documento(conn, ler_documento(caminho), args.embedding)
            contagem[status] += 1
            if status == "incompleto":
                print(f"INCOMPLETO {caminho}: índice textual disponível; faltam embeddings.")
        except Exception as exc:
            contagem["erro"] += 1
            print(f"ERRO {caminho}: {exc}")

    conn.commit()
    print(
        f"Indexacao concluida: {contagem['indexado']} novos, "
        f"{contagem['atualizado']} atualizados, {contagem['pulado']} pulados, "
        f"{contagem['incompleto']} incompletos, {contagem['erro']} erros."
    )
    if args.embedding:
        print(f"Embeddings: {args.embedding}")


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def termos_consulta(consulta: str) -> list[str]:
    ignorar = {"com", "das", "dos", "uma", "para", "por", "que", "the", "and", "with"}
    termos = re.findall(r"[\w-]{3,}", consulta.lower(), flags=re.UNICODE)
    return [termo for termo in termos if termo not in ignorar][:12]


def consulta_fts(consulta: str) -> str:
    termos = termos_consulta(consulta)
    if not termos:
        return consulta
    return " OR ".join(f'"{termo}"' for termo in termos)


def buscar_textual(
    conn: sqlite3.Connection,
    consulta: str,
    limite: int,
    *,
    documento_id: int | None = None,
    obra_id: int | None = None,
    papel: str | None = None,
) -> list[dict]:
    filtros = []
    parametros: list[Any] = []
    if documento_id is not None:
        filtros.append("d.id = ?")
        parametros.append(documento_id)
    if obra_id is not None:
        filtros.append("d.obra_id = ?")
        parametros.append(obra_id)
    if papel is not None:
        filtros.append("d.papel = ?")
        parametros.append(papel)
    filtro_sql = (" AND " + " AND ".join(filtros)) if filtros else ""
    try:
        resultados = conn.execute(
            f"""
            SELECT c.id, c.parte, d.id AS documento_id, d.titulo, d.caminho,
                   d.tipo, d.obra_id, o.rato_id, d.papel,
                   d.deriva_de_documento_id, d.identidade_status, c.texto,
                   bm25(chunks_fts) AS score
              FROM chunks_fts
              JOIN chunks c ON c.id = chunks_fts.rowid
              JOIN documentos d ON d.id = c.documento_id
              LEFT JOIN obras o ON o.id = d.obra_id
             WHERE chunks_fts MATCH ?
               {filtro_sql}
             ORDER BY score
             LIMIT ?
            """,
            (consulta_fts(consulta), *parametros, limite),
        ).fetchall()
        if resultados:
            return [
                {
                    **dict(row),
                    "score": 1.0 / posicao,
                    "score_bm25": row["score"],
                    "origem_busca": "textual",
                    "legado": row["obra_id"] is None,
                }
                for posicao, row in enumerate(resultados, start=1)
            ]
    except sqlite3.OperationalError:
        pass

    termos = termos_consulta(consulta)
    if not termos:
        return []
    termos = termos[:8]
    where = " OR ".join(["lower(c.texto) LIKE ?"] * len(termos))
    params = [f"%{termo}%" for termo in termos]
    if filtros:
        where = f"({where}) AND " + " AND ".join(filtros)
        params.extend(parametros)
    resultados = conn.execute(
        f"""
        SELECT c.id, c.parte, d.id AS documento_id, d.titulo, d.caminho,
               d.tipo, d.obra_id, o.rato_id, d.papel,
               d.deriva_de_documento_id, d.identidade_status, c.texto,
               0.0 AS score
          FROM chunks c
          JOIN documentos d ON d.id = c.documento_id
          LEFT JOIN obras o ON o.id = d.obra_id
         WHERE {where}
         LIMIT ?
        """,
        (*params, limite),
    ).fetchall()
    return [
        {
            **dict(row),
            "score": 1.0 / posicao,
            "origem_busca": "textual",
            "legado": row["obra_id"] is None,
        }
        for posicao, row in enumerate(resultados, start=1)
    ]


def enriquecer_resultado_identidade(
    conn: sqlite3.Connection | None, resultado: dict
) -> dict:
    """Completa identidade somente por ``documento_id``.

    Não há fallback por título, stem ou caminho. Sem ``documento_id`` o
    resultado permanece legado e sem identidade operacional.
    """
    item = dict(resultado)
    documento_id = item.get("documento_id")
    if conn is None or documento_id is None:
        item.setdefault("identidade_status", "legado")
        item["legado"] = True
        return item
    row = conn.execute(
        """
        SELECT d.id AS documento_id, d.obra_id, o.rato_id, d.papel,
               d.deriva_de_documento_id, d.caminho, d.tipo,
               d.identidade_status
          FROM documentos d
          LEFT JOIN obras o ON o.id = d.obra_id
         WHERE d.id = ?
        """,
        (documento_id,),
    ).fetchone()
    if row is None:
        item.setdefault("identidade_status", "legado")
        item["legado"] = True
        return item
    for chave in (
        "documento_id", "obra_id", "rato_id", "papel",
        "deriva_de_documento_id", "caminho", "tipo", "identidade_status",
    ):
        if item.get(chave) is None:
            item[chave] = row[chave]
    item["legado"] = item.get("obra_id") is None
    return item


def resolver_fonte_resultado(conn: sqlite3.Connection, resultado: dict) -> dict:
    """Resolve resultado semântico de leitura para fonte textual, sem fallback."""
    documento_id = resultado.get("documento_id")
    if documento_id is None:
        return {**resultado, "proveniencia_status": "fonte não resolvida"}
    leitura = conn.execute(
        "SELECT * FROM documentos WHERE id = ?", (int(documento_id),)
    ).fetchone()
    if leitura is None or leitura["papel"] != "leitura" or leitura["deriva_de_documento_id"] is None:
        return {**resultado, "proveniencia_status": "fonte não resolvida"}
    fonte = conn.execute(
        """
        SELECT d.*, o.rato_id,
               (SELECT COUNT(*) FROM chunks c WHERE c.documento_id = d.id) AS chunks
          FROM documentos d
          LEFT JOIN obras o ON o.id = d.obra_id
         WHERE d.id = ?
        """,
        (leitura["deriva_de_documento_id"],),
    ).fetchone()
    if fonte is None or not mesma_obra_identificada(fonte["obra_id"], leitura["obra_id"]):
        return {**resultado, "proveniencia_status": "obra inconsistente"}
    if fonte["papel"] != "fonte_textual":
        return {**resultado, "proveniencia_status": "fonte não resolvida"}
    if fonte["chunks"] == 0:
        return {**resultado, "proveniencia_status": "fonte sem chunks"}
    return {
        **resultado,
        "proveniencia_status": "resolvida",
        "fonte_documento_id": fonte["id"],
        "fonte_obra_id": fonte["obra_id"],
        "fonte_rato_id": fonte["rato_id"],
        "fonte_caminho": fonte["caminho"],
        "fonte_papel": fonte["papel"],
        "fonte_chunks": fonte["chunks"],
    }


def buscar_fts_da_fonte(conn: sqlite3.Connection, resultado: dict, consulta: str, limite: int = 8) -> dict:
    """Volta ao FTS somente da fonte textual resolvida."""
    resolvido = resolver_fonte_resultado(conn, resultado)
    if resolvido.get("proveniencia_status") != "resolvida":
        return {**resolvido, "resultados_fts": []}
    return {
        **resolvido,
        "resultados_fts": buscar_textual(
            conn, consulta, limite, documento_id=resolvido["fonte_documento_id"]
        ),
    }


def resolver_evidencia_fonte(
    conn: sqlite3.Connection,
    resultado: dict,
    consulta: str,
    limite: int = 8,
) -> dict:
    """Resolve uma pista de leitura e busca evidência apenas na fonte.

    A função é explícita e opt-in: nenhuma busca normal chama esta etapa
    automaticamente.
    """
    return buscar_fts_da_fonte(conn, resultado, consulta, limite)


def buscar_semantica(conn: sqlite3.Connection, consulta: str, modelo: str, limite: int) -> list[dict]:
    vetor = embedding_ollama(consulta, modelo)
    if not vetor:
        return []
    linhas = conn.execute(
        """
        SELECT c.id, c.parte, c.texto, c.embedding_json, d.id AS documento_id,
               d.titulo, d.caminho, d.tipo, d.obra_id, o.rato_id, d.papel,
               d.deriva_de_documento_id, d.identidade_status, d.meta_json
          FROM chunks c
          JOIN documentos d ON d.id = c.documento_id
          LEFT JOIN obras o ON o.id = d.obra_id
         WHERE c.embedding_json IS NOT NULL
        """
    ).fetchall()
    resultados = []
    for linha in linhas:
        espaco = json.loads(linha["meta_json"]).get(ESPACO_VETORIAL_SQLITE)
        if espaco != {"provedor": "ollama", "modelo": modelo, "dimensoes": len(vetor)}:
            continue
        candidato = _vetor_indexado(linha["embedding_json"], len(vetor))
        if candidato is None:
            continue
        score = cosine(vetor, candidato)
        resultados.append(
            {
                **{chave: linha[chave] for chave in linha.keys() if chave != "meta_json"},
                "score": score,
                "origem_busca": "semantica",
                "legado": linha["obra_id"] is None,
            }
        )
    return sorted(resultados, key=lambda r: r["score"], reverse=True)[:limite]


# ==== Funções para .embeddings/*.jsonl ====

def arquivos_jsonl(embeddings_dir: Path) -> list[Path]:
    if embeddings_dir.is_file() and embeddings_dir.suffix == ".jsonl":
        return [embeddings_dir]
    if embeddings_dir.is_dir():
        return sorted(embeddings_dir.rglob("*.jsonl"))
    return []


def carregar_chunks_jsonl(embeddings_dir: Path) -> list[dict]:
    """Carrega chunks previamente indexados em .embeddings/*.jsonl."""
    if not embeddings_dir.exists():
        return []

    chunks: list[dict] = []
    for caminho_jsonl in arquivos_jsonl(embeddings_dir):
        try:
            with caminho_jsonl.open("r", encoding="utf-8") as f:
                for numero_linha, linha in enumerate(f, start=1):
                    linha = linha.strip()
                    if not linha:
                        continue
                    try:
                        item = json.loads(linha)
                    except json.JSONDecodeError:
                        continue
                    if item.get("texto"):
                        # Normalize common field names produced by roer.py and other tools
                        # prefer 'caminho' but keep 'arquivo' for backward compatibility
                        if "arquivo" in item and "caminho" not in item:
                            item["caminho"] = item.get("arquivo")
                        # Ensure we always have a reference to which jsonl file it came from
                        item.setdefault("arquivo_jsonl", str(caminho_jsonl))
                        item.setdefault("linha_jsonl", numero_linha)
                        # Ensure titulo is present
                        item.setdefault("titulo", item.get("titulo") or Path(item.get("caminho", "")).stem)
                        # Normalize parte to int when possible
                        if "parte" in item:
                            try:
                                item["parte"] = int(item["parte"])
                            except Exception:
                                pass
                        else:
                            item["parte"] = item.get("parte", "?")
                        # Normalize embedding key(s)
                        if "embedding" not in item and "embeddings" in item:
                            item["embedding"] = item.get("embeddings")
                        # Ensure modelo_embedding exists
                        item.setdefault("modelo_embedding", item.get("modelo_embedding", ""))
                        chunks.append(item)
        except OSError:
            continue
    return chunks


def buscar_textual_jsonl(
    embeddings_dir: Path,
    consulta: str,
    limite: int,
    conn: sqlite3.Connection | None = None,
) -> list[dict]:
    chunks = carregar_chunks_jsonl(embeddings_dir)
    termos = re.findall(r"[\w-]{3,}", consulta.lower(), flags=re.UNICODE)
    if not termos:
        return []

    resultados: list[dict] = []
    for item in chunks:
        texto = item.get("texto", "")
        texto_lower = texto.lower()
        ocorrencias = sum(texto_lower.count(termo) for termo in termos)
        if ocorrencias > 0:
            resultados.append(
                enriquecer_resultado_identidade(conn, {
                    "titulo": item.get("titulo") or item.get("arquivo") or Path(item.get("arquivo_jsonl", "")).stem,
                    "tipo": item.get("tipo", "jsonl"),
                    "caminho": item.get("caminho") or item.get("arquivo") or item.get("arquivo_jsonl", ""),
                    "arquivo_jsonl": item.get("arquivo_jsonl", ""),
                    "linha_jsonl": item.get("linha_jsonl", ""),
                    "parte": item.get("parte", "?"),
                    "texto": texto,
                    "score": float(ocorrencias),
                    "origem_busca": "textual_jsonl",
                })
            )

    return sorted(resultados, key=lambda r: r["score"], reverse=True)[:limite]


def buscar_semantica_jsonl(
    embeddings_dir: Path,
    consulta: str,
    modelo: str,
    limite: int,
    provedor: str = "ollama",
    conn: sqlite3.Connection | None = None,
) -> list[dict]:
    vetor = gerar_embedding(consulta, provedor, modelo)
    if not vetor:
        return []

    chunks = carregar_chunks_jsonl(embeddings_dir)
    resultados: list[dict] = []
    for item in chunks:
        modelo_item = item.get("modelo_embedding")
        provedor_item = item.get("provedor_embedding")
        embedding = None
        if modelo_item == modelo and (not provedor_item or provedor_item == provedor):
            embedding = item.get("embedding")
        if embedding is None:
            extras = item.get("embeddings_adicionais", {})
            if isinstance(extras, dict):
                candidatos = [valor for chave, valor in extras.items()
                              if chave.startswith(f"{provedor}:{modelo}:") and isinstance(valor, dict)]
                if len(candidatos) == 1:
                    embedding = candidatos[0].get("vetor")
                    modelo_item = modelo
                    provedor_item = provedor
        if not isinstance(embedding, list):
            continue
        score = cosine(vetor, embedding)
        if score <= 0:
            continue
        resultados.append(
            enriquecer_resultado_identidade(conn, {
                "titulo": item.get("titulo") or item.get("arquivo") or Path(item.get("arquivo_jsonl", "")).stem,
                "tipo": item.get("tipo", "jsonl"),
                "caminho": item.get("caminho") or item.get("arquivo") or item.get("arquivo_jsonl", ""),
                "arquivo_jsonl": item.get("arquivo_jsonl", ""),
                "linha_jsonl": item.get("linha_jsonl", ""),
                "parte": item.get("parte", "?"),
                "texto": item.get("texto", ""),
                "rato_id": item.get("rato_id"),
                "obra_id": item.get("obra_id"),
                "documento_id": item.get("documento_id"),
                "papel": item.get("papel", "leitura"),
                "modelo_embedding": modelo_item or "",
                "provedor_embedding": provedor_item or "",
                "score": score,
                "origem_busca": "semantica",
            })
        )

    return sorted(resultados, key=lambda r: r["score"], reverse=True)[:limite]


# ==== Funções para leitura crítica interativa e farejada ====

def limpar_slug(texto: str, limite: int = 70) -> str:
    slug = texto.lower().strip()
    slug = re.sub(r"[^\w\s-]", "", slug, flags=re.UNICODE)
    slug = re.sub(r"[\s_]+", "-", slug)
    slug = re.sub(r"-+", "-", slug).strip("-")
    return slug[:limite].strip("-") or "farejada"


def montar_contexto_para_qwen(resultados: list[dict], max_chars_por_trecho: int = 1400) -> str:
    blocos: list[str] = []
    for i, row in enumerate(resultados, start=1):
        texto = re.sub(r"\s+", " ", row.get("texto", "")).strip()
        if len(texto) > max_chars_por_trecho:
            texto = texto[:max_chars_por_trecho].rstrip() + "..."
        blocos.append(
            f"RASTRO {i}\n"
            f"Busca: {row.get('modo_busca', 'não informado')}\n"
            f"Título: {row.get('titulo', '')}\n"
            f"Arquivo: {row.get('caminho', '')}\n"
            f"Parte: {row.get('parte', '?')}\n"
            f"Tipo: {row.get('tipo', '')}\n"
            f"Pontuações: {formatar_pontuacoes(row)}\n"
            f"Trecho: {texto}"
        )
    return "\n\n---\n\n".join(blocos)


def formatar_pontuacoes(item: dict) -> str:
    partes: list[str] = []
    if "score_conceitual" in item:
        partes.append(f"similaridade={item['score_conceitual']:.4f}")
    if "score_palavras" in item:
        partes.append(f"ranking-textual={item['score_palavras']:.4f}")
    if "score_hibrido" in item and len(partes) > 1:
        partes.append(f"fusão={item['score_hibrido']:.4f}")
    return " · ".join(partes) or f"score={item.get('score', 0):.4f}"


def chamar_qwen(prompt: str, modelo: str, num_predict: int = 3200) -> str:
    try:
        dados = ollama_gerar(
            prompt,
            modelo,
            options={"num_predict": num_predict, "temperature": 0.4},
            timeout=600,
            url=OLLAMA_GENERATE_URL,
        )
    except (requests.RequestException, ValueError) as exc:
        raise RuntimeError(f"ERRO ao chamar o modelo {modelo}: {exc}") from exc
    resposta = str(dados.get("response", "")).strip()
    if not resposta:
        raise RuntimeError(f"ERRO ao chamar o modelo {modelo}: resposta vazia")
    return resposta


def chamar_openai(prompt: str, modelo: str, num_predict: int = 3200, *,
                  operacao: str = "farejar") -> str:
    try:
        resposta = gerar_texto(prompt, modelo, num_predict, operacao=operacao,
                               teto_retentativa=min(num_predict * 2, 12000))
    except RuntimeError as erro:
        raise RuntimeError(f"ERRO ao chamar OpenAI com {modelo}: {erro}") from erro
    if not resposta.strip():
        raise RuntimeError(f"ERRO ao chamar OpenAI com {modelo}: resposta vazia")
    return resposta


def chamar_modelo(prompt: str, provedor: str, modelo: str, num_predict: int = 3200, *,
                  operacao: str = "farejar") -> str:
    if provedor == "openai":
        return chamar_openai(prompt, modelo, num_predict=num_predict, operacao=operacao)
    return chamar_qwen(prompt, modelo, num_predict=num_predict)


def montar_prompt_farejada(consulta: str, resultados: list[dict]) -> str:
    contexto = montar_contexto_para_qwen(resultados)
    return f"""
Você é o Rato, um assistente de pesquisa que transforma buscas em fichas conceituais.
Responda diretamente em Markdown. Não inclua cadeia de pensamento.

Conceito ou consulta do pesquisador:
{consulta}

Rastros encontrados:

{contexto}

Use exclusivamente os rastros encontrados.
Não use conhecimento externo.
Não atribua a um autor conceitos que aparecem apenas em outro trecho.
Não force relações. Quando a conexão for fraca, diga claramente.
Separe com rigor:
- o que os rastros sustentam;
- o que é inferência plausível do leitor;
- o que ainda é especulativo demais.

Gere uma ficha com DUAS CAMADAS: uma conceitual, mais estável, e uma exploratória.

Formato obrigatório:

# Ficha conceitual: {consulta}

## Definição de trabalho
Defina o conceito apenas com base nos rastros. Se os rastros não permitirem uma definição firme, diga isso.

## Evidências no corpus
- [Trecho N] <formulação curta do que o trecho sustenta>

## Trechos fundamentais
- [Trecho N] <frase curta ou paráfrase fiel, sem alongar citação>

## Conceitos vizinhos
- <conceito> — <como aparece ligado ao conceito principal> [Trecho N]

## Usos seguros
- <modo de usar o conceito que os rastros sustentam> [Trecho N]

## Usos arriscados
- <modo de usar que exigiria mais prova, misturaria autores ou extrapolaria os rastros>

## Relações com a pesquisa
- Hipótese: <possível uso na pesquisa do leitor>
  Origem: inferência do leitor
  Grau de confiança: <baixo/médio/alto>

## Exploração

### Mapa dos rastros

- Agrupe os rastros por proximidade conceitual.
- Identifique operadores recorrentes.
- Identifique tensões recorrentes.
- Explique por que esses trechos podem ter sido encontrados para esta consulta.

### Relações produtivas
Que relação conceitual existe entre esses rastros?

### Aproximações reais e falsas ressonâncias
Onde há aproximação real e onde há falsa ressonância?

### O que os rastros sustentam

Liste apenas relações que aparecem diretamente nos trechos.

### O que é inferência plausível

Liste relações que podem ser pensadas a partir dos trechos, mas que já dependem de interpretação.

### O que seria especulativo demais

Liste relações que pareceriam interessantes, mas que os rastros ainda não sustentam suficientemente.

### Hipótese emergente

Uma hipótese de pesquisa que poderia emergir deste conjunto, sem transformar toda precariedade em falta, controle ou dominação se os rastros não exigirem isso.

### Pergunta emergente

Escolha a pergunta mais fértil que surgiu durante sua análise.

### Resposta provisória

Tente responder provisoriamente à pergunta emergente usando apenas os rastros apresentados.

### O que permanece aberto?

Indique onde seria necessário investigar mais.
""".strip()


def salvar_ficha_conceitual(
    consulta: str,
    ficha_conceitual: str,
    avaliacao_relacoes: str,
    resultados: list[dict],
    pasta: Path,
    modelo_hipoteses: str,
    modelo_relacoes: str,
    provedor_hipoteses: str,
    provedor_relacoes: str,
    provedor_embedding: str,
    modelo_embedding: str,
) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    data = datetime.now().strftime("%Y-%m-%d")
    slug = limpar_slug(consulta)
    caminho = pasta / f"CONCEITO_{slug}.md"

    rastros = []
    for i, row in enumerate(resultados, start=1):
        modo_busca = row.get("modo_busca", "não informado")
        rastros.append(
            f"{i}. **{row.get('titulo', '')}** — busca: {modo_busca} · `{row.get('caminho', '')}` · "
            f"Parte {row.get('parte', '?')} · {formatar_pontuacoes(row)}"
        )

    frontmatter = {
        "titulo": consulta,
        "tipo": "ficha-conceitual",
        "data": data,
        "conceito": consulta,
        "camadas": ["conceitual", "exploratoria"],
        "provedor-hipoteses": provedor_hipoteses,
        "modelo-hipoteses": modelo_hipoteses,
        "provedor-relacoes": provedor_relacoes,
        "modelo-relacoes": modelo_relacoes,
        "provedor-embedding": provedor_embedding,
        "modelo-embedding": modelo_embedding,
    }
    corpo = f"""{ficha_conceitual}

## Avaliando relações

{avaliacao_relacoes}

## Rastros usados

{chr(10).join(rastros)}
"""
    conteudo = montar_markdown(frontmatter, corpo)

    caminho.write_text(conteudo, encoding="utf-8")
    return caminho


def buscar_por_modo(args: argparse.Namespace, consulta: str) -> dict[str, list]:
    """Executa busca conceitual, por palavras ou ambas, conforme a CLI."""
    resultados: dict[str, list] = {}
    conn = conectar(args.db) if args.busca in {"conceitual", "palavras", "hibrida"} else None

    try:
        if args.busca in {"conceitual", "hibrida"}:
            resultados["conceitual"] = buscar_semantica_jsonl(
                args.embeddings_dir,
                consulta,
                args.embedding,
                args.limite,
                args.provedor_embedding,
                conn,
            )

        if args.busca in {"palavras", "hibrida"}:
            resultados["palavras"] = buscar_textual(conn, consulta, args.limite)
    finally:
        if conn is not None:
            conn.close()

    return resultados


def buscar_rastros(args: argparse.Namespace, consulta: str) -> tuple[dict[str, list], list[dict]]:
    """Executa a busca e devolve resultados por fonte e ranking final."""
    resultados_por_modo = buscar_por_modo(args, consulta)
    resultados = resultados_para_leitura(resultados_por_modo)[: args.limite]
    return resultados_por_modo, resultados


def linha_para_dict(row) -> dict:
    if isinstance(row, sqlite3.Row):
        return {chave: row[chave] for chave in row.keys()}
    return dict(row)


def resultados_para_leitura(resultados_por_modo: dict[str, list]) -> list[dict]:
    """Funde os rankings e evita repetir o mesmo trecho na busca híbrida."""
    fundidos: dict[tuple[str, str], dict] = {}
    for modo, resultados in resultados_por_modo.items():
        for posicao, row in enumerate(resultados, start=1):
            item = linha_para_dict(row)
            chave = (str(item.get("caminho", "")), str(item.get("parte", "?")))
            if chave not in fundidos:
                fundidos[chave] = {**item, "modos_busca": [], "score_hibrido": 0.0}
            atual = fundidos[chave]
            atual["modos_busca"].append(modo)
            atual[f"score_{modo}"] = item.get("score", 0.0)
            atual["score_hibrido"] += 1.0 / (60 + posicao)
            if modo == "conceitual":
                atual["score"] = item.get("score", 0.0)

    saida = sorted(fundidos.values(), key=lambda item: item["score_hibrido"], reverse=True)
    for item in saida:
        item["modo_busca"] = " + ".join(item.pop("modos_busca"))
        item.setdefault("score", item.get("score_palavras", item["score_hibrido"]))
    return saida


def agrupar_resultados_por_obra(resultados: list[dict]) -> list[dict]:
    """Agrupa apenas para apresentação, sem deduplicar manifestações.

    A ordem dos resultados recebidos é preservada tanto entre obras quanto
    dentro de cada papel documental. Nenhum score é recalculado ou combinado.
    """
    grupos: dict[tuple[str, Any], dict] = {}
    ordem: list[tuple[str, Any]] = []
    for resultado in resultados:
        obra_id = resultado.get("obra_id")
        chave = ("obra", obra_id) if obra_id is not None else ("sem_identidade", None)
        if chave not in grupos:
            grupos[chave] = {
                "obra_id": obra_id,
                "rato_id": resultado.get("rato_id"),
                "titulo": resultado.get("titulo"),
                "identidade_status": (
                    resultado.get("identidade_status")
                    if obra_id is not None else "legado"
                ),
                "manifestacoes": {},
            }
            ordem.append(chave)
        papel = resultado.get("papel") or (
            "sem identidade operacional" if obra_id is None else "outro"
        )
        grupos[chave]["manifestacoes"].setdefault(papel, []).append(resultado)
    return [grupos[chave] for chave in ordem]


def executar_farejada(args: argparse.Namespace, consulta: str, perguntar_salvar: bool) -> None:
    """Busca rastros, gera ficha conceitual com exploração e salva o resultado."""
    print("\nFarejando rastros na biblioteca...\n")
    _, resultados = buscar_rastros(args, consulta)

    if not resultados:
        print("Nenhum resultado encontrado.")
        return

    print("Rastros encontrados:")
    for i, row in enumerate(resultados, start=1):
        print(
            f"{i}. [{row.get('modo_busca', '?')}] {row['titulo']} · "
            f"Parte {row['parte']} · {formatar_pontuacoes(row)}"
        )

    print(f"\nChamando {args.provedor_chat}:{args.modelo_chat} para conceituar e explorar...\n")
    prompt = montar_prompt_farejada(consulta, resultados)
    try:
        ficha_conceitual = chamar_modelo(
            prompt,
            args.provedor_chat,
            args.modelo_chat,
            num_predict=args.max_tokens_hipoteses,
            operacao="farejar.ficha",
        )
    except RuntimeError as erro:
        print(f"\nA ficha conceitual não será salva porque a conceituação falhou:\n- {erro}")
        return

    print("\n" + "=" * 72)
    print("FICHA CONCEITUAL + EXPLORAÇÃO")
    print("=" * 72)
    print(ficha_conceitual)
    print("=" * 72 + "\n")

    print(f"\nChamando {args.provedor_relacoes}:{args.modelo_relacoes} para avaliar relações...\n")
    trechos = formatar_trechos_relacoes(resultados, args.max_chars_relacoes)
    prompt_relacoes = PROMPT_AVALIAR_RELACOES.format(consulta=consulta, trechos=trechos)
    try:
        avaliacao_relacoes = chamar_modelo(
            prompt_relacoes,
            args.provedor_relacoes,
            args.modelo_relacoes,
            num_predict=args.max_tokens_relacoes,
            operacao="farejar.relacoes",
        )
    except RuntimeError as erro:
        print(
            "\nA ficha conceitual não será salva porque a avaliação de relações falhou:\n"
            f"- {erro}"
        )
        return

    print("\n" + "=" * 72)
    print("AVALIANDO RELAÇÕES")
    print("=" * 72)
    print(avaliacao_relacoes)
    print("=" * 72 + "\n")

    if perguntar_salvar:
        salvar = input("Guardar esta ficha conceitual em .md? [s/N] ").strip().lower()
        if salvar not in {"s", "sim", "y", "yes"}:
            print("Ficha conceitual não salva.")
            return

    caminho = salvar_ficha_conceitual(
        consulta,
        ficha_conceitual,
        avaliacao_relacoes,
        resultados,
        args.pasta_saida,
        args.modelo_chat,
        args.modelo_relacoes,
        args.provedor_chat,
        args.provedor_relacoes,
        args.provedor_embedding,
        args.embedding,
    )
    print(f"Ficha conceitual salva em: {caminho}")


def cmd_conceituar_interativo(args: argparse.Namespace) -> None:
    print("Que conceito ou consulta quer conceituar hoje?")
    consulta = input("> ").strip()
    if not consulta:
        print("Nenhuma consulta informada.")
        return
    executar_farejada(args, consulta, perguntar_salvar=True)


def imprimir_resultados(resultados: list, campo_score: str = "score") -> None:
    if not resultados:
        print("Nenhum resultado encontrado.")
        return
    for i, row in enumerate(resultados, start=1):
        texto = re.sub(r"\s+", " ", row["texto"]).strip()
        trecho = texto[:450] + ("..." if len(texto) > 450 else "")
        print(f"\n{i}. {row['titulo']} [{row['tipo']}]")
        print(f"   {row['caminho']} · Parte {row['parte']} · score={row[campo_score]:.4f}")
        print(f"   {trecho}")


def imprimir_resultados_por_modo(resultados_por_modo: dict[str, list]) -> None:
    if not any(resultados_por_modo.values()):
        print("Nenhum resultado encontrado.")
        return

    titulos = {
        "conceitual": "Busca conceitual (embeddings JSONL)",
        "palavras": "Busca por palavras (SQLite FTS)",
    }
    for modo in ("conceitual", "palavras"):
        resultados = resultados_por_modo.get(modo, [])
        if not resultados:
            continue
        print(f"\n== {titulos[modo]} ==")
        imprimir_resultados(resultados)


def imprimir_resultados_agrupados(resultados: list[dict]) -> None:
    """Imprime a visão por obra mantendo cada manifestação separada."""
    grupos = agrupar_resultados_por_obra(resultados)
    if not grupos:
        print("Nenhum resultado encontrado.")
        return
    print("\n== Resultados agrupados por obra ==")
    for grupo in grupos:
        if grupo["obra_id"] is None:
            print("\nSEM IDENTIDADE OPERACIONAL")
        else:
            print(
                f"\nOBRA {grupo['obra_id']}"
                f" · rato_id={grupo.get('rato_id') or 'não informado'}"
            )
        for papel, resultados_papel in grupo["manifestacoes"].items():
            print(f"  [{papel}]")
            for resultado in resultados_papel:
                texto = re.sub(r"\s+", " ", resultado.get("texto", "")).strip()
                trecho = texto[:450] + ("..." if len(texto) > 450 else "")
                print(
                    f"    - documento_id={resultado.get('documento_id')} "
                    f"parte={resultado.get('parte')} "
                    f"{formatar_pontuacoes(resultado)} "
                    f"origem={resultado.get('origem_busca', resultado.get('modo_busca', '?'))}"
                )
                print(f"      {trecho}")


def imprimir_busca_fundida(resultados: list[dict]) -> None:
    if not resultados:
        print("Nenhum resultado encontrado.")
        return
    print("\n== Busca híbrida fundida ==")
    for i, row in enumerate(resultados, start=1):
        texto = re.sub(r"\s+", " ", row["texto"]).strip()
        trecho = texto[:450] + ("..." if len(texto) > 450 else "")
        print(f"\n{i}. {row['titulo']} [{row['modo_busca']}]")
        print(
            f"   {row['caminho']} · Parte {row['parte']} · "
            f"{formatar_pontuacoes(row)}"
        )
        print(f"   {trecho}")


def cmd_buscar(args: argparse.Namespace) -> None:
    if not args.consulta:
        print("Informe uma consulta para buscar rastros.")
        return

    resultados_por_modo, resultados = buscar_rastros(args, args.consulta)
    if getattr(args, "agrupar_por_obra", False):
        imprimir_resultados_agrupados(resultados)
    elif args.busca == "hibrida":
        imprimir_busca_fundida(resultados)
    else:
        imprimir_resultados_por_modo(resultados_por_modo)


def cmd_conceituar(args: argparse.Namespace) -> None:
    if not args.consulta:
        cmd_conceituar_interativo(args)
        return
    executar_farejada(args, args.consulta, perguntar_salvar=False)


def carregar_conceitos_existentes(pasta: Path) -> list[tuple[str, Path]]:
    conceitos: list[tuple[str, Path]] = []
    for caminho in sorted(pasta.glob("CONCEITO_*.md")):
        try:
            texto = caminho.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        meta, corpo = extrair_frontmatter(texto)
        conceito = str(meta.get("conceito") or meta.get("titulo") or "").strip()
        if not conceito:
            for linha in corpo.splitlines():
                match = re.match(r"#\s+Ficha conceitual:\s+(.+)", linha.strip(), flags=re.IGNORECASE)
                if match:
                    conceito = match.group(1).strip()
                    break
        if conceito:
            conceitos.append((conceito, caminho))
    return conceitos


def cmd_atualizar_conceitos(args: argparse.Namespace) -> None:
    conceitos = carregar_conceitos_existentes(args.pasta_conceitos)
    if args.conceitos:
        desejados = {c.lower() for c in args.conceitos}
        conceitos = [
            (conceito, caminho)
            for conceito, caminho in conceitos
            if conceito.lower() in desejados or limpar_slug(conceito).lower() in desejados
        ]

    if not conceitos:
        print(f"Nenhuma ficha conceitual encontrada em {args.pasta_conceitos}.")
        return

    if args.listar:
        for conceito, caminho in conceitos:
            print(f"- {conceito} · {caminho}")
        return

    print(f"Atualizando {len(conceitos)} ficha(s) conceitual(is).\n")
    for indice, (conceito, caminho) in enumerate(conceitos, start=1):
        print(f"[{indice}/{len(conceitos)}] {conceito} · origem: {caminho}")
        executar_farejada(args, conceito, perguntar_salvar=False)


def cmd_aprender(args: argparse.Namespace) -> None:
    conn = conectar(args.db)
    conn.execute(
        "INSERT INTO aprendizados (texto, tags, criado_em) VALUES (?, ?, ?)",
        (args.texto, ",".join(args.tags), datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit()
    print(t("farejar.msg.aprendizado_ok"))


def cmd_aprendizados(args: argparse.Namespace) -> None:
    conn = conectar(args.db)
    rows = conn.execute(
        "SELECT id, texto, tags, criado_em FROM aprendizados ORDER BY id DESC LIMIT ?",
        (args.limite,),
    ).fetchall()
    for row in rows:
        tags = f" · tags: {row['tags']}" if row["tags"] else ""
        print(f"{row['id']}. {row['texto']} ({row['criado_em']}){tags}")


def limitar_texto(texto: str, max_chars: int) -> str:
    texto = re.sub(r"\s+", " ", texto).strip()
    if len(texto) <= max_chars:
        return texto
    return texto[: max_chars - 1].rstrip() + "..."


def metadados_resumidos(item: dict[str, Any]) -> str:
    partes = []
    for chave in ("titulo", "arquivo", "caminho", "documento", "chunk_id", "parte", "pagina", "autor", "year"):
        valor = item.get(chave)
        if valor not in (None, "", []):
            partes.append(f"{chave}: {valor}")
    return "; ".join(partes)


def formatar_trechos_relacoes(resultados: list[dict], max_chars_por_trecho: int) -> str:
    blocos = []
    for i, item in enumerate(resultados, start=1):
        texto = limitar_texto(str(item.get("texto", "")), max_chars_por_trecho)
        titulo = item.get("titulo") or Path(str(item.get("caminho", ""))).stem or "sem titulo"
        blocos.append(
            f"[Trecho {i}]\n"
            f"Titulo/arquivo: {titulo}\n"
            f"Arquivo: {item.get('caminho', item.get('arquivo_jsonl', ''))}\n"
            f"Arquivo JSONL: {item.get('arquivo_jsonl', 'nao informado')}\n"
            f"Linha JSONL: {item.get('linha_jsonl', 'nao informada')}\n"
            f"Parte: {item.get('parte', '?')}\n"
            f"Similaridade: {item.get('score', 0):.4f}\n"
            f"Metadados: {metadados_resumidos(item) or 'nao informado'}\n"
            f"Texto: {texto}"
        )
    return "\n\n---\n\n".join(blocos)


def adicionar_argumentos_busca(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--limite", type=int, default=8)
    parser.add_argument(
        "--busca",
        choices=("conceitual", "palavras", "hibrida"),
        default="conceitual",
        help=t("farejar.cli.busca"),
    )
    parser.add_argument("--embedding", default=MODELO_EMBEDDING_PADRAO, help=t("farejar.cli.emb"))
    parser.add_argument("--provedor-embedding", choices=("ollama", "openai"), default="ollama", help=t("farejar.cli.prov_emb"))
    parser.add_argument("--embeddings-dir", type=Path, default=EMBEDDINGS_DIR_PADRAO, help=t("farejar.cli.emb_dir"))
    parser.add_argument(
        "--agrupar-por-obra",
        action="store_true",
        help=t("farejar.cli.agrupar"),
    )


def adicionar_argumentos_conceituar(parser: argparse.ArgumentParser) -> None:
    adicionar_argumentos_busca(parser)
    parser.add_argument("--provedor-chat", choices=("ollama", "openai"), default="openai", help=t("farejar.cli.prov_chat"))
    parser.add_argument("--modelo-chat", default=MODELO_TERRA, help=t("farejar.cli.mod_chat"))
    parser.add_argument("--provedor-relacoes", choices=("ollama", "openai"), default="openai", help=t("farejar.cli.prov_rel"))
    parser.add_argument("--modelo-relacoes", default=MODELO_TERRA, help=t("farejar.cli.mod_rel"))
    parser.add_argument("--pasta-saida", type=Path, default=Path("fichas/conceitos"), help=t("farejar.cli.pasta_saida"))
    parser.add_argument("--max-chars-relacoes", type=int, default=1600, help=t("farejar.cli.max_chars_rel"))
    parser.add_argument("--max-tokens-hipoteses", type=int, default=4200, help=t("farejar.cli.max_tok_hip"))
    parser.add_argument("--max-tokens-relacoes", type=int, default=5200, help=t("farejar.cli.max_tok_rel"))


def main() -> None:
    aplicar_idioma_cli()
    parser = argparse.ArgumentParser(description=t("farejar.cli.desc"))
    parser.add_argument("--db", type=Path, default=DB_PADRAO, help=t("farejar.cli.db"))
    parser.add_argument("--env-file", type=Path, default=ENV_FILE_PADRAO, help=t("farejar.cli.env_file"))
    adicionar_argumento_idioma(parser)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_indexar = sub.add_parser("indexar", help=t("farejar.cli.cmd_indexar"))
    p_indexar.add_argument("--pasta", type=Path, default=TEXTOS_ENTRADA_PADRAO, help=t("farejar.cli.pasta"))
    p_indexar.add_argument("--embedding", default="", help=t("farejar.cli.emb_modelo", padrao=MODELO_EMBEDDING_PADRAO))
    p_indexar.set_defaults(func=cmd_indexar)

    p_buscar = sub.add_parser("buscar", help=t("farejar.cli.cmd_buscar"))
    p_buscar.add_argument("consulta", nargs="?", default="")
    adicionar_argumentos_busca(p_buscar)
    p_buscar.set_defaults(func=cmd_buscar)

    p_conceituar = sub.add_parser("conceituar", help=t("farejar.cli.cmd_conceituar"))
    p_conceituar.add_argument("consulta", nargs="?", default="")
    adicionar_argumentos_conceituar(p_conceituar)
    p_conceituar.set_defaults(func=cmd_conceituar)

    p_farejar = sub.add_parser("farejar", help=t("farejar.cli.cmd_farejar"))
    p_farejar.add_argument("consulta", nargs="?", default="")
    adicionar_argumentos_conceituar(p_farejar)
    p_farejar.add_argument("--somente-busca", action="store_true", help=t("farejar.cli.somente_busca"))
    p_farejar.set_defaults(func=lambda args: cmd_buscar(args) if args.somente_busca else cmd_conceituar(args))

    p_atualizar = sub.add_parser("atualizar-conceitos", help=t("farejar.cli.cmd_atualizar"))
    p_atualizar.add_argument("conceitos", nargs="*", help=t("farejar.cli.conceitos"))
    p_atualizar.add_argument("--pasta-conceitos", type=Path, default=Path("fichas/conceitos"), help=t("farejar.cli.pasta_conceitos"))
    p_atualizar.add_argument("--listar", action="store_true", help=t("farejar.cli.listar"))
    adicionar_argumentos_conceituar(p_atualizar)
    p_atualizar.set_defaults(func=cmd_atualizar_conceitos)

    p_aprender = sub.add_parser("aprender", help=t("farejar.cli.cmd_aprender"))
    p_aprender.add_argument("texto")
    p_aprender.add_argument("--tags", nargs="*", default=[])
    p_aprender.set_defaults(func=cmd_aprender)

    p_aprend = sub.add_parser("aprendizados", help=t("farejar.cli.cmd_aprendizados"))
    p_aprend.add_argument("--limite", type=int, default=20)
    p_aprend.set_defaults(func=cmd_aprendizados)

    args = parser.parse_args()
    carregar_env_local(args.env_file)
    if args.cmd in {"buscar", "conceituar", "farejar", "atualizar-conceitos"} and args.embeddings_dir == EMBEDDINGS_DIR_PADRAO:
        args.embeddings_dir = args.embeddings_dir / args.provedor_embedding / args.embedding
    args.func(args)


if __name__ == "__main__":
    main()
