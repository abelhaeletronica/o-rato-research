"""Edição das passagens e publicação de fichas, sem chamar modelos."""
from datetime import datetime
from uuid import uuid4
import hashlib
from difflib import get_close_matches
from functools import lru_cache
import re
from html import escape
from pathlib import Path
from urllib.parse import quote

from config_rato import ficheiro_regular, pertence_ao_corpus
from documentos_rato import extrair_frontmatter
from segmentacao_arrumar import expandir_contexto
from estrutura_documental import assinatura_valida, consultar


def campo(valor):
    if isinstance(valor, list):
        return ", ".join(filter(None, map(campo, valor)))
    return " ".join(valor.split()) if isinstance(valor, str) else ""


def natureza(r):
    tipo = r.get("natureza_documental") or r.get("natureza")
    return {"markdown_fonte": "Original", "leitura": "Leitura bruta",
            "ficha": "Ficha final"}.get(tipo, tipo or "Natureza não informada")


def original_verificado(r):
    ev = r.get("evidencia", {})
    return (ev.get("estado") == "verificado"
            and Path(ev.get("caminho") or "").parent == Path("textos-limpos"))


def estado_passagem(r):
    ev = r.get("evidencia", {})
    if ev.get("estado") == "memória":
        return "Memória do percurso"
    if ev.get("estado") != "verificado":
        return "Pista sem verificação"
    if original_verificado(r):
        return "Original verificado"
    pasta = Path(ev.get("caminho") or "").parent
    if pasta == Path("fichas/leituras-brutas"):
        return "Leitura generativa verificada no derivado"
    if pasta == Path("fichas/fichas-finais"):
        return "Ficha generativa verificada no derivado"
    return "Ficheiro verificado sem original confirmado"


def rotulo_passagem(r):
    estado = estado_passagem(r)
    categoria = natureza(r)
    if categoria == "Natureza não informada" or (categoria == "Original" and original_verificado(r)):
        return estado
    if original_verificado(r):
        return f"{estado} via {categoria.lower()}"
    return estado if r.get("evidencia", {}).get("estado") == "verificado" else f"{categoria} · {estado}"


def metadados_livro(texto):
    meta, corpo = extrair_frontmatter(texto)
    # Alguns livros antigos têm YAML inválido. Dados isolados servem apenas
    # como pistas de catálogo e não alteram o corpo usado na verificação P6.
    if not meta and texto.startswith("---\n"):
        cab, fim, resto = texto[4:12000].partition("\n---\n")
        if fim:
            for k in ("author", "autor", "title", "titulo", "year", "ano"):
                valores = re.findall(rf"(?m)^{k}: +([^\n]+)$", cab)
                if len(valores) == 1:
                    meta[k] = valores[0].strip(" '\"")
            meta["cabecalho_incompleto"] = True
            corpo = texto[len(cab)+len(fim)+4:]
    return meta, corpo


def artigos(corpo):
    """Cabeçalho de artigo seguido de assinatura e resumo, sem inferir pelo nome do livro."""
    padrao = r"(?m)^(#{1,4}) +([^\n]+)\n\s*(?:#{1,4} +)?([^\n]{3,160})\n"
    for m in re.finditer(padrao, corpo):
        titulo, autor = campo(m[2]), campo(m[3])
        if not assinatura_valida(autor) or titulo.lower() in ("organizadores", "referências bibliográficas"):
            continue
        if re.match(r"(?is)^[^#]{0,1200}#{1,4} +(?:resumo|abstract)\s", corpo[m.end():m.end()+1300]):
            yield m.start(), titulo, autor


def capitulo_assinado(corpo, inicio, fim):
    """Assinatura explícita após cabeçalho de capítulo, prólogo ou epílogo."""
    padrao = (r"(?im)^## +(?:epilogue|epílogo|prologue|prólogo|preface|prefácio|"
              r"(?:capítulo|chapter) +[0-9ivxlcdm]+)(?:[.: —-]+[^\n]*)?\n+"
              r"(?:### +([^\n]+)\n+)?([^\n#]{3,100})\n")
    for m in reversed(list(re.finditer(padrao, corpo[:inicio]))):
        if re.search(r"(?m)^#{1,3} ", corpo[m.end():fim]):
            return None
        autor = campo(m[2])
        if assinatura_valida(autor) and not re.search(r"(?i)^(?:edited by|organizado por)", autor):
            return campo(m[1] or m[0].splitlines()[0].lstrip("# ")), autor
    return None


