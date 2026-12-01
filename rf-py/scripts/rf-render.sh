#!/usr/bin/env bash
set -euo pipefail

# rf-render.sh
#
# Single-file Mustache renderer:
#
#   rf-render.sh [-c context.json] <template.mustache> <out-file>
#
# Renders <template.mustache> into <out-file> using JSON context either from:
#   - the file given with -c/--context, or
#   - stdin (if -c is omitted).
#
# Environment:
#   MUSTACHE_CMD   Name/path of the mustache CLI (default: "mustache").

MUSTACHE_CMD="${MUSTACHE_CMD:-mustache}"

usage() {
  cat >&2 <<EOF
Usage:
  rf-render.sh [-c context.json] <template.mustache> <out-file>

Renders one Mustache template into a single output file.

Context:
  - -c/--context <file>  → use JSON from that file
  - no -c and JSON piped on stdin → use JSON from stdin

Environment:
  MUSTACHE_CMD   Mustache CLI to use (default: "mustache").
EOF
  exit 1
}

have() {
  command -v "$1" >/dev/null 2>&1
}

if ! have "$MUSTACHE_CMD"; then
  echo "ERROR: Mustache CLI '$MUSTACHE_CMD' not found in PATH." >&2
  echo "Set MUSTACHE_CMD or install a 'mustache' command." >&2
  exit 1
fi

CTX_FILE=""
POSITIONALS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    -c|--context)
      CTX_FILE="$2"
      shift 2
      ;;
    -h|--help)
      usage
      ;;
    -*)
      echo "ERROR: unknown option: $1" >&2
      usage
      ;;
    *)
      POSITIONALS+=("$1")
      shift
      ;;
  esac
done

set -- "${POSITIONALS[@]}"

if [[ $# -ne 2 ]]; then
  echo "ERROR: rf-render.sh requires <template.mustache> and <out-file>" >&2
  usage
fi

TEMPLATE="$1"
OUT="$2"

if [[ -d "$TEMPLATE" ]]; then
    TEMPLATE="$TEMPLATE/flake.nix.mustache"
fi
if [[ ! -f "$TEMPLATE" ]]; then
  echo "ERROR: template file not found: $TEMPLATE" >&2
  exit 1
fi

# -------------------------------------------------------------------
# Context loading
# -------------------------------------------------------------------

JSON_CONTENT=""

if [[ -n "$CTX_FILE" ]]; then
  if [[ ! -f "$CTX_FILE" ]]; then
    echo "ERROR: context file not found: $CTX_FILE" >&2
    exit 1
  fi
else
  # Read JSON from stdin (once), but only if stdin is not a TTY.
  if [ -t 0 ]; then
    echo "ERROR: no context file given and stdin is a TTY; nothing to read for JSON context." >&2
    echo "Hint: either pass -c context.json or pipe JSON into rf-render.sh." >&2
    exit 1
  fi
  JSON_CONTENT="$(cat)"
fi

mkdir -p "$(dirname "$OUT")"

if [[ -n "$CTX_FILE" ]]; then
  # Mustache CLI with data file + template file
  "$MUSTACHE_CMD" "$CTX_FILE" "$TEMPLATE" >"$OUT"
else
  # JSON from stdin for this call
  printf '%s\n' "$JSON_CONTENT" | "$MUSTACHE_CMD" "$TEMPLATE" >"$OUT"
fi
