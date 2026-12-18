#!/usr/bin/env bats
# Tests for bin/sessions — uses mock data dirs, no network.

setup() {
  export SESSIONS="$BATS_TEST_DIRNAME/../bin/sessions"
  export MOCK_HOME="$BATS_TEST_TMPDIR/home"
  mkdir -p "$MOCK_HOME/.claude/sessions"
  mkdir -p "$MOCK_HOME/.codex/sessions/2026/07/13"
  export MOCK_BIN="$BATS_TEST_TMPDIR/bin"
  mkdir -p "$MOCK_BIN"

  # Remote is gated on the config file existing (not a PATH binary), so the
  # MOTD cache path engages whenever this file is present. Refresh is disabled
  # per-test via SESSIONS_NO_REFRESH.
  mkdir -p "$MOCK_HOME/.config/devbox"
  cat > "$MOCK_HOME/.config/devbox/config" <<'SH'
DEVBOX_HOST="mock-dev"
SH

  # Mock Claude session
  NOW=$(date +%s)
  STARTED_MS=$(( NOW * 1000 ))
  cat > "$MOCK_HOME/.claude/sessions/1234.json" <<JSON
{"pid":1234,"sessionId":"aaa","cwd":"$MOCK_HOME/project-x","startedAt":$STARTED_MS,"status":"idle","name":"project-x"}
JSON

  # Mock Codex session
  CODEX_TIMESTAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  cat > "$MOCK_HOME/.codex/sessions/2026/07/13/rollout-test.jsonl" <<JSON
{"timestamp":"$CODEX_TIMESTAMP","type":"session_meta","payload":{"session_id":"bbb","cwd":"$MOCK_HOME/project-y","originator":"codex-tui"}}
JSON
}

@test "lists claude sessions from custom HOME" {
  HOME="$MOCK_HOME" run "$SESSIONS" --no-remote --days 1
  [ "$status" -eq 0 ]
  [[ "$output" == *"claude"* ]]
  [[ "$output" == *"project-x"* ]]
}

@test "lists codex sessions" {
  HOME="$MOCK_HOME" run "$SESSIONS" --no-remote --days 1
  [[ "$output" == *"codex"* ]]
  [[ "$output" == *"project-y"* ]]
}

@test "json output is valid json" {
  HOME="$MOCK_HOME" run "$SESSIONS" --no-remote --json --days 1
  [ "$status" -eq 0 ]
  echo "$output" | python3 -m json.tool >/dev/null
}

@test "motd mode limits output" {
  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 \
    "$SESSIONS" --no-remote --motd
  [ "$status" -eq 0 ]
  [[ "$output" == *"agent sessions"* ]]
}

@test "motd includes remote sessions from cache" {
  mkdir -p "$MOCK_HOME/.cache/sessions"
  cat > "$MOCK_HOME/.cache/sessions/remote-entries" <<EOF
devbox|detached|$NOW|remote-cached-session||mock-dev
EOF

  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 \
    "$SESSIONS" --motd --no-remote
  [ "$status" -eq 0 ]
  [[ "$output" == *"remote-cached-session"* ]]
}

@test "motd shows remote sessions when devbox is not on PATH (login condition)" {
  # sessions-motd.zsh is sourced early in zshrc, before bin/ joins PATH. Remote
  # must gate on the config file, not `command -v devbox`, or login shows zero
  # devbox sessions. PATH here has no devbox binary; only the config gates it.
  mkdir -p "$MOCK_HOME/.cache/sessions"
  cat > "$MOCK_HOME/.cache/sessions/remote-entries" <<EOF
devbox|detached|$NOW|remote-no-path||mock-dev
EOF

  run env HOME="$MOCK_HOME" PATH="/usr/bin:/bin" SESSIONS_NO_REFRESH=1 \
    "$SESSIONS" --motd --no-remote
  [ "$status" -eq 0 ]
  [[ "$output" == *"remote-no-path"* ]]
}

@test "motd ignores remote sessions from a stale cache" {
  mkdir -p "$MOCK_HOME/.cache/sessions"
  cat > "$MOCK_HOME/.cache/sessions/remote-entries" <<EOF
devbox|detached|$NOW|stale-remote-session||mock-dev
EOF
  touch -t 202001010000 "$MOCK_HOME/.cache/sessions/remote-entries"

  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 \
    "$SESSIONS" --motd
  [ "$status" -eq 0 ]
  [[ "$output" != *"stale-remote-session"* ]]
}

@test "motd limit caps local sessions but keeps remote sessions" {
  mkdir -p "$MOCK_HOME/.cache/sessions"
  cat > "$MOCK_HOME/.cache/sessions/remote-entries" <<EOF
devbox|detached|$(( NOW - 3600 ))|remote-beyond-local-cap||mock-dev
EOF
  for i in $(seq 1 12); do
    printf '{"type":"other"}\n' > "$MOCK_HOME/.codex/sessions/2026/07/13/rollout-local-${i}.jsonl"
  done

  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 \
    "$SESSIONS" --motd
  [ "$status" -eq 0 ]
  [[ "$output" == *"remote-beyond-local-cap"* ]]
  local_count="$(printf '%s\n' "$output" | grep -Ec '^(claude|codex)[[:space:]]')"
  [ "$local_count" -eq 8 ]
}