def localizar_artigo(corpo, inicio, fim):
    if inicio < 0:
        return None
    for pos, titulo, nome in reversed(list(artigos(corpo[:fim+1500]))):
        if pos > inicio:
            continue
        limite = re.search(r"(?im)^#{1,4} +(?:referências(?: bibliográficas)?|bibliografia|references)\s*$",
                           corpo[inicio:fim])
        anterior = re.search(r"(?im)^#{1,4} +(?:referências(?: bibliográficas)?|bibliografia|references)\s*$",
                             corpo[pos:inicio])
        if anterior or limite or corpo[pos:inicio].lower().count("## resumo") > 1:
            return None
        return titulo, nome
    return None


def artigo_da_leitura(corpo, leitura, inicio, fim):
    # A leitura pode mencionar várias obras. Exige o título literal e único
    # da contribuição dentro da parte selecionada, nunca só o apelido.
    blocos = list(re.finditer(r"(?m)^## Parte \d+\s*$", leitura[:inicio]))
    if not blocos or re.search(r"(?m)^## Parte \d+", leitura[inicio:fim]):
        return None
    parte = leitura[blocos[-1].start():].split("\n## Parte ", 1)[0]
    encontrados = [(t, a) for _, t, a in artigos(corpo)
                   if len(t) >= 20 and t.casefold() in parte.casefold()]
    return encontrados[0] if len(encontrados) == 1 else None


def por_autor(r):
    return r.get("autor_capitulo") or r.get("autor_ficha") or "Autoria não confirmada"


def localizar_pista(texto, pista):
    """Só estende uma pista se houver uma ocorrência inequívoca, mesmo com espaços normalizados."""
    trecho = campo(pista)
    if not trecho:
        return 0, 0
    normalizado = re.sub(r"\s+", " ", texto)
    a = normalizado.find(trecho)
    if a < 0 or normalizado.find(trecho, a+1) >= 0:
        return 0, 0
    b = a + len(trecho)
    for m in re.finditer(r"\s{2,}", texto):
        if m.start() >= b:
            break
        if m.start() < a:
            a += len(m[0])-1
        b += len(m[0])-1
    return (a, b) if campo(texto[a:b]) == trecho else (0, 0)


def contextualizar(r, texto, corpo, a, b):
    """Expande só para leitura. O intervalo pontuado permanece imutável."""
    base = texto.rfind(corpo)
    if base < 0 or not base <= a < b <= len(texto):
        return
    janela = r.get("multivetores", {}).get("janela") or r.get("evidencia", {})
    if janela.get("estado") == "verificado" or r.get("multivetores"):
        if janela.get("texto") is not None and janela["texto"] != texto[a:b]:
            raise ValueError("A passagem não corresponde ao intervalo na fonte.")
    ctx = expandir_contexto(texto, a, b, limites=(base, len(texto)),
                            paragrafos=r.get("categoria_embedding") == "documental")
    if (ctx["inicio"], ctx["fim"]) != (a, b) or texto[a:b] != texto_recuperado(r):
        r["contexto"] = ctx


def texto_recuperado(r):
    if r.get("multivetores"):
        return r["multivetores"]["janela"]["texto"]
    ev = r.get("evidencia", {})
    return ev.get("texto", "") if ev.get("estado") == "verificado" else r.get("texto", "")


def texto_exibido(r):
    return r["contexto"]["texto"] if r.get("contexto") else texto_recuperado(r)


def trecho_para_modelo(r, limite):
    """Não deixar que o prefixo ampliado ocupe o espaço da evidência."""
    texto = texto_exibido(r)
    if r.get("original_integral") or len(texto) <= limite:
        return texto
    if not (ctx := r.get("contexto")):
        return excerto(texto, limite)
    janela = r.get("multivetores", {}).get("janela") or r["evidencia"]
    a = janela["inicio"] - ctx["inicio"]
    nucleo = texto_recuperado(r) or texto[a:janela["fim"] - ctx["inicio"]]
    if len(nucleo) <= limite:
        # Só acrescentar frases inteiras se couberem junto com toda a evidência.
        trecho = excerto(texto, limite)
        return trecho if trecho.startswith(texto[:a] + nucleo) else nucleo
    if a > limite // 3:
        return excerto(nucleo, limite)
    trecho = excerto(texto, limite)
    if not trecho.startswith(texto[:a] + nucleo[:1]):
        return excerto(nucleo, limite)
    return trecho


