# Experiment 02 — Interrupted Interpretation

## Objective

Demonstrate how O Rato handles a structural contract failure during generation, preserves diagnostics and previously validated stages, and resumes cleanly without regenerating valid readings.

## Procedure

1. **First run (simulated structural failure):** `leitura_0001` and `leitura_0002` succeed and persist canonical records, while `ficha_final` returns an invalid JSON payload (`movimento_geral` as a string instead of a structured array). `roer.processar_documento` rejects the invalid output and finishes with `INCOMPLETO`.
2. **Second run (resume):** With `ficha_final` returning a schema-compliant payload, `roer.processar_documento` reuses the canonical records for `leitura_0001` and `leitura_0002` (never re-calling the model for them) and executes only `ficha_final`, completing with `status: "ok"`.

## Reproduction

```bash
PYTHONPATH=rato/scripts .venv/bin/python examples/02-interrupted-interpretation/run.py
# Or inspect artifacts in a new or empty directory:
PYTHONPATH=rato/scripts .venv/bin/python examples/02-interrupted-interpretation/run.py --workdir /tmp/rato-exp02
```

## Inspecting Artifacts (`--workdir /tmp/rato-exp02`)

- `fichas/leituras-brutas/diagnosticos/*.json`: Preserved rejected responses and structural validation errors from the failed `ficha_final` attempts.
- `fichas/leituras-brutas/geracoes-canonicas/*.json`: Validated canonical records preserved across the interruption.
- `fichas/fichas-finais/FICHA_*.md`: Final research note published after resume.

## Limitations

Rejection and recovery are simulated using deterministic payloads to verify structural validation and resume mechanics offline.
