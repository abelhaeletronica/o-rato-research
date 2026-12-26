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
    with contextlib.chdir(workdir):
        source, = support.library(workdir, Path(__file__).parent / "source")
        calls = []
        def generate(*a, **k):
            calls.append(k.get("etapa"))
            return support.simulated_reading(*a, **k)
        with patch("fluxo_estruturado_roer.gerar", side_effect=generate):
            result = support.read(source, workdir)
        readings = list((workdir/"fichas/leituras-brutas").glob("LEITURA_*.md"))
        records = list((workdir/"fichas/geracoes-canonicas").rglob("*.json"))
        assert result["status"].startswith("ok") and readings and records and calls
        return dict(status=result["status"], reading_parts=len(calls), canonical_records=len(records),
                    approved_source=source.name, network="disabled", inference="simulated")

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
