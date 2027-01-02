# Remote Dev: work on a cloud desktop from your laptop

Run your dev work on a remote host (e.g. an Amazon Linux 2 cloud desktop) while
keeping local files in sync. **mosh** gives a durable terminal that survives
sleep and network roaming, **tmux** keeps the session alive on the remote, and
**Mutagen** mirrors folders both ways so edits on either side stay in sync.

```
devbox  ──mosh──►  tmux 'main'  ──►  your shell   (runs on remote)
                                        ▲
Mutagen daemon (laptop) ────────────────┘
  <local folder> ⇄ remote <folder>       edits flow both ways, ~1s
```

## Why these tools

- **mosh over plain SSH** — SSH dies when your IP changes (Wi-Fi→cellular) or
  the laptop sleeps. mosh bootstraps over SSH, then runs over UDP syncing
  *screen state*, so it roams and survives sleep with instant local echo.
- **tmux on top of mosh** — mosh keeps the *connection* alive; tmux keeps the
  *session* alive on the remote (work keeps running through a full disconnect,
  and `new-session -A` re-attaches). mosh only syncs the visible screen, so
  tmux also restores scrollback.
- **Mutagen, not sshfs** — a network mount *hangs* the remote when the link
  drops. Mutagen keeps a real copy on each side and reconciles changes, so you
  always read native-speed local files; drops just pause/resume the sync.

## Configure

Host, username, and synced folders are **not** stored in this repo. Copy the
example config and fill in your values:

```bash
mkdir -p ~/.config/devbox
cp remote-dev/config.example ~/.config/devbox/config
$EDITOR ~/.config/devbox/config        # set DEVBOX_HOST and DEVBOX_SYNCS
```

`DEVBOX_HOST` is an SSH host alias (a `Host` entry in `~/.ssh/config`) or
`user@hostname`. `DEVBOX_SYNCS` lists folders to mirror.

## Setup

Two scripts, run from the laptop:

```bash
./remote-dev/setup-remote.sh      # provisions the remote (builds mosh + tmux)
./remote-dev/setup-sync.sh        # installs Mutagen + creates the file syncs
```

For a source checkout, put `bin/` on your PATH. For repeatable multi-machine
installs, use a versioned GitHub Release as described in
[`release/README.md`](../release/README.md). Then connect:

```bash
devbox            # mosh + auto-attach tmux session 'main'
devbox scratch    # a differently-named session
devbox --cc       # Claude Code session on the remote, in the synced cwd
devbox --codex api  # Codex session on the remote, named 'api'
devbox list       # show running sessions without connecting
devbox status     # session table: state, idle, command, path
devbox status --summary  # natural language summary (uses claude CLI)
devbox doctor     # check readiness for the configured transport and syncs
devbox doctor --require-agent cc  # also require Claude Code on the remote
devbox sync ls    # manage synced folders (see below)
devbox --raw      # plain mosh, no tmux
devbox --help     # usage + active host + synced folders
devbox --version  # installed release and source commit
```

### Example: a full session

```bash
# One-time: register a synced folder
devbox sync add work ~/Documents/Work    # ~/Documents/Work ⇄ remote ~/work

# New project: name it from the synced root
cd ~/Documents/Work
devbox --cc api                          # creates ~/Documents/Work/api ⇄ ~/work/api, Claude Code there

# Day to day: connect from inside a synced folder
cd ~/Documents/Work/api
devbox api                               # opens tmux session 'api' in remote ~/work/api
devbox --cc                              # opens Claude Code in remote ~/work/api
devbox --codex api                       # opens Codex in session 'api' in remote ~/work/api

# … work on the remote; edits sync back to the laptop within ~1s …

# Close the laptop / lose Wi-Fi — the session keeps running on the remote.
devbox api                               # re-attaches exactly where you left off

# Later, from another folder:
devbox list                              # api, main
devbox doctor                            # everything healthy?
```

Launching from inside a synced folder opens the remote session in the matching
remote path (`~/Documents/Work/api` → `~/work/api`); this applies only when
*creating* a session, so re-attaching keeps its own directory.

