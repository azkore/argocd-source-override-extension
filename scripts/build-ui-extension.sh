#!/bin/sh
# Concatenate ui-extension/src/*.js (in filename order) into a single bundle.
# The files share one IIFE scope: 00-bootstrap.js opens it, 90-register.js
# closes it. No transpile step — source is plain ES5-ish + React.createElement.
set -eu

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SRC_DIR="${ROOT_DIR}/ui-extension/src"
OUT_FILE="${1:-${ROOT_DIR}/ui-extension/dist/extension-source-override.js}"

mkdir -p "$(dirname "${OUT_FILE}")"
: > "${OUT_FILE}"

for file in "${SRC_DIR}"/*.js; do
  cat "${file}" >> "${OUT_FILE}"
  printf '\n' >> "${OUT_FILE}"
done
