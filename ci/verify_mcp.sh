#!/usr/bin/env bash
# Run this in the disposable environment containing the three candidate wheels.
set -euo pipefail
python -m pip --isolated --disable-pip-version-check install --only-binary=:all: \
    'mcp @ https://files.pythonhosted.org/packages/d5/76/065b985741857b145f8b3bec92548f39ae1781d52f58e21c583c5a34ca46/mcp-2.4.1-py3-none-any.whl#sha256=172d0b4eca9ec477363d66482792d4f94fffed40d63983403bf4ed9d179f0681'
python -m pip check
python -B ci/mcp_smoke.py
