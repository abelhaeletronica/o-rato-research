"""Montagem de leituras e fichas, proveniência e preservação de notas."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime

from documentos_rato import extrair_frontmatter, renderizar_frontmatter
from inferencia_rato import FalhaGeracao
from pdf_texto import sha256 as sha256_arquivo


def limpar_palavra_chave(palavra: str, *, preservar_pontuacao: bool = False) -> str:
    """Remove marcas de parte e pontuação solta de palavras-chave."""
    palavra = re.sub(r"\[Parte\s+\d+\]", "", palavra, flags=re.IGNORECASE)
    palavra = palavra.strip().strip("-*`'\". <>")
    lixo_prompt = [
        "até 8 termos",
        "até 12 termos",
        "termos específicos separados",
        "sem numeração",
        "exemplo de formato",
        "termos relevantes separados por vírgula",
    ]
    if any(lixo in palavra.lower() for lixo in lixo_prompt):
        return ""
    palavra = re.sub(r"\s+", " ", palavra)
    palavra = re.split(
        r"\n|Resumo de cada parte|Evidências|Inferências|Palavras-chave",
        palavra,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip()
    lixo_modelo = (
        "note", "nota:", "marquei", "não foi possível", "nao foi possivel",
        "parece ambígu", "parece ambigu", "quando parecer", "observação", "observacao",
    )
    if any(fragmento in palavra.lower() for fragmento in lixo_modelo):
        return ""
    if len(palavra) > 60 or len(palavra.split()) > 6:
        return ""
    if not preservar_pontuacao and re.search(r"[.!?;:]", palavra):
        return ""
    return palavra


def limpar_ficha(ficha: str) -> str:
    """Remove sobras comuns de saída conversacional do modelo."""
    ficha = re.sub(r"\(Parte\s+(\d+)\)", r"[Parte \1]", ficha)
    cortes = [
        r"\n\s*PALAVRAS-CHAVE-FINAIS\s*:",
        r"\n\s*\*\*PALAVRAS-CHAVE-FINAIS\*\*\s*:",
        r"\n\s*\*\*Resumo de cada parte:\*\*",
        r"\n\s*Resumo de cada parte:",
        r"\n\s*###\s*\[Parte\s+\d+\]",
        r"\n\s*###\s*Conclusão",
        r"\n\s*###\s*Dúvidas Abertas",
        r"\n\s*\*\*Palavras-chave:\*\*",
        r"\n\s*\*\*Evidências e Inferências para a Pesquisa\*\*",
    ]
    for padrao in cortes:
        match = re.search(padrao, ficha, flags=re.IGNORECASE)
        if match:
            ficha = ficha[: match.start()]
            break

    linhas_limpas = []
    for linha in ficha.splitlines():
        texto = linha.strip()
        if texto in {"****", "**", "---"}:
            continue
        if texto.lower().startswith(("este esboço", "essa ficha", "esta ficha")):
            continue
        linhas_limpas.append(linha)
    return "\n".join(linhas_limpas).strip()


def limpar_tag(tag: str) -> str:
    """Normaliza uma palavra-chave para tag simples de Obsidian."""
    tag = limpar_palavra_chave(tag)
    if not tag:
        return ""
    tag = tag.strip().lower()
    tag = re.sub(r"[^\w\s-]", "", tag, flags=re.UNICODE)
    tag = re.sub(r"\s+", "-", tag)
    tag = re.sub(r"-{2,}", "-", tag)
    return tag.strip("-")


def chave_palavra_chave(valor: str) -> str:
    """Cria chave sem acentos, espaços ou hífens para deduplicação semântica simples."""
    valor = unicodedata.normalize("NFKD", valor.casefold())
    valor = "".join(c for c in valor if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "", valor)


def limpar_e_deduplicar_palavras(valores: list[str], limite: int | None = None, *,
                                 preservar_pontuacao: bool = False) -> list[str]:
    resultado: list[str] = []
    vistas: set[str] = set()
    for valor in valores:
        limpo = limpar_palavra_chave(valor, preservar_pontuacao=preservar_pontuacao)
        chave = chave_palavra_chave(limpo)
        if not limpo or not chave or chave in vistas:
            continue
        vistas.add(chave)
        resultado.append(limpo)
        if limite is not None and len(resultado) >= limite:
            break
    return resultado


def limpar_e_deduplicar_tags(valores: list[str], limite: int | None = None) -> list[str]:
    resultado: list[str] = []
    vistas: set[str] = set()
    for valor in valores:
        tag = limpar_tag(valor)
        chave = chave_palavra_chave(tag)
        if not tag or not chave or chave in vistas:
            continue
        vistas.add(chave)
        resultado.append(tag)
        if limite is not None and len(resultado) >= limite:
            break
    return resultado


# ─────────────────────────────────────────────
# MARKDOWN
# ─────────────────────────────────────────────

def _cabecalho(doc, tags_final, palavras_chave_limpas, n_chunks, chunk_words, data, *, leitura):
    # A ordem histórica dos campos difere entre leitura bruta e ficha.
    local = doc.get("provedor_leitura", "ollama") == "ollama"
    ollama = {"modelo-ollama": doc.get("modelo", "qwen3:8b") if local else ""}
    consolidacao = {
        "provedor-ficha": doc.get("provedor_ficha", "ollama"),
        "modelo-ficha": doc.get("modelo_consolidacao", doc.get("modelo", "qwen3:8b")),
    }
    modelos = ollama | consolidacao if leitura else consolidacao | ollama
    frontmatter = {
        "titulo":           doc["titulo"],
        "arquivo-original": doc["caminho"].name,
        "fonte-caminho":     str(doc["caminho"].resolve()),
        "fonte-sha256": sha256_arquivo(doc["caminho"]),
        "fonte-conteudo-sha256": doc["corpo_sha256"],
        **({"tipo": "leitura-bruta"} if leitura else {}),
        "tags":             tags_final,
        "palavras-chave":   palavras_chave_limpas,
        "tamanho-palavras": doc["tamanho"],
        "chunks-processados": n_chunks,
        "palavras-por-chunk": chunk_words,
        "data-indexacao":   data,
        "provedor-leitura": doc.get("provedor_leitura", "ollama"),
        "modelo-leitura":   doc.get("modelo", "qwen3:8b"),
        **modelos,
        "modelo-consolidacao": doc.get("modelo_consolidacao", doc.get("modelo", "qwen3:8b")),
    }
    if doc.get("formato_geracao"):
        frontmatter["formato-geracao"] = doc["formato_geracao"]
    if leitura:
        from identidade_documental.frontmatter import doc_uid_do_meta
        fonte_doc, _ = doc_uid_do_meta(doc.get("meta") or {})
        fonte_doc = fonte_doc or doc.get("doc_uid")
        if fonte_doc:
            frontmatter["fonte-doc"] = fonte_doc
        if doc.get("segmentacao"):
            frontmatter["segmentacao"] = dict(doc["segmentacao"])
        frontmatter["papel"] = "leitura"
    else:
        if doc.get("comparacao_origem"):
            frontmatter["comparacao-origem"] = doc["comparacao_origem"]
        if doc.get("sintese_interna"):
            frontmatter["sintese-imanente"] = doc["sintese_interna"]
        if doc.get("estrategia_consolidacao"):
            frontmatter["estrategia-consolidacao"] = doc["estrategia_consolidacao"]
        frontmatter["papel"] = "ficha"
    for campo in _CAMPOS_PROVENIENCIA:
        if doc.get(campo) is not None:
            frontmatter[campo] = doc[campo]
    for campo in ("author", "authors", "year", "doi", "url", "journal", "tipo", "instituicao"):
        if campo in doc["meta"] and not (leitura and campo == "tipo"):
            frontmatter[campo] = doc["meta"][campo]
    return renderizar_frontmatter(frontmatter) + "\n"


def gerar_leitura_bruta_markdown(doc: dict, leituras: list[str],
                                  palavras_chave: list[str], n_chunks: int,
                                  chunk_words: list[int]) -> str:
    """Gera o Markdown da leitura bruta, separada da ficha interpretativa."""
    palavras_chave_limpas = limpar_e_deduplicar_palavras(palavras_chave, 16)
    tags_final = limpar_e_deduplicar_tags(doc["tags"] + palavras_chave_limpas, 16)
    data = doc.get("data_publicacao") or datetime.now().strftime("%Y-%m-%d")
    yaml_str = _cabecalho(doc, tags_final, palavras_chave_limpas, n_chunks, chunk_words, data,
                          leitura=True)
    partes = "\n\n---\n\n".join(
        [f"## Parte {i+1}\n\n{leitura.strip()}" for i, leitura in enumerate(leituras)]
    )

    return f"""---
{yaml_str}---

