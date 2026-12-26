"""Fusão de rankings, agrupamento por obra e exibição das pontuações."""
import sqlite3
from typing import Any


def peso_rrf(posicao: int) -> float:
    return 1.0 / (60 + posicao)


def combinar_textual_integral(passagens, documentos):
    """Bonifica somente a primeira passagem encontrada de cada documento."""
    ranks = {r[0]: (i, r[1]) for i, r in enumerate(documentos, 1)}
    if not ranks:
        return passagens
    vistos, combinados = set(), []
    for pos, linha in enumerate(passagens, 1):
        item = dict(linha)
        doc = item["documento_id"]
        nota = peso_rrf(pos)
        if doc in ranks and doc not in vistos:
            rank, score = ranks[doc]
            nota += peso_rrf(rank)
            item["score_documento"] = score
            vistos.add(doc)
        combinados.append((nota, pos, item))
    return [item for _, _, item in sorted(combinados, key=lambda x: (-x[0], x[1]))]


def caminho_resultado(item):
    return str(item.get("caminho_leitura") or item.get("caminho", ""))


def linha_para_dict(row) -> dict:
    if isinstance(row, sqlite3.Row):
        return {chave: row[chave] for chave in row.keys()}
    return dict(row)


def _pontuacao(item, modo, posicao):
    lexical = modo == "palavras"
    dados = dict(posicao=posicao, score=item.get("score"),
                 metrica=("BM25" if "score_bm25" in item else "ordem SQL") if lexical else "cosseno",
                 valor=item.get("score_bm25" if lexical else "score"))
    if lexical:
        dados.update(recuperacao=item.get("recuperacao_lexical", "fts_legado"),
                     motivo_fallback=item.get("motivo_fallback"))
    return dados


def resultados_para_leitura(resultados_por_modo: dict[str, list]) -> list[dict]:
    """Funde os rankings e evita repetir o mesmo trecho na busca híbrida."""
    fundidos: dict[tuple[str, str, str], dict] = {}
    for modo, resultados in resultados_por_modo.items():
        for posicao, row in enumerate(resultados, start=1):
            item = linha_para_dict(row)
            # A parte do Roer e o recorte FTS podem ter números iguais e textos distintos.
            chave = (caminho_resultado(item), str(item.get("parte", "?")), item.get("texto", ""))
            if chave not in fundidos:
                fundidos[chave] = {**item, "modos_busca": [], "score_hibrido": 0.0,
                                   "ranking_origem": {}}
            atual = fundidos[chave]
            atual["modos_busca"].append(modo)
            atual["ranking_origem"][modo] = _pontuacao(item, modo, posicao)
            atual[f"score_{modo}"] = item.get("score", 0.0)
            if item.get("recuperacao_lexical") == "like_legado":
                atual["recuperacao_lexical"] = "like_legado"
                atual["motivo_fallback"] = item.get("motivo_fallback")
            atual["score_hibrido"] += peso_rrf(posicao)
            if modo == "conceitual":
                atual["score"] = item.get("score", 0.0)

    saida = sorted(fundidos.values(), key=lambda item: item["score_hibrido"], reverse=True)
    for item in saida:
        item["modo_busca"] = " + ".join(item.pop("modos_busca"))
        item.setdefault("score", item.get("score_palavras", item["score_hibrido"]))
    return saida


def uid_documental(item):
    return item.get("evidencia", {}).get("doc_uid") or item.get("doc_uid")


def primeiros_documentos(itens):
    """Mantém o melhor recorte por identidade P6 na ordem do canal."""
    vistos = set()
    for item in itens:
        uid = uid_documental(item)
        if uid and uid not in vistos:
            vistos.add(uid)
            yield item


def fundir_por_documento(canais):
    """Um voto por doc_uid e canal. O recorte semântico representa a seleção."""
    docs = {}
    for canal, itens in canais.items():
        for pos, item in enumerate(primeiros_documentos(itens), 1):
            docs.setdefault(uid_documental(item), {})[canal] = (pos, item)
    saida = []
    for uid, origens in docs.items():
        principal = "conceitual" if "conceitual" in origens else next(iter(origens))
        posicoes = {k: v[0] for k, v in origens.items()}
        ranking = {k: _pontuacao(item, k, pos) for k, (pos, item) in origens.items()}
        nota = sum(peso_rrf(pos) for pos in posicoes.values())
        saida.append(dict(origens[principal][1], doc_uid=uid, canal_principal=principal,
                          modo_busca=" + ".join(origens), ranking_origem=ranking,
                          ranking_documental=posicoes, rrf_unidade="documento",
                          score_hibrido=nota, score_rrf=nota,
                          recortes_adicionais={k: v[1] for k, v in origens.items() if k != principal}))
    return sorted(saida, key=lambda r: (-r["score_rrf"], r["doc_uid"]))


def ordenar_busca(canais, escala, limite):
    if escala == "documentos":
        return fundir_por_documento(canais)[:limite]
    if escala != "passagens":
        raise ValueError("Escala de pesquisa inválida.")
    return resultados_para_leitura(canais)[:limite]


def agrupar_resultados_por_obra(resultados: list[dict]) -> list[dict]:
    """Agrupa apenas para apresentação, sem deduplicar manifestações.

    A ordem dos resultados recebidos é preservada tanto entre obras quanto
    dentro de cada papel documental. Nenhum score é recalculado ou combinado.
    """
    grupos: dict[tuple[str, Any], dict] = {}
    ordem: list[tuple[str, Any]] = []
    for resultado in resultados:
        obra_id = resultado.get("obra_id")
        chave = ("obra", obra_id) if obra_id is not None else ("sem_identidade", None)
        if chave not in grupos:
            grupos[chave] = {
                "obra_id": obra_id,
                "rato_id": resultado.get("rato_id"),
                "titulo": resultado.get("titulo"),
                "identidade_status": (
                    resultado.get("identidade_status")
                    if obra_id is not None else "legado"
                ),
                "manifestacoes": {},
            }
            ordem.append(chave)
        papel = resultado.get("papel") or (
            "sem identidade operacional" if obra_id is None else "outro"
        )
        grupos[chave]["manifestacoes"].setdefault(papel, []).append(resultado)
    return [grupos[chave] for chave in ordem]


def formatar_pontuacoes(item: dict) -> str:
    if "ranking_origem" in item:
        partes = []
        for canal, rank in item["ranking_origem"].items():
            valor = rank.get("valor")
            parte = f"{rank['metrica']} #{rank['posicao']}"
            if isinstance(valor, (float, int)):
                parte += f" ({valor:.4f})"
            if "recuperacao" in rank:
                parte += f" · {rank['recuperacao']}"
            partes.append(parte)
        if item.get("rrf_unidade") == "documento":
            partes.append(f"RRF documental {item['score_hibrido']:.6f}")
        if item.get("multivetores"):
            partes.append(f"MaxSim {item['multivetores']['score']:.4f}")
        return " · ".join(partes) or "Sem pontuação disponível"
    partes: list[str] = []
    if "score_conceitual" in item:
        partes.append(f"similaridade={item['score_conceitual']:.4f}")
    if "score_palavras" in item:
        partes.append(f"ranking-textual={item['score_palavras']:.4f}")
    if "score_hibrido" in item and len(partes) > 1:
        partes.append(f"fusão={item['score_hibrido']:.4f}")
    pontuacao = " · ".join(partes) or f"score={item.get('score', 0):.4f}"
    if item.get("recuperacao_lexical") == "like_legado":
        pontuacao += " · substring SQL (fallback legado, sem BM25)"
    return pontuacao
