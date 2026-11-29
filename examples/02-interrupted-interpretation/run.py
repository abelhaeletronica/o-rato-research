#!/usr/bin/env python3
"""Experiment 02: Interrupted interpretation, structural rejection, and resume."""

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


def _valid_leitura() -> dict:
    return {
        "natureza_do_trecho": "textual",
        "movimento": "Examines how shared benches and broken pieces transmit repair knowledge.",
        "conceitos_estruturantes": ["tool memory", "collective repair"],
        "zonas_densas": ["Broken pieces remain on the shelf as diagnostic references."],
        "referencias": ["Synthetic Research Fixture"],
        "palavras_chave": ["repair", "workshop", "memory"],
    }


def _valid_ficha() -> dict:
    item = {"texto": "Shared repair practices encode memory in tools and diagnostic fragments [Parte 1].", "partes_referidas": [1]}
    obj = {campo: [item] for campo in contratos_roer.CAMPOS_FICHA}
    obj["palavras_chave_finais"] = ["repair", "workshop", "memory"]
    return obj


def run_experiment(workdir: Path) -> dict:
    socket.socket.connect = _block_network
    source_src = Path(__file__).resolve().parent / "source" / "collective_repair_workshop.md"
    source_dir = workdir / "textos roidos"
    source_dir.mkdir(parents=True, exist_ok=True)
    source_file = source_dir / source_src.name
    shutil.copy2(source_src, source_file)

    fichas_dir = workdir / "fichas" / "fichas-finais"
    leituras_dir = workdir / "fichas" / "leituras-brutas"
    emb_dir = workdir / ".embeddings"
    sqlite_db = workdir / "rato" / "biblioteca_referencias.sqlite"
    cache_dir = workdir / ".cache_indexador"

    run1_calls: list[str] = []

    def failing_ficha(_provedor, _modelo, _prompt, *_args, **kwargs):
        etapa = kwargs.get("etapa", "")
        run1_calls.append(etapa)
        if etapa.startswith("leitura"):
            return json.dumps(_valid_leitura(), ensure_ascii=False), {"done": True, "done_reason": "stop"}
        # Deliberately invalid contract: movimento_geral must be a list of items, not a string
        invalid_ficha = {"movimento_geral": "Invalid scalar instead of structured array."}
        return json.dumps(invalid_ficha, ensure_ascii=False), {"done": True, "done_reason": "stop"}

    with (
        patch.object(roer, "CACHE_DIR", cache_dir),
        patch("fluxo_estruturado_roer.gerar", side_effect=failing_ficha),
    ):
        first_result = roer.processar_documento(
            source_file,
            fichas_dir,
            leituras_dir,
            modelo="qwen3.5:9b",
            pasta_embeddings=emb_dir,
            modelo_embedding="bge-m3",
            gerar_embeddings=False,
            sqlite_busca_path=sqlite_db,
            indexar_sqlite=False,
            modo="completo",
            chunk_palavras=55,
            chunk_sobreposicao=10,
            formato_saida="json",
        )

    diagnostics = sorted(workdir.rglob("diagnosticos/**/*.json"))
    canonical_after_fail = sorted(workdir.rglob("geracoes-canonicas/**/*.json"))

    run2_calls: list[str] = []

    def fixed_ficha(_provedor, _modelo, _prompt, *_args, **kwargs):
        etapa = kwargs.get("etapa", "")
        run2_calls.append(etapa)
        if etapa.startswith("leitura"):
            return json.dumps(_valid_leitura(), ensure_ascii=False), {"done": True, "done_reason": "stop"}
        return json.dumps(_valid_ficha(), ensure_ascii=False), {"done": True, "done_reason": "stop"}

    with (
        patch.object(roer, "CACHE_DIR", cache_dir),
        patch("fluxo_estruturado_roer.gerar", side_effect=fixed_ficha),
    ):
        resumed_result = roer.processar_documento(
            source_file,
            fichas_dir,
            leituras_dir,
            modelo="qwen3.5:9b",
            pasta_embeddings=emb_dir,
            modelo_embedding="bge-m3",
            gerar_embeddings=False,
            sqlite_busca_path=sqlite_db,
            indexar_sqlite=False,
            modo="completo",
            chunk_palavras=55,
            chunk_sobreposicao=10,
            formato_saida="json",
        )

    diagnostics_text = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in diagnostics)
    return {
        "first_run_status": first_result.get("status"),
        "first_run_calls": run1_calls,
        "diagnostics_created": len(diagnostics),
        "diagnostic_has_expected_cause": "rastros_preservados" in diagnostics_text,
        "canonical_preserved_after_fail": len(canonical_after_fail),
        "resumed_run_status": resumed_result.get("status"),
        "resumed_run_calls": run2_calls,
        "ficha_published": [p.name for p in sorted(fichas_dir.glob("FICHA_*.md"))],
    }


def validar_criterios(summary: dict) -> bool:
    return (
        "'rastros_preservados' is a required property" in str(summary.get("first_run_status", ""))
        and summary.get("first_run_calls") == ["leitura_0001", "leitura_0002", "ficha_final"]
        and summary.get("diagnostics_created", 0) >= 1
        and summary.get("diagnostic_has_expected_cause") is True
        and summary.get("canonical_preserved_after_fail") == 3
        and summary.get("resumed_run_status") == "ok"
        and summary.get("resumed_run_calls") == ["ficha_final"]
        and summary.get("ficha_published") == ["FICHA_collective_repair_workshop.md"]
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Experiment 02 (offline, simulated).")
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
