"""Migração conservadora, reversível e recuperável.

planear():  só leitura. Produz um registo candidato, um relatório e a
            impressão do estado de entrada (corpus, banco, embeddings, registo).
aplicar():  ato explícito e único de atribuição de identidades. Recusa um plano
            cujo estado de entrada já não corresponde ao atual; depois:
            snapshot -> transação SQLite (projeção + validação) -> registo.
recuperar(): conclui ou aborta uma aplicação interrompida, guiada pelo journal.
reverter():  restaura o snapshot do banco e a versão anterior do registo.

Nenhum Markdown, JSONL ou embedding é escrito por este módulo.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path

from . import proveniencia
from .contrato import candidata_referencia, chave_obra, impressao, natureza_por_caminho, novo_doc_uid, similaridade
from .projecao import aplicar_localizacoes, assinatura_preservacao, projetar, validar
from .registro import Registro, bloqueio, gravar_atomico, novo_documento
from .resolver import observar, reconciliar, ultimo_estado

FASES_FINAIS = ("concluido", "abortado", "revertido")
FORMATO_PLANO = 1


class PlanoObsoleto(RuntimeError):
    """O corpus, os índices, os embeddings ou o registo mudaram desde o plano."""


# --- Impressão do estado de entrada ------------------------------------------

def _sha_ficheiro(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for bloco in iter(lambda: f.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def impressao_banco(db: Path) -> str:
    """Digest lógico (independente de páginas e WAL) do que o plano consultou."""
    conn = sqlite3.connect(f"file:{Path(db).resolve().as_posix()}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only=ON")
        h = hashlib.sha256()
        consultas = ["SELECT id, caminho, hash, obra_id FROM documentos ORDER BY id",
                     "SELECT id, documento_id, parte, hash, length(texto), "
                     "length(embedding_json) FROM chunks ORDER BY id"]
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='obras'").fetchone():
            consultas.append("SELECT id, rato_id FROM obras ORDER BY id")
        for sql in consultas:
            for row in conn.execute(sql):
                h.update(json.dumps(list(row), ensure_ascii=False).encode())
        for row in conn.execute("SELECT texto FROM chunks ORDER BY id"):
            h.update(hashlib.sha256((row[0] or "").encode()).digest())
        return h.hexdigest()
    finally:
        conn.close()


def impressao_entrada(raiz: Path, db: Path, caminho_registro: Path | None = None) -> dict:
    observacoes, _ = observar(raiz)
    arvore = sha256_texto_json(sorted((o.caminho, o.sha_bytes) for o in observacoes))
    pasta = raiz / ".embeddings"
    embeddings = {}
    if pasta.is_dir():
        for p in sorted(pasta.rglob("*.jsonl")):
            if not p.is_symlink() and p.is_file():
                embeddings[p.relative_to(raiz).as_posix()] = _sha_ficheiro(p)
    return {"arvore": arvore, "banco": impressao_banco(db),
            "embeddings": sha256_texto_json(sorted(embeddings.items())),
            "registro": _sha_ficheiro(caminho_registro) if caminho_registro and caminho_registro.is_file() else None}


def sha256_texto_json(valor) -> str:
    return hashlib.sha256(json.dumps(valor, ensure_ascii=False).encode()).hexdigest()


def gravar_plano(destino: Path, reg: Registro, relatorio: dict, impressao: dict, agora: str) -> dict:
    plano = {"formato": FORMATO_PLANO, "criado_em": agora, "impressao_entrada": impressao,
             "registro_sha256": reg.sha256(), "registro_jsonl": reg.serializar().decode("utf-8"),
             "relatorio": relatorio}
    gravar_atomico(destino, json.dumps(plano, ensure_ascii=False, indent=1).encode(), manter_copia=False)
    return plano


def carregar_plano(origem: Path) -> tuple[Registro, dict]:
    plano = json.loads(Path(origem).read_text(encoding="utf-8"))
    if plano.get("formato") != FORMATO_PLANO:
        raise PlanoObsoleto("Formato de plano desconhecido.")
    reg = Registro.desserializar(plano["registro_jsonl"].encode("utf-8"))
    if reg.sha256() != plano["registro_sha256"]:
        raise PlanoObsoleto("O registo candidato do plano foi alterado depois de elaborado.")
    return reg, plano


def verificar_plano(plano: dict, raiz: Path, db: Path, caminho_registro: Path) -> None:
    atual = impressao_entrada(raiz, db, caminho_registro)
    mudou = sorted(k for k, v in plano["impressao_entrada"].items() if atual.get(k) != v)
    if mudou:
        raise PlanoObsoleto("O estado mudou desde a elaboração do plano (" + ", ".join(mudou)
                            + "); elabore e reveja um novo plano.")


# --- Planeamento (somente leitura) -------------------------------------------

def _abrir_leitura(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def planear(raiz: Path, db: Path, agora: str, *, segmentador: proveniencia.Segmentador,
            fabrica_uid=novo_doc_uid,
            experimentais: dict[str, str] | None = None,
            estados_preservados: list[dict] | None = None,
            decisoes: dict | None = None) -> tuple[Registro, dict]:
    experimentais = experimentais or {}
    preservados_por_nome: dict[str, list[dict]] = {}
    for e in estados_preservados or []:
        preservados_por_nome.setdefault(e.get("nome_fonte"), []).append(e)
    reg = Registro()
    observacoes, sinais_obs = observar(raiz)
    rel = reconciliar(reg, observacoes, agora, fabrica_uid=fabrica_uid)
    rel["sinalizacoes"].extend(sinais_obs)
    relatorio = {"documentos_atuais": len(reg.documentos), "linhas": {}, "leituras": {},
                 "casos_divergentes": [], "sinalizacoes": rel["sinalizacoes"]}
    for d in reg:  # aprovação histórica: presença em textos-limpos no momento da migração
        if d["localizacao"]["caminho"] and d["localizacao"]["caminho"].startswith("textos-limpos/"):
            d["aprovacoes"].append({"sha256_corpo": ultimo_estado(d)["sha256_corpo"], "em": agora,
                                    "nivel": "inferida", "evidencia": "presente em textos-limpos na migração"})
    por_nome: dict[str, list[dict]] = {}
    for d in reg:
        por_nome.setdefault(Path(d["localizacao"]["caminho"]).name, []).append(d)

    conn = _abrir_leitura(db)
    try:
        rato_ids = {r["id"]: r["rato_id"] for r in conn.execute("SELECT id, rato_id FROM obras")} \
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='obras'").fetchone() else {}
        linhas = conn.execute("SELECT id, caminho, hash, obra_id FROM documentos ORDER BY id").fetchall()
        estados_sqlite: dict[str, list] = {}
        contagem: dict[str, int] = {}

        def conta(k):
            contagem[k] = contagem.get(k, 0) + 1

        for row in linhas:
            caminho, h = row["caminho"], row["hash"]
            rato_id = rato_ids.get(row["obra_id"])
            atual = [d for d in reg.por_localizacao(caminho)]
            if atual and any(h in tuple(e.get(k) for k in ("sha256_corpo", "sha256_bytes", "sha256_semantica_desconhecida")) for e in atual[0]["estados"]):
                _definir_rato_id(atual[0], rato_id, caminho)
                conta("atual_confirmada")
                continue
            if caminho in experimentais:
                _doc_historico(reg, row, agora, fabrica_uid, experimental=experimentais[caminho], rato_id=rato_id)
                conta("experimental")
                continue
            nome = Path(caminho).name
            por_hash = [d for d in reg if d["localizacao"]["estado"] == "presente"
                        and any(h in tuple(e.get(k) for k in ("sha256_corpo", "sha256_bytes", "sha256_semantica_desconhecida")) for e in d["estados"])]
            mesmo_nome = [d for d in por_hash if Path(d["localizacao"]["caminho"]).name == nome]
            if atual:
                # Linha no caminho atual, com estado diferente: índice de um estado anterior.
                _estado_anterior(atual[0], h, "provavel", "indice_sqlite")
                conta("atual_indice_desatualizado")
                continue
            if len(por_hash) == 1 and len(mesmo_nome) == 1:
                d = mesmo_nome[0]
                d["ocorrencias"].insert(0, {"caminho": caminho, "desde": None, "ate": agora, "nivel": "inferida"})
                _definir_rato_id(d, rato_id, caminho)
                conta("historica_inferida")
                continue
            cands = [d for d in por_nome.get(nome, []) if d["localizacao"]["estado"] == "presente"]
            novo = _doc_historico(reg, row, agora, fabrica_uid, rato_id=rato_id)
            if not por_hash and len(cands) == 1 and cands[0]["estados"]:
                # Mesmo nome, conteúdo diferente: objeto histórico próprio. A
                # semelhança é registada só como diagnóstico, sem fundir objetos.
                texto = " ".join(r[0] for r in conn.execute(
                    "SELECT texto FROM chunks WHERE documento_id = ? ORDER BY parte", (row["id"],)))
                sim = similaridade(impressao(texto), ultimo_estado(cands[0])["impressao"])
                # Igualdade exata com um estado preservado do mesmo nome (cópia
                # de segurança anterior à edição) eleva a relação a inferida.
                # A semelhança continua só diagnóstica.
                exatos = sorted(e.get("origem", "?") for e in preservados_por_nome.get(nome, [])
                                if h in (e.get("sha256_corpo"), e.get("sha256_bytes")))
                novo["relacoes"].append({"tipo": "possivel_estado_anterior_de", "alvo": cands[0]["doc_uid"],
                                         "relacao_nivel": "inferida" if exatos else "provavel",
                                         "evidencia": ["mesmo nome de ficheiro",
                                                       *(f"hash exato igual a estado preservado: {o}" for o in exatos[:3]),
                                                       f"similaridade diagnóstica {sim:.3f} (não decisória)"]})
                conta("historica_separada_estado_preservado" if exatos else "historica_separada_mesmo_nome")
                continue
            if por_hash:
                for d in por_hash:
                    novo["relacoes"].append({"tipo": "mesmo_conteudo_que", "alvo": d["doc_uid"],
                                             "relacao_nivel": "inferida",
                                             "evidencia": "hash igual; identidade não fundida"})
                conta("historica_separada_mesmo_conteudo")
            else:
                conta("historica_separada")
        relatorio["linhas"] = contagem

        # Estados históricos disponíveis no SQLite (trechos do Roer), para âncoras.
        for d in reg:
            for oc in d["ocorrencias"]:
                row = next((r for r in linhas if r["caminho"] == oc["caminho"]), None)
                if row is not None:
                    chunks = [r[0] for r in conn.execute(
                        "SELECT texto FROM chunks WHERE documento_id = ? ORDER BY parte", (row["id"],))]
                    estados_sqlite.setdefault(d["doc_uid"], []).append(
                        proveniencia.EstadoFonte(d["doc_uid"], row["hash"], row["hash"], chunks=chunks,
                                                 origem="preservado_local"))
    finally:
        conn.close()

    relatorio["referencias_jsonl_registadas"] = _registar_referencias_jsonl(reg, raiz, agora, fabrica_uid)
    aplicadas = _decisoes_recuperacao(reg, decisoes, agora) if decisoes else []
    referencias = referencias_atuais(reg)
    _associar_obras(reg, referencias, relatorio)
    _relacionar_derivados(reg, raiz, estados_sqlite, estados_preservados or [], relatorio, segmentador,
                          referencias)
    _fixar_rato_ids(reg, relatorio)
    if decisoes:
        aplicadas = _decisoes_rato_id(reg, decisoes, agora) + aplicadas
        relatorio["decisoes_aplicadas"] = aplicadas
    return reg, relatorio


# --- Obra e referência textual atual (convenção `autor-titulo.md`) -------------
#
# Identificação da obra e localização do documento atual são independentes da
# igualdade entre estados históricos do conteúdo: uma divergência de hash não
# impede a associação, mas o estado lido na geração continua a ser verificado
# só por igualdade exata e, quando não demonstrado, fica a ressalva.

def _caminhos_jsonl(raiz: Path) -> set[str]:
    """Caminhos de fonte registados nos JSONL de leituras (só os caminhos; nada é escrito)."""
    out = set()
    base = Path(raiz) / ".embeddings"
    if not base.is_dir():
        return out
    for p in sorted(base.rglob("*.jsonl")):
        if p.is_symlink():
            continue
        with p.open("rb") as f:
            for linha in f:
                try:
                    rec = json.loads(linha)
                except ValueError:
                    continue
                ref = rec.get("caminho") or rec.get("arquivo") if isinstance(rec, dict) else None
                if isinstance(ref, str) and ref.endswith(".md") and not ref.startswith("/") and ".." not in ref.split("/"):
                    out.add(ref)
    return out


def _registar_referencias_jsonl(reg: Registro, raiz: Path, agora: str, fabrica_uid) -> int:
    """Localizações históricas conhecidas só pelos JSONL: objeto sem estado conhecido.

    Permite associar a leitura antiga à obra (e à referência textual atual)
    sem inventar o estado do conteúdo nem reescrever os JSONL.
    """
    conhecidos = {o["caminho"] for d in reg for o in d["ocorrencias"]} | \
        {d["localizacao"]["caminho"] for d in reg if d["localizacao"]["caminho"]}
    n = 0
    for ref in sorted(_caminhos_jsonl(raiz) - conhecidos):
        d = reg.adicionar(novo_documento(fabrica_uid(), natureza_por_caminho(ref)))
        d["ocorrencias"].append({"caminho": ref, "desde": None, "ate": agora, "nivel": "inferida",
                                 "origem": "referencia_jsonl"})
        d["localizacao"].update(caminho=ref, estado="indisponivel", nivel="inferida")
        n += 1
    return n


def referencias_atuais(reg: Registro) -> dict[str, list[dict]]:
    """Chave de obra -> documentos presentes em textos-limpos que podem ser a referência."""
    out: dict[str, list[dict]] = {}
    for d in reg:
        loc = d["localizacao"]
        if loc["estado"] != "presente" or d["natureza"] != "markdown_fonte" or d.get("experimental") \
                or not candidata_referencia(loc["caminho"]):
            continue
        if (d.get("recuperacao") or {}).get("habitual") is False:
            continue   # duplicado retirado pelo investigador; o equivalente é a referência
        chave = chave_obra(loc["caminho"])
        if chave:
            out.setdefault(chave, []).append(d)
    return out


def _referencia(referencias, nome) -> tuple[dict | None, list[dict], str | None]:
    chave = chave_obra(nome)
    cands = referencias.get(chave, []) if chave else []
    return (cands[0] if len(cands) == 1 else None), cands, chave


def _relacao_referencia(alvo, chave, estado_demonstrado: bool, extra=()) -> dict:
    return {"tipo": "referencia_textual_atual", "alvo": alvo["doc_uid"], "relacao_nivel": "inferida",
            "estado_igual_demonstrado": estado_demonstrado,
            "parametros": {"estado_igual_demonstrado": estado_demonstrado},
            "evidencia": [f"convenção autor-titulo: correspondência única ({chave})",
                          "igualdade de estado demonstrada por hash" if estado_demonstrado
                          else "igualdade de estado não demonstrada; associação só bibliográfica", *extra]}


def _associar_obras(reg: Registro, referencias, relatorio) -> None:
    contagem = {"associados": 0, "ambiguos": 0, "sem_referencia": 0}
    for d in reg:
        if d["natureza"] not in ("markdown_fonte", "outro") or d.get("experimental"):
            continue
        loc = d["localizacao"]
        if loc["estado"] == "presente" and candidata_referencia(loc["caminho"]) \
                and not (d.get("recuperacao") or {}).get("habitual") is False:
            continue   # já é (ou pode ser) a própria referência
        nome = loc["caminho"] or (d["ocorrencias"][-1]["caminho"] if d["ocorrencias"] else None)
        alvo, cands, chave = _referencia(referencias, nome)
        if not chave:
            continue
        if alvo is None:
            if len(cands) > 1:
                contagem["ambiguos"] += 1
                relatorio["sinalizacoes"].append({"tipo": "referencia_atual_ambigua", "doc_uid": d["doc_uid"],
                                                  "caminho": nome, "candidatos": sorted(
                                                      c["localizacao"]["caminho"] for c in cands)})
            else:
                contagem["sem_referencia"] += 1
            continue
        if alvo is d or any(r["tipo"] == "referencia_textual_atual" for r in d["relacoes"]):
            continue
        ult = ultimo_estado(alvo) if alvo["estados"] else {}
        shas = {e.get(k) for e in d["estados"] for k in ("sha256_corpo", "sha256_bytes",
                                                          "sha256_semantica_desconhecida") if e.get(k)}
        igual = bool(shas & {ult.get("sha256_corpo"), ult.get("sha256_bytes")} - {None})
        d["relacoes"].append(_relacao_referencia(alvo, chave, igual))
        contagem["associados"] += 1
        if d.get("rato_id"):
            _definir_rato_id(alvo, d["rato_id"], nome)
    relatorio["associacao_obras"] = contagem


class DecisaoInvalida(ValueError):
    """Decisão do investigador incompatível com o estado observado."""


def _unico_presente(reg: Registro, caminho: str) -> dict:
    docs = [d for d in reg.por_localizacao(caminho) if d["localizacao"]["estado"] == "presente"]
    if len(docs) != 1:
        raise DecisaoInvalida(f"Caminho sem documento presente único: {caminho}")
    return docs[0]


def aplicar_decisoes(reg: Registro, decisoes: dict, agora: str) -> list[dict]:
    """Aplica decisões explícitas do investigador ao registo candidato.

    Formato: {"formato": 1, "recuperacao": [{"caminho", "habitual": false,
    "motivo", "equivalente_caminho"?}], "rato_id": [{"caminho", "rato_id",
    "motivo"}]}. Um `rato_id` só pode ser escolhido entre os candidatos que a
    migração registou para esse documento. A decisão só retira um documento da
    recuperação habitual; não elimina ficheiros, linhas, identidades nem
    relações. Com `equivalente_caminho`, exige igualdade exata do SHA-256 do
    corpo (verificada aqui) e regista `mesmo_estado_que` (confirmada).
    """
    return _decisoes_rato_id(reg, decisoes, agora) + _decisoes_recuperacao(reg, decisoes, agora)


def _validar_formato(decisoes: dict) -> None:
    if decisoes.get("formato") != 1:
        raise DecisaoInvalida("Formato de decisões não suportado.")


def _decisoes_rato_id(reg: Registro, decisoes: dict, agora: str) -> list[dict]:
    _validar_formato(decisoes)
    aplicadas = []
    for dec in decisoes.get("rato_id", []):
        doc = _unico_presente(reg, dec["caminho"])
        campo = "rato_id_candidatos" if doc.get("rato_id_candidatos") else "rato_ids_equivalentes"
        candidatos = doc.get(campo) or []
        if dec.get("rato_id") not in candidatos or not dec.get("motivo"):
            raise DecisaoInvalida(f"rato_id fora dos candidatos registados: {dec['caminho']}")
        doc["rato_id"] = dec["rato_id"]
        doc.setdefault("eventos", []).append({"tipo": "rato_id_decidido", "em": agora, "rato_id": dec["rato_id"],
                                              "candidatos": candidatos, "motivo": dec["motivo"],
                                              "origem": "decisao_investigador"})
        if campo == "rato_id_candidatos":
            doc.pop(campo)
        aplicadas.append({"caminho": dec["caminho"], "doc_uid": doc["doc_uid"], "rato_id": dec["rato_id"]})
    return aplicadas


def _decisoes_recuperacao(reg: Registro, decisoes: dict, agora: str) -> list[dict]:
    _validar_formato(decisoes)
    aplicadas = []
    for dec in decisoes.get("recuperacao", []):
        if dec.get("habitual", True) is not False or not dec.get("motivo"):
            raise DecisaoInvalida("Cada decisão de recuperação exige habitual=false e motivo.")
        doc = _unico_presente(reg, dec["caminho"])
        registo = {"habitual": False, "motivo": dec["motivo"], "decidido_em": agora,
                   "origem": "decisao_investigador"}
        if dec.get("equivalente_caminho"):
            alvo = _unico_presente(reg, dec["equivalente_caminho"])
            a, b = ultimo_estado(doc).get("sha256_corpo"), ultimo_estado(alvo).get("sha256_corpo")
            if not a or a != b:
                raise DecisaoInvalida(f"Corpos diferentes: {dec['caminho']} / {dec['equivalente_caminho']}")
            registo["equivalente"] = alvo["doc_uid"]
            if not any(r["tipo"] == "mesmo_estado_que" and r.get("alvo") == alvo["doc_uid"] for r in doc["relacoes"]):
                doc["relacoes"].append({"tipo": "mesmo_estado_que", "alvo": alvo["doc_uid"],
                                        "relacao_nivel": "confirmada", "estado_sha256": a,
                                        "evidencia": "SHA-256 do corpo igual; ficheiros distintos preservados"})
        doc["recuperacao"] = registo
        aplicadas.append({"caminho": dec["caminho"], "doc_uid": doc["doc_uid"],
                          "equivalente": registo.get("equivalente")})
    return aplicadas


def _definir_rato_id(doc, rato_id, caminho):
    """Recolhe os rato_id observados para o documento; a decisão é tomada em `_fixar_rato_ids`."""
    if rato_id:
        doc.setdefault("_rato_ids", []).append((rato_id, caminho))


def _fixar_rato_ids(reg: Registro, relatorio) -> None:
    """Um rato_id: fixado. Vários, todos da mesma obra pela convenção autor-titulo:
    equivalentes (artefacto da migração de obras), registados sem escolha nem
    pedido ao investigador. Vários com chaves de obra diferentes: conflito real."""
    for d in reg:
        vistos = d.pop("_rato_ids", [])
        valores = sorted({v for v, _ in vistos} | ({d["rato_id"]} if d["rato_id"] else set()))
        if len(valores) <= 1:
            if valores:
                d["rato_id"] = valores[0]
            continue
        chaves = {chave_obra(c) for _, c in vistos} | {chave_obra(d["localizacao"]["caminho"])}
        d["rato_id"] = None
        if len(chaves - {None}) == 1:
            d["rato_ids_equivalentes"] = valores
            relatorio["sinalizacoes"].append({"tipo": "rato_ids_equivalentes", "doc_uid": d["doc_uid"],
                                              "valores": valores})
        else:
            d["rato_id_candidatos"] = valores
            relatorio["sinalizacoes"].append({"tipo": "rato_id_conflitante", "doc_uid": d["doc_uid"],
                                              "valores": valores})


def _estado_anterior(doc, h, nivel, origem):
    if any(h in tuple(e.get(k) for k in ("sha256_corpo", "sha256_bytes", "sha256_semantica_desconhecida")) for e in doc["estados"]):
        return
    doc["estados"].insert(max(0, len(doc["estados"]) - 1), {
        "sha256_corpo": None, "sha256_bytes": None, "sha256_semantica_desconhecida": h,
        "impressao": [], "desde": None, "nivel": nivel, "origem": origem})


def _doc_historico(reg, row, agora, fabrica_uid, *, experimental=None, rato_id=None):
    d = reg.adicionar(novo_documento(fabrica_uid(), natureza_por_caminho(row["caminho"]), rato_id=rato_id))
    d["estados"].append({"sha256_corpo": None, "sha256_bytes": None,
                         "sha256_semantica_desconhecida": row["hash"], "impressao": [],
                         "desde": None, "nivel": "confirmada", "origem": "indice_sqlite"})
    d["ocorrencias"].append({"caminho": row["caminho"], "desde": None, "ate": agora, "nivel": "confirmada"})
    d["localizacao"].update(caminho=row["caminho"], estado="indisponivel", nivel="confirmada")
    if experimental:
        d["experimental"] = {"nivel": "inferida", "evidencia": experimental}
    return d


def _relacionar_derivados(reg, raiz, estados_sqlite, preservados, relatorio, segmentador, referencias=None):
    from .frontmatter import ler_texto  # noqa: PLC0415
    fontes_por_nome: dict[str, list[dict]] = {}
    for d in reg:
        if d["natureza"] not in ("markdown_fonte", "outro"):
            continue
        nomes = {Path(o["caminho"]).name for o in d["ocorrencias"]}
        for n in nomes:
            fontes_por_nome.setdefault(n, []).append(d)
    contagem: dict[str, int] = {}
    for d in reg:
        if d["natureza"] not in ("leitura", "ficha") or d["localizacao"]["estado"] != "presente":
            continue
        meta, _ = ler_texto((raiz / d["localizacao"]["caminho"]).read_text(encoding="utf-8"))
        original = Path(str(meta.get("arquivo-original") or meta.get("fonte-caminho") or "")).name
        fontes = fontes_por_nome.get(original, []) if original else []
        estados = []
        for f in fontes:
            if f["localizacao"]["estado"] == "presente":
                _, corpo = ler_texto((raiz / f["localizacao"]["caminho"]).read_text(encoding="utf-8"))
                ult = ultimo_estado(f)
                estados.append(proveniencia.EstadoFonte(f["doc_uid"], ult["sha256_corpo"], ult["sha256_bytes"],
                                                        corpo=corpo, origem="atual"))
            estados.extend(estados_sqlite.get(f["doc_uid"], []))
            for p in preservados:
                if p["nome_fonte"] == original:
                    estados.append(proveniencia.EstadoFonte(
                        f["doc_uid"], p["sha256_corpo"], None, corpo=p.get("corpo"),
                        chunks=p.get("chunks"), origem="preservado_local"))
        if d["natureza"] == "leitura":
            r = proveniencia.avaliar_leitura(meta, estados, segmentador)
        else:
            r = _relacao_ficha(meta, estados)
        r.update(tipo="deriva_de", alvo=r.pop("fonte_uid"))
        r["evidencia"] = r.get("evidencia", []) + ([f"arquivo-original: {original}"] if original else [])
        d["relacoes"].append(r)
        _referencia_derivado(d, r, meta, original, referencias or {}, raiz, relatorio, segmentador)
        chave = f"{d['natureza']}:{r['relacao_nivel']}/{r.get('ancora_nivel', '-')}"
        contagem[chave] = contagem.get(chave, 0) + 1
        if d["natureza"] == "leitura" and r.get("origem_estado") == "preservado_local":
            relatorio["casos_divergentes"].append({"leitura": d["localizacao"]["caminho"],
                                                   "relacao": r["relacao_nivel"], "ancora": r["ancora_nivel"]})
        elif d["natureza"] == "leitura" and r["relacao_nivel"] in ("desconhecida", "ambigua"):
            relatorio["casos_divergentes"].append({"leitura": d["localizacao"]["caminho"],
                                                   "relacao": r["relacao_nivel"], "ancora": r["ancora_nivel"]})
    relatorio["leituras"] = contagem


def _referencia_derivado(d, r, meta, original, referencias, raiz, relatorio, segmentador) -> None:
    """Liga leitura/ficha à referência textual atual da obra, independentemente do estado.

    O estado usado na geração só é dado como demonstrado por igualdade exata
    (hash registado ou reprodução de palavras-por-chunk) com o estado atual;
    caso contrário a relação leva a ressalva explícita.
    """
    from .frontmatter import ler_texto  # noqa: PLC0415
    nome = original or Path(d["localizacao"]["caminho"]).name
    alvo, cands, chave = _referencia(referencias, nome)
    conta = relatorio.setdefault("referencias_derivados", {})
    if alvo is None:
        k = "ambigua" if len(cands) > 1 else "sem_referencia"
        conta[k] = conta.get(k, 0) + 1
        if len(cands) > 1:
            relatorio["sinalizacoes"].append({"tipo": "referencia_atual_ambigua", "doc_uid": d["doc_uid"],
                                              "caminho": d["localizacao"]["caminho"], "candidatos": sorted(
                                                  c["localizacao"]["caminho"] for c in cands)})
        return
    ult = ultimo_estado(alvo)
    demonstrado = r.get("alvo") == alvo["doc_uid"] and r.get("relacao_nivel") in ("confirmada", "provavel") \
        and r.get("estado_sha256") is not None and r.get("estado_sha256") == ult.get("sha256_corpo")
    if not demonstrado and d["natureza"] == "leitura":
        _, corpo = ler_texto((raiz / alvo["localizacao"]["caminho"]).read_text(encoding="utf-8"))
        atual = proveniencia.EstadoFonte(alvo["doc_uid"], ult.get("sha256_corpo"), ult.get("sha256_bytes"),
                                         corpo=corpo, origem="atual")
        so_atual = proveniencia.avaliar_leitura(meta, [atual], segmentador)
        demonstrado = so_atual["relacao_nivel"] in ("confirmada", "provavel")
    elif not demonstrado:
        hc, hb = meta.get("fonte-conteudo-sha256"), meta.get("fonte-sha256")
        demonstrado = bool((hc and hc == ult.get("sha256_corpo")) or (hb and hb == ult.get("sha256_bytes")))
    extra = () if demonstrado else ("ressalva: o estado textual usado na geração não está demonstrado",)
    d["relacoes"].append(_relacao_referencia(alvo, chave, demonstrado, extra))
    k = "estado_demonstrado" if demonstrado else "so_bibliografica"
    conta[k] = conta.get(k, 0) + 1


def _relacao_ficha(meta, estados):
    hc, hb = meta.get("fonte-conteudo-sha256"), meta.get("fonte-sha256")
    por_hash = [e for e in estados if (hc and e.sha256_corpo == hc) or (hb and e.sha256_bytes == hb)]
    uids = {e.fonte_uid for e in estados}
    if por_hash and len({e.fonte_uid for e in por_hash}) == 1:
        e = por_hash[0]
        return {"relacao_nivel": "confirmada", "ancora_nivel": "desconhecida", "fonte_uid": e.fonte_uid,
                "estado_sha256": e.sha256_corpo, "origem_estado": e.origem,
                "evidencia": ["hash da fonte registado na geração"]}
    if len(uids) == 1 and not (hc or hb):
        return {"relacao_nivel": "provavel", "ancora_nivel": "desconhecida", "fonte_uid": uids.pop(),
                "estado_sha256": None, "evidencia": ["apenas o nome do ficheiro de origem"]}
    return {"relacao_nivel": "ambigua" if len(uids) > 1 else "desconhecida", "ancora_nivel": "desconhecida",
            "fonte_uid": None, "estado_sha256": None, "evidencia": []}


# --- Aplicação, recuperação e reversão ---------------------------------------

class FalhaSimulada(RuntimeError):
    pass


def _journal(dir_trabalho: Path) -> Path:
    return dir_trabalho / "journal.json"


def _gravar_journal(dir_trabalho: Path, dados: dict) -> None:
    gravar_atomico(_journal(dir_trabalho), json.dumps(dados, ensure_ascii=False, indent=2).encode(),
                   manter_copia=False)


def ler_journal(dir_trabalho: Path) -> dict | None:
    p = _journal(dir_trabalho)
    return json.loads(p.read_text()) if p.exists() else None


def _backup_sqlite(origem: Path, destino: Path) -> None:
    src = sqlite3.connect(origem)
    dst = sqlite3.connect(destino)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def aplicar(plano_path: Path, raiz: Path, db: Path, caminho_registro: Path, dir_trabalho: Path, *,
            falhar_em: str | None = None) -> dict:
    """Aplica um plano revisto. Recusa-o se o estado mudou desde a elaboração."""
    def ponto(nome):
        if falhar_em == nome:
            raise FalhaSimulada(nome)

    reg, plano = carregar_plano(plano_path)
    dir_trabalho.mkdir(parents=True, exist_ok=True)
    pendente = ler_journal(dir_trabalho)
    if pendente and pendente["fase"] not in FASES_FINAIS:
        raise RuntimeError(f"Migração pendente na fase {pendente['fase']!r}: execute recuperar().")
    with bloqueio(caminho_registro):
        verificar_plano(plano, raiz, db, caminho_registro)
        anterior_sha = _sha_ficheiro(caminho_registro) if caminho_registro.is_file() else None
        candidato = dir_trabalho / "registro.candidato.jsonl"
        sha = reg.sha256()
        gravar_atomico(candidato, reg.serializar(), manter_copia=False)
        snapshot = dir_trabalho / "snapshot.sqlite"
        _backup_sqlite(db, snapshot)
        journal = {"fase": "preparado", "db": str(db), "snapshot": str(snapshot),
                   "registro": str(caminho_registro), "registro_existia": caminho_registro.exists(),
                   "registro_anterior_sha256": anterior_sha,
                   "banco_anterior": impressao_banco(db),
                   "candidato": str(candidato), "registro_sha256": sha}
        _gravar_journal(dir_trabalho, journal)
        ponto("preparado")
        conn = sqlite3.connect(db, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE")
            antes = assinatura_preservacao(conn)
            movimentos = aplicar_localizacoes(conn, reg)
            resumo = projetar(conn, reg)
            validar(conn, antes)
            ponto("antes_commit")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            journal["fase"] = "abortado"
            _gravar_journal(dir_trabalho, journal)
            raise
        finally:
            conn.close()
        journal["fase"] = "banco_confirmado"
        _gravar_journal(dir_trabalho, journal)
        ponto("banco_confirmado")
        caminho_registro.parent.mkdir(parents=True, exist_ok=True)
        reg.gravar(caminho_registro)
        journal["fase"] = "concluido"
        _gravar_journal(dir_trabalho, journal)
    return {"movimentos_sqlite": movimentos, **resumo, "registro_sha256": sha}


def recuperar(dir_trabalho: Path) -> str:
    journal = ler_journal(dir_trabalho)
    if journal is None or journal["fase"] in FASES_FINAIS:
        return journal["fase"] if journal else "sem_migracao"
    if journal["fase"] == "preparado":
        # A transação SQLite não chegou a confirmar: o banco está intacto.
        journal["fase"] = "abortado"
    elif journal["fase"] == "banco_confirmado":
        dados = Path(journal["candidato"]).read_bytes()
        reg = Registro.desserializar(dados)
        if reg.sha256() != journal["registro_sha256"]:
            raise RuntimeError("Registo candidato corrompido; recuperação recusada.")
        conn = sqlite3.connect(f"file:{journal['db']}?mode=ro", uri=True)
        try:
            projetado = conn.execute("SELECT valor FROM p6_meta WHERE chave='registro_sha256'").fetchone()
        finally:
            conn.close()
        if not projetado or projetado[0] != journal["registro_sha256"]:
            raise RuntimeError("O banco não corresponde ao registo candidato; recuperação recusada.")
        Path(journal["registro"]).parent.mkdir(parents=True, exist_ok=True)
        reg.gravar(Path(journal["registro"]))
        journal["fase"] = "concluido"
    _gravar_journal(dir_trabalho, journal)
    return journal["fase"]


def reverter(dir_trabalho: Path) -> str:
    journal = ler_journal(dir_trabalho)
    if journal is None:
        raise RuntimeError("Sem journal: nada a reverter.")
    _backup_sqlite(Path(journal["snapshot"]), Path(journal["db"]))
    registro = Path(journal["registro"])
    bak = registro.with_name(registro.name + ".bak")
    if journal["registro_existia"] and bak.exists():
        gravar_atomico(registro, bak.read_bytes(), manter_copia=False)
    elif not journal["registro_existia"] and registro.exists():
        os.replace(registro, registro.with_name(registro.name + ".revertido"))
    journal["fase"] = "revertido"
    _gravar_journal(dir_trabalho, journal)
    return "revertido"


def _p6_sha(db: Path) -> str | None:
    conn = sqlite3.connect(f"file:{Path(db).resolve().as_posix()}?mode=ro", uri=True)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='p6_meta'").fetchone():
            return None
        r = conn.execute("SELECT valor FROM p6_meta WHERE chave='registro_sha256'").fetchone()
        return r[0] if r else None
    finally:
        conn.close()


def verificar_coerencia(dir_trabalho: Path) -> dict:
    """Confere SQLite, registo externo e journal entre si (só leitura)."""
    journal = ler_journal(dir_trabalho)
    if journal is None:
        return {"fase": "sem_migracao", "coerente": True, "problemas": []}
    fase, problemas = journal["fase"], []
    registro = Path(journal["registro"])
    reg_sha = _sha_ficheiro(registro) if registro.is_file() else None
    reg_logico = Registro.carregar(registro).sha256() if registro.is_file() else None
    banco_p6 = _p6_sha(Path(journal["db"]))
    if fase == "concluido":
        if reg_logico != journal["registro_sha256"]:
            problemas.append("registo diverge do candidato aplicado")
        if banco_p6 != journal["registro_sha256"]:
            problemas.append("projeção SQLite diverge do registo aplicado")
    elif fase in ("abortado", "revertido"):
        if reg_sha != journal["registro_anterior_sha256"]:
            problemas.append("registo não corresponde ao estado anterior à migração")
        if banco_p6 == journal["registro_sha256"]:
            problemas.append("projeção do plano abortado presente no SQLite")
        if fase == "revertido" and impressao_banco(Path(journal["db"])) != journal["banco_anterior"]:
            problemas.append("banco revertido difere do snapshot anterior")
    else:
        problemas.append(f"migração pendente na fase {fase!r}: execute recuperar()")
    return {"fase": fase, "coerente": not problemas, "problemas": problemas}
