"""Leitores históricos para auditar índices antigos nos testes de migração."""
from __future__ import annotations

from datetime import datetime
from typing import Callable
import hashlib
import json
import re
import sqlite3
from pathlib import Path

import farejar
from config_rato import REPO_ROOT
from banco_rato import (
    ESPACO_VETORIAL_SQLITE, bloqueio_indice, chunks_indexados, conectar_indice_textual,
    substituir_chunks_documento, validar_identidade_existente,
)
from identidade_operacional import criar_obra, validar_papel
from config_rato import indexacao_permitida
from documentos_rato import hash_corpo_indexado as hash_texto
from config_rato import (
    EMBEDDINGS_DIR_PADRAO, SQLITE_BUSCA_PADRAO as DB_PADRAO, ficheiro_regular,
    leitura_do_jsonl, memoria_do_percurso, raiz_da_base_ativa,
)
from config_rato import pertence_ao_corpus
from documentos_rato import gravar_texto, extrair_frontmatter, hash_corpo_indexado
from embeddings_store import bloquear_jsonl, identidade, validar_vetor
from embeddings_store import preparar_texto_leitura_embedding
from farejar import arquivos_jsonl, cosine, enriquecer_resultado_identidade, natureza_elegivel


def _vetor_indexado(bruto, dimensoes=None):
    try:
        vetor = json.loads(bruto) if bruto is not None else None
        validar_vetor(vetor, dimensoes if dimensoes is not None else
                      (len(vetor) if isinstance(vetor, list) else 0))
        return vetor
    except (ValueError, TypeError, OverflowError):
        return None


def buscar_semantica(conn: sqlite3.Connection, consulta: str, modelo: str, limite: int) -> list[dict]:
    vetor = farejar.embedding_ollama(consulta, modelo)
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

def carregar_chunks_jsonl(embeddings_dir: Path, conn: sqlite3.Connection | None = None) -> list[dict]:
    """Carrega chunks previamente indexados em .embeddings/*.jsonl."""
    if not embeddings_dir.exists():
        return []

    chunks: list[dict] = []
    # No índice ativo, um JSONL só é recuperável se a leitura que vetoriza
    # (fichas/leituras-brutas/LEITURA_<nome>.md) pertencer ao corpus atual; o
    # caminho histórico da fonte, gravado no item, não decide.
    raiz = raiz_da_base_ativa(Path.cwd() / DB_PADRAO)
    if raiz is not None and not (Path.cwd() / embeddings_dir).absolute().is_relative_to(
            (raiz / EMBEDDINGS_DIR_PADRAO).absolute()):
        raiz = None
    hashes_fontes_migradas: dict[str, tuple[str, str]] = {}
    for caminho_jsonl in arquivos_jsonl(embeddings_dir):
        migrado = caminho_jsonl.parent.name == ".sqlite-migracao"
        if raiz is not None and not migrado and not ficheiro_regular(raiz, leitura_do_jsonl(caminho_jsonl)):
            continue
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
                        if migrado:
                            if raiz is None or conn is None:
                                continue
                            from embeddings_store import validar_chunk_sqlite_migrado
                            try:
                                if not validar_chunk_sqlite_migrado(conn, raiz, item, hashes_fontes_migradas):
                                    continue
                            except (OSError, sqlite3.Error, ValueError):
                                continue
                        # Normalize common field names produced by roer.py and other tools
                        # prefer 'caminho' but keep 'arquivo' for backward compatibility
                        if "arquivo" in item and "caminho" not in item:
                            item["caminho"] = item.get("arquivo")
                        # Ensure we always have a reference to which jsonl file it came from
                        item["arquivo_jsonl"] = str(caminho_jsonl)
                        item["linha_jsonl"] = numero_linha
                        if not migrado and item.get("tipo") == "leitura-bruta":
                            item["caminho_leitura"] = leitura_do_jsonl(caminho_jsonl)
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