From a synced folder's *root*, the name doubles as a project folder:
`devbox <name>` (or `--cc`/`--codex <name>`) creates `<root>/<name>` on both
sides when no session of that name is running, then starts the session there.
Only plain names qualify: a letter or digit, then letters, digits, `-`, `_`,
and not a folder the sync ignores (`build`, `env`, `venv`, `node_modules`). An
explicit path (`devbox --cc <name> <path>`) is used as given.

### Web dashboard: `devbox web`

A local dashboard of the remote tmux sessions, with in-browser terminals
(needs node >=22; available from a versioned release or a source checkout):

```bash
devbox web           # build if sources changed, start or reuse, open the URL
devbox web url       # print the URL again (the token is kept across restarts for a day)
devbox web status    # running?
devbox web stop      # stop the server and retire its token
```

Release installs keep their verified files immutable. On first launch, the
packaged Web sources are copied to a version-and-commit-specific directory
under `${XDG_CACHE_HOME:-~/.cache}/devbox/web/runtime/`, where `npm ci` and the
build run. Source checkouts continue to build in their own `web/` directory.

```
browser ──HTTP + WebSocket──► node server on 127.0.0.1:7733 (token kept a day)
                                 ├─ session list  ◄── devbox status --raw
                                 ├─ agent details ◄── ssh HOST python3 -I - < web/probe/agent-probe.py
                                 └─ terminal tab  ◄── ssh -t HOST tmux attach
```

The home view is an overview of tiles, laid out like a recommendations page:

```
Needs you             agents waiting on a prompt or question, errors until
                      they are resolved, and a shell bell you haven't seen
Working               agents mid-turn
New since you looked  finished turns you haven't seen
Recent                everything else active this week, one scrolling shelf per topic
Idle over a week      collapsed, one line per session
```

The sidebar, the Overview tab's counts and the overview all use these same
sections. Needs you comes oldest wait first. New since you looked comes
newest first but with lookalikes spread apart (maximal marginal relevance): a
turn that shares an uncommon word in its name or folder, or much of its title,
with a finished turn already above it gives way to a different piece of work,
so one busy project can't fill the top; the rarer the shared word, the further
it gives way. A topic is a word that several session names share, such as
`Billing` in `0912_Billing_Retry` and `0915_Billing_Invoices`; words in over
half of all names (and at least three) don't count. Shelves come freshest
first, and sessions that share nothing are listed one per line under Ungrouped.

Each tile carries its state as a mark, in a different shape for each state:

| Mark | State |
|---|---|
| ! in a circle | waiting on you |
| × in a circle | error |
| bell | bell rang |
| spinning arc | working (still under reduced motion) |
| dotted ring | quiet: working, but no output for ten minutes |
| dot | unseen turn |
| none | seen or idle |

Blocked and failed tiles also get a colored edge. A tile shows the reason when it is blocked or
failed, the agent's title, where it stands (Claude Code's away summary or its
last reply), task progress, and the pull requests or reviews someone
mentioned; a quiet agent says how long it has been quiet. The model is named only when it differs from most sessions'.
Hovering a tile offers Open and Mark seen. Select one for the goal, the latest
ask, every artifact, and the other sessions on its topic; `j`/`k` or ←/→ move,
Enter opens the terminal, `e` marks it seen. "Seen"
lives in the browser and records how far the host had got, so a turn that
ends later comes back. A selected card counts as seen after two seconds,
opening its terminal or leaving its tab marks it too, and "Mark all seen"
clears New since you looked. The tiles hold still while the pointer
or focus is on them. With nothing selected, the side panel lists the latest artifacts
across sessions.

Agent details come from a script streamed to the host's `python3` (3.7+, no
install): it reads Claude Code's live session registry under
`~/.claude/sessions`, the tail of each transcript, and Codex rollouts, and
keeps a private cursor under `~/.cache/devbox/` so each refresh only scans
new transcript bytes. GitHub pull requests are found automatically;
add other review links with `DEVBOX_ARTIFACTS` (see `config.example`),
including ids printed without a URL.

