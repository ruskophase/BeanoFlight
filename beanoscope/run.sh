#!/usr/bin/env bash
set -eu
base="$(cd "$(dirname "$0")" && pwd)"
export PYTHONPATH="$base:$base/../src:$base/../../BeanoFastCap/src${PYTHONPATH:+:$PYTHONPATH}"
python="${BEANOSCOPE_PYTHON:-$base/../.venv/bin/python}"
case "${1:-}" in
  examples) shift; exec "$python" "$base/examples.py" "$@" ;;
  status) exec "$python" "$base/status.py" ;;
  test) shift; exec "$python" -m unittest discover -s "$base/tests" -v "$@" ;;
  *) exec "$python" "$base/app.py" "$@" ;;
esac