def buscar_semantica_jsonl(
    embeddings_dir: Path,
    consulta: str,
    modelo: str,
    limite: int,
    provedor: str = "ollama",
    conn: sqlite3.Connection | None = None,
    vetor_consulta: list[float] | None = None,
    categoria: str = "interpretativo",
    incluir_memoria: bool = False,
    natureza_busca: str = "todas",
    filtrar_habituais: bool = False,
) -> list[dict]:
    vetor = vetor_consulta if vetor_consulta is not None else farejar.gerar_embedding(consulta, provedor, modelo)
    if not vetor:
        return []

    chunks = carregar_chunks_jsonl(embeddings_dir, conn)
    resultados: list[dict] = []
    raiz_ativa = raiz_da_base_ativa(Path.cwd() / DB_PADRAO)
    if raiz_ativa is not None and not (Path.cwd() / embeddings_dir).absolute().is_relative_to(
            (raiz_ativa / EMBEDDINGS_DIR_PADRAO).absolute()):
        raiz_ativa = None
    leituras_validadas = {}
    for item in chunks:
        # Os JSONL históricos podiam apontar para a obra em vez da leitura.
        # Na base ativa, só admitir a identidade textual verificável da leitura.
        if raiz_ativa is not None and item.get("origem_registro") != "chunk_sqlite_migrado":
            if conn is None:
                continue
            try:
                caminho_leitura = validar_leitura_vetorizada(item, raiz_ativa, conn, leituras_validadas)
            except (OSError, sqlite3.Error, ValueError):
                continue
            if caminho_leitura is None:
                continue
            item = dict(item, caminho_leitura=caminho_leitura)
        if item.get("categoria_embedding") not in ((None, "interpretativo") if categoria == "interpretativo" else ("documental",)):
            continue
        if (item.get("origem_registro") == "chunk_sqlite_migrado"
                and not incluir_memoria and memoria_do_percurso(item.get("caminho", ""))):
            continue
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
                "doc_uid": item.get("doc_uid"),
                "deriva_de_documento_id": item.get("deriva_de_documento_id"),
                "origem_registro": item.get("origem_registro"),
                "origem_chunk_sqlite": item.get("origem_chunk_sqlite"),
                "natureza_documental": item.get("natureza_documental", "leitura"),
                "texto_sha256": item.get("texto_sha256"),
                "papel": item.get("papel", "leitura"),
                "modelo_embedding": modelo_item or "",
                "provedor_embedding": provedor_item or "",
                "categoria_embedding": categoria,
                "caminho_leitura": item.get("caminho_leitura"),
                "leitura_sha256": (item.get("fonte_sha256")
                    if item.get("origem_registro") == "chunk_sqlite_migrado"
                    and item.get("natureza_documental") == "leitura" else item.get("leitura_sha256")),
                "fonte_sha256": (None if item.get("origem_registro") == "chunk_sqlite_migrado"
                    and item.get("natureza_documental") == "leitura" else item.get("fonte_sha256")),
                "espaco_vetorial": f"{provedor_item or provedor}:{modelo_item or modelo}",
                "score": score,
                "origem_busca": "semantica",
            })
        )

    if natureza_busca != "todas" or filtrar_habituais:
        elegiveis = {}
        filtrados = []
        for r in resultados:
            chave = (r.get("documento_id"), r.get("doc_uid"), r.get("caminho"))
            if chave not in elegiveis:
                elegiveis[chave] = natureza_elegivel(conn, r, natureza_busca)
            if elegiveis[chave]:
                filtrados.append(r)
        resultados = filtrados
    ordenados = sorted(resultados, key=lambda r: r["score"], reverse=True)[:limite]
    return [{**item, "rank_origem": i} for i, item in enumerate(ordenados, 1)]


