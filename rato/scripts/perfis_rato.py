"""Composição pura de perfis, modelos, orçamentos e comandos CLI do Rato."""

from __future__ import annotations

from config_rato import SCRIPT_DIR
from orcamentos_roer import (
    MODELO_DIGERIR_OLLAMA_PADRAO,
    MODELO_EMBEDDING_OLLAMA_PADRAO,
    MODELO_FAREJAR_OLLAMA_PADRAO,
    MODELO_OLLAMA_PADRAO,
    MODELO_TERRA,
    ORCAMENTO_FICHA_TERRA,
    ORCAMENTO_LEITURA,
    ORCAMENTOS_SINTESE_TERRA,
)


def script_path(nome: str) -> str:
    return str(SCRIPT_DIR / nome)


def modelo_embedding_padrao(provedor: str) -> str:
    if provedor != "ollama":
        raise ValueError(f"Provedor de embeddings não suportado: {provedor}")
    return MODELO_EMBEDDING_OLLAMA_PADRAO


def modelo_padrao_etapa(operacao: str, provedor: str) -> str:
    """Retorna o modelo padrão para uma operação e provedor."""
    if provedor == "openai":
        return MODELO_TERRA
    if operacao == "farejar":
        return MODELO_FAREJAR_OLLAMA_PADRAO
    if operacao == "digerir":
        return MODELO_DIGERIR_OLLAMA_PADRAO
    return MODELO_OLLAMA_PADRAO


def resolver_provedores_farejar(perfil: str) -> tuple[str, str, str]:
    """Resolve (provedor_embedding, provedor_chat, provedor_relacoes) para um perfil."""
    if perfil in ("hibrido", "openai"):
        return ("ollama", "openai", "openai")
    if perfil == "ollama":
        return ("ollama", "ollama", "ollama")
    raise ValueError(f"Perfil Farejar desconhecido: {perfil!r}")


def compor_comando_roer(
    python_exec: str,
    *,
    modo: str,
    pasta: str,
    saida: str,
    leituras: str,
    sqlite: str | None = None,
    provedor_leitura: str,
    modelo_leitura: str,
    provedor_ficha: str | None = None,
    modelo_ficha: str | None = None,
    explicitar_provedor_leitura: bool = False,
    retomada: bool = False,
    rodada_retomada: str | None = None,
    arquivo: str = "",
    integridade: str | None = None,
    limite: str = "",
) -> list[str]:
    """Compõe o comando CLI completo do Roer preservando perfis e orçamentos."""
    args = [
        python_exec,
        script_path("roer.py"),
        "--modo",
        modo,
        "--pasta",
        pasta,
        "--saida",
        saida,
        "--leituras",
        leituras,
    ]
    if sqlite:
        args.extend(["--sqlite", sqlite])
    if provedor_leitura == "openai":
        args.extend(["--provedor-leitura", provedor_leitura, "--modelo-openai", modelo_leitura])
    else:
        if explicitar_provedor_leitura:
            args.extend(["--provedor-leitura", provedor_leitura])
        args.extend(["--modelo", modelo_leitura])

    if modo not in {"leitura", "indexar"} and provedor_ficha is not None:
        args.extend(["--provedor-ficha", provedor_ficha])
        if provedor_ficha == "openai" and modelo_ficha:
            args.extend(["--modelo-ficha-openai", modelo_ficha])
        elif modelo_ficha:
            args.extend(["--modelo-consolidacao", modelo_ficha])

    terra_leitura = provedor_leitura == "openai" and modelo_leitura == MODELO_TERRA
    terra_ficha = provedor_ficha == "openai" and modelo_ficha == MODELO_TERRA
    if terra_leitura:
        args.extend(["--orcamento-leitura-openai", str(ORCAMENTO_LEITURA)])
    if terra_ficha:
        args.extend([
            "--orcamento-condensacao-openai",
            *map(str, ORCAMENTOS_SINTESE_TERRA),
            "--orcamento-ficha-openai",
            str(ORCAMENTO_FICHA_TERRA),
        ])
    if terra_leitura or terra_ficha or retomada:
        args.append("--reutilizar-orcamentos-openai")

    if retomada and rodada_retomada is not None:
        if rodada_retomada == "ficha":
            args.append("--retomar-apenas-ficha-final")
        else:
            args.extend(["--retomar-condensacao-openai-na-rodada", rodada_retomada])

    if arquivo:
        args.extend(["--arquivo", arquivo])
    else:
        if integridade == "bons":
            args.extend(["--integridade", "bom-para-roer"])
        elif integridade == "bons-ressalvas":
            args.extend(["--integridade", "bom-para-roer", "aceitavel-com-ressalvas"])
    if limite:
        args.extend(["--limite", limite])
    return args


def _opcoes_busca(busca: str, modelo_embedding: str, provedor_embedding: str) -> list[str]:
    return ["--busca", busca, "--embedding", modelo_embedding, "--provedor-embedding", provedor_embedding]


def opcoes_farejar_conceitos(
    *, busca: str, modelo_embedding: str, provedor_embedding: str,
    provedor_chat: str, modelo_chat: str, provedor_relacoes: str, modelo_relacoes: str,
) -> list[str]:
    return [
        *_opcoes_busca(busca, modelo_embedding, provedor_embedding),
        "--provedor-chat", provedor_chat, "--modelo-chat", modelo_chat,
        "--provedor-relacoes", provedor_relacoes, "--modelo-relacoes", modelo_relacoes,
    ]


def compor_comando_farejar_buscar(
    python_exec: str,
    *,
    consulta: str,
    busca: str,
    modelo_embedding: str,
    provedor_embedding: str,
) -> list[str]:
    return [
        python_exec,
        script_path("farejar.py"),
        "buscar",
        consulta,
        *_opcoes_busca(busca, modelo_embedding, provedor_embedding),
    ]


def compor_comando_farejar_conceituar(
    python_exec: str,
    *,
    consulta: str,
    busca: str,
    modelo_embedding: str,
    provedor_embedding: str,
    provedor_chat: str,
    modelo_chat: str,
    provedor_relacoes: str,
    modelo_relacoes: str,
    pasta_saida: str,
) -> list[str]:
    return [
        python_exec,
        script_path("farejar.py"),
        "conceituar",
        consulta,
        *opcoes_farejar_conceitos(
            busca=busca, modelo_embedding=modelo_embedding, provedor_embedding=provedor_embedding,
            provedor_chat=provedor_chat, modelo_chat=modelo_chat,
            provedor_relacoes=provedor_relacoes, modelo_relacoes=modelo_relacoes,
        ),
        "--pasta-saida",
        pasta_saida,
    ]


def compor_comando_digerir(
    python_exec: str,
    *,
    provedor: str,
    modelo: str,
) -> list[str]:
    return [python_exec, script_path("digerir.py"), "--provedor", provedor, "--modelo", modelo]