# Leitura bruta · {doc["titulo"]}

> Extração fiel gerada automaticamente por pipeline {doc.get("provedor_leitura", "ollama")} · {data}
> Arquivo original: `{doc["caminho"].name}` · {doc["tamanho"]} palavras · {n_chunks} chunk(s)

---

{partes}
"""


def gerar_ficha_markdown(doc: dict, ficha: str, palavras_chave: list[str],
                          n_chunks: int, chunk_words: list[int]) -> str:
    """Gera o conteúdo Markdown da ficha da biblioteca."""
    palavras_chave_limpas = limpar_e_deduplicar_palavras(
        palavras_chave, preservar_pontuacao=doc.get("formato_geracao") == "json_schema",
    )
    tags_final = limpar_e_deduplicar_tags(doc["tags"])

    data = doc.get("data_publicacao") or datetime.now().strftime("%Y-%m-%d")
    yaml_str = _cabecalho(doc, tags_final, palavras_chave_limpas, n_chunks, chunk_words, data,
                          leitura=False)
    alvos = limpar_e_deduplicar_tags(tags_final + palavras_chave_limpas, 6)
    links_str = " ".join(f"[[{t}]]" for t in alvos)

    return f"""---
{yaml_str}---

# {doc["titulo"]}

> Ficha gerada automaticamente por pipeline {doc.get("provedor_ficha", "ollama")} · {data}
> Arquivo original: `{doc["caminho"].name}` · {doc["tamanho"]} palavras · {n_chunks} chunk(s)

