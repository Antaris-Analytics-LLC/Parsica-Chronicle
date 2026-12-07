#!/usr/bin/env bash
# The plugin's hook launcher. Claude Code runs each hook in hooks.json through bash on every system (Git Bash on
# Windows), with the hook's JSON on standard input:
#
#     bash chronicle-hook.sh start|turn|end
#
# It finds the Chronicle program that setup installed in the store folder, and hands it the hook (chronicle hook,
# in bridge.py). Until setup has run, a session start says so in one line and every other hook does nothing. A hook
# never gets in a session's way: Chronicle's own hook command ends with status 0 whatever happens, and so does this.

route="$1"
store="${CHRONICLE_STORE_PATH:-$HOME/.chronicle}"
python="$store/program/bin/python"
if [ ! -x "$python" ]; then
    python="$store/program/Scripts/python.exe"          # the same program folder, as Windows lays it out
fi

if [ ! -x "$python" ]; then
    cat > /dev/null 2>&1                                 # the hook's JSON, read and set aside
    if [ "$route" = "start" ]; then
        echo "Parsica Chronicle's Claude Code plugin is installed, but Chronicle is not set up on this computer yet, so this session has no shared journal. If the person wants it, they can ask to set up Chronicle."
    fi
    exit 0
fi

# The plugin's own version, so that a session start can say when it is not the program's: one was updated and the
# other was not.
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHRONICLE_PLUGIN_VERSION="$(sed -n 's/^ *"version": *"\([^"]*\)".*/\1/p' "$here/../.claude-plugin/plugin.json" 2>/dev/null | head -n 1)"
export CHRONICLE_PLUGIN_VERSION
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
exec "$python" -m parsica_chronicle hook "$route"
