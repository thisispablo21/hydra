#!/bin/bash

set -e

command -v agy >/dev/null 2>&1 || exit 0

# A failed agy-setup may have refused before writing anything; the policy pull
# must not then wire hooks.json on its own.
if ! python -m hydra_cli agy-setup; then
    echo "  agy setup failed; agy policy hooks not pulled" >&2
    exit 0
fi
python -m hydra_cli hooks pull --harness antigravity-cli || true
echo "  agy hooks: $HOME/.gemini/config/hooks.json"
