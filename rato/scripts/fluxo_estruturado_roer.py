"""Orquestração das etapas interpretativas estruturadas do Roer."""

from dataclasses import dataclass
from functools import partial
import re
from typing import Callable

from contratos_roer import (
    CAMPOS_SINTESE,
    FORMAT_JSON, MARKER,
    render_ficha,
)
from geracao_estruturada_roer import gerar
from inferencia_rato import FalhaGeracao
from registros_roer import digest, serializar


TEMPLATE_LEITURA_JSON = """\
Leia o trecho abaixo com atenção.

Não faça um resumo escolar.
Não tente explicar tudo.
Use apenas o que aparece no trecho.

A tarefa desta etapa é observar o trecho, não fechar a interpretação do texto inteiro.
Procure produzir matéria-prima útil para a consolidação posterior.

Perguntas de orientação:
- O que parece acontecer neste trecho?
- O que parece organizar o argumento local?
- Que ideia, relação ou passagem precisaria permanecer se 90% do trecho fosse apagado?
- O que é difícil, estranho, instável ou potencialmente central?
- Que autores, obras, exemplos ou casos são mobilizados?

Não confunda frequência com centralidade.
Um termo pode aparecer muitas vezes e ainda assim ser secundário.
Um conceito pode aparecer pouco e ainda assim organizar o trecho.

Prefira poucos elementos bem observados a listas longas.
Quando houver dúvida, marque como hipótese ou centralidade instável.
Não copie os enunciados do template na resposta.

Preserve termos técnicos importantes no idioma original quando necessário.
Se o trecho for bibliografia, agradecimentos, ficha catalográfica, lista de links ou notas editoriais, classifique como MATERIAL PARATEXTUAL.

Identificação do texto: "{titulo}".
Este é o trecho {parte_atual} de {total_partes}.

{format_json}"""

TEMPLATE_SINTESE_JSON = """\
Você está aproximando leituras locais de um mesmo texto chamado "{titulo}".

As unidades abaixo cobrem: {escopo}.

Não tente fechar o sentido do texto inteiro.
Procure apenas o que retorna, o que se conecta e o que parece ganhar peso entre essas partes.

Formato obrigatório:

Responda somente com um objeto JSON conforme o esquema.

partes_declaradas: liste as partes cobertas como números inteiros.

Nos campos de observações, cada item contém texto e partes_referidas. Registre em partes_referidas apenas números de partes que possam ser associados à observação a partir das leituras fornecidas. Use [] quando a associação não estiver identificável. Não atribua a uma observação todo o escopo do grupo por padrão.

recorrencias: conceitos, termos ou problemas que retornam entre as partes

relacoes: relações conceituais que parecem ligar as partes

passagens_densas: frases ou ideias difíceis que parecem importantes

zonas_de_baixa_confianca: conceitos ou relações ainda instáveis, mas possivelmente centrais

zonas_de_baixa_confianca pode ser [] quando não houver zonas de baixa confiança.

autores_obras: preserve todos os autores e obras citados nas leituras anteriores, sem omitir nenhum

autores_obras pode ser [] quando não houver autores nem obras.

palavras_chave: termos relevantes em uma lista de strings. Exemplo: environment, Umwelt, feedback

---
LEITURAS:
"""