def excerto(texto, limite):
    if len(texto) <= limite:
        return texto
    cortes = list(re.finditer(r'[.!?…][”"’»)]*(?=\s)|\n\s*\n', texto[:limite]))
    if cortes:
        return texto[:cortes[-1].end()].rstrip()
    palavras = list(re.finditer(r"\s+", texto[:limite]))
    return (texto[:palavras[-1].start()].rstrip() if palavras else "") + " […]"


def carregar_fonte(raiz, rel):
    dados = (raiz / rel).read_bytes()
    texto = dados.decode("utf-8")
    return texto, hashlib.sha256(dados).hexdigest(), *metadados_livro(texto)


def para_leitura(itens, raiz):
    # Cache limitado à apresentação. A geração relê e revalida cada fonte.
    carregar = lru_cache(maxsize=8)(carregar_fonte)
    saida = []
    for item in itens:
        r = dict(item)
        try:
            identificar(r, raiz, carregar=carregar)
        except (OSError, ValueError):
            r["autor_ficha"] = "Fonte indisponível ou alterada"
        saida.append(r)
    return saida


def identificar(r, raiz, autor="", carregar=carregar_fonte):
    """Usa metadados explícitos. Uma derivação só herda dados de fonte conferida."""
    ev = r.get("evidencia", {})
    for k in ("autor_ficha", "titulo_ficha", "ano_ficha", "capitulo_ficha", "autor_capitulo",
              "fonte_bibliografica", "hash_bibliografico", "contexto", "autoria_incerta", "estrutura"):
        r.pop(k, None)
    verificado = ev.get("estado") == "verificado"
    rel = ev.get("caminho") if verificado else r.get("caminho_leitura") or r.get("caminho")
    if not rel or not pertence_ao_corpus(rel) or not ficheiro_regular(raiz, rel):
        return
    texto, digest, meta, corpo = carregar(raiz, rel)
    if verificado and digest != ev.get("fonte_sha256"):
        raise ValueError("A fonte mudou durante a preparação da ficha.")
    janela = r.get("multivetores", {}).get("janela") or ev
    inicio_ev, fim_ev = janela.get("inicio", 0), janela.get("fim", 0)
    artigo = None
    if not verificado:
        inicio_ev, fim_ev = localizar_pista(texto, r.get("texto"))
    if fim_ev > inicio_ev:
        contextualizar(r, texto, corpo, inicio_ev, fim_ev)
    if Path(rel).parts[0] == "fichas":
        autor = ""
        nome = meta.get("arquivo-original")
        if not isinstance(nome, str) or Path(nome).name != nome or not nome.endswith(".md"):
            return
        fonte = Path("textos-limpos") / nome
        if not pertence_ao_corpus(fonte) or not ficheiro_regular(raiz, fonte):
            return
        _, digest, livro, conteudo = carregar(raiz, str(fonte))
        if meta.get("fonte-sha256") and digest != meta["fonte-sha256"]:
            return
        sem_hash = not meta.get("fonte-sha256")
        meta, corpo = livro, conteudo
        if fim_ev > inicio_ev:
            artigo = artigo_da_leitura(corpo, texto, inicio_ev, fim_ev)
        if artigo:
            artigo = (artigo[0], artigo[1] + " (vínculo a confirmar)")
        if sem_hash:
            r["autoria_incerta"] = True
        else:
            r["fonte_bibliografica"] = str(fonte)
            r["hash_bibliografico"] = digest
    elif original_verificado(r) and fim_ev > inicio_ev:
        base = texto.rfind(corpo)
        secao = consultar(raiz, ev.get("doc_uid"), digest, inicio_ev, fim_ev)
        if secao:
            r["estrutura"] = secao
        else:
            artigo = (capitulo_assinado(corpo, inicio_ev-base, fim_ev-base)
                      or localizar_artigo(corpo, inicio_ev-base, fim_ev-base))

    arquivo = meta.get("metadados-arquivo")
    arquivo = arquivo if isinstance(arquivo, dict) else {}
    titulo = campo(meta.get("title") or meta.get("titulo") or r.get("titulo"))
    nome = campo(autor or meta.get("author") or meta.get("autor") or arquivo.get("autor"))
    inicio = corpo[:2500]
    ficha = re.search(r"(?im)^t[íi]tulo[ :]+(.+?)\s+[-—–]?\s*autor[ :]+(.+?)(?=\s+(?:capa|paginação|edição|isbn)\b|$)", inicio)
    if titulo.casefold() in {"ficha técnica", "ficha tecnica", "sumário", "índice", ""}:
        if ficha:
            titulo = campo(ficha[1])
            nome = nome or campo(ficha[2])
        elif campo(arquivo.get("titulo")):
            titulo = campo(arquivo["titulo"]) + " (título a confirmar)"
    editor = campo(meta.get("editor") or meta.get("organizador"))
    assinatura = re.search(r"(?im)^(?:edited by|organizaç[ãa]o de|organizado por) +([^\n]{2,100})$", inicio)
    if not editor and assinatura:
        editor = campo(assinatura[1])
    candidato = campo(arquivo.get("autor-candidato"))
    if not nome and candidato:
        linhas = [l.strip("# ") for l in inicio.splitlines() if l.strip()]
        for n, linha in enumerate(linhas):
            if (assinatura_valida(linha) and linha.casefold().endswith(" " + candidato.casefold())
                    and titulo.casefold() in [l.casefold() for l in linhas[max(0, n-2):n]]):
                nome = linha.title() if linha.isupper() else linha
                break
    if not nome and " e " in candidato:
        # Só amplia sobrenomes se cada assinatura estiver presente em cabeçalho único.
        assinaturas = [campo(m) for m in re.findall(r"(?m)^#{1,4} +(.+)$", corpo)
                       if assinatura_valida(m)]
        pessoas = [{a for a in assinaturas if a.casefold().endswith(" " + parte.casefold())}
                   for parte in candidato.split(" e ")]
        if all(len(p) == 1 for p in pessoas):
            candidato = " e ".join(next(iter(p)) for p in pessoas)
    if meta.get("cabecalho_incompleto"):
        r["autoria_incerta"] = True
    if artigo:
        r["titulo_ficha"] = artigo[0]
        r["autor_ficha"] = artigo[1]
        r["autoria_incerta"] = not original_verificado(r)
        return
    if re.search(r"(?im)^## Organizador(?:es)?\s*$", inicio) or any(artigos(corpo[:12000])):
        candidato = nome = ""
        r["autoria_incerta"] = True
    r["titulo_ficha"] = titulo
    r["autor_ficha"] = nome or (editor + " (org.)" if editor else
                                candidato + " (autoria a confirmar)" if candidato else "")
    if r.get("autoria_incerta") and (nome or editor):
        r["autor_ficha"] += " (autoria a confirmar)"
    if not nome:
        r["autoria_incerta"] = True
    ano = str(meta.get("year") or meta.get("ano") or "")
    if re.fullmatch(r"\d{4}", ano):
        r["ano_ficha"] = ano
    if secao := r.get("estrutura"):
        if secao["tipo"] == "misto":
            r["autor_ficha"] = "Passagem entre seções"
            r["autoria_incerta"] = True
        elif secao["tipo"] not in ("parte", "paratexto"):
            r["capitulo_ficha"] = secao["titulo"]
            r["autor_capitulo"] = secao["autor"]
            r["autoria_incerta"] = not bool(secao["autor"])
        return
    capitulo = campo(meta.get("capitulo") or meta.get("chapter"))
    if capitulo:
        r["capitulo_ficha"] = capitulo
        r["autor_capitulo"] = campo(meta.get("autor-capitulo") or meta.get("chapter-author"))


