#!/usr/bin/env bash
set -euo pipefail

DRY=false
[ "${1:-}" = "--dry-run" ] && DRY=true
# CDPATH= keeps cd silent, so HERE is one path from any cwd.
HERE="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
BIN="$HOME/.local/bin"
CODEX_CONFIG="${CODEX_HOME:-$HOME/.codex}/config.toml"
LAUNCHD="$HOME/Library/LaunchAgents"
# launchd jobs may not read ~/Documents, ~/Desktop or iCloud folders (macOS privacy), so the
# jobs and the hooks they start run a copy outside them.
RUNTIME="$HOME/.local/share/fleet-of-sync"
MAC=false
[ "$(uname -s)" = "Darwin" ] && MAC=true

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

# Args: label, plist content
launchd_job() {
  local plist="$LAUNCHD/$1.plist"
  if [ -f "$plist" ] && [ "$(cat "$plist")" = "$(printf '%s' "$2")" ]; then
    echo "launchd: $plist up to date"
    return
  fi
  if [ -f "$plist" ]; then
    run launchctl unload "$plist"
  fi
  write "$plist" "$2"
  run launchctl load -w "$plist"
}

# Prints why this Mac cannot run dispatched workers, or nothing.
runner_blocker() {
  local version major help
  [ -n "${FLEET_WORKER_SETTINGS:-}" ] || { echo "FLEET_WORKER_SETTINGS is not set" && return; }
  [ -f "$FLEET_WORKER_SETTINGS" ] || { echo "no file $FLEET_WORKER_SETTINGS" && return; }
  command -v tmux >/dev/null 2>&1 || { echo "no tmux" && return; }
  # Older tmux runs the command through sh -c (the prompt would reach a shell) and has no -e.
  version="$(tmux -V 2>/dev/null || true)"
  major="${version#tmux }"
  major="${major#next-}"
  major="${major%%.*}"
  case "$major" in
    '' | *[!0-9]*) echo "unknown tmux version '$version'" && return ;;
  esac
  [ "$major" -ge 3 ] || { echo "$version is older than 3.0" && return; }
  command -v claude >/dev/null 2>&1 || { echo "no claude" && return; }
  help="$(claude --help 2>/dev/null || true)"
  case "$help" in
    *'"auto"'*) ;;
    *) echo "claude has no --permission-mode auto" ;;
  esac
}

run mkdir -p "$BIN" "${FLEET_DIR:-$HOME/fleet}"
run ln -sfn "$HERE/fleet" "$BIN/fleet"

PLUGIN="$HERE/claude-plugin"
DROP=""
if $MAC; then
  run mkdir -p "$RUNTIME" "$LAUNCHD"
  run cp "$HERE/of-sync" "$HERE/fleetlib.py" "$HERE/fleet" "$RUNTIME/"
  run cp -R "$HERE/claude-plugin" "$RUNTIME/"
  PLUGIN="$RUNTIME/claude-plugin"
  DROP="$HERE/claude-plugin"
fi

python3 -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import fleetlib, pathlib
sys.exit(fleetlib.register_plugin(pathlib.Path(sys.argv[2]), sys.argv[3], sys.argv[4] == "true",
                                  sys.argv[5] or None))' \
  "$HERE" "$HOME/.claude/settings.json" "$PLUGIN" "$DRY" "$DROP"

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

$MAC || exit 0

HEAD="<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">
<plist version=\"1.0\">
<dict>"
launchd_job io.github.dotfiles.fleet.of-sync "$HEAD
  <key>Label</key><string>io.github.dotfiles.fleet.of-sync</string>
  <key>ProgramArguments</key><array><string>/usr/bin/python3</string><string>$RUNTIME/of-sync</string></array>
  <key>StartInterval</key><integer>60</integer>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/fleet-of-sync.log</string>
</dict>
</plist>
"

blocker="$(runner_blocker)"
if [ -n "$blocker" ]; then
  echo "runner: not installed ($blocker)"
else
  real() { python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1"; }
  settings="$(real "$FLEET_WORKER_SETTINGS")"
  me="$(python3 -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import fleetlib
print(fleetlib.host())' "$HERE")"
  # The hooks of a launchd-started shade fail when they live under a folder launchd may not read.
  case "$(real "$HOME/.claude/settings.json")" in
    "$HOME/Documents/"* | "$HOME/Desktop/"*)
      echo "runner: ~/.claude/settings.json is under ~/Documents or ~/Desktop; hooks may fail"
      ;;
  esac
  log="$HOME/Library/Logs/fleet-runner.log"
  # AbandonProcessGroup: launchd would otherwise kill the tmux server a run starts. A tmux server
  # that launchd starts has no locale, so LANG is set.
  launchd_job io.github.dotfiles.fleet.runner "$HEAD
  <key>Label</key><string>io.github.dotfiles.fleet.runner</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/python3</string><string>$RUNTIME/fleet</string><string>run-dispatches</string>
    <string>--settings</string><string>$settings</string>
  </array>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>$PATH</string>
    <key>LANG</key><string>${LANG:-en_US.UTF-8}</string>
    <key>FLEET_TMUX</key><string>$(command -v tmux)</string>
    <key>FLEET_CLAUDE</key><string>$(command -v claude)</string>
    <key>FLEET_DIR</key><string>${FLEET_DIR:-$HOME/fleet}</string>
    <key>FLEET_HOST</key><string>$me</string>
    <key>FLEET_WORK_DIR</key><string>$HOME/fleet-work</string>
  </dict>
  <key>StartInterval</key><integer>60</integer>
  <key>RunAtLoad</key><true/>
  <key>AbandonProcessGroup</key><true/>
  <key>StandardOutPath</key><string>$log</string>
  <key>StandardErrorPath</key><string>$log</string>
</dict>
</plist>
"
fi

if command -v devbox >/dev/null 2>&1; then
  if devbox sync list 2>/dev/null | awk '$1 == "fleet" { found = 1 } END { exit !found }'; then
    echo "devbox: fleet sync exists"
  else
    run devbox sync add fleet "${FLEET_DIR:-$HOME/fleet}"
  fi
fi
