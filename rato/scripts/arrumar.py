#!/usr/bin/env python3
"""Manutenção textual e vetorial do Rato; modelos apenas sob seleção explícita.

Executar a partir da raiz do corpus com o Python dedicado do Rato.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

from banco_rato import (podar_indice, bloqueio_indice, conectar_indice_textual, inserir_documento_textual)
from config_rato import (
    fonte_para_indexacao, PASTAS_DO_CORPUS, SQLITE_BUSCA_PADRAO, EMBEDDINGS_DOCUMENTAIS_DIR_PADRAO,
    descoberta_permitida, ficheiro_regular, pertence_ao_corpus, raiz_da_base_ativa,
    TEXTOS_ENTRADA_PADRAO,
)
from documentos_rato import hash_corpo_indexado as hash_texto, ler_documento_indexado as ler_documento, gravar_texto
from identidade_documental.operacao import sincronizar_indice_ativo


def inserir_documento(conn, doc, modelo_embedding=None):
    if modelo_embedding is not None:
        raise ValueError("Arrumar textual não produz embeddings")
    return inserir_documento_textual(conn, doc)


def _escopo_poda(rel: Path) -> bool:
    # A P6 pode já ter movido a linha de uma fonte de volta para revisão.
    # O catálogo de produções é independente da varredura das fontes.
    return rel.parts[:1] != ("fichas",)


def arquivos_fontes(raiz: Path) -> list[Path]:
    diretorio = raiz / TEXTOS_ENTRADA_PADRAO
    if not diretorio.is_dir() or diretorio.is_symlink():
        raise RuntimeError("Diretório de fontes ausente ou simbólico")
    relativos = (p.relative_to(raiz) for p in diretorio.iterdir())
    return sorted(rel for rel in relativos if fonte_para_indexacao(rel) and ficheiro_regular(raiz, rel))


def _abrir_somente_leitura(db: Path):
    if not db.is_file():
        return None
    conn = sqlite3.connect(f"file:{db.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def _estado(conn, raiz: Path, rel: Path) -> tuple[str, str | None]:
    if conn is None:
        return "novo", None
    linha = conn.execute("SELECT id, hash, meta_json, obra_id, papel, deriva_de_documento_id "
                         "FROM documentos WHERE caminho=?", (str(rel),)).fetchone()
    if linha is None:
        return "novo", None
    doc = ler_documento(raiz / rel)
    try:
        json.loads(linha["meta_json"])
    except (TypeError, ValueError):
        return "inconsistencia", "meta_json inválido"
    for campo in ("obra_id", "papel", "deriva_de_documento_id"):
        if doc.meta.get(campo) is not None and linha[campo] != doc.meta[campo]:
            return "conflito_identidade", f"{campo} diverge da fonte"
    chunks = conn.execute("SELECT id, parte, texto, hash, embedding_json FROM chunks WHERE documento_id=? ORDER BY parte",
                          (linha["id"],)).fetchall()
    if not chunks:
        return "modificado", "documento sem chunks; reconstrução textual prevista"
    if [chunk["parte"] for chunk in chunks] != list(range(1, len(chunks) + 1)):
        return "inconsistencia", "numeração dos chunks divergente"
    vetores = sum(chunk["embedding_json"] is not None for chunk in chunks)
    from fts_busca_integral import ativo
    integral = ativo(conn)
    for chunk in chunks:
        if chunk["hash"] != hash_texto(chunk["texto"]):
            return "inconsistencia", f"hash do chunk {chunk['parte']} divergente"
        if not integral and conn.execute("SELECT 1 FROM passagens_fts WHERE rowid=?", (chunk["id"],)).fetchone() is None:
            return "inconsistencia", f"FTS ausente para o chunk {chunk['parte']}"
    if linha["hash"] != hash_texto(doc.corpo):
        return "modificado", f"{vetores} vetor(es) SQLite obsoleto(s) serão substituídos" if vetores else None
    return "inalterado", None


def plano(raiz: Path, db: Path) -> dict:
    if not all((raiz / p).is_dir() for p in PASTAS_DO_CORPUS[:2]):
        raise RuntimeError("Raiz incompleta: textos-limpos/ e fichas/ são necessários")
    conn = _abrir_somente_leitura(db)
    try:
        arquivos = arquivos_fontes(raiz)
        itens = []
        for rel in arquivos:
            estado, detalhe = _estado(conn, raiz, rel)
            itens.append({"caminho": str(rel), "estado": estado, **({"detalhe": detalhe} if detalhe else {})})
        if conn is not None:
            for linha in conn.execute("SELECT id, caminho FROM documentos ORDER BY caminho"):
                rel = Path(linha["caminho"])
                if not _escopo_poda(rel) or (pertence_ao_corpus(rel) and ficheiro_regular(raiz, rel)):
                    continue
                vetores = conn.execute("SELECT count(*) FROM chunks WHERE documento_id=? AND embedding_json IS NOT NULL",
                                       (linha["id"],)).fetchone()[0]
                itens.append({"caminho": str(rel), "estado": "removido_ou_nao_autorizado",
                              "detalhe": (f"fonte indisponível ou excluída; {vetores} vetor(es) SQLite "
                                          "serão eliminados pela poda") if vetores else "fonte indisponível ou excluída"})
        return {"raiz": str(raiz), "db": str(db), "itens": itens}
    finally:
        if conn is not None:
            conn.close()


def mapear_estrutura(raiz, db, documento=None, *, executar=False):
    """Atualiza exclusivamente o mapa editorial, sem reprojetar o índice."""
    from arrumar_vetorial import fonte_aprovada
    from estrutura_documental import atualizar
    if not db.is_file():
        raise ValueError("Índice documental ausente.")
    with bloqueio_indice(db, nao_bloqueante=True):
        with closing(sqlite3.connect(db) if executar else _abrir_somente_leitura(db)) as conn, conn:
            if executar:
                conn.execute("BEGIN IMMEDIATE")
            if documento is not None:
                fontes = [fonte_aprovada(raiz, documento)]
            else:
                fontes = [Path(row[0]) for row in conn.execute("""
                    SELECT caminho_atual FROM p6_documentos WHERE natureza='markdown_fonte'
                    AND localizacao_estado='presente' AND aprovado_sha256=estado_sha256
                    AND habitual=1 AND experimental=0 ORDER BY caminho_atual""")
                    if Path(row[0]).parent == Path("textos-limpos")]
            resultado = {}
            for rel in fontes:
                rel = fonte_aprovada(raiz, rel)
                resultado[str(rel)] = atualizar(conn, raiz, rel, exigir=True, gravar=executar)
            return {"gravado": executar, "documentos": resultado}


def _mapear_indexados(raiz, db, arquivos):
    from estrutura_documental import atualizar
    if raiz_da_base_ativa(db) is None:
        return
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        for rel in arquivos:
            if fonte_para_indexacao(rel) and ficheiro_regular(raiz, rel):
                atualizar(conn, raiz, rel)


def texto(raiz: Path, db: Path) -> dict:
    with bloqueio_indice(db, nao_bloqueante=True):
        if db.is_file() and not sincronizar_indice_ativo(db):
            raise RuntimeError("Sincronização P6 indisponível antes da indexação")
        previsto = plano(raiz, db)
        assinaturas = {x["caminho"]: hash_texto(ler_documento(raiz / x["caminho"]).corpo)
                       for x in previsto["itens"] if x["estado"] in ("novo", "modificado", "inalterado")}
        estruturais = [x for x in previsto["itens"] if x["estado"] == "inconsistencia"]
        conflitos = [x for x in previsto["itens"] if x["estado"] == "conflito_identidade"]
        if estruturais:
            raise RuntimeError("Conflitos estruturais impedem a indexação: "
                               + ", ".join(x["caminho"] for x in estruturais))
        # A criação do schema antecede a transação: executescript faz commit implícito.
        conn = conectar_indice_textual(db)
        try:
            conn.commit()
            conn.execute("BEGIN IMMEDIATE")
            try:
                # Reavaliar sob o bloqueio SQLite para detectar escritores concorrentes.
                atual = plano(raiz, db)
                if atual["itens"] != previsto["itens"]:
                    raise RuntimeError("Índice ou corpus alterado durante a preparação; repita a operação")
                removidos = podar_indice(conn, raiz, escopo=_escopo_poda)
                if removidos is None:
                    raise RuntimeError("Raiz do corpus indisponível; poda recusada")
                contagem = {"indexado": 0, "atualizado": 0, "pulado": 0}
                for item in previsto["itens"]:
                    if item["estado"] not in ("novo", "modificado", "inalterado"):
                        continue
                    rel = Path(item["caminho"])
                    doc = ler_documento(raiz / rel)
                    if hash_texto(doc.corpo) != assinaturas[str(rel)]:
                        raise RuntimeError(f"Fonte alterada durante a indexação: {rel}")
                    doc.caminho = rel
                    status = inserir_documento(conn, doc, None)
                    if hash_texto(ler_documento(raiz / rel).corpo) != assinaturas[str(rel)]:
                        raise RuntimeError(f"Fonte alterada durante a indexação: {rel}")
                    contagem[status] = contagem.get(status, 0) + 1
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        finally:
            conn.close()
        # Identidades P6 só são sincronizadas pela rotina existente na base ativa.
        p6_ok = sincronizar_indice_ativo(
            db, reprojetar=bool(removidos or contagem["indexado"] or contagem["atualizado"]))
        integral = None
        if p6_ok:
            from fts_documentos import sincronizar_se_ativo
            integral = sincronizar_se_ativo(db, raiz)
            _mapear_indexados(raiz, db, (Path(x["caminho"]) for x in previsto["itens"]
                                          if x["estado"] in ("novo", "modificado", "inalterado")))
        return {"removidos": removidos, "contagem": contagem, "conflitos": conflitos,
                "p6_pendente": not p6_ok, "fts_integral": integral}


def _gravar_documento(conn, raiz, rel, *, exigir_aprovacao=False):
    origem = raiz / rel
    doc = ler_documento(origem)
    doc.caminho = rel
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if exigir_aprovacao:
            aprovado = conn.execute("""
                SELECT 1 FROM p6_documentos WHERE caminho_atual=? AND natureza='markdown_fonte'
                AND localizacao_estado='presente' AND aprovado_sha256=? AND estado_sha256=aprovado_sha256
                AND habitual=1 AND experimental=0
            """, (str(rel), hash_texto(doc.corpo))).fetchone()
            if not aprovado or not doc.corpo.strip():
                raise ValueError(f"Original vazio ou sem aprovação P6 para a versão atual: {rel}")
        status = inserir_documento(conn, doc)
        if hash_texto(ler_documento(origem).corpo) != hash_texto(doc.corpo):
            raise RuntimeError(f"Fonte alterada durante a indexação: {rel}")
    return status


def indexar_lista_legada(raiz: Path, db: Path, arquivos: list[Path], *, lista_explicita: bool = True) -> dict:
    """Compatibilidade do publicador: indexa apenas a lista explícita na cópia.

    A seleção publicável continua a cargo de rato-publicar. Nenhum vetor é
    produzido; a escrita textual usa os mesmos contratos do Arrumar.
    """
    contagem = {"indexado": 0, "atualizado": 0, "pulado": 0, "incompleto": 0, "erro": 0}
    with bloqueio_indice(db):
        p6_antes = sincronizar_indice_ativo(db) if db.is_file() else True
        if not p6_antes:
            raise RuntimeError("Sincronização P6 indisponível antes da indexação")
        ativa = raiz_da_base_ativa(db) is not None
        if ativa and db.is_file():
            conn_poda = conectar_indice_textual(db)
            try:
                conn_poda.execute("BEGIN IMMEDIATE")
                removidos = podar_indice(conn_poda, raiz, escopo=_escopo_poda)
                conn_poda.commit()
            except BaseException:
                conn_poda.rollback()
                raise
            finally:
                conn_poda.close()
            if removidos:
                sincronizar_indice_ativo(db, reprojetar=True)
        conn = conectar_indice_textual(db)
        try:
            conn.commit()
            for rel in arquivos:
                try:
                    if (lista_explicita and (rel.is_absolute() or ".." in rel.parts)
                            or rel.suffix.lower() != ".md"):
                        raise ValueError("Lista de documentos para indexação inválida")
                    if (ativa and not fonte_para_indexacao(rel) or not descoberta_permitida(rel) or
                            (not rel.is_absolute() and not ficheiro_regular(raiz, rel)) or
                            (rel.is_absolute() and (not rel.is_file() or rel.is_symlink()))):
                        print(f"IGNORADO {rel}: fora dos índices de recuperação (não aprovado ou fora dos diretórios documentais autorizados).")
                        continue
                    status = _gravar_documento(conn, raiz, rel)
                    contagem[status] += 1
                except Exception as exc:
                    conn.rollback()
                    contagem["erro"] += 1
                    print(f"ERRO {rel}: {exc}")
        finally:
            conn.close()
        p6_depois = sincronizar_indice_ativo(
            db, reprojetar=bool(contagem["indexado"] or contagem["atualizado"]))
        if p6_depois and not contagem["erro"]:
            _mapear_indexados(raiz, db, arquivos)
        if not (p6_antes and p6_depois):
            contagem["p6_pendente"] = True
            contagem["erro"] += 1
    return contagem


def _verificar_original(raiz, db, plano):
    """Confere a mesma versão no arquivo, na identidade P6 e no FTS5 integral."""
    rel = plano["caminho"]
    if (not ficheiro_regular(raiz, rel) or
            hashlib.sha256((raiz / rel).read_bytes()).hexdigest() != plano["fonte_sha256"]):
        raise RuntimeError("A fonte mudou durante a indexação. Repita o Arrumar.")
    with closing(_abrir_somente_leitura(db)) as conn:
        linha = conn.execute("""
            SELECT f.texto FROM documentos_fts_integral f
            JOIN documentos_fts_proveniencia v ON v.documento_id=f.rowid
            JOIN documentos_fts_meta m ON m.documento_id=f.rowid
            JOIN documentos d ON d.id=f.rowid
            JOIN p6_linhas l ON l.documento_id=d.id AND l.papel_linha='atual'
            JOIN p6_documentos p ON p.doc_uid=l.doc_uid
            WHERE v.doc_uid=? AND p.doc_uid=v.doc_uid AND v.caminho=? AND d.caminho=v.caminho
              AND v.ficheiro_sha256=? AND p.aprovado_sha256=d.hash
              AND m.natureza='markdown_fonte' AND m.aprovado=1 AND m.habitual=1 AND m.experimental=0
        """, (plano["doc_uid"], rel, plano["fonte_sha256"])).fetchone()
    if not linha or linha["texto"] != ler_documento(raiz / rel).corpo:
        raise RuntimeError("Original sem aprovação P6 ou sem texto correspondente no FTS5.")


def indexar_original(raiz: Path, db: Path, documento: Path) -> dict:
    """Incorpora uma fonte na biblioteca ativa sem podar nem vetorizar outras obras."""
    from arrumar_vetorial import fonte_aprovada, planejar_flexivel, vetorizar_local
    from fts_integral_v2 import ativo
    from identidade_documental.operacao import caminho_registro

    raiz = raiz.resolve()
    db = db.resolve()
    if (raiz != Path.cwd().resolve() or raiz_da_base_ativa(db) != raiz
            or not db.is_file() or not caminho_registro(raiz).is_file()):
        raise ValueError("Execute na raiz da biblioteca ativa com SQLite e registro P6 existentes.")
    rel = fonte_aprovada(raiz, documento)
    armazenamento = raiz / EMBEDDINGS_DOCUMENTAIS_DIR_PADRAO
    if armazenamento.is_symlink():
        raise ValueError("Armazenamento documental não pode ser link simbólico.")
    with bloqueio_indice(db, nao_bloqueante=True):
        with closing(_abrir_somente_leitura(db)) as conn:
            if not ativo(conn):
                raise ValueError("A biblioteca precisa do índice FTS5 integral v2 ativo.")
        if not sincronizar_indice_ativo(db):
            raise RuntimeError("Sincronização P6 indisponível antes da indexação.")
        with closing(conectar_indice_textual(db)) as conn:
            conn.commit()
            status = _gravar_documento(conn, raiz, rel, exigir_aprovacao=True)
        if not sincronizar_indice_ativo(db, reprojetar=status != "pulado"):
            raise RuntimeError("A sincronização P6 e FTS5 ficou pendente.")
        _mapear_indexados(raiz, db, [rel])
        plano = planejar_flexivel(raiz, db, rel)
        if not plano["segmentos"]:
            raise ValueError("Original sem segmentos para indexar.")
        _verificar_original(raiz, db, plano)
    # A inferência pode demorar. Não manter o bloqueio do SQLite durante as chamadas.
    print(f"FTS5 e P6 verificados. Segmentos para BGE-M3 local · {len(plano['segmentos'])}", flush=True)
    try:
        vetores = vetorizar_local(plano, raiz, armazenamento=armazenamento, autorizar_real=True)
    except (OSError, ValueError, RuntimeError) as exc:
        raise RuntimeError(f"FTS5 concluído. BGE-M3 pendente. Repita o Arrumar para retomar. {exc}") from exc
    with bloqueio_indice(db):
        _verificar_original(raiz, db, plano)
        if vetores["pendentes"] or vetores["registros_obsoletos"]:
            raise RuntimeError("Índice vetorial incompleto. Repita o Arrumar para retomar.")
    return {"documento": str(rel), "fts5": True, "bge_m3": vetores["presentes"]}


def iniciar_biblioteca(raiz: Path, db: Path) -> dict:
    """Cria uma biblioteca vazia com P6 e FTS5, sem tocar bases existentes."""
    from identidade_documental.registro import Registro
    from identidade_documental.operacao import caminho_registro, sincronizar
    from fts_documentos import sincronizar as sincronizar_integral
    raiz, db = raiz.resolve(), db.absolute()
    if raiz != Path.cwd().resolve() or db != raiz / SQLITE_BUSCA_PADRAO:
        raise ValueError("Execute iniciar na raiz do projeto com o caminho padrão do SQLite.")
    registro = caminho_registro(raiz)
    if db.exists() or db.is_symlink() or registro.exists() or registro.is_symlink():
        raise ValueError("Biblioteca existente. Inicialização cancelada sem substituir dados.")
    pastas = ["rato", "fontes/PDF", "textos-por-limpar", "textos-limpos",
              "fichas/leituras-brutas", "fichas/fichas-finais", "proveniencia/identidades"]
    for nome in pastas:
        destino = raiz / nome
        if any(p.is_symlink() for p in (destino, *destino.parents) if p != raiz.parent):
            raise ValueError("Pasta da biblioteca não pode ser link simbólico.")
    for nome in ("textos-limpos", "textos-por-limpar"):
        pasta = raiz / nome
        if pasta.exists() and any(pasta.iterdir()):
            raise ValueError("Inicialização exige pastas de entrada vazias. Preserve os documentos existentes.")
    for nome in pastas:
        (raiz / nome).mkdir(parents=True, exist_ok=True)
    Registro().gravar(registro)
    conn = conectar_indice_textual(db)
    conn.close()
    sincronizar(raiz, db, reprojetar=True)
    integral = sincronizar_integral(db, raiz)
    return {"iniciada": True, "db": str(db), "p6": str(registro), "fts_integral": integral}


def reindexar_corpus(raiz: Path, db: Path, *, executar=False) -> dict:
    """Reindexa fontes aprovadas sequencialmente, reaproveitando JSONL e checkpoints."""
    from arrumar_vetorial import fonte_atual
    from documentos_rato import bloquear_arquivo, gravar_json_documental
    from datetime import datetime, timezone

    raiz, db = raiz.resolve(), db.resolve()
    if raiz != Path.cwd().resolve() or raiz_da_base_ativa(db) != raiz or not db.is_file():
        raise ValueError("Execute na raiz da biblioteca ativa com SQLite existente.")
    pasta = raiz / ".rato" / "arrumar"
    with bloquear_arquivo(pasta / "reindexacao.lock", nao_bloqueante=True):
        if executar:
            texto(raiz, db)
        elegiveis, excluidos = [], []
        with closing(_abrir_somente_leitura(db)) as conn:
            for rel in arquivos_fontes(raiz):
                try:
                    fonte_atual(conn, rel)
                except ValueError as erro:
                    excluidos.append({"documento": str(rel), "motivo": str(erro)})
                else:
                    elegiveis.append(rel)
        resumo = {"inicio": datetime.now(timezone.utc).isoformat(),
                  "politica": "flexivel-v1", "executar": executar,
                  "documentos": [str(r) for r in elegiveis], "excluidos": excluidos,
                  "concluidos": [], "falhas": []}
        if not executar:
            return resumo
        destino_resumo = pasta / "reindexacao.json"
        gravar_json_documental(destino_resumo, resumo)
        for n, rel in enumerate(elegiveis, 1):
            print(f"[{n}/{len(elegiveis)}] {rel}", flush=True)
            try:
                resultado = indexar_original(raiz, db, rel)
            except (OSError, sqlite3.Error, ValueError, RuntimeError) as erro:
                resumo["falhas"].append({"documento": str(rel), "motivo": str(erro)})
                print(f"Pendente · {erro}", flush=True)
            else:
                resumo["concluidos"].append(resultado)
                print(f"Concluído · {resultado['bge_m3']} segmentos", flush=True)
            gravar_json_documental(destino_resumo, resumo)
        resumo["fim"] = datetime.now(timezone.utc).isoformat()
        gravar_json_documental(destino_resumo, resumo)
        print(f"Resumo salvo em {destino_resumo}", flush=True)
        return resumo


def podar_ativo(db: Path) -> list[str] | None:
    """Poda do índice local pela política já existente, sob bloqueio comum."""
    raiz = Path.cwd()
    if Path(db).resolve() != (raiz / SQLITE_BUSCA_PADRAO).resolve() or not Path(db).is_file():
        return None
    with bloqueio_indice(db):
        sincronizar_indice_ativo(db)
        conn = conectar_indice_textual(db)
        try:
            conn.execute("BEGIN IMMEDIATE")
            removidos = podar_indice(conn, raiz, escopo=_escopo_poda)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        if removidos:
            sincronizar_indice_ativo(db, reprojetar=True)
        return removidos


def _assinaturas_conflitos(raiz: Path, db: Path, caminhos: list[str]) -> dict[str, str]:
    """Assinatura material da fonte e do registro; guarda somente digests."""
    if not caminhos:
        return {}
    conn = _abrir_somente_leitura(db)
    if conn is None:
        return {}
    try:
        resultado = {}
        for caminho in caminhos:
            h = hashlib.sha256((raiz / caminho).read_bytes())
            linha = conn.execute("SELECT id,hash,meta_json,obra_id,papel,deriva_de_documento_id,"
                                 "identidade_status FROM documentos WHERE caminho=?", (caminho,)).fetchone()
            if linha:
                h.update(json.dumps(tuple(linha), ensure_ascii=False).encode())
                for chunk in conn.execute("SELECT id,parte,hash,embedding_json FROM chunks "
                                          "WHERE documento_id=? ORDER BY parte", (linha["id"],)):
                    h.update(json.dumps(tuple(chunk), ensure_ascii=False).encode())
                    from fts_busca_integral import ativo
                    if not ativo(conn):
                        h.update(str(bool(conn.execute("SELECT 1 FROM passagens_fts WHERE rowid=?",
                                                       (chunk["id"],)).fetchone())).encode())
            resultado[caminho] = h.hexdigest()
        return resultado
    finally:
        conn.close()


def atualizar_aprovados(db: Path, pasta: Path = TEXTOS_ENTRADA_PADRAO) -> dict | None:
    """Compatibilidade temporária da atualização sob demanda; só Arrumar escreve."""
    raiz = Path.cwd()
    if (Path(pasta) != TEXTOS_ENTRADA_PADRAO or not (raiz / pasta).is_dir()
            or Path(db).resolve() != (raiz / SQLITE_BUSCA_PADRAO).resolve()):
        return None
    marca = raiz / ".cache_indexador" / f"aprovados-{Path(db).name}.json"
    marca_conflitos = raiz / ".cache_indexador" / f"conflitos-{Path(db).name}.json"
    try:
        with bloqueio_indice(db):
            arquivos = arquivos_fontes(raiz)
            podar_ativo(db)
            assinatura = hashlib.sha256()
            for rel in arquivos:
                stat = (raiz / rel).stat()
                assinatura.update(f"{rel.as_posix()}\0{stat.st_size}\0{stat.st_mtime_ns}\n".encode())
            assinatura = assinatura.hexdigest()
            estados = plano(raiz, db)["itens"]
            conflitos = [x["caminho"] for x in estados if x["estado"] == "conflito_identidade"
                         and Path(x["caminho"]) in arquivos]
            assinaturas = _assinaturas_conflitos(raiz, db, conflitos)
            anteriores = json.loads(marca_conflitos.read_text(encoding="utf-8")) if marca_conflitos.is_file() else {}
            if marca.is_file() and not conflitos and json.loads(marca.read_text(encoding="utf-8")).get("assinatura") == assinatura:
                return {"atualizado": False}
            ignorados = [c for c in conflitos if anteriores.get(c) == assinaturas[c]]
            if ignorados:
                print(f"AVISO indexação: {len(ignorados)} conflito(s) documental(is) pendente(s): "
                      + ", ".join(ignorados))
            contagem = indexar_lista_legada(raiz, db, [p for p in arquivos if str(p) not in ignorados])
            finais = [x["caminho"] for x in plano(raiz, db)["itens"] if x["estado"] == "conflito_identidade"
                      and Path(x["caminho"]) in arquivos]
            novas_assinaturas = _assinaturas_conflitos(raiz, db, finais)
            marca_conflitos.parent.mkdir(parents=True, exist_ok=True)
            gravar_texto(marca_conflitos, json.dumps(novas_assinaturas, sort_keys=True))
            if not contagem["erro"] and not finais:
                marca.parent.mkdir(parents=True, exist_ok=True)
                gravar_texto(marca, json.dumps({"assinatura": assinatura, "pasta": pasta.as_posix()}))
            return {"atualizado": True, **contagem, "pendencias": finais}
    except Exception as exc:
        print(f"AVISO indexação automática indisponível ({exc}); o índice pode estar desatualizado.")
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("modo", choices=("iniciar", "estrutura", "reindexar-corpus", "indexar-original", "diagnosticar", "texto", "diagnosticar-fts-documentos",
                                         "fts-documentos", "diagnosticar-vetores",
                                         "simular-segmentacao", "vetorizar-local",
                                         "diagnosticar-invalidacao", "invalidar", "recuperar-invalidacao"))
    parser.add_argument("--raiz", type=Path, default=Path.cwd())
    parser.add_argument("--db", type=Path, default=Path(SQLITE_BUSCA_PADRAO))
    parser.add_argument("--documento", type=Path, help="Fonte original aprovada em textos-limpos")
    parser.add_argument("--flexivel", action="store_true", help="Segmentos documentais flexíveis sem sobreposição")
    parser.add_argument("--limite", type=int, choices=(256, 512, 1024))
    parser.add_argument("--sobreposicao", type=int, help="Sobreposição em tokens; padrão: 25%% do limite")
    parser.add_argument("--executar", action="store_true", help="Seleção explícita para vetorização local")
    parser.add_argument("--tokenizador", type=Path)
    parser.add_argument("--armazenamento", type=Path)
    parser.add_argument("--legado", action="append", default=[],
                        help="Caminho de leitura/ficha ambígua selecionada explicitamente")
    parser.add_argument("--legado-jsonl", type=Path, action="append", default=[],
                        help="JSONL legado ambíguo selecionado explicitamente")
    parser.add_argument("--autorizar-lista", help="Digest da lista de invalidação previamente revista")
    parser.add_argument("--versao", type=int, help="Número do estado textual P6 mostrado no diagnóstico")
    args = parser.parse_args(argv)
    if args.flexivel and (args.modo not in ("simular-segmentacao", "diagnosticar-vetores", "vetorizar-local")
                          or args.limite is not None or args.sobreposicao is not None):
        parser.error("--flexivel exige um modo vetorial sem parâmetros de corte fixo.")
    if args.limite is None:
        args.limite = 512
    raiz = args.raiz.resolve()
    db = args.db if args.db.is_absolute() else raiz / args.db
    armazenamento_arg = (args.armazenamento if args.armazenamento is None or args.armazenamento.is_absolute()
                         else raiz / args.armazenamento)
    try:
        if args.modo == "iniciar":
            if not args.executar:
                raise ValueError("Inicialização exige --executar e uma biblioteca vazia.")
            resultado = iniciar_biblioteca(raiz, db)
        elif args.modo == "reindexar-corpus":
            resultado = reindexar_corpus(raiz, db, executar=args.executar)
        elif args.modo == "estrutura":
            resultado = mapear_estrutura(raiz, db, args.documento, executar=args.executar)
        elif args.modo == "indexar-original":
            if not args.executar or args.documento is None:
                raise ValueError("Indexar original exige --documento e --executar.")
            if (args.armazenamento or args.limite != 512 or args.sobreposicao is not None
                    or args.tokenizador):
                raise ValueError("A indexação operacional usa segmentação flexível BGE-M3 local e destino padrão.")
            resultado = indexar_original(raiz, db, args.documento)
        elif args.modo == "diagnosticar":
            resultado = plano(raiz, db)
        elif args.modo == "texto":
            resultado = texto(raiz, db)
        elif args.modo == "diagnosticar-fts-documentos":
            from fts_documentos import diagnosticar
            resultado = diagnosticar(db, raiz)
        elif args.modo == "fts-documentos":
            from fts_documentos import sincronizar
            if not args.executar:
                raise ValueError("A criação do índice integral requer --executar.")
            resultado = sincronizar(db, raiz)
        elif args.modo == "recuperar-invalidacao":
            from identidade_documental.invalidacao import recuperar_interrupcao
            resultado = {"estagios_restaurados": recuperar_interrupcao(raiz, db)}
        elif args.modo in {"diagnosticar-invalidacao", "invalidar"}:
            from identidade_documental.invalidacao import (
                diagnosticar_por_caminho, descobrir_jsonl, preparar_invalidacao, executar_invalidacao)
            if args.documento is None:
                raise ValueError("--documento é obrigatório para a invalidação")
            jsonl = descobrir_jsonl(raiz)
            base = diagnosticar_por_caminho(raiz, args.documento, db=db, jsonl=jsonl,
                                           versao=args.versao)
            legado_jsonl = tuple((p if p.is_absolute() else raiz / p) for p in args.legado_jsonl)
            preparado = preparar_invalidacao(raiz, Path(base["fonte"]["caminho"]),
                         base["fonte"]["estado_sha256"], db, jsonl=jsonl,
                         legados=tuple(args.legado), jsonl_legados=legado_jsonl)
            if args.modo == "diagnosticar-invalidacao":
                resultado = {"diagnostico": base, "lista_para_autorizacao": preparado}
            else:
                print(json.dumps({"lista_para_autorizacao": preparado}, ensure_ascii=False, indent=2))
                if not args.executar or not args.autorizar_lista:
                    raise ValueError("Execução exige --executar e --autorizar-lista com o digest apresentado")
                resultado = executar_invalidacao(raiz, Path(base["fonte"]["caminho"]),
                          base["fonte"]["estado_sha256"], db, args.autorizar_lista,
                          jsonl=jsonl, legados=tuple(args.legado), jsonl_legados=legado_jsonl)
        else:
            from arrumar_vetorial import (
                ARMAZENAMENTO_PADRAO,
                diagnosticar as diagnosticar_vetores, preparar,
            )
            from segmentacao_vetorial import carregar_tokenizador
            if args.documento is None:
                raise ValueError("--documento é obrigatório nos modos vetoriais")
            tokenizador = carregar_tokenizador(args.tokenizador) if args.tokenizador else carregar_tokenizador()
            if args.flexivel:
                from arrumar_vetorial import planejar_flexivel
                preparado = planejar_flexivel(raiz, db, args.documento, tokenizador)
            else:
                preparado = preparar(raiz, db, args.documento, limite=args.limite,
                                     tokenizador=tokenizador, sobreposicao=args.sobreposicao)
            armazenamento = armazenamento_arg or ARMAZENAMENTO_PADRAO
            if args.modo == "vetorizar-local":
                if not args.executar or args.armazenamento is None:
                    raise ValueError("Vetorização local requer --executar e --armazenamento explícito")
                from arrumar_vetorial import vetorizar_local
                resultado = vetorizar_local(preparado, raiz, armazenamento=armazenamento,
                                            autorizar_real=True)
            elif args.modo == "diagnosticar-vetores":
                resultado = diagnosticar_vetores(preparado, armazenamento)
            else:
                segmentos = preparado.pop("segmentos")
                campos = ("segmento_id", "secao", "inicio_fonte", "fim_fonte",
                          "texto_sha256", "tokens", "natureza_documental", "natureza_trecho")
                if args.flexivel:
                    campos += ("palavras",)
                    preparado["total"] = len(segmentos)
                resultado = dict(preparado, segmentos=[{k: seg[k] for k in campos} for seg in segmentos])
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        print(f"ERRO arrumar: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(resultado, ensure_ascii=False, indent=2))
    return 1 if args.modo == "reindexar-corpus" and resultado["falhas"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
