"""Segmentação documental experimental por offsets e tokens BGE-M3.

Não comunica com modelos nem escreve índices. O tokenizador oficial é fixado
por SHA-256; a equivalência integral com o GGUF do Ollama permanece pendente.
"""

from __future__ import annotations

import bisect
import hashlib
import json
from pathlib import Path

from tokenizers import Tokenizer

from segmentacao_arrumar import secoes_vetoriais as _secoes, fronteiras_vetoriais as _fronteiras


ARTEFATO_SHA256 = "21106b6d7dab2952c1d496fb21d5dc9db75c28ed361a05f5020bbba27810dd08"
REVISAO_BGE = "80087bf0b7876bc948d3b5677706633f6c795fa2"
CONFIGURACOES = {256: 64, 512: 128, 1024: 256}
ARTEFATO_PADRAO = (Path(__file__).resolve().parents[2] / "rato/recursos/tokenizadores"
                   / "bge-m3-80087bf-tokenizer.json")


def carregar_tokenizador(caminho: Path = ARTEFATO_PADRAO) -> Tokenizer:
    dados = Path(caminho).read_bytes()
    obtido = hashlib.sha256(dados).hexdigest()
    if obtido != ARTEFATO_SHA256:
        raise ValueError(f"Tokenizador BGE-M3 não corresponde à revisão fixada: {obtido}")
    tokenizer = Tokenizer.from_file(str(caminho))
    if tokenizer.get_vocab_size() != 250002 or tokenizer.truncation is not None:
        raise ValueError("Vocabulário ou política de truncamento do BGE-M3 inesperados")
    return tokenizer


def _corte_por_tokens(corpo: str, inicio: int, fim: int, limite: int, tokenizer: Tokenizer) -> int:
    # Fallback para uma frase longa. Os offsets provêm do próprio tokenizador.
    janela = corpo[inicio:min(fim, inicio + max(8192, limite * 16))]
    enc = tokenizer.encode(janela, add_special_tokens=False)
    candidatos = sorted({inicio + b for _, b in enc.offsets if b > 0 and inicio + b <= fim})
    if not candidatos:
        raise ValueError(f"Sem fronteira de token verificável no offset {inicio}")
    baixo, alto, escolhido = 0, len(candidatos) - 1, None
    while baixo <= alto:
        meio = (baixo + alto) // 2
        corte = candidatos[meio]
        n = len(tokenizer.encode(corpo[inicio:corte]).ids)
        if n <= limite:
            escolhido = corte
            baixo = meio + 1
        else:
            alto = meio - 1
    if escolhido is None or escolhido <= inicio:
        raise ValueError(f"Nenhum corte cabe em {limite} tokens no offset {inicio}")
    return escolhido


