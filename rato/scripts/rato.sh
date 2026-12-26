#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$DIR/../.." && pwd)"

# Use o mesmo ambiente para o menu e os subprocessos Python.
if [[ -n "${RATO_PYTHON:-}" ]]; then
  PYTHON="$RATO_PYTHON"
elif [[ -n "${VIRTUAL_ENV:-}" ]]; then
  PYTHON="$VIRTUAL_ENV/bin/python"
else
  PYTHON="$HOME/.venvs/o-rato/bin/python"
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

verificar_python() {
  local alvo="$1"
  local modulos="yaml,rich"
  local reqs="rato/scripts/requirements-roer.txt"

  case "$alvo" in
    converter)
      modulos="yaml,pypdf,fontTools,pypdfium2,PIL"
      reqs="rato/scripts/requirements-roer.txt + rato/scripts/requirements-pdf.txt"
      ;;
    limpar|catalogar)
      modulos="yaml"
      reqs="rato/scripts/requirements-roer.txt"
      ;;
  esac

  if [[ "$PYTHON" == */* ]]; then
    if [[ ! -x "$PYTHON" ]]; then
      if [[ "$PYTHON" == "$HOME/.venvs/o-rato/bin/python" ]]; then
        echo "Ambiente dedicado do Rato indisponível: $PYTHON" >&2
        echo "Crie-o conforme rato/scripts/README.md ou defina RATO_PYTHON explicitamente." >&2
        exit 2
      fi
      if [[ "$RATO_IDIOMA" == "pt" ]]; then
        echo "Interpretador Python indisponível: $PYTHON" >&2
        echo "Defina RATO_PYTHON, ative um ambiente virtual (VIRTUAL_ENV) ou crie .venv na raiz." >&2
      else
        echo "Python interpreter unavailable: $PYTHON" >&2
        echo "Set RATO_PYTHON, activate a virtual environment (VIRTUAL_ENV), or create .venv at the repo root." >&2
      fi
      exit 2
    fi
  elif ! command -v "$PYTHON" >/dev/null 2>&1; then
    if [[ "$RATO_IDIOMA" == "pt" ]]; then
      echo "Interpretador Python não encontrado no PATH: $PYTHON" >&2
      echo "Defina RATO_PYTHON, ative um ambiente virtual (VIRTUAL_ENV) ou crie .venv na raiz." >&2
    else
      echo "Python interpreter not found in PATH: $PYTHON" >&2
      echo "Set RATO_PYTHON, activate a virtual environment (VIRTUAL_ENV), or create .venv at the repo root." >&2
    fi
    exit 2
  fi

  local diagnostico
   if ! diagnostico="$("$PYTHON" -c "import importlib.util, sys; req = '$modulos'.split(','); faltando = [m for m in req if importlib.util.find_spec(m) is None]; print(sys.executable); print(','.join(faltando)); sys.exit(1 if faltando else 0)")"; then
    local exe faltando
    exe="$(printf '%s\n' "$diagnostico" | sed -n '1p')"
    faltando="$(printf '%s\n' "$diagnostico" | sed -n '2p')"
    [[ -n "$exe" ]] || exe="$PYTHON"
    if [[ "$RATO_IDIOMA" == "pt" ]]; then
      echo "Ambiente Python incompatível para '$alvo': $exe" >&2
      [[ -n "$faltando" ]] && echo "Módulos ausentes: $faltando" >&2
      echo "Recuperação: defina RATO_PYTHON=/caminho/para/venv/bin/python, ative um virtualenv (VIRTUAL_ENV) ou crie .venv na raiz e instale $reqs." >&2
    else
      echo "Incompatible Python environment for '$alvo': $exe" >&2
      [[ -n "$faltando" ]] && echo "Missing modules: $faltando" >&2
      echo "Recovery: set RATO_PYTHON=/path/to/venv/bin/python, activate a virtualenv (VIRTUAL_ENV), or create .venv at the repo root and install $reqs." >&2
    fi
    exit 2
  fi
}

if [[ ${#ARGS[@]} -eq 0 || "${ARGS[0]}" == "toca" ]]; then
  verificar_python "toca"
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
    verificar_python "converter"
    exec "$PYTHON" "$DIR/converter.py" "${REST[@]}"
    ;;
  limpar)
    verificar_python "limpar"
    exec "$PYTHON" "$DIR/limpar.py" "${REST[@]}"
    ;;
  catalogar)
    verificar_python "catalogar"
    exec "$PYTHON" "$DIR/catalogar.py" "${REST[@]}"
    ;;
  roer)
    verificar_python "roer"
    exec "$PYTHON" "$DIR/roer.py" "${REST[@]}"
    ;;
  escavar)
    verificar_python "escavar"
    exec "$PYTHON" "$DIR/escavar.py" "${REST[@]}"
    ;;
  farejar)
    verificar_python "farejar"
    exec "$PYTHON" "$DIR/farejar.py" "${REST[@]}"
    ;;
  digerir)
    verificar_python "digerir"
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
