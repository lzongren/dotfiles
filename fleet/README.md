# fleet

TL;DR: each Claude Code or Codex session writes its state (`busy`, `ask`, `done`, `wait`,
`gone`) as a JSON line into `~/fleet`, a folder that Mutagen syncs between hosts. On the Mac,
`of-sync` mirrors the rows into the OmniFocus project `Agents` and turns your edits there
(tick, `answer:` note, new task tagged `agent`) into inbox items for a lead agent.

```
 any host                                  ~/fleet (one writer per file)
 ┌───────────────────────────────┐        ┌──────────────────────────────┐
 │ Claude/Codex hook: fleet hook │──────> │ outbox/<host>.jsonl  rows    │──┐
 │ cron: fleet reap              │──────> │ inbox/<host>.jsonl   lead    │──┤
 │ lead: fleet dispatch / send   │ <───── │ inbox/mac.jsonl      OF edits│<─┼──┐
 └───────────────────────────────┘        └──────────────────────────────┘  │  │
 Mac launchd 60 s: of-sync ── osascript ── OmniFocus <────────────────────────┘  │
                              project "Agents" + Inbox ── your edits ────────────┘
```

Readers fold each file: the last line per `id` wins. Writers append under `flock`.
Inbox: the lead's `<host>.jsonl` row wins over `mac.jsonl`; its empty text/folder/ref keep mac's.

## Install

```sh
fleet/install.sh --dry-run   # show what it would change
fleet/install.sh
```

It links `fleet` into `~/.local/bin`, adds `claude-plugin/` to `env.CLAUDE_CODE_PLUGIN_DIRS`
in `~/.claude/settings.json` (backup `settings.json.before-fleet`; invalid JSON is left as
is), sets Codex `notify` if `config.toml` has none, and on macOS adds a launchd job for
`of-sync` and a `devbox sync` for `~/fleet`. The first `of-sync` run asks for permission
to control OmniFocus.

Host label: `FLEET_HOST`, else the first line of `~/.config/fleet/host`, else the short
hostname. Folder: `FLEET_DIR`, default `~/fleet`.

## Commands

| command | does |
|---|---|
| `fleet hook` | hook JSON on stdin (or Codex notify JSON as argument) to one outbox row |
| `fleet row --id --state` | append a row by hand |
| `fleet rows`, `fleet inbox` | folded rows of all hosts, folded inbox (`--json`, `--state new`) |
| `fleet inbox-add` | append to this host's inbox file |
| `fleet dispatch --item --folder --text` | start `claude` in a new tmux session `cc-<folder>` |
| `fleet send --row --text` | type text into the row's tmux pane, then Enter |
| `fleet reap`, `fleet compact` | mark rows of dead pids `gone`; rewrite files over 500 lines |

## Files

| file | role |
|---|---|
| `fleet` | CLI |
| `fleetlib.py` | append, fold, compact, host and folder lookup, plugin registration |
| `of-sync` | OmniFocus mirror and read-back, Omni Automation script inline |
| `claude-plugin/` | Claude Code plugin with the command hooks |
| `install.sh` | per-host setup |
| `test/` | `python3 -m unittest discover -s fleet/test` |