def _registro(corpo, inicio, fim, tokenizer, limite, sobreposicao, doc_uid, fonte_sha256,
              caminho, politica, secao, secao_inicio):
    trecho = corpo[inicio:fim]
    tokens = len(tokenizer.encode(trecho).ids)
    if tokens > limite or not trecho or fim <= inicio:
        raise ValueError(f"Segmento inválido: {inicio}:{fim}, {tokens} tokens")
    identidade = hashlib.sha256(json.dumps(
        [doc_uid, fonte_sha256, inicio, fim, politica],
        ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    return {
        "segmento_id": identidade, "doc_uid": doc_uid, "caminho": caminho,
        "fonte_sha256": fonte_sha256, "secao": secao[:160], "secao_inicio": secao_inicio,
        "secao_sha256": hashlib.sha256(secao.encode()).hexdigest(),
        "inicio": inicio, "fim": fim,
        "inicio_utf8": len(corpo[:inicio].encode("utf-8")),
        "fim_utf8": len(corpo[:fim].encode("utf-8")),
        "texto": trecho, "texto_sha256": hashlib.sha256(trecho.encode()).hexdigest(),
        "tokens": tokens, "limite_tokens": limite, "sobreposicao_alvo": sobreposicao,
        "tokenizador_sha256": ARTEFATO_SHA256, "politica": politica,
    }


LIMITE_FLEXIVEL = 2048
POLITICA_FLEXIVEL = f"documental:150-500-900:{REVISAO_BGE}:{LIMITE_FLEXIVEL}:v1"


def segmentar_flexivel(corpo, *, tokenizer, doc_uid, fonte_sha256, caminho):
    """Plano único para passagens FTS5 e BGE. Nenhuma escrita no índice."""
    from estrutura_documental import reconhecer
    from segmentacao_arrumar import intervalos_flexiveis

    titulos = {0: "corpo"}
    abertura = None
    primeira = True
    for secao in reconhecer(corpo):
        if secao["tipo"] == "parte":
            abertura = secao["inicio"]
        elif secao["tipo"] in ("capitulo", "introducao", "epilogo", "prefacio"):
            inicio = secao["inicio"]
            # Um título de parte curto acompanha a contribuição seguinte.
            if abertura is not None and len(corpo[abertura:inicio].split()) < 150:
                inicio = abertura
            if primeira and len(corpo[:inicio].split()) < 150:
                inicio = 0
            titulos[inicio] = secao["titulo"]
            primeira = False
            abertura = None
    limites = sorted(titulos)
    segmentos = []
    for a, b in intervalos_flexiveis(corpo, limites):
        inicio_secao = limites[bisect.bisect_right(limites, a)-1]
        while a < b:
            fim = b
            if len(tokenizer.encode(corpo[a:b]).ids) > LIMITE_FLEXIVEL:
                fim = _corte_por_tokens(corpo, a, b, LIMITE_FLEXIVEL, tokenizer)
                cortes = _fronteiras(corpo, a, b)
                pos = bisect.bisect_right(cortes, fim)
                if pos:
                    fim = cortes[pos-1]
            registro = _registro(corpo, a, fim, tokenizer, LIMITE_FLEXIVEL, 0,
                                 doc_uid, fonte_sha256, caminho, POLITICA_FLEXIVEL,
                                 titulos[inicio_secao], inicio_secao)
            registro["palavras"] = len(registro["texto"].split())
            segmentos.append(registro)
            a = fim
    validar_cobertura(corpo, segmentos)
    return segmentos


def _fim_segmento(corpo, inicio, limites, limite, tokenizer):
    escolhido = None
    for indice in range(bisect.bisect_right(limites, inicio), len(limites)):
        fim = limites[indice]
        if len(tokenizer.encode(corpo[inicio:fim]).ids) > limite:
            break
        escolhido = fim
    return escolhido or _corte_por_tokens(corpo, inicio, limites[-1], limite, tokenizer)


def segmentar(corpo: str, *, limite: int, tokenizer: Tokenizer,
              doc_uid: str, fonte_sha256: str, caminho: str,
              sobreposicao: int | None = None) -> list[dict]:
    if limite not in CONFIGURACOES:
        raise ValueError(f"Granularidade não autorizada: {limite}")
    if not corpo:
        return []
    sobreposicao = CONFIGURACOES[limite] if sobreposicao is None else sobreposicao
    if not 0 <= sobreposicao < limite:
        raise ValueError("Sobreposição vetorial deve ser menor que o limite de tokens")
    segmentos = []
    for secao_inicio, secao_fim, secao in _secoes(corpo):
        limites = _fronteiras(corpo, secao_inicio, secao_fim)
        inicio = secao_inicio
        fim_anterior = secao_inicio
        while inicio < secao_fim:
            escolhido = _fim_segmento(corpo, inicio, limites, limite, tokenizer)
            if escolhido <= fim_anterior and fim_anterior < secao_fim:
                inicio = fim_anterior
                escolhido = _fim_segmento(corpo, inicio, limites, limite, tokenizer)
            politica = f"bge-m3:{REVISAO_BGE}:{limite}:{sobreposicao}:v1"
            registro = _registro(corpo, inicio, escolhido, tokenizer, limite, sobreposicao,
                                 doc_uid, fonte_sha256, caminho, politica, secao, secao_inicio)
            segmentos.append(registro)
            trecho = registro["texto"]
            fim_anterior = escolhido
            if escolhido == secao_fim:
                break
            if sobreposicao == 0:
                inicio = escolhido
                continue
            enc = tokenizer.encode(trecho, add_special_tokens=False)
            indice = max(0, len(enc.ids) - sobreposicao)
            proximo = inicio + enc.offsets[indice][0] if enc.ids else escolhido
            inicio = proximo if inicio < proximo < escolhido else escolhido
    validar_cobertura(corpo, segmentos)
    return segmentos


def validar_cobertura(corpo: str, segmentos: list[dict]) -> None:
    coberto = 0
    for seg in segmentos:
        a, b = seg["inicio"], seg["fim"]
        if a > coberto or a >= b or corpo[a:b] != seg["texto"] or (
                seg.get("sobreposicao_alvo") == 0 and a != coberto):
            raise ValueError(f"Lacuna ou offset inválido em {a}:{b}")
        if hashlib.sha256(seg["texto"].encode()).hexdigest() != seg["texto_sha256"]:
            raise ValueError("Hash textual do segmento divergente")
        coberto = max(coberto, b)
    if coberto != len(corpo):
        raise ValueError(f"Cobertura incompleta: {coberto}/{len(corpo)} caracteres")
