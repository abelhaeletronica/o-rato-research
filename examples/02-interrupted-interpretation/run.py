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
        first_calls, resumed_calls = [], []
        def interrupted(*a, **k):
            first_calls.append(k.get("etapa"))
            if len(first_calls) == 2:
                raise RuntimeError("Simulated interruption")
            return support.simulated_reading(*a, **k)
        with patch("fluxo_estruturado_roer.gerar", side_effect=interrupted):
            first = support.read(source, workdir)
        def resumed(*a, **k):
            resumed_calls.append(k.get("etapa"))
            return support.simulated_reading(*a, **k)
        with patch("fluxo_estruturado_roer.gerar", side_effect=resumed):
            final = support.read(source, workdir)
        assert not first["status"].startswith("ok") and final["status"].startswith("ok")
        assert "leitura_0001" not in resumed_calls and resumed_calls
        return dict(first_status=first["status"], final_status=final["status"],
                    reused_first_reading=True, resumed_parts=len(resumed_calls),
                    network="disabled", inference="simulated")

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
