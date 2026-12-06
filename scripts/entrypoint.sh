#!/bin/sh
# demo (default): invariant test suite -> price the sample book -> quick benchmark
# up: the demo, then the web UI + REST API on port 8000 (Ctrl+C stops it)
set -e
cmd="${1:-demo}"
[ $# -gt 0 ] && shift

demo() {
  echo "== 1/3  invariant and unit test suite =="
  python -m pytest -q -p no:cacheprovider
  echo
  echo "== 2/3  price the sample book end-to-end =="
  python -m bondora run --data data --out out "$@"
  echo
  echo "== 3/3  latency / throughput benchmark =="
  python -m bondora bench --quick --out out
}

serve() {
  echo
  echo "== web workbench: open http://localhost:8000 (API docs at /docs). Ctrl+C to stop =="
  exec python -m bondora serve --host 0.0.0.0 --port 8000 "$@"
}

case "$cmd" in
  demo)  demo "$@" ;;
  up)    demo; serve "$@" ;;
  test)  exec python -m pytest -q -p no:cacheprovider "$@" ;;
  run)   exec python -m bondora run --data data --out out "$@" ;;
  bench) exec python -m bondora bench --out out "$@" ;;
  serve) serve "$@" ;;
  *)     exec python -m bondora "$cmd" "$@" ;;
esac
