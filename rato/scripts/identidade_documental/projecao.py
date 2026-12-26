"""Projeção determinística do registo de identidades no SQLite existente.

Estritamente aditiva: tabelas p6_* novas. As tabelas existentes (documentos,
chunks, obras) só são tocadas para atualizar `caminho` de um
documento cujo movimento foi resolvido; textos, hashes e embeddings nunca.
O mapeamento linha -> doc_uid usa apenas (caminho, hash) e o registo, nunca
rowids; por isso reconstruir o banco reproduz as mesmas identidades.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import unicodedata

from config_rato import memoria_do_percurso

from .contrato import NIVEIS, nivel_mais_fraco
from .registro import Registro

DDL = """
CREATE TABLE IF NOT EXISTS p6_meta (chave TEXT PRIMARY KEY, valor TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS p6_documentos (
    doc_uid TEXT PRIMARY KEY,
    rato_id TEXT,
    natureza TEXT NOT NULL,
    caminho_atual TEXT,
    localizacao_estado TEXT NOT NULL,
    localizacao_nivel TEXT NOT NULL,
    estado_sha256 TEXT,
    aprovado_sha256 TEXT,
    experimental INTEGER NOT NULL DEFAULT 0,
    habitual INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS p6_linhas (
    documento_id INTEGER PRIMARY KEY REFERENCES documentos(id) ON DELETE CASCADE,
    doc_uid TEXT NOT NULL,
    papel_linha TEXT NOT NULL CHECK (papel_linha IN ('atual', 'historico', 'experimental')),
    nivel TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p6_ocorrencias (
    doc_uid TEXT NOT NULL, caminho TEXT NOT NULL, desde TEXT, ate TEXT, nivel TEXT
);
CREATE INDEX IF NOT EXISTS idx_p6_ocorrencias_caminho ON p6_ocorrencias(caminho);
CREATE TABLE IF NOT EXISTS p6_relacoes (
    origem_uid TEXT NOT NULL, tipo TEXT NOT NULL, alvo_uid TEXT,
    relacao_nivel TEXT, ancora_nivel TEXT, estado_sha256 TEXT,
    parametros_json TEXT, evidencia_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_p6_relacoes_alvo ON p6_relacoes(alvo_uid);
CREATE TABLE IF NOT EXISTS p6_sinalizacoes (tipo TEXT NOT NULL, doc_uid TEXT, caminho TEXT, detalhe_json TEXT);
"""

TABELAS = ("p6_meta", "p6_documentos", "p6_linhas", "p6_ocorrencias", "p6_relacoes", "p6_sinalizacoes")


def _shas(doc: dict) -> set[str]:
    out = set()
    for e in doc["estados"]:
        out.update(e.get(k) for k in ("sha256_corpo", "sha256_bytes", "sha256_semantica_desconhecida") if e.get(k))
    return out


def recuperacao_habitual(reg: Registro, doc: dict) -> bool:
    """Decide se o documento entra na recuperação habitual (omissão: sim).

    Uma decisão do investigador (`recuperacao.habitual = false`) retira o
    documento dos resultados habituais sem o eliminar nem lhe retirar a
    identidade. Quando a decisão se apoia numa equivalência de estado
    (`equivalente`), só vale enquanto o equivalente estiver presente e o
    último estado de ambos tiver o mesmo SHA-256 do corpo; caso contrário o
    documento volta à recuperação habitual (preferir duplicados a ocultar texto).
    Os documentos da memória do percurso (``DIRETORIOS_MEMORIA_PERCURSO``)
    nunca são habituais.
    """
    loc = doc.get("localizacao") or {}
    if loc.get("caminho") and memoria_do_percurso(loc["caminho"]):
        return False  # memória do percurso: só recuperação explícita (config_rato)
    r = doc.get("recuperacao")
    if not r or r.get("habitual", True):
        return True
    if not r.get("equivalente"):
        return False
    alvo = reg.get(r["equivalente"])
    if not alvo or alvo["localizacao"]["estado"] != "presente" or not doc["estados"] or not alvo["estados"]:
        return True
    a, b = doc["estados"][-1].get("sha256_corpo"), alvo["estados"][-1].get("sha256_corpo")
    return not (a and a == b)


def _ultimo(doc: dict) -> set[str]:
    if not doc["estados"]:
        return set()
    e = doc["estados"][-1]
    return {e.get(k) for k in ("sha256_corpo", "sha256_bytes", "sha256_semantica_desconhecida") if e.get(k)}


def mapear_linhas(conn: sqlite3.Connection, reg: Registro):
    """Devolve (mapeamento {documento_id: (uid, papel, nivel)}, sinalizações)."""
    ocupantes: dict[str, list[dict]] = {}
    for d in reg:
        caminhos = {o["caminho"] for o in d["ocorrencias"]}
        if d["localizacao"]["caminho"]:
            caminhos.add(d["localizacao"]["caminho"])
        for c in caminhos:
            ocupantes.setdefault(c, []).append(d)
    # O registo guarda caminhos em NFC; o macOS pode devolver nomes em NFD, que
    # o Farejar grava tal como os lê. Só sem correspondência exata se compara em NFC.
    por_nfc: dict[str, list[dict]] = {}
    for c, ds in ocupantes.items():
        por_nfc.setdefault(unicodedata.normalize("NFC", c), []).extend(ds)
    mapa, sinais = {}, []
    tem_estado = "identidade_status" in {r[1] for r in conn.execute("PRAGMA table_info(documentos)")}
    campos = "id, caminho, hash, identidade_status" if tem_estado else "id, caminho, hash"
    for row in conn.execute(f"SELECT {campos} FROM documentos ORDER BY id"):
        rid, caminho, h = row[0], row[1], row[2]
        if tem_estado and row[3] == "pendente":
            continue  # Reserva sem confirmação material: não é documento pesquisável.
        # A grafia literal antiga pode apontar para uma identidade sem estado
        # material; incluir todas as grafias NFC equivalentes antes de escolher
        # pelo hash, sem fundir as identidades do registo.
        docs = list({d["doc_uid"]: d for d in por_nfc.get(
            unicodedata.normalize("NFC", caminho), [])}.values())
        mesmo = lambda c: c == caminho or (c is not None and unicodedata.normalize("NFC", c)
                                           == unicodedata.normalize("NFC", caminho))
        # Um hash histórico de semântica desconhecida não concorre em pé de
        # igualdade com o SHA-256 do corpo observado. Mantém-se o objeto
        # histórico, mas a linha material atual é projetada pela evidência forte.
        fortes = [d for d in docs if any(h == e.get("sha256_corpo") or h == e.get("sha256_bytes")
                                           for e in d["estados"])]
        por_estado = fortes or [d for d in docs if h in _shas(d)]
        if len(por_estado) > 1:
            sinais.append(("linha_ambigua", None, caminho, {"candidatos": [d["doc_uid"] for d in por_estado]}))
            continue
        if len(por_estado) == 1:
            d = por_estado[0]
            atual = mesmo(d["localizacao"]["caminho"])
            nivel_oc = next((o.get("nivel") or "desconhecida" for o in reversed(d["ocorrencias"])
                             if mesmo(o["caminho"])), "desconhecida")
            nivel = nivel_mais_fraco(d["localizacao"]["nivel"] if atual else nivel_oc,
                                     *(e.get("nivel", "desconhecida") for e in d["estados"]
                                       if h in tuple(e.get(k) for k in ("sha256_corpo", "sha256_bytes", "sha256_semantica_desconhecida"))))
            if atual and h not in _ultimo(d):
                sinais.append(("indice_desatualizado", d["doc_uid"], caminho, {}))
            papel = "experimental" if d.get("experimental") else ("atual" if atual else "historico")
            mapa[rid] = (d["doc_uid"], papel, nivel)
            continue
        atuais = [d for d in docs if mesmo(d["localizacao"]["caminho"])]
        if len(atuais) == 1:
            d = atuais[0]
            sinais.append(("indice_desatualizado", d["doc_uid"], caminho, {"estado_indexado": "desconhecido"}))
            papel = "experimental" if d.get("experimental") else "atual"
            mapa[rid] = (d["doc_uid"], papel, "provavel")
        else:
            sinais.append(("linha_sem_identidade", None, caminho, {}))
    return mapa, sinais


def aplicar_localizacoes(conn: sqlite3.Connection, reg: Registro) -> list[dict]:
    """Atualiza `caminho` da linha indexada de documentos movidos (só caminho)."""
    existentes = {r[0]: r[1] for r in conn.execute("SELECT caminho, id FROM documentos")}
    atualizacoes = []
    for d in reg:
        loc = d["localizacao"]
        if loc["estado"] != "presente" or not loc["caminho"] or loc["caminho"] in existentes:
            continue
        shas = _shas(d)
        anteriores = [o["caminho"] for o in d["ocorrencias"] if o["caminho"] != loc["caminho"]]
        for caminho in reversed(anteriores):
            rid = existentes.get(caminho)
            if rid is None:
                continue
            h = conn.execute("SELECT hash FROM documentos WHERE id = ?", (rid,)).fetchone()[0]
            if h not in shas:
                continue
            conn.execute("UPDATE documentos SET caminho = ? WHERE id = ?", (loc["caminho"], rid))
            existentes[loc["caminho"]] = existentes.pop(caminho)
            atualizacoes.append({"doc_uid": d["doc_uid"], "de": caminho, "para": loc["caminho"], "documento_id": rid})
            break
    return atualizacoes


def projetar(conn: sqlite3.Connection, reg: Registro, *, autorizado=None, publicavel: bool = False) -> dict:
    """Recria as tabelas p6_* a partir do registo. Deve correr numa transação do chamador.

    `autorizado(caminho) -> bool`, quando dado, restringe os caminhos projetados.
    `publicavel=True` (cópia destinada ao Home Lab) também omite sinalizações e
    evidências de documentos cuja localização não é publicável. A projeção
    contém apenas identificadores, níveis e hashes: nunca textos de estados
    históricos nem conteúdo do registo privado além do necessário.
    """
    for instrucao in DDL.split(";"):
        if instrucao.strip():
            conn.execute(instrucao)
    if "habitual" not in {r[1] for r in conn.execute("PRAGMA table_info(p6_documentos)")}:
        conn.execute("ALTER TABLE p6_documentos ADD COLUMN habitual INTEGER NOT NULL DEFAULT 1")
    for t in TABELAS:
        conn.execute(f"DELETE FROM {t}")
    ok = autorizado or (lambda _c: True)
    for d in reg:
        loc = d["localizacao"]
        ult = (d["estados"][-1].get("sha256_bytes") if d["natureza"] == "pdf"
               else d["estados"][-1].get("sha256_corpo")) if d["estados"] else None
        aprov = d["aprovacoes"][-1]["sha256_corpo"] if d["aprovacoes"] else None
        caminho = loc["caminho"] if loc["caminho"] and ok(loc["caminho"]) else None
        conn.execute(
            "INSERT INTO p6_documentos (doc_uid, rato_id, natureza, caminho_atual, localizacao_estado, "
            "localizacao_nivel, estado_sha256, aprovado_sha256, experimental, habitual) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)", (
                d["doc_uid"], d["rato_id"], d["natureza"], caminho, loc["estado"], loc["nivel"],
                ult, aprov, 1 if d.get("experimental") else 0, 1 if recuperacao_habitual(reg, d) else 0))
        for o in d["ocorrencias"]:
            if ok(o["caminho"]):
                conn.execute("INSERT INTO p6_ocorrencias VALUES (?,?,?,?,?)",
                             (d["doc_uid"], o["caminho"], o.get("desde"), o.get("ate"), o.get("nivel")))
        mostrar_evidencia = not publicavel or caminho is not None
        for r in d["relacoes"]:
            conn.execute("INSERT INTO p6_relacoes VALUES (?,?,?,?,?,?,?,?)", (
                d["doc_uid"], r["tipo"], r.get("alvo"), r.get("relacao_nivel"), r.get("ancora_nivel"),
                r.get("estado_sha256"), json.dumps(r.get("parametros")),
                json.dumps(r.get("evidencia") if mostrar_evidencia else None, ensure_ascii=False)))
    mapa, sinais = mapear_linhas(conn, reg)
    for rid, (uid, papel, nivel) in sorted(mapa.items()):
        assert nivel in NIVEIS
        conn.execute("INSERT INTO p6_linhas VALUES (?,?,?,?)", (rid, uid, papel, nivel))
    for tipo, uid, caminho, det in ([] if publicavel else sinais):
        conn.execute("INSERT INTO p6_sinalizacoes VALUES (?,?,?,?)",
                     (tipo, uid, caminho if ok(caminho) else None, json.dumps(det, ensure_ascii=False)))
    conn.execute("INSERT INTO p6_meta VALUES ('registro_sha256', ?)", (reg.sha256(),))
    conn.execute("INSERT INTO p6_meta VALUES ('formato', '1')")
    return {"linhas_mapeadas": len(mapa), "sinalizacoes": len(sinais)}


# --- Verificações de preservação ---------------------------------------------

def assinatura_preservacao(conn: sqlite3.Connection) -> dict:
    """Hash do conteúdo que a P6 nunca pode alterar (chunks, vetores, hashes)."""
    h_chunks = hashlib.sha256()
    for row in conn.execute("SELECT id, documento_id, parte, texto, hash, embedding_json FROM chunks ORDER BY id"):
        h_chunks.update(json.dumps(list(row), ensure_ascii=False).encode())
    h_docs = hashlib.sha256()
    for row in conn.execute("SELECT id, titulo, tipo, hash, palavras, meta_json FROM documentos ORDER BY id"):
        h_docs.update(json.dumps(list(row), ensure_ascii=False).encode())
    h_fts = hashlib.sha256()
    tem_fts = conn.execute("SELECT 1 FROM sqlite_master WHERE name='passagens_fts'").fetchone()
    if tem_fts:
        for row in conn.execute("SELECT rowid, texto FROM passagens_fts ORDER BY rowid"):
            h_fts.update(json.dumps(list(row), ensure_ascii=False).encode())
    tabelas = ("documentos", "chunks", "passagens_fts") if tem_fts else ("documentos", "chunks")
    return {"chunks": h_chunks.hexdigest(), "documentos_sem_caminho": h_docs.hexdigest(),
            "fts_sem_caminho": h_fts.hexdigest(),
            "contagens": [conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                          for t in tabelas]}


def validar(conn: sqlite3.Connection, antes: dict) -> None:
    if [r[0] for r in conn.execute("PRAGMA integrity_check")] != ["ok"]:
        raise RuntimeError("integrity_check falhou")
    if conn.execute("PRAGMA foreign_key_check").fetchone():
        raise RuntimeError("foreign_key_check falhou")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='passagens_fts'").fetchone():
        from fts_passagens import verificar
        verificar(conn)
    else:
        from fts_busca_integral import ativo
        if not ativo(conn):
            raise RuntimeError("Índice lexical ausente")
    depois = assinatura_preservacao(conn)
    if depois != antes:
        raise RuntimeError("Conteúdo protegido (chunks, vetores, hashes ou FTS) foi alterado")
