#!/usr/bin/env python3
"""
limpar.py — limpeza unificada de Markdown extraído de PDF para a biblioteca do rato.

O rato lambe o texto antes de roer.

Sequência de limpeza:
  1. Remove cabeçalhos JSTOR e blocos editoriais do início
  2. Normaliza travessões colados
  3. Remove cabeçalhos de página repetidos
  4. Processa notas de rodapé (com continuações)
  5. Une parágrafos quebrados pelo PDF
  6. Limpa chamadas de nota soltas no texto
  7. Limpeza OCR geral (hifenização, aspas, tokens colados, domínios)
  8. (opcional) Converte notas de rodapé para formato Markdown [^N]
  9. (opcional) Marca blocos suspeitos para revisão humana
  10. (opcional) Limpeza adicional via Ollama

Uso:
    python3 rato/scripts/limpar.py arquivo.md --in-place
    python3 rato/scripts/limpar.py --pasta "textos roidos" --in-place
    python3 rato/scripts/limpar.py arquivo.md --in-place --com-ollama
    python3 rato/scripts/limpar.py arquivo.md --in-place --marcar-duvidas
    python3 rato/scripts/limpar.py arquivo.md --in-place --converter-notas
    python3 rato/scripts/limpar.py arquivo.md --saida arquivo-limpo.md
    python3 rato/scripts/limpar.py --pasta "textos roidos" --diagnosticar --recursivo --relatorio rato/logs/diagnostico-md.csv
    python3 rato/scripts/limpar.py arquivo.md --in-place --sem-integridade
"""

from __future__ import annotations

import argparse
import csv
import html
import hashlib
import json
import re
import shutil
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
import unicodedata

import yaml

from i18n_rato import adicionar_argumento_idioma, aplicar_idioma_cli, t

from config_rato import OLLAMA_GENERATE_URL as OLLAMA_URL
from inferencia_rato import ollama_gerar


TEXTOS_ENTRADA_PADRAO = Path("textos roidos")

try:
    import wordninja
except ImportError:
    wordninja = None


# ─────────────────────────────────────────────
# CONSTANTES
# ─────────────────────────────────────────────

LETRAS = "A-Za-zÀ-ÖØ-öø-ÿ"
TIMEOUT_OLLAMA = 180

PREFIXOS_OCR = {"cere", "meta", "movi", "perce", "repre"}
SUFIXOS_OCR = {"ção", "ções", "dade", "mente", "mento", "tude"}
CONECTORES_DOMINIO = {"www", "http", "https", "com", "br", "org", "net", "edu", "gov"}

PALAVRAS_CURTAS_COMUNS = {
    "a", "o", "as", "os", "um", "uma", "e", "ou", "de", "do", "da", "dos", "das",
    "em", "no", "na", "nos", "nas", "por", "com", "sem", "que", "se", "ao", "aos",
    "me", "te", "lhe", "já", "não", "mas", "sim", "tal", "sob", "sua", "seu",
}

PADROES_LIXO_PDF = [
    r"^All use subject to .*$",
    r"^Your use of the JSTOR archive.*$",
    r"^JSTOR is a not-for-profit.*$",
    r"^The MIT Press is collaborating.*$",
    r"^Accessed: .*$",
    r"^Stable URL: .*$",
    r"^Published by: .*$",
    r"^Source: .*$",
    r"^Author\(s\): .*$",
    r"^REFERENCES$",
    r"^Linked references are available on JSTOR.*$",
    r"^You may need to log in to JSTOR.*$",
    r"^http://about\.\s*jstor\.org/terms$",
    r"^<!-- image -->$",
    r"^\s*\d+\s+OCTOBER\s*$",
    r"^OCTOBER\s+\d+.*$",
]

CORRECOES_PONTUAIS = {
    "animalheaded": "animal-headed",
    "lifeconstitutes": "life constitutes",
    "valuesthat is": "values-that is",
    "T o articulate": "To articulate",
    "a possibile": "a possible",
    "und is concealed ness": "undisconcealedness",
    "blessed Basilides": "blessed, Basilides",
    "http://www. martinsfontes. com": "http://www.martinsfontes.com",
    "info@martinsfontes. com": "info@martinsfontes.com",
    "coisauma existência": "coisa - uma existência",
    "determinaçõessua": "determinações - sua",
    "necessida - de": "necessidade",
    "perma - necerão": "permanecerão",
    "inter - rupção": "interrupção",
    "neces - sariamente": "necessariamente",
    "Célu - las": "Células",
    "acres - centa": "acrescenta",
    "infinitamen - te": "infinitamente",
    "senti - dos": "sentidos",
    "estru - tura": "estrutura",
    "esta - do": "estado",
    "recupe - ramos": "recuperamos",
    "Coloca - dos": "Colocados",
    "desco - nhecido": "desconhecido",
    "inte - ligência": "inteligência",
    "seme - lhança": "semelhança",
    "inte - rior": "interior",
    "inex - tenso": "inextenso",
    "natu - ralmente": "naturalmente",
    "idea - lismo": "idealismo",
    "cons - ciência": "consciência",
    "fenô - menos": "fenômenos",
    "conti - nuidade": "continuidade",
    "claramen-te": "claramente",
    "literalmen-te": "literalmente",
    "educaçãonão": "educação não",
    "hábitos motorese o plano": "hábitos motores - e o plano",
    "Presses üniversitaires": "Presses Universitaires",
    "Presses Üniversitaires": "Presses Universitaires",
    "J 999": "1999",
    "Per  cepção": "Percepção",
}

ALGARISMOS_PRIVADOS_PDF = str.maketrans({
    "\uf730": "0",
    "\uf731": "1",
    "\uf732": "2",
    "\uf733": "3",
    "\uf734": "4",
    "\uf735": "5",
    "\uf736": "6",
    "\uf737": "7",
    "\uf738": "8",
    "\uf739": "9",
    "\uf761": "A",
    "\uf764": "D",
})

PROMPT_LIMPEZA_OLLAMA = """\
Você é um editor de texto especializado em limpar OCR de textos acadêmicos em português.

TAREFA:
Corrija apenas artefatos evidentes de OCR no trecho abaixo.

REGRAS OBRIGATÓRIAS:
- Não reescreva o estilo.
- Não resuma.
- Não interprete.
- Não traduza.
- Não complete lacunas.
- Não acrescente informação.
- Preserve a estrutura Markdown.
- Preserve citações, notas, nomes próprios e referências.
- Preserve comentários REVISAR OCR exatamente como aparecem.
- Se não tiver certeza sobre uma correção, mantenha o trecho original.
- Corrija apenas problemas evidentes: palavras quebradas, espaços indevidos,
  pontuação colada, letras trocadas claramente por OCR.
- Responda apenas com o texto limpo, sem comentário antes ou depois.
"""


# ─────────────────────────────────────────────
# 1. REMOÇÃO DE BLOCOS EDITORIAIS (JSTOR etc.)
# ─────────────────────────────────────────────

def remover_bloco_jstor_inicial(texto: str, preservar_inicio: bool = False) -> str:
    """Remove cabeçalhos JSTOR e blocos editoriais do início do ficheiro."""
    # Tenta encontrar marcador de início do conteúdo real
    marcadores = [
        r"^##\s+\S",
        r"^#\s+\S",
    ]
    for marcador in marcadores:
        match = re.search(marcador, texto, flags=re.MULTILINE)
        if match and match.start() > 200 and not preservar_inicio:
            yaml_match = re.match(r"\A(---\n.*?\n---\n\n)", texto, flags=re.DOTALL)
            yaml = yaml_match.group(1) if yaml_match else ""
            return yaml + texto[match.start():]

    # Remove linhas de lixo PDF linha a linha
    linhas = texto.splitlines()
    resultado = []
    for linha in linhas:
        s = linha.strip()
        if any(re.match(p, s, flags=re.IGNORECASE) for p in PADROES_LIXO_PDF):
            continue
        resultado.append(linha)
    return "\n".join(resultado)


# ─────────────────────────────────────────────
# 2. TRAVESSÕES
# ─────────────────────────────────────────────

