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


def montar_ficha_leituras(registros: list[dict], total_partes: int) -> tuple[str, list[str], str]:
    """Monta a ficha F1 das leituras canônicas, sem alterar observações."""
    if len(registros) != total_partes or total_partes < 1:
        raise ValueError("Ficha incompleta: faltam leituras canônicas")
    campos = (("movimento", "Movimento argumentativo"),
              ("conceitos_estruturantes", "Conceitos estruturantes"),
              ("zonas_densas", "Zonas densas"), ("referencias", "Referências"))
    objetos = []
    palavras = []
    for parte, registro in enumerate(registros, 1):
        identidade = registro.get("identidade", {})
        if identidade.get("etapa") != f"leitura_{parte:04}":
            raise ValueError(f"Ficha incompleta: registro da parte {parte} ausente ou fora de ordem")
        resultado = registro.get("resultado", {})
        resposta = resultado.get("resposta_provedor", {})
        if (resposta.get("done_reason") not in (None, "stop")
                or resposta.get("status") not in (None, "completed")):
            raise ValueError(f"Ficha incompleta: geração da parte {parte} não concluída")
        objeto = resultado.get("objeto")
        Draft202012Validator(ESQUEMA_LEITURA).validate(objeto)
        objetos.append(objeto)
        palavras.extend(objeto["palavras_chave"])
    saida = ["Montagem programática das leituras originais, sem consolidação generativa.",
             "A proveniência original identifica a parte, não linhas verificadas.", ""]
    for campo, rotulo in campos:
        saida.extend((f"## {rotulo}", ""))
        for parte, objeto in enumerate(objetos, 1):
            valor = objeto[campo]
            observacoes = [valor] if isinstance(valor, str) and valor else (valor or [])
            saida.extend((f"### Parte {parte}", ""))
            saida.extend(f"- {observacao}" for observacao in observacoes)
            if not observacoes:
                saida.append("(Nenhuma observação registrada nesta categoria.)")
            saida.append("")
    return "\n".join(saida).rstrip() + "\n", palavras, registros[-1]["resultado"]["data"]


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
# O contrato antigo permanece apenas para validar registros históricos.
CAMPOS_CONDENSACAO = ("movimento", "conceitos_estruturantes", "zonas_densas",
                     "referencias", "palavras_chave")
ESQUEMA_CONDENSACAO = {
    "type": "object", "additionalProperties": False,
    "required": ["partes_declaradas", *CAMPOS_CONDENSACAO],
    "properties": {"partes_declaradas": PARTS,
                   **{campo: {"type": "array", "items": OBSERVATION}
                      for campo in CAMPOS_CONDENSACAO}},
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



SECOES_IMANENTES = {
    "movimento_geral": "Movimento geral",
    "conceitos_estruturantes": "Conceitos estruturantes",
    "articulacoes_internas": "Articulações internas",
    "zonas_densas": "Zonas densas",
    "condicoes_da_abstracao": "Condições da abstração",
    "referencias_mobilizadas": "Referências mobilizadas",
    "perguntas_abertas": "Perguntas da leitura",
    "riscos_de_reducao": "Riscos de redução",
}
ESQUEMA_IMANENTE = {
    "type": "object", "additionalProperties": False,
    "required": [*SECOES_IMANENTES, "palavras_chave_finais"],
    "properties": {**{k: {"type": "array", "items": OBSERVATION} for k in SECOES_IMANENTES},
                   "palavras_chave_finais": {"type": "array", "items": {"type": "string"}}},
}


SECOES_SEQUENCIAIS = {k: v for k, v in SECOES_IMANENTES.items()
                      if k not in {"articulacoes_internas", "zonas_densas"}}
ESQUEMA_SEQUENCIAL = {
    "type": "object", "additionalProperties": False,
    "required": [*SECOES_SEQUENCIAIS, "palavras_chave_finais"],
    "properties": {**{k: {"type": "array", "items": OBSERVATION} for k in SECOES_SEQUENCIAIS},
                   "palavras_chave_finais": {"type": "array", "items": {"type": "string"}}},
}
ESQUEMA_INTERNO = {
    "type": "object", "additionalProperties": False, "required": ["observacoes"],
    "properties": {"observacoes": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", "texto"],
        "properties": {"id": {"type": "integer"}, "texto": {"type": "string"}}}}},
}


def colagem(registros):
    zonas, referencias = {}, {}
    for i, r in enumerate(registros, 1):
        obj = r["resultado"]["objeto"]
        for campo, destino in (("referencias", referencias), ("zonas_densas", zonas)):
            for item in obj.get(campo) or []:
                texto = " ".join(item.split())
                if texto:
                    destino.setdefault(texto.casefold(), (texto, set()))[1].add(i)
                    if campo == "zonas_densas":
                        break
    itens = list(zonas.values())
    if len(itens) > 8:
        itens = [itens[round(i*(len(itens)-1)/7)] for i in range(8)]
    def linhas(pares):
        return [f"- {texto} {formatar_partes_cobertas(partes)}" for texto, partes in pares]
    return linhas(itens), linhas(referencias.values())


