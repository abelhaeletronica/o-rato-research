"""Operação corrente depois da migração: resolver movimentos e reprojetar.

Usado por operações locais de escrita (Farejar). Sem registo (migração ainda
não aplicada) não faz nada. Nunca altera Markdown, textos indexados, hashes
ou embeddings: só o registo e `documentos.caminho` de
documentos movidos e as tabelas p6_*.
"""

from __future__ import annotations

import sqlite3
import json
from datetime import datetime
from pathlib import Path

from .projecao import aplicar_localizacoes, assinatura_preservacao, projetar, validar
from .registro import Registro, bloqueio
from .resolver import garantir_resolucao

REGISTRO_RELATIVO = Path("proveniencia") / "identidades" / "registro.jsonl"


def registrar_conversao_pdf(raiz: Path, pdf: Path, markdown: Path, pdf_sha256: str) -> str | None:
    """Regista no P6 a fonte binária e o Markdown acabado de converter.

    Só atua no fluxo documental da raiz do Rato. O PDF nunca entra no índice
    textual; o seu SHA-256 integral é o estado material da relação.
    """
    from .contrato import novo_doc_uid, normalizar_caminho, sha256_bytes, sha256_texto, impressao
    from .frontmatter import ler_texto, doc_uid_do_meta
    from .registro import novo_documento
    from .resolver import Observacao, _vincular

    raiz = Path(raiz).resolve()
    try:
        pdf_rel = normalizar_caminho(pdf.resolve().relative_to(raiz).as_posix())
        md_rel = normalizar_caminho(markdown.resolve().relative_to(raiz).as_posix())
    except ValueError:
        return None  # conversão externa ao corpus, sem registo P6 local
    if not pdf_rel.startswith("fontes/PDF/") or not md_rel.startswith(("textos-por-limpar/", "textos-limpos/")):
        return None
    registro = caminho_registro(raiz)
    if not registro.is_file():
        raise RuntimeError("Registro P6 ausente; conversão não pode confirmar a derivação")
    pdf_bytes = pdf.read_bytes()
    if sha256_bytes(pdf_bytes) != pdf_sha256:
        raise ValueError("PDF alterado durante a conversão")
    md_bytes = markdown.read_bytes()
    meta, corpo = ler_texto(md_bytes.decode("utf-8"))
    uid, erro = doc_uid_do_meta(meta)
    if erro or not uid:
        raise ValueError("Markdown novo sem doc_uid P6 válido")
    origem = meta.get("fonte-original")
    if (not isinstance(origem, dict) or origem.get("nome") != pdf.name
            or origem.get("bytes") != len(pdf_bytes) or origem.get("sha256") != pdf_sha256
            or (meta.get("conversao") or {}).get("pdf-sha256") != pdf_sha256):
        raise ValueError("Metadados de conversão não demonstram o PDF usado")
    agora = datetime.now().isoformat(timespec="seconds")
    with bloqueio(registro):
        reg = Registro.carregar(registro)
        antes = reg.sha256()
        if any(d["natureza"] != "pdf" and d["localizacao"]["caminho"] == pdf_rel
               and d["localizacao"]["estado"] == "presente" for d in reg):
            raise ValueError("Caminho PDF ocupado por outra natureza P6")
        ocupantes_pdf = [d for d in reg if d["natureza"] == "pdf"
                         and d["localizacao"]["caminho"] == pdf_rel]
        if len(ocupantes_pdf) > 1:
            raise ValueError("Identidade P6 ambígua para o PDF")
        fonte = ocupantes_pdf[0] if ocupantes_pdf else reg.adicionar(novo_documento(novo_doc_uid(), "pdf"))
        if fonte["localizacao"]["caminho"] != pdf_rel:
            fonte["ocorrencias"].append({"caminho": pdf_rel, "desde": agora, "ate": None, "nivel": "confirmada"})
        fonte["localizacao"].update(caminho=pdf_rel, estado="presente", nivel="confirmada")
        if not fonte["estados"] or fonte["estados"][-1].get("sha256_bytes") != pdf_sha256:
            fonte["estados"].append({"sha256_corpo": None, "sha256_bytes": pdf_sha256,
                                    "desde": agora, "nivel": "confirmada", "origem": "conversao"})
        derivado = reg.get(uid)
        if derivado is None:
            ocupantes_md = [d for d in reg if d["localizacao"]["caminho"] == md_rel
                            and d["localizacao"]["estado"] == "presente"]
            if ocupantes_md:
                raise ValueError("Caminho Markdown ocupado por outra identidade P6")
            derivado = reg.adicionar(novo_documento(uid, "markdown_fonte"))
        local_anterior = derivado["localizacao"]["caminho"]
        if derivado["natureza"] != "markdown_fonte" or (local_anterior not in (None, md_rel)
                and (raiz / local_anterior).exists()):
            raise ValueError("Identidade do Markdown contraditória")
        obs = Observacao(md_rel, sha256_bytes(md_bytes), sha256_texto(corpo), impressao(corpo), uid,
                         None, meta.get("rato_id"), meta)
        _vincular(derivado, obs, "confirmada", agora, {"eventos": []})
        relacao = {"tipo": "deriva_de", "alvo": fonte["doc_uid"], "estado_sha256": pdf_sha256,
                   "relacao_nivel": "confirmada", "ancora_nivel": "confirmada",
                   "evidencia": ["SHA-256 integral do PDF conferido na conversão"]}
        anteriores = [r for r in derivado["relacoes"] if r["tipo"] == "deriva_de"]
        if anteriores and any(r.get("alvo") != relacao["alvo"] for r in anteriores):
            raise ValueError("Derivação PDF→Markdown contraditória")
        if not any(r.get("alvo") == relacao["alvo"] and r.get("estado_sha256") == pdf_sha256
                   for r in anteriores):
            derivado["relacoes"].append(relacao)
        if sha256_bytes(pdf.read_bytes()) != pdf_sha256 or sha256_bytes(markdown.read_bytes()) != sha256_bytes(md_bytes):
            raise ValueError("Fonte ou Markdown alterado antes do registo P6")
        if reg.sha256() != antes:
            reg.gravar(registro)
        return fonte["doc_uid"]


