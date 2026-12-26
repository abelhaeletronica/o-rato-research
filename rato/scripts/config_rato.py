"""Configuração operacional e caminhos padrão compartilhados do Rato.

Este módulo não executa I/O nem altera ``os.environ`` durante a importação.
Constantes puras de modelos e orçamentos permanecem em ``orcamentos_roer.py``.
"""

from __future__ import annotations

import os
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
SAIDA_DIGERIR = Path("fichas/digerir")
ENV_FILE_PADRAO = REPO_ROOT / "rato" / "chave.env"

TEXTOS_ENTRADA_PADRAO = Path("textos-limpos")
TEXTOS_POR_LIMPAR_PADRAO = Path("textos-por-limpar")
# Textos ainda não aprovados: podem ter doc_uid, nunca entram em índices de recuperação.
PASTAS_FORA_DA_RECUPERACAO = frozenset({TEXTOS_POR_LIMPAR_PADRAO.name})
PDFS_PADRAO = Path("fontes/PDF")
SQLITE_BUSCA_PADRAO = Path("rato/biblioteca_referencias.sqlite")
EMBEDDINGS_DIR_PADRAO = Path(".embeddings")
EMBEDDINGS_DOCUMENTAIS_DIR_PADRAO = Path(".embeddings-documentais")

OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"
OLLAMA_EMBED_URL = "http://localhost:11434/api/embed"
OLLAMA_EMBED_LEGACY_URL = "http://localhost:11434/api/embeddings"


def configuracao_github():
    """Configuração opcional e local. Nenhum destino pessoal vem no código."""
    import json
    import re
    arquivo = REPO_ROOT / ".rato/configuracao/github.json"
    if not arquivo.exists():
        return {}
    if arquivo.is_symlink() or not arquivo.is_file():
        raise ValueError("Configuração GitHub precisa ser um arquivo local regular.")
    dados = json.loads(arquivo.read_text())
    if not isinstance(dados, dict) or set(dados) - {"sala", "dialogo"}:
        raise ValueError("Configuração GitHub inválida.")
    for tipo, config in dados.items():
        campos = {"numero"} if tipo == "sala" else {"numero", "repo_id", "conta_id", "dono_id", "issue_id"}
        if (not isinstance(config, dict) or set(config) != campos | {"repositorio"}
                or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", str(config.get("repositorio", "")))
                or any(type(config.get(k)) is not int or config[k] <= 0 for k in campos)):
            raise ValueError("Configuração GitHub inválida. Confira os campos e identificadores.")
    return dados


def carregar_env_local(caminho: Path = ENV_FILE_PADRAO) -> None:
    """Carrega variáveis KEY=VALUE sem sobrescrever variáveis já definidas no ambiente."""
    if not caminho.exists():
        return
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        chave = chave.strip()
        valor = valor.strip().strip('"').strip("'")
        if chave and chave not in os.environ:
            os.environ[chave] = valor


def indexacao_permitida(caminho: str | os.PathLike) -> bool:
    """Falso para qualquer caminho dentro de uma pasta fora da recuperação.

    A aprovação é o movimento para ``textos-limpos``; antes disso o texto não
    pode ser indexado (SQLite/FTS/JSONL), local ou publicado.
    """
    return not any(parte in PASTAS_FORA_DA_RECUPERACAO for parte in Path(caminho).parts)


# Regra permanente de descoberta documental (índice ativo, FTS, vetores
# recuperáveis, MCP e projeção de publicação): lista explícita de diretórios
# autorizados e, em cada um, apenas os ficheiros Markdown diretamente presentes.
# Nenhuma subpasta é percorrida (ex.: `textos-limpos/postextos`, `assets`,
# `*_files/libs` do Quarto); fora da lista nada é recuperável (raiz, `rato/`,
# `fontes/`, `textos-por-limpar`). Não afeta a organização hierárquica de
# `.embeddings/` nem dos JSON canónicos (`fichas/geracoes-canonicas`).
# Corpus de investigação: recuperação habitual.
DIRETORIOS_CORPUS_INVESTIGACAO = (
    "textos-limpos",
    "fichas/leituras-brutas",
    "fichas/fichas-finais",
)
# Memória do percurso investigativo: indexada no mesmo SQLite, mas só
# recuperada quando pedida explicitamente; nunca alimenta automaticamente
# novas operações interpretativas (Farejar, Digerir).
DIRETORIOS_MEMORIA_PERCURSO = (
    "fichas/escavacoes",
    "fichas/farejadas",
    "fichas/conceitos",
    "fichas/relacoes",
    "fichas/costuras",
    "fichas/digestoes",
)
DIRETORIOS_DOCUMENTAIS = DIRETORIOS_CORPUS_INVESTIGACAO + DIRETORIOS_MEMORIA_PERCURSO
PASTAS_DO_CORPUS = tuple(dict.fromkeys(d.split("/")[0] for d in DIRETORIOS_DOCUMENTAIS))


