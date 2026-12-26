"""Recuperação em dois canais com natureza documental explícita.

- canal textual: passagens indexadas em FTS (fontes, e também fichas/leituras
  indexadas, cada uma com a sua natureza);
- canal semântico: leituras generativas (JSONL), nunca apresentadas como texto
  do autor.

Cada canal conserva a sua pontuação original; não há pontuação combinada.
Os resultados podem ser agrupados pela identidade da fonte (doc_uid) quando a
ligação estiver demonstrada (confirmada ou inferida). Coincidências de
`caminho` ou `parte` nunca fundem resultados. Falhas de um canal, fontes
indisponíveis ou identidades ambíguas produzem avisos, não interrupções.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
from pathlib import Path

from .contrato import normalizar_caminho


AVISO_LEITURA = "Leitura generativa: seleção analítica, não texto do autor."
NIVEIS_AGRUPAVEIS = ("confirmada", "inferida")


def autorizado(caminho: str | None) -> bool:
    """Filtro local por omissão: Markdown relativo, sem componentes ocultos.

    O MCP e o publicador devem passar a sua própria regra (`common.allowed`)
    através do parâmetro `filtro`; a identidade nunca concede acesso.
    """
    if not isinstance(caminho, str) or not caminho.endswith(".md"):
        return False
    try:
        normalizar_caminho(caminho)
    except ValueError:
        return False
    return not any(p.startswith(".") for p in caminho.split("/"))


def abrir_leitura(db: Path) -> sqlite3.Connection:
    """Conexão exclusivamente de leitura (consultas, Toca, MCP).

    `mode=ro` + `query_only`: nenhuma consulta escreve no banco, no registo
    ou nos documentos, nem inscreve identificadores.
    """
    conn = sqlite3.connect(f"file:{Path(db).resolve().as_posix()}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=ON")
    conn.row_factory = sqlite3.Row
    return conn


def _tem_p6(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'p6_linhas'").fetchone() is not None


def buscar_textual(conn: sqlite3.Connection, consulta: str, limite: int = 8, *,
                   incluir_historicos: bool = False, incluir_experimentais: bool = False,
                   incluir_nao_habituais: bool = False, filtro=autorizado) -> tuple[list, list]:
    from fts_busca_integral import ativo, pontuar, trecho_literal
    if ativo(conn):
        permitidos = [r[0] for r in conn.execute(
            """SELECT d.id,d.caminho FROM documentos d JOIN documentos_fts_meta m ON m.documento_id=d.id
               WHERE (? OR m.experimental=0) AND (? OR m.habitual=1)""",
            (incluir_experimentais, incluir_nao_habituais)) if filtro(r[1])]
        if not permitidos:
            return [], []
        cond = "d.id IN (" + ",".join("?" for _ in permitidos) + ")"
        ranking = pontuar(conn, consulta, "tudo", filtro=cond, parametros=permitidos, limite=limite)
        saida = []
        for did, score in ranking:
            r = conn.execute("""SELECT d.caminho,m.natureza,v.doc_uid,m.experimental
                FROM documentos d JOIN documentos_fts_meta m ON m.documento_id=d.id
                JOIN documentos_fts_proveniencia v ON v.documento_id=d.id WHERE d.id=?""", (did,)).fetchone()
            trecho = trecho_literal(conn, did, consulta)
            if r and trecho:
                saida.append(dict(canal="textual", documento_id=did, trecho_id=None, parte_indice=None,
                    caminho=r[0], natureza=r[1], doc_uid=r[2], experimental=bool(r[3]),
                    bm25=score, referencia_tipo="integral_v2", avisos=[], **trecho))
        return saida, []
    avisos = []
    if not _tem_p6(conn):
        avisos.append("Projeção de identidades ausente: resultados sem doc_uid.")
        sql = """SELECT c.id AS trecho_id, c.parte, c.texto, d.id AS documento_id, d.caminho, d.tipo,
                        bm25(passagens_fts) AS bm25, NULL AS doc_uid, NULL AS papel_linha, NULL AS nivel,
                        NULL AS natureza, NULL AS localizacao_estado, 0 AS experimental
                   FROM passagens_fts JOIN chunks c ON c.id = passagens_fts.rowid
                   JOIN documentos d ON d.id = c.documento_id
                  WHERE passagens_fts MATCH ? ORDER BY bm25 LIMIT ?"""
        linhas = conn.execute(sql, (consulta, limite)).fetchall()
    else:
        papeis = ["'atual'"] + (["'historico'"] if incluir_historicos else []) \
            + (["'experimental'"] if incluir_experimentais else [])
        sql = f"""SELECT c.id AS trecho_id, c.parte, c.texto, d.id AS documento_id, d.caminho, d.tipo,
                         bm25(passagens_fts) AS bm25, l.doc_uid, l.papel_linha, l.nivel,
                         p.natureza, p.localizacao_estado, COALESCE(p.experimental, 0) AS experimental
                    FROM passagens_fts JOIN chunks c ON c.id = passagens_fts.rowid
                    JOIN documentos d ON d.id = c.documento_id
               LEFT JOIN p6_linhas l ON l.documento_id = d.id
               LEFT JOIN p6_documentos p ON p.doc_uid = l.doc_uid
                   WHERE passagens_fts MATCH ?
                     AND (l.papel_linha IS NULL OR l.papel_linha IN ({", ".join(papeis)}))
                     {"" if incluir_nao_habituais else "AND COALESCE(p.habitual, 1) = 1"}
                   ORDER BY bm25 LIMIT ?"""
        linhas = conn.execute(sql, (consulta, limite)).fetchall()
    resultados = []
    for r in linhas:
        r = dict(r)
        item = {
            "canal": "textual", "trecho_id": r["trecho_id"], "parte_indice": r["parte"],
            "texto": r["texto"][:1800], "bm25": r["bm25"], "doc_uid": r["doc_uid"],
            "natureza": r["natureza"] or ("ficha" if r["tipo"] == "ficha" else "indeterminada"),
            "papel_linha": r["papel_linha"], "nivel_identidade": r["nivel"] or "desconhecida",
            "caminho": r["caminho"] if filtro(r["caminho"]) else None,
            "experimental": bool(r["experimental"]), "avisos": [],
        }
        if r["doc_uid"] is None:
            item["avisos"].append("Identidade documental desconhecida para esta passagem.")
        if r["localizacao_estado"] and r["localizacao_estado"] != "presente":
            item["avisos"].append(f"Original {r['localizacao_estado']}: verificação documental limitada.")
        if r["papel_linha"] == "historico":
            item["avisos"].append("Passagem de um estado histórico do documento.")
        if item["caminho"] is None:
            item["avisos"].append("Localização não publicável ou fora do corpus autorizado.")
        resultados.append(item)
    return resultados, avisos


def _registos_jsonl(pasta: Path):
    for atual, dirs, ficheiros in os.walk(pasta, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for nome in sorted(ficheiros):
            if not nome.endswith(".jsonl") or nome.startswith("."):
                continue
            p = Path(atual) / nome
            if p.is_symlink():
                continue
            with p.open("rb") as f:
                for numero, linha in enumerate(f, 1):
                    if linha.strip():
                        try:
                            yield json.loads(linha), p, numero
                        except ValueError:
                            continue


def _ligar_fonte(conn, rec) -> tuple[str | None, str, list[str]]:
    """Liga um registo JSONL à fonte: por doc_uid explícito, ou pelo caminho legado."""
    if rec.get("fonte_doc_uid"):
        return rec["fonte_doc_uid"], "confirmada", []
    caminho = rec.get("caminho") or rec.get("arquivo")
    if not caminho or not _tem_p6(conn):
        return None, "desconhecida", ["Fonte da leitura não identificada."]
    uids = {r[0] for r in conn.execute(
        "SELECT doc_uid FROM p6_ocorrencias WHERE caminho = ? "
        "UNION SELECT doc_uid FROM p6_documentos WHERE caminho_atual = ?", (caminho, caminho))}
    if len(uids) == 1:
        return uids.pop(), "inferida", []
    if len(uids) > 1:
        return None, "ambigua", ["O caminho registado foi ocupado por vários documentos: fonte ambígua."]
    return None, "desconhecida", ["Fonte da leitura não identificada."]


def buscar_semantica(conn: sqlite3.Connection, pasta_embeddings: Path, vetor: list[float],
                     limite: int = 8, *, incluir_experimentais: bool = False,
                     filtro=autorizado) -> tuple[list, list]:
    avisos = []
    if not pasta_embeddings.is_dir():
        return [], ["Índice semântico indisponível."]
    norma = math.sqrt(sum(x * x for x in vetor))
    melhores = []
    for rec, ficheiro, linha in _registos_jsonl(pasta_embeddings):
        v = rec.get("embedding", rec.get("embeddings"))
        if not isinstance(v, list) or len(v) != len(vetor) or not isinstance(rec.get("texto"), str):
            continue
        nv = math.sqrt(sum(x * x for x in v))
        if not nv or not norma:
            continue
        score = sum(a * b for a, b in zip(vetor, v)) / (norma * nv)
        melhores.append((score, str(ficheiro), linha, rec))
    melhores.sort(key=lambda t: (-t[0], t[1], t[2]))
    resultados = []
    for score, ficheiro, linha, rec in melhores:
        fonte_uid, nivel_ligacao, av = _ligar_fonte(conn, rec)
        item = {
            "canal": "semantico", "natureza": "leitura generativa", "score_semantico": score,
            "parte_leitura": rec.get("parte"), "texto": rec["texto"][:1800],
            "arquivo_jsonl": Path(ficheiro).name, "linha_jsonl": linha,
            "fonte_uid": fonte_uid, "ligacao_fonte_nivel": nivel_ligacao,
            "relacao_nivel": "desconhecida", "ancora_nivel": "desconhecida",
            "experimental": False, "avisos": [AVISO_LEITURA, *av],
        }
        if fonte_uid and _tem_p6(conn):
            fonte = conn.execute("SELECT * FROM p6_documentos WHERE doc_uid = ?", (fonte_uid,)).fetchone()
            if fonte is not None:
                fonte = dict(fonte)
                item["experimental"] = bool(fonte["experimental"])
                item["caminho_fonte"] = fonte["caminho_atual"] if filtro(fonte["caminho_atual"]) else None
                if not fonte.get("habitual", 1):
                    eq = conn.execute(
                        "SELECT d.doc_uid, d.caminho_atual FROM p6_relacoes r JOIN p6_documentos d "
                        "ON d.doc_uid = r.alvo_uid WHERE r.origem_uid = ? AND r.tipo = 'mesmo_estado_que' "
                        "AND r.relacao_nivel = 'confirmada' AND d.habitual = 1", (fonte_uid,)).fetchone()
                    if eq is not None:
                        item["fonte_equivalente_uid"] = eq[0]
                        item["caminho_fonte_equivalente"] = eq[1] if filtro(eq[1]) else None
                        item["avisos"].append("A fonte registada tem um equivalente ativo com o mesmo "
                                              "estado textual (SHA-256 do corpo).")
                ref = conn.execute(
                    "SELECT d.doc_uid, d.caminho_atual, r.parametros_json FROM p6_relacoes r JOIN p6_documentos d "
                    "ON d.doc_uid = r.alvo_uid WHERE r.origem_uid = ? AND r.tipo = 'referencia_textual_atual'",
                    (fonte_uid,)).fetchall()
                if len(ref) == 1:
                    # Obra identificada pela convenção autor-titulo: o documento atual é recuperável
                    # mesmo quando o hash diverge; a igualdade de estado é indicada à parte.
                    params = json.loads(ref[0][2] or "null") or {}
                    item["referencia_atual_uid"] = ref[0][0]
                    item["caminho_referencia_atual"] = ref[0][1] if filtro(ref[0][1]) else None
                    if not params.get("estado_igual_demonstrado"):
                        item["avisos"].append("Referência textual atual da obra identificada pelo nome; o estado "
                                              "textual usado na geração não está demonstrado.")
                elif fonte["localizacao_estado"] == "presente":
                    item["referencia_atual_uid"] = fonte_uid
                    item["caminho_referencia_atual"] = item.get("caminho_fonte")
                if fonte["localizacao_estado"] != "presente":
                    item["avisos"].append("Fonte textual indisponível: a leitura permanece pesquisável, "
                                          "mas a verificação documental está limitada.")
                rels = conn.execute(
                    "SELECT * FROM p6_relacoes WHERE tipo = 'deriva_de' AND alvo_uid = ?", (fonte_uid,)).fetchall()
                rels = [dict(r) for r in rels]
                if len(rels) == 1:
                    r = rels[0]
                    item.update(relacao_nivel=r["relacao_nivel"], ancora_nivel=r["ancora_nivel"],
                                estado_lido_sha256=r["estado_sha256"])
                    if r["estado_sha256"] and fonte["estado_sha256"] and r["estado_sha256"] != fonte["estado_sha256"]:
                        item["avisos"].append("A fonte atual difere do estado usado na leitura original.")
                elif len(rels) > 1:
                    item["avisos"].append("Várias leituras derivam desta fonte; âncora não atribuída.")
        if item["experimental"] and not incluir_experimentais:
            continue
        resultados.append(item)
        if len(resultados) >= limite:
            break
    return resultados, avisos


def buscar(conn: sqlite3.Connection, consulta: str, *, vetor_consulta: list[float] | None = None,
           pasta_embeddings: Path | None = None, limite: int = 8, **opcoes) -> dict:
    conn.row_factory = sqlite3.Row
    saida = {"textual": [], "semantico": [], "grupos": [], "avisos": []}
    try:
        saida["textual"], av = buscar_textual(conn, consulta, limite, **opcoes)
        saida["avisos"].extend(av)
    except sqlite3.Error as erro:
        saida["avisos"].append(f"Canal textual indisponível: {erro}")
    if vetor_consulta is not None and pasta_embeddings is not None:
        try:
            saida["semantico"], av = buscar_semantica(
                conn, pasta_embeddings, vetor_consulta, limite,
                incluir_experimentais=opcoes.get("incluir_experimentais", False),
                filtro=opcoes.get("filtro", autorizado))
            saida["avisos"].extend(av)
        except (OSError, ValueError, sqlite3.Error) as erro:
            saida["avisos"].append(f"Canal semântico indisponível: {erro}")
    grupos: dict[str, dict] = {}
    for i, r in enumerate(saida["textual"]):
        if r["doc_uid"] and r["natureza"] == "markdown_fonte" and r["nivel_identidade"] in NIVEIS_AGRUPAVEIS:
            grupos.setdefault(r["doc_uid"], {"fonte_uid": r["doc_uid"], "textual": [], "semantico": []})["textual"].append(i)
    for i, r in enumerate(saida["semantico"]):
        if r["fonte_uid"] and r["ligacao_fonte_nivel"] in NIVEIS_AGRUPAVEIS:
            grupos.setdefault(r["fonte_uid"], {"fonte_uid": r["fonte_uid"], "textual": [], "semantico": []})["semantico"].append(i)
    saida["grupos"] = [g for g in grupos.values() if g["textual"] and g["semantico"]]
    return saida
