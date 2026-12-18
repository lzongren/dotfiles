#!/bin/bash
# SwiftBar plugin: show devbox session status in the macOS menu bar.
# Filename encodes refresh interval (30s). Install SwiftBar, then symlink:
#   ln -sf ~/Personal/dotfiles/bin/devbox-status.30s.sh ~/Library/Application\ Support/SwiftBar/Plugins/
#
# Menu bar shows: "⬡ N" (N active sessions). Dropdown lists each session with
# state, idle time, running command, and working directory.

# SwiftBar runs with a minimal PATH; add Homebrew + user bins so ssh/timeout work.
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/bin:$PATH"

# Resolve through installer-managed symlinks to find devbox and version metadata
# from the same immutable release.
SELF="$0"
while [ -L "$SELF" ]; do
  SELF_DIR="$(cd -P "$(dirname "$SELF")" && pwd)"
  TARGET="$(readlink "$SELF")"
  case "$TARGET" in /*) SELF="$TARGET" ;; *) SELF="$SELF_DIR/$TARGET" ;; esac
done
BIN_DIR="$(cd -P "$(dirname "$SELF")" && pwd)"
SELF="$BIN_DIR/$(basename "$SELF")"
VERSION_LIB="$BIN_DIR/../lib/dotfiles-tools-version.sh"
# shellcheck source=/dev/null
[ -f "$VERSION_LIB" ] && . "$VERSION_LIB"

if [[ "${1:-}" == "--version" || "${1:-}" == "-V" ]]; then
  if declare -F dotfiles_tools_print_version >/dev/null 2>&1; then
    dotfiles_tools_print_version devbox-status "$SELF"
  else
    echo "devbox-status unknown"
  fi
  exit 0
fi

DEVBOX="$BIN_DIR/devbox"

# Grab raw status (timeout handled inside devbox status).
raw="$("$DEVBOX" status --raw 2>/dev/null)"
if [ -z "$raw" ]; then
  echo "⬡ – | color=#888888"
  echo "---"
  echo "devbox: unreachable | color=#cc4444"
  exit 0
fi

[ "$raw" = "No sessions." ] && raw=""

# Raw format: name|attached|activity|bell|cmd|title|path (see lib.sh devbox_status_lines).
# attached can be >1 (multiple clients), so compare against 0, not 1.
total="$(grep -c . <<<"$raw")"
attached="$(awk -F'|' 'NF && $2 != 0' <<<"$raw" | wc -l | tr -d ' ')"
bells="$(awk -F'|' '$4 == 1' <<<"$raw" | wc -l | tr -d ' ')"

# Menu bar: yellow bell if any session needs attention, green if any attached.
if [ "$bells" -gt 0 ]; then
  echo "⬡ 🔔${bells} | sfcolor=#c4a000"
elif [ "$attached" -gt 0 ]; then
  echo "⬡ ${attached}/${total} | sfcolor=#1a8c32"
else
  echo "⬡ 0/${total} | sfcolor=#888888"
fi
echo "---"
[ "$total" -eq 0 ] && echo "No sessions. | color=#888888"

DEVBOX_CONFIG="${DEVBOX_CONFIG:-$HOME/.config/devbox/config}"
host="$(bash -c '[ -f "$1" ] && . "$1" >/dev/null 2>&1; printf "%s" "${DEVBOX_HOST:-dev}"' _ "$DEVBOX_CONFIG")"
WEB_ARCHIVE="${DEVBOX_WEB_STATE:-${XDG_CACHE_HOME:-$HOME/.cache}/devbox/web}/archived.tsv"

archived_record() {
  [ -r "$WEB_ARCHIVE" ] || return 1
  awk -F'\t' -v h="$host" -v n="$1" '$1 == h && $2 == n { gsub(/[[:cntrl:]]/, "", $3); print $3; found = 1; exit } END { exit !found }' "$WEB_ARCHIVE"
}

now="$(date +%s)"
row() {
  local name att act bell cmd path d idle color icon short note
  IFS='|' read -r name att act bell cmd _ path <<<"$1"

  # Compact idle time
  d=$((now - act))
  [ "$d" -lt 0 ] && d=0
  if [ "$d" -lt 60 ]; then
    idle="${d}s"
  elif [ "$d" -lt 3600 ]; then
    idle="$((d / 60))m"
  elif [ "$d" -lt 86400 ]; then
    idle="$((d / 3600))h"
  else idle="$((d / 86400))d"; fi

  # Color: yellow=bell (needs attention), green=attached+active,
  # orange=attached+stale, dim=detached
  if [ "$bell" = 1 ]; then
    color="#c4a000" # yellow — rang its bell
    icon="🔔"
  elif [ "$att" != 0 ]; then
    if [ "$d" -lt 3600 ]; then
      color="#1a8c32" # dark green — active
    else
      color="#c47a15" # dark orange — attached but stale
    fi
    icon="●"
  else
    color="#999999" # gray — detached
    icon="○"
  fi

  # Shorten path: strip /local/home/<user> or /home/<user> → ~/rest
  short="$path"
  if [[ "$short" =~ ^/local/home/[^/]+(/.+)?$ ]]; then
    short="${BASH_REMATCH[1]#/}"
  elif [[ "$short" =~ ^/home/[^/]+(/.+)?$ ]]; then
    short="${BASH_REMATCH[1]#/}"
  fi
  # shellcheck disable=SC2088  # intentional display string, not a path to expand
  [ -z "$short" ] && short="~" || short="~/$short"

  short="${short//|/¦}"
  note="${2//|/¦}"
  echo "${icon} ${name} — ${cmd:-?} (${idle}) | sfcolor=${color} font=Menlo size=13"
  echo "  ${short}${note:+ · $note} | sfcolor=#555555 font=Menlo size=11"
}

stored=()
while IFS= read -r line; do
  name="${line%%|*}"
  bell="$(cut -d'|' -f4 <<<"$line")"
  [ -n "$name" ] || continue
  if [ "$bell" != 1 ] && record="$(archived_record "$name")"; then
    stored+=("$record"$'\t'"$line")
  else
    row "$line"
  fi
done <<<"$raw"

if [ "${#stored[@]}" -gt 0 ]; then
  echo "archived: | color=#888888 size=11"
  for e in "${stored[@]}"; do
    row "${e#*$'\t'}" "${e%%$'\t'*}"
  done
fi

echo "---"
echo "Summarize (LLM) | terminal=true bash=$DEVBOX param1=status param2=--summary"
echo "Refresh | refresh=true"
echo "devbox doctor | terminal=true bash=$DEVBOX param1=doctor"