def normalizar_travessoes(texto: str) -> str:
    """Normaliza travessões colados entre palavras."""
    texto = re.sub(rf"(?<=[{LETRAS}])-(?=[A-ZÁÉÍÓÚÂÊÔÀÃÕÇ])", "—", texto)
    texto = re.sub(
        rf"(?<=[{LETRAS}])-(?=(and|or|but|with|without|to|from|for|hence|rather|"
        rf"though|that|which|when|where|while|because|since)\b)",
        "—", texto,
    )
    texto = re.sub(r"\s+-\s+", " — ", texto)
    texto = re.sub(r"\s+—\s+", " — ", texto)
    return texto


# ─────────────────────────────────────────────
# 3. CABEÇALHOS DE PÁGINA REPETIDOS
# ─────────────────────────────────────────────

def remover_cabecalhos_repetidos(texto: str) -> str:
    """Remove linhas curtas repetidas 3+ vezes — típicas de cabeçalho de página OCR."""
    linhas = texto.split("\n")
    contagem: dict[str, int] = {}
    for linha in linhas:
        normalizada = re.sub(r"\s+", "", linha).strip().lower()
        if (
            8 <= len(normalizada) <= 45
            and re.fullmatch(r"[a-zà-öø-ÿ0-9]+", normalizada)
            and not re.fullmatch(r"\d+", normalizada)
        ):
            contagem[normalizada] = contagem.get(normalizada, 0) + 1

    removiveis = {chave for chave, total in contagem.items() if total >= 3}
    if not removiveis:
        return texto

    filtradas = []
    for linha in linhas:
        if re.fullmatch(r"\s*\d{1,4}\s*", linha):
            continue
        normalizada = re.sub(r"\s+", "", linha).strip().lower()
        if normalizada in removiveis and not re.search(r"\s", linha.strip()):
            continue
        filtradas.append(linha)
    return "\n".join(filtradas)


# ─────────────────────────────────────────────
# 4. NOTAS DE RODAPÉ (lógica robusta do doc20)
# ─────────────────────────────────────────────

PADROES_INICIO_NOTA = (
    "This project", "See ", "Ibid", "Bataille", "Denis ", "Georges ", "Jean",
    "Laura ", "Jacques ", "Mike ", "Kelley", "Kristeva", "Mary ", "Derrida",
    "Hollier", "OC", "The ", "Der ", "Ibid.",
)

PADROES_CONTINUACAO_NOTA = (
    r"^[A-Z][a-z]+\s*\(",
    r"^[A-Z][a-z]+,\s",
    r"^\([A-Z][A-Za-z]+:",
    r"^[A-Z][A-Za-z]+\s+Press,",
    r"^Press,\s*\d{4}",
    r"^Review,\s*no\.",
    r"^Routledge,\s*\d{4}",
    r"^Norton,\s*\d{4}",
    r"^Wing\s*\(",
    r"^p\.\s*\d+",
    r"^pp\.\s*\d+",
    r"^OC\)",
)


def parece_nota_rodape(linha: str) -> bool:
    s = linha.strip()
    if not s:
        return False
    if not re.match(r"^\d{1,3}\.\s+\S+", s):
        return False
    depois_numero = re.sub(r"^\d{1,3}\.\s+", "", s)
    return depois_numero.startswith(PADROES_INICIO_NOTA)


def parece_continuacao_nota(linha: str) -> bool:
    s = linha.strip()
    if not s or parece_titulo_ou_bloco(s) or parece_nota_rodape(s):
        return False
    return any(re.match(p, s) for p in PADROES_CONTINUACAO_NOTA)


def consumir_bloco_nota(linhas: list[str], i: int) -> tuple[list[str], int]:
    """Consome uma nota e suas linhas de continuação prováveis."""
    nota = [linhas[i].strip()]
    i += 1
    while i < len(linhas):
        atual = linhas[i]
        if atual.strip() == "":
            if i + 1 < len(linhas) and parece_continuacao_nota(linhas[i + 1]):
                i += 1
                continue
            break
        if parece_continuacao_nota(atual):
            nota.append(atual.strip())
            i += 1
            continue
        break
    return [" ".join(nota)], i


def parece_titulo_ou_bloco(linha: str) -> bool:
    s = linha.strip()
    if not s:
        return True
    if s.startswith(("#", ">", "- ", "* ", "|", "```", "<!--")):
        return True
    if re.match(r"^\d{1,3}\.\s+", s) and not parece_nota_rodape(s):
        return True
    if len(s) <= 80 and s.isupper() and re.search(rf"[{LETRAS}]", s):
        return True
    return False


def termina_com_ponte_sintatica(linha: str) -> bool:
    s = linha.strip().lower()
    if not s:
        return False
    palavras_ponte = {
        "the", "a", "an", "of", "in", "on", "at", "to", "from", "with",
        "without", "for", "by", "as", "and", "or", "but", "there", "was",
        "were", "is", "are", "its", "their", "his", "her", "this", "that",
        "de", "da", "do", "das", "dos", "e", "ou", "com", "sem", "para",
    }
    ultima = re.sub(r"[^a-zà-öø-ÿ]", "", s.split()[-1])
    return ultima in palavras_ponte


def deve_unir_forte(a: str, b: str) -> bool:
    a = a.rstrip()
    b = b.lstrip()
    if not a or not b:
        return False
    if parece_titulo_ou_bloco(a) or parece_titulo_ou_bloco(b):
        return False
    if a.endswith((".", "?", "!", ":", ";", ")", "]", '"', "\u201d")):
        return False
    if re.match(r"^[a-zà-öø-ÿ(\"'\u2018\u2019]", b):
        return True
    if termina_com_ponte_sintatica(a) and re.match(r"^[A-ZÁÉÍÓÚÂÊÔÀÃÕÇ]", b):
        return True
    if "—" in a[-40:] and re.match(rf"^[A-ZÁÉÍÓÚÂÊÔÀÃÕÇ][{LETRAS}''-]+", b):
        return True
    return False


def processar_notas_e_paragrafos(texto: str) -> str:
    """Une parágrafos quebrados e processa notas de rodapé (lógica robusta)."""
    linhas = texto.splitlines()
    resultado: list[str] = []
    notas_pendentes: list[str] = []
    i = 0

    while i < len(linhas):
        linha = linhas[i]

        if parece_nota_rodape(linha):
            nota, i = consumir_bloco_nota(linhas, i)
            notas_pendentes.extend(nota)
            continue

        if linha.strip() == "":
            j = i + 1
            notas_encontradas: list[str] = []

            while j < len(linhas):
                if linhas[j].strip() == "":
                    j += 1
                    continue
                if parece_nota_rodape(linhas[j]):
                    nota, j = consumir_bloco_nota(linhas, j)
                    notas_encontradas.extend(nota)
                    continue
                break

            if j < len(linhas) and resultado and deve_unir_forte(resultado[-1], linhas[j]):
                notas_pendentes.extend(notas_encontradas)
                resultado[-1] = resultado[-1].rstrip() + " " + linhas[j].strip()
                i = j + 1
                continue

            if notas_pendentes:
                resultado.extend(["", *notas_pendentes, ""])
                notas_pendentes = []
            if notas_encontradas:
                resultado.extend(["", *notas_encontradas, ""])

            if resultado and resultado[-1].strip() != "":
                resultado.append("")

            i += 1
            continue

        if resultado and deve_unir_forte(resultado[-1], linha):
            resultado[-1] = resultado[-1].rstrip() + " " + linha.strip()
        else:
            if notas_pendentes and linha.strip():
                resultado.extend(["", *notas_pendentes, ""])
                notas_pendentes = []
            resultado.append(linha)

        i += 1

    if notas_pendentes:
        resultado.extend(["", *notas_pendentes])

    return "\n".join(resultado)


def limpar_chamadas_nota(texto: str) -> str:
    """Remove chamadas de nota soltas no texto (ex: 'palavra 1 . frase')."""
    texto = re.sub(r'([.!?][""]?)\s+I\s+([A-Z])', r"\1 \2", texto)
    texto = re.sub(r'([.!?][""]?)\s*\d{1,2}\s+([A-Z])', r"\1 \2", texto)
    texto = re.sub(r'([a-zà-öø-ÿ][""]?)\s*\d{1,2}\s+([A-Z])', r"\1 \2", texto)
    return texto


