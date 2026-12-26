"""Leitura do doc_uid no frontmatter e verificação de hashes integrais legados.

Este módulo não escreve documentos. A inscrição do doc_uid acontece apenas
quando um produtor (Converter, Roer) cria um documento novo; documentos
existentes não são alterados.
"""

from __future__ import annotations

import hashlib
import re

from documentos_rato import extrair_frontmatter

from .contrato import CAMPO_UID, validar_doc_uid

# Forma exata produzida por yaml.safe_dump para um UUID, com ou sem aspas.
_LINHA_UID = re.compile(
    rb'^doc_uid: (?:"|\')?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?:"|\')?\n', re.M)


def ler_texto(texto: str) -> tuple[dict, str]:
    meta, corpo = extrair_frontmatter(texto)
    return (meta if isinstance(meta, dict) else {}), corpo


def doc_uid_do_meta(meta: dict) -> tuple[str | None, str | None]:
    """Devolve (uid, erro). Um valor inválido é sinalizado, nunca corrigido."""
    if not isinstance(meta, dict) or CAMPO_UID not in meta:
        return None, None
    try:
        return validar_doc_uid(meta[CAMPO_UID]), None
    except ValueError as erro:
        return None, str(erro)


def sha256_sem_doc_uid(dados: bytes) -> str | None:
    """SHA-256 integral do ficheiro sem a linha `doc_uid`, ou None se não houver.

    Serve para verificar hashes integrais registados antes da inscrição de uma
    identidade (`fonte-sha256`, inventários, cadeia de conversão). Remove
    exatamente uma linha canónica dentro do bloco de frontmatter; nada mais é
    normalizado. Um resultado igual ao hash histórico demonstra que o ficheiro
    só difere pela identidade inscrita; não substitui o hash integral.
    """
    if not dados.startswith(b"---\n"):
        return None
    fim = dados.find(b"\n---", 3)
    if fim < 0:
        return None
    bloco = dados[4:fim + 1]
    linhas = list(_LINHA_UID.finditer(bloco))
    if len(linhas) != 1:
        return None
    m = linhas[0]
    restante = bloco[:m.start()] + bloco[m.end():]
    if not restante:
        # O bloco só continha a identidade: não se presume a forma anterior.
        return None
    return hashlib.sha256(dados[:4] + restante + dados[fim + 1:]).hexdigest()


def hash_integral_confere(dados: bytes, registado: str | None) -> str | None:
    """Compara um hash integral registado com o ficheiro atual.

    Devolve "integral" se o ficheiro é byte a byte o registado,
    "integral_sem_doc_uid" se só difere pela linha doc_uid inscrita depois,
    ou None se não confere. A semântica do resultado é sempre explícita.
    """
    if not registado:
        return None
    if hashlib.sha256(dados).hexdigest() == registado:
        return "integral"
    if sha256_sem_doc_uid(dados) == registado:
        return "integral_sem_doc_uid"
    return None
