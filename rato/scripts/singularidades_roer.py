"""Indicadores descritivos de distância semântica nos segmentos do Arrumar."""
import heapq
import math
import re
from bisect import bisect_left

from registros_roer import digest

try:
    from math import sumprod
except ImportError:
    def sumprod(a, b):
        return sum(x * y for x, y in zip(a, b, strict=True))


CRITERIOS = ("centro", "isolamento", "ruptura")
PARATEXTO = re.compile(
    r"(?i)^\s*#*\s*(?:\d+[. ]*)?(?:bibliograf[ií]a|bibliography|refer[eê]ncias(?: bibliográficas)?|"
    r"references|works cited|[íi]ndice|index|sumário|table of contents|contents|endnotes|"
    r"notas (?:editoriais|do editor)|ficha técnica|copyright|isbn)\b")


def elegivel(seg):
    texto = seg["texto"].strip()
    if PARATEXTO.match(seg.get("secao") or "") or PARATEXTO.match(texto):
        return False
    linhas = [l.strip() for l in texto.splitlines() if l.strip()]
    return (len(texto) >= 80 and sum(c.isalpha() for c in texto) >= len(texto) * .45
            and texto.count("�") < 3 and not re.match(r"^\[\^\d+\]:", texto)
            and sum(l.startswith(("#", "|", "![")) for l in linhas) < len(linhas) * .7)


def pontuar(segmentos, vetores):
    """Cosseno sobre vetores unitários. Mantém só cinco vizinhos por segmento."""
    itens = [(i, s) for i, s in enumerate(segmentos, 1) if elegivel(s)]
    if len(itens) < 3:
        return []
    vs = []
    for _, s in itens:
        v = vetores[s["segmento_id"]]
        norma = math.hypot(*v)
        vs.append([x / norma for x in v])
    centro = list(map(sum, zip(*vs, strict=True)))
    norma = math.hypot(*centro)
    vizinhos = [[] for _ in itens]
    for i, (n, s) in enumerate(itens):
        for j in range(i):
            if itens[j][1]["fim_fonte"] > s["inicio_fonte"]:
                continue
            sim = sumprod(vs[i], vs[j])
            for fila in (vizinhos[i], vizinhos[j]):
                if len(fila) < 5:
                    heapq.heappush(fila, sim)
                else:
                    heapq.heappushpop(fila, sim)
    saida = []
    for i, (n, s) in enumerate(itens):
        notas = {}
        if norma:
            notas["centro"] = 1 - sumprod(vs[i], centro) / norma
        if len(vizinhos[i]) == 5:
            notas["isolamento"] = 1 - sum(vizinhos[i]) / 5
        if 0 < i < len(itens)-1 and itens[i-1][0] == n-1 and itens[i+1][0] == n+1:
            notas["ruptura"] = 1 - (sumprod(vs[i], vs[i-1]) + sumprod(vs[i], vs[i+1])) / 2
        saida.append(dict(numero=n, segmento=s, notas=notas, posicoes={}))
    for k in CRITERIOS:
        ordem = sorted((x for x in saida if k in x["notas"]), key=lambda x: -x["notas"][k])
        for pos, x in enumerate(ordem, 1):
            x["posicoes"][k] = pos
    return saida


def selecionar(scores, limites, texto):
    """Uma indicação por critério, unindo vencedores iguais e evitando sobreposições."""
    escolhidos = {}
    for criterio in CRITERIOS:
        ordem = sorted((x for x in scores if criterio in x["notas"]), key=lambda x: x["posicoes"][criterio])
        if not ordem or ordem[0]["notas"][criterio] - ordem[-1]["notas"][criterio] < 1e-8:
            continue
        x = ordem[0]
        s = x["segmento"]
        a, b = s["inicio_fonte"], s["fim_fonte"]
        if x["numero"] in escolhidos:
            escolhidos[x["numero"]]["criterios"].append(criterio)
            continue
        if any(a < t["fim"] and b > t["inicio"] for t in escolhidos.values()):
            continue
        i = bisect_left([fim for _, fim in limites], (a+b)//2)
        if i >= len(limites):
            continue
        a, b = max(a, limites[i][0]), min(b, limites[i][1])
        if b-a < 80:
            continue
        escolhidos[x["numero"]] = dict(numero=x["numero"], parte=i+1, segmento=s["segmento_id"],
            criterios=[criterio], notas={k: round(v, 6) for k, v in x["notas"].items()},
            inicio=a, fim=b, linha=texto.count("\n", 0, a)+1, texto=texto[a:b], sha256=digest(texto[a:b]))
    return list(escolhidos.values())