# ─────────────────────────────────────────────
# 5. LIMPEZA OCR GERAL
# ─────────────────────────────────────────────

def juntar_hifenizacao(match: re.Match) -> str:
    esquerda = match.group(1)
    direita = match.group(2)
    direita_norm = direita.lower()

    if direita_norm in {
        "a", "o", "as", "os", "um", "uma", "uns", "umas", "e", "ou",
        "ao", "aos", "à", "às", "de", "do", "da", "dos", "das", "em", "por", "para", "com",
    }:
        return f"{esquerda} - {direita}"

    if direita_norm in {"me", "te", "se", "lhe", "lhes", "lo", "la", "los", "las", "no", "na", "nos", "nas"}:
        return f"{esquerda}-{direita}"

    if (
        len(esquerda) <= 3
        or len(direita) <= 3
        or esquerda.lower() in PREFIXOS_OCR
        or direita_norm in SUFIXOS_OCR
    ):
        return f"{esquerda}{direita}"

    return match.group(0)


def normalizar_dominios_e_emails(texto: str) -> str:
    texto = re.sub(r"\b(www|http|https)\.\s+", r"\1.", texto, flags=re.IGNORECASE)
    texto = re.sub(r"\b(www|http|https)\s+\.", r"\1.", texto, flags=re.IGNORECASE)
    texto = re.sub(r"\.\s+(?=(com|br|org|net|edu|gov)\b)", ".", texto, flags=re.IGNORECASE)

    def juntar_ponto(match: re.Match) -> str:
        esquerda, direita = match.group(1), match.group(2)
        if (
            esquerda.lower() in CONECTORES_DOMINIO
            or direita.lower() in CONECTORES_DOMINIO
            or "@" in esquerda
            or "@" in direita
        ):
            return f"{esquerda}.{direita}"
        return match.group(0)

    for _ in range(3):
        texto = re.sub(
            r"\b([A-Za-z0-9_@-]{2,})\s*\.\s*([A-Za-z]{2,})\b",
            juntar_ponto,
            texto,
        )
    return texto


def separar_token_colado(match: re.Match) -> str:
    palavra = match.group(0)
    if wordninja is None or len(palavra) < 18 or not palavra.islower():
        return palavra
    partes = wordninja.split(palavra)
    if 2 <= len(partes) <= 4 and all(len(p) >= 2 for p in partes):
        return " ".join(partes)
    return palavra


def normalizar_aspas_linha(linha: str) -> str:
    partes = linha.split('"')
    if len(partes) < 3:
        return linha
    resultado = [partes[0]]
    aberta = True
    for parte in partes[1:]:
        if aberta:
            if resultado[-1] and re.search(rf"[{LETRAS}0-9)]$", resultado[-1]):
                resultado[-1] += " "
            resultado.append('"' + parte.lstrip())
        else:
            if resultado[-1].endswith(" "):
                resultado[-1] = resultado[-1].rstrip()
            proxima = parte
            if proxima and re.match(rf"^[{LETRAS}0-9]", proxima):
                proxima = " " + proxima
            resultado.append('"' + proxima)
        aberta = not aberta
    return "".join(resultado)


def limpar_ocr(texto: str) -> str:
    """Limpeza OCR geral: hifenização, aspas, tokens, domínios."""
    texto = html.unescape(texto)
    texto = texto.replace("\r\n", "\n").replace("\r", "\n")
    texto = texto.replace("\u0002", "")
    texto = texto.translate(ALGARISMOS_PRIVADOS_PDF)
    texto = texto.replace("，", ",").replace("（", "(").replace("）", ")")
    texto = normalizar_dominios_e_emails(texto)

    for original, corrigido in CORRECOES_PONTUAIS.items():
        texto = texto.replace(original, corrigido)

    # Espaço antes de pontuação
    texto = re.sub(r"\s+([,.;:!?])", r"\1", texto)

    # Aspas internas
    texto = re.sub(
        r'"([^"\n]{1,120})"',
        lambda m: '"' + m.group(1).strip() + '"',
        texto,
    )
    texto = re.sub(rf"\"[ \t]+(?=[{LETRAS}])", '"', texto)
    texto = re.sub(rf"(?<=[{LETRAS}])[ \t]+\"(?=[\s,.;:)])", '"', texto)

    # Parênteses e colchetes
    texto = re.sub(r"([(\[])\s+", r"\1", texto)
    texto = re.sub(r"\s+([)\]])", r"\1", texto)

    # Hifenização OCR
    for padrao in [
        rf"\b([{LETRAS}]{{1,20}})\s+-\s+([{LETRAS}]{{1,20}})\b",
        rf"\b([{LETRAS}]{{1,20}})\s+-([{LETRAS}]{{1,20}})\b",
        rf"\b([{LETRAS}]{{1,20}})-\s+([{LETRAS}]{{1,20}})\b",
    ]:
        texto = re.sub(padrao, juntar_hifenizacao, texto)

    texto = re.sub(r"\s+-\s+", " - ", texto)
    texto = re.sub(rf"(?<=[{LETRAS}])\s+-([{LETRAS}]{{4,}})", r" - \1", texto)
    texto = re.sub(rf"([,.;:!?])([{LETRAS}])", r"\1 \2", texto)

    # Tokens colados (CamelCase acidental)
    texto = re.sub(
        rf"(?<=[a-zà-öø-ÿ])(?=[A-ZÁÉÍÓÚÂÊÔÀÃÕÇ][a-zà-öø-ÿ]{{2,}})",
        " ", texto,
    )
    texto = re.sub(r"(?<=[a-zà-öø-ÿ])(?=[A-Z]{2}\b)", " ", texto)
    texto = re.sub(r"\b[a-z]{18,}\b", separar_token_colado, texto)

    for original, corrigido in CORRECOES_PONTUAIS.items():
        texto = texto.replace(original, corrigido)
    texto = normalizar_dominios_e_emails(texto)

    linhas = []
    for linha in texto.split("\n"):
        linha = normalizar_aspas_linha(linha)
        if "|" in linha:
            linhas.append(linha.rstrip())
        else:
            linhas.append(re.sub(r"[ \t]{2,}", " ", linha).rstrip())

    texto = "\n".join(linhas)
    texto = re.sub(r"\n{3,}", "\n\n", texto)
    return texto.strip() + "\n"


# ─────────────────────────────────────────────
# 6. CONVERSÃO DE NOTAS PARA FORMATO MARKDOWN
# ─────────────────────────────────────────────