def preparar_leitura_aprovada(raiz: Path, db: Path, leitura: Path) -> tuple[dict, list[str]]:
    """Reconstrói partes de uma leitura publicada, usando vínculos P6 e SQLite."""
    raiz = raiz.resolve()
    rel = leitura.resolve().relative_to(raiz) if leitura.is_absolute() else leitura
    if (rel.parent.as_posix() != "fichas/leituras-brutas" or not pertence_ao_corpus(rel)
            or not ficheiro_regular(raiz, rel)):
        raise ValueError("Leitura bruta atual do corpus exigida")
    bruto = (raiz / rel).read_bytes()
    meta, corpo = extrair_frontmatter(bruto.decode("utf-8"))
    conn = sqlite3.connect(f"file:{db.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT d.id AS leitura_id,p.estado_sha256 AS leitura_hash,d.obra_id,d.deriva_de_documento_id,"
            "l.doc_uid AS leitura_uid,p.natureza AS leitura_natureza,"
            "s.caminho AS fonte_caminho,s.hash AS fonte_hash,s.id AS fonte_id,"
            "sl.doc_uid AS fonte_uid,sp.natureza AS fonte_natureza,sp.rato_id "
            "FROM documentos d JOIN p6_linhas l ON l.documento_id=d.id AND l.papel_linha='atual' "
            "JOIN p6_documentos p ON p.doc_uid=l.doc_uid "
            "JOIN documentos s ON s.id=d.deriva_de_documento_id "
            "JOIN p6_linhas sl ON sl.documento_id=s.id AND sl.papel_linha='atual' "
            "JOIN p6_documentos sp ON sp.doc_uid=sl.doc_uid "
            "WHERE d.caminho=? AND p.localizacao_estado='presente' "
            "AND sp.localizacao_estado='presente' AND sp.caminho_atual=s.caminho",
            (str(rel),),
        ).fetchone()
        if (row is None or row["leitura_natureza"] != "leitura"
                or row["fonte_natureza"] != "markdown_fonte"
                or Path(row["fonte_caminho"]).parent.as_posix() != "textos-limpos"
                or not ficheiro_regular(raiz, row["fonte_caminho"])
                or not conn.execute(
                    "SELECT 1 FROM p6_relacoes WHERE origem_uid=? AND tipo='deriva_de' AND alvo_uid=?",
                    (row["leitura_uid"], row["fonte_uid"]),
                ).fetchone()):
            raise ValueError("Identidade ou proveniência P6 da leitura não confirmada")
        fonte = raiz / row["fonte_caminho"]
        if (hash_corpo_indexado(corpo) != row["leitura_hash"]
                or hash_corpo_indexado(extrair_frontmatter(fonte.read_text(encoding="utf-8"))[1]) != row["fonte_hash"]
                or meta.get("fonte-sha256") not in (None, hashlib.sha256(fonte.read_bytes()).hexdigest())
                or meta.get("fonte-doc") not in (None, row["fonte_uid"])):
            raise ValueError("Hash ou vínculo material da leitura divergente")
        marcas = list(re.finditer(r"(?m)^## Parte (\d+)[ \t]*$", corpo))
        partes = []
        for i, marca in enumerate(marcas):
            if int(marca.group(1)) != i + 1:
                raise ValueError("Partes da leitura fora de sequência")
            fim = marcas[i + 1].start() if i + 1 < len(marcas) else len(corpo)
            trecho = corpo[marca.end():fim].strip()
            trecho = re.sub(r"\n\s*---\s*$", "", trecho).strip()
            if not trecho:
                raise ValueError("Parte vazia na leitura")
            partes.append(trecho)
        if not partes or (meta.get("chunks-processados") is not None
                          and meta["chunks-processados"] != len(partes)):
            raise ValueError("Número de partes da leitura divergente")
        doc = {"caminho": fonte, "titulo": meta.get("titulo") or fonte.stem,
               "rato_id": row["rato_id"], "obra_id": row["obra_id"],
               "documento_id": row["leitura_id"],
               "deriva_de_documento_id": row["fonte_id"], "doc_uid": row["leitura_uid"],
               "leitura_caminho": raiz / rel, "leitura_sha256": hashlib.sha256(bruto).hexdigest()}
        return doc, partes
    finally:
        conn.close()


