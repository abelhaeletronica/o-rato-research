"""Contratos e projeções da geração estruturada do Roer."""

import json
import re

from jsonschema import Draft202012Validator

VERSAO = 1
ROTULOS_LEITURA = ("MOVIMENTO", "CONCEITOS-ESTRUTURANTES", "ZONAS-DENSAS", "REFERÊNCIAS")
TITULOS_FICHA = ("**Movimento geral**", "**Rastros preservados**",
                 "**Referências mobilizadas**", "**Perguntas abertas**",
                 "**Riscos de redução**", "**Rastros para retomar mais tarde**")

FORMAT_JSON = """Formato obrigatório:

Responda com um único objeto JSON conforme o esquema. Não inclua texto fora do objeto.

natureza_do_trecho: textual, paratextual ou indeterminada.
movimento: o que parece acontecer ou se reorganizar neste trecho.
conceitos_estruturantes: lista de strings. Cada item pode conter uma observação interpretativa desenvolvida. Conteúdo: poucos conceitos, relações ou problemas sem os quais o argumento local perderia sua forma.
zonas_densas: lista de strings. Cada item pode conter uma observação interpretativa desenvolvida. Conteúdo: passagens, ideias, tensões ou termos difíceis, estranhos, instáveis ou potencialmente centrais.
referencias: lista de strings. Cada item pode conter uma observação interpretativa desenvolvida. Conteúdo: autores, obras, exemplos, casos, imagens ou situações mobilizadas no trecho, se houver; use null quando não houver.
palavras_chave: até 8 termos relevantes em uma lista JSON; use uma lista vazia quando não houver termos.
O programa insere a identificação da parte e os títulos na publicação.

"""


C_FIELDS = ("conceitos_estruturantes", "zonas_densas", "referencias")


def render_list(value):
    if value is None:
        return "Não identificado"
    return "\n".join("- " + item.replace("\n", "\n  ") for item in value)


ESQUEMA_LEITURA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "natureza_do_trecho",
        "movimento",
        "conceitos_estruturantes",
        "zonas_densas",
        "referencias",
        "palavras_chave",
    ],
    "properties": {
        "natureza_do_trecho": {"type": "string", "enum": ["textual", "paratextual", "indeterminada"]},
        "movimento": {"type": "string"},
        "conceitos_estruturantes": {"type": "array", "items": {"type": "string"}},
        "zonas_densas": {"type": "array", "items": {"type": "string"}},
        "referencias": {"type": ["array", "null"], "items": {"type": "string"}},
        "palavras_chave": {"type": "array", "items": {"type": "string"}},
    },
}

CAMPOS_SINTESE = dict(recorrencias="RECORRÊNCIAS", relacoes="RELAÇÕES", passagens_densas="PASSAGENS-DENSAS",
              zonas_de_baixa_confianca="ZONAS-DE-BAIXA-CONFIANÇA", autores_obras="AUTORES-OBRAS")
PARTS = {"type": "array", "items": {"type": "integer"}}
OBSERVATION = {
    "type": "object", "additionalProperties": False,
    "required": ["texto", "partes_referidas"],
    "properties": {"texto": {"type": "string"}, "partes_referidas": PARTS},
}
ESQUEMA_SINTESE = {
    "type": "object", "additionalProperties": False,
    "required": ["partes_declaradas", *CAMPOS_SINTESE, "palavras_chave"],
    "properties": {"partes_declaradas": PARTS,
                   **{field: {"type": "array", "items": OBSERVATION} for field in CAMPOS_SINTESE},
                   "palavras_chave": {"type": "array", "items": {"type": "string"}}},
}
MARKER = re.compile(r"\[Parte\s+(\d+)\]", re.I)


CAMPOS_FICHA = ("movimento_geral", "rastros_preservados", "referencias_mobilizadas",
          "perguntas_abertas", "riscos_de_reducao", "rastros_para_retomar")
ESQUEMA_FICHA = {
    "type": "object", "additionalProperties": False,
    "required": [*CAMPOS_FICHA, "palavras_chave_finais"],
    "properties": {**{field: {"type": "array", "items": OBSERVATION} for field in CAMPOS_FICHA},
                   "palavras_chave_finais": {"type": "array", "items": {"type": "string"}}},
}
def render_sintese(obj):
    lines = ["PARTES-COBERTAS:\n" + formatar_partes_cobertas(obj["partes_declaradas"])]
    for field, label in CAMPOS_SINTESE.items():
        observations = []
        for item in obj[field]:
            refs = item["partes_referidas"]
            prefix = formatar_partes_cobertas(refs) + " " if refs else ""
            observations.append("- " + prefix + item["texto"].replace("\n", "\n  "))
        lines.append(label + ":\n" + ("\n".join(observations) or
                                      ("Não identificado" if field == "autores_obras" else "")))
    lines.append("PALAVRAS-CHAVE-INTERMEDIARIAS:\n" +
                 (", ".join(obj["palavras_chave"]) or "Não identificado"))
    return "\n\n".join(lines) + "\n"