def converter_notas_markdown(texto: str) -> str:
    """Converte notas de rodapé soltas para formato [^N] do Markdown."""
    linhas = texto.split('\n')
    notas_processadas: dict[str, dict] = {}
    ocorrencias_por_num: dict[str, list] = defaultdict(list)
    linhas_para_remover: set[int] = set()

    # Encontrar definições explícitas com os mesmos padrões flexíveis
    # do antigo converter_notas.py.
    for idx, linha in enumerate(linhas):
        match = re.search(r'^-\s+(\d+)\s+(.+)$', linha)
        if match:
            num, texto_def = match.group(1), match.group(2).strip()
            ocorrencias_por_num[num].append(('def_expl', idx, texto_def))
            continue
        match = re.search(r'^(\d+)\s+(.+)$', linha)
        if match:
            num, texto_def = match.group(1), match.group(2).strip()
            if len(num) <= 3 and len(texto_def) > 10:
                ocorrencias_por_num[num].append(('def_expl', idx, texto_def))

    # Encontrar referências no texto
    for idx, linha in enumerate(linhas):
        for match in re.finditer(r'\s(\d+)\s+\.', linha):
            num = match.group(1)
            if num not in notas_processadas:
                notas_processadas[num] = {'tipo': 'ponto', 'linha_idx': idx, 'match': match, 'def_texto': ''}
        for match in re.finditer(r'\s(\d+)\s+,', linha):
            num = match.group(1)
            if num not in notas_processadas:
                notas_processadas[num] = {'tipo': 'virgula', 'linha_idx': idx, 'match': match, 'def_texto': ''}
        for match in re.finditer(r'([\w\'\"\)\]]) (\d+)(\s|$)', linha):
            num = match.group(2)
            if num not in notas_processadas:
                notas_processadas[num] = {
                    'tipo': 'geral', 'linha_idx': idx, 'match': match,
                    'grupos': (match.group(1), match.group(3)), 'def_texto': '',
                }

    # Associar definições
    for num in ocorrencias_por_num:
        def_expl = [o for o in ocorrencias_por_num[num] if o[0] == 'def_expl']
        if def_expl and num in notas_processadas:
            notas_processadas[num]['def_texto'] = def_expl[0][2]
            linhas_para_remover.add(def_expl[0][1])

    # Aplicar conversões por linha
    linhas_editadas = linhas.copy()
    conversoes_por_linha: dict[int, list] = defaultdict(list)
    for num, info in notas_processadas.items():
        if info['def_texto']:
            conversoes_por_linha[info['linha_idx']].append((num, info))

    for idx in sorted(conversoes_por_linha.keys()):
        linha = linhas_editadas[idx]
        conversoes_ord = sorted(conversoes_por_linha[idx], key=lambda x: x[1]['match'].start(), reverse=True)
        for num, info in conversoes_ord:
            match = info['match']
            tipo = info['tipo']
            if tipo == 'ponto':
                linha = linha[:match.start()] + f'[^{num}].' + linha[match.end():]
            elif tipo == 'virgula':
                linha = linha[:match.start()] + f'[^{num}],' + linha[match.end():]
            elif tipo == 'geral':
                g1, g3 = info['grupos']
                linha = linha[:match.start()] + f'{g1}[^{num}]{g3}' + linha[match.end():]
        linhas_editadas[idx] = linha

    linhas_editadas = [l for i, l in enumerate(linhas_editadas) if i not in linhas_para_remover]

    if notas_processadas:
        resultado_linhas = linhas_editadas + ['', '## Notas de Rodapé', '']
        for num in sorted(notas_processadas.keys(), key=lambda x: int(x)):
            def_texto = notas_processadas[num]['def_texto']
            if def_texto:
                resultado_linhas.append(f'[^{num}]: {def_texto}')
        return '\n'.join(resultado_linhas)

    return '\n'.join(linhas_editadas)


# ─────────────────────────────────────────────
# 7. MARCAÇÃO DE DÚVIDAS OCR
# ─────────────────────────────────────────────

def motivos_revisao_ocr(bloco: str) -> list[str]:
    motivos = []
    texto = bloco.strip()
    if not texto or texto.startswith("<!-- REVISAR OCR:"):
        return motivos
    if "\ufffd" in texto or "�" in texto:
        motivos.append("caractere ilegível")
    if re.search(r"\b[a-zà-öø-ÿ]{22,}\b", texto):
        motivos.append("token longo possivelmente colado")
    if re.search(r"\b[bcdfghjklmnpqrstvwxyzç]{5,}\b", texto, flags=re.IGNORECASE):
        motivos.append("sequência consonantal incomum")
    tokens = re.findall(rf"\b[{LETRAS}]{{1,20}}\b", texto.lower())
    sequencia_curta = estranhas = maior_suspeita = 0
    for token in tokens:
        if len(token) <= 4:
            sequencia_curta += 1
            if token not in PALAVRAS_CURTAS_COMUNS:
                estranhas += 1
            if sequencia_curta >= 8 and estranhas >= 4:
                maior_suspeita = max(maior_suspeita, sequencia_curta)
        else:
            sequencia_curta = estranhas = 0
    if maior_suspeita:
        motivos.append("sequência de palavras curtas incomuns")
    return motivos


def marcar_duvidas_ocr(texto: str) -> str:
    blocos = re.split(r"(\n{2,})", texto.strip())
    resultado = []
    for bloco in blocos:
        if not bloco or re.fullmatch(r"\n{2,}", bloco):
            resultado.append(bloco)
            continue
        motivos = motivos_revisao_ocr(bloco)
        if motivos:
            marcador = (
                "<!-- REVISAR OCR: trecho possivelmente corrompido; "
                f"motivos: {', '.join(motivos)} -->"
            )
            resultado.append(f"{marcador}\n{bloco}")
        else:
            resultado.append(bloco)
    return "".join(resultado).strip() + "\n"


# ─────────────────────────────────────────────
# 8. LIMPEZA VIA OLLAMA (opcional)
# ─────────────────────────────────────────────

def chamar_ollama_limpeza(prompt: str, modelo: str, tentativas: int = 3) -> str:
    options = {"temperature": 0.0, "num_ctx": 8192, "num_predict": 2200}
    for tentativa in range(tentativas):
        try:
            dados = ollama_gerar(
                prompt,
                modelo,
                options=options,
                timeout=TIMEOUT_OLLAMA,
                url=OLLAMA_URL,
            )
            return dados.get("response", "").strip()
        except Exception as erro:
            if tentativa == tentativas - 1:
                raise RuntimeError(f"Ollama falhou: {erro}") from erro
            time.sleep(2 * (tentativa + 1))
    return ""


def dividir_chunks_ollama(texto: str, max_chars: int = 3000) -> list[str]:
    paragrafos = [p for p in re.split(r"\n{2,}", texto) if p.strip()]
    chunks, atual, tamanho = [], [], 0
    for par in paragrafos:
        p_tam = len(par)
        if atual and tamanho + p_tam + 2 > max_chars:
            chunks.append("\n\n".join(atual))
            atual, tamanho = [], 0
        if p_tam > max_chars:
            frases = re.split(r"(?<=[.!?])\s+", par)
            bloco, bloco_tam = [], 0
            for frase in frases:
                if bloco and bloco_tam + len(frase) + 1 > max_chars:
                    chunks.append(" ".join(bloco))
                    bloco, bloco_tam = [], 0
                bloco.append(frase)
                bloco_tam += len(frase) + 1
            if bloco:
                chunks.append(" ".join(bloco))
            continue
        atual.append(par)
        tamanho += p_tam + 2
    if atual:
        chunks.append("\n\n".join(atual))
    return chunks or [texto]


def limpar_com_ollama(texto: str, modelo: str, max_chars: int = 3000, seletivo: bool = False) -> str:
    if seletivo:
        blocos = re.split(r"(\n{2,})", texto.strip())
        suspeitos = [b for b in blocos if b.strip() and not re.fullmatch(r"\n{2,}", b) and motivos_revisao_ocr(b)]
        print(f"  Ollama seletivo: {len(suspeitos)} bloco(s) suspeito(s)")
        resultado = []
        processados = 0
        for bloco in blocos:
            if not bloco.strip() or re.fullmatch(r"\n{2,}", bloco):
                resultado.append(bloco)
                continue
            motivos = motivos_revisao_ocr(bloco)
            if not motivos:
                resultado.append(bloco)
                continue
            processados += 1
            print(f"  [{processados}/{len(suspeitos)}] limpando bloco ({', '.join(motivos)})...")
            prompt = f"{PROMPT_LIMPEZA_OLLAMA}\n\nTRECHO:\n{bloco}"
            limpo = chamar_ollama_limpeza(prompt, modelo=modelo)
            resultado.append(limpo or bloco)
        return "".join(resultado).strip() + "\n"
    else:
        chunks = dividir_chunks_ollama(texto, max_chars=max_chars)
        print(f"  Ollama completo: {len(chunks)} chunk(s)")
        limpos = []
        for i, chunk in enumerate(chunks, start=1):
            print(f"  [{i}/{len(chunks)}] limpando...")
            if "<!-- REVISAR OCR:" in chunk:
                limpos.append(chunk)
                continue
            prompt = f"{PROMPT_LIMPEZA_OLLAMA}\n\nTRECHO:\n{chunk}"
            limpo = chamar_ollama_limpeza(prompt, modelo=modelo)
            limpos.append(limpo or chunk)
        return "\n\n".join(limpos).strip() + "\n"


# ─────────────────────────────────────────────
# PIPELINE PRINCIPAL
# ─────────────────────────────────────────────

def separar_frontmatter(texto: str) -> tuple[str, str]:
    """Separa frontmatter YAML para evitar limpeza estrutural dentro dos metadados."""
    match = re.match(r"\A(---\s*\n.*?\n---\s*\n?)(.*)\Z", texto, flags=re.DOTALL | re.MULTILINE)
    if not match:
        return "", texto
    return match.group(1).rstrip() + "\n\n", match.group(2)