def referencia(r):
    titulo = r.get("titulo_ficha") or r.get("titulo") or "Sem título"
    if r.get("ano_ficha"):
        titulo += " (" + r["ano_ficha"] + ")"
    if r.get("capitulo_ficha"):
        titulo += " · " + r["capitulo_ficha"]
        if not r.get("autor_capitulo"):
            titulo += " · Autoria do capítulo não confirmada"
    return titulo


def classificacao(r):
    metodo = r.get("metodo_pesquisa")
    nomes = {"palavras": "Lexical", "conceitual": "Semântica",
             "hibrida": "Híbrida", "multivetores": "Multivetores"}
    pos = r.get("posicao_metodo")
    prefixo = nomes.get(metodo, "") + (f" #{pos}" if pos else "")
    if metodo == "hibrida" and "score_hibrido" in r:
        return f"{prefixo} · RRF {r['score_hibrido']:.6f}"
    if metodo == "multivetores" and r.get("multivetores"):
        return f"{prefixo} · MaxSim {r['multivetores']['score']:.4f}"
    canais = []
    for canal, rank in r.get("ranking_origem", {}).items():
        rotulo = {"palavras": "Lexical", "conceitual_leituras": "Semântica (leituras)",
                  "conceitual_originais": "Semântica (originais)", "conceitual": "Semântica"}.get(canal, canal)
        valor = rank.get("valor")
        local = "" if pos == rank["posicao"] and metodo else f"{rotulo} #{rank['posicao']} · "
        if pos and local:
            local = f"canal {rotulo.lower()} #{rank['posicao']} · "
        canais.append(local + rank["metrica"] + (f" {valor:.4f}" if isinstance(valor, (int, float)) else ""))
    return " · ".join(filter(None, [prefixo, *canais]))


