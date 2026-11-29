#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$DIR/../.." && pwd)"

# Use o mesmo ambiente para o menu e os subprocessos Python.
if [[ -n "${RATO_PYTHON:-}" ]]; then
  PYTHON="$RATO_PYTHON"
elif [[ -n "${VIRTUAL_ENV:-}" && -x "$VIRTUAL_ENV/bin/python" ]]; then
  PYTHON="$VIRTUAL_ENV/bin/python"
elif [[ -x "$ROOT/.venv/bin/python" ]]; then
  PYTHON="$ROOT/.venv/bin/python"
else
  PYTHON="python3"
fi

IDIOMA="${RATO_IDIOMA:-en}"
ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --idioma)
      if [[ $# -lt 2 ]]; then
        echo "Missing value for --idioma (use 'en' or 'pt')." >&2
        exit 2
      fi
      IDIOMA="$2"
      shift 2
      ;;
    --idioma=*)
      IDIOMA="${1#--idioma=}"
      shift
      ;;
    *)
      ARGS+=("$1")
      shift
      ;;
  esac
done

case "$IDIOMA" in
  en|pt) ;;
  *)
    echo "Unsupported language: $IDIOMA (use 'en' or 'pt')." >&2
    exit 2
    ;;
esac

export RATO_IDIOMA="$IDIOMA"

if [[ ${#ARGS[@]} -eq 0 || "${ARGS[0]}" == "toca" ]]; then
  cd "$ROOT"
  exec "$PYTHON" "$DIR/rato_toca.py" --idioma "$RATO_IDIOMA"
fi

cmd="${ARGS[0]}"
REST=("${ARGS[@]:1}")

case "$cmd" in
  ajuda|help|-h|--help)
    if [[ "$RATO_IDIOMA" == "pt" ]]; then
      cat <<EOF
Uso:
  ./rato/scripts/rato.sh [--idioma pt|en] toca
  ./rato/scripts/rato.sh [--idioma pt|en] converter ARGS...
  ./rato/scripts/rato.sh [--idioma pt|en] limpar ARGS...
  ./rato/scripts/rato.sh [--idioma pt|en] catalogar ARGS...
  ./rato/scripts/rato.sh [--idioma pt|en] roer ARGS...
  ./rato/scripts/rato.sh [--idioma pt|en] escavar ARGS...
  ./rato/scripts/rato.sh [--idioma pt|en] farejar ARGS...
  ./rato/scripts/rato.sh [--idioma pt|en] farejar atualizar-conceitos --listar
  ./rato/scripts/rato.sh [--idioma pt|en] digerir ARGS...

Sem argumentos, abre a Toca interativa (idioma atual: $RATO_IDIOMA).
EOF
    else
      cat <<EOF
Usage:
  ./rato/scripts/rato.sh [--idioma en|pt] toca
  ./rato/scripts/rato.sh [--idioma en|pt] converter ARGS...
  ./rato/scripts/rato.sh [--idioma en|pt] limpar ARGS...
  ./rato/scripts/rato.sh [--idioma en|pt] catalogar ARGS...
  ./rato/scripts/rato.sh [--idioma en|pt] roer ARGS...
  ./rato/scripts/rato.sh [--idioma en|pt] escavar ARGS...
  ./rato/scripts/rato.sh [--idioma en|pt] farejar ARGS...
  ./rato/scripts/rato.sh [--idioma en|pt] farejar atualizar-conceitos --listar
  ./rato/scripts/rato.sh [--idioma en|pt] digerir ARGS...

Without arguments, opens the interactive Toca (current language: $RATO_IDIOMA).
EOF
    fi
    ;;
  converter)
    exec "$PYTHON" "$DIR/converter.py" "${REST[@]}"
    ;;
  limpar)
    exec "$PYTHON" "$DIR/limpar.py" "${REST[@]}"
    ;;
  catalogar)
    exec "$PYTHON" "$DIR/catalogar.py" "${REST[@]}"
    ;;
  roer)
    exec "$PYTHON" "$DIR/roer.py" "${REST[@]}"
    ;;
  escavar)
    exec "$PYTHON" "$DIR/escavar.py" "${REST[@]}"
    ;;
  farejar)
    exec "$PYTHON" "$DIR/farejar.py" "${REST[@]}"
    ;;
  digerir)
    exec "$PYTHON" "$DIR/digerir.py" "${REST[@]}"
    ;;
  *)
    if [[ "$RATO_IDIOMA" == "pt" ]]; then
      echo "Comando desconhecido: $cmd" >&2
      echo "Use: ./rato/scripts/rato.sh ajuda" >&2
    else
      echo "Unknown command: $cmd" >&2
      echo "Use: ./rato/scripts/rato.sh help" >&2
    fi
    exit 2
    ;;
esac
