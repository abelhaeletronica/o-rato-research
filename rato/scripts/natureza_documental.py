"""Classificação conservadora de trechos documentais para interfaces de busca."""

import hashlib
import re


def natureza_resultado(item, markdown=None):
    papel = item.get("papel")
    tipo = item.get("tipo")
    if papel == "fonte_textual" or (not papel and tipo == "referencia"):
        return "Fonte documental em Markdown"
    if papel == "leitura":
        return "Leitura bruta"
    if papel != "ficha" and tipo != "ficha":
        return "Natureza indeterminada"
    if markdown is None:
        return "Natureza indeterminada"
    bloco = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n", markdown, re.S)
    if not bloco:
        return "Natureza indeterminada"
    assinatura = re.search(r"(?m)^geracao-corpo-sha256:\s*['\"]?([0-9a-f]{64})['\"]?\s*$", bloco.group(1))
    if not assinatura:
        return "Natureza indeterminada"
    corpo = markdown[bloco.end():]
    inicio = re.search(r"(?m)^## Notas do investigador\s*$", corpo)
    gerado = (corpo[:inicio.start()] if inicio else corpo).rstrip("\n")
    if hashlib.sha256(gerado.encode("utf-8")).hexdigest() != assinatura.group(1):
        return "Natureza indeterminada"
    trecho = str(item.get("texto", "")).strip()
    pos = corpo.find(trecho)
    if not trecho or pos < 0 or corpo.find(trecho, pos + 1) >= 0:
        return "Natureza indeterminada"
    if inicio and pos < inicio.start() < pos + len(trecho):
        return "Conteúdo misto"
    return "Nota do investigador" if inicio and pos >= inicio.start() else "Ficha final"
