"""Contrato de identidade documental (sem I/O).

- rato_id: identidade da obra (estrutura existente em `obras`).
- doc_uid: identidade opaca e permanente do objeto documental (UUID).
- SHA-256: verificação do estado do conteúdo, nunca identidade.
- caminho: localização física mutável, relativa à raiz do corpus.
- chave de obra: `autor-titulo`, convenção documental deliberada dos nomes de
  ficheiro; associa documentos à mesma obra sem afirmar igualdade de estado.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
import uuid
from pathlib import PurePosixPath

# Ordem: da evidência mais forte para a mais fraca.
NIVEIS = ("confirmada", "inferida", "provavel", "desconhecida")
NATUREZAS = ("markdown_fonte", "leitura", "ficha", "pdf", "outro")
CAMPO_UID = "doc_uid"

PASTA_PRE_APROVACAO = "textos-por-limpar"
PASTA_APROVADA = "textos-limpos"

# Prefixos mais específicos primeiro.
_PASTAS_NATUREZA = (
    ("fichas/leituras-brutas/", "leitura"),
    ("leituras-brutas/", "leitura"),
    ("fichas/fichas-finais/", "ficha"),
    ("fichas/", "ficha"),
    ("textos-por-limpar/", "markdown_fonte"),
    ("textos-limpos/", "markdown_fonte"),
    ("textos limpos/", "markdown_fonte"),
    ("textos brutos/", "markdown_fonte"),
    ("textos roidos/", "markdown_fonte"),
)


# Convenção `autor-titulo.md`: prefixos dos derivados e sufixos das antigas
# operações de limpeza não fazem parte da chave. `-postexto` (outro documento)
# e as variantes experimentais `-A`…`-I` mantêm-se distintos.
_PREFIXOS_DERIVADO = ("LEITURA_", "FICHA_")
_SUFIXO_BACKUP = re.compile(r"\.bak-[a-z][a-z0-9-]*?-\d{8}-\d{6}$")
_SUFIXOS_LIMPEZA = ("-docling-limpo", "-docling", "-limpo")
# Pastas de textos-limpos que não são referência textual de uma obra.
PASTAS_NAO_REFERENCIA = ("postextos", "assets")


def chave_obra(nome: str | None) -> str | None:
    """Chave `autor-titulo` normalizada a partir do nome do ficheiro (sem diretórios)."""
    if not nome:
        return None
    base = PurePosixPath(str(nome).replace("\\", "/")).name
    if not base.lower().endswith(".md"):
        return None
    base = unicodedata.normalize("NFC", base[:-3])
    for prefixo in _PREFIXOS_DERIVADO:
        if base.startswith(prefixo):
            base = base[len(prefixo):]
            break
    base = _SUFIXO_BACKUP.sub("", base)
    mudou = True
    while mudou:
        mudou = False
        for sufixo in _SUFIXOS_LIMPEZA:
            if base.endswith(sufixo) and len(base) > len(sufixo):
                base, mudou = base[: -len(sufixo)], True
    return base.casefold() or None


def candidata_referencia(caminho: str | None) -> bool:
    """Documento em textos-limpos que pode ser a referência textual atual de uma obra."""
    if not caminho or not caminho.startswith(PASTA_APROVADA + "/"):
        return False
    partes = PurePosixPath(caminho).parts[1:-1]
    return not any(p.startswith(".") or p in PASTAS_NAO_REFERENCIA for p in partes)


def nivel_mais_fraco(*niveis: str) -> str:
    for nivel in niveis:
        if nivel not in NIVEIS:
            raise ValueError(f"Nível de evidência inválido: {nivel!r}")
    return max(niveis, key=NIVEIS.index)


def novo_doc_uid() -> str:
    return str(uuid.uuid4())


def validar_doc_uid(valor) -> str:
    """Aceita apenas UUID canónico; não normaliza silenciosamente outros formatos."""
    if not isinstance(valor, str):
        raise ValueError("doc_uid deve ser texto")
    try:
        canonico = str(uuid.UUID(valor))
    except ValueError as erro:
        raise ValueError(f"doc_uid inválido: {valor!r}") from erro
    if canonico != valor:
        raise ValueError(f"doc_uid fora da forma canónica: {valor!r}")
    return canonico


def sha256_texto(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def sha256_bytes(dados: bytes) -> str:
    return hashlib.sha256(dados).hexdigest()


def normalizar_caminho(caminho: str) -> str:
    """Caminho relativo POSIX em NFC; rejeita absolutos, travessias e bytes nulos."""
    if not isinstance(caminho, str) or not caminho:
        raise ValueError("Caminho vazio")
    if "\\" in caminho or "\x00" in caminho:
        raise ValueError(f"Caminho inválido: {caminho!r}")
    norm = unicodedata.normalize("NFC", caminho)
    if norm.startswith("/"):
        raise ValueError(f"Caminho absoluto recusado: {caminho!r}")
    partes = PurePosixPath(norm).parts
    if not partes or any(p in ("", ".", "..") for p in partes):
        raise ValueError(f"Caminho com componente proibido: {caminho!r}")
    return PurePosixPath(*partes).as_posix()


def natureza_por_caminho(caminho: str) -> str:
    for prefixo, natureza in _PASTAS_NATUREZA:
        if caminho.startswith(prefixo):
            return natureza
    if caminho.lower().endswith(".pdf"):
        return "pdf"
    return "outro"


def gesto_de_aprovacao(origem: str | None, destino: str) -> bool:
    """A transferência textos-por-limpar -> textos-limpos é aprovação humana."""
    return bool(origem) and origem.startswith(PASTA_PRE_APROVACAO + "/") \
        and destino.startswith(PASTA_APROVADA + "/")


# --- Impressão de conteúdo (bottom-k de shingles) -------------------------
# Serve apenas para distinguir "mesmo documento alterado" de "outro documento
# no mesmo caminho". Nunca é usada como prova de identidade.

_K = 64


def impressao(texto: str, k: int = _K) -> list[str]:
    palavras = re.findall(r"\w+", texto.lower())
    if len(palavras) < 5:
        shingles = {" ".join(palavras)} if palavras else set()
    else:
        shingles = {" ".join(palavras[i:i + 5]) for i in range(len(palavras) - 4)}
    valores = sorted({hashlib.blake2b(s.encode(), digest_size=8).hexdigest() for s in shingles})
    return valores[:k]


def similaridade(a: list[str], b: list[str], k: int = _K) -> float:
    if not a or not b:
        return 0.0
    uniao = sorted(set(a) | set(b))[:k]
    comuns = set(a) & set(b)
    return sum(1 for v in uniao if v in comuns) / len(uniao)