def diagnosticar_leitura_interpretativa(doc: dict, partes: list[str], pasta: Path,
                                       modelo: str = "bge-m3", provedor: str = "ollama") -> dict:
    arquivo = pasta / f"{Path(doc['caminho']).stem}.jsonl"
    fonte_sha = hashlib.sha256(Path(doc["caminho"]).read_bytes()).hexdigest()
    existentes = []
    if arquivo.is_file():
        existentes = [json.loads(linha) for linha in arquivo.read_text(encoding="utf-8").splitlines() if linha.strip()]
    presentes = 0
    for r in existentes:
        parte = r.get("parte")
        origem = r.get("provedor_embedding") or ("ollama" if r.get("modelo_embedding") == "bge-m3" else None)
        if (type(parte) is int and 1 <= parte <= len(partes)
                and (origem, r.get("modelo_embedding")) == (provedor, modelo)
                and r.get("texto") == preparar_texto_leitura_embedding(partes[parte - 1])
                and r.get("fonte_sha256", fonte_sha) == fonte_sha
                and r.get("leitura_sha256", doc.get("leitura_sha256")) == doc.get("leitura_sha256")
                and r.get("doc_uid", doc.get("doc_uid")) == doc.get("doc_uid")):
            vetor = r.get("embedding")
            validar_vetor(vetor, len(vetor) if isinstance(vetor, list) else 0)
            presentes += 1
    return {"destino": str(arquivo), "partes": len(partes), "presentes": presentes,
            "pendentes": len(partes) - presentes, "registros_existentes": len(existentes)}


def validar_leitura_vetorizada(registro, raiz, conn, cache):
    """Valida o formato interpretativo atual antes de admitir um vetor na busca."""
    raiz = Path(raiz).resolve()
    uid = registro.get("doc_uid")
    if (registro.get("tipo") != "leitura-bruta" or not uid
            or registro.get("documento_id") is None
            or not registro.get("leitura_sha256") or not registro.get("fonte_sha256")):
        return None
    if uid not in cache:
        linha = conn.execute("""SELECT d.caminho FROM documentos d
            JOIN p6_linhas l ON l.documento_id=d.id AND l.papel_linha='atual'
            JOIN p6_documentos p ON p.doc_uid=l.doc_uid
            WHERE p.doc_uid=? AND p.natureza='leitura' AND p.localizacao_estado='presente'
            AND p.habitual=1 AND p.experimental=0""", (uid,)).fetchone()
        if not linha:
            cache[uid] = None
        else:
            try:
                doc, partes = preparar_leitura_aprovada(
                    raiz, raiz / "rato/biblioteca_referencias.sqlite", Path(linha[0]))
                cache[uid] = (doc, partes, hashlib.sha256(Path(doc["caminho"]).read_bytes()).hexdigest())
            except (ValueError, OSError, sqlite3.Error):
                cache[uid] = None
    preparado = cache[uid]
    if not preparado:
        return None
    doc, partes, fonte_sha = preparado
    parte = registro.get("parte")
    fonte = Path(doc["caminho"])
    caminho = Path(registro.get("caminho") or "")
    caminho = caminho if caminho.is_absolute() else raiz / caminho
    if (registro["documento_id"] != doc["documento_id"] or caminho.resolve() != fonte.resolve()
            or registro.get("deriva_de_documento_id") != doc["deriva_de_documento_id"]
            or registro["leitura_sha256"] != doc["leitura_sha256"]
            or registro["fonte_sha256"] != fonte_sha
            or type(parte) is not int or not 1 <= parte <= len(partes)
            or registro.get("texto") != preparar_texto_leitura_embedding(partes[parte-1])):
        return None
    try:
        identidade(registro)
        validar_vetor(registro.get("embedding"), 1024)
    except ValueError:
        return None
    return str(Path(doc["leitura_caminho"]).relative_to(raiz))


