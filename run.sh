#!/bin/bash
# Start RemoteVault from source (run setup.sh once first).
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then echo "Run ./setup.sh first."; exit 1; fi
exec .venv/bin/python main.py "$@"
