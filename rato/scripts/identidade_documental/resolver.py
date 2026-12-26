"""Resolução automática de localização e deteção de alterações de conteúdo.

Ordem de evidência (da mais forte para a mais fraca):
1. doc_uid inscrito no ficheiro -> identidade confirmada (sobrevive a edição + movimento);
2. mesmo caminho e mesmo estado de conteúdo -> continuidade;
3. igualdade de SHA-256 do corpo, única e não contraditória -> movimento *inferido*;
4. mesmo caminho, conteúdo alterado, sem doc_uid -> continuidade *provável*
   (um caminho pode ter sido reocupado: sinalizado para revisão);
5. sem correspondência -> objeto novo.

A semelhança textual (impressão bottom-k) é apenas diagnóstica: aparece nas
sinalizações, mas nunca decide nem eleva um nível de identidade. Casos
ambíguos são sinalizados e deixados por vincular, sem interromper o sistema
nem fundir objetos distintos. Este módulo não escreve documentos nem chama APIs;
o registo só é gravado por `garantir_resolucao` (operações de escrita locais).
`resolver_leitura` serve consultas e nunca grava.
"""

from __future__ import annotations

import json
import os
import stat
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from . import frontmatter
from .contrato import (
    gesto_de_aprovacao,
    impressao,
    natureza_por_caminho,
    normalizar_caminho,
    novo_doc_uid,
    sha256_bytes,
    sha256_texto,
    similaridade,
)

# Limiar apenas para *sinalizar* diagnósticos; não calibrado, nunca decisório.
LIMIAR_DIAGNOSTICO = 0.5
LIMIAR_SUGESTAO_MOVIMENTO = 0.8
from .registro import Registro, novo_documento

PASTAS_PADRAO = (
    "textos-por-limpar", "textos-limpos", "fichas",
    # pastas históricas, observadas apenas se existirem
    "textos limpos", "textos brutos", "textos roidos", "leituras-brutas",
)
PASTAS_EXPERIMENTAIS = ("fichas/comparativo-contexto-mlx/",)


@dataclass
class Observacao:
    caminho: str
    sha_bytes: str
    sha_corpo: str
    impressao: list[str] = field(repr=False)
    uid: str | None = None
    uid_erro: str | None = None
    rato_id: str | None = None
    meta: dict = field(default_factory=dict, repr=False)


def observar(raiz: Path, pastas=PASTAS_PADRAO, cache: dict | None = None):
    """Percorre pastas autorizadas; ignora ocultos, AppleDouble e symlinks."""
    observacoes, sinais = [], []
    cache = cache if cache is not None else {}
    caminhos_fisicos = {}
    for pasta in pastas:
        inicio = raiz / pasta
        try:
            if not stat.S_ISDIR(inicio.lstat().st_mode):
                continue
        except FileNotFoundError:
            continue
        for atual, dirs, ficheiros in os.walk(inicio, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (Path(atual) / d).is_symlink())
            for nome in sorted(ficheiros):
                if not nome.endswith(".md") or nome.startswith("."):
                    continue
                p = Path(atual) / nome
                info = p.lstat()
                if not stat.S_ISREG(info.st_mode):
                    sinais.append({"tipo": "ficheiro_nao_regular", "caminho": str(p.relative_to(raiz))})
                    continue
                try:
                    rel = normalizar_caminho(p.relative_to(raiz).as_posix())
                except ValueError as erro:
                    sinais.append({"tipo": "caminho_invalido", "detalhe": str(erro)})
                    continue
                fisico = p.relative_to(raiz).as_posix()
                anterior = caminhos_fisicos.setdefault(rel, fisico)
                if anterior != fisico:
                    raise ValueError(f"Colisão Unicode entre ficheiros distintos: {anterior!r} e {fisico!r}")
                chave = (rel, info.st_size, info.st_mtime_ns)
                if chave in cache:
                    observacoes.append(cache[chave])
                    continue
                dados = p.read_bytes()
                try:
                    texto = dados.decode("utf-8")
                except UnicodeDecodeError:
                    sinais.append({"tipo": "nao_utf8", "caminho": rel})
                    continue
                meta, corpo = frontmatter.ler_texto(texto)
                uid, erro = frontmatter.doc_uid_do_meta(meta)
                rid = meta.get("rato_id") if isinstance(meta.get("rato_id"), str) else None
                obs = Observacao(rel, sha256_bytes(dados), sha256_texto(corpo), impressao(corpo), uid, erro, rid, meta)
                cache[chave] = obs
                observacoes.append(obs)
    return observacoes, sinais