def vetorizar_leituras_interpretativas(
    doc: dict, leituras: list[str], pasta: Path, modelo: str, provedor: str,
    gerar: Callable[[list[str], str, str], list[list[float]]], *,
    caminho_origem: str, data: str | None = None,
    validar_origem: Callable[[str, Path], bool] | None = None,
    incremental: bool = False,
) -> Path:
    """Grava o formato histórico de leituras do Roer e preserva outros perfis."""
    if not leituras or provedor not in {"ollama", "openai"} or not modelo:
        raise ValueError("Leituras, provedor e modelo são obrigatórios")
    fonte = Path(doc["caminho"])
    if not caminho_origem:
        raise ValueError("Origem da leitura indisponível")
    fonte_sha = hashlib.sha256(fonte.read_bytes()).hexdigest() if fonte.is_file() else None
    leitura_caminho = doc.get("leitura_caminho")
    leitura_sha = doc.get("leitura_sha256")
    saida = pasta / f"{fonte.stem}.jsonl"
    instante = data or datetime.now().strftime("%Y-%m-%d")
    preparados = []
    for parte, leitura in enumerate(leituras, 1):
        texto = preparar_texto_leitura_embedding(leitura)
        registro = {
            "caminho": caminho_origem, "titulo": doc["titulo"], "parte": parte,
            "tipo": "leitura-bruta", "provedor_embedding": provedor,
            "modelo_embedding": modelo, "data_indexacao": instante, "texto": texto,
            "texto_hash": hashlib.md5(leitura.encode()).hexdigest(),
            "texto_embedding_hash": hashlib.md5(texto.encode()).hexdigest(),
            "texto_embedding_chars": len(texto),
            "texto_truncado_para_embedding": len(texto) < len(leitura.strip()),
            "palavras": len(leitura.split()), "papel": "leitura",
            "categoria_embedding": "interpretativo", "natureza_documental": "leitura",
        }
        if fonte_sha:
            registro["fonte_sha256"] = fonte_sha
        if leitura_sha:
            registro["leitura_sha256"] = leitura_sha
        for campo in ("rato_id", "obra_id", "documento_id", "deriva_de_documento_id", "doc_uid"):
            if doc.get(campo) is not None:
                registro[campo] = doc[campo]
        registro["chunk_id"], registro["texto_sha256"] = identidade(registro)
        preparados.append(registro)
    pasta.mkdir(parents=True, exist_ok=True)
    with bloquear_jsonl(saida):
        dimensoes = None
        existentes: dict[int, dict] = {}
        if saida.is_file():
            for numero, linha in enumerate(saida.read_text(encoding="utf-8").splitlines(), 1):
                anterior = json.loads(linha)
                parte = anterior.get("parte")
                if type(parte) is not int or parte in existentes or parte < 1:
                    raise ValueError(f"Parte inválida ou duplicada no JSONL: {numero}")
                if anterior.get("embeddings_adicionais"):
                    raise RuntimeError("JSONL com embeddings adicionais; revisão necessária antes de atualizar")
                origem = anterior.get("provedor_embedding") or (
                    "ollama" if anterior.get("modelo_embedding") == "bge-m3" else None)
                if (origem, anterior.get("modelo_embedding")) != (provedor, modelo):
                    raise ValueError("JSONL pertence a outro espaço vetorial")
                caminho_anterior = anterior.get("caminho") or anterior.get("arquivo")
                if not (validar_origem(caminho_anterior, fonte) if validar_origem else caminho_anterior == caminho_origem):
                    raise ValueError("JSONL pertence a outra fonte ou não identifica a origem")
                vetor = anterior.get("embedding")
                validar_vetor(vetor, len(vetor) if dimensoes is None and isinstance(vetor, list) else dimensoes or 0)
                dimensoes = len(vetor)
                existentes[parte] = anterior
        if incremental:
            if set(existentes) - {r["parte"] for r in preparados}:
                raise ValueError("JSONL contém partes excedentes; substituição recusada")
            pendentes = []
            for registro in preparados:
                anterior = existentes.get(registro["parte"])
                if anterior is None:
                    pendentes.append(registro)
                elif (anterior.get("texto") != registro["texto"]
                      or anterior.get("texto_hash", registro["texto_hash"]) != registro["texto_hash"]
                      or anterior.get("fonte_sha256", registro.get("fonte_sha256")) != registro.get("fonte_sha256")
                      or anterior.get("leitura_sha256", registro.get("leitura_sha256")) != registro.get("leitura_sha256")
                      or anterior.get("rato_id", registro.get("rato_id")) != registro.get("rato_id")
                      or anterior.get("obra_id", registro.get("obra_id")) != registro.get("obra_id")
                      or anterior.get("doc_uid", registro.get("doc_uid")) != registro.get("doc_uid")
                      or anterior.get("deriva_de_documento_id", registro.get("deriva_de_documento_id"))
                      != registro.get("deriva_de_documento_id")):
                    raise ValueError("Parte existente diverge da leitura")
            if not pendentes:
                return saida
        else:
            pendentes = preparados
        vetores = gerar([r["texto"] for r in pendentes], provedor, modelo)
        if not isinstance(vetores, list) or len(vetores) != len(pendentes):
            raise ValueError("Quantidade de embeddings divergente")
        linhas = []
        for registro, vetor in zip(pendentes, vetores, strict=True):
            validar_vetor(vetor, dimensoes or (len(vetor) if isinstance(vetor, list) else 0))
            dimensoes = len(vetor)
            linhas.append(json.dumps(dict(registro, embedding=vetor), ensure_ascii=False, allow_nan=False) + "\n")
        if fonte_sha and hashlib.sha256(fonte.read_bytes()).hexdigest() != fonte_sha:
            raise RuntimeError("Fonte alterada durante a vetorização")
        if leitura_caminho and leitura_sha and hashlib.sha256(Path(leitura_caminho).read_bytes()).hexdigest() != leitura_sha:
            raise RuntimeError("Leitura alterada durante a vetorização")
        if incremental and saida.is_file():
            gravar_texto(saida, saida.read_text(encoding="utf-8") + "".join(linhas))
        else:
            gravar_texto(saida, "".join(linhas))
    return saida


