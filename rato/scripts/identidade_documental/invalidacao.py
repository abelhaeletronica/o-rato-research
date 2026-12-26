"""Diagnóstico P6 e invalidação deliberada com autorização da lista exata."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import shutil
from contextlib import ExitStack
from pathlib import Path

from .contrato import normalizar_caminho
from .registro import Registro

PASTAS_DERIVADAS = ("fichas/leituras-brutas/", "fichas/fichas-finais/")


def descobrir_jsonl(raiz: Path) -> tuple[Path, ...]:
    arquivos = []
    for pasta in (Path(raiz) / ".embeddings", Path(raiz) / ".embeddings-documentais",
                  Path(raiz) / "experimentos/arrumar-vetorial"):
        if pasta.is_dir() and not pasta.is_symlink():
            arquivos.extend(p for p in pasta.rglob("*.jsonl") if p.is_file() and not p.is_symlink())
    return tuple(sorted(arquivos))


def pendencias_para_revisao(raiz: Path) -> list[dict]:
    """Fontes retiradas com relações P6; nunca constitui autorização de poda."""
    reg = Registro.carregar(Path(raiz) / "proveniencia/identidades/registro.jsonl")
    documentos = list(reg)
    resultado = []
    for fonte in documentos:
        if fonte["natureza"] != "markdown_fonte":
            continue
        caminho = fonte["localizacao"].get("caminho") or ""
        if not caminho.startswith("textos-por-limpar/") or not any(
            o.get("caminho", "").startswith("textos-limpos/") for o in fonte["ocorrencias"]
        ):
            continue
        relacionados = [d for d in documentos if d["doc_uid"] != fonte["doc_uid"] and
                        d["natureza"] in ("leitura", "ficha") and
                        d["localizacao"].get("caminho") and
                        (Path(raiz) / d["localizacao"]["caminho"]).is_file() and any(
                            r.get("alvo") == fonte["doc_uid"] and r.get("tipo") == "deriva_de"
                            for r in d["relacoes"])]
        if relacionados:
            resultado.append({"caminho": caminho, "doc_uid": fonte["doc_uid"],
                              "estados": len([e for e in fonte["estados"] if e.get("sha256_corpo")]),
                              "relacionados": len(relacionados)})
    return sorted(resultado, key=lambda x: x["caminho"])


def diagnosticar_por_caminho(raiz: Path, markdown: Path, *, db: Path | None = None,
                            jsonl: tuple[Path, ...] = (), versao: int | None = None) -> dict:
    """Entrada para o pesquisador: caminho e estados materiais, sem hashes manuais."""
    raiz = Path(raiz).resolve()
    caminho = Path(markdown)
    rel = normalizar_caminho((caminho.resolve().relative_to(raiz) if caminho.is_absolute()
                              else caminho).as_posix())
    reg = Registro.carregar(raiz / "proveniencia/identidades/registro.jsonl")
    candidatos = [d for d in reg if d["natureza"] == "markdown_fonte" and
                  (d["localizacao"]["caminho"] == rel or
                   any(o["caminho"] == rel for o in d["ocorrencias"]))]
    if len(candidatos) != 1:
        raise ValueError("Caminho sem identidade Markdown inequívoca")
    estados = [e for e in candidatos[0]["estados"] if e.get("sha256_corpo")]
    if not estados:
        raise ValueError("Identidade Markdown sem estado material P6")
    if versao is None and len({e["sha256_corpo"] for e in estados}) != 1:
        opcoes = "; ".join(f"{i}: {e.get('desde', 'data ausente')}" for i, e in enumerate(estados, 1))
        raise ValueError(f"Vários estados: escolha --versao pelo número apresentado ({opcoes})")
    if versao is not None and not 1 <= versao <= len(estados):
        raise ValueError("Número de versão fora dos estados P6")
    return diagnosticar(raiz, Path(rel), estados[(versao or len(estados)) - 1]["sha256_corpo"],
                       db=db, jsonl=jsonl)


def diagnosticar(raiz: Path, markdown: Path, estado_sha256: str, *, db: Path | None = None,
                jsonl: tuple[Path, ...] = ()) -> dict:
    """Lista produtos por estado, separando vínculos demonstrados dos ambíguos.

    O estado é o SHA-256 do corpo do Markdown, já utilizado em P6. Uma
    retirada de localização, por si só, não autoriza qualquer eliminação.
    """
    raiz = Path(raiz).resolve()
    rel = normalizar_caminho(Path(markdown).as_posix())
    reg = Registro.carregar(raiz / "proveniencia/identidades/registro.jsonl")
    candidatos = [d for d in reg if d["natureza"] == "markdown_fonte" and
                  (d["localizacao"]["caminho"] == rel or
                   any(o["caminho"] == rel for o in d["ocorrencias"])) and
                  any(e.get("sha256_corpo") == estado_sha256 for e in d["estados"])]
    if len(candidatos) != 1:
        raise ValueError("Estado Markdown sem identidade P6 inequívoca")
    fonte = candidatos[0]
    estados_bytes = {e.get("sha256_bytes") for e in fonte["estados"]
                     if e.get("sha256_corpo") == estado_sha256 and e.get("sha256_bytes")}
    confirmados, ambiguos = [], []
    fronteira = {(fonte["doc_uid"], estado_sha256)}
    vistos = set()
    while fronteira:
        proxima = set()
        for doc in reg:
            if doc["doc_uid"] == fonte["doc_uid"]:
                continue
            for relacao in doc["relacoes"]:
                if relacao.get("tipo") != "deriva_de":
                    continue
                alvo_estado = (relacao.get("alvo"), relacao.get("estado_sha256"))
                if alvo_estado in fronteira and relacao.get("relacao_nivel") == "confirmada":
                    estado_filho = (relacao.get("parametros") or {}).get("derivado_estado_sha256")
                    chave = (doc["doc_uid"], estado_filho)
                    if chave not in vistos:
                        item = {"doc_uid": doc["doc_uid"], "natureza": doc["natureza"],
                                "caminho": doc["localizacao"]["caminho"],
                                "estado_sha256": estado_filho}
                        atual = doc["estados"][-1].get("sha256_corpo") if doc["estados"] else None
                        if not estado_filho or atual != estado_filho:
                            ambiguos.append({**item, "motivo": "produto atual difere do estado derivado"})
                        else:
                            confirmados.append(item)
                        vistos.add(chave)
                        if estado_filho:
                            proxima.add(chave)
                elif relacao.get("alvo") in {u for u, _ in fronteira} and not relacao.get("estado_sha256"):
                    ambiguos.append({"doc_uid": doc["doc_uid"], "motivo": "derivação sem estado material"})
        fronteira = proxima
    # Uma referência bibliográfica/textual não demonstra derivação material.
    for doc in reg:
        if (doc["doc_uid"] == fonte["doc_uid"] or
                doc["doc_uid"] in {x["doc_uid"] for x in confirmados + ambiguos if x.get("doc_uid")}):
            continue
        if any(r.get("tipo") == "referencia_textual_atual" and r.get("alvo") == fonte["doc_uid"]
               for r in doc["relacoes"]):
            ambiguos.append({"doc_uid": doc["doc_uid"], "natureza": doc["natureza"],
                             "caminho": doc["localizacao"]["caminho"],
                             "motivo": "referência textual sem derivação material confirmada"})
    caminhos = {x["caminho"] for x in confirmados if x["caminho"]}
    caminhos_ambiguos = {x.get("caminho") for x in ambiguos if x.get("caminho")}
    caminhos_fonte = {rel} | {o["caminho"] for o in fonte["ocorrencias"]}
    sqlite = []
    if db and db.is_file():
        with sqlite3.connect(f"file:{db.resolve()}?mode=ro", uri=True) as conn:
            tem_p6 = conn.execute("SELECT 1 FROM sqlite_master WHERE name='p6_linhas'").fetchone()
            query = ("SELECT d.caminho,d.papel,d.hash,p.doc_uid FROM documentos d "
                     "LEFT JOIN p6_linhas p ON p.documento_id=d.id") if tem_p6 else (
                     "SELECT caminho,papel,hash,NULL FROM documentos")
            for caminho, papel, sha, uid_linha in conn.execute(query):
                if caminho in caminhos or (caminho in caminhos_fonte and sha == estado_sha256 and
                    (uid_linha == fonte["doc_uid"] or (uid_linha is None and caminho == rel))):
                    sqlite.append({"caminho": caminho, "papel": papel})
    vetores = []
    confirmados_por_uid = {x["doc_uid"]: x for x in confirmados}
    for arquivo in jsonl:
        encontrados = 0
        with arquivo.open(encoding="utf-8") as f:
            for numero, linha in enumerate(f, 1):
                item = json.loads(linha)
                dependente = confirmados_por_uid.get(item.get("doc_uid"))
                leitura = raiz / dependente["caminho"] if dependente and dependente["caminho"] else None
                if (item.get("doc_uid") == fonte["doc_uid"] and
                        item.get("fonte_sha256") in estados_bytes and
                        item.get("categoria_embedding") == "documental"):
                    vetores.append({"arquivo": str(arquivo), "linha": numero, "nivel": "confirmada"})
                    encontrados += 1
                elif (dependente and leitura and leitura.is_file() and item.get("leitura_sha256")
                        == hashlib.sha256(leitura.read_bytes()).hexdigest()):
                    vetores.append({"arquivo": str(arquivo), "linha": numero, "nivel": "confirmada"})
                    encontrados += 1
                elif dependente:
                    vetores.append({"arquivo": str(arquivo), "linha": numero, "nivel": "ambigua",
                                    "motivo": "hash da leitura não confere com o estado material"})
                    encontrados += 1
                elif item.get("caminho") in caminhos | caminhos_ambiguos or item.get("caminho") == rel:
                    vetores.append({"arquivo": str(arquivo), "linha": numero, "nivel": "ambigua"})
                    encontrados += 1
        if not encontrados and arquivo.stem == Path(rel).stem:
            vetores.append({"arquivo": str(arquivo), "nivel": "ambigua",
                            "motivo": "nome coincide; JSONL não demonstra o estado ou a identidade"})
    plano = {"fonte": {"doc_uid": fonte["doc_uid"], "caminho": rel, "estado_sha256": estado_sha256},
             "confirmados": confirmados, "ambiguos": ambiguos, "sqlite_fts": sqlite, "jsonl": vetores,
             "eliminacao_autorizada": False}
    plano["sha256"] = hashlib.sha256(json.dumps(plano, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return plano


def preparar_invalidacao(raiz: Path, markdown: Path, estado_sha256: str, db: Path, *,
                        jsonl: tuple[Path, ...] = (), legados: tuple[str, ...] = (),
                        jsonl_legados: tuple[Path, ...] = ()) -> dict:
    """Forma uma lista material fechada; os legados continuam ambíguos em P6."""
    from .frontmatter import ler_texto, doc_uid_do_meta
    from .contrato import sha256_texto

    raiz, db = Path(raiz).resolve(), Path(db).resolve()
    plano = diagnosticar(raiz, markdown, estado_sha256, db=db, jsonl=jsonl)
    fonte_rel = plano["fonte"]["caminho"]
    if (raiz / fonte_rel).is_file() and fonte_rel.startswith("textos-limpos/"):
        raise ValueError("Markdown ainda aprovado; invalidação deliberada não demonstrada")
    ambiguos = {x.get("caminho"): x for x in plano["ambiguos"] if x.get("caminho")}
    if len(set(legados)) != len(legados) or any(x not in ambiguos or
            ambiguos[x].get("natureza") not in ("leitura", "ficha") for x in legados):
        raise ValueError("Produto legado não consta como leitura ou ficha ambígua no diagnóstico")
    produtos = []
    for item in [*plano["confirmados"], *(ambiguos[x] for x in legados)]:
        rel = item.get("caminho")
        if not rel or not rel.startswith(PASTAS_DERIVADAS) or "/../" in rel:
            raise ValueError("Caminho derivado fora do corpus autorizado")
        arquivo = raiz / rel
        if not arquivo.is_file() or arquivo.is_symlink() or not arquivo.resolve().is_relative_to(raiz):
            raise ValueError(f"Produto ausente ou não regular: {rel}")
        dados = arquivo.read_bytes()
        meta_material, corpo_material = ler_texto(dados.decode("utf-8"))
        uid_material, erro_uid = doc_uid_do_meta(meta_material)
        if erro_uid or (uid_material is not None and uid_material != item["doc_uid"]):
            raise ValueError(f"Identidade material diverge do P6: {rel}")
        if item in plano["confirmados"]:
            if uid_material is None or item.get("estado_sha256") != sha256_texto(corpo_material):
                raise ValueError(f"Estado confirmado já não corresponde ao produto: {rel}")
        produtos.append({"caminho": rel, "doc_uid": item["doc_uid"], "natureza": item["natureza"],
                         "nivel": "confirmada" if item in plano["confirmados"] else "legado_selecionado",
                         "sha256_bytes": hashlib.sha256(dados).hexdigest()})
    candidatos_jsonl = {Path(x["arquivo"]).resolve(): x for x in plano["jsonl"]
                        if x["nivel"] == "ambigua"}
    if any(Path(x).resolve() not in candidatos_jsonl for x in jsonl_legados):
        raise ValueError("JSONL legado não identificado como ambíguo no diagnóstico")
    escolhidos_jsonl = {Path(x["arquivo"]).resolve() for x in plano["jsonl"]
                        if x.get("nivel") == "confirmada"}
    escolhidos_jsonl |= {Path(x).resolve() for x in jsonl_legados}
    vetores = []
    for arquivo in sorted(escolhidos_jsonl):
        if not arquivo.is_file() or arquivo.is_symlink() or not arquivo.resolve().is_relative_to(raiz):
            raise ValueError("JSONL fora da raiz ou indisponível")
        niveis = [x["nivel"] for x in plano["jsonl"] if Path(x["arquivo"]).resolve() == arquivo]
        identificadas = {x["linha"] for x in plano["jsonl"]
                         if "linha" in x and Path(x["arquivo"]).resolve() == arquivo}
        with arquivo.open(encoding="utf-8") as f:
            total = sum(1 for linha in f if linha.strip())
        if identificadas and len(identificadas) != total:
            raise ValueError("JSONL contém vetores de outros documentos; eliminação integral recusada")
        if any(n != "confirmada" for n in niveis) and arquivo not in {Path(x).resolve() for x in jsonl_legados}:
            raise ValueError("JSONL misto ou ambíguo exige seleção explícita")
        vetores.append({"caminho": arquivo.relative_to(raiz).as_posix(),
                       "nivel": "legado_selecionado" if arquivo in {Path(x).resolve() for x in jsonl_legados}
                       else "confirmada", "sha256_bytes": hashlib.sha256(arquivo.read_bytes()).hexdigest()})
    linhas = []
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        # A seleção humana de legados acrescenta também as suas linhas
        # operacionais: o diagnóstico P6 não as classifica como derivação
        # confirmada, mas a lista autorizada deve expor toda a poda prevista.
        previstos = {x["caminho"] for x in plano["sqlite_fts"]} | {
            x["caminho"] for x in produtos}
        for linha in conn.execute("SELECT id,caminho,hash,papel,meta_json FROM documentos ORDER BY id"):
            if linha["caminho"] in previstos:
                linhas.append({k: linha[k] for k in linha.keys()})
    reg = raiz / "proveniencia/identidades/registro.jsonl"
    autorizado = {"fonte": plano["fonte"], "produtos": produtos, "jsonl": vetores,
                  "sqlite_fts": linhas, "registro_sha256": hashlib.sha256(reg.read_bytes()).hexdigest(),
                  "db_sha256": hashlib.sha256(db.read_bytes()).hexdigest(),
                  "ambiguos_nao_selecionados": [x for x in plano["ambiguos"] if x.get("caminho") not in legados]}
    autorizado["autorizacao_sha256"] = hashlib.sha256(json.dumps(autorizado, sort_keys=True,
                                           ensure_ascii=False).encode()).hexdigest()
    return autorizado


def _restaurar(raiz: Path, db: Path, stage: Path) -> None:
    """Recupera uma execução interrompida a partir da salvaguarda temporária."""
    from .registro import bloqueio, gravar_atomico
    from banco_rato import bloqueio_indice

    journal = json.loads((stage / "journal.json").read_text(encoding="utf-8"))
    with bloqueio_indice(db):
        registro = raiz / "proveniencia/identidades/registro.jsonl"
        with bloqueio(registro):
            with sqlite3.connect(stage / "sqlite.bak") as origem, sqlite3.connect(db) as destino:
                origem.backup(destino)
            gravar_atomico(registro, (stage / "registro.bak").read_bytes(), manter_copia=False)
            marcador = registro.with_name(registro.name + ".arvore")
            marcador_antigo = stage / "arvore.bak"
            if marcador_antigo.is_file():
                gravar_atomico(marcador, marcador_antigo.read_bytes(), manter_copia=False)
            else:
                marcador.unlink(missing_ok=True)
            for rel in journal["arquivos"]:
                guardado = stage / "arquivos" / rel
                destino = raiz / rel
                if guardado.is_file():
                    if destino.exists():
                        raise RuntimeError(f"Recuperação exige revisão: caminho reocupado {rel}")
                    destino.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(guardado, destino)
    shutil.rmtree(stage)


def recuperar_interrupcao(raiz: Path, db: Path) -> list[str]:
    """Restaura estágios pendentes; nunca infere uma autorização nova."""
    raiz, db = Path(raiz).resolve(), Path(db).resolve()
    restaurados = []
    for concluido in sorted((raiz / "rato").glob(".invalidacao-concluida-*")):
        shutil.rmtree(concluido)
    for stage in sorted((raiz / "rato").glob(".invalidacao-pendente-*")):
        if not (stage / "journal.json").is_file():
            if (stage / "arquivos").exists():
                raise RuntimeError(f"Estágio incompleto com arquivos exige revisão manual: {stage}")
            shutil.rmtree(stage)
            restaurados.append(stage.name)
            continue
        _restaurar(raiz, db, stage)
        restaurados.append(stage.name)
    return restaurados


def _reprojetar_invalidados(raiz: Path, db: Path, plano: dict) -> None:
    """Atualiza somente as localizações autorizadas e a projeção P6.

    A resolução geral da árvore poderia registrar outros documentos em revisão;
    a invalidação não deve ampliar o conjunto decidido pelo pesquisador.
    """
    from datetime import datetime
    from .registro import bloqueio
    from .projecao import assinatura_preservacao, projetar, validar

    caminho = raiz / "proveniencia/identidades/registro.jsonl"
    with bloqueio(caminho):
        reg = Registro.carregar(caminho)
        if reg.sha256() != plano["registro_sha256"]:
            raise RuntimeError("Registro P6 mudou durante a invalidação")
        agora = datetime.now().isoformat(timespec="seconds")
        for uid in [plano["fonte"]["doc_uid"], *(x["doc_uid"] for x in plano["produtos"])]:
            doc = reg.get(uid)
            if not doc or doc["localizacao"]["estado"] != "presente":
                raise RuntimeError("Identidade P6 mudou durante a invalidação")
            loc = doc["localizacao"]
            for ocorrencia in doc["ocorrencias"]:
                if ocorrencia["caminho"] == loc["caminho"] and ocorrencia.get("ate") is None:
                    ocorrencia["ate"] = agora
            loc["estado"] = "indisponivel"
            doc["eventos"].append({"tipo": "indisponivel", "em": agora,
                                    "motivo": "invalidação documental autorizada",
                                    "ultimo_caminho": loc["caminho"]})
        reg.gravar(caminho)
        with sqlite3.connect(db) as conn:
            conn.execute("BEGIN IMMEDIATE")
            antes = assinatura_preservacao(conn)
            projetar(conn, reg)
            validar(conn, antes)
            conn.commit()


def executar_invalidacao(raiz: Path, markdown: Path, estado_sha256: str, db: Path,
                        autorizacao_sha256: str, *, jsonl: tuple[Path, ...] = (),
                        legados: tuple[str, ...] = (), jsonl_legados: tuple[Path, ...] = ()) -> dict:
    """Elimina apenas a lista autorizada; os objetos e estados P6 permanecem."""
    from banco_rato import bloqueio_indice, podar_caminhos

    raiz, db = Path(raiz).resolve(), Path(db).resolve()
    if list((raiz / "rato").glob(".invalidacao-pendente-*")):
        raise RuntimeError("Há invalidação interrompida; recupere antes de prosseguir")
    with bloqueio_indice(db):
        preliminar = preparar_invalidacao(raiz, markdown, estado_sha256, db, jsonl=jsonl,
                                          legados=legados, jsonl_legados=jsonl_legados)
        escolhidos = [raiz / x["caminho"] for x in preliminar["jsonl"]]
        with ExitStack() as travas:
            from documentos_rato import bloquear_arquivo
            for arquivo in sorted(escolhidos):
                travas.enter_context(bloquear_arquivo(arquivo.with_suffix(".process.lock")))
                travas.enter_context(bloquear_arquivo(Path(str(arquivo) + ".backfill.lock")))
                travas.enter_context(bloquear_arquivo(Path(str(arquivo) + ".lock")))
            plano = preparar_invalidacao(raiz, markdown, estado_sha256, db, jsonl=jsonl,
                                         legados=legados, jsonl_legados=jsonl_legados)
            if plano["autorizacao_sha256"] != autorizacao_sha256:
                raise ValueError("Autorização não corresponde à lista e aos estados atuais")
            arquivos = [x["caminho"] for x in plano["produtos"] + plano["jsonl"]]
            stage = Path(tempfile.mkdtemp(prefix=".invalidacao-pendente-", dir=raiz / "rato"))
            try:
                with sqlite3.connect(db) as origem, sqlite3.connect(stage / "sqlite.bak") as copia:
                    origem.backup(copia)
                registro = raiz / "proveniencia/identidades/registro.jsonl"
                (stage / "registro.bak").write_bytes(registro.read_bytes())
                marcador = registro.with_name(registro.name + ".arvore")
                if marcador.is_file():
                    (stage / "arvore.bak").write_bytes(marcador.read_bytes())
                (stage / "journal.json").write_text(json.dumps({"arquivos": arquivos,
                    "autorizacao_sha256": autorizacao_sha256}, sort_keys=True), encoding="utf-8")
                if hashlib.sha256(registro.read_bytes()).hexdigest() != plano["registro_sha256"]:
                    raise RuntimeError("Registro P6 mudou antes da eliminação")
                for rel in arquivos:
                    original = raiz / rel
                    guardado = stage / "arquivos" / rel
                    guardado.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(original, guardado)
                with sqlite3.connect(db) as conn:
                    conn.row_factory = sqlite3.Row
                    conn.execute("BEGIN IMMEDIATE")
                    atuais = [{k: linha[k] for k in linha.keys()} for linha in conn.execute(
                        "SELECT id,caminho,hash,papel,meta_json FROM documentos ORDER BY id")
                        if linha["caminho"] in {x["caminho"] for x in plano["sqlite_fts"]}]
                    if atuais != plano["sqlite_fts"]:
                        raise RuntimeError("Identidade ou estado SQLite mudou antes da poda")
                    removidos = podar_caminhos(conn, {x["caminho"] for x in plano["sqlite_fts"]})
                    if set(removidos) != {x["caminho"] for x in plano["sqlite_fts"]}:
                        raise RuntimeError("SQLite mudou durante a poda")
                    conn.commit()
                _reprojetar_invalidados(raiz, db, plano)
                concluido = stage.with_name(stage.name.replace("-pendente-", "-concluida-"))
                os.replace(stage, concluido)
            except BaseException:
                if (stage / "journal.json").is_file():
                    _restaurar(raiz, db, stage)
                elif not (stage / "arquivos").exists():
                    shutil.rmtree(stage)
                raise
            shutil.rmtree(concluido)
            return {"produtos_eliminados": arquivos, "linhas_podadas": removidos,
                    "autorizacao_sha256": autorizacao_sha256}
