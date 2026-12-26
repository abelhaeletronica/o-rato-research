"""Orquestração das etapas interpretativas estruturadas do Roer."""

from dataclasses import dataclass
from functools import partial
from typing import Callable

from contratos_roer import (
    CAMPOS_CONDENSACAO, ESQUEMA_CONDENSACAO, ESQUEMA_FICHA,
    MARKER,
    render_ficha, render_imanente, ESQUEMA_SEQUENCIAL, ESQUEMA_INTERNO,
)
from prompts_roer import (
    TEMPLATE_LEITURA_JSON, TEMPLATE_CONDENSACAO_JSON, TEMPLATE_FICHA_JSON,
    pedido_leitura, pedido_condensacao, pedido_ficha, pedido_movimento, pedido_interno,
)
from geracao_estruturada_roer import gerar
from inferencia_rato import FalhaGeracao
from registros_roer import digest, serializar
from orcamentos_roer import MODELO_OLLAMA_PADRAO, MODELO_TERRA
from tokens_locais_roer import contar


# Limites conhecidos do endpoint e do contexto solicitado ao Ollama neste fluxo.
CONTEXTOS_CONHECIDOS = {("openai", MODELO_TERRA): 1_050_000,
                       ("ollama", MODELO_OLLAMA_PADRAO): 16_384}