TEMPLATE_FICHA_JSON = """\
Você está consolidando rastros de leitura de um texto chamado "{titulo}".

Não use conhecimento externo.
Não transforme hipótese em certeza.
Não tente produzir uma interpretação definitiva.
Não tente tornar o texto mais coerente, sistemático ou conclusivo do que ele parece ser.

A tarefa desta etapa não é decidir o que é mais importante no texto.
A tarefa é reorganizar em prosa os rastros encontrados nas leituras-brutas para que possam ser reencontrados mais tarde.

Imagine alguém retornando a esta ficha daqui a dois anos.
O objetivo não é substituir o texto original.
O objetivo é reavivar algo que possa ter sido esquecido.

Não confunda recorrência com centralidade.
Um termo pode aparecer muitas vezes e ainda assim ser secundário.
Um conceito pode aparecer pouco e ainda assim merecer preservação.

Não ranqueie conceitos.
Não escolha uma tese central.
Não transforme a ficha em resumo escolar.
Não apresente conclusões fechadas.

Quando houver dúvida:
- preserve a dúvida;
- indique a incerteza;
- não feche a interpretação.

Responda somente com um objeto JSON conforme o esquema. Use listas ordenadas de observações em prosa. Cada item tem texto e partes_referidas. Registre em partes_referidas os números das partes identificáveis a partir das atribuições do material. Não use o escopo da unidade como atribuição de um item. Use [] se a parte não for identificável. Uma referência [Parte N] nas orientações abaixo corresponde a um número em partes_referidas.

Formato obrigatório:

movimento_geral:
Descreva em prosa o percurso do texto.

Acompanhe o movimento das partes sem reduzir o texto a uma tese única.
Procure mostrar o que parece acontecer, que problemas surgem, que deslocamentos ocorrem e que questões ganham ou perdem presença ao longo da leitura.

rastros_preservados:
Percorra o material de leitura fornecido, com atenção especial às zonas densas ou passagens densas e às palavras-chave.

Não decida quais são os conceitos mais importantes.
Não descarte elementos apenas porque aparecem pouco.
Não transforme as zonas densas em explicações definitivas.

Procure preservar:
- conceitos, relações ou problemas que aparecem no material de leitura fornecido;
- passagens difíceis, estranhas ou instáveis;
- autores, obras, exemplos, casos, imagens ou situações registradas no material de leitura fornecido;
- termos técnicos no idioma original quando forem relevantes;
- tensões que ainda não precisam ser resolvidas;
- elementos que parecem merecer retorno futuro.

Escreva em parágrafos curtos.
Apresente os rastros preservados em blocos de prosa fragmentária, sem usar conectivos de conclusão ou pacificação como "portanto", "dessa forma" ou "com isso".
Cada parágrafo pode reunir rastros próximos, mas sem forçar uma síntese única.
Use referências [Parte N].

referencias_mobilizadas:
Reorganize em prosa os autores, obras, exemplos, casos, imagens ou situações citadas no material de leitura fornecido.
Não omita uma referência registrada no material fornecido apenas porque ela parece lateral.

Não agrupe tudo numa lista genérica.
Quando a função da referência estiver clara, indique como ela participa do trecho.
Quando não estiver clara, preserve apenas o rastro e indique a incerteza.

Use referências [Parte N].

perguntas_abertas:
Registre perguntas que permanecem após a leitura.

Prefira perguntas geradas pelo próprio texto ou pelas zonas densas.
Não responda às perguntas.

riscos_de_reducao:
Indique como o texto poderia ser achatado por uma leitura rápida.

O que provavelmente se perderia nessa redução?
Use referências [Parte N] quando possível.

rastros_para_retomar:
Liste poucos elementos que podem merecer retorno futuro.

Podem ser conceitos, autores, passagens, tensões, perguntas ou relações ainda pouco claras.
Não explique excessivamente.
Preserve-os como rastros de investigação.

palavras_chave_finais:
termos relevantes em uma lista de strings. Exemplo: ensaio, reificação, anacronismo, crítica imanente
Use listas vazias em referencias_mobilizadas ou perguntas_abertas para ausência explícita, quando aplicável.

---
MATERIAL DE LEITURA:
"""