def substituir_imagens_base64(texto: str) -> str:
    """Remove cargas Base64 enormes, preservando um marcador legível da imagem."""
    padrao = re.compile(
        r"!\[([^\]]*)\]\(\s*data:\s*image/[^)]*\)",
        flags=re.IGNORECASE | re.DOTALL,
    )
    return padrao.sub(
        lambda match: f"[Imagem incorporada removida: {(match.group(1) or 'imagem').strip()}]",
        texto,
    )


def carregar_evidencia(caminho: Path, bruto: bytes) -> tuple[dict | None, Path]:
    cache = caminho.parent / ".docling-current" / "evidencias" / f"{caminho.name}.json"
    if not cache.exists():
        return None, cache
    try:
        dados = json.loads(cache.read_text(encoding="utf-8"))
        if dados.get("versao") != 1 or dados.get("sha256") != hashlib.sha256(bruto).hexdigest():
            raise ValueError("versao ou SHA-256 divergente")
        doc = dados["documento"]
        if not isinstance(doc, dict) or not isinstance(doc.get("texts"), list):
            raise ValueError("estrutura invalida")
        return doc, cache
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as erro:
        print(f"  Evidencia ignorada: {erro}")
        return None, cache


def texto_com_mapa(texto: str) -> tuple[str, list[tuple[int, int]]]:
    """Normalize entities/whitespace while retaining original character offsets."""
    caracteres, mapa = [], []
    for m in re.finditer(r"\\[\\`*_{}\[\]()#+.!|>\-]|&(?:#\d+|#x[0-9a-fA-F]+|[A-Za-z]+);|.", texto, re.DOTALL):
        valor = m.group()[1:] if m.group().startswith("\\") and len(m.group()) == 2 else html.unescape(m.group())
        for ch in valor:
            ch = " " if ch.isspace() else ch
            if ch == " " and caracteres and caracteres[-1] == " ":
                mapa[-1] = (mapa[-1][0], m.end())
            else:
                caracteres.append(ch)
                mapa.append((m.start(), m.end()))
    return "".join(caracteres), mapa


def preparar_estrutura(texto: str, doc: dict) -> tuple[str, dict[str, str]]:
    """Only edit aligned occurrences; labels alone never authorize deletion."""
    if re.search(r"<!-- RATO_ESTRUTURA_\d+ -->", texto):
        return texto, {}
    itens = doc["texts"]
    if not all(isinstance(x, dict) for x in itens):
        return texto, {}
    norm = lambda s: texto_com_mapa(s)[0].strip()
    exportados = [x for x in itens if x.get("content_layer") != "furniture"]

    def associar(corpo, registros):
        normal, mapa = texto_com_mapa(corpo)
        grupos = defaultdict(list)
        for x in registros:
            valor = norm(x.get("text", ""))
            if valor:
                grupos[valor].append(x)
        encontrados = {}
        for valor, grupo in grupos.items():
            matches = list(re.finditer(re.escape(valor), normal))
            def bloco_inteiro(m):
                a, b = mapa[m.start()][0], mapa[m.end()-1][1]
                inicio = corpo.rfind("\n", 0, a) + 1
                fim = corpo.find("\n", b)
                fim = len(corpo) if fim < 0 else fim
                return re.fullmatch(r"\s*(?:#{1,6}\s+|[-*+]\s+|\d+[.)]\s+){0,2}", corpo[inicio:a]) and not corpo[b:fim].strip()
            matches = [m for m in matches if bloco_inteiro(m)]
            if len(matches) != len(grupo):
                continue
            for x, m in zip(grupo, matches):
                encontrados[id(x)] = (mapa[m.start()][0], mapa[m.end()-1][1])
        return encontrados

    posicoes = associar(texto, exportados)
    grupos = defaultdict(list)
    deslocados = []
    for x in itens:
        if x.get("label") not in {"page_header", "page_footer", "text", "list_item"}:
            continue
        for p in x.get("prov", []):
            pagina = doc.get("pages", {}).get(str(p.get("page_no")), {})
            altura = pagina.get("size", {}).get("height", 0)
            bbox = p.get("bbox", {})
            inicio, fim = p.get("charspan", [0, 0])
            fonte = x.get("text", "")
            if not altura:
                continue
            topo, base = bbox.get("t", 0), bbox.get("b", 0)
            if bbox.get("coord_origin") == "BOTTOMLEFT":
                topo, base = altura - topo, altura - base
            elif bbox.get("coord_origin") != "TOPLEFT":
                continue
            if not (0 <= topo <= base <= altura):
                continue
            if not (0 <= inicio < fim <= len(fonte)):
                if base <= altura * .15:
                    deslocados.append((x, p, inicio, fim))
                continue
            trecho = fonte[inicio:fim]
            chave = norm(trecho)
            if 8 <= len(chave) <= 200 and base <= altura * .15:
                grupos[chave].append((x, p, inicio, fim))

    # Docling can retain offsets from before a small text normalization.
    # Only repair a near-offset, exact suffix already corroborated elsewhere.
    for chave, ocorrencias in grupos.items():
        if len({p.get("page_no") for _, p, _, _ in ocorrencias}) < 3:
            continue
        for x, p, inicio, fim in deslocados:
            fonte = x.get("text", "")
            a = fonte.find(chave)
            if a >= 0 and fonte.count(chave) == 1 and fonte.endswith(chave) and abs(a-inicio) <= 4:
                ocorrencias.append((x, p, a, len(fonte)))

    remocoes = []
    cortes = defaultdict(list)
    for chave, ocorrencias in grupos.items():
        if len({p.get("page_no") for _, p, _, _ in ocorrencias}) < 3:
            continue
        for x, p, inicio, fim in ocorrencias:
            if id(x) not in posicoes:
                continue
            a, b = posicoes[id(x)]
            local, mapa = texto_com_mapa(texto[a:b])
            matches = list(re.finditer(re.escape(chave), local))
            if len(matches) != 1:
                continue
            m = matches[0]
            inicio_md, fim_md = a + mapa[m.start()][0], a + mapa[m.end()-1][1]
            linha_inicio = texto.rfind("\n", 0, inicio_md) + 1
            linha_fim = texto.find("\n", fim_md)
            linha_fim = len(texto) if linha_fim < 0 else linha_fim
            if re.fullmatch(r"\s*(?:[-*+]\s*)?", texto[linha_inicio:inicio_md]) and not texto[fim_md:linha_fim].strip():
                inicio_md, fim_md = linha_inicio, linha_fim
            remocoes.append((inicio_md, fim_md))
            cortes[id(x)].append((inicio, fim))
    for a, b in sorted(set(remocoes), reverse=True):
        texto = texto[:a] + texto[b:]

    # Align protective blocks after removing corroborated editorial fragments.
    limpos = []
    for x in exportados:
        copia = dict(x)
        valor = x.get("text", "")
        for a, b in sorted(cortes[id(x)], reverse=True):
            valor = valor[:a] + valor[b:]
        copia["text"] = valor
        limpos.append(copia)
    posicoes = associar(texto, limpos)
    protecoes = []
    filhos_figuras = {r.get("$ref") for figura in doc.get("pictures", []) for r in figura.get("children", [])}
    for x in limpos:
        if x.get("label") not in {"section_header", "caption", "list_item", "formula"} and x.get("self_ref") not in filhos_figuras:
            continue
        if id(x) not in posicoes:
            continue
        a, b = posicoes[id(x)]
        inicio = texto.rfind("\n", 0, a) + 1
        fim = texto.find("\n", b)
        fim = len(texto) if fim < 0 else fim
        prefixo = texto[inicio:a]
        if re.fullmatch(r"\s*(?:#{1,6}\s+|[-*+]\s+|\d+[.)]\s+){0,2}", prefixo) and not texto[b:fim].strip():
            protecoes.append((inicio, fim, texto[inicio:fim]))

    for i, x in enumerate(limpos):
        if x.get("label") != "formula" or x.get("text") or not x.get("orig", "").strip():
            continue
        anterior = next((posicoes[id(v)][1] for v in reversed(limpos[:i]) if id(v) in posicoes), None)
        posterior = next((posicoes[id(v)][0] for v in limpos[i+1:] if id(v) in posicoes), None)
        if anterior is None or posterior is None or anterior >= posterior:
            continue
        intervalo = texto[anterior:posterior]
        marcador = "<!-- formula-not-decoded -->"
        if intervalo.count(marcador) == 1 and sum(v.get("label") == "formula" for v in limpos[max(0,i-1):i+2]) == 1:
            a = anterior + intervalo.index(marcador)
            protecoes.append((a, a + len(marcador), x["orig"]))

    legendas = {r.get("$ref") for figura in doc.get("pictures", []) for r in figura.get("captions", [])}
    for x in limpos:
        if x.get("self_ref") not in legendas or id(x) not in posicoes:
            continue
        _, b = posicoes[id(x)]
        m = re.match(r"\s*(<!-- image -->)", texto[b:])
        if m:
            protecoes.append((b + m.start(1), b + m.end(1), m.group(1)))

    protegidos = {}
    limite = len(texto) + 1
    for a, b, valor in sorted(set(protecoes), reverse=True):
        if b > limite:
            continue
        token = f"<!-- RATO_ESTRUTURA_{len(protegidos)} -->"
        protegidos[token] = valor
        texto = texto[:a] + token + texto[b:]
        limite = a
    return texto, protegidos