The same scan records the files each agent wrote (Claude Code's Write and
Edit, Codex patches), so a card counts them and the detail panel lists them
by folder; with nothing selected, the side panel shows the latest ones across
sessions. Click one to preview it: text and images show inline, and anything
up to 1 MB can be downloaded. Markdown is rendered, code is highlighted with
line numbers, JSON is pretty-printed, CSV and TSV show as tables, and HTML is
rendered with scripts off; "Source" shows the raw text. Links in a Markdown file
to other files the agent wrote open in the preview, and "Back" returns. A file under a `DEVBOX_SYNCS` folder is read
from the laptop copy; "Open on laptop" opens text files and images in their
default app and only shows anything else (scripts, apps, PDFs) in its folder. Other
files are read over ssh. Only files the agent wrote can be read this way. In an open
terminal, "Artifacts" in its top bar counts what that session has for you to
open and lists it, so you can preview a file without going back to the
overview.

The theme picker in the top bar starts on your Ghostty theme when it finds
one: the server reads your Ghostty config for its colors (a `light:…,dark:…`
pair follows the system), font, cursor, padding, line height, `font-thicken`,
`bold-is-bright`, and `minimum-contrast`. A few presets sit beside it. Each
theme is a terminal palette, and the page's colors are derived from it and
held to WCAG AA. Ghostty draws its default font from a built-in copy that a
browser can't use, so install that font to see it in the browser too.

Under the session list is a notes pad for the day, saved as Markdown in
`~/.local/share/devbox/notes/YYYY-MM-DD.md` (set `DEVBOX_NOTES_DIR` to move
it). Press `n` to jump to it and Escape to leave. `‹`/`›` step through earlier
days. An empty day offers to carry over the previous day's unchecked
`- [ ]` items. The tab title counts the sessions blocked on you or ready to
review, and the tab icon gets a dot while there are any.

The sidebar lists every session under the same sections with their counts,
one line each, with the same mark as its tile and how long it has been in
that state. Needs-you rows are tinted and add the reason ("Permission
prompt", "Error: rate_limit", "Bell rang"), and a quiet agent shows "quiet
23m". Hover a row for its full name, headline (the title the agent gives its
terminal, which Claude Code and Codex keep current), folder, and whether a
terminal is attached. Drag the sidebar's edge to resize it, or focus the edge
and use ←/→; double-click resets it. Open tabs carry the mark and a word for
what needs you ("needs you", "error", "new", "quiet 23m"), and the Overview
tab counts what needs you, what is working, and what is new. Tabs shrink to
fit like browser tabs, cutting the middle of the name and keeping its last
word, and Delete closes the focused tab. The terminal bar shows where the
agent stands. Click a row to open it in a terminal tab beside the list; each tab is an
ordinary tmux client, so closing the tab detaches without touching the
session. Dragging over text copies it to the laptop clipboard: tmux sends
the selection back and the tab flashes "copied". As with `clipboard-write`
in the Ghostty config here, anything in the visible session can set the
clipboard this way; unlike Ghostty's config, nothing can read it. Claude
Code copies its own selections the same way, and `/copy` copies its last
reply. In an app that takes the mouse without copying, the tab says
"nothing copied" (once per tab); then, or if the browser refuses (Safari
may), hold Option while dragging and press ⌘C, which copies the screen as
drawn. Off a Mac that is Shift-drag, then Ctrl+Insert, since Ctrl+C reaches
the shell. For output longer than the screen, ask the agent to write it to
a file: the preview's "Copy text" copies it, up to the 1 MB the preview
reads. Press `/` to search: Enter attaches a running session, starts the chosen agent in an existing workspace folder, or creates a new one with the
same rules as `devbox --cc <name>` from a synced root. Rows whose names don't
match `[A-Za-z0-9][A-Za-z0-9_-]*` are listed but can't be attached from the
web. The server binds 127.0.0.1 only; the token arrives in the URL
fragment and every request must carry it. The server keeps its token in
`token.json` (mode 0600) in its state dir, `${XDG_CACHE_HOME:-~/.cache}/devbox/web`,
so a tab that was open before a restart keeps working. A token older than
a day, or a token file anyone else can read, is replaced at the next start.
`devbox web stop` deletes the file, so every link printed before it stops
working and the next start mints a new token. Override the port with
`DEVBOX_WEB_PORT` or `--port`.