def ultimo_estado(doc: dict) -> dict | None:
    return doc["estados"][-1] if doc["estados"] else None


def _evento(doc, rel, tipo, agora, **dados):
    ev = {"tipo": tipo, "em": agora, **dados}
    doc["eventos"].append(ev)
    rel["eventos"].append({"doc_uid": doc["doc_uid"], **ev})


def _vincular(doc, o: Observacao, nivel: str, agora: str, rel: dict) -> None:
    loc = doc["localizacao"]
    anterior = loc["caminho"]
    if anterior != o.caminho:
        for oc in doc["ocorrencias"]:
            if oc["caminho"] == anterior and oc.get("ate") is None:
                oc["ate"] = agora
        doc["ocorrencias"].append({"caminho": o.caminho, "desde": agora, "ate": None, "nivel": nivel})
        if anterior is not None:
            _evento(doc, rel, "movimento", agora, de=anterior, para=o.caminho, nivel=nivel)
        if gesto_de_aprovacao(anterior, o.caminho):
            doc["aprovacoes"].append({
                "sha256_corpo": o.sha_corpo, "em": agora, "nivel": nivel,
                "evidencia": "transferencia textos-por-limpar -> textos-limpos",
            })
            _evento(doc, rel, "aprovacao", agora, sha256_corpo=o.sha_corpo, nivel=nivel)
    ult = ultimo_estado(doc)
    if ult is None or ult["sha256_corpo"] != o.sha_corpo:
        if ult is not None:
            _evento(doc, rel, "alteracao_conteudo", agora,
                    de=ult["sha256_corpo"], para=o.sha_corpo, nivel=nivel)
        doc["estados"].append({
            "sha256_corpo": o.sha_corpo, "sha256_bytes": o.sha_bytes,
            "impressao": o.impressao, "desde": agora, "nivel": nivel, "origem": "observacao",
        })
    elif ult.get("sha256_bytes") != o.sha_bytes:
        # Só metadados mudaram (ex.: inscrição do doc_uid): o estado do corpo mantém-se.
        ult["sha256_bytes"] = o.sha_bytes
    loc.update(caminho=o.caminho, estado="presente", nivel=nivel)
    if o.uid:
        doc["uid_no_ficheiro"] = True


def _registar(reg, o, agora, rel, *, uid=None, motivo="novo", fabrica_uid=novo_doc_uid):
    doc = reg.adicionar(novo_documento(uid or fabrica_uid(), natureza_por_caminho(o.caminho),
                                       rato_id=o.rato_id))
    if any(o.caminho.startswith(p) for p in PASTAS_EXPERIMENTAIS):
        doc["experimental"] = {"nivel": "inferida", "evidencia": "pasta experimental"}
    _evento(doc, rel, "registo", agora, motivo=motivo, caminho=o.caminho)
    _vincular(doc, o, "confirmada", agora, rel)
    return doc