@dataclass(frozen=True)
class DependenciasFluxo:
    """Dependências explícitas fornecidas pelo orquestrador ao fluxo estruturado."""

    assinatura_chamada: Callable
    anunciar_etapa: Callable
    registrar_cache: Callable
    registrar_etapa_validada: Callable
    validar_texto_modelo: Callable
    registrar_etapa: Callable
    registrar_uso_openai: Callable
    solicitar_resposta: Callable
    consolidar_unidades: Callable
    formatar_partes_cobertas: Callable
    max_unidades_finais: int
    max_rodadas_sintese: int
    grupo_max_partes: int
    timeout_segundos: int
    ollama_url: str


def pedido_leitura(titulo, parte, total, chunk):
    return TEMPLATE_LEITURA_JSON.format(
        titulo=titulo, parte_atual=parte, total_partes=total, format_json=FORMAT_JSON
    ) + "---\nTRECHO:\n" + chunk + "\n"


def pedido_sintese(title, units, material, *, rodada: int = 1):
    escopo = f"{units[0]['rotulo']} a {units[-1]['rotulo']}"
    prompt = TEMPLATE_SINTESE_JSON.format(titulo=title, escopo=escopo) + material + "\n"
    if rodada > 1:
        antes, marcador, dados = prompt.partition("\n---\nLEITURAS:\n")
        prompt = (antes + "\nReutilize as atribuições disponíveis nos itens recebidos. "
                  "O escopo da unidade não atribui uma parte a um item sem referência.\n"
                  + marcador + dados)
    return prompt


def pedido_ficha(titulo, material):
    return TEMPLATE_FICHA_JSON.format(titulo=titulo) + material + "\n"


def unidade(rotulo, partes, conteudo, origem, atribuiveis):
    return {"rotulo": rotulo, "partes_fornecidas": sorted(partes),
            "partes_atribuiveis": sorted(atribuiveis), "origem": origem, "conteudo": conteudo}


def etapa_json(deps: DependenciasFluxo, registros, tipo, etapa, prompt, provedor, modelo, tokens, contexto,
               temperatura, think, partes, *, entradas=(), atribuiveis=None, exclusivo=False,
               ctx_doc=None):
    assinatura = deps.assinatura_chamada(provedor, modelo, etapa, num_predict=tokens,
                                         num_ctx=contexto, temperature=temperatura, think=think)
    deps.anunciar_etapa(etapa)
    transporte = partial(
        gerar,
        provedor=provedor,
        modelo=modelo,
        etapa=etapa,
        ctx_doc=ctx_doc,
        timeout=deps.timeout_segundos,
        ollama_url=deps.ollama_url,
        solicitar_fn=deps.solicitar_resposta,
        registrar_uso_fn=deps.registrar_uso_openai,
        validar_texto_fn=deps.validar_texto_modelo,
        registrar_etapa_fn=deps.registrar_etapa,
    )
    try:
        registro, reaproveitado = registros.executar(
            tipo, etapa, prompt, assinatura, partes, transporte, entradas=entradas,
            atribuiveis=atribuiveis, somente_cache=exclusivo,
        )
    except (ValueError, RuntimeError, KeyError) as erro:
        raise FalhaGeracao(f"{etapa}: {erro}",
                           {"etapa": etapa, **getattr(erro, "registro", {})}) from erro
    if reaproveitado:
        deps.registrar_cache(etapa, f"{provedor}:{modelo}", len(registro["resultado"]["texto_bruto"]), assinatura, ctx_doc=ctx_doc)
        print(f"    ✓ {etapa}: registro canônico reaproveitado")
    else:
        deps.registrar_etapa_validada(etapa, ctx_doc=ctx_doc)
    for aviso in registro["resultado"]["avisos"]:
        print(f"    ! {etapa}: {aviso}")
    return registro


def leitura_json(deps: DependenciasFluxo, registros, titulo, chunk, parte, total, provedor, modelo, tokens, think, exclusivo,
                 *, ctx_doc=None):
    pedido = pedido_leitura(titulo, parte, total, chunk)
    return etapa_json(deps, registros, "leitura", f"leitura_{parte:04}", pedido, provedor, modelo,
                      tokens, 8192, 0.2, think, {parte}, entradas=[digest(chunk)], exclusivo=exclusivo,
                      ctx_doc=ctx_doc)