@test "refresh reaps a stale lock left by a crashed refresh" {
  # A refresh killed before its EXIT trap leaves refresh.lock behind. A lock
  # older than 60s must be reaped so the cache can update again (else wedged).
  mkdir -p "$MOCK_HOME/.cache/sessions/refresh.lock"
  touch -t 202001010000 "$MOCK_HOME/.cache/sessions/refresh.lock"

  # Mock ssh returns two sessions in the activity|attached|name format.
  cat > "$MOCK_BIN/ssh" <<'SH'
#!/bin/sh
echo "1600000000|1|reaped-ok"
echo "1600000100|0|second"
SH
  chmod +x "$MOCK_BIN/ssh"

  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" "$SESSIONS" --refresh-remote-cache
  [ "$status" -eq 0 ]
  [ ! -d "$MOCK_HOME/.cache/sessions/refresh.lock" ]      # reaped + released
  grep -q "reaped-ok" "$MOCK_HOME/.cache/sessions/remote-entries"
}

@test "a fresh lock still blocks refresh (no false reap)" {
  mkdir -p "$MOCK_HOME/.cache/sessions/refresh.lock"     # mtime = now
  printf 'devbox|detached|1600000000|preexisting||mock-dev\n' \
    > "$MOCK_HOME/.cache/sessions/remote-entries"
  cat > "$MOCK_BIN/ssh" <<'SH'
#!/bin/sh
echo "1600000000|1|should-not-appear"
SH
  chmod +x "$MOCK_BIN/ssh"

  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" "$SESSIONS" --refresh-remote-cache
  [ "$status" -eq 0 ]
  grep -q "preexisting" "$MOCK_HOME/.cache/sessions/remote-entries"     # untouched
  ! grep -q "should-not-appear" "$MOCK_HOME/.cache/sessions/remote-entries"
}

@test "corrupt cache line does not crash motd (non-numeric ts)" {
  mkdir -p "$MOCK_HOME/.cache/sessions"
  printf 'devbox|detached|garbagetext|badline||mock-dev\n\ndevbox|attached|%s|good||mock-dev\n' "$NOW" \
    > "$MOCK_HOME/.cache/sessions/remote-entries"

  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 \
    "$SESSIONS" --motd
  [ "$status" -eq 0 ]   # ago() coerces non-numeric ts to 0 instead of aborting

  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 \
    "$SESSIONS" --json --motd
  [ "$status" -eq 0 ]
  echo "$output" | python3 -m json.tool >/dev/null
}

@test "session name with spaces survives the refresh round-trip" {
  cat > "$MOCK_BIN/ssh" <<'SH'
#!/bin/sh
echo "1600000000|0|Reasoning and thinkinkg"
SH
  chmod +x "$MOCK_BIN/ssh"
  env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" "$SESSIONS" --refresh-remote-cache

  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 \
    "$SESSIONS" --motd
  [ "$status" -eq 0 ]
  [[ "$output" == *"Reasoning and thinkinkg"* ]]   # space name intact, not split
}