def sincronizar_indice_ativo(db: Path, *, reprojetar: bool = False) -> bool:
    """Sincroniza P6 apenas na base ativa da raiz corrente."""
    from config_rato import SQLITE_BUSCA_PADRAO, raiz_da_base_ativa

    raiz = Path.cwd()
    raiz_ativa = raiz_da_base_ativa(db)
    if raiz_ativa is None or raiz_ativa.resolve() != raiz.resolve() \
            or Path(db).resolve() != (raiz / SQLITE_BUSCA_PADRAO).resolve():
        return True
    if not caminho_registro(raiz).is_file():
        return True
    from banco_rato import bloqueio_indice
    try:
        with bloqueio_indice(db):
            resultado = sincronizar(raiz, db, reprojetar=reprojetar)
    except Exception as exc:
        print(f"AVISO identidades: sincronização indisponível ({exc}); caminhos podem estar desatualizados.")
        return False
    if resultado and resultado.get("movimentos_sqlite"):
        for mov in resultado["movimentos_sqlite"]:
            print(f"Identidades: {mov['de']} -> {mov['para']}")
    return True


def preparar_fonte(db: Path, fonte: Path, corpo_sha256: str) -> str | None:
    """Conhece a identidade material da fonte antes das etapas generativas."""
    from config_rato import exigir_corpus_na_base_ativa, raiz_da_base_ativa
    from .contrato import impressao, natureza_por_caminho, normalizar_caminho, sha256_bytes, sha256_texto
    from .frontmatter import ler_texto, doc_uid_do_meta
    from .registro import novo_documento
    from .resolver import Observacao, _vincular

    raiz = raiz_da_base_ativa(db)
    if raiz is None or not caminho_registro(raiz).is_file():
        return None
    exigir_corpus_na_base_ativa(db, fonte)
    rel = normalizar_caminho((fonte.relative_to(raiz) if fonte.is_absolute() else fonte).as_posix())
    dados = (raiz / rel).read_bytes()
    meta, corpo = ler_texto(dados.decode("utf-8"))
    if sha256_texto(corpo) != corpo_sha256:
        raise ValueError("A fonte mudou depois da leitura inicial")
    uid, erro = doc_uid_do_meta(meta)
    if erro:
        raise ValueError(f"Identidade inválida na fonte: {erro}")
    obs = Observacao(rel, sha256_bytes(dados), corpo_sha256, impressao(corpo), uid,
                     None, meta.get("rato_id"), meta)
    registro = caminho_registro(raiz)
    with bloqueio(registro):
        reg = Registro.carregar(registro)
        candidatos = [d for d in reg if d["localizacao"]["caminho"] == rel
                      and d["localizacao"]["estado"] == "presente"]
        if uid:
            doc = reg.get(uid)
            if doc is None:
                if candidatos:
                    raise ValueError("Caminho da fonte ocupado por outra identidade")
                doc = reg.adicionar(novo_documento(uid, natureza_por_caminho(rel)))
            elif any(d["doc_uid"] != uid for d in candidatos):
                raise ValueError("Caminho da fonte ocupado por outra identidade")
        elif len(candidatos) == 1:
            doc = candidatos[0]
        elif not candidatos:
            # Resolver a árvore em memória, persistindo só o movimento desta fonte.
            from .resolver import resolver_leitura, ultimo_estado

            agora = datetime.now().isoformat(timespec="seconds")
            _, relatorio = resolver_leitura(raiz, registro, agora)
            movimentos = [e for e in relatorio["eventos"]
                          if e["tipo"] == "movimento" and e["para"] == rel]
            doc = reg.get(movimentos[0]["doc_uid"]) if len(movimentos) == 1 else None
            if (not doc or doc["uid_no_ficheiro"] or not movimentos[0]["de"]
                    or (ultimo_estado(doc) or {}).get("sha256_bytes") != obs.sha_bytes
                    or (raiz / movimentos[0]["de"]).exists()
                    or (raiz / rel).read_bytes() != dados):
                raise ValueError("Fonte histórica sem identidade canónica inequívoca")
            _vincular(doc, obs, "inferida", agora, {"eventos": []})
            reg.gravar(registro)
            return doc["doc_uid"]
        else:
            raise ValueError("Fonte histórica sem identidade canónica inequívoca")
        antes = reg.sha256()
        _vincular(doc, obs, "confirmada", datetime.now().isoformat(timespec="seconds"), {"eventos": []})
        if reg.sha256() != antes:
            reg.gravar(registro)
        return doc["doc_uid"]


