#!/usr/bin/env bash
set -euo pipefail

DRY=false
[ "${1:-}" = "--dry-run" ] && DRY=true
# CDPATH= keeps cd silent, so HERE is one path from any cwd.
HERE="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
BIN="$HOME/.local/bin"
CODEX_CONFIG="${CODEX_HOME:-$HOME/.codex}/config.toml"
LABEL="io.github.dotfiles.fleet.of-sync"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

run() {
  if $DRY; then
    printf '+ %s\n' "$*"
  else
    "$@"
  fi
}

# Args: path, content
write() {
  if $DRY; then
    printf '+ write %s\n' "$1"
  else
    printf '%s' "$2" >"$1"
  fi
}

run mkdir -p "$BIN" "${FLEET_DIR:-$HOME/fleet}"
run ln -sfn "$HERE/fleet" "$BIN/fleet"

python3 -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import fleetlib, pathlib
sys.exit(fleetlib.register_plugin(pathlib.Path(sys.argv[2]), sys.argv[3], sys.argv[4] == "true"))' \
  "$HERE" "$HOME/.claude/settings.json" "$HERE/claude-plugin" "$DRY"

if [ -f "$CODEX_CONFIG" ] && grep -q '^notify[[:space:]]*=' "$CODEX_CONFIG"; then
  echo "Codex: notify already set in $CODEX_CONFIG, left as is"
elif [ -d "$(dirname "$CODEX_CONFIG")" ]; then
  line="notify = [\"$BIN/fleet\", \"hook\", \"--agent\", \"codex\"]"
  # A top-level key must come before the first [table], so prepend it.
  write "$CODEX_CONFIG" "$line
$(cat "$CODEX_CONFIG" 2>/dev/null || true)
"
  echo "Codex: $line"
fi

[ "$(uname -s)" = "Darwin" ] || exit 0

# launchd jobs may not read ~/Documents, ~/Desktop or iCloud folders (macOS privacy), so the
# job runs a copy outside them.
RUNTIME="$HOME/.local/share/fleet-of-sync"
run mkdir -p "$RUNTIME" "$(dirname "$PLIST")"
run cp "$HERE/of-sync" "$HERE/fleetlib.py" "$RUNTIME/"
want="<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">
<plist version=\"1.0\">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/usr/bin/python3</string><string>$RUNTIME/of-sync</string></array>
  <key>StartInterval</key><integer>60</integer>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/fleet-of-sync.log</string>
</dict>
</plist>
"
if [ -f "$PLIST" ] && [ "$(cat "$PLIST")" = "$(printf '%s' "$want")" ]; then
  echo "launchd: $PLIST up to date"
else
  [ -f "$PLIST" ] && run launchctl unload "$PLIST"
  write "$PLIST" "$want"
  run launchctl load -w "$PLIST"
fi

if command -v devbox >/dev/null 2>&1; then
  if devbox sync list 2>/dev/null | awk '$1 == "fleet" { found = 1 } END { exit !found }'; then
    echo "devbox: fleet sync exists"
  else
    run devbox sync add fleet "${FLEET_DIR:-$HOME/fleet}"
  fi
fi