def escolher_consolidacao(estrategia, provedor, modelo, pedido, teto_saida, *,
                          limite_contexto=None, canonicas=True, esquema=ESQUEMA_FICHA):
    """Escolhe antes da inferência, com limite conservador para entrada e saída."""
    if estrategia not in {"direta", "hierarquica", "auto"}:
        raise ValueError(f"Estratégia de consolidação desconhecida: {estrategia}")
    if limite_contexto is not None and limite_contexto <= 0:
        raise ValueError("Limite de contexto deve ser positivo")
    if estrategia == "hierarquica":
        return "hierarquica"
    if not canonicas:
        if estrategia == "auto":
            return "hierarquica"
        raise FalhaGeracao("Consolidação direta exige leituras JSON canônicas")
    conhecido = (16_384 if provedor == "ollama" else
                CONTEXTOS_CONHECIDOS.get((provedor, modelo)))
    contexto = (min(conhecido, limite_contexto) if conhecido and limite_contexto else
                (limite_contexto or conhecido or 16_384))
    entrada_pedido, exata = contar(pedido, provedor, modelo)
    entrada_esquema, _ = contar(serializar(esquema), provedor, modelo)
    # O esquema é reservado mesmo quando o Ollama o aplica como gramática.
    # A diferença observada entre tokenizer local e prompt_eval_count foi 11.
    entrada_maxima = entrada_pedido + entrada_esquema + (64 if exata else 0)
    margem = max(2048, (contexto + 9) // 10) if contexto else 0
    cabe = bool(contexto and entrada_maxima + teto_saida + margem <= contexto)
    if cabe:
        return "direta"
    if estrategia == "auto":
        return "hierarquica"
    raise FalhaGeracao(
        f"Consolidação direta sem margem de contexto comprovada: entrada<= {entrada_maxima}, "
        f"saída={teto_saida}, margem={margem}, contexto={contexto or 'desconhecido'}"
    )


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
    max_rodadas_sintese: int
    timeout_segundos: int
    ollama_url: str


def unidade(rotulo, partes, conteudo, origem, atribuiveis):
    return {"rotulo": rotulo, "partes_fornecidas": sorted(partes),
            "partes_atribuiveis": sorted(atribuiveis), "origem": origem, "conteudo": conteudo}


def validar_condensacao_partes(grupo, obj):
    if len(serializar(obj).encode("utf-8")) >= len(serializar(grupo).encode("utf-8")):
        raise ValueError("Condensação sem redução de volume")
    for campo in CAMPOS_CONDENSACAO:
        entrada_partes = set()
        for item in grupo:
            conteudo = item["conteudo"]
            if item["origem"] == "leitura_json":
                if conteudo[campo]:
                    entrada_partes.update(item["partes_fornecidas"])
            else:
                entrada_partes.update(n for obs in conteudo[campo]
                                      for n in obs["partes_referidas"])
        saida_partes = {n for obs in obj[campo] for n in obs["partes_referidas"]}
        if entrada_partes != saida_partes:
            raise ValueError(f"Atribuições divergentes na condensação: {campo}")


def capacidade_saida_grupo(grupo, provedor, modelo, teto_saida):
    """Exige espaço para transportar literalmente as cinco dimensões.

    É uma condição de capacidade, não uma previsão do tamanho da geração.
    """
    if any(item["origem"] not in {"leitura_json", "condensacao_json"} for item in grupo):
        cabecalho = ("PARTES-COBERTAS:\nMOVIMENTO:\nCONCEITOS-ESTRUTURANTES:\n"
                     "ZONAS-DENSAS:\nREFERÊNCIAS:\nPALAVRAS-CHAVE:\n")
        material = cabecalho + "\n".join(str(item["conteudo"]) for item in grupo)
        necessario, _ = contar(material, provedor, modelo)
        return necessario <= teto_saida
    partes = sorted({n for item in grupo for n in item["partes_fornecidas"]})
    projecao = {"partes_declaradas": partes}
    for campo in CAMPOS_CONDENSACAO:
        observacoes = []
        for item in grupo:
            valor = item["conteudo"][campo]
            if item["origem"] == "leitura_json":
                for texto in ([valor] if isinstance(valor, str) else valor or []):
                    observacoes.append({"texto": texto,
                                        "partes_referidas": item["partes_fornecidas"]})
            else:
                observacoes.extend(valor)
        projecao[campo] = observacoes
    necessario, _ = contar(serializar(projecao), provedor, modelo)
    return necessario <= teto_saida


def etapa_json(deps: DependenciasFluxo, registros, tipo, etapa, prompt, provedor, modelo, tokens, contexto,
               temperatura, think, partes, *, entradas=(), atribuiveis=None, exclusivo=False,
               ctx_doc=None, estrategia_consolidacao=None, validar_extra=None):
    alvo = getattr(registros, "etapa_retomada", None)
    if alvo and provedor == "openai":
        if etapa == alvo:
            tokens = registros.orcamento_retomada
        elif ordem_etapa(etapa) < ordem_etapa(alvo):
            exclusivo = True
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
        extras = ({"estrategia_consolidacao": estrategia_consolidacao}
                  if estrategia_consolidacao is not None else {})
        if validar_extra is not None:
            extras["validar_extra"] = validar_extra
        registro, reaproveitado = registros.executar(
            tipo, etapa, prompt, assinatura, partes, transporte, entradas=entradas,
            atribuiveis=atribuiveis, somente_cache=exclusivo, **extras,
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


def ordem_etapa(etapa: str) -> tuple[int, int, int]:
    if etapa.startswith("leitura_"):
        return (0, int(etapa.split("_")[1]), 0)
    if etapa.startswith(("sintese_r", "condensacao_r")):
        rodada, grupo = etapa.split("_r", 1)[1].split("_g")
        return (1, int(rodada), int(grupo))
    if etapa.startswith("interno_"):
        return (3, int(etapa.split("_")[1]), 0)
    if etapa == "ficha_final":
        return (2, 0, 0)
    raise ValueError(f"Etapa de retomada desconhecida: {etapa}")


def leitura_json(deps: DependenciasFluxo, registros, titulo, chunk, parte, total, provedor, modelo, tokens, think, exclusivo,
                 *, ctx_doc=None, contexto_ollama=8192, experimental=False):
    pedido = pedido_leitura(titulo, parte, total, chunk)
    if provedor == "ollama" and not exclusivo:
        from capacidade_leitura_roer import verificar_leitura
        verificar_leitura(chunk, pedido, provedor, modelo, contexto_ollama, tokens,
                         estruturado=True, experimental=experimental)
    return etapa_json(deps, registros, "leitura", f"leitura_{parte:04}", pedido, provedor, modelo,
                      tokens, contexto_ollama, 0.2, think, {parte}, entradas=[digest(chunk)], exclusivo=exclusivo,
                      ctx_doc=ctx_doc)


def sintetizar_e_fichar(deps: DependenciasFluxo, registros, titulo, leituras, registros_leitura, nome_cache,
                       provedor, modelo, orcamentos, limite_ficha, think_sintese, think_ficha,
                       temperatura, *, legado=False, somente_cache_sinteses=False, retomar=1,
                       ctx_doc=None, limite_contexto=None, interno=None):
    def pedido_final(material):
        if interno is None:
            return pedido_ficha(titulo, material)
        return pedido_movimento(titulo, material)

    esquema = ESQUEMA_SEQUENCIAL if interno is not None else ESQUEMA_FICHA
    unidades = [
        unidade(f"[Parte {n}]", {n},
                texto if legado else registros_leitura[n-1]["resultado"]["objeto"],
                "leitura_markdown_validada" if legado else "leitura_json", {n})
        for n, texto in enumerate(leituras, 1)
    ]
    pedido_direto = pedido_final(serializar(unidades))
    escolhida = escolher_consolidacao(
        "auto", provedor, modelo, pedido_direto, limite_ficha,
        limite_contexto=limite_contexto,
        esquema=esquema, canonicas=legado or len(registros_leitura) == len(leituras),
    )
    rodada = 1
    def ficha_cabe(itens):
        pedido = pedido_final(serializar(itens))
        return escolher_consolidacao("auto", provedor, modelo, pedido, limite_ficha,
                                    esquema=esquema, limite_contexto=limite_contexto) == "direta"

    while (escolhida == "hierarquica" and not ficha_cabe(unidades)
           and rodada <= deps.max_rodadas_sintese):
        limite = orcamentos[min(rodada, len(orcamentos)) - 1]
        plano = []
        i = 0
        while i < len(unidades):
            melhor = i + 1
            for fim in range(i + 2, len(unidades) + 1):
                candidato = unidades[i:fim]
                pedido = pedido_condensacao(titulo, candidato, serializar(candidato))
                if (escolher_consolidacao("auto", provedor, modelo, pedido, limite,
                        limite_contexto=limite_contexto, esquema=ESQUEMA_CONDENSACAO) != "direta"
                        or not capacidade_saida_grupo(candidato, provedor, modelo, limite)):
                    break
                melhor = fim
            plano.append(unidades[i:melhor])
            i = melhor
        if len(plano) >= len(unidades):
            raise FalhaGeracao(f"Condensação R{rodada}: nenhuma redução viável com o orçamento de saída")
        novas = []
        for grupo in plano:
            if len(grupo) == 1:
                novas.extend(grupo)
                continue
            numero = len(novas) + 1
            partes = {n for item in grupo for n in item["partes_fornecidas"]}
            rotulo = f"[Condensação R{rodada}G{numero} - {deps.formatar_partes_cobertas(sorted(partes))}]"
            etapa = f"condensacao_r{rodada}_g{numero}"
            if legado:
                pares = [(item["rotulo"], item["conteudo"]) for item in grupo]
                texto = deps.consolidar_unidades(
                    titulo, pares, rodada, numero, modelo, nome_cache, provedor,
                    orcamentos, retomar, somente_cache_sinteses=somente_cache_sinteses,
                    think=think_sintese, limite_contexto=limite_contexto, ctx_doc=ctx_doc,
                )
                atribuiveis = {int(n) for n in MARKER.findall(texto)} & partes
                novas.append(unidade(rotulo, partes, texto, "condensacao_markdown", atribuiveis))
                continue
            prompt = pedido_condensacao(titulo, grupo, serializar(grupo))
            atribuiveis = {n for item in grupo for n in item["partes_atribuiveis"]}
            registro = etapa_json(
                deps, registros, "condensacao", etapa, prompt, provedor, modelo,
                limite, 16384, 0.2, think_sintese, partes,
                entradas=[digest(serializar(item)) for item in grupo], atribuiveis=atribuiveis,
                exclusivo=somente_cache_sinteses or rodada < retomar,
                validar_extra=lambda obj, grupo=grupo: validar_condensacao_partes(grupo, obj),
                ctx_doc=ctx_doc,
            )
            obj = registro["resultado"]["objeto"]
            referencias = {n for campo in CAMPOS_CONDENSACAO
                           for item in obj[campo] for n in item["partes_referidas"]}
            novas.append(unidade(rotulo, partes, obj, "condensacao_json", referencias))
        if len(novas) >= len(unidades) or len(serializar(novas).encode("utf-8")) >= len(serializar(unidades).encode("utf-8")):
            raise FalhaGeracao(f"Condensação R{rodada}: volume não reduzido")
        unidades = novas
        rodada += 1
    if escolhida == "hierarquica" and not ficha_cabe(unidades):
        raise FalhaGeracao("Limite de rodadas de condensação atingido")

    material = unidades
    disponiveis = {n for item in unidades for n in item["partes_atribuiveis"]}
    prompt = pedido_direto if escolhida == "direta" else pedido_final(serializar(material))
    registro = etapa_json(
        deps, registros, "sequencial" if interno is not None else "ficha", "ficha_final", prompt, provedor, modelo,
        limite_ficha, 16384, temperatura, think_ficha, set(range(1, len(leituras) + 1)),
        entradas=[digest(serializar(material))], atribuiveis=disponiveis,
        estrategia_consolidacao="direta" if escolhida == "direta" else "condensacao",
        ctx_doc=ctx_doc,
    )
    resultado = registro["resultado"]
    if interno is None:
        return (*render_ficha(resultado["objeto"]), resultado["data"], escolhida)

    from sintese_imanente import tarefas
    pendentes = tarefas(interno)
    analises = []
    lote = 0
    while pendentes:
        lote += 1
        grupo = pendentes[:6]
        while grupo:
            pedido = pedido_interno(titulo, grupo)
            teto = min(limite_ficha, 4000)
            if escolher_consolidacao("auto", provedor, modelo, pedido, teto,
                                     limite_contexto=limite_contexto, esquema=ESQUEMA_INTERNO) == "direta":
                break
            grupo.pop()
        if not grupo:
            raise FalhaGeracao("Contexto insuficiente para analisar os excertos internos.")

        def conferir(obj, total=len(grupo)):
            if len(obj["observacoes"]) != total:
                raise ValueError("Faltam observações sobre as passagens selecionadas.")

        partes = {t["parte"] for _, ts in grupo for t in ts}
        etapa = etapa_json(deps, registros, "interno", f"interno_{lote}", pedido, provedor, modelo,
                           teto, 16384, temperatura, think_ficha, partes,
                           entradas=[digest(serializar(grupo))], validar_extra=conferir, ctx_doc=ctx_doc)
        for (tipo, ts), obs in zip(grupo, etapa["resultado"]["objeto"]["observacoes"], strict=True):
            analises.append((tipo, ts, obs["texto"].strip()))
        pendentes = pendentes[len(grupo):]
    return (*render_imanente(resultado["objeto"], analises, registros_leitura), resultado["data"], escolhida)