Drop files on a terminal tab, or on the open terminal, to copy them into
that session's current folder on the host. A name that is already taken
gets a suffix, as in `shot (1).png`, so nothing is overwritten, and new
files are readable only by you. The tab says where each file landed. Files
up to 50 MB; folders are skipped.

When something goes wrong, a status line under the top bar says what failed,
how old the data on screen is, when the next try is, and what to do; Retry
now skips the wait. Before anything has loaded, the same message fills the
page instead.

```
Can't reach HOST               ssh failed or timed out; the last sessions and
                               agent states stay on screen "as of N ago", and
                               it retries every 5 seconds
The dashboard server isn't     the local server stopped; run devbox web
  answering                    (Copy puts it on the clipboard)
This tab's link has expired    the server has a new token, or the tab never
                               had one; run devbox web (Copy puts it on the
                               clipboard) and this tab picks up the new link
                               by itself, or paste the new link into this tab
Agent details unavailable      only the agent probe failed; tiles show the
                               sessions without agent states until it recovers
Waiting on HOST                a refresh has had no answer for 3 seconds
```

When the host answers again the line says so for a few seconds, and terminal
tabs that had given up reconnect by themselves. A terminal tab's bar says why
it is reconnecting, why it gave up, or why an attach was refused.

### Managing synced folders with `devbox sync`

Add or remove Mutagen syncs without hand-editing the config:

```bash
devbox sync ls                              # list configured folders
devbox sync add work ~/Documents/Work       # local ~/Documents/Work ⇄ remote ~/work
devbox sync add work ~/Documents/Work code  # …⇄ remote ~/code (explicit remote name)
devbox sync rm work                         # stop syncing (files kept on both sides)
devbox sync reset work                      # recreate the session from the config
devbox sync reset --stale                   # …only sessions with stale ignores
```

`add` updates `~/.config/devbox/config` (with a `.bak` backup and a validate-or-rollback
guard) and creates the live Mutagen session in one step. `rm` removes the config entry and
terminates the session — it does **not** delete files on either side. Remote path defaults to
the sync name (under the remote home); pass a third arg for a different path, or an absolute path.

Mutagen freezes the ignore list (`DEVBOX_IGNORES` in `lib.sh`) into a session when it is
created, so editing it later never reaches existing sessions. A stale session can sync
remote build trees (`build/`, `env/`) and get stuck scanning millions of files.
`devbox doctor` and `devbox` itself flag stale sessions; `reset` terminates and recreates the
session. The new session has no sync history: files deleted on one side since the last
sync come back, and divergent edits become conflicts. Nothing is deleted. `reset` skips a
sync whose local folder is missing, and `--stale` names configured syncs with no session.

`devbox` also creates the matching remote folder before attaching (tmux would otherwise
silently start in `$HOME`), and warns when that folder's sync is missing, stale, or not
`Watching`.

Each session name is independent and persists on the remote. Closing the tab
only drops the local connection — `devbox <name>` re-attaches. Forgot what's
running? `devbox list`.

### Troubleshooting with `devbox doctor`

If sync or `devbox` stops working — most often after the remote gets recycled
(dev desktops reboot every few days) — run `devbox doctor` for a readiness
verdict based on the current configuration:

```
devbox doctor - host: <your-host>

Core
  [ok] SSH client available

Transport
  [ok] SSH transport explicitly configured
  [i]  mosh checks not required for SSH transport

Remote
  [ok] remote reachable (up 2 days)
  [ok] tmux available on remote PATH
  [ok] remote disk 44% used

Agents
  [i]  Claude Code not installed (optional; needed for devbox --cc)
  [ok] Codex available on remote PATH

Runtime
  [i]  no tmux sessions (normal; devbox <name> starts one)

Sync
  [ok] Mutagen daemon running
  [ok] sync 'work' connected (Watching for changes)

READY - all required checks passed.
```