def descoberta_permitida(caminho: str | os.PathLike) -> bool:
    """Falso para caminhos dentro das pastas do corpus fora da regra explícita.

    Aceita caminhos absolutos ou relativos (ex.: pastas de teste fora do
    corpus continuam indexáveis); dentro de ``textos-limpos``/``fichas`` só
    um ficheiro direto de um diretório autorizado passa.
    """
    p = Path(caminho)
    if not indexacao_permitida(p):
        return False
    pais = p.parts[:-1]
    if not any(parte in PASTAS_DO_CORPUS for parte in pais):
        return True
    if p.name.startswith("."):
        return False
    for d in DIRETORIOS_DOCUMENTAIS:
        dp = tuple(d.split("/"))
        if pais[-len(dp):] == dp and not any(x in PASTAS_DO_CORPUS for x in pais[len(pais) - len(dp) + 1:]):
            return True
    return False


def pertence_ao_corpus(caminho: str | os.PathLike) -> bool:
    """Verdadeiro se o caminho relativo pode ter entrada no índice ativo.

    Não verifica o sistema de ficheiros; ver ``banco_rato.podar_indice``.
    """
    p = Path(caminho)
    return (not p.is_absolute() and ".." not in p.parts and p.suffix.lower() == ".md"
            and p.parent.as_posix() in DIRETORIOS_DOCUMENTAIS and not p.name.startswith(".")
            and indexacao_permitida(p))


def fonte_para_indexacao(caminho: str | os.PathLike) -> bool:
    """Escopo físico do Arrumar. A aprovação do conteúdo é verificada pela P6."""
    p = Path(caminho)
    return p.parent == TEXTOS_ENTRADA_PADRAO and pertence_ao_corpus(p)


def memoria_do_percurso(caminho: str | os.PathLike) -> bool:
    """Verdadeiro para documentos da memória do percurso (recuperação explícita)."""
    return Path(caminho).parent.as_posix() in DIRETORIOS_MEMORIA_PERCURSO


def sql_excluir_memoria(coluna: str = "d.caminho") -> tuple[str, list[str]]:
    """Condição SQL (e parâmetros) que retira a memória do percurso de uma consulta."""
    return (" AND ".join(f"{coluna} NOT LIKE ?" for _ in DIRETORIOS_MEMORIA_PERCURSO),
            [f"{d}/%" for d in DIRETORIOS_MEMORIA_PERCURSO])


# Os JSONL de `.embeddings/<provedor>/<modelo>/<nome>.jsonl` vetorizam a
# leitura `fichas/leituras-brutas/LEITURA_<nome>.md`; o campo `caminho`
# guarda o caminho histórico da fonte e não decide a admissibilidade.
PASTA_LEITURAS_VETORIZADAS = "fichas/leituras-brutas"


def leitura_do_jsonl(arquivo_jsonl: str | os.PathLike) -> str:
    return f"{PASTA_LEITURAS_VETORIZADAS}/LEITURA_{Path(arquivo_jsonl).stem}.md"


def ficheiro_regular(raiz: str | os.PathLike, relativo: str | os.PathLike) -> bool:
    """Ficheiro regular sob ``raiz`` sem link simbólico em nenhum componente."""
    alvo = Path(raiz)
    for parte in Path(relativo).parts:
        alvo = alvo / parte
        if alvo.is_symlink():
            return False
    return alvo.is_file()


def raiz_da_base_ativa(db: str | os.PathLike | None) -> Path | None:
    """Raiz do projeto se ``db`` for o índice ativo (``<raiz>/rato/biblioteca_referencias.sqlite``).

    Bases de teste e ambientes experimentais com outro nome ou sem as pastas
    do corpus ao lado não são abrangidos e mantêm a sua flexibilidade.
    """
    if not db:
        return None
    p = Path(db).absolute()
    raiz = p.parent.parent
    if (p.name == SQLITE_BUSCA_PADRAO.name and p.parent.name == SQLITE_BUSCA_PADRAO.parent.name
            and all((raiz / pasta).is_dir() for pasta in PASTAS_DO_CORPUS)):
        return raiz
    return None


def exigir_corpus_na_base_ativa(db: str | os.PathLike | None, caminho: str | os.PathLike,
                                *, reserva: bool = False) -> None:
    """Barreira do índice ativo; uma reserva pode anteceder o ficheiro material."""
    raiz = raiz_da_base_ativa(db)
    if raiz is None:
        return
    relativo = Path(caminho)
    material = pertence_ao_corpus(relativo) and ficheiro_regular(raiz, relativo)
    ausente_seguro = False
    if reserva and pertence_ao_corpus(relativo):
        alvo = raiz / relativo
        componentes = [raiz / Path(*relativo.parts[:n]) for n in range(1, len(relativo.parts) + 1)]
        ausente_seguro = (not alvo.exists() and not alvo.is_symlink() and alvo.parent.is_dir()
                          and not any(p.is_symlink() for p in componentes))
    if not (material or ausente_seguro):
        raise ValueError(f"Fora dos diretórios documentais autorizados; o índice ativo não o aceita: {caminho}")


def arquivo_da_conexao(conn) -> str | None:
    linha = conn.execute("PRAGMA database_list").fetchone()
    return linha[2] if linha else None
