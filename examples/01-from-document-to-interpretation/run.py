#!/usr/bin/env python3
"""Experiment 01: From document to interpretation (offline, simulated responses)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "rato" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

os.environ.setdefault("RATO_IDIOMA", "en")

import contratos_roer  # noqa: E402
import roer  # noqa: E402


def _block_network(*_args, **_kwargs):
    raise RuntimeError("Network access is blocked in offline reproducible examples.")


def _simulated_generate(*_args, **kwargs):
    etapa = kwargs.get("etapa", "")
    prompt = kwargs.get("prompt", "") or (str(_args[2]) if len(_args) > 2 else "")
    if etapa.startswith("leitura") or "natureza_do_trecho" in prompt:
        obj = {
            "natureza_do_trecho": "textual",
            "movimento": "Describes how material traces and collective labor co-produce archival knowledge.",
            "conceitos_estruturantes": ["material memory", "collective practice"],
            "zonas_densas": ["Technical knowledge circulates through tools, seams, and tactile naming."],
            "referencias": ["Synthetic Research Fixture"],
            "palavras_chave": ["earthwork", "memory", "repair"],
        }
    elif etapa.startswith("sintese"):
        grupo = [4] if etapa.endswith("g2") else [1, 2, 3]
        item = {"texto": "Intermediate synthesis across material layers and oral naming.", "partes_referidas": [grupo[0]]}
        obj = {campo: [item] for campo in contratos_roer.CAMPOS_SINTESE}
        obj.update(partes_declaradas=grupo, palavras_chave=["earthwork", "memory"])
    else:
        item = {"texto": "Earthen walls preserve maintenance cycles and practical epistemology [Parte 1].", "partes_referidas": [1]}
        obj = {campo: [item] for campo in contratos_roer.CAMPOS_FICHA}
        obj["palavras_chave_finais"] = ["earthwork", "material-memory", "repair"]
    return json.dumps(obj, ensure_ascii=False), {"done": True, "done_reason": "stop"}


def run_experiment(workdir: Path) -> dict:
    socket.socket.connect = _block_network
    source_src = Path(__file__).resolve().parent / "source" / "collective_earthwork_memory.md"
    source_dir = workdir / "textos roidos"
    source_dir.mkdir(parents=True, exist_ok=True)
    source_file = source_dir / source_src.name
    shutil.copy2(source_src, source_file)

    fichas_dir = workdir / "fichas" / "fichas-finais"
    leituras_dir = workdir / "fichas" / "leituras-brutas"
    emb_dir = workdir / ".embeddings"
    sqlite_db = workdir / "rato" / "biblioteca_referencias.sqlite"
    cache_dir = workdir / ".cache_indexador"

    calls: list[str] = []

    def tracking_generate(*args, **kwargs):
        calls.append(kwargs.get("etapa", "unknown"))
        return _simulated_generate(*args, **kwargs)

    with (
        patch.object(roer, "CACHE_DIR", cache_dir),
        patch.object(roer, "chamar_embeddings", side_effect=lambda textos, *_a: [[0.1, 0.9]] * len(textos)),
        patch("fluxo_estruturado_roer.gerar", side_effect=tracking_generate),
    ):
        result = roer.processar_documento(
            source_file,
            fichas_dir,
            leituras_dir,
            modelo="qwen3.5:9b",
            pasta_embeddings=emb_dir,
            modelo_embedding="bge-m3",
            gerar_embeddings=True,
            sqlite_busca_path=sqlite_db,
            indexar_sqlite=True,
            modo="completo",
            chunk_palavras=90,
            chunk_sobreposicao=15,
            formato_saida="json",
        )

    canonical = sorted(workdir.rglob("geracoes-canonicas/**/*.json"))
    inventories = sorted(workdir.rglob("inventarios-documentais/**/*.json"))
    return {
        "status": result.get("status"),
        "stages_called": calls,
        "leitura_files": [p.name for p in sorted(leituras_dir.glob("LEITURA_*.md"))],
        "ficha_files": [p.name for p in sorted(fichas_dir.glob("FICHA_*.md"))],
        "canonical_records": len(canonical),
        "inventories": len(inventories),
        "sqlite_exists": sqlite_db.exists(),
    }


def validar_criterios(summary: dict) -> bool:
    return (
        summary.get("status") == "ok"
        and summary.get("stages_called")
        == [
            "leitura_0001",
            "leitura_0002",
            "leitura_0003",
            "leitura_0004",
            "sintese_r1_g1",
            "sintese_r1_g2",
            "ficha_final",
        ]
        and summary.get("leitura_files") == ["LEITURA_collective_earthwork_memory.md"]
        and summary.get("ficha_files") == ["FICHA_collective_earthwork_memory.md"]
        and summary.get("canonical_records") == 7
        and summary.get("inventories") == 1
        and summary.get("sqlite_exists") is True
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Experiment 01 (offline, simulated).")
    parser.add_argument("--workdir", type=Path, default=None, help="Optional empty or new output directory.")
    args = parser.parse_args()

    if args.workdir:
        if args.workdir.exists() and any(args.workdir.iterdir()):
            raise SystemExit(f"--workdir must be a new or empty directory: {args.workdir}")
        args.workdir.mkdir(parents=True, exist_ok=True)
        summary = run_experiment(args.workdir)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            summary = run_experiment(Path(tmp))
            print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0 if validar_criterios(summary) else 1


if __name__ == "__main__":
    raise SystemExit(main())
