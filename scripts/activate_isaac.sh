#!/usr/bin/env bash
# Source in a fresh Bash shell. GPU selection and task assets belong to the caller.
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    echo 'Run source scripts/activate_isaac.sh' >&2
    exit 1
fi

_robotouch_activate_isaac() {
    local name pkg venv mode=${1-}
    set --
    if [[ $OSTYPE != linux* ]]; then
        echo 'Standalone Isaac Sim 4.5 requires Linux for this setup.' >&2
        return 1
    fi
    for name in ISAAC_PATH ISAACLAB_ROOT CUROBO_ROOT UNIVTAC_ROOT; do
        if [[ ${!name-} != /* || ! -d ${!name-} ]]; then
            echo "Export $name as an absolute path to an existing directory." >&2
            return 1
        fi
    done
    if [[ ! -x $ISAAC_PATH/kit/python/bin/python3 || ! -r $ISAAC_PATH/setup_python_env.sh ||
          ! -r $ISAAC_PATH/kit/libcarb.so || ! -d $CUROBO_ROOT/src ||
          ! -d $ISAACLAB_ROOT/source || ! -d $UNIVTAC_ROOT/third_party/TacEx/source ]]; then
        echo 'Check the standalone Isaac Sim, Isaac Lab, cuRobo and UniVTAC/TacEx installations.' >&2
        return 1
    fi
    [[ $mode == --check-roots ]] && return 0

    venv="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)/.venv-isaac"
    if [[ $mode != --install && -f $venv/.robotouch-installing ]]; then
        echo 'Installation is incomplete. Rerun bash scripts/setup_isaac.sh to resume.' >&2
        return 1
    fi
    if [[ ! -r $venv/bin/activate || ! -x $venv/bin/python ]]; then
        echo 'Run bash scripts/setup_isaac.sh first.' >&2
        return 1
    fi
    unset PYTHONPATH PYTHONHOME PYTHONEXE
    export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
    source "$venv/bin/activate" || return 1
    export ISAACSIM_PATH="$ISAAC_PATH" CARB_APP_PATH="$ISAAC_PATH/kit" EXP_PATH="$ISAAC_PATH/apps"
    source "$ISAAC_PATH/setup_python_env.sh" || return 1
    export PYTHONPATH="$venv/lib/python3.10/site-packages:$CUROBO_ROOT/src:${PYTHONPATH#:}"
    for pkg in "$ISAACLAB_ROOT"/source/isaaclab* "$UNIVTAC_ROOT"/third_party/TacEx/source/tacex*; do
        if [[ -d $pkg ]]; then export PYTHONPATH="$PYTHONPATH:$pkg"; fi
    done
    if [[ $mode != --install ]]; then
        # Some Kit Python wheels ship pyuipc and its URDF dependencies
        # outside the loader's search path. Keep existing libraries first.
        local kit_packages="$ISAAC_PATH/kit/python/lib/python3.10/site-packages" lib
        if [[ -f $kit_packages/uipc/modules/Release/bin/libuipc_constitution.so ]]; then
            for lib in "$kit_packages/uipc/modules/Release/bin" "$kit_packages/cmeel.prefix/lib"; do
                if [[ -d $lib && :${LD_LIBRARY_PATH-}: != *":$lib:"* ]]; then
                    export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:+$LD_LIBRARY_PATH:}$lib"
                fi
            done
        fi
        export RESOURCE_NAME=IsaacSim LD_PRELOAD="$ISAAC_PATH/kit/libcarb.so"
    fi
}

_robotouch_activate_isaac "$@" || { unset -f _robotouch_activate_isaac; return 1; }
unset -f _robotouch_activate_isaac
