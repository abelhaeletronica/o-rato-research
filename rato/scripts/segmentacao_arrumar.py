"""Políticas de segmentação do Arrumar, sem SQLite, tokenizador ou inferência."""
import hashlib
import re

CHUNK_MAX_WORDS = 1200
CHUNK_OVERLAP = 220
CHUNK_TEXTUAL_MAX_WORDS = 650
CHUNK_TEXTUAL_OVERLAP = 80
FIM_FRASE = re.compile(r"(?<=[.!?])\s+")


def quebrar_em_chunks(texto: str, max_palavras: int = CHUNK_MAX_WORDS,
                      sobreposicao: int = CHUNK_OVERLAP) -> list[str]:
    """Partes generativas do Roer. Preserva as entradas do cache histórico."""
    return _agrupar(texto, max_palavras, sobreposicao, dividir_longos=True)


def quebrar_chunks_textuais(texto: str, max_palavras: int = CHUNK_TEXTUAL_MAX_WORDS) -> list[str]:
    """O índice textual mantém parágrafos longos inteiros."""
    return _agrupar(texto, max_palavras, CHUNK_TEXTUAL_OVERLAP, dividir_longos=False)


def _agrupar(texto, max_palavras, sobreposicao, *, dividir_longos):
    """
    Divide o texto em chunks por parágrafo, respeitando o limite de palavras.
    Adiciona sobreposição para manter contexto entre chunks.
    """
    paragrafos = [p.strip() for p in re.split(r"\n{2,}", texto) if p.strip()]
    chunks, atual, palavras_atual = [], [], 0

    for par in paragrafos:
        palavras_par = len(par.split())

        # Parágrafo sozinho já excede o limite — divide por frases
        if dividir_longos and palavras_par > max_palavras:
            if atual:
                chunks.append("\n\n".join(atual))
                atual, palavras_atual = [], 0
            frases = FIM_FRASE.split(par)
            sub, sub_w = [], 0
            for frase in frases:
                fw = len(frase.split())
                if sub_w + fw > max_palavras and sub:
                    chunks.append(" ".join(sub))
                    sub, sub_w = [], 0
                sub.append(frase)
                sub_w += fw
            if sub:
                chunks.append(" ".join(sub))
            continue

        if palavras_atual + palavras_par > max_palavras and atual:
            chunks.append("\n\n".join(atual))
            # sobreposição: mantém os últimos N palavras no próximo chunk
            overlap_texto = " ".join(" ".join(atual).split()[-sobreposicao:])
            atual = [overlap_texto] if overlap_texto else []
            palavras_atual = len(overlap_texto.split())

        atual.append(par)
        palavras_atual += palavras_par

    if atual:
        chunks.append("\n\n".join(atual))

    return chunks or [texto]  # fallback: documento inteiro


def intervalos(texto, chunks):
    """Reconstrói intervalos de caracteres mesmo quando o Roer normaliza espaços."""
    palavras = list(re.finditer(r"\S+", texto))
    tokens = [m.group() for m in palavras]
    fim = 0
    resultado = []
    for chunk in chunks:
        termos = chunk.split()
        # A parte seguinte começa no sufixo repetido ou na primeira palavra nova.
        for inicio in range(max(0, fim - len(termos) + 1), fim + 1):
            if tokens[inicio:inicio + len(termos)] == termos:
                fim = inicio + len(termos)
                resultado.append((palavras[inicio].start(), palavras[fim - 1].end()))
                break
        else:
            raise ValueError("Não foi possível localizar a parte do Roer no original.")
    if fim != len(tokens):
        raise ValueError("A leitura não cobre o original atual.")
    return resultado


def secoes_vetoriais(corpo: str) -> list[tuple[int, int, str]]:
    inicios = [m.start() for m in re.finditer(r"(?m)^#{1,6}[ \t]+\S", corpo)]
    if not inicios:
        return [(0, len(corpo), "corpo")]
    # O espaço anterior ao primeiro cabeçalho pertence à primeira seção.
    limites = [0] + inicios[1:] + [len(corpo)]
    return [(limites[i], limites[i + 1], corpo[inicios[i]:corpo.find("\n", inicios[i])
             if "\n" in corpo[inicios[i]:] else len(corpo)]) for i in range(len(inicios))]


def fronteiras_vetoriais(corpo: str, inicio: int, fim: int) -> list[int]:
    """União histórica das fronteiras de frases e parágrafos do BGE-M3."""
    trecho = corpo[inicio:fim]
    limites = {fim}
    for m in re.finditer(r"\n[ \t]*\n+", trecho):
        limites.add(inicio + m.end())
    for m in FIM_FRASE.finditer(trecho):
        limites.add(inicio + m.end())
    return sorted(x for x in limites if inicio < x <= fim)