def reconciliar(reg: Registro, observacoes, agora: str, *, fabrica_uid=novo_doc_uid) -> dict:
    rel = {"eventos": [], "sinalizacoes": []}

    def sinal(tipo, **dados):
        rel["sinalizacoes"].append({"tipo": tipo, **dados})

    obs = sorted(observacoes, key=lambda o: o.caminho)
    vistos: set[str] = set()       # documentos já resolvidos nesta passagem
    ambiguos: set[str] = set()
    consumidas: set[str] = set()   # observações tratadas (vinculadas ou sinalizadas)

    for o in obs:
        if o.uid_erro:
            sinal("uid_invalido", caminho=o.caminho, detalhe=o.uid_erro)
            consumidas.add(o.caminho)

    # 1. Identidade transportada pelo ficheiro.
    grupos = defaultdict(list)
    for o in obs:
        if o.uid and o.caminho not in consumidas:
            grupos[o.uid].append(o)
    for uid, lista in sorted(grupos.items()):
        consumidas.update(o.caminho for o in lista)
        doc = reg.get(uid)
        if doc is None and len(lista) == 1:
            _registar(reg, lista[0], agora, rel, uid=uid, motivo="uid_no_ficheiro_nao_registado")
            vistos.add(uid)
            continue
        if doc is None:
            doc = reg.adicionar(novo_documento(uid, natureza_por_caminho(lista[0].caminho)))
        vistos.add(uid)
        if len(lista) == 1:
            _vincular(doc, lista[0], "confirmada", agora, rel)
            continue
        no_lugar = [o for o in lista if o.caminho == doc["localizacao"]["caminho"]]
        if len(no_lugar) == 1:
            _vincular(doc, no_lugar[0], "confirmada", agora, rel)
            for o in lista:
                if o is not no_lugar[0]:
                    sinal("copia_com_uid_duplicado", doc_uid=uid, caminho=o.caminho,
                          original=no_lugar[0].caminho)
        else:
            doc["localizacao"].update(estado="ambigua", nivel="desconhecida")
            ambiguos.add(uid)
            sinal("uid_duplicado", doc_uid=uid, caminhos=[o.caminho for o in lista])

    def restantes():
        return [o for o in obs if o.caminho not in consumidas]

    # 2. Mesmo caminho, mesmo estado.
    for o in restantes():
        cands = [d for d in reg.por_localizacao(o.caminho) if d["doc_uid"] not in vistos]
        exatos = [d for d in cands if (ultimo_estado(d) or {}).get("sha256_corpo") == o.sha_corpo]
        if len(exatos) == 1:
            d = exatos[0]
            if d["uid_no_ficheiro"]:
                sinal("uid_ausente_no_ficheiro", doc_uid=d["doc_uid"], caminho=o.caminho)
            nivel = d["localizacao"]["nivel"] if d["localizacao"]["estado"] == "presente" else "inferida"
            _vincular(d, o, nivel, agora, rel)
            vistos.add(d["doc_uid"])
            consumidas.add(o.caminho)
        elif len(exatos) > 1:
            sinal("registo_inconsistente", caminho=o.caminho, doc_uids=[d["doc_uid"] for d in exatos])
            consumidas.add(o.caminho)

    # 3. Movimento por igualdade de conteúdo (única e não contraditória).
    restantes_por_caminho = {o.caminho: o for o in restantes()}
    por_sha = defaultdict(list)
    for o in restantes():
        por_sha[o.sha_corpo].append(o)
    sinalizados_dup: set[str] = set()
    for o in restantes():
        cands = [d for d in reg if d["doc_uid"] not in vistos and d["doc_uid"] not in ambiguos
                 and (ultimo_estado(d) or {}).get("sha256_corpo") == o.sha_corpo]
        iguais = por_sha[o.sha_corpo]
        if len(cands) == 1 and len(iguais) == 1:
            d = cands[0]
            ocupante = restantes_por_caminho.get(d["localizacao"]["caminho"])
            if ocupante is not None and ocupante is not o:
                # O caminho anterior tem outro ficheiro. A igualdade exata do
                # hash prevalece (movimento inferido) e o ocupante passa a
                # objeto próprio; a semelhança só informa a revisão humana
                # (por exemplo, edição no lugar seguida de cópia da versão antiga).
                ult = ultimo_estado(d)
                sim = similaridade(ult["impressao"], ocupante.impressao) if ult.get("impressao") else None
                sinal("correspondencia_contraditoria", caminho=o.caminho, doc_uid=d["doc_uid"],
                      caminho_anterior=ocupante.caminho,
                      similaridade_diagnostica=None if sim is None else round(sim, 3))
            _vincular(d, o, "inferida", agora, rel)
            vistos.add(d["doc_uid"])
            consumidas.add(o.caminho)
        elif cands:
            sinal("correspondencia_ambigua", caminho=o.caminho,
                  candidatos=sorted(d["doc_uid"] for d in cands),
                  ficheiros_iguais=sorted(x.caminho for x in iguais))
            for d in cands:
                d["localizacao"].update(estado="ambigua", nivel="desconhecida")
                ambiguos.add(d["doc_uid"])
            consumidas.add(o.caminho)
        elif len(iguais) > 1:
            # Ficheiros novos idênticos: registados separadamente, nunca fundidos.
            if o.sha_corpo not in sinalizados_dup:
                sinalizados_dup.add(o.sha_corpo)
                sinal("conteudo_duplicado_sem_identidade", ficheiros=sorted(x.caminho for x in iguais))
        else:
            originais = [d for d in reg if d["doc_uid"] in vistos
                         and (ultimo_estado(d) or {}).get("sha256_corpo") == o.sha_corpo]
            if originais:
                novo = _registar(reg, o, agora, rel, motivo="copia_sem_uid", fabrica_uid=fabrica_uid)
                for d in originais:
                    novo["relacoes"].append({"tipo": "copia_de", "alvo": d["doc_uid"],
                                             "relacao_nivel": "inferida", "evidencia": "sha256 do corpo igual"})
                sinal("copia_sem_uid", caminho=o.caminho, doc_uid=novo["doc_uid"],
                      copia_de=[d["doc_uid"] for d in originais])
                vistos.add(novo["doc_uid"])
                consumidas.add(o.caminho)

    # 4. Mesmo caminho com conteúdo alterado.
    for o in restantes():
        cands = [d for d in reg.por_localizacao(o.caminho) if d["doc_uid"] not in vistos]
        if len(cands) != 1:
            continue
        d = cands[0]
        ult = ultimo_estado(d)
        if d["uid_no_ficheiro"]:
            # O documento tinha identidade inscrita e o ficheiro atual não a tem:
            # outro objeto ocupa o caminho, ou o doc_uid foi removido.
            sinal("uid_ausente_no_ficheiro", doc_uid=d["doc_uid"], caminho=o.caminho)
            continue
        sim = similaridade(ult["impressao"], o.impressao) if ult and ult.get("impressao") else None
        # Continuidade por caminho, nunca mais forte do que "provavel".
        _vincular(d, o, "provavel", agora, rel)
        vistos.add(d["doc_uid"])
        consumidas.add(o.caminho)
        detalhe = {"caminho": o.caminho, "doc_uid": d["doc_uid"],
                   "similaridade_diagnostica": None if sim is None else round(sim, 3)}
        sinal("alteracao_sem_identidade", **detalhe)
        if sim is not None and sim < LIMIAR_DIAGNOSTICO:
            sinal("possivel_reocupacao_de_caminho", **detalhe,
                  detalhe="conteúdo muito diferente: rever se é o mesmo documento")

    # 5. Objetos novos (ou sugestões de movimento sem vinculação automática).
    desaparecidos = [d for d in reg if d["doc_uid"] not in vistos and d["doc_uid"] not in ambiguos]
    for o in restantes():
        if o.caminho in consumidas:
            continue
        parecidos = []
        for d in desaparecidos:
            ult = ultimo_estado(d)
            if ult and ult.get("impressao") and d["localizacao"]["caminho"] != o.caminho:
                sim = similaridade(ult["impressao"], o.impressao)
                if sim >= LIMIAR_SUGESTAO_MOVIMENTO:
                    parecidos.append((sim, d["doc_uid"]))
        novo = _registar(reg, o, agora, rel, fabrica_uid=fabrica_uid)
        vistos.add(novo["doc_uid"])
        consumidas.add(o.caminho)
        if parecidos:
            # Só uma sugestão: o ficheiro fica como objeto próprio, sem vinculação.
            sinal("possivel_movimento_com_edicao", caminho=o.caminho, doc_uid=novo["doc_uid"],
                  candidatos=[{"doc_uid": u, "similaridade_diagnostica": round(x, 3)}
                              for x, u in sorted(parecidos, reverse=True)],
                  detalhe="não vinculado: a semelhança não demonstra identidade")

    # 6. Documentos não observados.
    for d in reg:
        if d["doc_uid"] in vistos or d["doc_uid"] in ambiguos:
            continue
        if d["natureza"] == "pdf":
            # A observação textual não examina fontes binárias em fontes/PDF.
            # A sua disponibilidade material é verificada pela conversão.
            continue
        loc = d["localizacao"]
        if loc["estado"] != "indisponivel":
            for oc in d["ocorrencias"]:
                if oc["caminho"] == loc["caminho"] and oc.get("ate") is None:
                    oc["ate"] = agora
            loc.update(estado="indisponivel")
            _evento(d, rel, "indisponivel", agora, ultimo_caminho=loc["caminho"])
    return rel