---

{ficha}

---

## Tags e Conexões

{links_str}
"""


_CAMPOS_PROVENIENCIA = ("rato_id", "obra_id", "documento_id", "deriva_de_documento_id")
# Identidade documental persistente: não é metadado gerado nem edição humana.
# Excluí-la da assinatura não altera as assinaturas históricas (que não a têm).
_CAMPOS_IDENTIDADE_DOCUMENTAL = ("doc_uid",)


def _assinatura_meta_ficha(meta):
    gerado = {chave: valor for chave, valor in meta.items()
              if chave not in (*_CAMPOS_PROVENIENCIA, *_CAMPOS_IDENTIDADE_DOCUMENTAL,
                               "geracao-corpo-sha256", "geracao-meta-sha256")}
    return hashlib.sha256(json.dumps(gerado, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _preparar_ficha_publicacao(destino, conteudo):
    """Conserva notas separadas e impede a substituição de edições ambíguas."""
    meta_nova, corpo_novo = extrair_frontmatter(conteudo, strip_corpo=False)
    separador = re.compile(r"(?m)^## Notas do investigador\s*$")
    novo_inicio = separador.search(corpo_novo)
    if novo_inicio:
        raise FalhaGeracao("A ficha gerada contém uma secção reservada a notas humanas.")
    if destino.exists():
        meta_antiga, corpo_antigo = extrair_frontmatter(destino.read_text(encoding="utf-8"), strip_corpo=False)
        inicio = separador.search(corpo_antigo)
        trecho_gerado = (corpo_antigo[:inicio.start()] if inicio else corpo_antigo).rstrip("\n")
        assinatura = meta_antiga.get("geracao-corpo-sha256")
        assinatura_meta = meta_antiga.get("geracao-meta-sha256")
        if assinatura_meta is None:
            if _assinatura_meta_ficha(meta_antiga) != _assinatura_meta_ficha(meta_nova):
                raise FalhaGeracao(f"{destino.name} tem metadados de origem indeterminada; "
                                   "a regeneração foi interrompida para os preservar.")
        elif assinatura_meta != _assinatura_meta_ficha(meta_antiga):
            raise FalhaGeracao(f"{destino.name} contém metadados editados; "
                               "a regeneração foi interrompida para os preservar.")
        if assinatura is None:
            if trecho_gerado != corpo_novo.rstrip("\n"):
                raise FalhaGeracao(f"{destino.name} pode conter contribuições humanas; "
                                   "a regeneração foi interrompida para as preservar.")
        elif assinatura != hashlib.sha256(trecho_gerado.encode("utf-8")).hexdigest():
            raise FalhaGeracao(f"{destino.name} contém alterações fora de Notas do investigador; "
                               "a regeneração foi interrompida para as preservar.")
        if inicio:
            corpo_novo = corpo_novo.rstrip("\n") + "\n\n" + corpo_antigo[inicio.start():]
    meta_nova["geracao-corpo-sha256"] = hashlib.sha256(
        extrair_frontmatter(conteudo, strip_corpo=False)[1].rstrip("\n").encode("utf-8")
    ).hexdigest()
    meta_nova["geracao-meta-sha256"] = _assinatura_meta_ficha(meta_nova)
    return f"---\n{renderizar_frontmatter(meta_nova)}\n---\n{corpo_novo}"


def _inscrever_proveniencia(conteudo, proveniencia):
    meta, corpo = extrair_frontmatter(conteudo, strip_corpo=False)
    atual = {campo: meta.pop(campo) for campo in _CAMPOS_PROVENIENCIA if campo in meta}
    meta.update(proveniencia)
    texto = conteudo if atual == proveniencia else f"---\n{renderizar_frontmatter(meta)}\n---\n{corpo}"
    return texto, meta


def _com_identidade_documental(destino, conteudo, uid_reservado=None):
    """Documento novo nasce com doc_uid; existente conserva o seu; histórico fica igual."""
    from identidade_documental.producao import com_doc_uid, uid_para_destino

    try:
        if destino.exists():
            uid_ficheiro = uid_para_destino(destino)
            if uid_reservado is not None and uid_ficheiro != uid_reservado:
                raise ValueError(f"{destino.name}: doc_uid diverge da reserva")
            return com_doc_uid(conteudo, uid_ficheiro)
        return com_doc_uid(conteudo, uid_reservado or uid_para_destino(destino))
    except ValueError as erro:
        raise FalhaGeracao(str(erro)) from erro
