#!/usr/bin/env bats

setup() {
  REPO="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
  STUBS="$BATS_TEST_TMPDIR/stubs"
  mkdir -p "$STUBS"
  printf '#!/bin/bash\nshift\nexec "$@"\n' >"$STUBS/timeout"
  chmod +x "$STUBS/timeout"
  export DEVBOX_CONFIG="$BATS_TEST_TMPDIR/config"
  printf 'DEVBOX_HOST="stub-host"\n' >"$DEVBOX_CONFIG"

  PLUGIN_DIR="$BATS_TEST_TMPDIR/plugin"
  mkdir -p "$PLUGIN_DIR"
  cp "$REPO/bin/devbox-status.30s.sh" "$PLUGIN_DIR/"

  LUA=""
  for c in lua lua5.4 lua5.3 lua5.2 lua5.1 luajit; do
    if command -v "$c" >/dev/null 2>&1; then
      LUA="$(command -v "$c")"
      break
    fi
  done
}

# Args: file the stub ssh cats (empty file = host up, no tmux server)
raw_from_devbox() {
  printf '#!/bin/bash\ncat %q\n' "$1" >"$STUBS/ssh"
  chmod +x "$STUBS/ssh"
  PATH="$STUBS:/usr/bin:/bin" "$REPO/bin/devbox" status --raw >"$BATS_TEST_TMPDIR/raw.txt"
}

# Args: exit status the stub devbox returns after printing raw.txt
stub_devbox() {
  printf '#!/bin/bash\ncat %q\nexit %s\n' "$BATS_TEST_TMPDIR/raw.txt" "$1" >"$PLUGIN_DIR/devbox"
  chmod +x "$PLUGIN_DIR/devbox"
}

run_widget() {
  [ -n "$LUA" ] || skip "no lua interpreter"
  run "$LUA" "$BATS_TEST_DIRNAME/widget-harness.lua" "$REPO/hammerspoon/init.lua" "$1"
}

@test "a host with no tmux server prints No sessions. for status --raw" {
  : >"$BATS_TEST_TMPDIR/empty"
  raw_from_devbox "$BATS_TEST_TMPDIR/empty"
  [ "$(cat "$BATS_TEST_TMPDIR/raw.txt")" = "No sessions." ]
}

@test "swiftbar: No sessions. reads as zero sessions, not one" {
  : >"$BATS_TEST_TMPDIR/empty"
  raw_from_devbox "$BATS_TEST_TMPDIR/empty"
  stub_devbox 0
  run "$PLUGIN_DIR/devbox-status.30s.sh"
  [ "$status" -eq 0 ]
  [[ "${lines[0]}" == "⬡ 0/0 |"* ]]
  [[ "$output" != *"○ No sessions."* ]]
  [[ "$output" == *$'\n'"No sessions. |"* ]]
  [[ "$output" == *"Refresh | refresh=true"* ]]
}

@test "swiftbar: an unreachable host still says unreachable" {
  : >"$BATS_TEST_TMPDIR/raw.txt"
  stub_devbox 1
  run "$PLUGIN_DIR/devbox-status.30s.sh"
  [[ "${lines[0]}" == "⬡ – |"* ]]
  [[ "$output" == *"devbox: unreachable"* ]]
}

@test "swiftbar: the shared fixture counts every row" {
  raw_from_devbox "$REPO/web/test/fixtures/tmux-probe.txt"
  stub_devbox 0
  run "$PLUGIN_DIR/devbox-status.30s.sh"
  [[ "${lines[0]}" == "⬡ 🔔1 |"* ]]
  [ "$(grep -c ' — ' <<<"$output")" -eq 4 ]
}

@test "widget: No sessions. reads as zero sessions, not unreachable" {
  : >"$BATS_TEST_TMPDIR/empty"
  raw_from_devbox "$BATS_TEST_TMPDIR/empty"
  run_widget "$BATS_TEST_TMPDIR/raw.txt"
  [ "$status" -eq 0 ]
  [[ "$output" != *"TEXT unreachable"* ]]
  [[ "$output" == *"TEXT no sessions"* ]]
}

@test "widget: a failing devbox still reads as unreachable" {
  run_widget FAIL
  [ "$status" -eq 0 ]
  [[ "$output" == *"TEXT unreachable"* ]]
}

@test "widget: the shared fixture lists every row" {
  raw_from_devbox "$REPO/web/test/fixtures/tmux-probe.txt"
  run_widget "$BATS_TEST_TMPDIR/raw.txt"
  [ "$status" -eq 0 ]
  [[ "$output" == *"TEXT 🔔 1 need attention"* ]]
  [ "$(grep -c '^TEXT .* · ' <<<"$output")" -eq 4 ]
}

@test "widget: installed by symlink, it runs the devbox beside its real file" {
  [ -n "$LUA" ] || skip "no lua interpreter"
  mkdir -p "$BATS_TEST_TMPDIR/.hammerspoon"
  ln -s "$REPO/hammerspoon/init.lua" "$BATS_TEST_TMPDIR/.hammerspoon/init.lua"
  run "$LUA" "$BATS_TEST_DIRNAME/widget-harness.lua" "$BATS_TEST_TMPDIR/.hammerspoon/init.lua" FAIL
  [ "$status" -eq 0 ]
  [[ "$output" == *"CMD /bin/bash -l -c \"$REPO/bin/devbox status --raw\""* ]]
}

