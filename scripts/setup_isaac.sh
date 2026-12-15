#!/usr/bin/env bash
# Run from a fresh Linux Bash shell with the four simulator roots exported.
set -e
flags=(--disable-pip-version-check --timeout 90 --retries 3)
if [[ ${1-} == --wheelhouse && $# == 2 && -d $2 ]]; then
    flags+=(--no-index --find-links "$(cd -- "$2" && pwd -P)")
elif (( $# )); then
    echo 'Usage: bash scripts/setup_isaac.sh [--wheelhouse DIRECTORY]' >&2
    exit 2
fi
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
source scripts/activate_isaac.sh --check-roots

kit_python="$ISAAC_PATH/kit/python/bin/python3"
unset PYTHONPATH PYTHONHOME PYTHONEXE PIP_TARGET PIP_PREFIX PIP_USER
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
"$kit_python" -c 'import sys
if sys.version_info[:2] != (3, 10):
    sys.exit("Expected standalone Isaac Sim 4.5 with Kit Python 3.10")'

# Resume only an unfinished installation made here with this Kit interpreter.
marker=.venv-isaac/.robotouch-installing
if mkdir .venv-isaac 2>/dev/null; then
    printf '%s\n' "$kit_python" > "$marker"
elif [[ -L .venv-isaac || ! -f $marker || -L $marker || $(<"$marker") != "$kit_python" ]]; then
    echo 'Existing .venv-isaac left untouched. For an installed environment, source scripts/activate_isaac.sh.' >&2
    exit 1
else
    echo 'Resuming the interrupted RoboTouch installation.'
fi
"$kit_python" -m venv .venv-isaac
.venv-isaac/bin/python -m pip --isolated install "${flags[@]}" --upgrade pip==25.3

# Let pip reuse matching packages from Kit, including its bundled NumPy.
source scripts/activate_isaac.sh --install
.venv-isaac/bin/python -m pip --isolated install "${flags[@]}" -e . numpy==1.26.0 typing-extensions==4.16.0
rm -- "$marker"
echo 'To use RoboTouch in your current shell, run: source scripts/activate_isaac.sh'
