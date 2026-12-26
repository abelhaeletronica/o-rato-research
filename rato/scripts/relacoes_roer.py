"""Segunda leitura do Roer. Recupera exclusivamente originais, sem escrever índices."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import hashlib
import json
import re

from config_rato import EMBEDDINGS_DOCUMENTAIS_DIR_PADRAO, ficheiro_regular
from banco_rato import abrir_indice_leitura
from documentos_rato import extrair_frontmatter, renderizar_frontmatter
from fichas_farejar import identificar, por_autor, referencia, texto_exibido
from segmentacao_arrumar import expandir_contexto, metadados_contexto
from singularidades_roer import elegivel, sumprod
import math
from origem_farejar import Verificador
from prompts_roer import pedido_relacional
from estrutura_documental import localizar

IMANENTE = "## I. Leitura imanente"
RELACIONAL = "## II. Leitura relacional"
TAGS = "\n---\n\n## Tags e Conexões"
CAMPOS = ("aproximacao", "tensao", "limite", "hipotese")


def separar(ficha):
    meta, corpo = extrair_frontmatter(ficha, strip_corpo=False)
    gerado = re.split(r"(?m)^## Notas do investigador\s*$", corpo, maxsplit=1)[0].rstrip("\n")
    antes, sep, tags = gerado.rpartition(TAGS)
    if not sep or "\n---\n\n" not in antes:
        raise ValueError("Estrutura de ficha desconhecida. Preserve a ficha anterior.")
    cabecalho, imanente = antes.split("\n---\n\n", 1)
    if meta.get("leitura-relacional"):
        imanente, marco, _ = imanente.partition("\n\n" + RELACIONAL + "\n")
        if not marco or not imanente.startswith(IMANENTE + "\n\n"):
            raise ValueError("Seções da leitura anterior divergentes.")
    if meta.get("leitura-relacional") or meta.get("sintese-imanente"):
        imanente = imanente.removeprefix(IMANENTE + "\n\n")
    return meta, cabecalho, imanente.rstrip(), sep + tags


def consultas(segmentos, vetores):
    """Medoide por terço do original, conservando o vetor documental exato."""
    itens = [s for s in segmentos if elegivel(s)]
    if not itens and len(segmentos) == 1 and len(segmentos[0]["texto"].strip()) < 80:
        itens = segmentos
    n = min(3, len(itens))
    saida = []
    for i in range(n):
        grupo = itens[i*len(itens)//n:(i+1)*len(itens)//n]
        unitarios = []
        for s in grupo:
            v = vetores[s["segmento_id"]]
            norma = math.hypot(*v)
            unitarios.append([x/norma for x in v])
        centro = list(map(sum, zip(*unitarios, strict=True)))
        ordem = sorted(range(len(grupo)), key=lambda j: -sumprod(unitarios[j], centro))
        for j in ordem:
            s = grupo[j]
            if any(s["inicio_fonte"] < outro["fim_fonte"] or s["texto"] == outro["texto"]
                   for outro in saida):
                continue
            saida.append(s)
            break
    return saida


def _externo(item, fonte):
    return all(fonte[k] is None or item.get(k) != fonte[k] for k in ("obra_id", "rato_id", "doc_uid"))


def recuperar(raiz, db, caminho, corpo_sha):
    from farejar import buscar_semantica_documental_jsonl
    from arrumar_vetorial import carregar_documental, fonte_atual

    plano, vetores, texto = carregar_documental(raiz, db, caminho, corpo_sha)
    buscas = consultas(plano["segmentos"], vetores)
    _, corpo = extrair_frontmatter(texto, strip_corpo=False)
    limites = (len(texto) - len(corpo), len(texto))
    pasta = raiz / EMBEDDINGS_DOCUMENTAIS_DIR_PADRAO
    rel = caminho.resolve().relative_to(raiz)
    with closing(abrir_indice_leitura(db)) as conn:
        fonte = fonte_atual(conn, rel)
        if fonte["hash"] != corpo_sha or not ficheiro_regular(raiz, rel):
            raise ValueError("O original mudou. Atualize o índice antes da leitura relacional.")
        verificador = Verificador(conn, raiz)
        selecionados = []
        for seg in buscas:
            consulta = seg["texto"]
            vetor = vetores[seg["segmento_id"]]
            itens = buscar_semantica_documental_jsonl(
                pasta, consulta, 30, raiz=raiz, conn=conn, vetor_consulta=vetor,
                filtrar_habituais=True, excluir_fonte=fonte)
            for item in itens:
                if not _externo(item, fonte) or any(not _externo(item, s) for s in selecionados):
                    continue
                ev = verificador.verificar(item)
                if ev["estado"] != "verificado" or ev["caminho"] == str(rel):
                    continue
                item.update(evidencia=ev, consulta=consulta, origem_interna=dict(
                    segmento=seg["segmento_id"], inicio=seg["inicio_fonte"], fim=seg["fim_fonte"],
                    linha=texto.count("\n", 0, seg["inicio_fonte"])+1, trecho_sha256=seg["texto_sha256"],
                    doc_uid=plano["doc_uid"], fonte_sha256=plano["fonte_sha256"]))
                secao = localizar(conn, plano["doc_uid"], plano["fonte_sha256"],
                                  seg["inicio_fonte"], seg["fim_fonte"])
                if secao:
                    item["origem_interna"]["estrutura"] = secao
                ctx = expandir_contexto(texto, seg["inicio_fonte"], seg["fim_fonte"],
                                        limites=limites, paragrafos=True)
                item["origem_interna"]["contexto"] = metadados_contexto(ctx)
                item["consulta_contextual"] = ctx["texto"]
                identificar(item, raiz)
                selecionados.append(item)
                if len(selecionados) >= 3 or len(buscas) > 1:
                    break
        return selecionados


def pedido(titulo, itens):
    dados = [dict(id=i, original_em_estudo=r.get("consulta_contextual", r["consulta"]),
                  secao_em_estudo=r.get("origem_interna", {}).get("estrutura"),
                  autoria=por_autor(r), obra=referencia(r), original=texto_exibido(r))
             for i, r in enumerate(itens, 1)]
    return pedido_relacional(titulo, dados)


def validar(texto, total):
    try:
        dados = json.loads(texto.strip().removeprefix("```json").removesuffix("```").strip())
    except json.JSONDecodeError as erro:
        raise ValueError(f"O modelo devolveu JSON inválido na leitura relacional "
                         f"(linha {erro.lineno}, coluna {erro.colno}). A ficha foi preservada.") from erro

    def frase(v):
        return isinstance(v, str) and v.strip() and len(v.splitlines()) == 1 and not v.lstrip().startswith("#")

    if not isinstance(dados, dict) or not isinstance(dados.get("relacoes"), list):
        raise ValueError("Resposta relacional sem relações.")
    relacoes, perguntas = dados["relacoes"], dados.get("perguntas")
    if len(relacoes) != total or any(
            not isinstance(r, dict) or type(r.get("id")) is not int or r["id"] != i
            or not all(frase(r.get(k)) for k in CAMPOS) for i, r in enumerate(relacoes, 1)):
        raise ValueError("Relações incompletas ou referências divergentes.")
    if not isinstance(perguntas, list) or not 1 <= len(perguntas) <= 2 or not all(map(frase, perguntas)):
        raise ValueError("Perguntas relacionais inválidas.")
    return relacoes, perguntas


def compor(ficha, raiz, db, caminho, provedor, modelo, gerar):
    from arrumar_vetorial import fonte_atual

    meta, cabecalho, imanente, tags = separar(ficha)
    sha = hashlib.sha256(caminho.read_bytes()).hexdigest()
    corpo_sha = hashlib.sha256(extrair_frontmatter(caminho.read_text(encoding="utf-8"))[1].encode()).hexdigest()
    if meta.get("fonte-conteudo-sha256") != corpo_sha:
        raise ValueError("Ficha e original não correspondem à mesma versão.")
    itens = recuperar(raiz, db, caminho, corpo_sha)
    if not itens:
        raise ValueError("Nenhuma passagem externa verificada. Leitura imanente preservada.")
    autoria = meta.get("author") or meta.get("authors")
    if isinstance(autoria, list):
        autoria = ", ".join(str(a) for a in autoria)
    titulo = f"{autoria} — {meta['titulo']}" if autoria else meta["titulo"]
    prompt = pedido(titulo, itens)
    relacoes, perguntas = validar(gerar(prompt), len(itens))
    linhas = [RELACIONAL, "", "### Ressonâncias com a biblioteca", ""]
    fontes = []
    with closing(abrir_indice_leitura(db)) as conn:
        verificador = Verificador(conn, raiz)
        central = fonte_atual(conn, caminho.resolve().relative_to(raiz))
        for r, analise in zip(itens, relacoes, strict=True):
            ev = r["evidencia"]
            atual = fonte_atual(conn, ev["caminho"])
            if (central["hash"] != corpo_sha or not _externo(atual, central) or atual["doc_uid"] != ev["doc_uid"]
                    or verificador.verificar(r) != ev):
                raise ValueError("Uma das fontes mudou durante a leitura relacional.")
            origem = r["origem_interna"]
            secao = origem.get("estrutura", {})
            credito = " · ".join(filter(None, (secao.get("autor"), secao.get("titulo"))))
            if secao.get("tipo") == "misto":
                credito = "Passagem entre seções"
            if credito:
                credito = " · " + credito
            exibido = r.get("contexto") or ev
            linhas += [f"#### [{analise['id']}] {por_autor(r)} — {referencia(r)}", "",
                       f"Original em estudo · linha {origem['linha']}{credito} · em diálogo com " +
                       f"`{ev['caminho']}` · linha {exibido['linha']}", "",
                       *["> " + linha for linha in exibido["texto"].splitlines()], ""]
            for campo, rotulo in zip(CAMPOS, ("Aproximação", "Tensão", "Limite da aproximação", "Hipótese de leitura")):
                linhas += [f"**{rotulo}** — {analise[campo]}", ""]
            fontes.append(dict(id=analise["id"], origem_interna=origem,
                               segmento=r["segmento_id"], posicao=r["rank_origem"],
                               **{k: ev[k] for k in ("doc_uid", "caminho", "fonte_sha256",
                                                     "inicio", "fim", "trecho_sha256")}))
            if r.get("contexto"):
                fontes[-1]["contexto"] = metadados_contexto(exibido)
    if hashlib.sha256(caminho.read_bytes()).hexdigest() != sha:
        raise ValueError("O original mudou durante a interpretação.")
    linhas += ["### Perguntas para novas farejadas", "", *["- " + p for p in perguntas]]
    meta["leitura-relacional"] = dict(versao=2, data=datetime.now().astimezone().isoformat(),
                                      provedor=provedor, modelo=modelo, embedding="bge-m3",
                                      pedido_sha256=hashlib.sha256(prompt.encode()).hexdigest(), fontes=fontes)
    return (f"---\n{renderizar_frontmatter(meta)}\n---\n{cabecalho}\n---\n\n{IMANENTE}\n\n"
            + imanente + "\n\n" + "\n".join(linhas) + "\n" + tags + "\n")