ESQUEMAS = {"leitura": ESQUEMA_LEITURA, "sintese": ESQUEMA_SINTESE, "ficha": ESQUEMA_FICHA}


def formatar_partes_cobertas(partes):
    return ", ".join(f"[Parte {parte}]" for parte in sorted(set(partes)))


def validar_objeto(tipo, texto, escopo, atribuiveis=None):
    def objeto_sem_duplicatas(pares):
        objeto = dict(pares)
        if len(objeto) != len(pares):
            raise ValueError("Chave JSON duplicada")
        return objeto

    def constante_invalida(valor):
        raise ValueError(f"Constante fora de JSON: {valor}")

    obj = json.loads(texto, object_pairs_hook=objeto_sem_duplicatas, parse_constant=constante_invalida)
    erro = next(Draft202012Validator(ESQUEMAS[tipo]).iter_errors(obj), None)
    if erro:
        raise ValueError(f"Contrato {tipo} em {erro.json_path}: {erro.message}")
    if tipo == "leitura":
        for campo in ("movimento", "conceitos_estruturantes", "zonas_densas", "referencias", "palavras_chave"):
            valor = obj[campo]
            itens = [valor] if isinstance(valor, str) else valor or []
            if any(not item.strip() for item in itens):
                raise ValueError(f"Conteúdo vazio: {campo}")
            if campo in ("conceitos_estruturantes", "zonas_densas") and not itens:
                raise ValueError(f"Conteúdo ausente: {campo}")
            if any(int(n) not in escopo for item in itens for n in MARKER.findall(item)):
                raise ValueError(f"Marcador contraditório: {campo}")
        return obj

    campos = CAMPOS_SINTESE if tipo == "sintese" else CAMPOS_FICHA
    opcionais = (
        {"autores_obras", "zonas_de_baixa_confianca"}
        if tipo == "sintese"
        else {"referencias_mobilizadas", "perguntas_abertas"}
    )
    disponiveis = escopo if atribuiveis is None else atribuiveis
    if tipo == "sintese" and set(obj["partes_declaradas"]) != escopo:
        raise ValueError("Cobertura declarada divergente")
    for campo in campos:
        if not obj[campo] and campo not in opcionais:
            raise ValueError(f"Conteúdo ausente: {campo}")
        for item in obj[campo]:
            partes = set(item["partes_referidas"])
            internas = {int(n) for n in MARKER.findall(item["texto"])}
            if not item["texto"].strip() or not partes <= disponiveis or not internas <= partes:
                raise ValueError(f"Observação vazia ou atribuição contraditória: {campo}")
    termos = obj["palavras_chave" if tipo == "sintese" else "palavras_chave_finais"]
    if any(not termo.strip() for termo in termos) or (tipo == "ficha" and
            (not termos or any("," in termo for termo in termos))):
        raise ValueError("Palavras-chave vazias ou sem projeção fiel")
    if tipo == "ficha":
        for campo in ("rastros_preservados", "referencias_mobilizadas"):
            if obj[campo] and not any(item["partes_referidas"] for item in obj[campo]):
                raise ValueError(f"Seção sem referência a uma parte do texto: {campo}")
    return obj


def campos_leitura(obj):
    movimento = obj["movimento"]
    if obj["natureza_do_trecho"] == "paratextual" and "MATERIAL PARATEXTUAL" not in movimento.upper():
        movimento = "MATERIAL PARATEXTUAL\n" + movimento
    return dict(zip((*ROTULOS_LEITURA, "PALAVRAS-CHAVE"),
                    (movimento, *(render_list(obj[campo]) for campo in C_FIELDS),
                     ", ".join(obj["palavras_chave"]) or "Não identificado"), strict=True))


def render_leitura(obj, parte):
    campos = campos_leitura(obj)
    secoes = [f"{rotulo}:\n[Parte {parte}]\n{campos[rotulo]}" for rotulo in ROTULOS_LEITURA]
    return "\n\n".join(["LEITURA-BRUTA:", *secoes, "PALAVRAS-CHAVE:\n" + campos["PALAVRAS-CHAVE"]]) + "\n"


def render_ficha(obj):
    secoes = []
    for titulo, campo in zip(TITULOS_FICHA, CAMPOS_FICHA, strict=True):
        paragrafos = [
            f"{item['texto']} {formatar_partes_cobertas(item['partes_referidas'])}".rstrip()
            for item in obj[campo]
        ]
        secoes.append(titulo + "\n" + ("\n\n".join(paragrafos) or "Não identificado"))
    return "\n\n".join(secoes), list(obj["palavras_chave_finais"])
