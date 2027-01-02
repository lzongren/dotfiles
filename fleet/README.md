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
| `fleet hook` | hook JSON on stdin (or Codex notify JSON as argument) to one outbox row; asks `proof.py` |
| `fleet row --id --state` | append a row by hand |
| `fleet rows`, `fleet inbox` | folded rows of all hosts, folded inbox (`--json`, `--state new`) |
| `fleet inbox-add` | append to this host's inbox file |
| `fleet dispatch --item --folder --text` | start `claude` in a new tmux session `cc-<folder>` |
| `fleet dispatch --model NAME --effort LEVEL` | the same, with `claude --model` / `--effort` |
| `fleet dispatch --profile NAME` | the same, with only the MCP servers of `mcp-NAME.json` |
| `fleet dispatch --needs WORD` | the same, on the least busy host that has what the step needs |
| `fleet dispatch --host`, `fleet run-dispatches` | start a worker on another host, by its runner |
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

`FLEET_WORKER_SETTINGS=<path>` adds `--settings <path>` to each worker. Every worker starts with
`--permission-mode auto`. A project line stays
under 4000 bytes: the CLI cuts the note (max 1500 chars); on overflow it keeps only `id`,
`title`, `state`, `kind`, `at`, `session`, `folder`, `host` and `why` of done and dropped steps, then
drops `host` and `why` there and `why` on open steps (`fleet project compact --id` cuts done and
dropped steps that far on demand; earlier lines and `archive/` keep the full steps). If the line is
still too long, `session` and `folder` go too (then `metrics` can miss a re-dispatch and `--resume`
does not check the folder). The step being written keeps all its fields. Last, it cuts the note and
step texts, also of open steps: older text first, the longest first, and what this call wrote only
if it is too long for the line even without the older text. Folder and tag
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
`--model NAME` and `--effort LEVEL` add `claude --model` and `--effort` (also on `--resume`);
without them the worker takes its settings' default. NAME is lowercase letters, digits, `.` and
`-` (2 to 64 chars) with an optional `[1m]`; LEVEL is `low`, `medium`, `high`, `xhigh` or `max`.
Claude can swap a model it cannot use for another one: check the session's model. `--step`
records the model and effort on the step (`''` for the default).
`--profile NAME` adds `claude --strict-mcp-config --mcp-config <file>`, where the file is
`mcp-NAME.json` in the folder of the worker settings: the session starts only those MCP servers and
none from the user scope, a project or a plugin. Hooks, permissions and plugins stay as they are.
`full` adds nothing. A profile with no file is refused. `--step` records it. Without `--profile` a new
worker on this host gets `work` if `mcp-work.json` is there, `--resume` keeps the recorded profile of
that session, and all else (a project lead, `--host`, no single record) gets `full`.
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
note, above your `answer:` section, and `host: <id> (<why>)` when dispatch said why.

`fleet ask` is the one way a lead asks you something. It writes the step (kind and state `ask`,
waiting on `user`), appends one line to `asks/<host>.jsonl`, prints the last 5 asks of all hosts
and then the line to post: `ASK <project>#<step>: <question> (rec: <rec>) <link> | evidence:
<e1>; <e2> | options: :one: <rec>; :two: <option 2> | checked: <checked> | answer: tap ...`, the
`options` part only with `--option`. Each `--option` (at most 9, the first one the rec) is one
answer the human can tap as a `:one:`..`:nine:` reaction on the post; `:+1:` takes the rec and
`:-1:` says no. A tick on an ask step means "take the rec". It posts nothing. It exits 2 with one
line on stderr when the question is empty or over 600 characters, the rec is empty, an `--option`
is blank or repeats another one, there are more than 9 or the first is not the rec, `--evidence`
(1 to 5, each a URL, a `path:line` or `cmd -> result`, <= 300 chars) or `--checked` (what the lead
opened or re-ran and what it showed, <= 300 chars) is missing or bad, or an open ask step in the
project has the same question (case, spaces and punctuation ignored); `--replace` asks it again.
`fleet project step` takes the same two flags, optional. Both are stored on the step and shown
on the page and in the OmniFocus step note (`evidence: ...`, `checked: ...`).

## Proof of a `DONE:`

Put a program `proof.py` beside the worker settings (`FLEET_WORKER_SETTINGS`) and no crew session is
done without its yes. Without that file, or without a `FLEET_ROLE`, nothing is checked; but once
there is a folder `proofs` in `FLEET_DIR`, a crew session closes nothing without that file.

```
 Stop of a worker or plead ─> fleet hook ─> proof.py stop ─> {"verdict", "n", "reason"}
   refused, n <= 3: row busy "proof refused (n of 3): ...", the turn goes on with the reason
   refused, n > 3:  row ask  "UNPROVEN: <last line>"
   ok, unchecked, free, or no answer in --check-limit seconds: the row as without a check
 project step --state done ─> proof.py step --project --step [--evidence ...] [--checked]
 project set --status done ─> proof.py project --project
   exit 0: written. Any other: nothing is written, exit 3, its stderr says why
```