@test "widget: a copied init.lua keeps the old devbox path" {
  [ -n "$LUA" ] || skip "no lua interpreter"
  mkdir -p "$BATS_TEST_TMPDIR/.hammerspoon"
  cp "$REPO/hammerspoon/init.lua" "$BATS_TEST_TMPDIR/.hammerspoon/init.lua"
  HOME=/home/someone run "$LUA" "$BATS_TEST_DIRNAME/widget-harness.lua" "$BATS_TEST_TMPDIR/.hammerspoon/init.lua" FAIL
  [ "$status" -eq 0 ]
  [[ "$output" == *"CMD /bin/bash -l -c \"/home/someone/Personal/dotfiles/bin/devbox status --raw\""* ]]
}

web_archive() {
  export DEVBOX_WEB_STATE="$BATS_TEST_TMPDIR/web"
  mkdir -p "$DEVBOX_WEB_STATE"
  printf 'stub-host\tmain\tstopped · 1 artifact\nstub-host\tcc-demo\t\nother-host\tlogs\t\n' >"$DEVBOX_WEB_STATE/archived.tsv"
}

@test "swiftbar: sessions archived in devbox web come last, under archived:, with how they ended" {
  raw_from_devbox "$REPO/web/test/fixtures/tmux-probe.txt"
  stub_devbox 0
  web_archive
  run "$PLUGIN_DIR/devbox-status.30s.sh"
  [ "$status" -eq 0 ]
  [[ "${lines[0]}" == "⬡ 🔔1 |"* ]]
  [ "$(grep -c ' — ' <<<"$output")" -eq 4 ]
  order="$(grep -E ' — |^archived:' <<<"$output" | sed -E 's/^(archived:).*/\1/; s/^[^ ]+ ([^—]+) — .*/\1/' | tr '\n' '/')"
  [ "$order" = "cc-demo/api - ~/work/api/logs/archived:/main/" ]
  [[ "$(grep -A1 ' main — ' <<<"$output" | tail -1)" == "  ~ · stopped · 1 artifact |"* ]]
}

@test "swiftbar: a | in an archived record or a path cannot start menu parameters" {
  raw_from_devbox "$REPO/web/test/fixtures/tmux-probe.txt"
  stub_devbox 0
  export DEVBOX_WEB_STATE="$BATS_TEST_TMPDIR/web"
  mkdir -p "$DEVBOX_WEB_STATE"
  printf 'stub-host\tmain\tstopped | bash=/usr/bin/true terminal=false\n' >"$DEVBOX_WEB_STATE/archived.tsv"
  run "$PLUGIN_DIR/devbox-status.30s.sh"
  [ "$status" -eq 0 ]
  [[ "$(grep -A1 ' main — ' <<<"$output" | tail -1)" == "  ~ · stopped ¦ bash=/usr/bin/true terminal=false | sfcolor="* ]]
  [[ "$(grep -A1 ' logs — ' <<<"$output" | tail -1)" == "  ~/logs¦archive | sfcolor="* ]]
  [[ "$output" != *"| bash=/usr/bin/true"* ]]
}

@test "swiftbar: without a devbox web archive there is no archived: line" {
  raw_from_devbox "$REPO/web/test/fixtures/tmux-probe.txt"
  stub_devbox 0
  export DEVBOX_WEB_STATE="$BATS_TEST_TMPDIR/none"
  run "$PLUGIN_DIR/devbox-status.30s.sh"
  [ "$status" -eq 0 ]
  [[ "$output" != *"archived:"* ]]
}

@test "widget: sessions archived in devbox web come last, under archived:, with how they ended" {
  raw_from_devbox "$REPO/web/test/fixtures/tmux-probe.txt"
  web_archive
  run_widget "$BATS_TEST_TMPDIR/raw.txt"
  [ "$status" -eq 0 ]
  [[ "$output" == *"TEXT 🔔 1 need attention"* ]]
  order="$(grep -E '^TEXT ([^ ]+ [^ ].* · |archived:)' <<<"$output" | sed -E 's/^TEXT (archived:).*/\1/; s/^TEXT [^ ]+ (.*)  [^ ]+ · .*/\1/' | tr '\n' '/')"
  [ "$order" = "cc-demo/api - ~/work/api/logs/archived:/main/" ]
  [[ "$output" == *"TEXT   ~ · stopped · 1 artifact"* ]]
}

@test "widget: without a devbox web archive there is no archived: line" {
  raw_from_devbox "$REPO/web/test/fixtures/tmux-probe.txt"
  export DEVBOX_WEB_STATE="$BATS_TEST_TMPDIR/none"
  run_widget "$BATS_TEST_TMPDIR/raw.txt"
  [ "$status" -eq 0 ]
  [[ "$output" != *"archived:"* ]]
}