def confirmar_derivacao(conn: sqlite3.Connection, documento_id: int, pai_id: int,
                        *, estado_pai_esperado: str | None = None) -> None:
    """Regista uma derivação material e reprojeta P6; uma repetição é idempotente."""
    from config_rato import arquivo_da_conexao, exigir_corpus_na_base_ativa, raiz_da_base_ativa
    from .contrato import impressao, natureza_por_caminho, normalizar_caminho, sha256_bytes, sha256_texto
    from .frontmatter import ler_texto, doc_uid_do_meta
    from .registro import novo_documento
    from .resolver import Observacao, _vincular

    raiz = raiz_da_base_ativa(arquivo_da_conexao(conn))
    if raiz is None:
        return  # Índice experimental sem registo P6.
    caminho = caminho_registro(raiz)
    if not caminho.is_file():
        return  # Instalação anterior à migração P6.
    linha = conn.execute("SELECT caminho, meta_json, identidade_status, deriva_de_documento_id, papel "
                         "FROM documentos WHERE id = ?", (documento_id,)).fetchone()
    pai = conn.execute("SELECT caminho, meta_json, identidade_status, papel FROM documentos WHERE id = ?",
                       (pai_id,)).fetchone()
    if not linha or not pai or linha["deriva_de_documento_id"] != pai_id:
        raise ValueError("Derivação documental inconsistente")
    if linha["identidade_status"] != "confirmada" or pai["identidade_status"] != "confirmada":
        raise ValueError("Derivação exige documentos materiais confirmados")
    if (linha["papel"], pai["papel"]) not in (("leitura", "fonte_textual"), ("ficha", "leitura")):
        raise ValueError("Papéis documentais incompatíveis com a derivação")
    exigir_corpus_na_base_ativa(arquivo_da_conexao(conn), linha["caminho"])
    exigir_corpus_na_base_ativa(arquivo_da_conexao(conn), pai["caminho"])
    destino = Path(linha["caminho"])
    relativo = normalizar_caminho((destino.relative_to(raiz) if destino.is_absolute() else destino).as_posix())
    dados = (raiz / relativo).read_bytes()
    meta, corpo = ler_texto(dados.decode("utf-8"))
    uid, erro = doc_uid_do_meta(meta)
    if erro or not uid or uid != json.loads(linha["meta_json"] or "{}").get("doc_uid"):
        raise ValueError("Identidade material diverge da reserva")
    obs = Observacao(relativo, sha256_bytes(dados), sha256_texto(corpo), impressao(corpo), uid,
                     None, meta.get("rato_id"), meta)
    with bloqueio(caminho):
        reg = Registro.carregar(caminho)
        antes_registo = reg.sha256()
        pai_caminho = Path(pai["caminho"])
        pai_rel = normalizar_caminho((pai_caminho.relative_to(raiz) if pai_caminho.is_absolute()
                                     else pai_caminho).as_posix())
        candidatos = [d for d in reg if d["localizacao"]["caminho"] == pai_rel
                      and d["localizacao"]["estado"] == "presente"]
        pai_uid = json.loads(pai["meta_json"] or "{}").get("doc_uid")
        if pai_uid:
            candidatos = [d for d in candidatos if d["doc_uid"] == pai_uid]
        if len(candidatos) != 1:
            raise ValueError("Identidade canónica do documento pai não resolvida")
        ancestral = candidatos[0]
        pai_dados = (raiz / pai_rel).read_bytes()
        pai_meta, pai_corpo = ler_texto(pai_dados.decode("utf-8"))
        pai_hash = sha256_texto(pai_corpo)
        if estado_pai_esperado is None or estado_pai_esperado != pai_hash:
            raise ValueError("Estado material usado na geração não demonstrado")
        if linha["papel"] == "leitura" and (meta.get("fonte-sha256") != sha256_bytes(pai_dados)
                                             or meta.get("fonte-conteudo-sha256") != pai_hash
                                             or meta.get("fonte-doc", ancestral["doc_uid"]) != ancestral["doc_uid"]):
            raise ValueError("Hash ou identidade do Markdown lido diverge da leitura")
        pai_uid_material, erro_pai = doc_uid_do_meta(pai_meta)
        if erro_pai or (pai_uid_material is not None and pai_uid_material != ancestral["doc_uid"]):
            raise ValueError("Identidade material do documento pai diverge do registo")
        derivado = reg.get(uid)
        if derivado is None:
            derivado = reg.adicionar(novo_documento(uid, natureza_por_caminho(relativo),
                                                    rato_id=meta.get("rato_id")))
        if derivado["natureza"] != natureza_por_caminho(relativo):
            raise ValueError("Natureza documental divergente da reserva")
        if derivado["localizacao"]["caminho"] not in (None, relativo):
            raise ValueError("Identidade documental ocupada noutro caminho")
        _vincular(derivado, obs, "confirmada", datetime.now().isoformat(timespec="seconds"),
                  {"eventos": []})
        evidencia = ("fonte textual efetivamente lida" if linha["papel"] == "leitura" else
                     "leituras canónicas utilizadas na consolidação e materializadas na leitura"
                     if meta.get("formato-geracao") == "json_schema" else
                     "conteúdo da leitura utilizado na consolidação")
        relacao = {"tipo": "deriva_de", "alvo": ancestral["doc_uid"],
                   "estado_sha256": pai_hash,
                   "relacao_nivel": "confirmada", "ancora_nivel": "confirmada",
                   "parametros": {"derivado_estado_sha256": obs.sha_corpo},
                   "evidencia": [evidencia, "deriva_de_documento_id confirmado durante a produção"]}
        anteriores = [r for r in derivado["relacoes"] if r["tipo"] == "deriva_de"]
        if anteriores and any(r.get("alvo") != relacao["alvo"] for r in anteriores):
            raise ValueError("Relação de derivação anterior divergente")
        if not any(r.get("alvo") == relacao["alvo"] and r.get("estado_sha256") == pai_hash
                   and (r.get("parametros") or {}).get("derivado_estado_sha256") == obs.sha_corpo
                   for r in anteriores):
            derivado["relacoes"].append(relacao)
        reg_hash = reg.sha256()
        if reg_hash != antes_registo:
            reg.gravar(caminho)
        else:
            meta_p6 = conn.execute("SELECT valor FROM p6_meta WHERE chave='registro_sha256'").fetchone() \
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='p6_meta'").fetchone() else None
            linha_p6 = conn.execute("SELECT doc_uid FROM p6_linhas WHERE documento_id=?", (documento_id,)).fetchone() \
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='p6_linhas'").fetchone() else None
            if meta_p6 and meta_p6[0] == reg_hash and linha_p6 and linha_p6[0] == uid:
                return
        conn.execute("BEGIN IMMEDIATE")
        try:
            antes = assinatura_preservacao(conn)
            projetar(conn, reg)
            validar(conn, antes)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise


