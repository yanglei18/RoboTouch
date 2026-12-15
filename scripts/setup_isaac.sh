#!/usr/bin/env bash
# Run from a fresh Linux Bash shell with the four simulator roots exported.
set -e
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
source scripts/activate_isaac.sh --check-roots

kit_python="$ISAAC_PATH/kit/python/bin/python3"
unset PYTHONPATH PYTHONHOME PYTHONEXE PIP_TARGET PIP_PREFIX PIP_USER
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
"$kit_python" -c 'import sys
if sys.version_info[:2] != (3, 10):
    sys.exit("Expected standalone Isaac Sim 4.5 with Kit Python 3.10")'

# Never clear or reuse an existing environment.
if ! mkdir .venv-isaac; then
    echo 'Setup requires a new .venv-isaac. For an installed environment, source scripts/activate_isaac.sh.' >&2
    exit 1
fi
"$kit_python" -m venv .venv-isaac
.venv-isaac/bin/python -m pip --isolated install --upgrade pip==25.3

# Let pip reuse matching packages from Kit, including its bundled NumPy.
source scripts/activate_isaac.sh --install
.venv-isaac/bin/python -m pip --isolated install -e . numpy==1.26.0 typing-extensions==4.16.0
echo 'To use RoboTouch in your current shell, run: source scripts/activate_isaac.sh'