def chave(r):
    ev = r.get("evidencia", {})
    if ev.get("estado") == "verificado":
        origem = r.get("multivetores", {}).get("janela") or ev
        return ("fonte", origem["caminho"], origem["inicio"], origem["fim"], origem["texto"])
    caminho = r.get("caminho_leitura") or r.get("caminho")
    if not caminho or not r.get("texto"):
        return ("sem identidade", id(r))
    return ("pista", caminho, r["texto"])


def consolidar(itens, universo):
    grupos = {}
    for r in itens:
        atual = grupos.setdefault(chave(r), dict(r, posicoes_busca=[], metodos_pesquisa=[], classificacoes=[]))
        if r.get("posicao_busca"):
            atual["posicoes_busca"].append(r["posicao_busca"])
        metodo = r.get("metodo_pesquisa") or r.get("modo_busca")
        if metodo and metodo not in atual["metodos_pesquisa"]:
            atual["metodos_pesquisa"].append(metodo)
    for r in universo:
        atual = grupos.get(chave(r))
        if atual is not None:
            linha = classificacao(r)
            if linha and linha not in atual["classificacoes"]:
                atual["classificacoes"].append(linha)
    return list(grupos.values())


CITACAO = re.compile(r"\[(?:trecho\s+)?(\d{1,3})\](?:\(#trecho-\d+\))?(?!\()", re.I)


def referencias_internas(texto, resultados):
    def link(m):
        n = int(m[1])
        if not 1 <= n <= len(resultados):
            return "(referência não confirmada)"
        if not original_verificado(resultados[n-1]):
            return f"(referência indevida ao trecho {n}, sem original verificado)"
        return f"[{n}](#trecho-{n})"
    return CITACAO.sub(link, texto.strip())