def caminho_origem_embedding(caminho: Path) -> str:
    try:
        return caminho.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return str(caminho)


def origem_embedding_confere(registrado: str, fonte: Path) -> bool:
    if not registrado:
        return False
    referencia = Path(registrado)
    fonte_real = fonte.resolve()
    if not referencia.is_absolute() and fonte_real.is_relative_to(REPO_ROOT.resolve()):
        referencia = REPO_ROOT / referencia
    return referencia.resolve() == fonte_real


def indexar_chunks_sqlite(doc: dict, chunks: list[str], db_path: Path) -> Path:
    """Reproduz a antiga indexação de recortes para testes de consistência."""
    from roer import ler_arquivo as ler_fonte
    with bloqueio_indice(db_path):
        return _indexar_chunks_sqlite_protegido(doc, chunks, db_path, ler_fonte)


def _indexar_chunks_sqlite_protegido(doc: dict, chunks: list[str], db_path: Path, ler_fonte=None) -> Path:
    """Indexa os chunks originais em SQLite FTS, sem gerar embeddings."""
    caminho_fonte = Path(doc["caminho"])
    from config_rato import raiz_da_base_ativa
    if (indexacao_permitida(caminho_fonte) and raiz_da_base_ativa(db_path) is not None and caminho_fonte.is_file()
            and hash_texto(ler_fonte(caminho_fonte)["corpo"]) != hash_texto(doc.get("corpo", ""))):
        raise RuntimeError("Fonte alterada antes da indexação SQLite; repita a operação")
    if not indexacao_permitida(doc["caminho"]):
        raise ValueError(f"Texto ainda não aprovado; não é indexado: {doc['caminho']}")
    from config_rato import exigir_corpus_na_base_ativa
    exigir_corpus_na_base_ativa(db_path, doc["caminho"])
    conn = conectar_indice_textual(db_path, incluir_aprendizados=False)
    caminho = str(doc["caminho"])
    corpo = doc.get("corpo", "")
    doc_hash = hash_texto(corpo)
    agora = datetime.now().isoformat(timespec="seconds")
    meta = dict(doc.get("meta", {}))
    meta.pop(ESPACO_VETORIAL_SQLITE, None)
    preservar_vetores = False

    identidade_original = {k: doc.get(k) for k in ("obra_id", "rato_id", "papel", "documento_id")}
    try:
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        existente = conn.execute(
            "SELECT id, hash, meta_json, obra_id, papel, deriva_de_documento_id, identidade_status "
            "FROM documentos WHERE caminho = ?",
            (caminho,),
        ).fetchone()
        identidade_declarada = {k: meta.get(k) for k in ("obra_id", "papel", "deriva_de_documento_id")}
        for campo in ("obra_id", "deriva_de_documento_id"):
            if identidade_declarada[campo] is None:
                identidade_declarada[campo] = doc.get(campo)
        if identidade_declarada["papel"] is None and doc.get("papel") not in (None, "outro"):
            identidade_declarada["papel"] = doc["papel"]
        validar_identidade_existente(existente, identidade_declarada)
        if existente and doc.get("rato_id") and existente["obra_id"] is not None:
            vinculada = conn.execute("SELECT rato_id FROM obras WHERE id=?",
                                     (existente["obra_id"],)).fetchone()
            if vinculada is None or vinculada["rato_id"] != doc["rato_id"]:
                raise ValueError("Identidade contraditória entre obra e rato_id")

        if existente:
            documento_id = existente["id"]
            anteriores = chunks_indexados(conn, documento_id)
            identidade_anterior = [(linha["parte"], linha["texto"], linha["hash"]) for linha in anteriores]
            identidade_nova = [(parte, texto, hash_texto(texto))
                               for parte, texto in enumerate(chunks, 1)]
            preservar_vetores = (identidade_anterior == identidade_nova and
                                 any(linha["embedding_json"] is not None for linha in anteriores))
            if preservar_vetores:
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
                    identidade_declarada["obra_id"],
                    validar_papel(identidade_declarada["papel"]) if identidade_declarada["papel"] else None,
                    identidade_declarada["deriva_de_documento_id"],
                    None,
                    documento_id,
                ),
            )
        else:
            obra_id = doc.get("obra_id")
            rato_id = doc.get("rato_id")
            papel = doc.get("papel")
            if obra_id is None:
                anterior = conn.execute("SELECT id FROM obras WHERE rato_id=?", (rato_id,)).fetchone() if rato_id else None
                if anterior:
                    obra_id = anterior["id"]
                else:
                    obra_id, rato_id = criar_obra(conn, rato_id, confirmar=False)
                papel = "fonte_textual"
                identidade_status = "confirmada"
            else:
                row = conn.execute("SELECT rato_id FROM obras WHERE id=?", (obra_id,)).fetchone()
                if row is None or (rato_id is not None and row["rato_id"] != rato_id):
                    raise ValueError("Identidade contraditória entre obra_id e rato_id")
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

        if not preservar_vetores:
            substituir_chunks_documento(
                conn,
                documento_id=documento_id,
                caminho=caminho,
                titulo=doc["titulo"],
                tipo="referencia",
                chunks=chunks,
                hash_fn=hash_texto,
            )

        if raiz_da_base_ativa(db_path) is not None:
            exigir_corpus_na_base_ativa(db_path, caminho_fonte)
            if ler_fonte is None or hash_texto(ler_fonte(caminho_fonte)["corpo"]) != doc_hash:
                raise RuntimeError("Fonte alterada durante a indexação SQLite; repita a operação")
        conn.commit()
    except BaseException:
        conn.rollback()
        for chave, valor in identidade_original.items():
            if valor is None:
                doc.pop(chave, None)
            else:
                doc[chave] = valor
        raise
    finally:
        conn.close()

    return db_path


def preparar_catalogo(banco, *fontes):
    from roer import ler_arquivo
    for fonte in fontes:
        doc = ler_arquivo(fonte)
        indexar_chunks_sqlite(doc, [doc["corpo"]], banco)
