"""Articula partes do Roer por passagens do mesmo original indexadas pelo Arrumar."""
from bisect import bisect_left
from contextlib import closing
from collections import Counter
import math
from pathlib import Path

from arrumar_vetorial import carregar_documental
from banco_rato import abrir_indice_leitura
from documentos_rato import extrair_frontmatter
from contratos_roer import colagem  # compatibilidade com leitores existentes
from registros_roer import digest
from prompts_roer import pedido_movimento as pedido, pedido_interno  # compatibilidade
from segmentacao_arrumar import intervalos, expandir_contexto, metadados_contexto
from singularidades_roer import elegivel, pontuar, selecionar as desvios, sumprod


def _secoes(plano, banco):
    """Só atribui um segmento inteiro, nunca pela posição do seu centro."""
    from estrutura_documental import localizar

    mapa = {}
    with closing(abrir_indice_leitura(banco)) as conn:
        conn.execute("BEGIN")
        for s in plano["segmentos"]:
            secao = localizar(conn, plano["doc_uid"], plano["fonte_sha256"],
                              s["inicio_fonte"], s["fim_fonte"])
            if secao and secao["tipo"] not in ("misto", "parte", "paratexto"):
                mapa[s["segmento_id"]] = secao
    return mapa


def _modalidade(a, b):
    if not a or not b:
        return "par"
    return "intracapitulo" if a["secao_id"] == b["secao_id"] else "intercapitulos"


def _equilibrar(base, ordem, capitulos):
    """Preserva o orçamento, a cobertura sem classificação e o piso observado na obra."""
    if not capitulos or len(base) < 2:
        return base

    def chave(item):
        _, (_, x, y) = item
        return tuple(sorted((capitulos[x]["secao_id"], capitulos[y]["secao_id"]))) if (
            capitulos[x] and capitulos[y]) else ()

    def classe(item):
        ids = chave(item)
        return ("intra" if ids[0] == ids[1] else "inter") if ids else None

    piso = min(item[1][0] for item in base)
    for _ in range(len(base)):
        intra = [item for item in base if classe(item) == "intra"]
        inter = [item for item in base if classe(item) == "inter"]
        if abs(len(intra) - len(inter)) <= 1:
            break
        maior, menor, busca = (intra, inter, "inter") if len(intra) > len(inter) else (inter, intra, "intra")
        usadas = {p for item in base for p in item[0]}
        existentes = {chave(item) for item in menor}
        cobertura = Counter(sid for item in base for sid in set(chave(item)))
        # Uma troca só pode reutilizar partes do par que ela própria substitui.
        melhor = None
        for novo in ordem:
            if novo[1][0] < piso or classe(novo) != busca:
                continue
            conflitos = usadas.intersection(novo[0])
            ids = set(chave(novo))
            ganho = len(ids.difference(cobertura))
            for antigo in maior:
                if not conflitos.issubset(antigo[0]):
                    continue
                perda = sum(cobertura[sid] == 1 for sid in set(chave(antigo)) - ids)
                opcao = (ganho - perda, chave(novo) not in existentes,
                         novo[1][0] - antigo[1][0], novo, antigo)
                if melhor is None or opcao > melhor:
                    melhor = opcao
        if melhor is None:
            break
        _, _, _, novo, antigo = melhor
        base[base.index(antigo)] = novo
    return base