# --- Resolução automática (sem comando manual) ------------------------------

def assinatura_arvore(raiz: Path, pastas=PASTAS_PADRAO) -> str:
    """Assinatura barata (nomes, tamanhos, mtimes) para decidir se é preciso resolver."""
    itens = []
    for pasta in pastas:
        inicio = raiz / pasta
        if not inicio.is_dir() or inicio.is_symlink():
            continue
        for atual, dirs, ficheiros in os.walk(inicio, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for nome in sorted(ficheiros):
                if nome.endswith(".md") and not nome.startswith("."):
                    info = (Path(atual) / nome).lstat()
                    itens.append([str((Path(atual) / nome).relative_to(raiz)), info.st_size, info.st_mtime_ns])
    return sha256_texto(json.dumps(itens))


def garantir_resolucao(raiz: Path, caminho_registro: Path, agora: str, *, forcar: bool = False) -> dict | None:
    """Resolução para operações locais de escrita (Farejar, Roer, publicação).

    Só atua se o registo já existir (criado por uma migração aplicada) e a
    árvore tiver mudado. Grava apenas o registo; nunca altera documentos.
    """
    from .registro import bloqueio  # noqa: PLC0415

    if not caminho_registro.is_file():
        return None
    marcador = caminho_registro.with_name(caminho_registro.name + ".arvore")
    assinatura = assinatura_arvore(raiz)
    if not forcar and marcador.exists() and marcador.read_text() == assinatura:
        return None
    with bloqueio(caminho_registro):
        reg = Registro.carregar(caminho_registro)
        antes = reg.sha256()
        observacoes, sinais = observar(raiz)
        rel = reconciliar(reg, observacoes, agora)
        rel["sinalizacoes"].extend(sinais)
        if reg.sha256() != antes:
            reg.gravar(caminho_registro)
        marcador.write_text(assinatura_arvore(raiz))
    rel["registo"] = reg
    return rel


def resolver_leitura(raiz: Path, caminho_registro: Path, agora: str) -> tuple[Registro | None, dict]:
    """Resolução para consultas: calcula em memória e não grava nada."""
    if not caminho_registro.is_file():
        return None, {"eventos": [], "sinalizacoes": [{"tipo": "registo_ausente"}]}
    reg = Registro.carregar(caminho_registro)
    observacoes, sinais = observar(raiz)
    rel = reconciliar(reg, observacoes, agora)
    rel["sinalizacoes"].extend(sinais)
    return reg, rel
