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
| `fleet ask --project --step --question --rec --evidence --checked` | put one question to you as an `ask` step |
| `fleet metrics`, `fleet page --out` | per-day flow metrics; static HTML worklog |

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
(at most 20). `dispatch --step` marks the step `busy` and records its tmux session name.

`FLEET_WORKER_SETTINGS=<path>` adds `--settings <path>` to each worker. A project line stays
under 4000 bytes: the CLI cuts the note (max 1500 chars) and step needs to fit. Folder and tag
paths use `/` (`person/alice` is a nested tag). Rows without a project go to `Fleet/Agents`.
A step or project you close in OmniFocus opens again only when the lead changes its state or
status after your tick (to reopen with no real change, set `--status hold` then `--status
active`, or another step state and back).

## Close the loop (v3)

A project tracks its phase (`build` > `review` > `merged` > `deploying` > `monitoring` > `done`),
up to 10 links (review, pipeline, ticket, chat thread) and its owner (`lead`, or `plead:<name>` for
a project lead). Steps get a kind and the session of the worker that ran them.

```sh
fleet project set --id proj:docs --phase review --owner plead:ana
fleet project link --project proj:docs --url https://example.com/pr/7 --kind pr --state open \
  --seen 2026-12-09T10:00:00Z
fleet project step --project proj:docs --id s2 --title "Fix review notes" --kind review-fix
fleet dispatch --item i --folder ~/src/docs --project proj:docs --step s2 --resume <session> \
  --text "address the new review comments"
fleet dispatch --item i --folder ~/src/new --role plead --name lead-docs --settings w.json \
  --project proj:docs --text-file prompt.md
```

`project link` upserts by url (`--kind` needed for a new link: `cr pr pipeline ticket slack`).
`dispatch --resume` runs `claude --resume <session>` with the text as the next turn; with `--step`
it records the session and folder on the step (a fresh dispatch records its new one) and refuses
to resume that step in another folder. `--role` sets `FLEET_ROLE` (default `worker`; rows carry it
as `role`), `--settings` overrides `FLEET_WORKER_SETTINGS` (both resolve against your cwd),
`--name` is the exact tmux session (an error if it exists), `--folder` is created when missing.
Give `--text` or `--text-file` (at most 10000 bytes, a tmux limit), not both. Links are never cut:
a project whose links do not fit in one line is refused.

OmniFocus: project tag `phase/<phase>` (other `phase/*` tags go), `owner/lead` or `owner/<name>`
for a project lead, step tag `kind/<kind>`, and one note line per link `<kind> <state> <url>`
above your `answer:` section.

## Ask the human

```sh
fleet project step --project proj:docs --id s2 --rec "take plan B" --waiting-on user
fleet project step --project proj:docs --id s2 --state done --answer "B" --waiting-on lead
fleet ask --project proj:docs --step q1 --question "Merge now or after the bake?" \
  --rec "after the bake" --link https://example.com/pr/7 \
  --evidence "src/app.py:535-542 (app@1a2b3c4)" --evidence "make test -> 2 failed" \
  --checked "read app.py:535-542: only the final reply is kept"
```

Steps carry `rec` (the lead's recommendation), `answer` (the human's answer) and `waiting_on`
(`lead`, `user` or a name). `of-sync` adds `rec: ...` and `waiting on: ...` lines to the step
note, above your `answer:` section.

`fleet ask` is the one way a lead asks you something. It writes the step (kind and state `ask`,
waiting on `user`), appends one line to `asks/<host>.jsonl`, prints the last 5 asks of all hosts
and then the line to post: `ASK <project>#<step>: <question> (rec: <rec>) <link> | evidence:
<e1>; <e2> | checked: <checked> | answer: reply in the thread, or tick in OmniFocus = rec, or note
'answer: ...'`. A tick on an ask step means "take the rec". It posts nothing. It exits 2 with one
line on stderr when the question is empty or over 600 characters, the rec is empty, `--evidence`
(1 to 5, each a URL, a `path:line` or `cmd -> result`, <= 300 chars) or `--checked` (what the lead
opened or re-ran and what it showed, <= 300 chars) is missing or bad, or an open ask step in the
project has the same question (case, spaces and punctuation ignored); `--replace` asks it again.
`fleet project step` takes the same two flags, optional. Both are stored on the step and shown
on the page and in the OmniFocus step note (`evidence: ...`, `checked: ...`).

## Metrics

```sh
fleet metrics --since 2026-12-01 [--json]
```

Read-only, per UTC day, from the live files and the `archive/` copies that `compact` keeps
(each distinct line counts once): asks opened, asks answered and the median minutes from ask to
done, steps done, steps re-dispatched (session changed), first-pass rate (done steps never
re-dispatched or done before), median lead time from the first inbox item to project `done`,
open steps by `waiting_on` at the end of the day, and rows that went `gone` without a
`DONE:`/`ASK:`/`NEXT:` need.

## Worklog page

```sh
fleet page --out ~/fleet-page/index.html
```

Writes one static HTML file (inline CSS, no scripts, no external assets) by temp file and
rename: projects by folder with a `Lead: <owner> · Crew: <n> (<names>)` line (the same line
heads the OmniFocus project note; crew are the project's rows not `gone` and its `busy` steps,
named by tmux session or `dispatch --name`), their links, steps and the rows bound to them, an
"Other sessions" section for rows with no project, and the last 20 asks. Every value is HTML-escaped;
only `http(s)` URLs become links. It does not serve the file.

Icons: when `<dir>/<name>.svg` exists (`<dir>` is `FLEET_ICONS`, default `~/.config/fleet/icons`),
the page inlines it before that lead or crew name; a `fam-owl` name with no file of its own uses
`owl.svg`. A file is skipped unless it parses as SVG with only shape elements and has no script,
`href`, image, `url(`, `on*` attribute, comment or DOCTYPE.

## Files

| file | role |
|---|---|
| `fleet` | CLI |
| `fleetlib.py` | append, fold, compact, host and folder lookup, plugin registration |
| `of-sync` | OmniFocus mirror of rows and projects and read-back, Omni Automation script inline |
| `claude-plugin/` | Claude Code plugin with the command hooks |
| `install.sh` | per-host setup |
| `test/` | `python3 -m unittest discover -s fleet/test` |