`stop` gets the hook JSON on stdin; `n` counts the refusals in a row. A step that is `done` already
and a new step of the kind `ask` or `wait` are not checked, and a worker closes no step. Keep the
`timeout` of the Stop hook in `hooks.json` above its `--check-limit`: a hook that runs out of time
writes no row.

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

## Workers on another host

`fleet dispatch --host <id|mac>` asks the runner of another host to start the worker there. It
writes the prompt and then one row into the synced folder and prints the session id. It starts
nothing on this host. Status comes back as that host's outbox rows, and files come back in
`results/<session id>/`.

```
 this host                         ~/fleet (synced)                   other host
 fleet dispatch --host mac ──────> dispatch/<me>/<sid>.txt  prompt ──> fleet run-dispatches
                           ──────> dispatch/<me>.jsonl      row    ──>  (launchd or cron, 60 s)
 fleet rows        <────────────── outbox/<host>.jsonl      rows   <──  tmux new-session ..
 cp results/<sid>  <────────────── results/<sid>/           files  <──   claude --permission-mode
 fleet dispatch    <────────────── hosts/<host>.json        beat   <──   auto, $FLEET_RESULTS
```

```sh
fleet dispatch --host mac --item i --folder ~/fleet-work/notes --name mac-notes \
  --text 'copy the notes into $FLEET_RESULTS' --project proj:docs --step s3
fleet send --row <session id> --text /exit   # goes to that host's runner
fleet run-dispatches --settings ~/worker-settings.json   # what the runner job runs
```

`--host mac` is the one host whose runner reports `darwin` (fresh runners first); a host id works
too. Dispatch exits 1 when that host's runner has not written `hosts/<id>.json` in 10 minutes. It
needs `--name` and refuses `--resume` and `--role plead`; `--resume` without `--host` refuses a
session that ran on another host. A folder under `$HOME` is stored as
`~/<path>` and the runner expands it with its own home. The order of writes is the busy step
(`host` is set on it), then the prompt, then the row. `project step --session` takes a session
UUID (or `''`) and refuses to change the session of a step busy on another host's dispatch unless
the same call sets another `--state`.

Each run rewrites `hosts/<id>.json`: `{"v", "id", "os", "at", "subagents"}`. `subagents` counts
the Agent and Workflow sub-agents that run inside this host's claude workers, which have no row of
their own: `{"total": N, "by_session": {"<session id>": n}}`. For each claude row of this host that
is not `gone`, n is the number of `~/.claude/projects/*/<session id>/subagents/agent-*.jsonl` and
`.../subagents/workflows/*/agent-*.jsonl` files changed in the last 120 s. Only file mtimes are
read. Codex rows and sessions with no fresh file are left out; a host with no runner has no field.
The number means "wrote in the last 120 s", not "running": a sub-agent in a long tool call
drops out, and one that just finished stays in for up to 120 s.

The beat also has `load` (the 1-minute load average) and `cores`, for `--needs` below.

It also has `sessions`, which counts every Claude session of the host, fleet row or not, so
a reader can count the sessions that have no row and draw a 24 h chart. A transcript is a main
session (`~/.claude/projects/*/<id>.jsonl`), a sub-agent (`.../<id>/subagents/agent-*.jsonl`) or a
workflow agent (`.../<id>/subagents/workflows/*/agent-*.jsonl`), in that order in each triple:

```json
{"fresh": {"<session id>": [main, subagent, workflow]},
 "buckets": {"start": 1798200000, "step": 300, "series": [[main, subagent, workflow], null]}}
```

`fresh` has each session with a transcript changed in the last 120 s. `series` has the 288
five-minute buckets of the 24 h before the current bucket, oldest first; a transcript counts once in
a bucket when its mtime falls in it at a run. A bucket is `null` when no run happened in it (runner
stopped or host asleep), so a reader can tell "no data" from 0. The runner keeps the open buckets in
`$FLEET_STATE_DIR/sessions.json` (hashes of transcript paths and counts, not synced). The beat holds
session ids and counts only: no paths, project names or titles. Readers ignore keys they do not
know, and must check types and bounds, because a beat is synced data from another host.

The runner takes each row to its own host id once. It records the ids in
`$FLEET_STATE_DIR/dispatch-taken.jsonl` (default `~/.local/state/fleet`, not synced). A row is
data that any process on any host can write, so the runner chooses everything that runs. The
row gives only the item, folder, tmux name, project, step, prompt, `model`, `effort` and `profile`
(`fleet dispatch --model --effort --profile`). The runner gives the rest: its `--settings` (refused if
missing or in `FLEET_DIR`), `FLEET_CLAUDE`, `FLEET_TMUX`, `FLEET_ROLE=worker`,
`--permission-mode auto`, and an argv with no shell. Other row keys are ignored, so a runner
from before `--model` starts the worker on its settings default, and one from before `--profile`
starts it with every MCP server: update the runner first. The profile file is the runner's own,
beside its `--settings`.