def lamber(
    texto: str,
    com_ollama: bool = False,
    modelo_ollama: str = "qwen3:8b",
    ollama_chars: int = 3000,
    ollama_seletivo: bool = False,
    marcar_duvidas: bool = False,
    converter_notas: bool = False,
    evidencia: dict | None = None,
) -> str:
    """Pipeline completo de limpeza."""
    frontmatter, corpo = separar_frontmatter(texto)
    texto = substituir_imagens_base64(corpo)
    protegidos = {}
    if evidencia is not None:
        try:
            texto, protegidos = preparar_estrutura(texto, evidencia)
        except (TypeError, ValueError, KeyError, AttributeError, IndexError):
            texto = substituir_imagens_base64(corpo)
            protegidos = {}

    # 1. Remove blocos JSTOR e editoriais
    texto = remover_bloco_jstor_inicial(texto, preservar_inicio=bool(protegidos))

    # 2. Normaliza travessões
    texto = normalizar_travessoes(texto)

    # 3. Remove cabeçalhos de página repetidos
    texto = remover_cabecalhos_repetidos(texto)

    # 4 + 5. Processa notas e une parágrafos quebrados
    texto = processar_notas_e_paragrafos(texto)

    # 6. Limpa chamadas de nota soltas
    texto = limpar_chamadas_nota(texto)

    # 7. Limpeza OCR geral
    texto = limpar_ocr(texto)

    # 8. Converte notas para formato Markdown [^N] (opcional)
    if converter_notas:
        texto = converter_notas_markdown(texto)

    # 9. Marca dúvidas (opcional, antes do Ollama)
    if marcar_duvidas and not com_ollama:
        texto = marcar_duvidas_ocr(texto)

    # 10. Limpeza via Ollama (opcional)
    if com_ollama:
        if marcar_duvidas:
            texto = marcar_duvidas_ocr(texto)
        partes = re.split(r"(<!-- RATO_ESTRUTURA_\d+ -->)", texto) if protegidos else [texto]
        resultado = []
        for parte in partes:
            if parte in protegidos or not parte.strip():
                resultado.append(parte)
                continue
            limpo = limpar_com_ollama(
                parte, modelo=modelo_ollama, max_chars=ollama_chars, seletivo=ollama_seletivo,
            )
            if protegidos:
                prefixo = parte[:len(parte) - len(parte.lstrip())]
                sufixo = parte[len(parte.rstrip()):]
                limpo = prefixo + limpo.strip() + sufixo
            resultado.append(limpo)
        texto = "".join(resultado)

    for token, valor in protegidos.items():
        if texto.count(token) != 1:
            raise ValueError("Bloco estrutural protegido perdido durante limpeza")
        texto = texto.replace(token, valor)
    texto = re.sub(r"\n{3,}", "\n\n", texto)
    return frontmatter + texto.strip() + "\n"


# ─────────────────────────────────────────────
# DIAGNÓSTICO DE QUALIDADE
# ─────────────────────────────────────────────

def diagnosticar_markdown(caminho: Path) -> dict[str, object]:
    """Mede sinais de ruído de conversão sem alterar o arquivo."""
    texto = caminho.read_text(encoding="utf-8", errors="replace")
    frontmatter, corpo = separar_frontmatter(texto)
    linhas = corpo.splitlines()
    nao_vazias = [linha.strip() for linha in linhas if linha.strip()]
    palavras = re.findall(r"\w+", corpo, flags=re.UNICODE)
    linhas_curtas = [linha for linha in nao_vazias if len(linha) < 45]
    hifenizacoes = len(re.findall(r"\w-\s*\n\s*\w", corpo))
    marcadores_pagina = sum(
        1
        for linha in nao_vazias
        if re.fullmatch(r"(page\s*)?\d{1,4}|[-–—]?\s*\d{1,4}\s*[-–—]?", linha, re.IGNORECASE)
    )
    caracteres_estranhos = sum(
        1
        for ch in corpo
        if ch == "�" or ch in {"\uf0a7", "\uf0b7"} or (
            unicodedata.category(ch)[0] == "C" and ch not in "\n\t\r"
        )
    )
    formula_nao_decodificada = corpo.count("<!-- formula-not-decoded -->")

    contagem_linhas: dict[str, int] = defaultdict(int)
    for linha in nao_vazias:
        if 5 <= len(linha) <= 140:
            contagem_linhas[linha] += 1
    linhas_repetidas = sum(total - 1 for total in contagem_linhas.values() if total > 2)

    delimitadores_frontmatter = sum(1 for linha in texto.splitlines()[:100] if linha.strip() == "---")
    media_linha = (
        sum(len(linha) for linha in nao_vazias) / len(nao_vazias)
        if nao_vazias else 0.0
    )
    proporcao_linhas_curtas = len(linhas_curtas) / len(nao_vazias) if nao_vazias else 0.0

    pontuacao = 0
    problemas: list[str] = []
    if len(palavras) < 500:
        pontuacao += 2
        problemas.append("muito-curto")
    if proporcao_linhas_curtas > 0.45:
        pontuacao += 2
        problemas.append("muitas-linhas-curtas")
    elif proporcao_linhas_curtas > 0.30:
        pontuacao += 1
        problemas.append("linhas-curtas")
    if hifenizacoes > 20:
        pontuacao += 2
        problemas.append("hifenizacao-alta")
    elif hifenizacoes > 5:
        pontuacao += 1
        problemas.append("hifenizacao")
    if marcadores_pagina > 20:
        pontuacao += 1
        problemas.append("marcadores-pagina")
    if caracteres_estranhos > 30:
        pontuacao += 2
        problemas.append("caracteres-estranhos")
    elif caracteres_estranhos > 5:
        pontuacao += 1
        problemas.append("alguns-caracteres-estranhos")
    if linhas_repetidas > 10:
        pontuacao += 1
        problemas.append("linhas-repetidas")
    if formula_nao_decodificada > 20:
        pontuacao += 1
        problemas.append("formulas-nao-decodificadas")
    if delimitadores_frontmatter > 2:
        pontuacao += 2
        problemas.append("frontmatter-duplicado")
    if media_linha < 35 and len(linhas) > 100:
        pontuacao += 1
        problemas.append("linhas-muito-quebradas")

    if pontuacao >= 4:
        status = "ruim/duvidoso"
    elif pontuacao >= 2:
        status = "aceitavel-com-ressalvas"
    else:
        status = "bom-para-roer"

    return {
        "arquivo": str(caminho),
        "status": status,
        "pontuacao": pontuacao,
        "problemas": ";".join(problemas),
        "palavras": len(palavras),
        "linhas": len(linhas),
        "media_linha": round(media_linha, 1),
        "proporcao_linhas_curtas": round(proporcao_linhas_curtas, 3),
        "hifenizacoes": hifenizacoes,
        "marcadores_pagina": marcadores_pagina,
        "caracteres_estranhos": caracteres_estranhos,
        "linhas_repetidas": linhas_repetidas,
        "formulas_nao_decodificadas": formula_nao_decodificada,
        "frontmatter_chars": len(frontmatter),
        "delimitadores_frontmatter_inicio": delimitadores_frontmatter,
    }