def selecionar(segmentos, limites, vetores, texto, mapa=None):
    """Amostra âncoras ao longo da obra, evitando pares sobrepostos e repetidos."""
    finais = [fim for _, fim in limites]
    candidatos = []
    for s in segmentos:
        if not elegivel(s):
            continue
        a, b = s["inicio_fonte"], s["fim_fonte"]
        i = bisect_left(finais, (a + b) // 2)
        if i >= len(limites):
            continue
        a, b = max(a, limites[i][0]), min(b, limites[i][1])
        if b - a < 80:
            continue
        v = vetores[s["segmento_id"]]
        norma = math.hypot(*v)
        candidatos.append((i + 1, a, b, s, [x / norma for x in v]))
    if len(candidatos) < 2:
        return []
    secoes = [mapa.get(s["segmento_id"]) for _, _, _, s, _ in candidatos] if mapa else []
    capitulos = [s if s and s["tipo"] == "capitulo" else None for s in secoes]
    melhores = {}
    salto = max(1, math.ceil(len(candidatos) / 24))
    for i in range(0, len(candidatos), salto):
        for j in range(len(candidatos)):
            x, y = sorted((i, j))
            p, _, _, s, u = candidatos[x]
            q, _, _, t, v = candidatos[y]
            if p == q or s["fim_fonte"] > t["inicio_fonte"]:
                continue
            nota = sumprod(u, v)
            if nota > 0 and ((p, q) not in melhores or nota > melhores[p, q][0]):
                melhores[p, q] = (nota, x, y)

    def trecho(indice):
        parte, a, b, s, _ = candidatos[indice]
        if b - a > 620:
            a = (a + b) // 2 - 310
            b = a + 620
            while a < b and not texto[a-1].isspace():
                a += 1
            while b > a and not texto[b].isspace():
                b -= 1
        t = dict(parte=parte, segmento=s["segmento_id"], inicio=a, fim=b,
                 linha=texto.count("\n", 0, a) + 1, sha256=digest(texto[a:b]), texto=texto[a:b])
        if secoes and secoes[indice]:
            t["secao"] = dict(secoes[indice])
        return t

    base, usadas = [], set()
    alvo = min(24, max(1, round(math.sqrt(len(limites)) * (1 if len(limites) <= 12 else 1.35))))
    ordem = sorted(melhores.items(),
                   key=lambda item: (item[0][1] - item[0][0] > 1, item[1][0]), reverse=True)
    # Percorre regiões da obra antes de preencher as vagas restantes.
    regioes = {}
    for item in ordem:
        regioes.setdefault((item[0][0]-1)*alvo//len(limites), item)
    for (p, q), (nota, x, y) in [*regioes.values(), *ordem]:
        if p in usadas or q in usadas:
            continue
        base.append(((p, q), (nota, x, y)))
        usadas.update((p, q))
        if len(base) == alvo:
            break
    pares = []
    for _, (nota, x, y) in _equilibrar(base, ordem, capitulos):
        ts = [trecho(x), trecho(y)]
        tipo = _modalidade(capitulos[x], capitulos[y]) if capitulos else "par"
        pares.append(dict(cosseno=round(nota, 6), trechos=ts, tipo=tipo))
    return pares


def recuperar(doc, chunks, banco):
    plano, vetores, texto = carregar_documental(Path.cwd().resolve(), banco, doc["caminho"], doc["corpo_sha256"])
    _, corpo_bruto = extrair_frontmatter(texto, strip_corpo=False)
    corpo = corpo_bruto.strip()
    inicio = len(texto) - len(corpo_bruto.lstrip())
    limites = [(inicio+a, inicio+b) for a, b in intervalos(corpo, chunks)]
    pares = selecionar(plano["segmentos"], limites, vetores, texto, _secoes(plano, banco))
    singulares = desvios(pontuar(plano["segmentos"], vetores), limites, texto)
    # O contexto não interfere na seleção nem atribui à parte palavras de outra parte.
    segmentos = {s["segmento_id"]: s for s in plano["segmentos"]}
    for t in [t for par in pares for t in par["trechos"]] + singulares:
        s = segmentos[t["segmento"]]
        t["intervalo_vetorial"] = dict(inicio=s["inicio_fonte"], fim=s["fim_fonte"],
                                       sha256=s["texto_sha256"])
        ctx = expandir_contexto(texto, t["inicio"], t["fim"], limites=limites[t["parte"]-1],
                                margem=600, paragrafos=True)
        t["contexto"] = metadados_contexto(ctx)
        t["texto_contextual"] = ctx["texto"]
    print(f"Singularidades candidatas · {len(singulares)}")
    print(f"Síntese imanente · {len(chunks)} partes · {len(pares)} pares internos BGE-M3")
    return dict(modelo="bge-m3", doc_uid=plano["doc_uid"], fonte_sha256=plano["fonte_sha256"],
                partes=[dict(parte=i, inicio=a, fim=b) for i, (a, b) in enumerate(limites, 1)],
                pares=pares, singularidades=singulares)


def metadados(plano):
    def sem_textos(t):
        return {k: v for k, v in t.items() if k not in ("texto", "texto_contextual")}

    return {**plano, "singularidades": [sem_textos(t) for t in plano["singularidades"]],
            "pares": [{**par, "trechos": [sem_textos(t) for t in par["trechos"]]}
                      for par in plano["pares"]]}


def tarefas(plano):
    return ([(p.get("tipo", "par"), p["trechos"]) for p in plano["pares"]]
            + [("desvio", [s]) for s in plano["singularidades"]])