It refuses a row (an outbox row `gone`, need `dispatch refused: <why>`) when the id is not a
UUID, `from` is not the name of its file, the row is over 1 hour old, the folder is not below
`FLEET_WORK_DIR` (default `~/fleet-work`) after symlinks or is in `FLEET_DIR`, the name, project,
step, model, effort or profile is bad (the checks of `fleet dispatch`), the profile has no file on
this host, the tmux session exists, or the
prompt is over 10000 bytes. It waits (and tries again on the next run) while the prompt file
is missing or its sha256 differs, or while the dispatcher's project file does not show that
step busy with this session. Each time the reason a row waits changes, it writes one outbox
row `wait`, need `dispatch waits: <why>` (ids and reasons in `dispatch-waited.jsonl`). Claude
runs a folder's `.claude/settings.json` hooks, so a folder in a synced tree would let another
host choose code.
It refuses a `send` row with no live session of its own dispatches, or with bad text, on its
stderr only: a gone row there would show a worker that never ran. Each tmux call has a 10 s
timeout. The worker gets `FLEET_DIR`, `FLEET_HOST` and `FLEET_RESULTS`, so its hooks write where
the runner reads.

On macOS, `FLEET_WORKER_SETTINGS=<path> fleet/install.sh` also copies `fleet` and
`claude-plugin/` to `~/.local/share/fleet-of-sync` (launchd jobs and their children may not read
`~/Documents`), points `env.CLAUDE_CODE_PLUGIN_DIRS` at that copy, and adds the launchd job
`io.github.dotfiles.fleet.runner` (60 s, `RunAtLoad`, `AbandonProcessGroup`, log
`~/Library/Logs/fleet-runner.log`). The job records `PATH`, `LANG`, `FLEET_TMUX`, `FLEET_CLAUDE`,
`FLEET_DIR`, `FLEET_HOST` and `FLEET_WORK_DIR` from the install shell. It says `runner: not
installed (<why>)` and adds no job when `FLEET_WORKER_SETTINGS` is not a file, tmux is missing or
older than 3.0, or `claude --help` has no `auto` mode. On other hosts, run `fleet run-dispatches`
from cron.

### Which host: `--needs`

The lead says what the step cannot do without; code picks the host and says why.

```
 --needs WORD ──> needs.json: the hosts that have it
   ──> out: no fresh beat, sign-in over, no load in the beat
   ──> lowest (load + 3 for each dispatch of the last 5 minutes) / cores
   ──> stderr "fleet: host <id>: <why>", and `host` and `why` on the step
```

`needs.json` lies beside the worker settings and lists the host ids for each word:

```json
{"nothing": ["build-1", "build-2", "desk-1"], "big": ["build-1"],
 "mac": ["mac-1"], "files": ["desk-1"]}
```

- `--host` wins. `--resume` and `--role plead` stay here and need no word. For these three the
  reason is the flag itself, also without `needs.json`. With that file, each other dispatch without
  a word is refused, and the error lists the words; without it there is no `--needs`.
- A beat is fresh for 5 minutes. Where only one host can be meant (one in the list, or the one that
  has the folder), it is fresh for 10 and needs no load. The sign-in is the row `signin@<host>`:
  `done` and at most 12 hours old. No such row: `sign-in not checked`. At the same load the first
  host of the list wins.
- No host fits: the worker starts here, and the line says so. When this host does not have the word,
  dispatch is refused, nothing starts, and the error says when each host of the word was last seen.
- A word that other hosts have needs `--name` and a folder below `FLEET_WORK_DIR`. If this host has
  it too, the step stays here when the folder exists here or the step has an `allow/` tag. Else a
  folder goes to the host of its last dispatch, if that one has the word and fits. When the worker
  starts somewhere else, the reason says where its folder is. Give two steps with one new folder one
  after the other: at the same moment they can go to two hosts.
- The worker gets `FLEET_RESULTS` on this host too, because its prompt was written before the host
  was known.
- The choice is made under a lock and counted in `$FLEET_STATE_DIR/placed.json`, so dispatches in
  the same second see each other. One that is refused later counts too, for its 5 minutes.

## Files

| file | role |
|---|---|
| `fleet` | CLI |
| `fleetlib.py` | append, fold, compact, host and folder lookup, plugin registration |
| `of-sync` | OmniFocus mirror of rows and projects and read-back, Omni Automation script inline |
| `claude-plugin/` | Claude Code plugin with the command hooks |
| `install.sh` | per-host setup |
| `test/` | `python3 -m unittest discover -s fleet/test` |