def uso_documental(resultados, *respostas):
    citados, ausentes, excluidos = [], [], []
    analise = "\n\n".join(respostas)
    ids = {int(m[1]) for m in CITACAO.finditer(analise)}
    alertas = []
    for n, r in enumerate(resultados, 1):
        link = f"[{n}](#trecho-{n})"
        if not original_verificado(r):
            excluidos.append(link + " · " + estado_passagem(r))
            if n in ids:
                alertas.append(f"Trecho {n} citado sem original verificado.")
        elif n in ids:
            citados.append(link)
        else:
            ausentes.append(link)
    if ids - set(range(1, len(resultados)+1)):
        alertas.append("Há referências sem correspondência na seleção.")
    apelidos = {por_autor(r).split()[-1] for r in resultados if original_verificado(r)
                and not r.get("autoria_incerta") and por_autor(r) != "Autoria não confirmada"}
    for paragrafo in analise.split("\n\n"):
        for palavra in re.findall(r"\b[A-ZÀ-Þ][a-zà-ÿ-]{3,}\b", paragrafo):
            if palavra not in apelidos:
                proximos = get_close_matches(palavra, apelidos, n=1, cutoff=.88)
                if proximos:
                    alertas.append(f"Conferir a grafia de {palavra} (possível referência a {proximos[0]}).")
        if (len(paragrafo) > 120 and not CITACAO.search(paragrafo)
                and not paragrafo.lstrip().startswith("- ")):
            alertas.append("Há parágrafos de análise sem referência explícita.")
        fontes = [texto_exibido(resultados[n-1]) for n in
                  (int(m[1]) for m in CITACAO.finditer(paragrafo))
                  if 1 <= n <= len(resultados) and original_verificado(resultados[n-1])]
        for frase in re.findall(r'["“«]([^"”»\n]{3,})["”»]', paragrafo):
            if not any(campo(frase) in campo(fonte) for fonte in fontes):
                alertas.append("Verificar expressão sem correspondência literal nas fontes citadas: "
                               + escape(frase, quote=False))
    blocos = ["## Uso das passagens"]
    if citados:
        blocos.append("Originais citados na análise · " + ", ".join(citados))
    if ausentes:
        blocos.append("Originais sem referência explícita na análise · " + ", ".join(ausentes))
    if excluidos:
        blocos.append("Fora da argumentação por falta de original verificado\n\n- " + "\n- ".join(excluidos))
    if alertas:
        blocos.append("**Revisão necessária**\n\n- " + "\n- ".join(dict.fromkeys(alertas)))
    return "\n\n".join(blocos)


def resultados_ficha(resultados):
    blocos = []
    for i, r in enumerate(resultados, 1):
        ev = r.get("evidencia", {})
        ok = ev.get("estado") == "verificado"
        texto = texto_exibido(r)
        nome = por_autor(r)
        status = rotulo_passagem(r)
        linhas = [f'<a id="trecho-{i}"></a>', f"### [{i}] {escape(nome, quote=False)}",
                  f"*{escape(referencia(r), quote=False)}*", f"**{status}**"]
        linhas.extend(r.get("classificacoes") or [classificacao(r)])
        if texto:
            linhas.append("> " + escape(texto, quote=False).replace("\n", "\n> "))
        rel = ev.get("caminho") if ok else r.get("caminho_leitura") or r.get("caminho")
        for destino, rotulo in [(rel, "Consultar passagem"), (r.get("fonte_bibliografica"), "Obra de origem")]:
            if destino and pertence_ao_corpus(destino) and not Path(destino).is_absolute() and ".." not in Path(destino).parts:
                linhas.append(f"[{rotulo}](../../{quote(str(destino))})")
        blocos.append("\n\n".join(filter(None, linhas)))
    return "\n\n".join(blocos)


def identificador():
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:12]


def percurso_ficha(estado, uid, posicoes, metodo):
    return dict(versao=2, busca=estado["id"], ficha=uid, total=estado["total"],
                verificados=estado["verificados"], posicoes=posicoes, consulta=estado["consulta"],
                origem=estado["origem"], integrais=estado["integrais"], metodo=estado["busca"],
                selecao=metodo or "conjunta", modalidade=estado["modalidade"],
                natureza=estado.get("natureza", "todas"), limite=estado["limite"],
                multivetores=estado.get("multivetores", False), ordem=len(estado["fichas"]) + 1)


def limpar_slug(texto: str, limite: int = 70) -> str:
    slug = texto.lower().strip()
    slug = re.sub(r"[^\w\s-]", "", slug, flags=re.UNICODE)
    slug = re.sub(r"[\s_]+", "-", slug)
    slug = re.sub(r"-+", "-", slug).strip("-")
    return slug[:limite].strip("-") or "farejada"


def nome_farejada(uid, pergunta):
    return f"farejada-{uid[:8]}-{limpar_slug(pergunta)}-{uid[-12:]}.md"


def publicar_farejada(destino, nome, texto):
    """Cria uma ficha nova sem sobrescrever uma investigação anterior."""
    if Path(nome).name != nome or not nome.startswith("farejada-") or not nome.endswith(".md"):
        raise ValueError("Nome de ficha inválido.")
    destino.mkdir(parents=True, exist_ok=True)
    caminho = destino / nome
    with caminho.open("x", encoding="utf-8") as arquivo:
        arquivo.write(texto)
    return caminho
