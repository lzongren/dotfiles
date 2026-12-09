from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import fleetlib as fl  # noqa: E402

FLEET = str(HERE / "fleet")

STUB_TMUX = """#!{python}
import json, os, subprocess, sys
with open(os.environ["STUB_LOG"], "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
cmd = sys.argv[1]
if cmd == "show":
    print(os.environ.get("STUB_CC", ""))
elif cmd == "display":
    print("work:2")
elif cmd == "has-session":
    sys.exit(0 if sys.argv[3] in os.environ.get("STUB_HAVE", "").split(",") else 1)
elif cmd == "new-session":
    subprocess.call(sys.argv[sys.argv.index("--") + 1 :])
"""

STUB_CLAUDE = """#!{python}
import json, os, sys
with open(os.environ["STUB_CLAUDE_LOG"], "w") as fh:
    fh.write(json.dumps(sys.argv[1:]))
"""


def load_script(name: str, file: str) -> Any:
    loader = SourceFileLoader(name, str(HERE / file))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def load_of_sync() -> Any:
    return load_script("of_sync", "of-sync")


class FleetCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.log = self.root / "tmux.log"
        tmux = self.root / "tmux"
        tmux.write_text(STUB_TMUX.format(python=sys.executable))
        tmux.chmod(0o755)
        claude = self.root / "claude"
        claude.write_text(STUB_CLAUDE.format(python=sys.executable))
        claude.chmod(0o755)
        self.env = {
            "FLEET_DIR": str(self.root / "fleet"),
            "FLEET_HOST": "hosta",
            "FLEET_TMUX": str(tmux),
            "FLEET_CLAUDE": str(claude),
            "STUB_LOG": str(self.log),
            "STUB_CLAUDE_LOG": str(self.root / "claude.json"),
        }
        patcher = mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in ("TMUX_PANE", "FLEET_ITEM", "STUB_CC", "STUB_HAVE"):
            os.environ.pop(key, None)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def fleet(
        self, *args: str, stdin: str = "", env: Optional[Dict[str, str]] = None
    ) -> "subprocess.CompletedProcess[str]":
        full = dict(os.environ, **(env or {}))
        argv = [sys.executable, FLEET] + list(args)
        return subprocess.run(argv, input=stdin, env=full, capture_output=True, text=True)

    def tmux_calls(self) -> List[List[str]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def rows(self) -> Dict[str, fl.Row]:
        return fl.fold(fl.read(fl.outbox_path()))


class LibTest(FleetCase):
    def test_fold_last_line_per_id_wins(self) -> None:
        path = fl.outbox_path()
        for rid, state in (("a", "busy"), ("b", "busy"), ("a", "done")):
            fl.append(path, {"id": rid, "state": state})
        with open(str(path), "a") as fh:
            fh.write("not json\n")
        folded = fl.fold(fl.read(path))
        self.assertEqual({k: v["state"] for k, v in folded.items()}, {"a": "done", "b": "busy"})

    def test_long_line_is_cut_below_limit(self) -> None:
        line = fl.encode({"id": "a", "need": "x" * 10000, "text": "y" * 50})
        self.assertLess(len(line), fl.MAX_LINE)
        self.assertEqual(json.loads(line)["text"], "y" * 50)

    def test_compact_keeps_folded_set_and_drops_old_gone(self) -> None:
        path = fl.outbox_path()
        for n in range(520):
            fl.append(path, {"id": "r{}".format(n % 5), "state": "busy", "at": fl.now()})
        fl.append(path, {"id": "old", "state": "gone", "at": "2000-01-01T00:00:00Z"})
        fl.append(path, {"id": "new", "state": "gone", "at": fl.now()})
        self.assertTrue(fl.compact(path))
        ids = [r["id"] for r in fl.read(path)]
        self.assertEqual(sorted(ids), ["new", "r0", "r1", "r2", "r3", "r4"])
        self.assertFalse(fl.compact(path))

    def test_two_processes_append_without_loss(self) -> None:
        path = fl.outbox_path()
        code = (
            "import sys; sys.path.insert(0, {here!r}); import fleetlib as fl, pathlib\n"
            "for n in range(300):\n"
            "    row = {{'id': sys.argv[1] + str(n), 'need': 'x' * 3000}}\n"
            "    fl.append(pathlib.Path({path!r}), row)"
        ).format(here=str(HERE), path=str(path))
        procs = [subprocess.Popen([sys.executable, "-c", code, tag]) for tag in ("p", "q")]
        for proc in procs:
            self.assertEqual(proc.wait(), 0)
        lines = path.read_text().splitlines()
        self.assertEqual(len(lines), 600)
        self.assertEqual(len(fl.fold(fl.read(path))), 600)

    def test_host_from_config_file(self) -> None:
        os.environ.pop("FLEET_HOST")
        cfg = self.root / ".config/fleet/host"
        cfg.parent.mkdir(parents=True)
        cfg.write_text("laptop\n")
        with mock.patch.object(Path, "home", return_value=self.root):
            self.assertEqual(fl.host(), "laptop")


class PluginTest(FleetCase):
    def setUp(self) -> None:
        super().setUp()
        self.settings = self.root / "home/.claude/settings.json"
        self.backup = Path(str(self.settings) + ".before-fleet")
        self.plugin = str(HERE / "claude-plugin")

    def register(self, dry: bool = False) -> int:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return fl.register_plugin(self.settings, self.plugin, dry)

    def test_fresh_file_is_created_private(self) -> None:
        self.assertEqual(self.register(), 0)
        self.assertEqual(
            json.loads(self.settings.read_text()), {"env": {fl.PLUGIN_DIRS: self.plugin}}
        )
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.backup.exists())

    def test_appends_keeping_order_and_backs_up_once(self) -> None:
        self.settings.parent.mkdir(parents=True)
        old = (
            '{"model": "m", "env": {"A": "1", "%s": "/p1:/p2", "B": "2"}, "z": [1]}'
            % fl.PLUGIN_DIRS
        )
        self.settings.write_text(old)
        self.assertEqual(self.register(), 0)
        data = json.loads(self.settings.read_text())
        self.assertEqual(list(data), ["model", "env", "z"])
        self.assertEqual(list(data["env"]), ["A", fl.PLUGIN_DIRS, "B"])
        self.assertEqual(data["env"][fl.PLUGIN_DIRS], "/p1:/p2:" + self.plugin)
        self.assertEqual(
            (self.backup.read_text(), self.backup.stat().st_mode & 0o777), (old, 0o600)
        )
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)

        after = self.settings.read_bytes()
        self.assertEqual(self.register(), 0)
        self.assertEqual(self.settings.read_bytes(), after)
        self.assertEqual(self.backup.read_text(), old)
        self.assertEqual(
            sorted(p.name for p in self.settings.parent.iterdir()),
            ["settings.json", "settings.json.before-fleet"],
        )

    def test_invalid_json_and_dry_run_change_nothing(self) -> None:
        self.settings.parent.mkdir(parents=True)
        for text, dry, code in (("{oops", False, 1), ('{"env": []}', False, 1), ("{}", True, 0)):
            with self.subTest(text=text):
                self.settings.write_text(text)
                self.assertEqual(self.register(dry), code)
                self.assertEqual(self.settings.read_text(), text)
                self.assertFalse(self.backup.exists())

    def test_symlinked_settings_stays_a_link(self) -> None:
        real = self.root / "dotfiles-settings.json"
        real.write_text("{}")
        self.settings.parent.mkdir(parents=True)
        self.settings.symlink_to(real)
        self.assertEqual(self.register(), 0)
        self.assertTrue(self.settings.is_symlink())
        self.assertIn(self.plugin, real.read_text())

    def test_install_dry_run_prints_the_change_only(self) -> None:
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text("{}")
        env = dict(os.environ, HOME=str(self.root / "home"), CODEX_HOME=str(self.root / "none"))
        argv = [str(HERE / "install.sh"), "--dry-run"]
        done = subprocess.run(argv, env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        want = "+ set env.{}={} in {}".format(fl.PLUGIN_DIRS, self.plugin, self.settings)
        self.assertIn(want, done.stdout.splitlines())
        self.assertNotIn("load the hooks plugin", done.stdout)
        self.assertEqual(self.settings.read_text(), "{}")


class HookTest(FleetCase):
    def hook(self, payload: Dict[str, Any], **env: str) -> fl.Row:
        payload = dict({"session_id": "s1", "cwd": "/w/proj"}, **payload)
        done = self.fleet("hook", stdin=json.dumps(payload), env=env)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout, "")
        return self.rows()["s1"]

    def test_claude_events(self) -> None:
        cases: List[Tuple[Dict[str, Any], Dict[str, str], str, str]] = [
            ({"hook_event_name": "SessionStart"}, {}, "done", ""),
            ({"hook_event_name": "SessionStart", "source": "resume"}, {}, "done", ""),
            ({"hook_event_name": "SessionStart", "source": "compact"}, {}, "busy", ""),
            (
                {"hook_event_name": "UserPromptSubmit", "prompt": "fix it\nnow"},
                {},
                "busy",
                "fix it",
            ),
            (
                {
                    "hook_event_name": "PreToolUse",
                    "tool_name": "AskUserQuestion",
                    "tool_input": {"questions": [{"question": "Which one?"}]},
                },
                {},
                "ask",
                "Which one?",
            ),
            ({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion"}, {}, "busy", ""),
            (
                {
                    "hook_event_name": "Notification",
                    "notification_type": "permission_prompt",
                    "message": "Claude needs your permission",
                },
                {},
                "ask",
                "Claude needs your permission",
            ),
            (
                {
                    "hook_event_name": "PermissionRequest",
                    "tool_name": "Bash",
                    "tool_input": {"command": "ls"},
                },
                {},
                "ask",
                "allow Bash ls",
            ),
            ({"hook_event_name": "Stop"}, {"STUB_CC": "busy"}, "done", ""),
            ({"hook_event_name": "Stop"}, {"STUB_CC": "wait"}, "wait", ""),
            ({"hook_event_name": "SessionEnd"}, {}, "gone", ""),
        ]
        for payload, env, state, need in cases:
            with self.subTest(payload=payload, env=env):
                row = self.hook(payload, TMUX_PANE="%7", FLEET_ITEM="slack:C1:1", **env)
                self.assertEqual((row["state"], row["need"]), (state, need))
                self.assertEqual(row["agent"], "claude")
                self.assertEqual(row["folder"], "/w/proj")
                self.assertEqual(row["link"], "tmux:work:2")
                self.assertEqual(row["item"], "slack:C1:1")
                self.assertEqual(row["host"], "hosta")
                self.assertEqual(row["pid"], os.getpid())
        self.assertIn(["show", "-wv", "-t", "%7", "@cc"], self.tmux_calls())

    def test_stop_rereads_busy_cc_once(self) -> None:
        cli = load_script("fleet_cli", "fleet")
        for seq, state, reads in ((["busy", "wait"], "wait", 2), (["wait"], "wait", 1)):
            with self.subTest(seq=seq):
                calls = iter(seq)
                read: List[str] = []

                def cc() -> str:
                    read.append(next(calls))
                    return read[-1]

                self.assertEqual(cli.hook_state({"hook_event_name": "Stop"}, cc), state)
                self.assertEqual(len(read), reads)

    def test_idle_notice_leaves_the_row_alone(self) -> None:
        cli = load_script("fleet_cli", "fleet")
        idle = {"hook_event_name": "Notification", "notification_type": "idle_prompt"}
        self.assertIsNone(cli.hook_state(idle, lambda: ""))

    def test_hook_takes_under_a_second(self) -> None:
        payload = json.dumps({"session_id": "s1", "cwd": "/w", "hook_event_name": "Stop"})
        start = time.monotonic()
        self.fleet("hook", stdin=payload, env={"TMUX_PANE": "%7", "STUB_CC": "busy"})
        self.assertLess(time.monotonic() - start, 1.0)

    def test_plugin_registers_ask_events(self) -> None:
        hooks = json.loads((HERE / "claude-plugin/hooks/hooks.json").read_text())["hooks"]
        self.assertLessEqual({"Notification", "PermissionRequest"}, set(hooks))

    def test_codex_hook_events(self) -> None:
        cases: List[Tuple[Dict[str, Any], str, str]] = [
            ({"hook_event_name": "SessionStart"}, "done", ""),
            ({"hook_event_name": "UserPromptSubmit", "prompt": "go"}, "busy", "go"),
            (
                {
                    "hook_event_name": "PermissionRequest",
                    "tool_name": "Bash",
                    "tool_input": {"command": "rm x"},
                },
                "ask",
                "allow Bash rm x",
            ),
            ({"hook_event_name": "Stop", "last_assistant_message": "All set."}, "done", "All set."),
            ({"hook_event_name": "SessionEnd"}, "gone", ""),
        ]
        for payload, state, need in cases:
            with self.subTest(payload=payload):
                row = self.hook(dict(payload, turn_id="t1", model="m"))
                self.assertEqual((row["agent"], row["state"], row["need"]), ("codex", state, need))
                self.assertEqual(row["link"], "")

    def test_codex_notify_argv(self) -> None:
        payload = {
            "type": "agent-turn-complete",
            "thread-id": "th1",
            "cwd": "/w/cx",
            "last-assistant-message": "Done.\nmore",
        }
        done = self.fleet("hook", "--agent", "codex", json.dumps(payload))
        self.assertEqual(done.returncode, 0)
        row = self.rows()["th1"]
        self.assertEqual((row["agent"], row["state"], row["folder"]), ("codex", "done", "/w/cx"))
        self.assertEqual(row["need"], "Done.")

    def test_other_events_and_bad_input_write_nothing(self) -> None:
        for stdin in ('{"hook_event_name": "PreToolUse", "tool_name": "Bash"}', "garbage"):
            done = self.fleet("hook", stdin=stdin)
            self.assertEqual(done.returncode, 0)
        self.assertEqual(self.rows(), {})


class CommandTest(FleetCase):
    def test_row_rows_and_inbox(self) -> None:
        self.assertEqual(self.fleet("row", "--id", "x", "--state", "ask").returncode, 0)
        self.fleet("row", "--id", "y", "--state", "busy", env={"FLEET_HOST": "hostb"})
        rows = json.loads(self.fleet("rows", "--json").stdout)
        self.assertEqual(
            sorted((r["host"], r["id"]) for r in rows), [("hosta", "x"), ("hostb", "y")]
        )
        self.fleet("inbox-add", "--id", "i2", "--source", "slack", "--kind", "task", "--text", "b")
        add = ["inbox-add", "--id", "i3", "--source", "slack", "--kind", "task", "--text", "c"]
        self.fleet(*(add + ["--state", "done"]))
        items = json.loads(self.fleet("inbox", "--state", "new", "--json").stdout)
        self.assertEqual([i["id"] for i in items], ["i2"])

    def test_reap_marks_dead_pid_gone(self) -> None:
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        me = os.getpid()
        path = fl.outbox_path()
        fl.append(path, {"id": "dead", "state": "busy", "pid": dead.pid})
        fl.append(path, {"id": "live", "state": "busy", "pid": me, "start": fl.proc_start(me)})
        fl.append(path, {"id": "reused", "state": "ask", "pid": me, "start": "Thu Jan  1 1970"})
        fl.append(path, {"id": "nopid", "state": "busy", "pid": 0})
        self.assertEqual(self.fleet("reap").returncode, 0)
        states = {k: v["state"] for k, v in self.rows().items()}
        self.assertEqual(
            states, {"dead": "gone", "live": "busy", "reused": "gone", "nopid": "busy"}
        )

    def test_dispatch_starts_unique_tmux_session(self) -> None:
        mac = fl.fleet_dir() / "inbox" / "mac.jsonl"
        fl.append(mac, {"id": "of:9", "source": "omnifocus", "kind": "task", "state": "new"})
        folder = self.root / "proj"
        folder.mkdir()
        done = self.fleet(
            "dispatch",
            "--item",
            "of:9",
            "--folder",
            str(folder),
            "--text",
            "do x",
            env={"STUB_HAVE": "=cc-proj"},
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        sid = done.stdout.strip()
        start = [c for c in self.tmux_calls() if c[0] == "new-session"]
        self.assertEqual(
            start,
            [
                ["new-session", "-d", "-s", "cc-proj-2", "-c", str(folder), "-e", "FLEET_ITEM=of:9"]
                + ["--", self.env["FLEET_CLAUDE"], "--session-id", sid, "-n", "cc-proj-2"]
                + ["--", "do x"]
            ],
        )
        item = json.loads(self.fleet("inbox", "--json").stdout)[0]
        self.assertEqual((item["state"], item["source"]), ("dispatched", "omnifocus"))
        self.assertTrue(fl.inbox_path().exists())

    def test_dispatch_text_with_dash_is_the_prompt(self) -> None:
        done = self.fleet("dispatch", "--item", "i", "--folder", str(self.root), "--text=--version")
        self.assertEqual(done.returncode, 0, done.stderr)
        argv = json.loads((self.root / "claude.json").read_text())
        name = "cc-" + self.root.name.replace(".", "_")
        self.assertEqual(argv, ["--session-id", done.stdout.strip(), "-n", name, "--", "--version"])

    def test_inbox_folds_lead_state_over_mac_keeping_text(self) -> None:
        mac = fl.fleet_dir() / "inbox" / "mac.jsonl"
        fl.append(mac, {"id": "of:9", "state": "new", "text": "do x", "folder": "", "ref": "r"})
        fl.append(
            fl.inbox_path(), {"id": "of:9", "state": "dispatched", "text": "", "folder": "/w"}
        )
        for cmd in (["inbox", "--json"], ["rows", "--json"]):
            self.assertIsInstance(json.loads(self.fleet(*cmd).stdout), list)
        items = json.loads(self.fleet("inbox", "--json").stdout)
        self.assertEqual(
            [(i["state"], i["text"], i["folder"], i["ref"]) for i in items],
            [("dispatched", "do x", "/w", "r")],
        )
        self.assertEqual(json.loads(self.fleet("inbox", "--state", "new", "--json").stdout), [])

    def test_install_runs_from_any_cwd(self) -> None:
        env = dict(os.environ, HOME=str(self.root), CODEX_HOME=str(self.root / "codex"))
        env["CDPATH"] = ".:" + str(self.root)
        want = "+ ln -sfn {}/fleet {}/.local/bin/fleet".format(HERE, self.root)
        for cwd, script in (
            (HERE.parent, "fleet/install.sh"),
            (self.root, str(HERE / "install.sh")),
        ):
            with self.subTest(cwd=cwd):
                argv = [script, "--dry-run"]
                done = subprocess.run(argv, cwd=str(cwd), env=env, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(want, done.stdout.splitlines())

    def test_send_types_text_then_enter(self) -> None:
        fl.append(fl.outbox_path(), {"id": "r", "state": "ask", "link": "tmux:work:2"})
        fl.append(fl.outbox_path(), {"id": "nolink", "state": "ask", "link": ""})
        self.assertEqual(self.fleet("send", "--row", "r", "--text", "yes").returncode, 0)
        self.assertEqual(
            self.tmux_calls(),
            [["send-keys", "-t", "=work:2", "-l", "yes"], ["send-keys", "-t", "=work:2", "Enter"]],
        )
        self.assertEqual(self.fleet("send", "--row", "nolink", "--text", "x").returncode, 1)


class FakeAdapter:
    def __init__(self, ofs: Any) -> None:
        self.ofs = ofs
        self.tasks: Dict[str, Any] = {}

    def list_tasks(self) -> List[Any]:
        return [self.ofs.OFTask(**vars(t)) for t in self.tasks.values()]

    def upsert(self, key: str, name: str, note: str, tag: str, flagged: bool, project: str) -> str:
        same = [t for t in self.tasks.values() if self.ofs.note_key(t.note) == key]
        if same:
            task = next((t for t in same if not t.completed), same[0])
            if task.completed:
                task.completed, task.done_at, task.note = False, "", note
        else:
            task = self.ofs.OFTask(id="t{}".format(len(self.tasks) + 1), name=name, note=note)
            task.project = project
            self.tasks[task.id] = task
        task.name, task.flagged = name, flagged
        task.tags = [t for t in task.tags if not t.startswith("fleet-")] + ([tag] if tag else [])
        return str(task.id)

    def complete(self, of_id: str) -> None:
        self.tick(self.tasks[of_id], fl.now())

    def tick(self, task: Any, at: str) -> None:
        task.completed, task.done_at = True, at


class OfSyncTest(FleetCase):
    def setUp(self) -> None:
        super().setUp()
        self.ofs = load_of_sync()
        self.of = FakeAdapter(self.ofs)
        self.state = self.root / "state" / "of-sync.json"

    def sync(self) -> List[fl.Row]:
        self.ofs.sync(self.of, self.state)
        return list(fl.read(fl.fleet_dir() / "inbox" / "mac.jsonl"))

    def task(self, key: str) -> Any:
        return next(t for t in self.of.tasks.values() if self.ofs.note_key(t.note) == key)

    def test_rows_become_agent_tasks(self) -> None:
        out = fl.outbox_path()
        fl.append(out, {"id": "a", "state": "busy", "folder": "/w/alpha", "need": "build"})
        fl.append(out, {"id": "b", "state": "ask", "folder": "/w/beta", "need": "pick one"})
        fl.append(out, {"id": "c", "state": "gone", "folder": "/w/gamma", "need": ""})
        self.assertEqual(self.sync(), [])
        a, b = self.task("a"), self.task("b")
        self.assertEqual(
            (a.name, a.tags, a.flagged, a.project),
            ("[busy] alpha build", ["fleet-busy"], False, "Agents"),
        )
        self.assertEqual((b.name, b.tags, b.flagged), ("[ask] beta pick one", ["fleet-ask"], True))
        self.assertEqual(len(self.of.tasks), 2)
        fl.append(out, {"id": "a", "state": "gone", "folder": "/w/alpha", "need": ""})
        self.sync()
        self.assertTrue(a.completed)
        self.assertEqual(self.sync(), [])
        self.assertEqual(len(self.of.tasks), 2)

    def test_read_back_emits_each_event_once(self) -> None:
        fl.append(fl.outbox_path(), {"id": "a", "state": "ask", "folder": "/w/a", "need": "?"})
        fl.append(fl.outbox_path(), {"id": "b", "state": "busy", "folder": "/w/b", "need": ""})
        fl.append(fl.inbox_path(), {"id": "slack:C:1", "state": "new", "text": "triage me\nbody"})
        fl.append(fl.inbox_path(), {"id": "slack:C:2", "state": "dispatched", "text": "skip"})
        self.sync()
        lead = self.task("slack:C:1")
        self.assertEqual((lead.name, lead.project, lead.tags), ("triage me", "", []))
        self.assertEqual(len(self.of.tasks), 3)

        self.task("a").note += "\nanswer: use the second"
        self.of.tick(self.task("b"), "2026-01-01T00:00:00Z")
        new = self.ofs.OFTask(id="u1", name="Write the report", note="by Friday", tags=["agent"])
        self.of.tasks["u1"] = new
        first = self.sync()
        self.assertEqual(
            sorted((i["id"], i["kind"], i["row"], i["text"]) for i in first),
            [
                ("answer:a:1", "answer", "a", "use the second"),
                ("of:t2:2026-01-01T00:00:00Z", "complete", "b", "[busy] b"),
                ("of:u1", "task", "", "Write the report\nby Friday"),
            ],
        )
        self.assertTrue(all(i["source"] == "omnifocus" and i["state"] == "new" for i in first))
        self.assertEqual(self.sync(), first)
        self.assertEqual(len(self.of.tasks), 4)

        self.task("a").note = "fleet:a\nanswer:\nactually the first"
        seen = len(first)
        self.assertEqual([i["id"] for i in self.sync()][seen:], ["answer:a:2"])

    def test_failed_run_keeps_closed_and_emits_no_false_complete(self) -> None:
        fl.append(fl.outbox_path(), {"id": "a", "state": "busy", "folder": "/w/a", "need": ""})
        self.sync()
        fl.append(fl.outbox_path(), {"id": "a", "state": "gone", "folder": "/w/a", "need": ""})
        fl.append(fl.outbox_path(), {"id": "b", "state": "busy", "folder": "/w/b", "need": ""})
        tick = self.of.complete

        def tick_then_time_out(of_id: str) -> None:
            tick(of_id)
            raise RuntimeError("osascript complete timed out after 30 s")

        with mock.patch.object(self.of, "complete", tick_then_time_out):
            with self.assertRaises(RuntimeError):
                self.sync()
        self.assertEqual(self.sync(), [])

    def test_lead_item_leaving_new_completes_its_task_silently(self) -> None:
        fl.append(fl.inbox_path(), {"id": "slack:C:1", "state": "new", "text": "triage me"})
        self.sync()
        fl.append(fl.inbox_path(), {"id": "slack:C:1", "state": "dispatched", "text": ""})
        self.assertEqual(self.sync(), [])
        self.assertTrue(self.task("slack:C:1").completed)
        self.assertEqual(self.sync(), [])

    def test_state_drops_gone_keys_and_never_reemits(self) -> None:
        out = fl.outbox_path()
        fl.append(out, {"id": "a", "state": "ask", "need": "?", "at": "2026-01-01T00:00:00Z"})
        self.sync()
        self.task("a").note += "\nanswer: yes"
        self.sync()
        self.of.tick(self.task("a"), "2026-01-02T00:00:00Z")
        sent = self.sync()
        self.assertEqual([i["kind"] for i in sent], ["answer", "complete"])
        kept = {"answers": {"a": ["yes"]}, "closed": {"a": "2026-01-01T00:00:00Z"}}
        self.assertEqual(json.loads(self.state.read_text()), kept)
        self.state.write_text(json.dumps(dict(kept, sent=["x"], answers={"a": ["yes"], "old": []})))
        self.assertEqual(self.sync(), sent)
        self.assertEqual(json.loads(self.state.read_text()), kept)

        out.write_text("")
        self.assertEqual(self.sync(), sent)
        self.assertEqual(json.loads(self.state.read_text()), {"answers": {}, "closed": {}})
        fl.append(out, {"id": "a", "state": "busy", "need": "", "at": "2026-01-03T00:00:00Z"})
        self.assertEqual(self.sync(), sent)
        fl.append(out, {"id": "a", "state": "ask", "need": "", "at": "2026-01-04T00:00:00Z"})
        self.assertEqual(self.sync(), sent)
        self.assertFalse(self.task("a").completed)

    def test_active_again_reopens_completed_task_once(self) -> None:
        out = fl.outbox_path()
        fl.append(out, {"id": "a", "state": "busy", "need": "", "at": "2026-01-01T00:00:00Z"})
        self.sync()
        fl.append(out, {"id": "a", "state": "gone", "need": "", "at": "2026-01-01T00:00:01Z"})
        self.sync()
        self.assertTrue(self.task("a").completed)
        fl.append(out, {"id": "a", "state": "busy", "need": "go", "at": "2999-01-01T00:00:00Z"})
        for _ in range(2):
            self.assertEqual(self.sync(), [])
        task = self.task("a")
        self.assertEqual((task.id, task.completed, task.name), ("t1", False, "[busy] go"))
        self.assertEqual(len(self.of.tasks), 1)

        self.of.tick(task, "2999-01-01T00:00:05Z")
        first = self.sync()
        self.assertEqual(
            [(i["id"], i["kind"]) for i in first], [("of:t1:2999-01-01T00:00:05Z", "complete")]
        )
        for rstate in ("done", "wait"):
            fl.append(out, {"id": "a", "state": rstate, "need": "", "at": "2999-01-01T00:00:09Z"})
            self.assertEqual(self.sync(), first)
            self.assertTrue(task.completed)
        fl.append(out, {"id": "a", "state": "ask", "need": "", "at": "2999-01-01T00:00:20Z"})
        self.sync()
        self.assertFalse(task.completed)
        self.of.tick(task, "2999-01-01T00:00:30Z")
        seen = len(first)
        self.assertEqual([i["id"] for i in self.sync()][seen:], ["of:t1:2999-01-01T00:00:30Z"])
        self.assertEqual(len(self.of.tasks), 1)

    def test_tick_counts_when_the_row_moved_or_the_mac_clock_is_behind(self) -> None:
        out = fl.outbox_path()
        fl.append(out, {"id": "a", "state": "ask", "need": "", "at": "2026-01-01T00:00:05Z"})
        self.sync()
        self.of.tick(self.task("a"), "2026-01-01T00:00:03Z")
        fl.append(out, {"id": "a", "state": "busy", "need": "", "at": "2026-01-01T00:00:30Z"})
        self.assertEqual([i["kind"] for i in self.sync()], ["complete"])
        self.assertTrue(self.task("a").completed)

    def test_ticks_made_under_the_old_state_file_are_not_sent_again(self) -> None:
        fl.append(fl.outbox_path(), {"id": "a", "state": "ask", "need": ""})
        self.sync()
        self.of.tick(self.task("a"), "2026-01-01T00:00:03Z")
        self.state.write_text(json.dumps({"sent": ["of:t1"], "closed": {}}))
        self.assertEqual(self.sync(), [])
        self.assertNotIn("legacy", json.loads(self.state.read_text()))

    def test_osascript_timeout_is_logged_error(self) -> None:
        late = subprocess.TimeoutExpired(["osascript"], 30)
        err = io.StringIO()
        with mock.patch.object(
            self.ofs.subprocess, "run", side_effect=late
        ) as run, mock.patch.object(
            Path, "home", return_value=self.root
        ), contextlib.redirect_stderr(
            err
        ):
            self.assertEqual(self.ofs.main(), 1)
        self.assertEqual(run.call_args[1]["timeout"], 30)
        self.assertIn("osascript list timed out after 30 s", err.getvalue())


if __name__ == "__main__":
    unittest.main()
