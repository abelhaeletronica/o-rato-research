#!/usr/bin/env python3
"""Offline example using only synthetic sources and simulated inference."""
from pathlib import Path
import sys
import json
import tempfile
import argparse
import contextlib
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "examples"))
import _support as support

def run(workdir):
    import sqlite3
    import farejar
    from arrumar_vetorial import planejar_flexivel, substituir_documental
    axes = {"notes_earth.md": [0.92,0.35,0.05], "notes_clay_collective.md": [0.85,0.52,0.05],
            "notes_masonry_ledger.md": [0.05,0.10,0.99]}
    query = [0.90,0.43,0.05]+[0.0]*1021
    with contextlib.chdir(workdir):
        sources = support.library(workdir, Path(__file__).parent / "source")
        db = workdir/"rato/biblioteca_referencias.sqlite"
        folder = workdir/".embeddings-documentais"
        for source in sources:
            plan = planejar_flexivel(workdir, db, source)
            vector = axes[source.name]+[0.0]*1021
            substituir_documental(plan, workdir, lambda _: vector, armazenamento=folder)
        with sqlite3.connect(db) as conn:
            conn.row_factory = sqlite3.Row
            lexical = farejar.buscar_textual(conn, "rammed earth", 3)
            semantic = farejar.buscar_semantica_documental_jsonl(
                folder,"rammed earth",3,raiz=workdir,conn=conn,vetor_consulta=query,filtrar_habituais=True)
        assert lexical and semantic
        assert all(r["politica"].startswith("documental:150-500-900:") for r in semantic)
        assert all(r["arquivo_jsonl"].endswith("-flexivel-v1.jsonl") for r in semantic)
        return dict(lexical=[r["caminho"] for r in lexical],semantic=[r["caminho"] for r in semantic],
                    vector_dimensions=1024, overlap=0, network="disabled", embeddings="handcrafted synthetic")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workdir", type=Path)
    args = parser.parse_args()
    if args.workdir:
        if args.workdir.exists() and any(args.workdir.iterdir()):
            parser.error("--workdir must be new or empty")
        args.workdir.mkdir(parents=True, exist_ok=True)
        result = run(args.workdir.resolve())
    else:
        with tempfile.TemporaryDirectory() as tmp:
            result = run(Path(tmp).resolve())
    print(json.dumps(result, indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