def salvar_relatorio_diagnostico(registros: list[dict[str, object]], relatorio: Path) -> None:
    relatorio.parent.mkdir(parents=True, exist_ok=True)
    campos = [
        "status",
        "pontuacao",
        "problemas",
        "palavras",
        "linhas",
        "media_linha",
        "proporcao_linhas_curtas",
        "hifenizacoes",
        "marcadores_pagina",
        "caracteres_estranhos",
        "linhas_repetidas",
        "formulas_nao_decodificadas",
        "delimitadores_frontmatter_inicio",
        "arquivo",
    ]
    with relatorio.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=campos)
        writer.writeheader()
        for registro in registros:
            writer.writerow({campo: registro.get(campo, "") for campo in campos})


def imprimir_resumo_diagnostico(registros: list[dict[str, object]]) -> None:
    contagem: dict[str, int] = defaultdict(int)
    for registro in registros:
        contagem[str(registro["status"])] += 1
    print("\nDiagnostico de qualidade dos Markdown")
    for status in ("bom-para-roer", "aceitavel-com-ressalvas", "ruim/duvidoso"):
        print(f"  {status}: {contagem.get(status, 0)}")

    piores = sorted(registros, key=lambda r: int(r["pontuacao"]), reverse=True)[:10]
    if piores:
        print("\nArquivos que mais pedem revisao:")
        for registro in piores:
            nome = Path(str(registro["arquivo"])).name
            problemas = registro["problemas"] or "sem sinais fortes"
            print(f"  {registro['pontuacao']:>2} · {registro['status']} · {nome} · {problemas}")


