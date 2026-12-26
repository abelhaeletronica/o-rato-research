#!/usr/bin/env python3
"""
Farejar rastros na biblioteca local
===================================

Uso básico:
    python3 rato/scripts/farejar.py indexar --pasta "textos-limpos"
    python3 rato/scripts/farejar.py buscar "reparo manutenção cuidado" --busca conceitual
    python3 rato/scripts/farejar.py buscar "argila cuidado" --busca palavras
    python3 rato/scripts/farejar.py buscar "gesto material" --busca hibrida
    python3 rato/scripts/farejar.py conceituar "gesto material" --busca hibrida
    python3 rato/scripts/farejar.py aprender "Jackson: tratar repair como cuidado material, não só sustentabilidade"

Dependências:
    pip install requests pyyaml

O comando buscar apenas retorna rastros.
O comando conceituar usa os rastros para gerar uma ficha conceitual.
Busca conceitual usa os vetores documentais BGE-M3 do Arrumar.
Busca por palavras usa SQLite FTS em rato/biblioteca_referencias.sqlite.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import math
import os
import re
from html import escape
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from fichas_farejar import (consolidar, identificar, referencia, original_verificado,
                            estado_passagem, por_autor, texto_exibido, excerto, trecho_para_modelo, uso_documental, para_leitura,
                            referencias_internas, resultados_ficha, identificador, limpar_slug,
                            nome_farejada, percurso_ficha, publicar_farejada)
from origem_farejar import Verificador, recuperar_trecho_original
from inferencia_rato import ollama_embeddings_lote
from inferencia_farejar import chamar_openai, chamar_qwen
from prompts_farejar import (
    PROMPT_AVALIAR_RELACOES, REGRAS_EVIDENCIA, montar_contexto as montar_contexto_para_qwen,
    montar_prompt_farejada, pedidos_farejada,
)
from ranking_farejar import (
    agrupar_resultados_por_obra, caminho_resultado, combinar_textual_integral,
    formatar_pontuacoes, fundir_por_documento, linha_para_dict, resultados_para_leitura,
    ordenar_busca, primeiros_documentos,
)
from orcamentos_roer import MODELO_TERRA

import requests

from identidade_operacional import garantir_schema_identidade, mesma_obra_identificada
from i18n_rato import adicionar_argumento_idioma, aplicar_idioma_cli, t


from config_rato import (
    EMBEDDINGS_DOCUMENTAIS_DIR_PADRAO,
    ENV_FILE_PADRAO,
    OLLAMA_EMBED_LEGACY_URL,
    OLLAMA_EMBED_URL,
    SQLITE_BUSCA_PADRAO as DB_PADRAO,
    TEXTOS_ENTRADA_PADRAO,
    carregar_env_local,
    arquivo_da_conexao,
    descoberta_permitida,
    ficheiro_regular,
    memoria_do_percurso,
    pertence_ao_corpus, fonte_para_indexacao,
    sql_excluir_memoria,
)
from banco_rato import (
    abrir_indice_leitura, FONTE_APROVADA_SQL,
    conectar_sqlite,
    criar_schema_fts,
    bloqueio_indice,
)
from documentos_rato import (
    DocumentoIndexado, extrair_frontmatter, montar_markdown, partes_leitura_bruta, titulo_documento_indexado,
    ler_documento_indexado, hash_corpo_indexado, quebrar_chunks_textuais,
)

MODELO_EMBEDDING_PADRAO = "bge-m3"
CHUNK_MAX_WORDS = 650
CHUNK_OVERLAP = 80

Documento = DocumentoIndexado


def conectar(db_path: Path) -> sqlite3.Connection:
    conn = conectar_sqlite(db_path, criar_diretorio=False)
    criar_schema(conn)
    return conn


def criar_schema(conn: sqlite3.Connection) -> None:
    criar_schema_fts(conn, incluir_aprendizados=True)


def extrair_titulo(corpo: str, caminho: Path, meta: dict) -> str:
    return titulo_documento_indexado(corpo, caminho, meta)


def ler_documento(caminho: Path) -> Documento:
    return ler_documento_indexado(caminho)


def hash_texto(texto: str) -> str:
    return hash_corpo_indexado(texto)


def quebrar_em_chunks(texto: str, max_palavras: int = CHUNK_MAX_WORDS) -> list[str]:
    return quebrar_chunks_textuais(texto, max_palavras)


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




def gerar_embedding(texto: str, provedor: str, modelo: str) -> list[float] | None:
    if provedor != "ollama":
        raise ValueError(f"Provedor de embeddings não suportado: {provedor}")
    return embedding_ollama(texto, modelo)


def inserir_documento(conn: sqlite3.Connection, doc: Documento, modelo_embedding: str | None) -> str:
    """Compatibilidade de chamada: a manutenção textual pertence ao Arrumar."""
    if modelo_embedding:
        raise ValueError("Embeddings SQLite novos desativados; use arrumar.py para vetorização JSONL")
    from arrumar import inserir_documento as inserir_arrumar
    with bloqueio_indice(arquivo_da_conexao(conn)):
        if doc.caminho.is_file() and ler_documento(doc.caminho).corpo != doc.corpo:
            raise RuntimeError("Fonte alterada durante a preparação; repita a indexação")
        return inserir_arrumar(conn, doc)


def arquivos_markdown(pasta: Path) -> list[Path]:
    fichas_finais = pasta.parts[-2:] == ("fichas", "fichas-finais")
    ignorar = {
        ".cache_indexador",
        ".embeddings",
        ".git",
        "__pycache__",
        "leituras-brutas",
        "rato",
        "relacoes",
    }
    arquivos = []
    if not pasta.is_dir() or pasta.is_symlink():
        return arquivos
    # Descoberta não recursiva e sem links simbólicos (config_rato.DIRETORIOS_DOCUMENTAIS).
    for caminho in pasta.iterdir():
        if caminho.suffix.lower() != ".md" or caminho.is_symlink() or not caminho.is_file():
            continue
        if any(parte in ignorar for parte in caminho.parts) or ("fichas" in caminho.parts and not fichas_finais):
            continue
        if not descoberta_permitida(caminho):
            continue
        arquivos.append(caminho)
    return sorted(arquivos)


def cmd_indexar(args: argparse.Namespace) -> None:
    """Interface histórica exigida por rato-publicar; delega ao Arrumar."""
    if getattr(args, "embedding", None):
        raise ValueError("Embeddings SQLite novos desativados; use arrumar.py para vetorização JSONL")
    from arrumar import indexar_lista_legada
    raiz = Path.cwd()
    if getattr(args, "lista_arquivos", None):
        relativos = json.loads(args.lista_arquivos.read_text(encoding="utf-8"))
        if not isinstance(relativos, list) or any(
            not isinstance(rel, str) or Path(rel).is_absolute() or ".." in Path(rel).parts
            or Path(rel).suffix.lower() != ".md" for rel in relativos
        ):
            raise ValueError("Lista de documentos para indexação inválida")
        arquivos = [Path(rel) for rel in relativos]
    else:
        arquivos = arquivos_markdown(args.pasta)
        arquivos = [p.relative_to(raiz) if p.is_absolute() and p.is_relative_to(raiz) else p
                    for p in arquivos]
    contagem = indexar_lista_legada(raiz, args.db, arquivos,
                                   lista_explicita=bool(getattr(args, "lista_arquivos", None)))
    print(
        f"Indexacao concluida: {contagem['indexado']} novos, "
        f"{contagem['atualizado']} atualizados, {contagem['pulado']} pulados, "
        f"{contagem['incompleto']} incompletos, {contagem['erro']} erros."
    )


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
    limite: int | None,
    *,
    documento_id: int | None = None,
    obra_id: int | None = None,
    papel: str | None = None,
    incluir_memoria: bool = False,
    natureza_busca: str = "todas",
) -> list[dict]:
    from fts_integral_v2 import ativo as integral_ativo
    if integral_ativo(conn):
        return buscar_textual_integral(conn, consulta, limite, documento_id=documento_id,
                                       obra_id=obra_id, papel=papel, incluir_memoria=incluir_memoria,
                                       natureza_busca=natureza_busca)
    if natureza_busca not in ("todas", "originais"):
        raise ValueError("A seleção de natureza exige o índice integral v2.")
    filtros = []
    parametros: list[Any] = []
    if natureza_busca == "originais":
        filtros.append("d.caminho GLOB 'textos-limpos/*.md' AND d.caminho NOT GLOB 'textos-limpos/*/*'")
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='p6_documentos'").fetchone():
            filtros.append(FONTE_APROVADA_SQL)
    if not incluir_memoria:  # memória do percurso: só recuperação explícita
        condicao, valores = sql_excluir_memoria("d.caminho")
        filtros.append(condicao)
        parametros.extend(valores)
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
    motivo_fallback = "fts_sem_resultados"
    try:
        resultados = conn.execute(
            f"""
            SELECT c.id, c.parte, d.id AS documento_id, d.titulo, d.caminho,
                   d.tipo, d.obra_id, o.rato_id, d.papel,
                   d.deriva_de_documento_id, d.identidade_status, c.texto,
                   bm25(passagens_fts) AS score
              FROM passagens_fts
              JOIN chunks c ON c.id = passagens_fts.rowid
              JOIN documentos d ON d.id = c.documento_id
              LEFT JOIN obras o ON o.id = d.obra_id
             WHERE passagens_fts MATCH ?
               {filtro_sql}
             ORDER BY score, c.id LIMIT ?
            """,
            (f"texto : ({consulta_fts(consulta)})", *parametros, max(limite, min(200, limite * 5))),
        ).fetchall()
        if resultados:
            resultados = ordenar_textual_integral(conn, consulta_fts(consulta), resultados)
            return [
                {
                    **dict(row),
                    "score": 1.0 / posicao,
                    "score_bm25": row["score"],
                    "origem_busca": "textual",
                    "legado": row["obra_id"] is None,
                }
                for posicao, row in enumerate(resultados[:limite], start=1)
            ]
    except sqlite3.OperationalError as erro:
        motivo_fallback = "erro_fts"
        import warnings
        warnings.warn(f"Falha na busca FTS de passagens: {erro}", RuntimeWarning)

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
            "recuperacao_lexical": "like_legado",
            "motivo_fallback": motivo_fallback,
            "legado": row["obra_id"] is None,
        }
        for posicao, row in enumerate(resultados, start=1)
    ]


def buscar_textual_integral(conn, consulta, limite, *, documento_id=None, obra_id=None,
                            papel=None, incluir_memoria=False, natureza_busca="todas"):
    """Busca lexical v2 por documento, com excerto literal e identidade explícita."""
    from fts_busca_integral import pontuar, trecho_literal
    filtros, parametros = [], []
    if documento_id is None:
        filtros.extend(["m.experimental=0", "(m.natureza!='markdown_fonte' OR m.aprovado=1)"])
    if not incluir_memoria:
        condicao, valores = sql_excluir_memoria("d.caminho")
        filtros.append(condicao)
        parametros.extend(valores)
    elif documento_id is None:
        condicao, valores = sql_excluir_memoria("d.caminho")
        filtros.append(f"(m.habitual=1 OR NOT ({condicao}))")
        parametros.extend(valores)
    for coluna, valor in (("d.id", documento_id), ("d.obra_id", obra_id), ("d.papel", papel)):
        if valor is not None:
            filtros.append(coluna + "=?")
            parametros.append(valor)
    grupos = {"todas": "habitual", "originais": "fontes_aprovadas",
              "leituras": "leituras", "fichas": "fichas"}
    if natureza_busca not in grupos:
        raise ValueError("Natureza de busca inválida.")
    grupo = ("tudo" if natureza_busca == "todas" and (documento_id is not None or incluir_memoria)
             else grupos[natureza_busca])
    ranking = pontuar(conn, consulta, grupo, filtro=" AND ".join(filtros) or "1",
                      parametros=parametros, limite=limite)
    resultados = []
    for did, score in ranking:
        row = conn.execute("""SELECT d.id AS documento_id,d.titulo,d.caminho,d.tipo,d.obra_id,
            o.rato_id,d.papel,d.deriva_de_documento_id,d.identidade_status,v.doc_uid,
            v.corpo_sha256,v.ficheiro_sha256,m.natureza FROM documentos d
            JOIN documentos_fts_proveniencia v ON v.documento_id=d.id
            JOIN documentos_fts_meta m ON m.documento_id=d.id
            LEFT JOIN obras o ON o.id=d.obra_id WHERE d.id=?""", (did,)).fetchone()
        trecho = trecho_literal(conn, did, consulta)
        if row and trecho:
            resultados.append({**dict(row), **trecho, "id": None, "parte": None,
                "score": 1 / (len(resultados)+1), "score_bm25": score, "origem_busca": "textual",
                "recuperacao_lexical": "fts5_integral",
                "referencia_tipo": "integral_v2", "legado": row["obra_id"] is None})
    return resultados


def ordenar_textual_integral(conn, consulta, passagens):
    """Combina a ordem dos documentos integrais com a localização das passagens."""
    tabelas = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE name IN "
        "('documentos_fts_integral','documentos_fts_proveniencia','p6_linhas','p6_documentos')"
    )}
    if len(tabelas) != 4:
        return passagens
    documentos = conn.execute("""
        SELECT d.id,bm25(documentos_fts_integral) AS score
          FROM documentos_fts_integral
          JOIN documentos_fts_proveniencia v ON v.documento_id=documentos_fts_integral.rowid
          JOIN documentos d ON d.id=v.documento_id
          JOIN p6_linhas l ON l.documento_id=d.id AND l.doc_uid=v.doc_uid
          JOIN p6_documentos p ON p.doc_uid=l.doc_uid
         WHERE documentos_fts_integral MATCH ? AND d.hash=v.corpo_sha256
           AND d.caminho=v.caminho AND p.caminho_atual=d.caminho
           AND p.aprovado_sha256=d.hash AND p.natureza='markdown_fonte'
           AND p.localizacao_estado='presente' AND p.experimental=0 AND p.habitual=1
           AND l.papel_linha='atual'
         ORDER BY score,d.id
    """, (f"texto : ({consulta})",)).fetchall()
    return combinar_textual_integral(passagens, documentos)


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
    if all(conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (tabela,)).fetchone()
           for tabela in ("p6_linhas", "p6_documentos")):
        p6 = conn.execute(
            "SELECT l.doc_uid,p.natureza FROM p6_linhas l "
            "JOIN p6_documentos p ON p.doc_uid=l.doc_uid "
            "WHERE l.documento_id=? AND l.papel_linha='atual'", (documento_id,),
        ).fetchone()
        if p6:
            if item.get("doc_uid") is None:
                item["doc_uid"] = p6[0]
            if item.get("natureza_documental") is None:
                item["natureza_documental"] = p6[1]
    item["legado"] = item.get("obra_id") is None
    return item


def natureza_resultado(item: dict) -> str:
    """Classifica a manifestação pela regra partilhada com o MCP."""
    from natureza_documental import natureza_resultado as classificar
    try:
        markdown = Path(item["caminho"]).read_text(encoding="utf-8")
    except (OSError, KeyError, TypeError):
        markdown = None
    return classificar(item, markdown)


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


def arquivos_jsonl(embeddings_dir: Path) -> list[Path]:
    if embeddings_dir.is_file() and embeddings_dir.suffix == ".jsonl":
        return [embeddings_dir]
    if embeddings_dir.is_dir():
        return sorted(embeddings_dir.rglob("*.jsonl"))
    return []


def natureza_elegivel(conn, item, natureza):
    """Confere a natureza e elegibilidade atuais no P6 antes de limitar o ranking."""
    if conn is None:
        return False
    alvo = {"originais": "markdown_fonte", "leituras": "leitura", "fichas": "ficha"}.get(natureza)
    if natureza != "todas" and alvo is None:
        raise ValueError("Natureza de busca inválida.")
    did = item.get("documento_id")
    if did is not None:
        condicao, valor = "l.documento_id=?", did
    elif item.get("doc_uid"):
        condicao, valor = "p.doc_uid=?", item["doc_uid"]
    else:
        condicao, valor = "d.caminho=?", item.get("caminho", "")
    return conn.execute(
        "SELECT 1 FROM documentos d JOIN p6_linhas l ON l.documento_id=d.id "
        "AND l.papel_linha='atual' JOIN p6_documentos p ON p.doc_uid=l.doc_uid "
        "WHERE " + condicao + " AND (? IS NULL OR p.natureza=?) AND p.habitual=1 AND p.experimental=0 "
        "AND p.natureza IN ('markdown_fonte','leitura','ficha') "
        "AND p.localizacao_estado='presente' "
        "AND (p.natureza!='markdown_fonte' OR p.aprovado_sha256=d.hash)",
        (valor, alvo, alvo),
    ).fetchone() is not None


def buscar_semantica_documental_jsonl(
    embeddings_dir: Path, consulta: str, limite: int | None, *,
    raiz: Path, conn: sqlite3.Connection, modelo: str = "bge-m3",
    vetor_consulta: list[float] | None = None,
    limite_segmento: int | None = None, sobreposicao_segmento: int | None = None,
    filtrar_habituais: bool = False, excluir_fonte: dict | None = None,
    passagens_por_documento: int = 1,
) -> list[dict]:
    """Recupera fontes originais aprovadas; nunca infere identidade por nome.

    Com limite None, conserva os melhores segmentos de cada doc_uid, sem corte global.
    A origem deve continuar presente no corpus e ligada à mesma identidade P6.
    Os JSONL experimentais só entram se o diretório for selecionado explicitamente.
    """
    from config_rato import pertence_ao_corpus, ficheiro_regular
    from documentos_rato import extrair_frontmatter, hash_corpo_indexado
    from embeddings_store import validar_vetor
    sobreposicao_segmento = ((limite_segmento or 512) // 4 if sobreposicao_segmento is None
                             else sobreposicao_segmento)

    arquivos = arquivos_jsonl(embeddings_dir)
    if not arquivos:
        return []
    flexiveis = {a.name.removesuffix("-flexivel-v1.jsonl") for a in arquivos
                 if a.name.endswith("-flexivel-v1.jsonl")}
    from segmentacao_vetorial import POLITICA_FLEXIVEL, LIMITE_FLEXIVEL
    vetor = vetor_consulta if vetor_consulta is not None else gerar_embedding(consulta, "ollama", modelo)
    if not vetor:
        return []
    validar_vetor(vetor, len(vetor))
    fontes: dict[str, tuple[bytes, sqlite3.Row, str, str] | None] = {}
    import heapq
    melhores = {}
    ordem = 0
    resultados = []
    for arquivo in arquivos:
        if arquivo.is_symlink():
            continue
        with arquivo.open(encoding="utf-8") as f:
            for numero, linha in enumerate(f, 1):
                if not linha.strip():
                    continue
                item = json.loads(linha)
                flexivel = limite_segmento is None and item.get("doc_uid") in flexiveis
                corte = LIMITE_FLEXIVEL if flexivel else (limite_segmento or 512)
                sobreposicao = 0 if flexivel else sobreposicao_segmento
                if flexivel and item.get("politica") != POLITICA_FLEXIVEL:
                    continue
                if (item.get("categoria_embedding") != "documental"
                        or item.get("provedor_embedding") != "ollama"
                        or item.get("modelo_embedding") != modelo
                        or item.get("limite_tokens") != corte
                        or item.get("sobreposicao_alvo") != sobreposicao):
                    continue
                rel = Path(item.get("caminho", ""))
                if (not fonte_para_indexacao(rel)
                        or not ficheiro_regular(raiz, rel)):
                    continue
                chave = str(rel)
                if chave not in fontes:
                    row = conn.execute(
                        "SELECT d.id,d.obra_id,p.doc_uid,p.rato_id,p.aprovado_sha256 FROM documentos d "
                        "JOIN p6_linhas l ON l.documento_id=d.id AND l.papel_linha='atual' "
                        "JOIN p6_documentos p ON p.doc_uid=l.doc_uid "
                        "WHERE d.caminho=? AND p.natureza='markdown_fonte' "
                        "AND p.localizacao_estado='presente' AND p.caminho_atual=?"
                        + (" AND p.habitual=1 AND p.experimental=0 AND p.aprovado_sha256=d.hash AND p.estado_sha256=d.hash" if filtrar_habituais else ""),
                        (chave, chave),
                    ).fetchone()
                    if row:
                        bruto = (raiz / rel).read_bytes()
                        meta, corpo = extrair_frontmatter(bruto.decode("utf-8"))
                        titulo = str(meta.get("title") or meta.get("titulo") or rel.stem)
                        fontes[chave] = ((bruto, row, titulo, hashlib.sha256(bruto).hexdigest())
                                         if hash_corpo_indexado(corpo) == row[4] else None)
                    else:
                        fontes[chave] = None
                fonte = fontes[chave]
                if fonte is None:
                    continue
                bruto, identidade_atual, titulo, hash_fonte = fonte
                # Excluir a obra de partida antes do corte, inclusive em acervos
                # onde os segmentos do próprio texto dominam os primeiros lugares.
                if excluir_fonte and any(excluir_fonte.get(k) is not None
                                         and excluir_fonte[k] == identidade_atual[i]
                                         for i, k in enumerate(("documento_id", "obra_id", "doc_uid", "rato_id"))):
                    continue
                documento_id = identidade_atual[0]
                if (item.get("doc_uid") != identidade_atual[2]
                        or item.get("rato_id") not in (None, identidade_atual[3])
                        or item.get("obra_id") not in (None, identidade_atual[1])
                        or hash_fonte != item.get("fonte_sha256")):
                    continue
                inicio, fim = item.get("inicio_fonte_utf8"), item.get("fim_fonte_utf8")
                texto = item.get("texto")
                if (type(inicio) is not int or type(fim) is not int or not isinstance(texto, str)
                        or not (0 <= inicio < fim <= len(bruto))
                        or bruto[inicio:fim] != texto.encode("utf-8")
                        or hashlib.sha256(texto.encode()).hexdigest() != item.get("texto_sha256")):
                    continue
                embedding = item.get("embedding")
                try:
                    validar_vetor(embedding, len(vetor))
                except ValueError:
                    continue
                score = cosine(vetor, embedding)
                if score <= 0:
                    continue
                registro = {
                    "titulo": titulo, "tipo": "fonte_documental",
                    "papel": "fonte_textual",
                    "caminho": chave, "arquivo_jsonl": str(arquivo), "linha_jsonl": numero,
                    "parte": item.get("segmento_id"), "segmento_id": item.get("segmento_id"),
                    "texto": texto, "score": score, "origem_busca": "semantica_documental",
                    "categoria_embedding": "documental", "espaco_vetorial": f"ollama:{modelo}:{corte}:{sobreposicao}",
                    "modelo_embedding": modelo, "provedor_embedding": "ollama",
                    "natureza_documental": item.get("natureza_documental"),
                    "natureza_trecho": item.get("natureza_trecho"),
                    "secao": item.get("secao"),
                    "doc_uid": identidade_atual[2], "rato_id": identidade_atual[3],
                    "obra_id": identidade_atual[1], "documento_id": documento_id,
                    "fonte_sha256": item["fonte_sha256"], "texto_sha256": item["texto_sha256"],
                    "inicio_fonte": item.get("inicio_fonte"), "fim_fonte": item.get("fim_fonte"),
                    "inicio_fonte_utf8": inicio, "fim_fonte_utf8": fim,
                    "politica": item.get("politica"),
                }
                if limite is None:
                    # Escala documental. Não acumular todos os segmentos da biblioteca.
                    uid = registro["doc_uid"]
                    ordem += 1
                    grupo = melhores.setdefault(uid, [])
                    entrada = (score, -ordem, registro)
                    if len(grupo) < passagens_por_documento:
                        heapq.heappush(grupo, entrada)
                    else:
                        heapq.heappushpop(grupo, entrada)
                else:
                    resultados.append(registro)
    if limite is None:
        resultados = [r for grupo in melhores.values() for _, _, r in sorted(grupo, reverse=True)]
    resultados.sort(key=lambda r: r["score"], reverse=True)
    return [{**item, "rank_origem": i} for i, item in enumerate(resultados[:limite], 1)]


# ==== Funções para leitura crítica interativa e farejada ====

def descrever_origem(item):
    ev = item.get("evidencia", {})
    if ev.get("estado") != "verificado":
        return f"{ev.get('estado', 'pista').upper()} · {ev.get('motivo', 'origem não verificada')}"
    aviso = " · vínculo SQLite ausente" if ev.get("vinculo_sqlite") is False else ""
    return (f"{estado_passagem(item).upper()} · {ev['caminho']} · linha {ev['linha']} · "
            f"caracteres [{ev['inicio']}, {ev['fim']}) · {ev['via']}{aviso}")


def chamar_modelo(prompt: str, provedor: str, modelo: str, num_predict: int = 3200, *,
                  operacao: str = "farejar", leitor: bool = False) -> str:
    if provedor == "openai":
        return chamar_openai(prompt, modelo, num_predict=num_predict, operacao=operacao)
    return chamar_qwen(prompt, modelo, num_predict=num_predict, leitor=leitor)


def autor_da_passagem(row: dict, raiz: Path) -> str:
    ev = row.get("evidencia", {})
    if not original_verificado(row):
        return ""
    # Só consultar o caminho que o verificador acabou de validar no corpus.
    texto = (raiz / ev["caminho"]).read_text(encoding="utf-8")
    meta, corpo = extrair_frontmatter(texto)
    arquivo = meta.get("metadados-arquivo")
    arquivo = arquivo if isinstance(arquivo, dict) else {}
    nome = meta.get("author") or meta.get("autor") or arquivo.get("autor")
    if isinstance(nome, list):
        nome = ", ".join(n for n in nome if isinstance(n, str))
    if isinstance(nome, str) and nome.strip():
        return " ".join(nome.split())
    # Um candidato só serve se confirmado numa assinatura isolada após o título.
    candidato = arquivo.get("autor-candidato")
    titulo = meta.get("title")
    if isinstance(candidato, str) and candidato.strip() and isinstance(titulo, str):
        linhas = [l.strip("# ") for l in corpo[:2000].splitlines() if l.strip()]
        for anterior, assinatura in zip(linhas, linhas[1:]):
            if (anterior.casefold() == titulo.casefold()
                    and assinatura.casefold().endswith(" " + candidato.casefold())
                    and 2 <= len(assinatura.split()) <= 8
                    and all(t.replace("-", "").isalpha() for t in assinatura.split())):
                return assinatura
    return ""


def rotulos_ficha(resultados: list[dict]) -> list[str]:
    nomes = [str(r.get("autor_ficha") or r.get("titulo") or "Passagem") for r in resultados]
    return [f"{n} ({i})" if nomes.count(n) > 1 else n for i, n in enumerate(nomes, 1)]


def texto_relacoes(texto: str, nomes: list[str]) -> str:
    def substituir(m):
        i = int(m[1])
        if not 1 <= i <= len(nomes):
            return "(referência não confirmada)"
        nome = nomes[i-1]
        antes = texto[:m.start()].rstrip()
        # Distinguir o autor usado na frase de uma referência após a afirmação.
        if (not antes or antes.endswith((".", "!", "?", "(", "-", "—", ":"))
                or re.search(r"\b(em|de|por|para|segundo|como|embora|enquanto|e|com|entre|que|quando|se|já|mas|conforme)$", antes, re.I)):
            return nome
        if not re.search(r" \(\d+\)$", nome) and antes.endswith(nome.split()[-1]):
            return ""
        return f"({nome})"
    texto = texto.strip()
    saida = re.sub(r"\[trecho\s+(\d+)\]", substituir, texto, flags=re.I)
    return re.sub(r" +([,.;!?])", r"\1", saida)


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
    *, percurso: dict | None = None,
) -> Path:
    data = datetime.now().strftime("%Y-%m-%d")

    rastros = []
    for i, row in enumerate(resultados, start=1):
        modo_busca = row.get("modo_busca", "não informado")
        rastros.append(
            f"[{i}] {referencia(row)} · {modo_busca} · {caminho_resultado(row)} · "
            f"{formatar_pontuacoes(row)}"
        )

        ev = row.get("evidencia", {})
        if "posicao_busca" in row and not percurso:
            rastros.append(f"   - Posição na busca guardada: {row['posicao_busca']}")
        rastros.append(f"   - {descrever_origem(row)}")
        if ev.get("estado") == "verificado":
            rastros.append(f"   - Fonte `{ev['doc_uid']}` · SHA-256 `{ev['fonte_sha256']}`")
            rastros.append(f"   - Trecho literal SHA-256 `{ev['trecho_sha256']}`")
        if ctx := row.get("contexto"):
            rastros.append(f"   - Contexto exibido · linha {ctx['linha']} · caracteres "
                           f"[{ctx['inicio']}, {ctx['fim']}) · SHA-256 {ctx['sha256']}")
        if row.get("hash_bibliografico"):
            rastros.append(f"   - Obra de origem SHA-256 {row['hash_bibliografico']}")
        if row.get("posicoes_busca") and (percurso or len(row["posicoes_busca"]) > 1):
            rastros.append("   - Posições correspondentes: " + ", ".join(map(str, row["posicoes_busca"])))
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
    if percurso:
        frontmatter["percurso"] = percurso
    termos = resultados[0].get("termos_busca") if resultados else None
    if termos and termos != consulta and not percurso:
        frontmatter["consulta"] = termos
    auditoria = escape("\n".join(rastros), quote=False).replace("\n", "<br>")
    corpo = f"""# {consulta}

