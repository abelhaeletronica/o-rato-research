"""Operações documentais elementares compartilhadas (frontmatter YAML e gravação atômica)."""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml


def _separar_bloco_frontmatter(
    texto: str, *, exigir_quebra_inicial: bool = False
) -> tuple[dict, str, bool]:
    """Separa bloco YAML delimitado por linhas '---', preservando '---' dentro de valores."""
    linhas = texto.splitlines(keepends=True)
    if not linhas:
        return {}, texto, False
    primeira = linhas[0]
    if exigir_quebra_inicial:
        if primeira != "---\n":
            return {}, texto, False
    elif primeira.rstrip(" \t\r\n") != "---":
        return {}, texto, False

    for idx in range(1, len(linhas)):
        if linhas[idx].rstrip(" \t\r\n") == "---":
            bloco_yaml = "".join(linhas[1:idx])
            corpo = "".join(linhas[idx + 1:])
            try:
                meta = yaml.safe_load(bloco_yaml) or {}
            except yaml.YAMLError:
                return {}, texto, False
            if isinstance(meta, dict):
                return meta, corpo, True
            return {}, texto, False
    return {}, texto, False


def extrair_frontmatter(texto: str, *, strip_corpo: bool = True) -> tuple[dict, str]:
    """Extrai frontmatter YAML se existir e for um mapeamento; caso contrário preserva o texto."""
    meta, corpo, encontrado = _separar_bloco_frontmatter(texto)
    if encontrado:
        return meta, corpo.strip() if strip_corpo else corpo
    return {}, (texto.strip() if strip_corpo else texto)


def extrair_frontmatter_status(texto: str) -> tuple[dict, str, bool]:
    """Variante para catalogação: exige '---\\n' inicial, preserva quebra final e informa presença."""
    meta, corpo, encontrado = _separar_bloco_frontmatter(texto, exigir_quebra_inicial=True)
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
    return f"---\n{renderizar_frontmatter(meta)}\n---\n\n{corpo.lstrip()}"


def gravar_texto(destino: Path, texto: str) -> None:
    """Grava texto em disco de forma atômica com fsync antes da substituição."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporario = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=destino.parent, delete=False) as arquivo:
            temporario = Path(arquivo.name)
            arquivo.write(texto)
            arquivo.flush()
            os.fsync(arquivo.fileno())
        temporario.replace(destino)
    finally:
        if temporario is not None:
            temporario.unlink(missing_ok=True)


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
