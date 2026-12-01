# Source in the shell the tour runs from: `source docs/tour-env.sh`.
# Defines rfpy, reproflow and reprobench as the builds docs/tour-prepare.sh makes into $RF_TOOLS
# (default .tools/), plus $TOUR and RF_RUNLOG_DIR.
RF_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export RF_ROOT
# Machine-specific setup, if any (not in the repository): e.g. a wrapper `nixc` for a Nix that
# runs in a user namespace, or another RF_TOOLS. Without it, commands run as they are.
[ -f "$RF_ROOT/local/env.sh" ] && source "$RF_ROOT/local/env.sh"
type nixc >/dev/null 2>&1 || nixc() { "$@"; }
export RF_TOOLS="${RF_TOOLS:-$RF_ROOT/.tools}"
rfpy()      { nixc "$RF_TOOLS/rfpy/bin/rfpy" "$@"; }
reproflow() { nixc "$RF_TOOLS/reproflow/bin/reproflow" "$@"; }
# reprobench calls `reproflow`: the same build, first on its PATH
reprobench() { nixc bash -c 'PATH="$0/reproflow/bin:$PATH" exec "$0/reprobench/bin/reprobench" "$@"' "$RF_TOOLS" "$@"; }
export RF_PLUGINS=$RF_TOOLS/rfpy/bin/rfpy
export TOUR=$RF_ROOT/.tmp/rf-tour                  # .tmp is gitignored
export RF_RUNLOG_DIR=$TOUR/.runlogs                # runlogs, recordings, state snapshots: under $TOUR too
                                                   # (default: ~/.local/state/reproflow/runs/)