def render_imanente(obj, analises, registros):
    zonas, referencias = colagem(registros)
    linhas = ["## I. Leitura imanente", ""]
    for chave, titulo in SECOES_IMANENTES.items():
        linhas.extend([f"### {titulo}", ""])
        if chave == "zonas_densas":
            linhas.extend(["Seleção da leitura bruta, em ordem de leitura.", "", *zonas, ""])
            continue
        if chave == "articulacoes_internas":
            grupos = {"intracapitulo": "Intracapítulo", "intercapitulos": "Intercapítulos",
                      "par": "Outras articulações internas"}
            classificados = any(tipo in ("intracapitulo", "intercapitulos") for tipo, _, _ in analises)
            for grupo, rotulo in grupos.items():
                itens = [(ts, texto) for tipo, ts, texto in analises if tipo == grupo]
                if itens and classificados:
                    linhas.extend([f"#### {rotulo}", ""])
                for ts, texto in itens:
                    if any(t.get("secao") for t in ts):
                        creditos = []
                        for t in ts:
                            secao = t.get("secao", {})
                            nome = " — ".join(filter(None, (secao.get("autor"), secao.get("titulo"))))
                            creditos.append(nome or "Seção indeterminada")
                        if grupo == "intracapitulo":
                            linhas.extend([f"{creditos[0]} (linhas {ts[0]['linha']} e {ts[1]['linha']})", ""])
                        else:
                            linhas.extend([" · ".join(f"{nome} (linha {t['linha']})"
                                                      for nome, t in zip(creditos, ts)), ""])
                    linhas.extend([texto + " " + formatar_partes_cobertas([t["parte"] for t in ts]), ""])
            if not any(tipo in grupos for tipo, _, _ in analises):
                linhas.extend(["Sem par elegível.", ""])
            linhas.extend(["### Singularidades e desvios", ""])
            for tipo, ts, texto in analises:
                if tipo == "desvio":
                    t = ts[0]
                    linhas.extend([f"**Segmento {t['numero']}** · linha {t['linha']} · " +
                                   ", ".join(t["criterios"]), "",
                                   texto + f" [Parte {t['parte']}]", ""])
            if not any(tipo == "desvio" for tipo, _, _ in analises):
                linhas.extend(["Sem candidato distinguível.", ""])
            continue
        for item in obj[chave]:
            linhas.extend([item["texto"].strip() + " " + formatar_partes_cobertas(item["partes_referidas"]), ""])
        if chave == "referencias_mobilizadas" and referencias:
            linhas.extend(["<details><summary>Referências registradas na leitura bruta</summary>",
                           "", *referencias, "", "</details>", ""])
        elif not obj[chave]:
            linhas.extend(["Não identificado", ""])
    return "\n".join(linhas).rstrip(), list(obj["palavras_chave_finais"])


ESQUEMAS = {"sequencial": ESQUEMA_SEQUENCIAL, "interno": ESQUEMA_INTERNO,
            "imanente": ESQUEMA_IMANENTE, "leitura": ESQUEMA_LEITURA, "sintese": ESQUEMA_SINTESE,
            "condensacao": ESQUEMA_CONDENSACAO, "ficha": ESQUEMA_FICHA}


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
    if tipo == "interno":
        for i, item in enumerate(obj["observacoes"], 1):
            if (item["id"] != i or not item["texto"].strip() or MARKER.search(item["texto"])
                    or re.search(r"(?m)^\s*(?:#|---)", item["texto"])):
                raise ValueError("Observação interna inválida ou fora de ordem.")
        return obj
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

    campos = (CAMPOS_SINTESE if tipo == "sintese" else
              CAMPOS_CONDENSACAO if tipo == "condensacao" else
              SECOES_SEQUENCIAIS if tipo == "sequencial" else
              SECOES_IMANENTES if tipo == "imanente" else CAMPOS_FICHA)
    opcionais = (
        {"autores_obras", "zonas_de_baixa_confianca"}
        if tipo == "sintese"
        else {"referencias_mobilizadas", "perguntas_abertas"}
    )
    if tipo in {"imanente", "sequencial"}:
        opcionais = {"referencias_mobilizadas"}
    disponiveis = escopo if atribuiveis is None else atribuiveis
    if tipo in {"sintese", "condensacao"} and set(obj["partes_declaradas"]) != escopo:
        raise ValueError("Cobertura declarada divergente")
    if tipo == "condensacao":
        for campo in CAMPOS_CONDENSACAO:
            for item in obj[campo]:
                partes = set(item["partes_referidas"])
                internas = {int(n) for n in MARKER.findall(item["texto"])}
                if not item["texto"].strip() or not partes or not partes <= disponiveis or not internas <= partes:
                    raise ValueError(f"Observação ou atribuição inválida: {campo}")
        return obj
    for campo in campos:
        if not obj[campo] and campo not in opcionais:
            raise ValueError(f"Conteúdo ausente: {campo}")
        for item in obj[campo]:
            partes = set(item["partes_referidas"])
            internas = {int(n) for n in MARKER.findall(item["texto"])}
            if tipo in {"imanente", "sequencial"} and (not partes or re.search(r"(?m)^\s*(?:#|---)", item["texto"])):
                raise ValueError(f"Observação sem parte ou com seção inesperada: {campo}")
            if not item["texto"].strip() or not partes <= disponiveis or not internas <= partes:
                raise ValueError(f"Observação vazia ou atribuição contraditória: {campo}")
    termos = obj["palavras_chave" if tipo == "sintese" else "palavras_chave_finais"]
    if any(not termo.strip() for termo in termos) or (tipo in {"ficha", "imanente", "sequencial"} and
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