def sintetizar_e_fichar(deps: DependenciasFluxo, registros, titulo, leituras, registros_leitura, nome_cache,
                       provedor, modelo, orcamentos, limite_ficha, think_sintese, think_ficha,
                       temperatura, *, legado=False, somente_cache_sinteses=False, retomar=1,
                       ctx_doc=None):
    unidades = [
        unidade(f"[Parte {n}]", {n},
                texto if legado else registros_leitura[n-1]["resultado"]["objeto"],
                "leitura_markdown_validada" if legado else "leitura_json", {n})
        for n, texto in enumerate(leituras, 1)
    ]
    leituras_historicas = unidades if legado else []
    rodada = 1
    while len(unidades) > deps.max_unidades_finais and rodada <= deps.max_rodadas_sintese:
        novas = []
        for i in range(0, len(unidades), deps.grupo_max_partes):
            grupo = unidades[i:i + deps.grupo_max_partes]
            numero = i // deps.grupo_max_partes + 1
            partes = {n for item in grupo for n in item["partes_fornecidas"]}
            rotulo = f"[Síntese R{rodada}G{numero} - {deps.formatar_partes_cobertas(sorted(partes))}]"
            etapa = f"sintese_r{rodada}_g{numero}"
            if legado:
                pares = [(item["rotulo"], item["conteudo"]) for item in grupo]
                texto = deps.consolidar_unidades(
                    titulo, pares, rodada, numero, modelo, nome_cache, provedor,
                    orcamentos, retomar, somente_cache_sinteses=True, think=think_sintese, ctx_doc=ctx_doc,
                )
                narrativa = re.split(r"(?im)^\s*RECORRÊNCIAS\s*:", texto, maxsplit=1)
                atribuiveis = {int(n) for n in MARKER.findall(narrativa[1])} & partes if len(narrativa) == 2 else set()
                novas.append(unidade(rotulo, partes, texto, "sintese_markdown_validada", atribuiveis))
                continue
            prompt = pedido_sintese(titulo, grupo, serializar(grupo), rodada=rodada)
            atribuiveis = {n for item in grupo for n in item["partes_atribuiveis"]}
            registro = etapa_json(
                deps, registros, "sintese", etapa, prompt, provedor, modelo,
                orcamentos[min(rodada, len(orcamentos)) - 1], 16384, 0.2, think_sintese, partes,
                entradas=[digest(serializar(item)) for item in grupo], atribuiveis=atribuiveis,
                exclusivo=somente_cache_sinteses or rodada < retomar,
                ctx_doc=ctx_doc,
            )
            obj = registro["resultado"]["objeto"]
            referencias = {n for campo in CAMPOS_SINTESE for item in obj[campo] for n in item["partes_referidas"]}
            novas.append(unidade(rotulo, partes, obj, "sintese_json", referencias))
        unidades = novas
        rodada += 1

    material = unidades
    if legado and rodada > 1:
        # Leituras individuais sustentam citações que as sínteses históricas
        # não associaram a observações. Os textos das sínteses seguem intactos.
        material = {"sinteses": unidades, "leituras_para_conferir_atribuicoes": leituras_historicas}
    disponiveis = {n for item in unidades + leituras_historicas for n in item["partes_atribuiveis"]}
    prompt = pedido_ficha(titulo, serializar(material))
    registro = etapa_json(
        deps, registros, "ficha", "ficha_final", prompt, provedor, modelo,
        limite_ficha, 16384, temperatura, think_ficha, set(range(1, len(leituras) + 1)),
        entradas=[digest(serializar(material))], atribuiveis=disponiveis,
        ctx_doc=ctx_doc,
    )
    resultado = registro["resultado"]
    return (*render_ficha(resultado["objeto"]), resultado["data"])