The four states are pass (`[ok]`), information (`[i]`), warning (`[!]`), and
required failure (`[x]`). The command exits non-zero only for required failures:
SSH, remote tmux, the selected transport, and any configured syncs (including a
session with stale ignores). Mosh is not
required in SSH mode, Mutagen is not required when no syncs are configured, and
zero tmux sessions is a normal state.

Agent CLIs are optional by default. Require one or both when checking readiness
for a specific workflow; the option is repeatable:

```bash
devbox doctor --require-agent cc
devbox doctor --require-agent codex
devbox doctor --require-agent cc --require-agent codex
```

These doctor options do not change the launch command map: `devbox folder-abc`
still opens a shell session named `folder-abc`, while `devbox --cc folder-abc`
and `devbox --codex folder-abc` explicitly launch an agent.

A **remote reboot** (dev desktops patch-reboot weekly) kills the tmux server and
pauses Mutagen — Mutagen auto-reconnects once the host is back, and sessions are
restored on your first `devbox <name>` afterwards:
tmux-resurrect + tmux-continuum snapshot the layout every 15 min and replay
sessions/windows/panes with their working directories on server start. Panes
that were running claude come back as `claude --continue` (resumes the last
conversation in that directory). If a sync shows disconnected long after,
`mutagen sync reset <name>`.

### What `setup-remote.sh` handles

The AL2 packages are unusable, so it builds from source and encodes the fixes:

- **mosh** — the EPEL build links protobuf 3.x but AL2 ships 2.5 (symbol-lookup
  crash); built from source against the system protobuf.
- **openssl** — AL2 has `openssl11` not `openssl-devel`; mosh's `configure`
  wants `openssl.pc`, so the script symlink-shims `openssl11.pc → openssl.pc`.
- **tmux** — system tmux is 1.8 (no `new-session -A`); builds 3.5a to
  `~/.local`, clears the stale 1.8 socket, and deploys [`tmux.conf`](tmux.conf).
- **PATH** — adds `~/.local/bin` via `.zshenv` so mosh's non-login shell finds
  the new binaries.
- **session persistence** — clones tmux-resurrect + tmux-continuum to
  `~/.tmux/plugins/` so sessions survive the weekly host reboot (see
  Troubleshooting above).

## `devbox` vs `dev`

Two different jobs, they compose:

| Command  | Where it runs | What it does |
|----------|---------------|--------------|
| `devbox` | laptop        | connect to the remote desktop (mosh + tmux), or start a remote agent session |
| `devbox --cc` / `devbox --codex` | laptop | open Claude Code / Codex inside a remote tmux session |
| [`dev`](../bin/dev) | inside the remote | open a project workspace (claude / yazi / lazygit) |

Typical flow: `cd` into a synced project locally, then run `devbox --cc` or
`devbox --codex <name>` to land directly in the matching remote directory.
The agent CLIs must be installed on the remote host's PATH; `devbox doctor`
reports whether `claude` and `codex` are present without treating either as a
default requirement. Use `devbox doctor --require-agent cc` or
`--require-agent codex` when that agent is required. If an agent is missing,
the tmux session stays open with a short install/fix hint instead of silently
closing.

## Daily use

- **Connect:** `devbox`. Close the laptop or change networks — reconnect with
  `devbox` and you're back in the same tmux session.
- **Files:** edit locally or on the remote; Mutagen syncs within ~1s. The
  daemon auto-starts at login and runs whether or not you're connected.
- **Sync status:** `mutagen sync list` (state, conflicts), `mutagen sync
  monitor <name>` (live). Conflicts (same file edited both sides) are flagged,
  never auto-resolved — fix the file, then `mutagen sync flush <name>`.
- **Copy/paste:** select with the mouse; tmux copy mode and the Claude Code /
  Codex fullscreen views send the selection to the Mac clipboard (OSC 52).
  Paste with Cmd-V. Ctrl-C interrupts, and Ctrl-V in Claude Code only pastes
  images from the remote's (empty) clipboard. Over mosh, a copy is cut at
  ~12 KB and a copy identical to the previous one is skipped; if one doesn't
  land, hold Shift while selecting to use Ghostty's own selection.

## Session status at a glance

