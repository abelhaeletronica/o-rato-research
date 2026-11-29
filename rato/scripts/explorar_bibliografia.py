"""Exploração bibliográfica externa, experimental e somente leitura.

O módulo consulta identificadores já confirmados no Rato e não grava no
SQLite, no corpus ou em qualquer camada de embeddings.  A função pública
``explorar_bibliografia`` retorna um dicionário serializável, mantendo
separadas resolução, referências, citantes e trabalhos relacionados.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import requests


OPENALEX = "https://api.openalex.org"
CROSSREF = "https://api.crossref.org/works"
RequestJSON = Callable[[str, dict[str, Any] | None], dict[str, Any]]


def _normalizar(texto: str | None) -> str:
    texto = unicodedata.normalize("NFKD", texto or "")
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", texto.lower()).strip()


def _get_json(session: requests.Session, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    response = session.get(url, params=params, timeout=20)
    response.raise_for_status()
    return response.json()


def _doi_rows(conn: sqlite3.Connection, obra_id: int, confiancas: tuple[str, ...]) -> list[dict[str, Any]]:
    marks = ",".join("?" for _ in confiancas)
    return [dict(row) for row in conn.execute(
        f"""SELECT * FROM obra_identificadores
            WHERE obra_id = ? AND tipo = 'doi' AND status = 'ativo'
              AND papel = 'proprio' AND confianca IN ({marks})
            ORDER BY CASE WHEN confianca = 'A' THEN 0 ELSE 1 END, id""",
        (obra_id, *confiancas),
    ).fetchall()]


def _obra_info(conn: sqlite3.Connection, obra_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT id, rato_id FROM obras WHERE id = ?", (obra_id,)).fetchone()
    return dict(row) if row else {"id": obra_id, "rato_id": None}


def _origem_metadata(conn: sqlite3.Connection, identificador: dict[str, Any]) -> dict[str, Any]:
    doc_id = identificador.get("documento_origem_id")
    if not doc_id:
        return {}
    row = conn.execute("SELECT titulo, tipo, meta_json FROM documentos WHERE id = ?", (doc_id,)).fetchone()
    if not row:
        return {}
    result = {"titulo": row[0], "tipo": row[1]}
    try:
        meta = json.loads(row[2] or "{}")
        if isinstance(meta, dict):
            result.update({k: meta.get(k) for k in ("autores", "ano") if meta.get(k) is not None})
    except (TypeError, json.JSONDecodeError):
        pass
    return result


def _validar_correspondencia(
    identificador: dict[str, Any],
    origem: dict[str, Any],
    externo: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    doi_match = (identificador.get("valor_normalizado") or "").lower() == (externo.get("doi") or "").lower()
    titulo_local = _normalizar(origem.get("titulo"))
    titulo_ext = _normalizar(externo.get("titulo"))
    titulo_score = difflib.SequenceMatcher(None, titulo_local, titulo_ext).ratio() if titulo_local and titulo_ext else None
    tipo_match = None
    if origem.get("tipo") and externo.get("tipo"):
        tipo_match = _normalizar(str(origem["tipo"])) == _normalizar(str(externo["tipo"]))
    ano_match = None
    if origem.get("ano") and externo.get("ano"):
        try:
            ano_match = abs(int(origem["ano"]) - int(externo["ano"])) <= 1
        except (TypeError, ValueError):
            ano_match = False
    detalhes = {
        "doi": doi_match,
        "titulo_score": round(titulo_score, 3) if titulo_score is not None else None,
        "tipo": tipo_match,
        "ano": ano_match,
        "autores_comparados": bool(origem.get("autores") and externo.get("autores")),
        "origem_rato": origem,
    }
    if not doi_match:
        return "C", detalhes
    if titulo_score is not None and titulo_score < 0.65:
        return "C", detalhes
    if ano_match is False:
        return "B", detalhes
    if titulo_score is None or titulo_score >= 0.85:
        return "A", detalhes
    return "B", detalhes


def _openalex_metadata(data: dict[str, Any]) -> dict[str, Any]:
    authors = [
        (a.get("author") or {}).get("display_name")
        for a in data.get("authorships", [])
        if (a.get("author") or {}).get("display_name")
    ]
    source = ((data.get("primary_location") or {}).get("source") or {})
    topics = data.get("topics") or []
    concepts = data.get("concepts") or []
    return {
        "openalex_id": data.get("id"),
        "titulo": data.get("title"),
        "autores": authors,
        "ano": data.get("publication_year"),
        "venue": source.get("display_name"),
        "doi": (data.get("doi") or "").removeprefix("https://doi.org/").lower() or None,
        "tipo": data.get("type"),
        "topics": [{k: x.get(k) for k in ("id", "display_name", "score") if x.get(k)} for x in topics],
        "fields": [{k: x.get(k) for k in ("id", "display_name") if x.get(k)} for x in concepts],
        "referencias_total": len(data.get("referenced_works") or []),
        "citantes_total": data.get("cited_by_count"),
        "related_total": len(data.get("related_works") or []),
        "_referenced_ids": data.get("referenced_works") or [],
        "_related_ids": data.get("related_works") or [],
    }


def _crossref_metadata(data: dict[str, Any]) -> dict[str, Any]:
    msg = data.get("message") or {}
    authors = [a.get("given", "") + (" " if a.get("given") else "") + a.get("family", "") for a in msg.get("author", [])]
    return {
        "openalex_id": None,
        "titulo": (msg.get("title") or [None])[0],
        "autores": [a.strip() for a in authors if a.strip()],
        "ano": ((msg.get("published-print") or msg.get("published-online") or {}).get("date-parts") or [[None]])[0][0],
        "venue": (msg.get("container-title") or [None])[0],
        "doi": (msg.get("DOI") or "").lower() or None,
        "tipo": msg.get("type"),
        "topics": [],
        "fields": [],
        "referencias_total": len(msg.get("reference") or []),
        "citantes_total": None,
        "related_total": None,
        "_referenced_ids": [],
        "_related_ids": [],
    }


def _correspondencia(conn: sqlite3.Connection, work: dict[str, Any]) -> dict[str, Any]:
    doi = (work.get("doi") or "").lower()
    if doi:
        row = conn.execute(
            """SELECT obra_id, tipo, valor_normalizado FROM obra_identificadores
               WHERE status = 'ativo' AND valor_normalizado = ?""", (doi,)
        ).fetchone()
        if row:
            return {"status": "IN", "obra_id": row[0], "criterio": "identificador externo confirmado"}

    titulo = _normalizar(work.get("titulo"))
    if not titulo:
        return {"status": "OUT", "criterio": "sem identificador ou título comparável"}
    candidatos = []
    for row in conn.execute("SELECT id, titulo FROM documentos WHERE titulo IS NOT NULL"):
        score = difflib.SequenceMatcher(None, titulo, _normalizar(row[1])).ratio()
        if score >= 0.90:
            candidatos.append((score, row[0]))
    if len(candidatos) == 1:
        return {"status": "AMB", "documento_id": candidatos[0][1], "criterio": "título; autor não disponível para confirmação"}
    return {"status": "AMB" if candidatos else "OUT", "criterio": "título candidato" if candidatos else "sem correspondência confirmada"}


def _limpar_work(work: dict[str, Any], conn: sqlite3.Connection, relacao: str) -> dict[str, Any]:
    result = {k: v for k, v in work.items() if not k.startswith("_")}
    result["relacao"] = relacao
    result["provedor_relacao"] = "OpenAlex"
    result["presenca_corpus"] = _correspondencia(conn, work)
    return result


def _expandir_openalex(
    metadata: dict[str, Any],
    conn: sqlite3.Connection,
    request_json: RequestJSON,
    limite_referencias: int,
    limite_citantes: int,
    limite_related: int,
    avisos: list[str],
) -> dict[str, Any]:
    result: dict[str, Any] = {"referencias": [], "citantes": [], "related_works": []}
    for key, ids, limit, label in (
        ("referencias", metadata.get("_referenced_ids", []), limite_referencias, "cita"),
        ("related_works", metadata.get("_related_ids", []), limite_related, "related_work_openalex"),
    ):
        for work_id in ids[:limit]:
            try:
                result[key].append(_limpar_work(_openalex_metadata(request_json(f"{OPENALEX}/works/{work_id.rsplit('/', 1)[-1]}", None)), conn, label))
            except Exception as exc:
                avisos.append(f"falha ao obter {label} {work_id}: {exc}")
    openalex_id = (metadata.get("openalex_id") or "").rsplit("/", 1)[-1]
    if openalex_id:
        try:
            data = request_json(f"{OPENALEX}/works", {"filter": f"cites:{openalex_id}", "per-page": limite_citantes})
            result["citantes"] = [_limpar_work(_openalex_metadata(x), conn, "citado_por") for x in data.get("results", [])[:limite_citantes]]
            result["citantes_total"] = data.get("meta", {}).get("count", metadata.get("citantes_total"))
        except Exception as exc:
            avisos.append(f"falha ao obter citantes: {exc}")
    result["referencias_total"] = metadata.get("referencias_total")
    result["related_total"] = metadata.get("related_total")
    return result


def explorar_bibliografia(
    obra_id: int,
    db_path: str | Path = "rato/biblioteca_referencias.sqlite",
    *,
    limite_referencias: int = 20,
    limite_citantes: int = 20,
    limite_related: int = 10,
    confiancas: tuple[str, ...] = ("A", "B"),
    request_json: RequestJSON | None = None,
) -> dict[str, Any]:
    """Consulta OpenAlex/Crossref sem executar qualquer escrita persistente."""
    conn = sqlite3.connect(f"file:{Path(db_path).resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        info = _obra_info(conn, obra_id)
        identificadores = _doi_rows(conn, obra_id, confiancas)
        result: dict[str, Any] = {
            "obra_do_rato": {"obra_id": obra_id, "rato_id": info.get("rato_id")},
            "identificador_usado": None,
            "resolucao_externa": None,
            "metadados": None,
            "validacao_correspondencia": None,
            "referencias": [],
            "citantes": [],
            "related_works": [],
            "topics_fields": [],
            "avisos": [],
        }
        if not identificadores:
            result["avisos"].append("identificador externo não disponível")
            return result

        doi_row = identificadores[0]
        doi = doi_row["valor_normalizado"]
        origem_metadata = _origem_metadata(conn, doi_row)
        result["identificador_usado"] = {"tipo": "doi", "valor": doi, "origem": "obra_identificadores", "confianca": doi_row["confianca"]}
        session = requests.Session()
        getter = request_json or (lambda url, params=None: _get_json(session, url, params))
        metadata: dict[str, Any] | None = None
        method = None
        try:
            metadata = _openalex_metadata(getter(f"{OPENALEX}/works/{quote('https://doi.org/' + doi, safe='')}", None))
            method = "openalex_direto"
        except Exception as exc:
            result["avisos"].append(f"OpenAlex direto indisponível: {exc}")
        if metadata is None:
            try:
                metadata = _crossref_metadata(getter(f"{CROSSREF}/{quote(doi, safe='')}", None))
                method = "crossref"
            except Exception as exc:
                result["avisos"].append(f"Crossref indisponível: {exc}")
        if metadata is not None and not metadata.get("openalex_id"):
            try:
                title = metadata.get("titulo") or ""
                params = {"search": title, "per-page": 5}
                candidates = getter(f"{OPENALEX}/works", params).get("results", [])
                for candidate in candidates:
                    candidate_meta = _openalex_metadata(candidate)
                    if candidate_meta.get("doi") == doi:
                        metadata = candidate_meta
                        method = "crossref_then_openalex_titulo_autores_ano"
                        break
            except Exception as exc:
                result["avisos"].append(f"nova tentativa OpenAlex falhou: {exc}")

        if metadata is None:
            result["resolucao_externa"] = {"provedor": None, "metodo": None, "confianca": "D"}
            return result

        score, validacao = _validar_correspondencia(doi_row, origem_metadata, metadata)
        result["resolucao_externa"] = {"provedor": "OpenAlex" if metadata.get("openalex_id") else "Crossref", "metodo": method, "confianca": score}
        result["metadados"] = {k: v for k, v in metadata.items() if not k.startswith("_")}
        result["validacao_correspondencia"] = validacao
        result["topics_fields"] = [{"rotulo": "topic", "provedor": "OpenAlex", **x} for x in metadata.get("topics", [])] + [{"rotulo": "field", "provedor": "OpenAlex", **x} for x in metadata.get("fields", [])]
        if score in {"A", "B"} and metadata.get("openalex_id"):
            expanded = _expandir_openalex(metadata, conn, getter, limite_referencias, limite_citantes, limite_related, result["avisos"])
            result.update(expanded)
        return result
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Exploração bibliográfica externa somente leitura")
    parser.add_argument("--obra-id", type=int, required=True)
    parser.add_argument("--db", type=Path, default=Path("rato/biblioteca_referencias.sqlite"))
    parser.add_argument("--referencias", type=int, default=20)
    parser.add_argument("--citantes", type=int, default=20)
    parser.add_argument("--related", type=int, default=10)
    args = parser.parse_args()
    print(json.dumps(explorar_bibliografia(args.obra_id, args.db, limite_referencias=args.referencias, limite_citantes=args.citantes, limite_related=args.related), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