# Estas fronteiras só afetam a leitura. Não participam da identidade dos índices.
_BLOCO = re.compile(r"\r?\n[ \t]*\r?\n|\r?\n(?= {0,3}(?:#{1,6}|[*+-]|\d+[.)])\s)|(?m:^ {0,3}#{1,6}[ \t]+[^\n]*\n)")
_FRASE = re.compile(r"""[.!?…][”"’»)]*(?=\s|$)""")


def expandir_contexto(texto, inicio, fim, *, limites=None, margem=1200, paragrafos=False):
    """Expande somente as bordas do núcleo literal. Todos os offsets são caracteres."""
    piso, teto = limites if limites is not None else (0, len(texto))
    if not 0 <= piso <= inicio < fim <= teto <= len(texto) or margem < 0:
        raise ValueError("Intervalo de contexto fora da fonte.")
    # O BGE pode incluir os separadores de parágrafo no próprio intervalo.
    original_a, original_b = inicio, fim
    while inicio < fim and texto[inicio].isspace():
        inicio += 1
    while fim > inicio and texto[fim-1].isspace():
        fim -= 1
    esq, dir_ = max(piso, original_a - margem), min(teto, original_b + margem)
    # Examinar a borda real evita tomar o fim artificial da janela por fim de frase.
    esquerda = list(_BLOCO.finditer(texto, esq, inicio))
    direita = _BLOCO.search(texto, fim, dir_)
    a = esquerda[-1].end() if esquerda else esq
    b = direita.start() if direita else dir_
    if not paragrafos or (not esquerda and esq != piso):
        frases = [m.end() for m in _FRASE.finditer(texto, a, min(inicio+1, teto)) if m.end() <= inicio]
        if frases:
            a = frases[-1]
        elif not esquerda and esq != piso:
            a = inicio
            while a > esq and not texto[a-1].isspace():
                a -= 1
    if not paragrafos or (not direita and dir_ != teto):
        completo = re.search(r'[.!?…][”"’»)]*\s*$', texto[inicio:fim])
        if completo and (fim == teto or texto[fim].isspace() or texto[fim-1].isspace()):
            b = fim
        else:
            frase = _FRASE.search(texto, fim, min(b+1, teto))
            if frase and frase.end() <= b:
                b = frase.end()
            elif not direita and dir_ != teto:
                b = fim
                while b < dir_ and not texto[b].isspace():
                    b += 1
    while a < inicio and texto[a].isspace():
        a += 1
    while b > fim and texto[b-1].isspace():
        b -= 1
    a, b = min(a, original_a), max(b, original_b)
    literal = texto[a:b]
    return dict(inicio=a, fim=b, linha=texto.count("\n", 0, a)+1, texto=literal,
                sha256=hashlib.sha256(literal.encode()).hexdigest(),
                metodo="paragrafos" if paragrafos else "frases")


def metadados_contexto(contexto):
    return {k: v for k, v in contexto.items() if k != "texto"}


def intervalos_flexiveis(corpo, divisoes, *, minimo=150, alvo=500, maximo=900):
    """Agrupa parágrafos sem normalizar o original nem atravessar divisões editoriais."""
    if not 0 < minimo <= alvo <= maximo:
        raise ValueError("Limites de palavras inválidos.")
    cortes = sorted({0, len(corpo), *divisoes})
    if cortes[0] < 0 or cortes[-1] > len(corpo):
        raise ValueError("Divisão fora do documento.")

    def unidades(a, b):
        # Em parágrafos excessivos, prefira a última frase que couber.
        palavras = list(padrao.finditer(corpo, a, b))
        i = 0
        while len(palavras) - i > maximo:
            j = next((k for k in range(i+maximo, i+minimo-1, -1)
                      if palavras[k-1].group().rstrip('”"’»)').endswith((".", "!", "?"))), i+alvo)
            fim = palavras[j].start()
            yield fim, j-i
            i = j
        yield b, len(palavras)-i

    padrao = re.compile(r"\S+")
    separado = re.compile(r"(?:\r?\n[ \t]*){2,}")
    for inicio, fim in zip(cortes, cortes[1:]):
        grupo = []
        a = cursor = inicio
        total = 0
        finais = [m.end() for m in separado.finditer(corpo, inicio, fim)]
        if not finais or finais[-1] != fim:
            finais.append(fim)
        for b in finais:
            for proximo, n in unidades(cursor, b):
                mais_perto = total >= 4*alvo//5 and abs(total-alvo) < abs(total+n-alvo)
                if total and n and (total+n > maximo or mais_perto):
                    grupo.append((a, cursor, total))
                    a, total = cursor, 0
                total += n
                cursor = proximo
        if grupo and total < minimo and grupo[-1][2]+total <= maximo:
            a = grupo.pop()[0]
        for x, y, _ in grupo:
            yield x, y
        yield a, fim