After a day away it's easy to forget what sessions exist and which ones want
your attention. Three surfaces answer that, all fed by the same pipeline:
`devbox status` (CLI table + LLM summary), a Hammerspoon floating widget
(always on top), and an optional SwiftBar menu-bar plugin.

```
 LAPTOP (macOS)                                    │  REMOTE (cloud desktop)
                                                   │
 ┌────────────────────────────┐                    │
 │  Hammerspoon widget        │                    │
 │  (hammerspoon/init.lua)    │                    │
 │  ┌──────────────────────┐  │                    │
 │  │ DEVBOX   🔔 1 need…  │  │  every 30s         │
 │  │ 🔔 abc      zsh · 2m │──┼──────────┐         │
 │  │ ● api    claude · 3h │  │          ▼         │
 │  │ ○ main      zsh · 1d │  │   devbox status --raw
 │  └──────────────────────┘  │          │         │
 │   click row │    drag body │          │         │
 └─────────────┼──────────────┘          │         │
               │                         ▼         │
               │              ┌────────────────┐   │   ┌───────────────────┐
               │              │  bin/devbox    │  ssh  │  tmux server      │
               │              │  status        │───┼──►│  list-sessions -F │
               │              │                │   │   │  list-panes -F    │
               │              │  probe (1 ssh):│◄──┼───│                   │
               │              │  S|name|att|act│   │   │  #{session_*}     │
               │              │  P|…|bell|cmd|path    │  #{window_bell_flag}
               │              │  T|…|host|title│   │   │  #{pane_title}    │
               │              └───────┬────────┘   │   └───────────────────┘
               │                      │            │        ▲          ▲
               │                      ▼            │        │          │
               │              ┌────────────────┐   │     bell rung   title set
               │              │ lib.sh (awk)   │   │     by claude   "devbox:#S"
               │              │ devbox_status_ │   │     (\a on      (set-titles
               │              │ lines: merge   │   │     finish/     in tmux.conf)
               │              │ S+P+T → 1 line │   │     input)      │
               │              │ per session    │   │        │        │
               │              └───────┬────────┘   │   ┌────┴────────┴────┐
               │                      │            │   │ claude / zsh /…  │
               │ name|att|act|bell|cmd|title|path  │   │ (your sessions)  │
               │                      │            │   └──────────────────┘
               │                      ▼            │
               │            back to widget → draw  │
               │                                   │
   ┌───────────▼───────────────────────────┐       │
   │ clickSession(name)                    │       │
   │                                       │       │
   │ 1. AX API: scan Ghostty tab titles    │       │
   │    for "devbox:<name>"                │       │
   │    found? ──► AXPress → focus tab ────┼──► Ghostty tab
   │                                       │    (already attached)
   │ 2. not found? ──► ghostty -e          │       │
   │       devbox <name> ──────────────────┼──► new Ghostty window
   │                                       │    └─► mosh ──► tmux attach
   └───────────────────────────────────────┘       │
```

Three loops tie it together:

1. **Status loop (every 30s):** widget → `devbox status --raw` → one ssh probe
   → tmux formats (`S|` session lines, `P|` pane lines with the bell flag, `T|`
   pane titles) → awk merge in `lib.sh` → `name|attached|activity|bell|cmd|title|path`
   → the widget
   colors each row (🔔 yellow / ● green / ● orange / ○ gray).
2. **Attention loop (event-driven):** a command finishes and rings the bell
   (`\a`) → tmux sets `window_bell_flag` on that window → the next probe picks
   it up → the row turns 🔔 yellow. Same signal Ghostty uses for its tab alert
   — one bell, two surfaces.
3. **Focus loop (on click):** tmux titles each tab `devbox:<session>`
   (`set-titles-string`) → the widget walks Ghostty's accessibility tree for a
   matching tab title → found: `AXPress` focuses the tab; not found:
   `ghostty -e devbox <name>` opens a fresh attached window.

The widget has no state of its own — tmux on the remote is the single source
of truth, `devbox status` is the only pipe, and Ghostty tab titles are the
join key between remote sessions and local tabs.

### Hammerspoon floating widget