@test "empty sessions dir shows nothing in motd" {
  rm -rf "$MOCK_HOME/.claude/sessions"/* "$MOCK_HOME/.codex/sessions"/*
  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 \
    "$SESSIONS" --no-remote --motd --days 0
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

@test "refresh counts a session with two clients as attached" {
  cat > "$MOCK_BIN/ssh" <<'SH'
#!/bin/sh
echo "1600000000|2|two-clients"
echo "1600000100|0|no-clients"
SH
  chmod +x "$MOCK_BIN/ssh"

  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" "$SESSIONS" --refresh-remote-cache
  [ "$status" -eq 0 ]
  grep -q '^devbox|attached|1600000000|two-clients|' "$MOCK_HOME/.cache/sessions/remote-entries"
  grep -q '^devbox|detached|1600000100|no-clients|' "$MOCK_HOME/.cache/sessions/remote-entries"
}

@test "live listing counts a session with two clients as attached" {
  cat > "$MOCK_BIN/ssh" <<SH
#!/bin/sh
echo "$NOW|2|two-clients"
SH
  chmod +x "$MOCK_BIN/ssh"

  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" "$SESSIONS" --days 1
  [ "$status" -eq 0 ]
  printf '%s\n' "$output" | grep -Eq '^devbox +. attached +.*two-clients'
}

run_tty() {
  run python3 -c '
import os, pty, subprocess, sys
m, s = pty.openpty()
p = subprocess.Popen(sys.argv[1:], stdin=s, stdout=s, stderr=s)
os.close(s)
out = b""
while True:
    try:
        d = os.read(m, 65536)
    except OSError:
        break
    if not d:
        break
    out += d
p.wait()
sys.stdout.write(out.decode().replace("\r\n", "\n"))
' "$@"
}

# Args: pid, claude registry status, session name
claude_session() {
  printf '{"pid":%s,"sessionId":"s%s","cwd":"%s/%s","startedAt":%s,"status":"%s","name":"%s"}\n' \
    "$1" "$1" "$MOCK_HOME" "$3" "$STARTED_MS" "$2" "$3" > "$MOCK_HOME/.claude/sessions/$1.json"
}

@test "motd draws waiting and busy no dimmer than idle, in the needs-you and working colours" {
  claude_session 201 waiting agent-waiting
  claude_session 202 busy agent-busy
  run_tty env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 "$SESSIONS" --motd
  [ "$status" -eq 0 ]
  waiting="$(grep 'agent-waiting' <<<"$output")"
  busy="$(grep 'agent-busy' <<<"$output")"
  idle="$(grep 'project-x' <<<"$output")"
  [[ "$waiting" == *$'\033[1m\033[33m●'* ]]
  [[ "$busy" == *$'\033[36m●'* ]]
  [[ "$idle" == *$'\033[32m●'* ]]
  [[ "$waiting$busy" != *$'\033[2m'·* ]]
}

@test "motd keeps yellow for waiting: detached rows are dim" {
  mkdir -p "$MOCK_HOME/.cache/sessions"
  printf 'devbox|detached|%s|remote-detached||mock-dev\n' "$NOW" > "$MOCK_HOME/.cache/sessions/remote-entries"
  run_tty env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 "$SESSIONS" --motd
  [ "$status" -eq 0 ]
  detached="$(grep 'remote-detached' <<<"$output")"
  [[ "$detached" == *$'\033[2m○'* ]]
  [[ "$detached" != *$'\033[33m'* ]]
}

# Args: seconds ago to set as the remote cache mtime
age_cache() {
  local ts=$(( NOW - $1 )) stamp
  stamp="$(date -r "$ts" +%Y%m%d%H%M.%S 2>/dev/null || date -d "@$ts" +%Y%m%d%H%M.%S)"
  mkdir -p "$MOCK_HOME/.cache/sessions"
  printf 'devbox|detached|%s|remote-aged||mock-dev\n' "$NOW" > "$MOCK_HOME/.cache/sessions/remote-entries"
  touch -t "$stamp" "$MOCK_HOME/.cache/sessions/remote-entries"
}

@test "motd says how old its remote list is" {
  age_cache 250
  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 "$SESSIONS" --motd
  [ "$status" -eq 0 ]
  [[ "${lines[0]}" == *"agent sessions:"*"remote as of 4m ago" ]]
  [[ "$output" == *"remote-aged"* ]]
}

@test "motd says a remote list under a minute old is current" {
  age_cache 5
  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 "$SESSIONS" --motd
  [ "$status" -eq 0 ]
  [[ "${lines[0]}" == *"remote as of just now" ]]
}

@test "motd says when its remote list is too old to show" {
  age_cache $(( 2 * 86400 + 60 ))
  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 "$SESSIONS" --motd
  [ "$status" -eq 0 ]
  [[ "${lines[0]}" == *"remote list is 2d old, not shown" ]]
  [[ "$output" != *"remote-aged"* ]]
}

@test "motd without a remote cache prints no remote age" {
  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 "$SESSIONS" --motd
  [ "$status" -eq 0 ]
  [[ "$output" != *"remote as of"* && "$output" != *"remote list is"* ]]
}

@test "motd lists sessions archived in devbox web last, under archived:, with what they left" {
  mkdir -p "$MOCK_HOME/.cache/sessions" "$MOCK_HOME/.cache/devbox/web"
  cat > "$MOCK_HOME/.cache/sessions/remote-entries" <<EOF2
devbox|detached|$NOW|copy||mock-dev
devbox|detached|$((NOW - 60))|ci||mock-dev
devbox|detached|$((NOW - 120))|fix||mock-dev
EOF2
  printf 'mock-dev\tcopy\tstopped · 1 artifact\nother-host\tfix\t\n' > "$MOCK_HOME/.cache/devbox/web/archived.tsv"
  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 "$SESSIONS" --motd
  [ "$status" -eq 0 ]
  rows="$(grep -n -E ' (copy|ci|fix) |^archived:' <<<"$output" | cut -d: -f2- | awk '{print ($1 == "archived:") ? "archived:" : $5}' | tr '\n' ' ')"
  [ "$rows" = "ci fix archived: copy " ]
  [[ "$(grep ' copy ' <<<"$output")" == *"stopped · 1 artifact" ]]
}

@test "motd without a devbox web archive prints no archived: line" {
  mkdir -p "$MOCK_HOME/.cache/sessions"
  printf 'devbox|detached|%s|copy||mock-dev\n' "$NOW" > "$MOCK_HOME/.cache/sessions/remote-entries"
  run env HOME="$MOCK_HOME" PATH="$MOCK_BIN:$PATH" SESSIONS_NO_REFRESH=1 "$SESSIONS" --motd
  [ "$status" -eq 0 ]
  [[ "$output" == *" copy "* ]]
  [[ "$output" != *"archived:"* ]]
}