def caminho_registro(raiz: Path) -> Path:
    return Path(raiz) / REGISTRO_RELATIVO


def sincronizar(raiz: Path, db: Path, *, registro: Path | None = None, agora: str | None = None,
                forcar: bool = False, reprojetar: bool = False) -> dict | None:
    registro = registro or caminho_registro(raiz)
    if not registro.is_file():
        return None
    agora = agora or datetime.now().isoformat(timespec="seconds")
    rel = garantir_resolucao(Path(raiz), registro, agora, forcar=forcar)
    with bloqueio(registro):
        reg = Registro.carregar(registro)
        conn = sqlite3.connect(db, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            atual = conn.execute(
                "SELECT valor FROM p6_meta WHERE chave='registro_sha256'").fetchone() \
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='p6_meta'").fetchone() else None
            if rel is None and not reprojetar and atual and atual[0] == reg.sha256():
                from fts_busca_integral import ativo as integral_ativo
                if not integral_ativo(conn):
                    return {"alterado": False}
                conn.execute("BEGIN IMMEDIATE")
                try:
                    from fts_integral_v2 import sincronizar_conn
                    integral = sincronizar_conn(conn, Path(raiz))
                    conn.execute("COMMIT")
                    return {"alterado": False, "fts_integral": integral}
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
            conn.execute("BEGIN IMMEDIATE")
            try:
                antes = assinatura_preservacao(conn)
                movimentos = aplicar_localizacoes(conn, reg)
                resumo = projetar(conn, reg)
                # Restaurar referências bibliográficas materiais órfãs somente
                # depois de reprojetar as identidades canónicas P6.
                from identificadores_bibliograficos import religar_origens_p6
                resumo["identificadores"] = religar_origens_p6(conn, Path(raiz))
                validar(conn, antes)
                # Os gatilhos P6 invalidam o FTS durante a reprojeção.
                # Repor o índice antes do COMMIT preserva o estado anterior se falhar.
                from fts_busca_integral import ativo as integral_ativo
                if integral_ativo(conn):
                    from fts_integral_v2 import sincronizar_conn
                    resumo["fts_integral"] = sincronizar_conn(conn, Path(raiz))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
    return {"alterado": True, "movimentos_sqlite": movimentos, **resumo,
            "sinalizacoes": (rel or {}).get("sinalizacoes", [])}