`hammerspoon/init.lua` draws an always-on-top panel listing every session:
state icon, name, running command, idle time, and working directory. Yellow 🔔
rows rang their bell (e.g. claude finished and wants input). Click a row to
jump to that session's Ghostty tab (or open one); drag anywhere to move it;
**Ctrl+Opt+D** toggles visibility.

```bash
brew install --cask hammerspoon
mkdir -p ~/.hammerspoon
ln -sf "$PWD/hammerspoon/init.lua" ~/.hammerspoon/init.lua
```

Run that from your checkout. Through the symlink the widget runs the
`bin/devbox` beside its real file, so a `git pull` reaches it on the next
Hammerspoon reload. A copied `init.lua` falls back to
`~/Personal/dotfiles/bin/devbox`.

Grant Hammerspoon **Accessibility** permission (System Settings → Privacy &
Security) — needed for click-to-focus and dragging. Force a refresh from a
shell with `hs -c 'refresh()'`.

### macOS menu-bar status (SwiftBar, optional)

`bin/devbox-status.30s.sh` is a [SwiftBar](https://github.com/swiftbar/SwiftBar)
plugin showing the same status in the menu bar. Install, then symlink:

```bash
brew install --cask swiftbar
ln -sf ~/Personal/dotfiles/bin/devbox-status.30s.sh \
  ~/Library/Application\ Support/SwiftBar/Plugins/
```

The menu bar shows `⬡ 3/7` (3 attached / 7 total), or `⬡ 🔔1` when a session
needs attention. The dropdown lists each session; "Summarize" runs
`devbox status --summary` for a natural-language recap of what work is active.

## Working without a direct route

SSH-based commands (`devbox status/list/sync/doctor`, Mutagen) honor the user's
standard `~/.ssh/config`. Hosts reached through `ProxyJump`, `ProxyCommand`, a
VPN, or another SSH routing mechanism therefore need no provider-specific
configuration in `devbox`.

mosh is the exception: it needs direct UDP access to the host, which an SSH
proxy or jump host does not provide. `devbox` auto-detects the route: direct
TCP:22 access selects mosh; otherwise it uses `ssh -t … tmux` with the same
auto-attach semantics. Work remains persistent because tmux runs remotely; the
SSH fallback only loses mosh's roaming and instant echo. Force a transport with
`DEVBOX_TRANSPORT=mosh|ssh`. `devbox doctor` reports the selected transport and
then verifies the SSH connection end to end.

## Notes

- **Excluded from sync:** VCS internals, `node_modules/`, `build/` (build trees
  may have machine-specific absolute symlinks), virtualenvs (`.venv/`, `venv/`,
  `env/`), Bazel output bases (`_bazel_*/`), Cargo output (`target/release/`,
  `target/debug/`), `*.mov`/`*.mp4`, and caches.
  Adjust the `DEVBOX_IGNORES` array in `lib.sh`.
- **Folders synced** are defined by `DEVBOX_SYNCS` in `~/.config/devbox/config`
  (manage with `devbox sync add`/`rm`).
- **mosh UDP** uses ports 60000–61000; the dev host's firewall must allow
  inbound UDP (open by default on these AL2 hosts).

## Development

Config-mutation logic lives in `lib.sh` (`devbox_config_add`/`rm`,
`devbox_syncs_list`) and is covered by tests. Lint and test with:

```bash
./remote-dev/test/run.sh          # shellcheck + bats
```

Requires `brew install shellcheck bats-core` (note: `~/.toolbox/bin/bats` is a
different tool; the runner resolves real bats-core). Install the pre-commit hook
so checks run automatically when `bin/devbox` or `remote-dev/` files are staged.
This honours a global `core.hooksPath` if you have one, and the hook is a no-op
in repos without `remote-dev/test/run.sh`, so it's safe to install globally:

```bash
hooks="$(git config --get core.hooksPath || echo "$(git rev-parse --show-toplevel)/.git/hooks")"
mkdir -p "$hooks"
ln -sf "$(git rev-parse --show-toplevel)/remote-dev/test/pre-commit" "$hooks/pre-commit"
```
