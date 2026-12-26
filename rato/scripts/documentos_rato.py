"""Operações documentais elementares compartilhadas (frontmatter YAML e gravação atômica)."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
import fcntl
import json
import os
import re
import hashlib
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml


from segmentacao_arrumar import CHUNK_TEXTUAL_MAX_WORDS, CHUNK_TEXTUAL_OVERLAP, quebrar_chunks_textuais


@dataclass
class DocumentoIndexado:
    caminho: Path
    titulo: str
    tipo: str
    corpo: str
    meta: dict


def titulo_documento_indexado(corpo: str, caminho: Path, meta: dict) -> str:
    for campo in ("titulo", "title"):
        if meta.get(campo):
            return str(meta[campo]).strip()
    for linha in corpo.splitlines():
        linha = linha.strip()
        if linha.startswith("# "):
            return linha[2:].strip()
    return caminho.stem.replace("-", " ").replace("_", " ").title()


def ler_documento_indexado(caminho: Path) -> DocumentoIndexado:
    texto = caminho.read_text(encoding="utf-8", errors="replace")
    meta, corpo = extrair_frontmatter(texto)
    # O papel declarado tem precedência. O tipo histórico é apenas fallback
    # para documentos legados sem metadados; a natureza fina é classificada
    # por natureza_documental.py e pela identidade P6 na recuperação.
    papel = meta.get("papel")
    tipo = "ficha" if papel == "ficha" else (
        "referencia" if papel in ("fonte_textual", "leitura") else
        ("ficha" if caminho.name.startswith("FICHA_") or caminho.parent.name == "fichas" else "referencia")
    )
    return DocumentoIndexado(caminho, titulo_documento_indexado(corpo, caminho, meta), tipo, corpo, meta)


def hash_corpo_indexado(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def separar_frontmatter(texto: str, *, exigir_quebra_inicial: bool = False) -> tuple[str, str]:
    """Separa o cabeçalho bruto sem interpretar YAML nem alterar espaços e quebras."""
    if not texto.startswith("---"):
        return "", texto
    linhas = texto.splitlines(keepends=True)
    if exigir_quebra_inicial and linhas[0] != "---\n":
        return "", texto
    if linhas[0].rstrip(" \t\r\n") != "---":
        return "", texto
    for idx in range(1, len(linhas)):
        linha = linhas[idx]
        if linha.rstrip(" \t\r\n") == "---":
            cabecalho = "".join(linhas[:idx + 1])
            return cabecalho, texto[len(cabecalho):]
    return "", texto


def _separar_bloco_frontmatter(
    texto: str, *, exigir_quebra_inicial: bool = False, recuperar_yaml: Callable[[str], dict] | None = None,
) -> tuple[dict, str, bool]:
    cabecalho, corpo = separar_frontmatter(texto, exigir_quebra_inicial=exigir_quebra_inicial)
    if not cabecalho:
        return {}, texto, False
    bloco = "".join(cabecalho.splitlines(keepends=True)[1:-1])
    try:
        meta = yaml.safe_load(bloco) or {}
    except yaml.YAMLError:
        meta = recuperar_yaml(bloco) if recuperar_yaml else None
        if not meta:
            return {}, texto, False
    if not isinstance(meta, dict):
        return {}, texto, False
    return meta, corpo, True


def extrair_frontmatter(texto: str, *, strip_corpo: bool = True) -> tuple[dict, str]:
    """Preserva YAML inválido no corpo."""
    meta, corpo, _ = _separar_bloco_frontmatter(texto)
    return meta, corpo.strip() if strip_corpo else corpo


def partes_leitura_bruta(corpo: str) -> list[str]:
    """Extrai as partes do corpo Markdown, inclusive de leituras históricas."""
    corpo = corpo.replace("\r\n", "\n").replace("\r", "\n")
    blocos = re.split(r"\n---\n\n## Parte\s+\d+\n\n", "\n" + corpo)
    return [parte.strip() for parte in blocos[1:] if parte.strip()]


def extrair_frontmatter_status(
    texto: str, *, exigir_quebra_inicial: bool = True, recuperar_yaml: Callable[[str], dict] | None = None,
) -> tuple[dict, str, bool]:
    """A catalogação exige abertura exata. Só o Limpar solicita recuperação de YAML antigo."""
    meta, corpo, encontrado = _separar_bloco_frontmatter(
        texto, exigir_quebra_inicial=exigir_quebra_inicial, recuperar_yaml=recuperar_yaml,
    )
    if encontrado:
        return meta, corpo.lstrip("\n"), True
    return {}, texto, False


def renderizar_frontmatter(meta: dict) -> str:
    """Serializa metadados em YAML preservando ordem de chaves e Unicode."""
    return yaml.safe_dump(
        meta, allow_unicode=True, default_flow_style=False, sort_keys=False
    ).strip()


def montar_markdown(meta: dict, corpo: str) -> str:
    """Monta documento Markdown com frontmatter YAML seguro e corpo."""
    corpo = corpo.lstrip("\n")
    return f"---\n{renderizar_frontmatter(meta)}\n---\n\n{corpo}"


@contextmanager
def _escrita_atomica(destino: Path):
    """Grava texto em disco de forma atômica com fsync antes da substituição."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporario = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=destino.parent, delete=False) as arquivo:
            temporario = Path(arquivo.name)
            yield arquivo
            arquivo.flush()
            os.fsync(arquivo.fileno())
        temporario.replace(destino)
    finally:
        if temporario is not None:
            temporario.unlink(missing_ok=True)


def gravar_texto(destino: Path, texto: str) -> None:
    with _escrita_atomica(destino) as arquivo:
        arquivo.write(texto)


def gravar_json_documental(destino: Path, objeto, *, indent: int | None = 2) -> None:
    """Preserva ordem e formato de relatórios, evidências e sessões, sem quebra final."""
    with _escrita_atomica(destino) as arquivo:
        json.dump(objeto, arquivo, ensure_ascii=False, indent=indent)


def gravar_json(destino: Path, objeto) -> None:
    """Serializa objeto JSON de forma canônica e grava atomicamente."""
    texto = json.dumps(objeto, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    gravar_texto(destino, texto)


@contextmanager
def bloquear_arquivo(caminho: Path, *, nao_bloqueante: bool = False):
    """Trava inode auxiliar estável. Fechar o descritor libera o lock."""
    caminho.parent.mkdir(parents=True, exist_ok=True)
    with caminho.open("a") as arquivo:
        fcntl.flock(arquivo, fcntl.LOCK_EX | (fcntl.LOCK_NB if nao_bloqueante else 0))
        yield


def anexar_jsonl(destino: Path, objeto: dict) -> None:
    """Persiste um evento, serializando escritores antes de sincronizar o arquivo."""
    linha = (json.dumps(objeto, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    with bloquear_arquivo(destino.with_name(destino.name + ".lock")):
        # Um processo interrompido durante a escrita pode deixar apenas uma
        # linha final incompleta. Preserva-se o prefixo de eventos completos.
        with destino.open("a+b") as arquivo:
            fim = arquivo.seek(0, os.SEEK_END)
            while fim:
                arquivo.seek(fim - 1)
                if arquivo.read(1) == b"\n":
                    break
                fim -= 1
            arquivo.truncate(fim)
            try:
                arquivo.write(linha)
                arquivo.flush()
                os.fsync(arquivo.fileno())
            except OSError:
                arquivo.truncate(fim)
                raise
