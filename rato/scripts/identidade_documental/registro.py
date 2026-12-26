"""Registo persistente de identidades: fonte de verdade, em JSON Lines.

Uma linha por objeto documental, serializada de forma determinística. O
SQLite é apenas uma projeção deste registo. A gravação é atómica, com cópia
de segurança da versão anterior e bloqueio exclusivo.
"""

from __future__ import annotations

import copy
import fcntl
import json
import os
import tempfile
import unicodedata
from contextlib import contextmanager
from pathlib import Path

from .contrato import NATUREZAS, NIVEIS, sha256_bytes, validar_doc_uid

FORMATO = 1


def novo_documento(uid: str, natureza: str, *, rato_id: str | None = None) -> dict:
    if natureza not in NATUREZAS:
        raise ValueError(f"Natureza inválida: {natureza}")
    return {
        "formato": FORMATO,
        "doc_uid": validar_doc_uid(uid),
        "rato_id": rato_id,
        "natureza": natureza,
        "experimental": None,
        "uid_no_ficheiro": False,
        "localizacao": {"caminho": None, "estado": "indisponivel", "nivel": "desconhecida"},
        "estados": [],
        "ocorrencias": [],
        "eventos": [],
        "relacoes": [],
        "aprovacoes": [],
    }


class Registro:
    def __init__(self, documentos: dict[str, dict] | None = None):
        self.documentos: dict[str, dict] = documentos or {}

    # -- consulta -----------------------------------------------------------
    def get(self, uid: str) -> dict | None:
        return self.documentos.get(uid)

    def __iter__(self):
        return iter(sorted(self.documentos.values(), key=lambda d: d["doc_uid"]))

    def por_localizacao(self, caminho: str) -> list[dict]:
        chave = unicodedata.normalize("NFC", caminho)
        return [d for d in self if d["localizacao"]["caminho"] is not None
                and unicodedata.normalize("NFC", d["localizacao"]["caminho"]) == chave]

    def ocupantes_historicos(self, caminho: str) -> list[dict]:
        """Todos os documentos que já ocuparam o caminho (pode haver vários)."""
        return [d for d in self if any(o["caminho"] == caminho for o in d["ocorrencias"])]

    # -- alteração ----------------------------------------------------------
    def adicionar(self, doc: dict) -> dict:
        if doc["doc_uid"] in self.documentos:
            raise ValueError(f"doc_uid já registado: {doc['doc_uid']}")
        self.documentos[doc["doc_uid"]] = doc
        return doc

    def copia(self) -> "Registro":
        return Registro(copy.deepcopy(self.documentos))

    # -- serialização -------------------------------------------------------
    def serializar(self) -> bytes:
        linhas = []
        for doc in self:
            validar_documento(doc)
            linhas.append(json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        return ("\n".join(linhas) + ("\n" if linhas else "")).encode("utf-8")

    def sha256(self) -> str:
        return sha256_bytes(self.serializar())

    @classmethod
    def desserializar(cls, dados: bytes) -> "Registro":
        docs = {}
        for numero, linha in enumerate(dados.decode("utf-8").splitlines(), 1):
            if not linha.strip():
                continue
            doc = json.loads(linha)
            validar_documento(doc)
            if doc["doc_uid"] in docs:
                raise ValueError(f"doc_uid duplicado no registo (linha {numero})")
            docs[doc["doc_uid"]] = doc
        return cls(docs)

    @classmethod
    def carregar(cls, caminho: Path) -> "Registro":
        if not caminho.exists():
            return cls()
        return cls.desserializar(caminho.read_bytes())

    def gravar(self, caminho: Path) -> str:
        dados = self.serializar()
        gravar_atomico(caminho, dados, manter_copia=True)
        return sha256_bytes(dados)


def validar_documento(doc: dict) -> None:
    validar_doc_uid(doc.get("doc_uid"))
    if doc.get("natureza") not in NATUREZAS:
        raise ValueError(f"Natureza inválida em {doc.get('doc_uid')}")
    loc = doc.get("localizacao") or {}
    if loc.get("estado") not in ("presente", "indisponivel", "ambigua"):
        raise ValueError(f"Estado de localização inválido em {doc['doc_uid']}")
    if loc.get("nivel") not in NIVEIS:
        raise ValueError(f"Nível de localização inválido em {doc['doc_uid']}")
    for rel in doc.get("relacoes", []):
        for chave in ("relacao_nivel", "ancora_nivel"):
            if chave in rel and rel[chave] not in NIVEIS + ("ambigua",):
                raise ValueError(f"Nível de relação inválido em {doc['doc_uid']}")


def gravar_atomico(caminho: Path, dados: bytes, *, manter_copia: bool) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    if manter_copia and caminho.exists():
        bak = caminho.with_name(caminho.name + ".bak")
        _escrever_substituir(bak, caminho.read_bytes())
    _escrever_substituir(caminho, dados)


def _escrever_substituir(caminho: Path, dados: bytes) -> None:
    fd, tmp = tempfile.mkstemp(prefix="." + caminho.name + ".", suffix=".tmp", dir=caminho.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(dados)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, caminho)
        dirfd = os.open(caminho.parent, os.O_RDONLY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@contextmanager
def bloqueio(caminho_registro: Path):
    caminho_registro.parent.mkdir(parents=True, exist_ok=True)
    lock = caminho_registro.with_name(caminho_registro.name + ".lock")
    with open(lock, "a") as f:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as erro:
            raise RuntimeError("Registo de identidades em uso por outro processo.") from erro
        try:
            yield
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
