"""Identidade de documentos produzidos pelo Rato (Converter, Roer).

Regra única: um documento novo nasce com `doc_uid`; um documento existente
conserva o seu; um documento histórico sem `doc_uid` não é alterado.
"""

from __future__ import annotations

from pathlib import Path

from documentos_rato import extrair_frontmatter, renderizar_frontmatter

from .contrato import CAMPO_UID, novo_doc_uid
from .frontmatter import doc_uid_do_meta


def metadados_origem(meta: dict, origem: Path, origem_sha256: str, *, novo: bool) -> dict:
    """Identidade e origem de um Markdown convertido.

    Um documento novo nasce com `doc_uid` e liga-se ao ficheiro de origem por
    nome, tamanho e SHA-256 (`fonte-original`), sem caminho absoluto. Um
    documento existente conserva o seu `doc_uid`, se tiver, e o campo `fonte`
    histórico mantém o comportamento anterior: nada é inscrito ou reescrito
    retroativamente.
    """
    meta = dict(meta)
    if novo:
        meta.pop(CAMPO_UID, None)
        meta = {CAMPO_UID: novo_doc_uid(), **meta}
    if isinstance(meta.get("fonte"), str):
        meta["fonte"] = str(origem.resolve())
    else:
        meta.pop("fonte", None)
        meta["fonte-original"] = {"nome": origem.name, "bytes": origem.stat().st_size,
                                  "sha256": origem_sha256}
    return meta


def uid_para_destino(destino: Path) -> str | None:
    """doc_uid a usar ao (re)publicar `destino`, ou None para não inscrever.

    Destino inexistente: identidade nova. Destino com doc_uid: o mesmo.
    Destino histórico sem doc_uid: None (não se inscreve retroativamente).
    """
    if not destino.exists():
        return novo_doc_uid()
    meta, _ = extrair_frontmatter(destino.read_text(encoding="utf-8"))
    uid, erro = doc_uid_do_meta(meta if isinstance(meta, dict) else {})
    if erro:
        raise ValueError(f"{destino.name}: {erro}")
    return uid


def com_doc_uid(conteudo: str, uid: str | None) -> str:
    """Coloca `doc_uid` no início do frontmatter de um conteúdo gerado."""
    if uid is None:
        return conteudo
    meta, corpo = extrair_frontmatter(conteudo, strip_corpo=False)
    if meta.get(CAMPO_UID) == uid:
        return conteudo
    meta = {CAMPO_UID: uid, **{k: v for k, v in meta.items() if k != CAMPO_UID}}
    return f"---\n{renderizar_frontmatter(meta)}\n---\n{corpo}"
