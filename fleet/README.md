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

## Projects (v2)

A lead groups asks into projects in `projects/<host>.jsonl` and runs one worker per step.
`of-sync` shows each project in OmniFocus and reads your edits back.

```
 lead: fleet project set/step ──> projects/<host>.jsonl ──of-sync──> folder, project, step tasks
 lead: fleet dispatch --project --step ──> worker env FLEET_PROJECT/STEP ──> rows in the project
 you: tick, answer:, new task in the project ──> inbox/mac.jsonl ──> lead
```

```sh
fleet project set --id proj:docs --title "Docs refresh" --folder Fleet/Docs --tag person/alice
fleet project step --project proj:docs --id s1 --title "Draft the page" --due 2026-12-12
fleet dispatch --item slack:C1:17 --folder ~/src/docs --text "draft it" --project proj:docs \
  --step s1
fleet projects --status active
```

`project set` needs `--title` to create; on later calls each flag given replaces that field,
`--tag` replaces the tags and `--item` adds an item. `project step` needs `--title` for a new step
(at most 20). `dispatch --step` marks the step `busy`.

`FLEET_WORKER_SETTINGS=<path>` adds `--settings <path>` to each worker. A project line stays
under 4000 bytes: the CLI cuts the note (max 1500 chars) and step needs to fit. Folder and tag
paths use `/` (`person/alice` is a nested tag). Rows without a project go to `Fleet/Agents`.
A step or project you close in OmniFocus opens again only when the lead changes its state or
status after your tick (to reopen with no real change, set `--status hold` then `--status
active`, or another step state and back).

## Files

| file | role |
|---|---|
| `fleet` | CLI |
| `fleetlib.py` | append, fold, compact, host and folder lookup, plugin registration |
| `of-sync` | OmniFocus mirror of rows and projects and read-back, Omni Automation script inline |
| `claude-plugin/` | Claude Code plugin with the command hooks |
| `install.sh` | per-host setup |
| `test/` | `python3 -m unittest discover -s fleet/test` |