def extrair_frontmatter_yaml(texto: str) -> tuple[dict, str]:
    """Extrai frontmatter YAML como dicionário; se falhar, preserva tudo no corpo."""
    match = re.match(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", texto, flags=re.DOTALL | re.MULTILINE)
    if match:
        raw_frontmatter = match.group(1)
        try:
            meta = yaml.safe_load(raw_frontmatter) or {}
            if isinstance(meta, dict):
                return meta, match.group(2).lstrip("\n")
        except yaml.YAMLError:
            meta = carregar_frontmatter_tolerante(raw_frontmatter)
            if meta:
                return meta, match.group(2).lstrip("\n")
    return {}, texto


def carregar_frontmatter_tolerante(raw_frontmatter: str) -> dict:
    """Tenta recuperar frontmatter antigo com scalars textuais sem aspas."""
    linhas_corrigidas: list[str] = []
    campos_textuais = {"title", "titulo", "author", "authors", "lingua", "língua", "tipo", "excerto"}
    for linha in raw_frontmatter.splitlines():
        match = re.match(r"^([A-Za-zÀ-ÖØ-öø-ÿ0-9_-]+):\s+(.+)$", linha)
        if match and match.group(1) in campos_textuais:
            valor = match.group(2).strip()
            if not valor.startswith(("'", '"', "[", "{", "|", ">")):
                linha = f"{match.group(1)}: {json.dumps(valor, ensure_ascii=False)}"
        linhas_corrigidas.append(linha)
    try:
        meta = yaml.safe_load("\n".join(linhas_corrigidas)) or {}
        return meta if isinstance(meta, dict) else {}
    except yaml.YAMLError:
        return {}


def escrever_frontmatter_yaml(meta: dict, corpo: str) -> str:
    frontmatter = yaml.dump(
        meta,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    ).strip()
    return f"---\n{frontmatter}\n---\n\n{corpo.lstrip()}"


def salvar_backup_integridade(caminho: Path, raiz_backup: Path) -> None:
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    destino = raiz_backup / f"{caminho.stem}.bak-integridade-{timestamp}{caminho.suffix}"
    destino.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(caminho, destino)


def atualizar_frontmatter_integridade(
    registro: dict[str, object],
    raiz_backup: Path,
    sem_backup: bool = False,
) -> None:
    caminho = Path(str(registro["arquivo"]))
    texto = caminho.read_text(encoding="utf-8", errors="replace")
    meta, corpo = extrair_frontmatter_yaml(texto)
    while True:
        meta_extra, corpo_sem_frontmatter_extra = extrair_frontmatter_yaml(corpo)
        if meta_extra:
            meta = {**meta_extra, **meta}
            corpo = corpo_sem_frontmatter_extra
            continue
        match_bloco_invalido = re.match(r"\A---\s*\n.*?\n---\s*\n?(.*)\Z", corpo, flags=re.DOTALL | re.MULTILINE)
        if match_bloco_invalido:
            corpo = match_bloco_invalido.group(1).lstrip("\n")
            continue
        break
    problemas = [
        problema
        for problema in str(registro.get("problemas", "")).split(";")
        if problema
    ]
    meta["integridade-md"] = {
        "status": registro["status"],
        "pontuacao": int(registro["pontuacao"]),
        "problemas": problemas,
        "diagnosticado-em": datetime.now().date().isoformat(),
        "metricas": {
            "palavras": int(registro["palavras"]),
            "linhas": int(registro["linhas"]),
            "proporcao-linhas-curtas": float(registro["proporcao_linhas_curtas"]),
            "hifenizacoes": int(registro["hifenizacoes"]),
            "marcadores-pagina": int(registro["marcadores_pagina"]),
            "caracteres-estranhos": int(registro["caracteres_estranhos"]),
            "linhas-repetidas": int(registro["linhas_repetidas"]),
            "formulas-nao-decodificadas": int(registro["formulas_nao_decodificadas"]),
            "delimitadores-frontmatter-inicio": int(registro["delimitadores_frontmatter_inicio"]),
        },
    }
    if not sem_backup:
        salvar_backup_integridade(caminho, raiz_backup)
    caminho.write_text(escrever_frontmatter_yaml(meta, corpo), encoding="utf-8")


def atualizar_frontmatters_integridade(
    registros: list[dict[str, object]],
    raiz_backup: Path,
    sem_backup: bool = False,
) -> None:
    for registro in registros:
        atualizar_frontmatter_integridade(registro, raiz_backup, sem_backup=sem_backup)


# ─────────────────────────────────────────────
# PROCESSAMENTO DE FICHEIROS
# ─────────────────────────────────────────────

def processar_arquivo(
    caminho: Path,
    destino: Path | None,
    in_place: bool,
    sufixo: str,
    atualizar_integridade: bool = True,
    **kwargs,
) -> Path:
    bruto = caminho.read_bytes()
    texto = bruto.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    evidencia, cache = carregar_evidencia(caminho, bruto)
    if in_place:
        backup = caminho.with_suffix(caminho.suffix + ".bak")
        if not backup.exists():
            backup.write_text(texto, encoding="utf-8")
    limpo = lamber(texto, evidencia=evidencia, **kwargs)

    if in_place:
        saida = caminho
    elif destino:
        saida = destino
    else:
        saida = caminho.with_name(f"{caminho.stem}{sufixo}{caminho.suffix}")

    saida.write_text(limpo, encoding="utf-8")
    if atualizar_integridade:
        registro = diagnosticar_markdown(saida)
        atualizar_frontmatter_integridade(
            registro,
            Path("rato/backups/integridade-md"),
            sem_backup=True,
        )
    if evidencia is not None:
        try:
            cache.unlink(missing_ok=True)
        except OSError as erro:
            print(f"  Nao foi possivel remover evidencia: {erro}")
    return saida


def listar_markdowns(pasta: Path, recursivo: bool = False) -> list[Path]:
    pastas_ignoradas = {
        ".cache_indexador", ".embeddings", ".git", "__pycache__",
        "fichas", "leituras-brutas", "rato", "relacoes",
    }
    padrao = "**/*.md" if recursivo else "*.md"
    return [
        c for c in sorted(pasta.glob(padrao))
        if not any(parte in pastas_ignoradas for parte in c.parts)
    ]


def catalogar_saida(
    caminho: Path,
    forcar: bool,
    sem_backup: bool,
    autores: Path | None,
) -> list[str]:
    """Aplica a etapa de catalogacao bibliografica no arquivo ja limpo."""
    from catalogar import (
        carregar_autores,
        catalogar_arquivo,
        escrever_com_frontmatter,
        salvar_backup,
    )

    autores_simples, autores_compostos = carregar_autores(autores)
    corpo, original, meta, alterados = catalogar_arquivo(
        caminho,
        forcar=forcar,
        autores_simples=autores_simples,
        autores_compostos=autores_compostos,
    )
    if meta == original:
        return []

    if not sem_backup:
        salvar_backup(caminho, Path("rato/backups/catalogar"))
    caminho.write_text(escrever_com_frontmatter(meta, corpo), encoding="utf-8")
    return alterados

# ─────────────────────────────────────────────
# ENTRADA
# ─────────────────────────────────────────────

def main() -> None:
    aplicar_idioma_cli()
    parser = argparse.ArgumentParser(
        description=t("limpar.cli.desc"),
        epilog=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    grupo_entrada = parser.add_mutually_exclusive_group()
    grupo_entrada.add_argument("arquivo", nargs="?", type=Path, help=t("limpar.cli.arquivo"))
    grupo_entrada.add_argument("--pasta", type=Path, help=t("limpar.cli.pasta", padrao=TEXTOS_ENTRADA_PADRAO))

    grupo_saida = parser.add_mutually_exclusive_group()
    grupo_saida.add_argument("--in-place", action="store_true", help=t("limpar.cli.in_place"))
    grupo_saida.add_argument("--saida", type=Path, help=t("limpar.cli.saida"))

    parser.add_argument("--com-ollama", action="store_true", help=t("limpar.cli.com_ollama"))
    parser.add_argument("--modelo-ollama", default="qwen3:8b", help=t("limpar.cli.modelo_ollama"))
    parser.add_argument("--ollama-chars", type=int, default=3000, help=t("limpar.cli.ollama_chars"))
    parser.add_argument("--ollama-seletivo", action="store_true", help=t("limpar.cli.ollama_seletivo"))
    parser.add_argument("--marcar-duvidas", action="store_true", help=t("limpar.cli.marcar_duvidas"))
    parser.add_argument("--diagnosticar", action="store_true", help=t("limpar.cli.diagnosticar"))
    parser.add_argument("--atualizar-frontmatter", action="store_true", help=t("limpar.cli.atualizar_fm"))
    parser.add_argument("--integridade-sem-backup", action="store_true", help=t("limpar.cli.int_sem_backup"))
    parser.add_argument("--backup-integridade", type=Path, default=Path("rato/backups/integridade-md"), help=t("limpar.cli.backup_int"))
    parser.add_argument("--sem-integridade", action="store_true", help=t("limpar.cli.sem_int"))
    parser.add_argument("--relatorio", type=Path, default=Path("rato/logs/diagnostico-md.csv"), help=t("limpar.cli.relatorio"))
    parser.add_argument("--recursivo", action="store_true", help=t("limpar.cli.recursivo"))
    parser.add_argument("--limite", type=int, default=0, help=t("limpar.cli.limite"))
    parser.add_argument("--converter-notas", action="store_true", help=t("limpar.cli.converter_notas"))
    parser.add_argument("--catalogar", action="store_true", help=t("limpar.cli.catalogar"))
    parser.add_argument("--catalogar-forcar", action="store_true", help=t("limpar.cli.cat_forcar"))
    parser.add_argument("--catalogar-sem-backup", action="store_true", help=t("limpar.cli.cat_sem_backup"))
    parser.add_argument("--autores", type=Path, default=None, help=t("limpar.cli.autores"))
    parser.add_argument(
        "--limpeza-pdf",
        action="store_true",
        help=t("limpar.cli.limpeza_pdf"),
    )
    adicionar_argumento_idioma(parser)

    args = parser.parse_args()

    if args.ollama_seletivo and not args.com_ollama:
        parser.error(t("limpar.err.seletivo"))
    if args.saida and args.pasta:
        parser.error(t("limpar.err.saida_pasta"))
    if args.diagnosticar and args.saida:
        parser.error(t("limpar.err.diag_saida"))
    if args.atualizar_frontmatter and not args.diagnosticar:
        parser.error(t("limpar.err.fm_diag"))
    if not args.arquivo and not args.pasta:
        args.pasta = TEXTOS_ENTRADA_PADRAO

    # Sufixo para ficheiro de saída quando não é in-place
    sufixo = "-lambo"
    if args.com_ollama:
        sufixo += "-ollama-seletivo" if args.ollama_seletivo else "-ollama"
    if args.marcar_duvidas:
        sufixo += "-revisar"
    if args.converter_notas:
        sufixo += "-notas"

    kwargs = dict(
        com_ollama=args.com_ollama,
        modelo_ollama=args.modelo_ollama,
        ollama_chars=args.ollama_chars,
        ollama_seletivo=args.ollama_seletivo,
        marcar_duvidas=args.marcar_duvidas,
        converter_notas=args.converter_notas,
    )

    if args.pasta:
        arquivos = listar_markdowns(args.pasta, recursivo=args.recursivo)
        if args.limite:
            arquivos = arquivos[:args.limite]
        if not arquivos:
            raise SystemExit(t("limpar.msg.nenhum_md", pasta=args.pasta))
        if args.diagnosticar:
            registros = [diagnosticar_markdown(caminho) for caminho in arquivos]
            salvar_relatorio_diagnostico(registros, args.relatorio)
            if args.atualizar_frontmatter:
                atualizar_frontmatters_integridade(
                    registros,
                    args.backup_integridade,
                    sem_backup=args.integridade_sem_backup,
                )
            imprimir_resumo_diagnostico(registros)
            print(t("limpar.msg.relatorio", caminho=args.relatorio))
            if args.atualizar_frontmatter:
                print(t("limpar.msg.fm_atualizado"))
            return
        print(t("limpar.msg.encontrados", qtd=len(arquivos)))
        ok = erros = 0
        for arq in arquivos:
            try:
                saida = processar_arquivo(
                    arq,
                    None,
                    args.in_place,
                    sufixo,
                    atualizar_integridade=not args.sem_integridade,
                    **kwargs,
                )
                msg_catalogar = ""
                if args.catalogar:
                    alterados = catalogar_saida(
                        saida,
                        forcar=args.catalogar_forcar,
                        sem_backup=args.catalogar_sem_backup,
                        autores=args.autores,
                    )
                    msg_catalogar = (
                        t("limpar.msg.cat_itens", itens=", ".join(alterados))
                        if alterados else t("limpar.msg.cat_sem")
                    )
                print(f"  ✅ {arq.name} → {saida.name}{msg_catalogar}")
                ok += 1
            except Exception as e:
                print(f"  ❌ {arq.name} — {e}")
                erros += 1
        print(f"\n✅ {ok}  ❌ {erros}")
    else:
        if not args.arquivo or not args.arquivo.exists():
            raise SystemExit(t("limpar.msg.arq_nao_enc", arquivo=args.arquivo))
        if args.diagnosticar:
            registros = [diagnosticar_markdown(args.arquivo)]
            salvar_relatorio_diagnostico(registros, args.relatorio)
            if args.atualizar_frontmatter:
                atualizar_frontmatters_integridade(
                    registros,
                    args.backup_integridade,
                    sem_backup=args.integridade_sem_backup,
                )
            imprimir_resumo_diagnostico(registros)
            print(t("limpar.msg.relatorio", caminho=args.relatorio))
            if args.atualizar_frontmatter:
                print(t("limpar.msg.fm_atualizado"))
            return
        saida = processar_arquivo(
            args.arquivo,
            args.saida,
            args.in_place,
            sufixo,
            atualizar_integridade=not args.sem_integridade,
            **kwargs,
        )
        if args.catalogar:
            alterados = catalogar_saida(
                saida,
                forcar=args.catalogar_forcar,
                sem_backup=args.catalogar_sem_backup,
                autores=args.autores,
            )
            if alterados:
                print(f"✅ {args.arquivo.name} → {saida.name}{t('limpar.msg.cat_itens', itens=', '.join(alterados))}")
            else:
                print(f"✅ {args.arquivo.name} → {saida.name}{t('limpar.msg.cat_sem')}")
        else:
            print(f"✅ {args.arquivo.name} → {saida.name}")


if __name__ == "__main__":
    main()