## Resultados da busca

{resultados_ficha(resultados)}

<details><summary>Conferir a proveniência da busca</summary>
<p>{auditoria}</p>
</details>

{uso_documental(resultados, ficha_conceitual, avaliacao_relacoes)}

## Avaliando as relações

{referencias_internas(ficha_conceitual, resultados)}

{referencias_internas(avaliacao_relacoes, resultados)}
"""
    conteudo = montar_markdown(frontmatter, corpo)

    if percurso:
        return publicar_farejada(pasta, nome_farejada(percurso["ficha"], consulta), conteudo)
    pasta.mkdir(parents=True, exist_ok=True)
    caminho = pasta / f"CONCEITO_{limpar_slug(consulta)}.md"
    caminho.write_text(conteudo, encoding="utf-8")
    return caminho


def buscar_por_modo(args: argparse.Namespace, consulta: str) -> dict[str, list]:
    """Executa busca conceitual, por palavras ou ambas, conforme a CLI."""
    resultados: dict[str, list] = {}
    documental = getattr(args, "escala", "passagens") == "documentos"
    # Na escala documental, ambos os canais votam antes do limite final.
    limite = None if documental else args.limite
    with closing(abrir_indice_leitura(args.db)) as conn:
        if documental and args.busca in ("palavras", "hibrida"):
            from fts_busca_integral import ativo
            if not ativo(conn):
                raise ValueError("A escala documental com BM25 exige o índice integral v2.")
        if args.busca in {"conceitual", "hibrida"}:
            resultados["conceitual"] = buscar_semantica_documental_jsonl(
                getattr(args, "documentais_dir", EMBEDDINGS_DOCUMENTAIS_DIR_PADRAO),
                consulta, limite, raiz=getattr(args, "raiz", Path.cwd()), conn=conn,
                modelo=getattr(args, "modelo_documental", MODELO_EMBEDDING_PADRAO),
                limite_segmento=getattr(args, "limite_documental", None),
                sobreposicao_segmento=getattr(args, "sobreposicao_documental", None),
                filtrar_habituais=True,
                passagens_por_documento=getattr(args, "passagens_por_documento", 1),
            )
        if args.busca in {"palavras", "hibrida"}:
            resultados["palavras"] = buscar_textual(conn, consulta, limite, natureza_busca="originais")
        verificador = Verificador(conn, getattr(args, "raiz", Path.cwd()))
        for itens in resultados.values():
            for item in itens:
                item["evidencia"] = verificador.verificar(item)

    return resultados


def _produto_de_fonte_retirada_p6(conn: sqlite3.Connection, item: dict) -> bool:
    """Oculta interpretações dependentes de Markdown retirado até revisão humana.

    Apenas relações P6 demonstradas entram no filtro; legados sem identidade
    seguem identificados como legados pelos contratos de recuperação existentes.
    """
    if not all(conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone()
               for t in ("p6_linhas", "p6_relacoes", "p6_documentos")):
        return False
    uid = item.get("doc_uid")
    if uid is None and item.get("documento_id") is not None:
        linha = conn.execute("SELECT doc_uid FROM p6_linhas WHERE documento_id=? AND papel_linha='atual'",
                             (item["documento_id"],)).fetchone()
        uid = linha[0] if linha else None
    if uid is None:
        return False
    return conn.execute("""
        WITH RECURSIVE ancestrais(uid) AS (
            SELECT alvo_uid FROM p6_relacoes WHERE origem_uid=? AND tipo='deriva_de'
            UNION
            SELECT r.alvo_uid FROM p6_relacoes r JOIN ancestrais a ON r.origem_uid=a.uid
             WHERE r.tipo='deriva_de'
        )
        SELECT 1 FROM ancestrais a JOIN p6_documentos p ON p.doc_uid=a.uid
         WHERE p.natureza='markdown_fonte'
           AND (p.localizacao_estado!='presente' OR p.caminho_atual NOT LIKE 'textos-limpos/%')
         LIMIT 1
    """, (uid,)).fetchone() is not None


def buscar_rastros(args: argparse.Namespace, consulta: str) -> tuple[dict[str, list], list[dict]]:
    """Executa a busca e devolve resultados por fonte e ranking final."""
    resultados_por_modo = buscar_por_modo(args, consulta)
    resultados = ordenar_busca(resultados_por_modo, getattr(args, "escala", "passagens"), args.limite)
    return resultados_por_modo, resultados


def preparar_passagens(itens, universo, raiz, integrais=False):
    """Consolida as escolhas e revalida o contexto antes dos pedidos da CLI e da Toca."""
    selecionados = consolidar(itens, universo)
    for row in selecionados:
        row["original_integral"] = integrais
        row["autor_ficha"] = autor_da_passagem(row, raiz)
        identificar(row, raiz, row["autor_ficha"])
    return selecionados


def _percurso_cli(args, consulta, resultados):
    """Registra a seleção da CLI no mesmo formato compacto usado pela Toca."""
    origem = getattr(args, "da_busca", None)
    if origem:
        pacote = json.loads(Path(origem).read_text(encoding="utf-8"))
        if pacote.get("memoria"):
            raise ValueError("Uma ficha documental não pode usar a memória do percurso.")
    else:
        pacote = dict(consulta=consulta, busca=args.busca, modalidade="originais",
                      natureza_busca="originais", resultados=resultados)
    universo = pacote["resultados"]
    posicoes = getattr(args, "selecionar", None) or list(range(1, len(resultados) + 1))
    estado = dict(id=identificador(), consulta=pacote["consulta"], busca=pacote["busca"],
                  modalidade=pacote["modalidade"], natureza=pacote.get("natureza_busca", "todas"),
                  limite=getattr(args, "limite", len(universo)), fichas=[], origem=None,
                  total=len(universo), verificados=sum(map(original_verificado, universo)),
                  integrais=args.originais_integrais)
    return percurso_ficha(estado, identificador(), posicoes, None)


def executar_farejada(args: argparse.Namespace, consulta: str, perguntar_salvar: bool,
                      resultados=None) -> None:
    """Busca rastros, gera ficha conceitual com exploração e salva o resultado."""
    if resultados is None:
        print("\nFarejando rastros na biblioteca...\n")
        _, resultados = buscar_rastros(args, consulta)
    if getattr(args, "somente_verificados", False):
        resultados = [r for r in resultados if original_verificado(r)]

    if not resultados:
        print("Nenhuma passagem verificada na seleção." if getattr(args, "somente_verificados", False)
              else "Nenhum resultado encontrado.")
        return

    resultados = preparar_passagens(resultados, resultados, getattr(args, "raiz", Path.cwd()),
                                     getattr(args, "originais_integrais", False))
    print(f"Pergunta de investigação — {consulta}\n")
    print("Resultados da busca")
    for i, row in enumerate(resultados, start=1):
        print(
            f"{i}. [{row.get('modo_busca', '?')}] {row['titulo']} · "
            f"Parte {row['parte']} · {formatar_pontuacoes(row)}"
        )

        print(f"   {descrever_origem(row)}")
    prompt, prompt_relacoes = pedidos_farejada(consulta, resultados, args.max_chars_relacoes)
    if getattr(args, "prever", False):
        print("\n## Pedido de interpretação\n", prompt)
        print("\n## Pedido de avaliação das relações\n", prompt_relacoes)
        return
    print(f"\nChamando {args.provedor_chat}:{args.modelo_chat} para conceituar e explorar...\n")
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
    print("AVALIANDO AS RELAÇÕES")
    print("=" * 72)
    print(ficha_conceitual)
    print("=" * 72 + "\n")

    print(f"\nChamando {args.provedor_relacoes}:{args.modelo_relacoes} para avaliar relações...\n")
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
    print("LIMITES E NOVAS PERGUNTAS")
    print("=" * 72)
    print(avaliacao_relacoes)
    print("=" * 72 + "\n")

    if perguntar_salvar:
        salvar = input("Guardar esta ficha conceitual em .md? [s/N] ").strip().lower()
        if salvar not in {"s", "sim", "y", "yes"}:
            print("Ficha conceitual não salva.")
            return

    percurso = None
    if getattr(args, "cmd", None) == "farejar" and args.pasta_saida == Path("fichas/farejadas"):
        percurso = _percurso_cli(args, consulta, resultados)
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
        percurso=percurso,
    )
    if percurso:
        print(f"\nFicha guardada em: {caminho}")
    else:
        print(f"Ficha conceitual salva em: {caminho}")


def cmd_conceituar_interativo(args: argparse.Namespace) -> None:
    print("Que conceito ou consulta quer conceituar hoje?")
    consulta = input("> ").strip()
    if not consulta:
        print("Nenhuma consulta informada.")
        return
    executar_farejada(args, consulta, perguntar_salvar=True)


def imprimir_evidencia(row):
    print(f"   {descrever_origem(row)}")
    ev = row.get("evidencia", {})
    if ev.get("estado") == "verificado" and ev["texto"] != row["texto"]:
        print("   ↳ " + limitar_texto(ev["texto"], 450))


def imprimir_resultados(resultados: list, campo_score: str = "score") -> None:
    if not resultados:
        print("Nenhum resultado encontrado.")
        return
    for i, row in enumerate(resultados, start=1):
        texto = re.sub(r"\s+", " ", row["texto"]).strip()
        trecho = texto[:450] + ("..." if len(texto) > 450 else "")
        print(f"\n{i}. {row['titulo']} [{natureza_resultado(row)}]")
        local = (f" · offsets {row['inicio_fonte']}–{row['fim_fonte']}"
                 if row.get("inicio_fonte") is not None else "")
        print(f"   {caminho_resultado(row)} · Parte {row['parte']} · score={row[campo_score]:.4f}{local}")
        print(f"   {trecho}")
        imprimir_evidencia(row)


def imprimir_resultados_por_modo(resultados_por_modo: dict[str, list]) -> None:
    if not any(resultados_por_modo.values()):
        print("Nenhum resultado encontrado.")
        return

    titulos = {
        "conceitual": "Busca conceitual (embeddings JSONL)",
        "conceitual_originais": "Originais (ranking documental)",
        "conceitual_leituras": "Leituras (ranking interpretativo)",
        "palavras": "Busca por palavras (SQLite FTS)",
    }
    for modo in ("conceitual_originais", "conceitual_leituras", "conceitual", "palavras"):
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
                print(f"      {natureza_resultado(resultado)} · {caminho_resultado(resultado)}")
                print(f"      {trecho}")
                imprimir_evidencia(resultado)


def imprimir_busca_fundida(resultados: list[dict], *, documentos=False) -> None:
    if not resultados:
        print("Nenhum resultado encontrado.")
        return
    print("\n== Documentos ==" if documentos else "\n== Busca híbrida fundida ==")
    for i, row in enumerate(resultados, start=1):
        texto = re.sub(r"\s+", " ", row["texto"]).strip()
        trecho = texto[:450] + ("..." if len(texto) > 450 else "")
        print(f"\n{i}. {row['titulo']} [{natureza_resultado(row)} · {row['modo_busca']}]")
        unidade = f"Documento {row['doc_uid']}" if documentos else f"Parte {row['parte']}"
        print(
            f"   {caminho_resultado(row)} · {unidade} · "
            f"{formatar_pontuacoes(row)}"
        )
        if documentos:
            print(f"   Recorte principal ({row['canal_principal']})")
        print(f"   {trecho}")
        imprimir_evidencia(row)
        for canal, outro in row.get("recortes_adicionais", {}).items():
            print(f"   Recorte adicional ({canal}) · {outro['texto']}")
            imprimir_evidencia(outro)


def guardar_busca(destino, args, resultados):
    if destino.suffix.lower() != ".json":
        raise ValueError("Use um ficheiro .json novo para guardar a busca")
    pacote = dict(formato="farejar-busca-v1", escala=getattr(args, "escala", "passagens"), consulta=args.consulta, busca=args.busca,
                  provedor_embedding=args.provedor_embedding, embedding=args.embedding,
                  modalidade="originais", natureza_busca="originais", memoria=False,
                  filtrar_habituais=True, resultados=resultados)
    conteudo = json.dumps(pacote, ensure_ascii=False, indent=2, allow_nan=False)
    with destino.open("x", encoding="utf-8") as arquivo:
        arquivo.write(conteudo + "\n")


def retomar_busca(args):
    """Revalida os trechos selecionados sem consultar embeddings ou aceitar provas do JSON."""
    pacote = json.loads(args.da_busca.read_text(encoding="utf-8"))
    if not isinstance(pacote, dict) or pacote.get("formato") != "farejar-busca-v1" or pacote.get("memoria"):
        raise ValueError("Formato incompatível ou busca com memória do percurso")
    itens = pacote.get("resultados")
    if (not isinstance(itens, list) or not all(isinstance(r, dict) for r in itens)
            or not all(isinstance(pacote.get(k), str) for k in ("consulta", "embedding", "provedor_embedding"))):
        raise ValueError("Busca guardada incompleta")
    indices = args.selecionar or list(range(1, len(itens) + 1))
    if len(set(indices)) != len(indices) or any(i < 1 or i > len(itens) for i in indices):
        raise ValueError("Seleção repetida ou fora da lista de resultados")
    resultados = []
    with closing(abrir_indice_leitura(args.db)) as conn:
        verificador = Verificador(conn, args.raiz)
        for i in indices:
            item = itens[i-1]
            natureza = pacote.get("natureza_busca", "todas")
            if (natureza != "todas" or pacote.get("filtrar_habituais")) and not natureza_elegivel(conn, item, natureza):
                raise ValueError(f"A natureza ou elegibilidade do resultado {i} mudou. Repita a busca.")
            if not isinstance(item.get("texto"), str) or not item["texto"].strip() or "titulo" not in item:
                raise ValueError(f"Resultado {i} incompleto")
            rel = caminho_resultado(item)
            if (memoria_do_percurso(rel) or _produto_de_fonte_retirada_p6(conn, item)
                    or not pertence_ao_corpus(rel) or not ficheiro_regular(args.raiz, rel)):
                raise ValueError(f"Resultado {i} indisponível ou fora do corpus de investigação")
            atual = verificador.verificar(item)
            if atual != item.get("evidencia"):
                raise ValueError(f"Proveniência alterada no resultado {i}. Repita a busca.")
            if atual["estado"] != "verificado":
                texto = (args.raiz / rel).read_text(encoding="utf-8")
                if " ".join(item["texto"].split()) not in " ".join(texto.split()):
                    raise ValueError(f"Pista {i} já não confere com o documento")
            if item.get("multivetores"):
                janela = item["multivetores"]["janela"]
                if (atual["estado"] != "verificado" or janela["caminho"] != atual["caminho"]
                        or janela["fonte_sha256"] != atual["fonte_sha256"]
                        or janela.get("doc_uid") != atual.get("doc_uid")):
                    raise ValueError(f"Janela de multivetores {i} sem origem confirmada.")
                bruto = (args.raiz / atual["caminho"]).read_bytes().decode("utf-8")
                a, b = janela["inicio"], janela["fim"]
                if (type(a) is not int or type(b) is not int or not 0 <= a < b <= len(bruto)
                        or hashlib.sha256(bruto.encode()).hexdigest() != janela["fonte_sha256"]
                        or bruto[a:b] != janela["texto"]):
                    raise ValueError(f"Janela de multivetores {i} alterada. Repita a busca.")
                atual = {**atual, "inicio": a, "fim": b, "texto": bruto[a:b],
                         "linha": bruto.count(chr(10), 0, a) + 1,
                         "trecho_sha256": hashlib.sha256(bruto[a:b].encode()).hexdigest(),
                         "via": "janela de multivetores verificada"}
            resultados.append({**item, "evidencia": atual, "posicao_busca": i})
    args.embedding = pacote["embedding"]
    args.provedor_embedding = pacote["provedor_embedding"]
    for item in resultados:
        item["termos_busca"] = pacote["consulta"]
    return getattr(args, "pergunta", None) or pacote["consulta"], resultados


def cmd_original(args):
    leitura = Path("fichas/leituras-brutas") / args.leitura
    if (leitura.parent != Path("fichas/leituras-brutas") or not pertence_ao_corpus(leitura)
            or not ficheiro_regular(args.raiz, leitura)):
        raise ValueError("Indique o nome do Markdown em fichas/leituras-brutas")
    _, corpo = extrair_frontmatter((args.raiz / leitura).read_text(encoding="utf-8"))
    partes = partes_leitura_bruta(corpo)
    if not 1 <= args.parte <= len(partes):
        raise ValueError("Parte inexistente")
    item = dict(caminho=str(leitura), parte=args.parte, texto=partes[args.parte-1])
    with closing(abrir_indice_leitura(args.db)) as conn:
        item["evidencia"] = recuperar_trecho_original(conn, item, raiz=args.raiz)
    print(descrever_origem(item))
    ev = item["evidencia"]
    if not original_verificado(item):
        raise SystemExit(1)
    print(f"SHA-256 do trecho: {ev['trecho_sha256']}\n\n{ev['texto']}")


def cmd_buscar(args: argparse.Namespace) -> None:
    if not args.consulta:
        print("Informe uma consulta para buscar rastros.")
        return

    resultados_por_modo, resultados = buscar_rastros(args, args.consulta)
    destino = getattr(args, "guardar_busca", None)
    if destino:
        guardar_busca(destino, args, resultados)
        print(f"Busca guardada em {destino}")
    if getattr(args, "agrupar_por_obra", False):
        imprimir_resultados_agrupados(resultados)
    elif getattr(args, "escala", "passagens") == "documentos":
        imprimir_busca_fundida(resultados, documentos=True)
    elif args.busca == "hibrida":
        imprimir_busca_fundida(resultados)
    else:
        imprimir_resultados_por_modo(resultados_por_modo)


def cmd_conceituar(args: argparse.Namespace) -> None:
    if getattr(args, "da_busca", None):
        consulta, resultados = retomar_busca(args)
        executar_farejada(args, consulta, perguntar_salvar=False, resultados=resultados)
        return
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
    return montar_contexto_para_qwen(resultados, max_chars_por_trecho)


def adicionar_argumentos_busca(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--escala", choices=("passagens", "documentos"), default="passagens",
                        help="Aplicar o limite a passagens ou a documentos P6 distintos.")
    parser.add_argument("--limite", type=int, default=8)
    parser.add_argument("--raiz", type=Path, default=Path.cwd(), help="Raiz documental para validar fontes originais")
    parser.add_argument(
        "--busca",
        choices=("conceitual", "palavras", "hibrida"),
        default="conceitual",
        help=t("farejar.cli.busca"),
    )
    parser.add_argument("--provedor-embedding", choices=("ollama",), default="ollama", help=argparse.SUPPRESS)
    parser.add_argument("--modalidade-semantica", choices=("originais",), help=argparse.SUPPRESS)
    parser.add_argument("--documentais-dir", type=Path, default=EMBEDDINGS_DOCUMENTAIS_DIR_PADRAO,
                        help="JSONL documentais do Arrumar (seleção explícita para dados experimentais)")
    parser.add_argument("--modelo-documental", "--embedding", dest="embedding", choices=("bge-m3",),
                        default=MODELO_EMBEDDING_PADRAO, help="BGE-M3 local das fontes aprovadas")
    parser.add_argument("--limite-documental", type=int, choices=(256, 512, 1024), default=None,
                        help="Selecionar corte legado. Padrão: flexível, com leitura 512/128 onde ainda não migrado")
    parser.add_argument("--sobreposicao-documental", type=int,
                        help="Sobreposição documental; padrão: 25%% do limite")
    parser.add_argument(
        "--agrupar-por-obra",
        action="store_true",
        help=t("farejar.cli.agrupar"),
    )


def adicionar_argumentos_conceituar(parser: argparse.ArgumentParser) -> None:
    adicionar_argumentos_busca(parser)
    parser.add_argument("--originais-integrais", action="store_true", help="Enviar cada passagem verificada completa nos dois pedidos")
    parser.add_argument("--somente-verificados", action="store_true", help="Excluir pistas antes da geração")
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
    p_indexar.add_argument("--lista-arquivos", type=Path, help=argparse.SUPPRESS)
    p_indexar.set_defaults(func=cmd_indexar)

    p_buscar = sub.add_parser("buscar", help=t("farejar.cli.cmd_buscar"))
    p_buscar.add_argument("consulta", nargs="?", default="")
    adicionar_argumentos_busca(p_buscar)
    p_buscar.add_argument("--guardar-busca", type=Path, help="Guardar resultados e originais em JSON local")
    p_buscar.set_defaults(func=cmd_buscar)

    original = sub.add_parser("original", help="Mostrar a passagem verificada de uma leitura sem chamar modelos")
    original.add_argument("leitura", help="Nome do ficheiro LEITURA_*.md")
    original.add_argument("parte", type=int)
    original.add_argument("--raiz", type=Path, default=Path.cwd())
    original.set_defaults(func=cmd_original)

    p_conceituar = sub.add_parser("conceituar", help=t("farejar.cli.cmd_conceituar"))
    p_conceituar.add_argument("consulta", nargs="?", default="")
    adicionar_argumentos_conceituar(p_conceituar)
    p_conceituar.add_argument("--pergunta", help="Pergunta a investigar com os resultados de --da-busca")
    p_conceituar.add_argument("--da-busca", type=Path, help="Usar uma busca local previamente revista")
    p_conceituar.add_argument("--selecionar", type=int, nargs="+", help="Posições na busca guardada, a partir de 1")
    p_conceituar.add_argument("--prever", action="store_true", help="Mostrar os dois pedidos sem gerar nem guardar a ficha")
    p_conceituar.set_defaults(func=cmd_conceituar)

    p_farejar = sub.add_parser("farejar", help=t("farejar.cli.cmd_farejar"))
    p_farejar.add_argument("consulta", nargs="?", default="")
    adicionar_argumentos_conceituar(p_farejar)
    p_farejar.add_argument("--somente-busca", action="store_true", help=t("farejar.cli.somente_busca"))
    p_farejar.set_defaults(pasta_saida=Path("fichas/farejadas"),
                         func=lambda args: cmd_buscar(args) if args.somente_busca else cmd_conceituar(args))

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
    if args.cmd == "indexar" and args.embedding:
        parser.error("novos embeddings SQLite foram desativados; use arrumar.py para vetorização JSONL")
    if hasattr(args, "escala") and args.limite < 1:
        parser.error("--limite deve ser positivo")
    if getattr(args, "guardar_busca", None) and args.agrupar_por_obra:
        parser.error("Para guardar uma busca use uma lista única, sem agrupamento")
    if getattr(args, "pergunta", None) is not None and (not args.da_busca or not args.pergunta.strip()):
        parser.error("--pergunta requer texto e uma lista guardada com --da-busca")
    if getattr(args, "da_busca", None) and args.consulta:
        parser.error("A consulta já está na busca guardada")
    if getattr(args, "selecionar", None) and not args.da_busca:
        parser.error("--selecionar exige --da-busca")
    if args.cmd != "original" and not (getattr(args, "prever", False) and args.da_busca):
        carregar_env_local(args.env_file)
    try:
        args.func(args)
    except (OSError, ValueError, sqlite3.Error) as erro:
        parser.error(str(erro))


if __name__ == "__main__":
    main()
