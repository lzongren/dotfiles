from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from importlib.machinery import SourceFileLoader
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import fleetlib as fl  # noqa: E402

FLEET = str(HERE / "fleet")
PROOF = ["--evidence", "a.py:1", "--checked", "read a.py:1, it drops X"]

STUB_TMUX = """#!{python}
import json, os, re, subprocess, sys, time
with open(os.environ["STUB_LOG"], "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
cmd = sys.argv[1]
if cmd == os.environ.get("STUB_HANG"):
    time.sleep(30)
if cmd == os.environ.get("STUB_FAIL"):
    sys.exit(1)
if cmd in ("send-keys", "paste-buffer") and ":" not in sys.argv[sys.argv.index("-t") + 1]:
    # Real tmux: "=name" is no pane ("can't find pane"); "=name:" is its current window.
    sys.exit("can't find pane")
if cmd == "show":
    print(os.environ.get("STUB_CC", ""))
elif cmd == "display":
    print("work:2")
elif cmd == "display-message":
    pane = json.loads(os.environ.get("STUB_PANES", "{{}}")).get(sys.argv[4], {{}})
    print(re.sub(r"#{{(\\w+)}}", lambda m: pane.get(m.group(1), ""), sys.argv[5]))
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


def browser_env(lead: str) -> List[str]:
    """What a shade's Playwright MCP gets: its tab group's title, reuse, and close at the end."""
    env = ["SESSION_NAME=Melinoë · " + lead, "RESUME_SESSION=true"]
    env += ["CLOSE_TABS_ON_DISCONNECT=true", "IDLE_TIMEOUT=43200000"]
    return ["PLAYWRIGHT_MCP_" + kv for kv in env]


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
            "FLEET_ICONS": str(self.root / "icons"),
        }
        patcher = mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        unset = ("TMUX_PANE", "FLEET_ITEM", "STUB_CC", "STUB_HAVE", "FLEET_WORKER_SETTINGS")
        for key in unset + ("FLEET_PROJECT", "FLEET_STEP", "FLEET_ROLE"):
            os.environ.pop(key, None)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def fleet(
        self,
        *args: str,
        stdin: str = "",
        env: Optional[Dict[str, str]] = None,
        cwd: Optional[Path] = None,
    ) -> "subprocess.CompletedProcess[str]":
        full = dict(os.environ, **(env or {}))
        argv = [sys.executable, FLEET] + list(args)
        run = subprocess.run
        return run(argv, input=stdin, env=full, capture_output=True, text=True, cwd=cwd)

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
        (copy,) = (path.parent.parent / "archive" / path.parent.name).glob(path.name + ".*")
        self.assertEqual(len(list(fl.read(copy))), 522)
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

    def test_update_is_one_read_modify_write_per_lock(self) -> None:
        path = fl.projects_path()
        code = (
            "import sys; sys.path.insert(0, {here!r}); import fleetlib as fl, pathlib\n"
            "def add(old):\n"
            "    row = old or {{'id': 'p', 'steps': []}}\n"
            "    row['steps'].append(sys.argv[1] + str(n))\n"
            "    return row\n"
            "for n in range(40):\n"
            "    fl.update(pathlib.Path({path!r}), 'p', add)"
        ).format(here=str(HERE), path=str(path))
        procs = [subprocess.Popen([sys.executable, "-c", code, tag]) for tag in ("p", "q")]
        for proc in procs:
            self.assertEqual(proc.wait(), 0)
        self.assertEqual(len(fl.fold(fl.read(path))["p"]["steps"]), 80)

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

    def test_install_on_mac_runs_of_sync_from_a_copy(self) -> None:
        shims = self.root / "shims"
        shims.mkdir()
        (shims / "uname").write_text("#!/bin/sh\necho Darwin\n")
        (shims / "uname").chmod(0o755)
        home = self.root / "home"
        env = dict(os.environ, HOME=str(home), CODEX_HOME=str(self.root / "none"))
        env["PATH"] = "{}:{}".format(shims, env["PATH"])
        argv = [str(HERE / "install.sh"), "--dry-run"]
        done = subprocess.run(argv, env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        runtime = home / ".local/share/fleet-of-sync"
        want = "+ cp {0}/of-sync {0}/fleetlib.py {0}/fleet {1}/".format(HERE, runtime)
        self.assertIn(want, done.stdout.splitlines())
        self.assertIn("+ launchctl load -w", done.stdout)

    def mac_install(self, tmux: str = "tmux 3.4", **env: str) -> Tuple[str, Path]:
        shims = self.root / "shims"
        shims.mkdir(exist_ok=True)
        log = self.root / "launchctl.log"
        for name, body in (
            ("uname", "echo Darwin"),
            ("tmux", "echo '{}'".format(tmux)),
            ("claude", 'echo \'  --permission-mode <mode>  (choices: "acceptEdits", "auto")\''),
            ("launchctl", 'echo "$@" >> "{}"'.format(log)),
            ("devbox", "echo fleet"),
        ):
            (shims / name).write_text("#!/bin/sh\n{}\n".format(body))
            (shims / name).chmod(0o755)
        home = self.root / "home"
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.settings.write_text(json.dumps({"env": {fl.PLUGIN_DIRS: "/p1:" + self.plugin}}))
        full = dict(os.environ, HOME=str(home), CODEX_HOME=str(self.root / "none"), LANG="C.UTF-8")
        full.update(PATH="{}:{}".format(shims, os.environ["PATH"]), FLEET_HOST="mac-1")
        full.update(env)
        done = subprocess.run([str(HERE / "install.sh")], env=full, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout, shims

    def test_install_on_mac_adds_the_runner_job(self) -> None:
        worker = self.root / "lead" / "worker-settings.json"
        worker.parent.mkdir()
        worker.write_text("{}")
        out, shims = self.mac_install(FLEET_WORKER_SETTINGS=str(worker))
        home = self.root / "home"
        runtime = home / ".local/share/fleet-of-sync"
        for name in ("fleet", "fleetlib.py", "of-sync", "claude-plugin/hooks/hooks.json"):
            self.assertTrue((runtime / name).is_file(), name)
        dirs = json.loads(self.settings.read_text())["env"][fl.PLUGIN_DIRS]
        self.assertEqual(dirs, "/p1:{}/claude-plugin".format(runtime))
        agents = home / "Library/LaunchAgents"
        job = plistlib.loads((agents / "io.github.dotfiles.fleet.runner.plist").read_bytes())
        argv = ["/usr/bin/python3", str(runtime / "fleet"), "run-dispatches"]
        self.assertEqual(job["ProgramArguments"], argv + ["--settings", str(worker)])
        self.assertEqual(
            job["EnvironmentVariables"],
            {
                "PATH": "{}:{}".format(shims, os.environ["PATH"]),
                "LANG": "C.UTF-8",
                "FLEET_TMUX": str(shims / "tmux"),
                "FLEET_CLAUDE": str(shims / "claude"),
                "FLEET_DIR": self.env["FLEET_DIR"],
                "FLEET_HOST": "mac-1",
                "FLEET_WORK_DIR": str(home / "fleet-work"),
            },
        )
        keys = ("StartInterval", "RunAtLoad", "AbandonProcessGroup")
        self.assertEqual([job[k] for k in keys], [60, True, True])
        loads = (self.root / "launchctl.log").read_text().splitlines()
        self.assertIn("load -w {}/io.github.dotfiles.fleet.runner.plist".format(agents), loads)
        self.assertNotIn("runner: not installed", out)

        again, _ = self.mac_install(FLEET_WORKER_SETTINGS=str(worker))
        self.assertIn("io.github.dotfiles.fleet.runner.plist up to date", again)

    def test_install_on_mac_skips_the_runner_it_cannot_run(self) -> None:
        worker = self.root / "w.json"
        worker.write_text("{}")
        for tmux, env, why in (
            ("tmux 3.4", {}, "FLEET_WORKER_SETTINGS is not set"),
            ("tmux 2.9", {"FLEET_WORKER_SETTINGS": str(worker)}, "tmux 2.9 is older than 3.0"),
        ):
            with self.subTest(why=why):
                out, _ = self.mac_install(tmux, **env)
                self.assertIn("runner: not installed ({})".format(why), out)
                plist = (
                    self.root / "home/Library/LaunchAgents/io.github.dotfiles.fleet.runner.plist"
                )
                self.assertFalse(plist.exists())

    def test_drop_swaps_the_plugin_dir(self) -> None:
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps({"env": {fl.PLUGIN_DIRS: "/old:/p1"}}))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fl.register_plugin(self.settings, "/new", drop="/old"), 0)
            self.assertEqual(fl.register_plugin(self.settings, "/new", drop="/old"), 0)
        self.assertEqual(json.loads(self.settings.read_text())["env"][fl.PLUGIN_DIRS], "/p1:/new")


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

    def test_rows_carry_project_step_and_role_from_env(self) -> None:
        env = {"FLEET_PROJECT": "proj:a", "FLEET_STEP": "s1", "FLEET_ROLE": "plead"}
        row = self.hook({"hook_event_name": "Stop"}, **env)
        self.assertEqual((row["project"], row["step"], row["role"]), ("proj:a", "s1", "plead"))
        self.fleet("row", "--id", "s1", "--state", "ask", env={"FLEET_PROJECT": "proj:b"})
        row = self.rows()["s1"]
        self.assertEqual((row["project"], row["step"], row["role"]), ("proj:b", "", ""))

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

    def test_compact_leaves_the_row_alone(self) -> None:
        for payload, state, need in (
            ({"hook_event_name": "UserPromptSubmit", "prompt": "fix it"}, "busy", "fix it"),
            ({"hook_event_name": "Stop", "last_assistant_message": "DONE: x"}, "done", "DONE: x"),
        ):
            with self.subTest(state=state):
                self.hook(payload)
                row = self.hook({"hook_event_name": "SessionStart", "source": "compact"})
                self.assertEqual((row["state"], row["need"]), (state, need))

    def test_hook_finds_the_agent_behind_a_shell(self) -> None:
        argv = ["sh", "-c", '"$0" "$@"; :', sys.executable, FLEET, "hook"]
        payload = json.dumps({"session_id": "s1", "cwd": "/w", "hook_event_name": "Stop"})
        subprocess.run(argv, input=payload, text=True, check=True)
        self.assertEqual(self.rows()["s1"]["pid"], os.getpid())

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
            (
                {
                    "hook_event_name": "Stop",
                    "last_assistant_message": "Did x.\n\n**DONE: x works**",
                },
                "done",
                "DONE: x works",
            ),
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


STUB_PROOF = """import json, os, sys, time
text = sys.stdin.read()
with open(os.environ["STUB_PROOF_LOG"], "a") as fh:
    crew = {k: v for k, v in os.environ.items() if k in ("FLEET_ROLE", "FLEET_PROJECT")}
    fh.write(json.dumps([sys.argv[1:], json.loads(text or "null"), crew]) + "\\n")
time.sleep(float(os.environ.get("STUB_PROOF_SLEEP", "0")))
sys.stdout.write(os.environ.get("STUB_PROOF_OUT", ""))
sys.stderr.write(os.environ.get("STUB_PROOF_ERR", ""))
sys.exit(int(os.environ.get("STUB_PROOF_EXIT", "0")))
"""


class ProofTest(FleetCase):
    def setUp(self) -> None:
        super().setUp()
        self.tool = self.root / "crew" / "proof.py"
        self.tool.parent.mkdir()
        self.tool.write_text(STUB_PROOF)
        self.calls = self.root / "proof.log"
        self.crew = {
            "FLEET_ROLE": "worker",
            "FLEET_PROJECT": "proj:a",
            "FLEET_WORKER_SETTINGS": str(self.tool.parent / "worker-settings.json"),
            "STUB_PROOF_LOG": str(self.calls),
        }
        self.lead = dict(self.crew, FLEET_ROLE="lead")

    def asked(self) -> List[List[Any]]:
        if not self.calls.exists():
            return []
        found = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.calls.unlink()
        return found

    def stop(
        self, said: str, *args: str, event: str = "Stop", line: str = "DONE: x works", **env: str
    ) -> Tuple[str, fl.Row]:
        payload = {"session_id": "s1", "cwd": "/w", "hook_event_name": event}
        payload["last_assistant_message"] = "Did it.\n\n" + line
        full = dict(self.crew, STUB_PROOF_OUT=said, **env)
        done = self.fleet("hook", *args, stdin=json.dumps(payload), env=full)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout, self.rows()["s1"]

    def test_three_refusals_send_the_turn_on_and_the_fourth_goes_to_the_lead(self) -> None:
        why = "`make test`: not run.\nRun it, or end with ASK:"
        for n in (1, 2, 3):
            said = json.dumps({"verdict": "refused", "n": n, "reason": why})
            out, row = self.stop(said, FLEET_ROLE="plead" if n == 2 else "worker")
            self.assertEqual(json.loads(out), {"decision": "block", "reason": why})
            need = "proof refused ({} of 3): `make test`: not run.".format(n)
            self.assertEqual((row["state"], row["need"]), ("busy", need))
        said = json.dumps({"verdict": "refused", "n": 4, "reason": why})
        out, row = self.stop(said, line="DONE: " + "x" * 300)
        self.assertEqual((out, row["state"]), ("", "ask"))
        self.assertEqual(row["need"], ("UNPROVEN: DONE: " + "x" * 300)[:200])
        (argv, given, env), *_ = self.asked()
        self.assertEqual((argv, given["session_id"]), (["stop"], "s1"))
        self.assertEqual(env, {"FLEET_ROLE": "worker", "FLEET_PROJECT": "proj:a"})

    def test_a_check_that_gives_no_refusal_leaves_the_row_as_it_was(self) -> None:
        cases = [
            json.dumps({"verdict": "ok", "n": 0, "reason": ""}),
            json.dumps({"verdict": "unchecked", "n": 2, "reason": "no transcript"}),
            json.dumps({"verdict": "refused"}),
            '["refused"]',
            "Traceback",
            "",
        ]
        for said in cases:
            with self.subTest(said=said):
                out, row = self.stop(said, STUB_PROOF_EXIT="0" if said else "1")
                self.assertEqual((out, row["state"], row["need"]), ("", "done", "DONE: x works"))
                self.assertEqual(len(self.asked()), 1)

    def test_a_check_that_hangs_is_ended_before_the_hook_is(self) -> None:
        start = time.monotonic()
        said = json.dumps({"verdict": "refused", "n": 1, "reason": "x"})
        out, row = self.stop(said, "--check-limit", "0.5", STUB_PROOF_SLEEP="30")
        self.assertEqual((out, row["state"], row["need"]), ("", "done", "DONE: x works"))
        self.assertLess(time.monotonic() - start, 5)
        hooks = json.loads((HERE / "claude-plugin/hooks/hooks.json").read_text())["hooks"]
        limits = {}
        for event, groups in hooks.items():
            (hook,) = groups[0]["hooks"]
            words = hook["command"].partition('/../fleet" ')[2].split()
            args = load_script("fleet_cli", "fleet").parser().parse_args(words)
            limits[event] = (args.check_limit, hook["timeout"])
            self.assertLess(args.check_limit + 2, hook["timeout"], event)
        self.assertEqual(limits["Stop"], (45, 60))

    def test_only_a_stop_of_a_crew_session_with_the_tool_is_checked(self) -> None:
        said = json.dumps({"verdict": "refused", "n": 1, "reason": "x"})
        for given in (
            {"FLEET_ROLE": ""},
            {"FLEET_ROLE": "lead"},
            {"FLEET_WORKER_SETTINGS": ""},
            {"event": "SessionEnd"},
        ):
            with self.subTest(given=given):
                out, row = self.stop(said, **given)
                self.assertEqual((out, row["need"]), ("", "DONE: x works"))
        out, row = self.stop(said, "--agent", "codex")
        self.assertEqual((out, row["state"]), ("", "done"))
        self.assertEqual(self.asked(), [])
        self.tool.unlink()
        out, row = self.stop(said)
        self.assertEqual((out, row["state"], row["need"]), ("", "done", "DONE: x works"))

    def steps(self) -> Dict[str, Any]:
        (project,) = json.loads(self.fleet("projects", "--json").stdout)
        found = {step["id"]: step["state"] for step in project["steps"]}
        return dict(found, project=project["status"])

    def test_a_close_needs_the_yes_of_the_check(self) -> None:
        for argv in (
            ["set", "--id", "proj:a", "--title", "A"],
            ["step", "--project", "proj:a", "--id", "s1", "--title", "S"],
        ):
            self.assertEqual(self.fleet("project", *argv, env=self.lead).returncode, 0)
        step = ["project", "step", "--project", "proj:a", "--id"]
        close = [
            (step + ["s1", "--kind", "ask", "--state", "done"], ["step", "--step=s1"]),
            (["project", "set", "--id", "proj:a", "--status", "done"], ["project"]),
        ]
        cases = [
            ({"STUB_PROOF_EXIT": "3", "STUB_PROOF_ERR": "s1 not closed: x"}, "s1 not closed"),
            ({"STUB_PROOF_EXIT": "1", "STUB_PROOF_ERR": "a\nKeyError: 'x'"}, "failed: KeyError"),
            ({"STUB_PROOF_EXIT": "1"}, "the check failed"),
            ({"FLEET_ROLE": "worker"}, "not allowed for FLEET_ROLE=worker"),
        ]
        for argv, asked in close:
            for env, why in cases:
                with self.subTest(argv=argv, env=env):
                    got = self.fleet(*argv, env=dict(self.lead, **env))
                    self.assertEqual(got.returncode, 1 if "FLEET_ROLE" in env else 3)
                    self.assertIn(why, got.stderr)
            self.assertEqual(self.steps(), {"s1": "todo", "project": "active"})
            self.assertEqual({call[0][0] for call in self.asked()}, {asked[0]})
        proof = ["--evidence", "make -> ok", "--evidence", "a.py:1", "--checked", "-x ran"]
        self.assertEqual(self.fleet(*close[0][0], *proof, env=self.lead).returncode, 0)
        self.assertEqual(self.fleet(*close[1][0], env=self.lead).returncode, 0)
        want = ["step", "--project=proj:a", "--step=s1"]
        want += ["--evidence=make -> ok", "--evidence=a.py:1", "--checked=-x ran"]
        calls = [call[0] for call in self.asked()]
        self.assertEqual(calls, [want, ["project", "--project=proj:a"]])
        self.assertEqual(self.steps(), {"s1": "done", "project": "done"})

    def test_a_check_that_hangs_at_a_close_says_to_try_again(self) -> None:
        cli, said = load_script("fleet_cli", "fleet"), io.StringIO()
        env = dict(self.lead, STUB_PROOF_SLEEP="30")
        with mock.patch.multiple(cli, CLOSE_LIMIT_S=0.5, agent_env=lambda: env):
            with contextlib.redirect_stderr(said), self.assertRaises(SystemExit) as end:
                cli.check_close(["step"])
        self.assertEqual(end.exception.code, 3)
        self.assertIn("TimeoutExpired; try again in some minutes", said.getvalue())

    def test_what_closes_no_work_is_not_checked(self) -> None:
        self.assertEqual(
            self.fleet("project", "set", "--id", "proj:a", "--title", "A").returncode, 0
        )
        step = ["project", "step", "--project", "proj:a", "--id"]
        no = dict(self.lead, STUB_PROOF_EXIT="3", STUB_PROOF_ERR="no")
        free: List[Tuple[List[str], Dict[str, str]]] = [
            (step + ["s1", "--title", "S", "--state", "done"], dict(no, FLEET_ROLE="")),
            (step + ["s1", "--state", "done", "--need", "new text"], no),
            (step + ["q", "--title", "Q", "--kind", "ask", "--state", "done"], no),
            (step + ["s2", "--title", "S", "--state", "dropped"], no),
            (["project", "set", "--id", "proj:a", "--status", "done"], dict(no, FLEET_ROLE="")),
            (["project", "set", "--id", "proj:a", "--status", "dropped"], no),
        ]
        for argv, env in free:
            with self.subTest(argv=argv):
                got = self.fleet(*argv, env=env)
                self.assertEqual((got.returncode, got.stderr), (0, ""))
        self.assertEqual(self.asked(), [])
        born = self.fleet(*step, "s3", "--title", "S", "--state", "done", env=no)
        self.assertEqual((born.returncode, born.stderr), (3, "no\n"))
        self.tool.unlink()
        close = [*step, "s3", "--title", "S", "--state", "done"]
        self.assertEqual(self.fleet(*close, env=no).returncode, 0)
        (self.root / "fleet/proofs").mkdir(parents=True)
        end = ["project", "set", "--id", "proj:a", "--status", "done"]
        for argv in ([*step, "s4", "--title", "S", "--state", "done"], end):
            self.assertEqual(self.fleet(*argv, env=no).returncode, 3)
            self.assertEqual(self.fleet(*argv, env=dict(no, FLEET_ROLE="")).returncode, 0)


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

    def test_reap_asks_ps_once_for_all_rows(self) -> None:
        cli, path, me = load_script("fleet_cli", "fleet"), fl.outbox_path(), os.getpid()
        start, other = "Fri Jan  1 00:00:01 2027", "Fri Jan  1 00:00:02 2027"
        for rid, pid in (("mine", me), ("init", 1)):
            fl.append(path, {"id": rid, "state": "busy", "pid": pid, "start": start})
        for answer, gone in (
            ("", []),
            ("{} {}    \n    1 {}".format(me, start, other), ["init"]),
            ("1 " + other, ["init", "mine"]),
        ):
            with self.subTest(answer=answer):
                with mock.patch.object(fl, "run", return_value=answer) as run:
                    self.assertEqual(cli.main(["reap"]), 0)
                self.assertEqual([c[0][0][0] for c in run.call_args_list], ["ps"])
                self.assertEqual([k for k, r in self.rows().items() if r["state"] == "gone"], gone)

    def test_reap_leaves_a_session_that_starts_while_ps_runs(self) -> None:
        cli, path = load_script("fleet_cli", "fleet"), fl.outbox_path()
        start = "Fri Jan  1 00:00:01 2027"
        fl.append(path, {"id": "old", "state": "busy", "pid": 1, "start": start})

        def ps(argv: List[str]) -> str:
            fl.append(path, {"id": "new", "state": "busy", "pid": os.getpid()})
            return "1 " + start

        with mock.patch.object(fl, "run", ps):
            self.assertEqual(cli.main(["reap"]), 0)
        self.assertEqual(self.rows()["new"]["state"], "busy")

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
                + ["-e", "FLEET_ROLE=worker", "-e", "FLEET_DIR=" + self.env["FLEET_DIR"]]
                + ["-e", "FLEET_HOST=hosta"]
                + [x for kv in browser_env("cc-proj-2") for x in ("-e", kv)]
                + ["--", self.env["FLEET_CLAUDE"], "--session-id", sid]
                + ["-n", "cc-proj-2", "--permission-mode", "auto", "--", "do x"]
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
        want = ["--session-id", done.stdout.strip(), "-n", name, "--permission-mode", "auto"]
        self.assertEqual(argv, want + ["--", "--version"])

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
        fl.append(fl.outbox_path(), {"id": "w1", "state": "busy", "link": "tmux:w1"})
        fl.append(fl.outbox_path(), {"id": "nolink", "state": "ask", "link": ""})
        self.assertEqual(self.fleet("send", "--row", "r", "--text", "yes").returncode, 0)
        self.assertEqual(self.fleet("send", "--row", "w1", "--text", "go").returncode, 0)
        self.assertEqual(
            self.tmux_calls(),
            [
                ["send-keys", "-t", "=work:2", "-l", "yes"],
                ["send-keys", "-t", "=work:2", "Enter"],
                ["send-keys", "-t", "=w1:", "-l", "go"],
                ["send-keys", "-t", "=w1:", "Enter"],
            ],
        )
        self.assertEqual(self.fleet("send", "--row", "nolink", "--text", "x").returncode, 1)


@dataclass
class Obj:
    id: str
    name: str
    note: str = ""
    kind: str = "task"
    status: str = "active"
    done_at: str = ""
    flagged: bool = False
    tags: List[str] = field(default_factory=list)
    project: str = ""
    due: str = ""
    defer: str = ""

    @property
    def completed(self) -> bool:
        return self.status in ("done", "dropped")


class ProjectTest(FleetCase):
    def project(self, pid: str = "proj:a") -> fl.Row:
        return fl.fold(fl.read(fl.projects_path()))[pid]

    def ok(self, *args: str) -> None:
        done = self.fleet(*args)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_set_creates_with_title_then_merges(self) -> None:
        done = self.fleet("project", "set", "--id", "proj:a", "--note", "x")
        self.assertEqual(done.returncode, 1)
        self.assertIn("needs --title", done.stderr)
        self.assertFalse(fl.projects_path().exists())
        for bad in (["--id", "a"], ["--id", "proj:a#1"], ["--due", "12/09"], ["--status", "x"]):
            with self.subTest(bad=bad):
                argv = ["project", "set", "--id", "proj:a", "--title", "A"] + bad
                self.assertEqual(self.fleet(*argv).returncode, 2)

        self.ok("project", "set", "--id", "proj:a", "--title", "A", "--item", "slack:C:1")
        rec = self.project()
        self.assertEqual(
            {k: rec[k] for k in rec if k not in ("at", "status_at")},
            {
                "v": 1,
                "id": "proj:a",
                "title": "A",
                "folder": "",
                "status": "active",
                "note": "",
                "tags": [],
                "flagged": False,
                "due": "",
                "defer": "",
                "items": ["slack:C:1"],
                "steps": [],
                "phase": "build",
                "links": [],
                "owner": "lead",
            },
        )
        born = rec["status_at"]
        self.ok(
            *["project", "set", "--id", "proj:a", "--folder", "Fleet/Reviews", "--flagged"]
            + ["--tag", "person/alice", "--tag", "kind/review", "--due", "2026-1-5"]
            + ["--item", "slack:C:1", "--item", "slack:C:2", "--note", "half way"]
        )
        rec = self.project()
        self.assertEqual(
            (rec["title"], rec["folder"], rec["flagged"], rec["tags"], rec["due"], rec["note"]),
            ("A", "Fleet/Reviews", True, ["person/alice", "kind/review"], "2026-01-05", "half way"),
        )
        self.assertEqual((rec["items"], rec["status_at"]), (["slack:C:1", "slack:C:2"], born))
        self.ok("project", "set", "--id", "proj:a", "--no-flagged", "--tag", "", "--status", "hold")
        rec = self.project()
        self.assertEqual((rec["flagged"], rec["tags"], rec["status"]), (False, [], "hold"))
        self.assertEqual(rec["status_at"], rec["at"])

    def test_step_upserts_and_stamps_state_changes(self) -> None:
        step = ["project", "step", "--project", "proj:a", "--id", "s1"]
        self.assertIn("no project proj:a", self.fleet(*step, "--title", "T").stderr)
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.assertIn("needs --title", self.fleet(*step).stderr)
        self.ok(*step, "--title", "Review", "--tag", "person/bob", "--due", "2026-12-10")
        first = self.project()["steps"]
        self.assertEqual(
            first,
            [
                {
                    "id": "s1",
                    "title": "Review",
                    "state": "todo",
                    "tags": ["person/bob"],
                    "due": "2026-12-10",
                    "need": "",
                    "kind": "work",
                    "session": "",
                    "at": first[0]["at"],
                }
            ],
        )
        with mock.patch.object(fl, "now", return_value="2999-01-01T00:00:00Z"):
            cli = load_script("fleet_cli", "fleet")
            cli.main(step[:] + ["--need", "reading"])
            self.assertEqual(self.project()["steps"][0]["at"], first[0]["at"])
            cli.main(step[:] + ["--state", "busy"])
        rec = self.project()
        self.assertEqual(rec["steps"][0]["at"], "2999-01-01T00:00:00Z")
        self.assertEqual(
            (rec["steps"][0]["state"], rec["steps"][0]["need"], rec["steps"][0]["tags"]),
            ("busy", "reading", ["person/bob"]),
        )
        self.assertEqual(self.fleet(*step, "--state", "later").returncode, 2)

    def test_twenty_steps_at_most(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        cli = load_script("fleet_cli", "fleet")
        for n in range(20):
            cli.main(["project", "step", "--project", "proj:a", "--id", str(n), "--title", "t"])
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            cli.main(["project", "step", "--project", "proj:a", "--id", "x", "--title", "t"])
        self.assertEqual(len(self.project()["steps"]), 20)
        cli.main(["project", "step", "--project", "proj:a", "--id", "3", "--state", "done"])
        self.assertEqual(self.project()["steps"][3]["state"], "done")

    def test_long_note_and_needs_are_cut_to_one_line(self) -> None:
        cli = load_script("fleet_cli", "fleet")
        cli.main(["project", "set", "--id", "proj:a", "--title", "A", "--note", "n" * 5000])
        self.assertEqual(self.project()["note"], "n" * cli.NOTE_MAX)
        step = ["project", "step", "--project", "proj:a", "--title", "t", "--id"]
        cli.main(step + ["s0", "--need", "\u00e9" * 3000])
        cli.main(step + ["s1", "--need", "short"])
        line = fl.projects_path().read_bytes().splitlines()[-1]
        self.assertLess(len(line) + 1, fl.MAX_LINE)
        self.assertGreater(len(line) + 1, fl.MAX_LINE - 100)
        rec = json.loads(line)
        note, need = rec["note"], rec["steps"][0]["need"]
        self.assertTrue(500 < len(note) < cli.NOTE_MAX and set(note) == {"n"})
        self.assertTrue(500 < len(need) < 3000 and set(need) == {"\u00e9"})
        self.assertEqual(rec["steps"][1]["need"], "short")

    def test_projects_lists_all_hosts_and_filters(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        b = ["project", "set", "--id", "proj:b", "--title", "B", "--status", "done"]
        self.fleet(*b, env={"FLEET_HOST": "hostb"})
        both = json.loads(self.fleet("projects", "--json").stdout)
        self.assertEqual(sorted(p["id"] for p in both), ["proj:a", "proj:b"])
        done = json.loads(self.fleet("projects", "--json", "--status", "done").stdout)
        self.assertEqual([p["id"] for p in done], ["proj:b"])
        self.assertEqual(
            self.fleet("projects").stdout.splitlines(),
            ["active\tproj:a\tA\t"] + ["done\tproj:b\tB\t"],
        )

    def test_dispatch_joins_the_worker_to_a_step(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.ok("project", "step", "--project", "proj:a", "--id", "s1", "--title", "T")
        base = ["dispatch", "--item", "i", "--folder", str(self.root), "--text", "go"]
        for extra, err in (
            (["--step", "s1"], "--step needs --project"),
            (["--project", "proj:b"], "no project proj:b"),
            (["--project", "proj:a", "--step", "s2"], "no step s2"),
        ):
            with self.subTest(extra=extra):
                done = self.fleet(*(base + extra))
                self.assertEqual(done.returncode, 1)
                self.assertIn(err, done.stderr)
        self.assertEqual(self.tmux_calls(), [])

        settings = str(self.root / "worker.json")
        argv = base + ["--project", "proj:a", "--step", "s1"]
        done = self.fleet(*argv, env={"FLEET_WORKER_SETTINGS": settings})
        self.assertEqual(done.returncode, 0, done.stderr)
        start = [c for c in self.tmux_calls() if c[0] == "new-session"][0]
        first, last = start.index("-c") + 2, start.index("--")
        env = start[first:last]
        self.assertEqual(
            env,
            ["-e", "FLEET_ITEM=i", "-e", "FLEET_ROLE=worker"]
            + ["-e", "FLEET_PROJECT=proj:a", "-e", "FLEET_STEP=s1"]
            + ["-e", "FLEET_WORKER_SETTINGS=" + settings]
            + ["-e", "FLEET_DIR=" + self.env["FLEET_DIR"], "-e", "FLEET_HOST=hosta"]
            + [x for kv in browser_env(start[start.index("-s") + 1]) for x in ("-e", kv)],
        )
        claude = json.loads((self.root / "claude.json").read_text())
        self.assertEqual(
            claude[4:], ["--settings", settings, "--permission-mode", "auto", "--", "go"]
        )
        step = self.project()["steps"][0]
        self.assertEqual((step["state"], step["session"]), ("busy", done.stdout.strip()))
        self.assertEqual(step["name"], start[start.index("-s") + 1])
        self.assertEqual(self.fleet(*argv, "--name", "yarrow").returncode, 0)
        self.assertEqual(self.project()["steps"][0]["name"], "yarrow")
        self.ok("project", "set", "--id", "proj:a", "--owner", "plead:ana")
        self.assertEqual(self.fleet(*argv, "--name", "sorrel").returncode, 0)
        start = [c for c in self.tmux_calls() if c[0] == "new-session"][-1]
        self.assertIn(browser_env("ana")[0], start)

    def test_phase_owner_and_step_kind_session(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        for bad in (["--phase", "x"], ["--owner", "boss"], ["--owner", "plead:"]):
            with self.subTest(bad=bad):
                self.assertEqual(self.fleet("project", "set", "--id", "proj:a", *bad).returncode, 2)
        self.ok("project", "set", "--id", "proj:a", "--phase", "review", "--owner", "plead:ana")
        rec = self.project()
        self.assertEqual((rec["phase"], rec["owner"], rec["title"]), ("review", "plead:ana", "A"))
        step = ["project", "step", "--project", "proj:a", "--id", "s1"]
        sid = str(uuid.uuid4())
        self.ok(*step, "--title", "Fix", "--kind", "review-fix", "--session", sid)
        self.ok(*step, "--need", "on it")
        got = self.project()["steps"][0]
        self.assertEqual((got["kind"], got["session"], got["need"]), ("review-fix", sid, "on it"))
        self.assertEqual(self.fleet(*step, "--kind", "later").returncode, 2)
        for wrong in ("meadowsweet", sid.upper(), sid[:-1]):
            with self.subTest(session=wrong):
                self.assertEqual(self.fleet(*step, "--session", wrong).returncode, 2)
        self.ok(*step, "--session", "")
        self.assertEqual(self.project()["steps"][0]["session"], "")

    def test_link_upserts_by_url(self) -> None:
        link = ["project", "link", "--project", "proj:a", "--url"]
        self.assertIn("no project proj:a", self.fleet(*link, "u0", "--kind", "cr").stderr)
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.assertIn("needs --kind", self.fleet(*link, "u0").stderr)
        self.assertEqual(self.fleet(*link, "u0", "--kind", "mr").returncode, 2)
        self.ok(*link, "u0", "--kind", "pr", "--state", "draft")
        self.ok(*link, "u0", "--state", "open", "--seen", "t1")
        self.ok(*link, "u1", "--kind", "pipeline")
        self.assertEqual(
            self.project()["links"],
            [
                {"url": "u0", "kind": "pr", "state": "open", "seen": "t1"},
                {"url": "u1", "kind": "pipeline", "state": "", "seen": ""},
            ],
        )
        for n in range(2, 10):
            self.ok(*link, "u{}".format(n), "--kind", "ticket")
        done = self.fleet(*link, "u10", "--kind", "ticket")
        self.assertEqual(done.returncode, 1)
        self.assertIn("has 10 links already", done.stderr)
        self.ok(*link, "u9", "--state", "closed")
        self.assertEqual(len(self.project()["links"]), 10)

    def test_fit_cuts_the_note_but_never_a_link(self) -> None:
        cli = load_script("fleet_cli", "fleet")
        cli.main(["project", "set", "--id", "proj:a", "--title", "A", "--note", "n" * 1500])
        link = ["project", "link", "--project", "proj:a", "--kind", "cr", "--url"]
        for n in range(7):
            cli.main(link + ["https://x/{}".format(n), "--state", "s" * 300, "--seen", "w" * 100])
        line = fl.projects_path().read_bytes().splitlines()[-1]
        self.assertLess(len(line) + 1, fl.MAX_LINE)
        rec = json.loads(line)
        self.assertLess(len(rec["note"]), 1500)
        self.assertEqual(len(rec["links"]), 7)
        self.assertTrue(all((len(x["state"]), len(x["seen"])) == (300, 100) for x in rec["links"]))
        before = fl.projects_path().read_bytes()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as stop:
            for n in range(7, 10):
                cli.main(link + ["https://x/{}".format(n), "--state", "s" * 300])
                before = fl.projects_path().read_bytes()
        self.assertIn("does not fit in one line", str(stop.exception))
        self.assertEqual(fl.projects_path().read_bytes(), before)

    def full_project(self) -> int:
        def step(n: int) -> fl.Row:
            return {
                "id": "s{}".format(n),
                "title": "t" * 100,
                "state": "done",
                "tags": ["who/x"],
                "due": "",
                "need": "",
                "kind": "review-fix",
                "session": "u" * 36,
                "waiting_on": "lead",
                "model": "opus",
                "effort": "high",
                "profile": "code",
                "at": "2026-12-13T00:00:00Z",
            }

        opened = {"id": "open", "title": "O", "state": "todo", "need": "n" * 200}
        links = [{"url": "https://x/{}".format(n), "kind": "cr", "state": "open"} for n in (0, 1)]
        rec = {"id": "proj:a", "title": "A", "status": "active", "note": "", "links": links}
        rec.update(steps=[step(n) for n in range(11)] + [opened], at="2026-12-13T00:00:00Z")
        line = fl.encode(rec)
        fl.projects_path().parent.mkdir(parents=True, exist_ok=True)
        fl.projects_path().write_bytes(line)
        return len(line)

    def assert_slim(self, rec: fl.Row) -> None:
        self.assertEqual([x["url"] for x in rec["links"]], ["https://x/0", "https://x/1"])
        steps = {s["id"]: s for s in rec["steps"]}
        self.assertEqual(steps["open"]["need"], "n" * 200)
        self.assertEqual(steps["open"]["state"], "todo")
        for n in range(11):
            got = steps["s{}".format(n)]
            self.assertEqual(sorted(got), ["at", "id", "kind", "session", "state", "title"])
            self.assertEqual((got["title"], got["state"]), ("t" * 100, "done"))

    def test_overflowing_write_slims_closed_steps_and_succeeds(self) -> None:
        self.assertGreater(self.full_project(), 3500)
        self.ok("project", "step", "--project", "proj:a", "--id", "new", "--title", "N" * 300)
        line = fl.projects_path().read_bytes().splitlines()[-1]
        self.assertLess(len(line) + 1, fl.MAX_LINE)
        rec = json.loads(line)
        self.assert_slim(rec)
        self.assertEqual(rec["steps"][-1]["title"], "N" * 300)

    def test_overflowing_close_keeps_what_it_wrote_on_its_step(self) -> None:
        self.full_project()
        argv = ["--state", "done", "--answer", "B", "--checked", "c" * 250]
        argv += ["--evidence", "a.py:1 " + "e" * 250]
        self.ok("project", "step", "--project", "proj:a", "--id", "open", *argv)
        rec = self.project()
        got = rec["steps"][-1]
        self.assertEqual((got["need"], got["answer"], got["checked"]), ("n" * 200, "B", "c" * 250))
        self.assertEqual(got["evidence"], ["a.py:1 " + "e" * 250])
        self.assertEqual(sorted(rec["steps"][0]), ["at", "id", "kind", "session", "state", "title"])
        self.ok("project", "step", "--project", "proj:a", "--id", "new", "--title", "N" * 900)
        self.assertEqual(sorted(self.project()["steps"][-2]), ["at", "id", "state", "title"])

    def test_close_in_a_full_record_cuts_the_old_note_not_the_new_answer(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A", "--note", "o" * 1500)
        step = ["project", "step", "--project", "proj:a", "--id"]
        for n in range(14):
            self.ok(*step, "s{}".format(n), "--title", "t" * 60, "--state", "done")
        self.ok(*step, "open", "--title", "O", "--need", "n" * 200)
        new = {"answer": "B: take plan two", "checked": "c" * 250, "waiting_on": "lead"}
        argv = ["--state", "done", "--answer", new["answer"], "--checked", new["checked"]]
        argv += ["--waiting-on", "lead", "--evidence", "a.py:1 " + "e" * 250]
        self.ok(*step, "open", *argv)
        rec = self.project()
        got = rec["steps"][-1]
        self.assertEqual({k: got.get(k) for k in new}, new)
        self.assertEqual(got["evidence"], ["a.py:1 " + "e" * 250])
        self.assertLess(len(rec["note"]), 1500)

    def test_fit_cuts_old_text_before_longer_new_text(self) -> None:
        cli = load_script("fleet_cli", "fleet")

        def rec() -> fl.Row:
            steps = [{"id": s, "state": "todo", "need": s * 1200} for s in ("a", "b")]
            return {"id": "proj:a", "note": "o" * 1000, "steps": steps, "x": "x" * 900}

        got = cli.fit(rec(), "b", ["need"])
        self.assertEqual(got["steps"][1]["need"], "b" * 1200)
        self.assertLess(len(got["note"]) + len(got["steps"][0]["need"]), 2200)
        got = cli.fit(rec(), fields=["note"])
        self.assertEqual(got["note"], "o" * 1000)

    def test_twenty_closed_steps_fit_without_session_and_folder(self) -> None:
        cli = load_script("fleet_cli", "fleet")
        more = {"title": "t" * 50, "state": "done", "session": "u" * 36, "folder": "/f" * 25}
        rec = {"id": "proj:a", "steps": [dict(more, id="s{}".format(n)) for n in range(20)]}
        rec["steps"].append({"id": "open", "state": "todo", "need": "n" * 200})
        got = cli.fit(rec)["steps"]
        self.assertEqual(sorted(got[0]), ["id", "state", "title"])
        self.assertEqual(got[-1]["need"], "n" * 200)

    def test_metrics_count_a_redispatch_of_a_slimmed_step(self) -> None:
        def put(at: str, state: str, session: str) -> None:
            step = {"id": "s1", "title": "T", "state": state, "at": at, "session": session}
            rec = {"id": "proj:a", "status": "active", "at": at, "steps": [dict(step, need="n")]}
            fl.append(fl.projects_path(), rec)

        put("2026-12-01T10:00:00Z", "busy", "x1")
        put("2026-12-01T11:00:00Z", "dropped", "x1")
        self.ok("project", "compact", "--id", "proj:a")
        self.assertNotIn("need", self.project()["steps"][0])
        put("2026-12-01T12:00:00Z", "busy", "x2")
        put("2026-12-01T13:00:00Z", "done", "x2")
        day = json.loads(self.fleet("metrics", "--json").stdout)[0]
        self.assertEqual((day["steps_redispatched"], day["first_pass_rate"]), (1, 0.0))

    def test_resume_of_a_slimmed_step_refuses_another_folder(self) -> None:
        cli = load_script("fleet_cli", "fleet")
        step = {"id": "s1", "state": "done", "folder": "/x", "need": "n"}
        rec = {"id": "proj:a", "steps": [step]}
        cli.slim(rec)
        step = rec["steps"][0]
        self.assertNotIn("need", step)
        cli.check_resume(step, "/x")
        with self.assertRaises(SystemExit) as stop:
            cli.check_resume(step, "/y")
        self.assertIn("s1 ran in /x; resume there", str(stop.exception))

    def test_project_compact_slims_closed_steps(self) -> None:
        before = self.full_project()
        done = self.fleet("project", "compact", "--id", "proj:a")
        self.assertEqual(done.returncode, 0, done.stderr)
        rec = self.project()
        self.assert_slim(rec)
        after = len(json.dumps(rec, ensure_ascii=False).encode()) + 1
        self.assertEqual(done.stdout, "proj:a: {} -> {} bytes\n".format(before, after))
        missing = self.fleet("project", "compact", "--id", "proj:b")
        self.assertIn("no project proj:b", missing.stderr)

    def test_dispatch_resume_role_settings_name_and_text_file(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.ok("project", "step", "--project", "proj:a", "--id", "s1", "--title", "T")
        folder = self.root / "new" / "dev"
        prompt = self.root / "prompt.md"
        prompt.write_text("/loop 10m\nread the mandate\n", encoding="utf-8")
        base = ["dispatch", "--item", "i", "--folder", str(folder)]
        extras: List[List[str]] = [[], ["--text", "a", "--text-file", str(prompt)]]
        for extra in extras:
            with self.subTest(extra=extra):
                self.assertEqual(self.fleet(*(base + extra)).returncode, 2)
        missing = self.fleet(*(base + ["--text-file", str(self.root / "nope")]))
        self.assertEqual(missing.returncode, 1)
        self.assertIn("cannot read --text-file", missing.stderr)
        big = self.fleet(*base, "--text", "x" * 10001)
        self.assertEqual(big.returncode, 1)
        self.assertIn("prompt is over 10000 bytes", big.stderr)
        taken = self.fleet(*base, "--text", "x", "--name", "pl-a", env={"STUB_HAVE": "=pl-a"})
        self.assertEqual(taken.returncode, 1)
        self.assertIn("tmux session pl-a exists", taken.stderr)
        self.assertEqual(self.fleet(*base, "--text", "x", "--name", "a.b").returncode, 2)
        self.assertFalse(folder.exists())

        argv = base + ["--text-file", str(prompt), "--project", "proj:a", "--step", "s1"]
        argv += ["--role", "plead", "--name", "pl-a", "--settings", "s/lead.json"]
        argv += ["--resume", "sid-old"]
        done = self.fleet(*argv, env={"FLEET_WORKER_SETTINGS": "/s/worker.json"}, cwd=self.root)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), "sid-old")
        self.assertTrue(folder.is_dir())
        start = [c for c in self.tmux_calls() if c[0] == "new-session"][-1]
        self.assertEqual(start[:6], ["new-session", "-d", "-s", "pl-a", "-c", str(folder)])
        self.assertIn("FLEET_ROLE=plead", start)
        claude = json.loads((self.root / "claude.json").read_text())
        self.assertEqual(
            claude,
            ["--resume", "sid-old", "-n", "pl-a", "--settings", str(self.root / "s/lead.json")]
            + ["--permission-mode", "auto", "--", "/loop 10m\nread the mandate\n"],
        )
        step = self.project()["steps"][0]
        self.assertEqual((step["session"], step["folder"]), ("sid-old", str(folder)))
        other = base[:4] + [str(self.root), "--text", "x", "--project", "proj:a", "--step", "s1"]
        moved = self.fleet(*other, "--resume", "sid-old")
        self.assertEqual(moved.returncode, 1)
        self.assertIn("ran in {}; resume there".format(folder), moved.stderr)
        home = self.fleet(*base, "--text", "x", env={"FLEET_WORKER_SETTINGS": "~/w.json"})
        self.assertEqual(home.returncode, 0, home.stderr)
        claude = json.loads((self.root / "claude.json").read_text())
        self.assertIn(os.path.expanduser("~/w.json"), claude)

    def ask(self, *argv: str, at: str, host: str = "hosta") -> str:
        cli = load_script("fleet_cli", "fleet")
        out = io.StringIO()
        with mock.patch.object(fl, "now", return_value=at), mock.patch.dict(
            os.environ, {"FLEET_HOST": host}
        ), contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["ask"] + list(argv) + PROOF), 0)
        return out.getvalue()

    def test_only_the_lead_sets_allow_tags_and_wait_is_a_step_kind(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        step = ["project", "step", "--project", "proj:a", "--id", "s1", "--tag", "allow/self-dm"]
        for role in ("worker", "plead", ""):
            got = self.fleet(*step, env={"FLEET_ROLE": role})
            self.assertNotEqual(got.returncode, 0, role)
            self.assertIn("only the lead", got.stderr)
        tag = ["project", "set", "--id", "proj:a", "--tag", "allow/x"]
        self.assertNotEqual(self.fleet(*tag, env={"FLEET_ROLE": "worker"}).returncode, 0)
        self.assertEqual(
            self.fleet(
                *step, "--title", "W", "--kind", "wait", env={"FLEET_ROLE": "lead"}
            ).returncode,
            0,
        )
        (made,) = json.loads(self.fleet("projects", "--json").stdout)[0]["steps"]
        self.assertEqual((made["tags"], made["kind"]), (["allow/self-dm"], "wait"))

    def test_a_project_lead_only_adds_its_grant_tag_and_only_the_lead_drops_one(self) -> None:
        for pid in ("proj:a", "proj:b"):
            self.ok("project", "set", "--id", pid, "--title", pid)
        fam = {"FLEET_ROLE": "plead", "FLEET_PROJECT": "proj:a"}

        def step(pid: str, *tags: str) -> List[str]:
            flags = [word for tag in tags for word in ("--tag", tag)]
            return ["project", "step", "--project", pid, "--id", "s1", "--title", "S", *flags]

        refused = [
            (step("proj:b", "allow/aws-admin"), fam),
            (step("proj:a", "allow/self-dm"), fam),
            (["project", "set", "--id", "proj:a", "--tag", "allow/aws-admin"], fam),
            (
                step("proj:a", "allow/aws-admin"),
                {"FLEET_ROLE": "worker", "FLEET_PROJECT": "proj:a"},
            ),
            (step("proj:a", "allow/aws-admin"), {"FLEET_ROLE": ""}),
        ]
        for argv, env in refused:
            got = self.fleet(*argv, env=env)
            self.assertNotEqual(got.returncode, 0, (argv, env))
            self.assertIn("only the lead", got.stderr)
        self.assertEqual(self.fleet(*step("proj:a", "allow/aws-admin", "x"), env=fam).returncode, 0)
        lead = {"FLEET_ROLE": "lead"}
        self.assertEqual(self.fleet(*step("proj:a", "allow/self-dm"), env=lead).returncode, 0)
        self.assertEqual(self.fleet(*step("proj:a", "y"), env=fam).returncode, 0)
        self.assertEqual(
            self.fleet(*step("proj:a", "z"), env={"FLEET_ROLE": "worker"}).returncode, 0
        )

        def tags() -> List[str]:
            projects = json.loads(self.fleet("projects", "--json").stdout)
            (made,) = next(p for p in projects if p["id"] == "proj:a")["steps"]
            return list(made["tags"])

        self.assertEqual(tags(), ["z", "allow/self-dm"])
        self.assertEqual(self.fleet(*step("proj:a", "z"), env=lead).returncode, 0)
        self.assertEqual(tags(), ["z"])

    def pane(self, **env: str) -> Dict[str, str]:
        return dict(env, pane_start_command="claude --session-id {} -n w".format(uuid.uuid4()))

    def test_agent_roles_limit_send_dispatch_and_ask(self) -> None:
        panes = {
            "=fleet-lead:1": self.pane(FLEET_ROLE="lead"),
            "=w:1": self.pane(FLEET_ROLE="worker", FLEET_PROJECT="proj:a"),
            "=x:1": self.pane(FLEET_ROLE="worker", FLEET_PROJECT="proj:b"),
            "=p:1": self.pane(FLEET_ROLE="plead", FLEET_PROJECT="proj:a"),
        }
        os.environ["STUB_PANES"] = json.dumps(panes)
        rows = (
            ("lead", "lead", "", "fleet-lead:1"),
            ("w", "worker", "proj:a", "w:1"),
            ("x", "worker", "proj:b", "x:1"),
            ("p", "plead", "proj:a", "p:1"),
            ("forged", "worker", "proj:a", "fleet-lead:1"),
        )
        for rid, role, project, link in rows:
            row = {"id": rid, "role": role, "project": project, "link": "tmux:" + link}
            fl.append(fl.outbox_path(), row)
        worker = str(self.root / "worker.json")
        Path(worker).write_text("{}")
        fam = {"FLEET_ROLE": "plead", "FLEET_PROJECT": "proj:a", "FLEET_WORKER_SETTINGS": worker}
        lead = {"FLEET_ROLE": "lead", "FLEET_WORKER_SETTINGS": worker}
        send = ["send", "--text", "hi", "--row"]
        cases = [
            ("lead", {"FLEET_ROLE": "worker"}, False),
            ("w", {"FLEET_ROLE": "worker"}, False),
            ("lead", fam, False),
            ("x", fam, False),
            ("p", fam, False),
            ("forged", fam, False),
            ("w", fam, True),
            ("lead", lead, False),
            ("forged", lead, False),
            ("x", lead, True),
            ("p", lead, True),
            ("w", {"FLEET_ROLE": "bogus"}, False),
        ]
        for rid, env, ok in cases:
            with self.subTest(row=rid, env=env):
                self.assertEqual(self.fleet(*send, rid, env=env).returncode == 0, ok)
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.ok("project", "set", "--id", "proj:b", "--title", "B")
        go = ["dispatch", "--item", "i", "--folder", str(self.root / "d"), "--text", "x"]
        for extra, env, err in (
            ([], {"FLEET_ROLE": "worker", "FLEET_WORKER_SETTINGS": worker}, "not allowed"),
            ([], {"FLEET_ROLE": "lead"}, "only with FLEET_WORKER_SETTINGS"),
            (["--settings", str(self.root / "o.json")], lead, "only with FLEET_WORKER_SETTINGS"),
            (["--project", "proj:a", "--role", "plead"], fam, "only workers in its own project"),
            (["--project", "proj:b"], fam, "only workers in its own project"),
        ):
            with self.subTest(extra=extra, env=env):
                got = self.fleet(*go, *extra, env=env)
                self.assertNotEqual(got.returncode, 0)
                self.assertIn(err, got.stderr)
        self.assertEqual(self.fleet(*go, "--settings", worker, env=lead).returncode, 0)
        done = self.fleet(*go, "--project", "proj:a", env=fam)
        self.assertEqual(done.returncode, 0, done.stderr)
        start = [c for c in self.tmux_calls() if c[0] == "new-session"][-1]
        self.assertIn("FLEET_WORKER_SETTINGS=" + worker, start)
        ask = [
            "ask",
            "--project",
            "proj:a",
            "--step",
            "q",
            "--question",
            "Q?",
            "--rec",
            "R",
            *PROOF,
        ]
        for role in ("worker", "plead"):
            got = self.fleet(*ask, env={"FLEET_ROLE": role})
            self.assertNotEqual(got.returncode, 0, role)
            self.assertIn("not allowed for FLEET_ROLE=" + role, got.stderr)

    def keys_sent(self, pane: Dict[str, str], **mine: str) -> int:
        cli = load_script("fleet_cli", "fleet")
        fl.append(fl.outbox_path(), {"id": "r", "role": "worker", "link": "tmux:w:1"})
        panes = mock.patch.dict(os.environ, STUB_PANES=json.dumps({"=w:1": pane}))
        before = len(self.tmux_calls())
        with panes, mock.patch.object(cli, "agent_env", return_value=mine):
            with contextlib.redirect_stderr(io.StringIO()), contextlib.suppress(SystemExit):
                cli.main(["send", "--row", "r", "--text", "hi"])
        return sum(c[0] == "send-keys" for c in self.tmux_calls()[before:])

    def test_send_reaches_a_dispatched_pane_whose_environ_cannot_be_read(self) -> None:
        cli = load_script("fleet_cli", "fleet")
        plead = {"FLEET_ROLE": "plead", "FLEET_PROJECT": "proj:a"}
        for resume in (None, str(uuid.uuid4())):
            cli.start_shade("w", str(self.root), str(uuid.uuid4()), {}, None, "do --x", resume)
            argv = self.tmux_calls()[-1]
            start = " ".join(argv[argv.index("--") + 1 :])
            pane = {"FLEET_ROLE": "worker", "FLEET_PROJECT": "proj:a", "pane_start_command": start}
            for mine in ({"FLEET_ROLE": "lead"}, plead):
                with self.subTest(resume=resume, mine=mine):
                    self.assertEqual(self.keys_sent(dict(pane, pane_pid="1"), **mine), 2)

    def test_send_refuses_a_pane_that_dispatch_did_not_start(self) -> None:
        worker = {"FLEET_ROLE": "worker", "FLEET_PROJECT": "proj:a"}
        started = "claude --session-id 1 -n w"
        for pane in (
            {},
            {"pane_start_command": started},
            {"pane_start_command": started, "FLEET_ROLE": "lead"},
            worker,
            dict(worker, pane_start_command="claude --resume 1"),
            dict(worker, pane_start_command="claude --continue 'say {}'".format(started)),
        ):
            for mine in ({"FLEET_ROLE": "lead"}, dict(worker, FLEET_ROLE="plead")):
                with self.subTest(pane=pane, mine=mine):
                    self.assertEqual(self.keys_sent(pane, **mine), 0)

    @unittest.skipUnless(Path("/proc/self/environ").exists(), "needs /proc")
    def test_a_child_cannot_drop_or_forge_its_session_env(self) -> None:
        open_json = str(self.root / "open.json")
        worker = str(self.root / "worker.json")
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.ok("project", "set", "--id", "proj:b", "--title", "B")
        fl.append(fl.outbox_path(), {"id": "r", "link": "tmux:w:1"})
        os.environ["STUB_PANES"] = json.dumps({"=w:1": self.pane(FLEET_ROLE="worker")})
        go = "dispatch --item i --folder {} --text x".format(self.root / "d")
        for env, inner in (
            ({"FLEET_ROLE": "worker"}, "env -u FLEET_ROLE {fleet} send --row r --text hi"),
            (
                {"FLEET_ROLE": "worker"},
                "FLEET_ROLE=lead {fleet} ask --project proj:a --step q" " --question Q --rec R",
            ),
            (
                {"FLEET_ROLE": "plead", "FLEET_PROJECT": "proj:a", "FLEET_WORKER_SETTINGS": worker},
                "FLEET_WORKER_SETTINGS={o} {fleet} " + go + " --project proj:a --settings {o}",
            ),
            (
                {"FLEET_ROLE": "plead", "FLEET_PROJECT": "proj:a", "FLEET_WORKER_SETTINGS": worker},
                "FLEET_PROJECT=proj:b {fleet} " + go + " --project proj:b",
            ),
        ):
            command = inner.format(fleet="{} {}".format(sys.executable, FLEET), o=open_json)
            with self.subTest(command=command):
                got = subprocess.run(
                    ["bash", "-c", command + "; exit $?"],
                    env=dict(os.environ, **env),
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(got.returncode, 0, got.stderr)
        self.assertEqual([c for c in self.tmux_calls() if c[0] in ("send-keys", "new-session")], [])

    def test_a_busy_step_needs_a_crew_session_not_the_lead(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        lead_sid, w_sid = str(uuid.uuid4()), str(uuid.uuid4())
        fl.append(fl.outbox_path(), {"id": lead_sid, "role": "lead"})
        fl.append(fl.outbox_path(), {"id": w_sid, "role": "worker", "project": "proj:a"})
        step = ["project", "step", "--project", "proj:a", "--id", "s1", "--title", "Watch"]
        lead = {"FLEET_ROLE": "lead"}
        for extra in ([], ["--session", lead_sid]):
            got = self.fleet(*step, "--state", "busy", *extra, env=lead)
            self.assertNotEqual(got.returncode, 0, extra)
            self.assertIn("needs a crew session", got.stderr)
        self.assertEqual(self.fleet(*step, "--state", "todo", env=lead).returncode, 0)
        got = self.fleet(*step, "--state", "busy", "--session", w_sid, env=lead)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(self.fleet(*step, "--state", "busy").returncode, 0)
        wait = ["project", "step", "--project", "proj:a", "--id", "w1", "--title", "Wait: x"]
        got = self.fleet(*wait, "--kind", "wait", "--state", "busy", "--waiting-on", "x", env=lead)
        self.assertEqual(got.returncode, 0, got.stderr)

    def test_the_ask_line_shows_two_short_evidence_entries(self) -> None:
        cli = load_script("fleet_cli", "fleet")
        ask: Dict[str, Any] = {
            "project": "p",
            "step": "q",
            "question": "Q",
            "rec": "R",
            "checked": "c",
        }
        ask["evidence"] = ["a.py:{}".format(i) + "x" * 200 for i in range(4)]
        line = cli.ask_line(ask, full=True)
        self.assertIn("(+2)", line)
        self.assertNotIn("a.py:2", line)
        self.assertLess(len(line), 600)

    def test_step_rec_answer_and_waiting_on_round_trip(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        step = ["project", "step", "--project", "proj:a", "--id", "s1"]
        self.ok(*step, "--title", "T", "--rec", "take B", "--waiting-on", "user")
        self.ok(*step, "--state", "done", "--answer", "B it is", "--waiting-on", "lead")
        self.assertEqual(self.fleet(*step, "--waiting-on", "two words").returncode, 2)
        (got,) = json.loads(self.fleet("projects", "--json").stdout)[0]["steps"]
        self.assertEqual(
            (got["rec"], got["answer"], got["waiting_on"], got["state"]),
            ("take B", "B it is", "lead", "done"),
        )
        cli = load_script("fleet_cli", "fleet")
        cli.main(step + ["--rec", "r" * 5000, "--answer", "a" * 5000])
        line = fl.projects_path().read_bytes().splitlines()[-1]
        self.assertLess(len(line) + 1, fl.MAX_LINE)

    def test_ask_refusals_write_nothing(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        first = ["--project", "proj:a", "--step", "q1", "--question", "Ship it now?", "--rec", "y"]
        self.ask(*first, at="2026-12-01T10:00:00Z")
        lines = fl.projects_path().read_bytes()
        base = ["ask", "--project", "proj:a", "--step", "q2", *PROOF]
        for argv, why in (
            (["--question", "  ", "--rec", "r"], "non-empty --question"),
            (["--question", "q" * 601, "--rec", "r"], "over 600 characters"),
            (["--question", "Why?", "--rec", " "], "non-empty --rec"),
            (["--question", " ship  IT, now! ", "--rec", "r"], "step q1 asks this already"),
            (["--question", "Which?", "--rec", "a", "--option", "b"], "first --option must be"),
            (
                ["--question", "Which?", "--rec", "a"] + ["--option", "a"] * 10,
                "at most 9 --option",
            ),
            (["--question", "Which?", "--rec", "a", "--option", "a", "--option", " "], "is empty"),
            (["--question", "Which?", "--rec", "a"] + ["--option", "a"] * 2, "are the same"),
        ):
            with self.subTest(why=why):
                done = self.fleet(*(base + argv))
                self.assertEqual(done.returncode, 2)
                self.assertEqual(len(done.stderr.splitlines()), 1)
                self.assertIn(why, done.stderr)
        self.assertEqual(fl.projects_path().read_bytes(), lines)
        self.assertEqual(len(fl.asks_path().read_text().splitlines()), 1)

    def test_ask_writes_step_and_asks_file_and_prints_the_post_line(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.fleet("project", "set", "--id", "proj:b", "--title", "B", env={"FLEET_HOST": "hostb"})
        out = ""
        for n in range(6):
            pid, host = ("proj:b", "hostb") if n % 2 else ("proj:a", "hosta")
            argv = ["--project", pid, "--step", "q{}".format(n), "--question", "Q {}?".format(n)]
            argv += ["--rec", "R {}".format(n), "--link", "https://x/{}".format(n)]
            out = self.ask(*argv, at="2026-12-01T10:00:0{}Z".format(n), host=host)
        line = "ASK proj:{1}#q{0}: Q {0}? (rec: R {0}) https://x/{0}"
        shown = [line.format(n, "ab"[n % 2]) for n in range(1, 6)]
        stamps = ["2026-12-01T10:00:0{}Z ".format(n) for n in range(1, 6)]
        how = "answer: tap :+1: = rec or :-1: = no on this self-DM message, reply to it,"
        how += " or tick in OmniFocus = rec, or note 'answer: ...'"
        last = shown[-1] + " | evidence: a.py:1 | checked: read a.py:1, it drops X | " + how
        self.assertEqual(out.splitlines(), [a + b for a, b in zip(stamps, shown)] + [last])
        row = next(fl.read(fl.asks_path()))
        keys = ["at", "project", "step", "question", "rec", "link"]
        self.assertEqual(
            [row[k] for k in keys],
            ["2026-12-01T10:00:00Z", "proj:a", "q0", "Q 0?", "R 0", "https://x/0"],
        )
        step = self.project()["steps"][0]
        keys = ["id", "title", "kind", "state", "waiting_on", "need", "rec"]
        self.assertEqual(
            [step[k] for k in keys], ["q0", "Q 0?", "ask", "ask", "user", "Q 0?", "R 0"]
        )

    def test_tap_options_refuse_blank_and_duplicate(self) -> None:
        cli = load_script("fleet_cli", "fleet")
        self.assertEqual(cli.tap_options(["a", " b  c "], "a"), ["a", "b c"])
        self.assertEqual(cli.tap_options([], "a"), [])
        for texts, why in (
            (["a", " "], "--option is empty"),
            (["a", "b c", "b  c"], "two --option are the same"),
            (["b"], "first --option must be"),
            (["a"] * 10, "at most 9 --option"),
        ):
            err = io.StringIO()
            with self.subTest(why=why), contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as stop:
                    cli.tap_options(texts, "a")
                self.assertEqual(stop.exception.code, 2)
                self.assertIn(why, err.getvalue())

    def test_ask_options_are_stored_and_printed_numbered(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        argv = ["--project", "proj:a", "--step", "q1", "--question", "Which plan?"]
        argv += ["--rec", "plan A", "--option", "plan A", "--option", " plan  B "]
        out = self.ask(*argv, at="2026-12-01T10:00:00Z")
        last = out.splitlines()[-1]
        self.assertIn(" | options: :one: plan A; :two: plan B | ", last)
        how = "answer: tap :one:..:two: for an option, :+1: = rec or :-1: = no on this self-DM"
        how += " message, reply to it, or tick in OmniFocus = rec, or note 'answer: ...'"
        self.assertTrue(last.endswith(" | " + how))
        self.assertEqual(next(fl.read(fl.asks_path()))["options"], ["plan A", "plan B"])

    def test_ask_reword_check(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.ok("project", "set", "--id", "proj:c", "--title", "C")
        at = "2026-12-01T10:00:00Z"
        self.ask(
            "--project",
            "proj:a",
            "--step",
            "q1",
            "--question",
            "Merge the PR?",
            "--rec",
            "y",
            at=at,
        )
        again = ["--step", "q2", "--question", "merge  the pr", "--rec", "y"]
        self.assertEqual(self.fleet("ask", "--project", "proj:a", *again, *PROOF).returncode, 2)
        self.ask("--project", "proj:c", *again, at=at)
        self.ask("--project", "proj:a", *again, "--replace", "--title", "Again", at=at)
        other = ["--step", "q3", "--question", "Merge the docs PR?", "--rec", "n"]
        self.ask("--project", "proj:a", *other, at=at)
        for sid in ("q1", "q2"):
            self.ok("project", "step", "--project", "proj:a", "--id", sid, "--state", "done")
        self.ask(
            "--project",
            "proj:a",
            "--step",
            "q4",
            "--question",
            "Merge the PR?",
            "--rec",
            "y",
            at=at,
        )
        steps = self.project()["steps"]
        self.assertEqual([s["id"] for s in steps], ["q1", "q2", "q3", "q4"])
        self.assertEqual(steps[1]["title"], "Again")

    def test_ask_reword_check_sees_full_question_after_fit_cuts_need(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A", "--note", "n" * 1400)
        words = ("alpha", "bravo", "charlie", "delta")
        questions = [((w + " ") * 120)[:594] + "?" for w in words]
        for n, question in enumerate(questions):
            argv = ["--project", "proj:a", "--step", "q{}".format(n), "--question", question]
            self.ask(*argv, "--rec", "r" * 300, at="2026-12-01T10:00:0{}Z".format(n))
        need = str(self.project()["steps"][0]["need"])
        self.assertLess(len(need), len(questions[0]))
        again = ["--step", "q9", "--question", questions[0], "--rec", "y"]
        done = self.fleet("ask", "--project", "proj:a", *again, *PROOF)
        self.assertEqual(done.returncode, 2)
        self.assertIn("step q0 asks this already", done.stderr)

    def test_ask_needs_evidence_and_checked(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        base = ["ask", "--project", "proj:a", "--step", "q1", "--question", "Go?", "--rec", "y"]
        ok = ["--evidence", "https://x/1", "--checked", "opened it"]
        for argv, why in (
            (["--checked", "c"], "--evidence"),
            (["--evidence", "a.py:1"], "--checked"),
            (ok[:2] + ["--checked", "  "], "--checked is empty"),
            (ok[2:] + ["--evidence", "trust me"], "is not a URL, a path:line"),
            (ok[2:] + ["--evidence", ""], "is not a URL, a path:line"),
            (ok[2:] + ["--evidence", "a.py:1 " + "e" * 300], "over 300 characters"),
            (ok[:2] + ["--checked", "c" * 301], "over 300 characters"),
            (ok[2:] + ["--evidence", "a.py:1"] * 6, "at most 5 --evidence"),
        ):
            with self.subTest(why=why):
                done = self.fleet(*base, *argv)
                self.assertEqual(done.returncode, 2)
                self.assertIn(why, done.stderr)
        self.assertEqual(self.project()["steps"], [])
        self.assertFalse(fl.asks_path().exists())
        proof = [
            "--evidence",
            "src/x.py:535-542 (repo@abc1234)",
            "--evidence",
            "make t -> 3 failed",
        ]
        self.ok(*base, *proof, "--checked", "read  x.py:535-542:\n keeps only FINAL")
        step = self.project()["steps"][0]
        want = (proof[1::2], "read x.py:535-542: keeps only FINAL")
        self.assertEqual((step["evidence"], step["checked"]), want)
        row = next(fl.read(fl.asks_path()))
        self.assertEqual((row["evidence"], row["checked"]), (want[0], step["checked"]))

        edit = ["project", "step", "--project", "proj:a", "--id", "s1", "--title", "T"]
        self.ok(*edit, "--evidence", "https://ci/7", "--checked", "re-ran it, green")
        self.assertEqual(self.fleet(*edit, "--evidence", "nothing").returncode, 2)
        s1 = self.project()["steps"][1]
        self.assertEqual((s1["evidence"], s1["checked"]), (["https://ci/7"], "re-ran it, green"))

    def test_fit_cuts_evidence_entries_but_keeps_them(self) -> None:
        cli = load_script("fleet_cli", "fleet")
        cli.main(["project", "set", "--id", "proj:a", "--title", "A"])
        proof = ["--evidence", "a.py:1 " + "語" * 290] * 5 + ["--checked", "c" * 300]
        for n in range(4):
            argv = ["project", "step", "--project", "proj:a", "--id", "s{}".format(n)]
            cli.main(argv + ["--title", "T"] + proof)
        line = fl.projects_path().read_bytes().splitlines()[-1]
        self.assertLess(len(line) + 1, fl.MAX_LINE)
        steps = json.loads(line)["steps"]
        self.assertEqual([len(s["evidence"]) for s in steps], [5] * 4)
        self.assertLess(len(steps[0]["evidence"][0]), 297)

    def test_metrics_count_live_and_archived_lines_once(self) -> None:
        base = fl.fleet_dir()
        d1, d2 = "2026-12-01T", "2026-12-02T"

        def put(path: Path, *rows: fl.Row) -> None:
            for row in rows:
                fl.append(path, row)

        def proj(at: str, steps: List[fl.Row], status: str = "active") -> fl.Row:
            rec = {"id": "proj:a", "at": at, "status": status, "status_at": at, "items": ["i1"]}
            return dict(rec, steps=steps)

        def step(sid: str, state: str, at: str, **more: str) -> fl.Row:
            return dict(
                {"id": sid, "state": state, "at": at, "kind": "work", "session": ""}, **more
            )

        ask = step("q1", "ask", d1 + "10:00:00Z", kind="ask", waiting_on="user")
        s1 = step("s1", "busy", d1 + "10:00:00Z", session="x1")
        done = [
            step("s1", "done", d1 + "12:00:00Z", session="x2"),
            step("q1", "done", d1 + "12:00:00Z", kind="ask"),
        ]
        snaps = [
            proj(d1 + "10:00:00Z", [s1, ask]),
            proj(d1 + "11:00:00Z", [dict(s1, session="x2"), ask]),
            proj(d1 + "12:00:00Z", done),
        ]
        later = [
            step("s2", "done", d2 + "08:00:00Z", session="y1"),
            step("s3", "todo", d2 + "08:00:00Z", waiting_on="lead"),
        ]
        archived = "archive/{}/hosta.jsonl.20261201T230000Z"
        put(base / archived.format("projects"), *snaps)
        put(fl.projects_path(), snaps[-1], proj(d2 + "08:00:00Z", done + later, status="done"))
        put(base / archived.format("inbox"), {"id": "i1", "at": d1 + "09:00:00Z"})
        put(fl.inbox_path(), {"id": "i1", "state": "dispatched", "at": d1 + "09:30:00Z"})
        asked = {"id": "proj:a#q1@x", "at": d1 + "10:00:00Z", "project": "proj:a"}
        put(base / archived.format("asks"), asked)
        put(fl.asks_path(), asked)
        put(base / "asks/hostb.jsonl", {"id": "proj:b#q1@x", "at": d2 + "07:00:00Z"})
        put(
            fl.outbox_path(),
            {"id": "w1", "state": "busy", "need": "DONE: shipped", "at": d1 + "12:00:00Z"},
            {"id": "w1", "state": "gone", "need": "", "at": d1 + "13:00:00Z"},
            {"id": "w2", "state": "busy", "need": "working", "at": d2 + "08:00:00Z"},
            {"id": "w2", "state": "gone", "need": "working", "at": d2 + "09:00:00Z"},
        )
        days = json.loads(self.fleet("metrics", "--json").stdout)
        keys = ["asks_opened", "asks_answered", "ask_answer_minutes_median", "steps_done"]
        keys += ["steps_redispatched", "first_pass_rate", "lead_time_minutes_median"]
        keys += ["open_steps_by_waiting_on", "gone_unmarked"]
        self.assertEqual(
            [[d["day"]] + [d[k] for k in keys] for d in days],
            [
                ["2026-12-01", 1, 1, 120.0, 2, 1, 0.5, None, {}, 0],
                ["2026-12-02", 1, 0, None, 1, 0, 1.0, 1380.0, {"lead": 1}, 1],
            ],
        )
        since = json.loads(self.fleet("metrics", "--json", "--since", "2026-12-02").stdout)
        self.assertEqual(since, days[1:])
        table = self.fleet("metrics").stdout.splitlines()
        self.assertEqual(table[0].split()[:2], ["day", "asked"])
        self.assertEqual(
            table[2].split(),
            ["2026-12-02", "1", "0", "-", "1", "0", "1.0", "1380.0", "lead:1", "1"],
        )

    def test_page_escapes_values_and_links_only_http(self) -> None:
        title = ["--title", "<script>alert(1)</script>", "--folder", "Fleet/Web"]
        self.ok("project", "set", "--id", "proj:a", *title, "--tag", 'person/"x"')
        link = ["project", "link", "--project", "proj:a", "--kind", "pr", "--url"]
        self.ok(*link, "javascript:alert(1)")
        self.ok(*link, "https://ok/1?a=1&b=2")
        step = ["project", "step", "--project", "proj:a", "--id", "s1", "--title", "T"]
        self.ok(*step, "--need", 'say "hi" & <b>')
        ask = ["ask", "--project", "proj:a", "--step", "q1", "--question", "Go?", *PROOF]
        self.ok(*ask, "--rec", "<i>yes</i>", "--link", "JaVaScript:x")
        bound = {"FLEET_PROJECT": "proj:a", "FLEET_STEP": "s1"}
        done = self.fleet("row", "--id", "w1", "--state", "busy", "--need", "on s1", env=bound)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.ok("row", "--id", "w2", "--state", "ask", "--need", "lost", "--folder", "/w/other")
        out = self.root / "site" / "index.html"
        out.parent.mkdir()
        self.ok("page", "--out", str(out))
        page = out.read_text(encoding="utf-8")
        self.assertEqual([p.name for p in out.parent.iterdir()], ["index.html"])
        for text in ("<script", "<b>", "<i>", 'href="javascript', "src="):
            self.assertNotIn(text, page.lower())
        for text in (
            "&lt;script&gt;alert(1)&lt;/script&gt;",
            "<td>javascript:alert(1)</td>",
            "<td>JaVaScript:x</td>",
            '<a href="https://ok/1?a=1&amp;b=2">',
            "say &quot;hi&quot; &amp; &lt;b&gt;",
            "person/&quot;x&quot;",
            "<h2>Fleet/Web</h2>",
            "&lt;i&gt;yes&lt;/i&gt;",
        ):
            self.assertIn(text, page)
        self.assertRegex(page, r"generated \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ \(UTC\)")
        mine, other = page.split("<h2>Other sessions</h2>")
        self.assertIn("on s1", mine)
        self.assertIn("/w/other", other.split("<h2>Last asks</h2>")[0])
        self.assertNotIn("on s1", other)

    def test_page_shows_lead_crew_and_step_proof(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A", "--owner", "plead:ana")
        self.ok("project", "step", "--project", "proj:a", "--id", "s1", "--title", "T")
        go = ["dispatch", "--item", "i", "--folder", str(self.root), "--text", "go", "--name"]
        done = self.fleet(*go, "yarrow", "--project", "proj:a", "--step", "s1")
        self.assertEqual(done.returncode, 0, done.stderr)
        bound = {"FLEET_PROJECT": "proj:a"}
        for rid, state in (("w1", "busy"), ("w2", "gone")):
            row = ["row", "--id", rid, "--state", state, "--link", "tmux:{}:1".format(rid)]
            self.assertEqual(self.fleet(*row, env=bound).returncode, 0)
        ask = ["ask", "--project", "proj:a", "--step", "q1", "--question", "Go?", "--rec", "y"]
        self.ok(*ask, "--evidence", "https://x/1", "--evidence", "a.py:3", "--checked", "read it")
        out = self.root / "index.html"
        self.ok("page", "--out", str(out))
        page = out.read_text(encoding="utf-8")
        for text in (
            "<p class=meta>Lead: ana · Crew: 2 (w1, yarrow)</p>",
            "<td>s1</td><td>yarrow</td>",
            '<td><a href="https://x/1">https://x/1</a><br>a.py:3</td><td>read it</td>',
            "<td>w1</td><td>system</td>",
        ):
            self.assertIn(text, page)
        self.assertNotIn(done.stdout.strip(), page)

    def icon(self, name: str, body: str = '<path d="M8 21h8"/>') -> str:
        svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{}</svg>'.format(body)
        folder = self.root / "icons"
        folder.mkdir(exist_ok=True)
        (folder / (name + ".svg")).write_text(svg + "\n", encoding="utf-8")
        return "<span class=ic aria-hidden=true>{}</span>".format(svg)

    def test_page_puts_a_safe_icon_before_the_lead_and_crew_names(self) -> None:
        ana, fern, owl = self.icon("ana"), self.icon("fern"), self.icon("owl")
        self.icon("w1", '<path d="M8 21h8" onload="x()"/>')
        self.ok("project", "set", "--id", "proj:a", "--title", "A", "--owner", "plead:ana")
        self.ok("project", "step", "--project", "proj:a", "--id", "s1", "--title", "T")
        go = ["dispatch", "--item", "i", "--folder", str(self.root), "--text", "go", "--name"]
        done = self.fleet(*go, "fern", "--project", "proj:a", "--step", "s1")
        self.assertEqual(done.returncode, 0, done.stderr)
        bound = {"FLEET_PROJECT": "proj:a"}
        for rid, link in (("w1", "tmux:w1:1"), ("w3", "tmux:fam-owl:1")):
            row = ["row", "--id", rid, "--state", "busy", "--link", link]
            self.assertEqual(self.fleet(*row, env=bound).returncode, 0)
        out = self.root / "index.html"
        self.ok("page", "--out", str(out))
        page = out.read_text(encoding="utf-8")
        line = "<p class=meta>Lead: {}ana · Crew: 3 ({}fam-owl, {}fern, w1)</p>"
        self.assertIn(line.format(ana, owl, fern), page)
        self.assertIn("<td>s1</td><td>{}fern</td>".format(fern), page)
        self.assertIn("<td>w1</td>", page)
        self.assertNotIn("onload", page)

    def test_icon_html_skips_unsafe_files_and_bad_names(self) -> None:
        cli = load_script("fleet_cli", "fleet")
        for i, body in enumerate(
            (
                "<script>x()</script>",
                '<image href="a.png"/>',
                '<a xlink:href="javascript:x()"><path d="M1 1h1"/></a>',
                '<path d="M1 1h1" ONCLICK = "x()"/>',
                "<foreignObject><div>x</div></foreignObject>",
                "<style>body{display:none}</style>",
                '<path style="fill:url(https://x/1)" d="M1 1h1"/>',
                "<!-- x --><path d='M1 1h1'/>",
                "<path d='M1 1h1'>",
            )
        ):
            self.icon("bad{}".format(i), body)
            with self.subTest(body=body):
                self.assertEqual(cli.icon_html("bad{}".format(i)), "")
        (self.root / "icons" / "plain.svg").write_text("<svg><path d='M1 1h1'/></svg>")
        self.assertEqual(cli.icon_html("plain"), "")
        owl = self.icon("owl")
        self.assertEqual(cli.icon_html("fam-owl"), owl)
        self.assertEqual(cli.icon_html("fam-bad0"), "")
        whole = self.icon("fam-owl", '<circle cx="1" cy="1" r="1"/>')
        self.assertEqual(cli.icon_html("fam-owl"), whole)
        self.assertEqual(cli.icon_html("../icons/owl"), "")
        self.assertEqual(cli.icon_html(""), "")


class HostTest(FleetCase):
    """Dispatch to another host's runner. Host ids are made up: hosta dispatches, mac-1 runs."""

    def setUp(self) -> None:
        super().setUp()
        self.home = self.root / "home"
        self.work = self.home / "fleet-work"
        self.work.mkdir(parents=True)
        self.settings = self.root / "lead" / "worker-settings.json"
        self.settings.parent.mkdir()
        self.settings.write_text("{}")
        os.environ.update(
            HOME=str(self.home),
            FLEET_WORK_DIR=str(self.work),
            FLEET_STATE_DIR=str(self.root / "st"),
        )
        self.box = fl.fleet_dir() / "dispatch"

    def ok(self, *args: str, env: Optional[Dict[str, str]] = None) -> str:
        done = self.fleet(*args, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def beat(self, host: str, system: str = "darwin", age_min: float = 0) -> None:
        at = datetime.now(timezone.utc) - timedelta(minutes=age_min)
        beat = {"v": 1, "id": host, "os": system, "at": at.strftime("%Y-%m-%dT%H:%M:%SZ")}
        fl.write_file(fl.fleet_dir() / "hosts" / (host + ".json"), json.dumps(beat).encode())

    def dispatch(self, *extra: str, env: Optional[Dict[str, str]] = None) -> Any:
        argv = ["dispatch", "--item", "i", "--folder", str(self.work / "x"), "--text", "do x"]
        return self.fleet(*argv, *extra, env=env)

    def put(self, text: str = "do x", txt: bool = True, stem: str = "hosta", **over: Any) -> fl.Row:
        row: fl.Row = {"v": 1, "id": str(uuid.uuid4()), "kind": "start", "to": "mac-1"}
        row.update({"from": stem, "item": "i", "folder": "~/fleet-work/x", "name": "w1"})
        row.update(project="", step="", sha=hashlib.sha256(text.encode()).hexdigest(), at=fl.now())
        row.update(over)
        if txt:
            fl.write_file(self.box / stem / "{}.txt".format(row["id"]), text.encode())
        fl.append(self.box / (stem + ".jsonl"), row)
        return row

    def runner(self, host: str = "mac-1", **env: str) -> Any:
        argv = ["run-dispatches", "--settings", str(self.settings)]
        return self.fleet(*argv, env=dict(env, FLEET_HOST=host))

    def starts(self) -> List[List[str]]:
        return [c for c in self.tmux_calls() if c[0] == "new-session"]

    def taken(self) -> List[str]:
        return [r["id"] for r in fl.read(self.root / "st" / "dispatch-taken.jsonl")]

    def mac_rows(self) -> Dict[str, fl.Row]:
        return fl.fold(fl.read(fl.fleet_dir() / "outbox" / "mac-1.jsonl"))

    def test_dispatch_to_another_host_writes_text_step_and_row_only(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.ok("project", "step", "--project", "proj:a", "--id", "s1", "--title", "T")
        self.beat("mac-1")
        out = self.ok(*self.dispatch_args("--host", "mac-1", "--name", "w1"))
        sid = out.strip()
        self.assertEqual(self.tmux_calls(), [])
        rows = list(fl.read(self.box / "hosta.jsonl"))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            {k: row[k] for k in ("id", "kind", "to", "from", "item", "folder", "name", "step")},
            {"id": sid, "kind": "start", "to": "mac-1", "from": "hosta", "item": "i"}
            | {"folder": "~/fleet-work/x", "name": "w1", "step": "s1"},
        )
        text = (self.box / "hosta" / (sid + ".txt")).read_bytes()
        self.assertEqual((text, row["sha"]), (b"do x", hashlib.sha256(b"do x").hexdigest()))
        step = fl.fold(fl.read(fl.projects_path()))["proj:a"]["steps"][0]
        self.assertEqual(
            [step[k] for k in ("state", "session", "name", "host")], ["busy", sid, "w1", "mac-1"]
        )
        item = json.loads(self.fleet("inbox", "--json").stdout)[0]
        self.assertEqual((item["id"], item["state"]), ("i", "dispatched"))
        self.assertFalse((self.work / "x").exists())

    def dispatch_args(self, *extra: str) -> List[str]:
        argv = ["dispatch", "--item", "i", "--folder", str(self.work / "x"), "--text", "do x"]
        return argv + ["--project", "proj:a", "--step", "s1"] + list(extra)

    def test_dispatch_writes_the_row_last(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.ok("project", "step", "--project", "proj:a", "--id", "s1", "--title", "T")
        self.beat("mac-1")
        cli = load_script("fleet_cli", "fleet")
        order: List[str] = []
        real_write, real_append, real_update = fl.write_file, fl.append, fl.update

        def write(path: Path, data: bytes) -> None:
            order.append(path.suffix)
            real_write(path, data)

        def append(path: Path, row: fl.Row) -> None:
            order.append(path.parent.name)
            real_append(path, row)

        def update(path: Path, key: str, change: Any) -> fl.Row:
            order.append(path.parent.name)
            return real_update(path, key, change)

        argv = self.dispatch_args("--host", "mac-1", "--name", "w1")
        with mock.patch.object(fl, "write_file", write), mock.patch.object(
            fl, "append", append
        ), mock.patch.object(fl, "update", update), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(argv), 0)
        self.assertEqual(order, ["projects", ".txt", "inbox", "dispatch"])

    def test_a_refused_step_update_leaves_no_prompt_or_dispatched_item(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        cli = load_script("fleet_cli", "fleet")
        rec: fl.Row = {"v": 1, "id": "proj:a", "note": "", "steps": [], "at": fl.now()}
        rec["steps"].append({"id": "s1", "title": "", "state": "todo", "session": ""})
        rec["steps"][0]["title"] = "t" * (fl.MAX_LINE - 50 - cli.size(rec))
        fl.append(fl.projects_path(), rec)
        self.beat("mac-1")
        done = self.fleet(*self.dispatch_args("--host", "mac-1", "--name", "w1"))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("does not fit in one line", done.stderr)
        self.assertFalse(self.box.exists())
        self.assertEqual(json.loads(self.fleet("inbox", "--json").stdout), [])

    def test_step_session_of_a_remote_dispatch_is_not_overwritten(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.ok("project", "step", "--project", "proj:a", "--id", "s1", "--title", "T")
        self.beat("mac-1")
        sid = self.ok(*self.dispatch_args("--host", "mac-1", "--name", "w1")).strip()
        step = ["project", "step", "--project", "proj:a", "--id", "s1"]
        other = str(uuid.uuid4())
        done = self.fleet(*step, "--state", "busy", "--session", other)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("busy on dispatch {} to mac-1".format(sid), done.stderr)
        self.ok(*step, "--session", sid, "--need", "on it")
        self.assertEqual(fl.fold(fl.read(fl.projects_path()))["proj:a"]["steps"][0]["session"], sid)
        self.ok(*step, "--state", "todo", "--session", "")
        self.assertEqual(fl.fold(fl.read(fl.projects_path()))["proj:a"]["steps"][0]["session"], "")
        self.ok(*step, "--state", "busy", "--session", other)
        local = self.ok(*self.dispatch_args("--settings", str(self.settings))).strip()
        got = fl.fold(fl.read(fl.projects_path()))["proj:a"]["steps"][0]
        self.assertEqual((got["session"], got["host"]), (local, "hosta"))
        self.ok(*step, "--session", other)

    def test_folder_under_home_is_stored_from_home(self) -> None:
        real = self.root / "realhome"
        (real / "fleet-work").mkdir(parents=True)
        link = self.root / "linkhome"
        link.symlink_to(real)
        self.beat("mac-1")
        for home, folder, want in (
            (link, real / "fleet-work" / "a", "~/fleet-work/a"),
            (real, real / "fleet-work" / "b", "~/fleet-work/b"),
            (real, self.root / "elsewhere", str(self.root / "elsewhere")),
        ):
            with self.subTest(folder=folder):
                argv = ["dispatch", "--item", "i", "--folder", str(folder), "--text", "x"]
                self.ok(*argv, "--host", "mac-1", "--name", "w", env={"HOME": str(home)})
                self.assertEqual(list(fl.read(self.box / "hosta.jsonl"))[-1]["folder"], want)

    def test_dispatch_here_starts_locally_in_auto_mode(self) -> None:
        for extra in ([], ["--host", "hosta"]):
            with self.subTest(extra=extra):
                done = self.dispatch("--settings", str(self.settings), *extra)
                self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(self.box.exists())
        starts = self.starts()
        self.assertEqual(len(starts), 2)
        for argv in starts:
            claude = argv[argv.index("--") + 1 :]
            self.assertIn(
                ["--settings", str(self.settings), "--permission-mode", "auto"],
                [claude[n : n + 4] for n in range(len(claude))],
            )
            self.assertFalse(re.search(r"dangerous|bypass|skip-permissions", " ".join(argv)))

    def test_host_alias_and_runner_heartbeat(self) -> None:
        self.beat("mac-1")
        self.beat("host-b", "linux")
        self.ok(*self.dispatch_args()[:7], "--host", "mac", "--name", "w")
        self.assertEqual(list(fl.read(self.box / "hosta.jsonl"))[-1]["to"], "mac-1")
        self.beat("mac-2")
        cases = [("mac", "matches 2 runners; give an id: host-b, mac-1, mac-2"), ("nope", "ever")]
        for host, err in cases:
            with self.subTest(host=host):
                done = self.dispatch("--host", host, "--name", "w")
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(err, done.stderr)
        self.beat("mac-2", age_min=20)
        self.ok(*self.dispatch_args()[:7], "--host", "mac", "--name", "w")
        done = self.dispatch("--host", "mac-2", "--name", "w")
        self.assertIn("no runner on mac-2 for 20 min", done.stderr)
        self.beat("mac-1", age_min=30)
        done = self.dispatch("--host", "mac", "--name", "w")
        self.assertIn("matches 2 runners", done.stderr)
        (fl.fleet_dir() / "hosts" / "mac-2.json").unlink()
        done = self.dispatch("--host", "mac", "--name", "w")
        self.assertIn("no runner on mac-1 for 30 min", done.stderr)
        shutil.rmtree(str(fl.fleet_dir() / "hosts"))
        self.assertIn("matches 0 runners", self.dispatch("--host", "mac", "--name", "w").stderr)
        self.assertEqual(len(list(fl.read(self.box / "hosta.jsonl"))), 2)

    def test_remote_dispatch_refusals(self) -> None:
        self.beat("mac-1")
        for extra, env, err in (
            (["--resume", str(uuid.uuid4()), "--name", "w"], None, "new workers only"),
            (["--role", "plead", "--name", "w"], None, "new workers only"),
            ([], None, "needs --name"),
            (["--name", "w"], {"FLEET_ROLE": "worker"}, "not allowed"),
        ):
            with self.subTest(extra=extra):
                done = self.dispatch("--host", "mac-1", *extra, env=env)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(err, done.stderr)
        self.assertFalse(self.box.exists())

    def test_runner_starts_a_dispatched_row_once(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A", "--owner", "plead:ana")
        self.ok("project", "step", "--project", "proj:a", "--id", "s1", "--title", "T")
        self.beat("mac-1")
        sid = self.ok(*self.dispatch_args("--host", "mac-1", "--name", "w1")).strip()
        self.assertEqual(self.runner().returncode, 0)
        results = fl.fleet_dir() / "results" / sid
        folder = os.path.realpath(str(self.work / "x"))
        env = ["FLEET_ITEM=i", "FLEET_ROLE=worker", "FLEET_PROJECT=proj:a", "FLEET_STEP=s1"]
        env += ["FLEET_WORKER_SETTINGS=" + str(self.settings), "FLEET_DIR=" + str(fl.fleet_dir())]
        env += ["FLEET_HOST=mac-1", "FLEET_RESULTS=" + str(results)]
        env += browser_env("ana")
        want = ["new-session", "-d", "-s", "w1", "-c", folder]
        want += [x for kv in env for x in ("-e", kv)]
        want += ["--", self.env["FLEET_CLAUDE"], "--session-id", sid, "-n", "w1"]
        want += ["--settings", str(self.settings), "--permission-mode", "auto", "--", "do x"]
        self.assertEqual(self.starts(), [want])
        self.assertTrue(results.is_dir() and os.path.isdir(folder))
        row = self.mac_rows()[sid]
        self.assertEqual(
            [row[k] for k in ("state", "host", "link", "need", "role", "step")],
            ["busy", "mac-1", "tmux:w1", "dispatched from hosta", "worker", "s1"],
        )
        self.assertEqual(self.taken(), [sid])
        self.assertEqual(self.runner().returncode, 0)
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(self.taken(), [sid])

    def test_dispatch_model_and_effort_go_to_claude(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.ok("project", "step", "--project", "proj:a", "--id", "s1", "--title", "T")
        flags = ["--model", "claude-opus-5-5[1m]", "--effort", "xhigh"]
        for extra in ([], ["--resume", str(uuid.uuid4())]):
            with self.subTest(extra=extra):
                self.ok(*self.dispatch_args(*flags, *extra))
                claude = json.loads((self.root / "claude.json").read_text())
                self.assertEqual(claude[-7:], ["auto"] + flags + ["--", "do x"])
                step = fl.fold(fl.read(fl.projects_path()))["proj:a"]["steps"][0]
                self.assertEqual((step["model"], step["effort"]), ("claude-opus-5-5[1m]", "xhigh"))
        self.ok(*self.dispatch_args())
        claude = json.loads((self.root / "claude.json").read_text())
        self.assertEqual(claude[-4:], ["--permission-mode", "auto", "--", "do x"])
        self.assertFalse({"--model", "--effort"} & set(claude))
        step = fl.fold(fl.read(fl.projects_path()))["proj:a"]["steps"][0]
        self.assertEqual((step["model"], step["effort"]), ("", ""))

    def test_dispatch_refuses_a_bad_model_or_effort(self) -> None:
        self.beat("mac-1")
        bad = ["Opus", "o", "opus;id", "opus\n", "-opus", "a" * 65, "opus[2m]"]
        cases = [["--model", m] for m in bad] + [["--effort", "ultra"], ["--effort", ""]]
        for extra in cases:
            for host in ([], ["--host", "mac-1", "--name", "w"]):
                with self.subTest(extra=extra, host=host):
                    done = self.dispatch(*extra, *host)
                    self.assertEqual(done.returncode, 2)
                    self.assertIn("argument " + extra[0], done.stderr)
        self.assertEqual((self.starts(), self.box.exists()), ([], False))

    def test_runner_starts_a_remote_row_with_its_model_and_effort(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.ok("project", "step", "--project", "proj:a", "--id", "s1", "--title", "T")
        self.beat("mac-1")
        flags = ["--model", "fable", "--effort", "max"]
        sid = self.ok(*self.dispatch_args("--host", "mac-1", "--name", "w1", *flags)).strip()
        row = list(fl.read(self.box / "hosta.jsonl"))[-1]
        self.assertEqual((row["id"], row["model"], row["effort"]), (sid, "fable", "max"))
        step = fl.fold(fl.read(fl.projects_path()))["proj:a"]["steps"][0]
        self.assertEqual((step["model"], step["effort"]), ("fable", "max"))
        plain = self.put(name="w2")
        self.assertEqual(self.runner().returncode, 0)
        claude = [argv[argv.index("--") + 1 :] for argv in self.starts()]
        self.assertEqual(claude[0][-7:], ["auto"] + flags + ["--", "do x"])
        self.assertEqual(claude[1][-4:], ["--permission-mode", "auto", "--", "do x"])
        self.assertFalse({"--model", "--effort"} & set(claude[1]))
        self.assertEqual(self.mac_rows()[plain["id"]]["state"], "busy")
        self.assertEqual(self.mac_rows()[sid]["state"], "busy")

    def profile_file(self, name: str) -> str:
        path = Path(self.settings).parent / "mcp-{}.json".format(name)
        path.write_text('{"mcpServers": {}}')
        return str(path)

    def test_dispatch_profile_starts_only_its_mcp_servers(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.ok("project", "step", "--project", "proj:a", "--id", "s1", "--title", "T")
        settings = ["--settings", str(self.settings)]
        want = settings + ["--strict-mcp-config", "--mcp-config", self.profile_file("code")]
        want += ["--permission-mode", "auto", "--", "do x"]
        for extra in ([], ["--resume", str(uuid.uuid4())]):
            with self.subTest(extra=extra):
                self.ok(*self.dispatch_args("--profile", "code", *settings, *extra))
                claude = json.loads((self.root / "claude.json").read_text())
                self.assertEqual(claude[-len(want) :], want)
                step = fl.fold(fl.read(fl.projects_path()))["proj:a"]["steps"][0]
                self.assertEqual(step["profile"], "code")
        for extra in ([], ["--profile", "full"]):
            with self.subTest(extra=extra):
                self.ok(*self.dispatch_args(*settings, *extra))
                claude = json.loads((self.root / "claude.json").read_text())
                self.assertFalse({"--strict-mcp-config", "--mcp-config"} & set(claude))
                step = fl.fold(fl.read(fl.projects_path()))["proj:a"]["steps"][0]
                self.assertEqual(step["profile"], "full")

    def started_profile(self, *extra: str) -> Tuple[str, str]:
        """The MCP file name that claude got ("" for none) and the profile on step s1."""
        self.ok(*self.dispatch_args("--settings", str(self.settings), *extra))
        claude = json.loads((self.root / "claude.json").read_text())
        path = claude[claude.index("--mcp-config") + 1] if "--mcp-config" in claude else ""
        step = fl.fold(fl.read(fl.projects_path()))["proj:a"]["steps"][0]
        return os.path.basename(path), step["profile"]

    def test_new_local_worker_defaults_to_the_work_profile(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        self.ok("project", "step", "--project", "proj:a", "--id", "s1", "--title", "T")
        self.assertEqual(self.started_profile(), ("", "full"))
        self.profile_file("work")
        self.assertEqual(self.started_profile(), ("mcp-work.json", "work"))
        self.assertEqual(self.started_profile("--profile", "full"), ("", "full"))
        self.assertEqual(self.started_profile("--role", "plead"), ("", "full"))
        self.beat("mac-1")
        self.ok(*self.dispatch_args("--host", "mac-1", "--name", "w"))
        self.assertEqual(list(fl.read(self.box / "hosta.jsonl"))[-1]["profile"], "full")

    def test_resume_keeps_the_recorded_profile(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        step = ["project", "step", "--project", "proj:a", "--id"]
        self.ok(*step, "s1", "--title", "T")
        self.profile_file("work")
        self.assertEqual(self.started_profile("--resume", str(uuid.uuid4())), ("", "full"))
        self.started_profile()
        sid = fl.fold(fl.read(fl.projects_path()))["proj:a"]["steps"][0]["session"]
        self.ok(*step, "s1", "--state", "done")
        self.ok("project", "compact", "--id", "proj:a")
        resume = ["--resume", sid]
        self.assertEqual(self.started_profile(*resume), ("mcp-work.json", "work"))
        self.assertEqual(self.started_profile(*resume, "--role", "plead"), ("", "full"))
        self.assertEqual(self.started_profile(*resume), ("", "full"))

    def test_a_session_set_by_hand_has_no_recorded_profile(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        step = ["project", "step", "--project", "proj:a", "--id", "s1"]
        self.ok(*step, "--title", "T")
        self.profile_file("work")
        self.started_profile()
        other = str(uuid.uuid4())
        self.ok(*step, "--session", other)
        self.assertEqual(self.started_profile("--resume", other), ("", "full"))

    def test_dispatch_refuses_a_bad_or_missing_profile(self) -> None:
        for name in ("Code", "../code", "-code", "code\n", "a" * 33, ""):
            with self.subTest(name=name):
                done = self.dispatch("--profile=" + name)
                self.assertEqual(done.returncode, 2)
                self.assertIn("argument --profile", done.stderr)
        done = self.dispatch("--profile", "code", "--settings", str(self.settings))
        self.assertEqual(done.returncode, 1)
        self.assertIn("no profile code on this host", done.stderr)
        self.assertEqual(self.starts(), [])
        self.assertFalse((self.work / "x").exists())

    def test_profile_beside_a_link_to_the_settings_is_not_used(self) -> None:
        cli = load_script("fleet_cli", "fleet")
        real = self.profile_file("code")
        link = self.root / "link" / "worker.json"
        link.parent.mkdir()
        link.symlink_to(self.settings)
        (link.parent / "mcp-other.json").write_text("{}")
        self.assertEqual(cli.profile_config("code", str(link)), os.path.realpath(real))
        with self.assertRaisesRegex(ValueError, "no profile other"):
            cli.profile_config("other", str(link))

    def test_runner_uses_its_own_profile_file(self) -> None:
        path = self.profile_file("code")
        slim = self.put(name="w1", profile="code")
        full = self.put(name="w2", profile="full")
        lost = self.put(name="w3", profile="nope")
        self.assertEqual(self.runner().returncode, 0)
        slim_argv, full_argv = self.starts()
        at = slim_argv.index("--strict-mcp-config")
        flags = ["--strict-mcp-config", "--mcp-config", path, "--permission-mode"]
        self.assertEqual(slim_argv[at : at + 4], flags)
        self.assertNotIn("--strict-mcp-config", full_argv)
        rows = self.mac_rows()
        self.assertEqual([rows[r["id"]]["state"] for r in (slim, full)], ["busy", "busy"])
        self.assertEqual(rows[lost["id"]]["state"], "gone")
        self.assertIn("no profile nope", rows[lost["id"]]["need"])

    def test_a_broken_project_file_never_stops_a_dispatch(self) -> None:
        self.beat("mac-1")
        (fl.fleet_dir() / "projects").mkdir(parents=True, exist_ok=True)
        (fl.fleet_dir() / "projects" / "zz.jsonl").write_bytes(b'{"id": "\xff"}\n')
        self.put()
        self.assertEqual(self.runner().returncode, 0)
        self.assertIn(browser_env("w1")[0], self.starts()[0])

    def test_rows_to_another_host_are_left_alone(self) -> None:
        row = self.put(to="host-z")
        self.assertEqual(self.runner().returncode, 0)
        self.assertEqual((self.starts(), self.taken(), self.mac_rows()), ([], [], {}))
        self.assertEqual(self.runner("host-z").returncode, 0)
        self.assertEqual(self.taken(), [row["id"]])

    def test_bad_rows_are_refused_once_and_never_started(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (self.work / "out").symlink_to(outside)
        (self.work / "synced").symlink_to(fl.fleet_dir())
        old = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        cases: List[Dict[str, Any]] = [
            {"folder": "/etc"},
            {"folder": "~/../x"},
            {"folder": "~"},
            {"folder": "~/fleet-work"},
            {"folder": "~/other"},
            {"folder": "~/fleet-work/out/x"},
            {"folder": "~/fleet-work/synced/x"},
            {"folder": str(fl.fleet_dir() / "x")},
            {"folder": "fleet-work/x"},
            {"name": "a.b"},
            {"name": "--dangerously-skip-permissions"},
            {"name": "live"},
            {"id": "not-a-uuid"},
            {"text": "x" * 10001},
            {"kind": "exec"},
            {"at": old},
            {"at": "soon"},
            {"from": "host-b"},
            {"item": "i" * 201},
            {"project": "nope"},
            {"model": "Opus"},
            {"model": "--dangerously-skip-permissions"},
            {"model": "opus\n"},
            {"model": ["opus"]},
            {"effort": "ultra"},
            {"profile": "../code"},
            {"profile": ["code"]},
        ]
        live = str(uuid.uuid4())
        fl.append(fl.fleet_dir() / "outbox" / "mac-1.jsonl", {"id": live, "state": "busy"})
        reused = self.put(id=live)
        rows = [self.put(**case) for case in cases]
        self.assertEqual(self.runner(STUB_HAVE="=live").returncode, 0)
        self.assertEqual(self.starts(), [])
        self.assertEqual(sorted(self.taken()), sorted(r["id"] for r in rows + [reused]))
        mac = self.mac_rows()
        self.assertEqual(mac[live]["state"], "busy")
        for case, row in zip(cases, rows):
            with self.subTest(case=case):
                got = mac[row["id"]]
                self.assertEqual(got["state"], "gone")
                self.assertTrue(got["need"].startswith("dispatch refused: "), got["need"])
        self.assertEqual(self.runner().returncode, 0)
        outbox = fl.fleet_dir() / "outbox" / "mac-1.jsonl"
        self.assertEqual(len(list(fl.read(outbox))), len(rows) + 1)

    def test_row_keys_cannot_choose_settings_binary_flags_env_or_role(self) -> None:
        evil = str(self.root / "evil")
        self.put(settings=evil, claude=evil, args=["--dangerously-skip-permissions"])
        self.put(name="w2", env={"FLEET_ROLE": "lead"}, role="lead", resume=str(uuid.uuid4()))
        self.assertEqual(self.runner().returncode, 0)
        starts = self.starts()
        self.assertEqual(len(starts), 2)
        for argv in starts:
            self.assertNotIn(evil, " ".join(argv))
            self.assertIn("FLEET_ROLE=worker", argv)
            self.assertNotIn("--resume", argv)
            claude = argv[argv.index("--") + 1 :]
            self.assertEqual(claude[0], self.env["FLEET_CLAUDE"])
            self.assertEqual(
                claude[5:9], ["--settings", str(self.settings), "--permission-mode", "auto"]
            )
            self.assertFalse(re.search(r"dangerous|bypass|skip-permissions", " ".join(argv)))

    def waits(self, row: fl.Row) -> List[str]:
        outbox = fl.fleet_dir() / "outbox" / "mac-1.jsonl"
        return [r["need"] for r in fl.read(outbox) if r["id"] == row["id"] and r["state"] == "wait"]

    def test_a_row_waits_for_its_text_file(self) -> None:
        row = self.put(txt=False)
        bad = self.put(name="w2")
        fl.write_file(self.box / "hosta" / "{}.txt".format(bad["id"]), b"other text")
        txt = self.box / "hosta" / "{}.txt".format(row["id"])
        self.assertEqual(self.runner().returncode, 0)
        fl.write_file(txt, b"other text")
        self.assertEqual(self.runner().returncode, 0)
        self.assertEqual((self.starts(), self.taken()), ([], []))
        missing = "dispatch waits: prompt file {}.txt is missing".format(row["id"])
        sha = "dispatch waits: prompt file sha256 does not match the row"
        self.assertEqual((self.waits(row), self.waits(bad)), ([missing, sha], [sha]))
        fl.write_file(txt, b"do x")
        self.assertEqual(self.runner().returncode, 0)
        self.assertEqual(self.runner().returncode, 0)
        self.assertEqual((len(self.starts()), self.taken()), (1, [row["id"]]))
        self.assertEqual(self.mac_rows()[row["id"]]["state"], "busy")

    def test_a_row_waits_for_its_busy_step(self) -> None:
        path = fl.fleet_dir() / "projects" / "hosta.jsonl"
        step = {"id": "s1", "state": "todo", "session": ""}
        fl.append(path, {"id": "proj:a", "steps": [step]})
        row = self.put(project="proj:a", step="s1")
        gone = self.put(name="w2", project="proj:b")
        meadow = dict(step, state="busy", session="meadowsweet")
        fl.append(path, {"id": "proj:a", "steps": [meadow]})
        self.assertEqual(self.runner().returncode, 0)
        fl.append(path, {"id": "proj:a", "steps": [dict(step, state="busy", session="other")]})
        self.assertEqual(self.runner().returncode, 0)
        self.assertEqual((self.starts(), self.taken()), ([], []))
        why = "dispatch waits: step s1 session is {}, not this dispatch"
        self.assertEqual(self.waits(row), [why.format("meadowsweet"), why.format("other")])
        self.assertEqual(self.waits(gone), ["dispatch waits: project proj:b is not in hosta.jsonl"])
        fl.append(path, {"id": "proj:a", "steps": [dict(step, state="busy", session=row["id"])]})
        self.assertEqual(self.runner().returncode, 0)
        self.assertEqual(self.runner().returncode, 0)
        self.assertEqual((len(self.starts()), self.taken()), (1, [row["id"]]))

    def test_runner_settings_must_exist_outside_the_synced_folder(self) -> None:
        self.put()
        synced = fl.fleet_dir() / "worker.json"
        synced.write_text("{}")
        for path in (self.root / "missing.json", synced):
            with self.subTest(path=path):
                argv = ["run-dispatches", "--settings", str(path)]
                done = self.fleet(*argv, env={"FLEET_HOST": "mac-1"})
                self.assertEqual(done.returncode, 1)
        self.assertEqual((self.starts(), self.taken()), ([], []))
        self.assertFalse((fl.fleet_dir() / "hosts").exists())

    def test_send_to_a_remote_row_goes_through_its_runner(self) -> None:
        row = self.put()
        self.assertEqual(self.runner().returncode, 0)
        before = len(self.tmux_calls())
        self.ok("send", "--row", row["id"], "--text", "/exit")
        self.assertEqual(len(self.tmux_calls()), before)
        send = list(fl.read(self.box / "hosta.jsonl"))[-1]
        self.assertEqual(
            [send[k] for k in ("kind", "to", "from", "session", "text")],
            ["send", "mac-1", "hosta", row["id"], "/exit"],
        )
        fl.append(
            fl.fleet_dir() / "outbox" / "mac-1.jsonl", {"id": str(uuid.uuid4()), "host": "mac-1"}
        )
        stray = list(fl.read(fl.fleet_dir() / "outbox" / "mac-1.jsonl"))[-1]["id"]
        self.ok("send", "--row", stray, "--text", "hi")
        run = self.runner(STUB_HAVE="=w1")
        self.assertEqual(run.returncode, 0)
        typed = [c for c in self.tmux_calls() if c[0] == "send-keys"]
        self.assertEqual(
            typed,
            [["send-keys", "-t", "=w1:", "-l", "/exit"], ["send-keys", "-t", "=w1:", "Enter"]],
        )
        refused = list(fl.read(self.box / "hosta.jsonl"))[-1]["id"]
        self.assertIn(refused, self.taken())
        self.assertNotIn(refused, self.mac_rows())
        self.assertIn("send {} refused".format(refused), run.stderr)

    def test_a_remote_send_too_long_for_one_row_is_refused_not_cut(self) -> None:
        row = self.put()
        self.assertEqual(self.runner().returncode, 0)
        sends = self.box / "hosta.jsonl"
        before = len(list(fl.read(sends)))
        done = self.fleet("send", "--row", row["id"], "--text", "x" * (fl.MAX_LINE - 100))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("must be under {}".format(fl.MAX_LINE), done.stderr)
        self.assertEqual(len(list(fl.read(sends))), before)

    def test_a_failed_remote_send_writes_no_worker_row(self) -> None:
        row = self.put()
        self.assertEqual(self.runner().returncode, 0)
        self.ok("send", "--row", row["id"], "--text", "/exit")
        send = list(fl.read(self.box / "hosta.jsonl"))[-1]["id"]
        run = self.runner(STUB_HAVE="=w1", STUB_FAIL="send-keys")
        self.assertEqual(run.returncode, 0)
        self.assertIn("send {} failed: tmux: CalledProcessError".format(send), run.stderr)
        self.assertNotIn("/exit", run.stderr)
        self.assertIn(send, self.taken())
        self.assertNotIn(send, self.mac_rows())
        self.assertEqual(self.mac_rows()[row["id"]]["state"], "busy")

    def needs(self, *extra: str, load: float = 16, cores: int = 32) -> Tuple[str, str]:
        """Dispatch here in-process with a fixed load: the host and the line that says why."""
        cli = load_script("fleet_cli", "fleet")
        argv = ["dispatch", "--item", "i", "--text", "x", "--settings", str(self.settings)]
        argv += [] if "--folder" in extra else ["--folder", str(self.work / uuid.uuid4().hex)]
        argv += [] if "--name" in extra else ["--name", "w" + uuid.uuid4().hex]
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(os, "getloadavg", return_value=(load, 0, 0)):
            with mock.patch.object(os, "cpu_count", return_value=cores):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    try:
                        cli.main(argv + list(extra))
                    except SystemExit as stop:
                        return "refused", str(stop.code)
        uuid.UUID(out.getvalue().strip())
        found = re.search(r"^fleet: host (\S+): (.+)$", err.getvalue(), re.M)
        assert found is not None, err.getvalue()
        return found.group(1), found.group(2)

    def load_beat(self, host: str, load: Any, cores: Any = 32, age_min: float = 0) -> None:
        self.beat(host, "linux", age_min)
        path = fl.fleet_dir() / "hosts" / (host + ".json")
        beat = dict(json.loads(path.read_text()), load=load, cores=cores)
        fl.write_file(path, json.dumps(beat).encode())

    def signin(self, host: str, state: str = "done", age_min: float = 0) -> None:
        at = datetime.now(timezone.utc) - timedelta(minutes=age_min)
        row = {"id": "signin@" + host, "host": host, "state": state}
        row["at"] = at.strftime("%Y-%m-%dT%H:%M:%SZ")
        fl.append(fl.fleet_dir() / "outbox" / (host + ".jsonl"), row)

    def table(self, **needs: Any) -> None:
        needs = needs or {"nothing": ["arm", "box", "hosta"], "big": ["arm"], "files": ["hosta"]}
        (self.settings.parent / "needs.json").write_text(json.dumps(needs))

    def forget(self) -> None:
        (self.root / "st" / "placed.json").unlink()

    def test_a_need_goes_to_the_least_busy_host_that_has_it(self) -> None:
        self.table()
        for host in ("hosta", "arm", "box"):
            self.signin(host)
        for arm, box, here, want in (
            (8, 12, 16, ("arm", "needs nothing: 0.25 a core; box 0.38; here 0.50")),
            (40, 12, 16, ("box", "needs nothing: 0.38 a core; arm 1.25; here 0.50")),
            (40, 32, 16, ("hosta", "needs nothing: 0.50 a core; arm 1.25; box 1.00")),
            (8, 8, 8, ("arm", "needs nothing: 0.25 a core; box 0.25; here 0.25")),
        ):
            with self.subTest(arm=arm, box=box, here=here):
                self.load_beat("arm", arm)
                self.load_beat("box", box)
                self.assertEqual(self.needs("--needs", "nothing", load=here), want)
                self.forget()
        self.load_beat("arm", 90)
        self.assertEqual(self.needs("--needs", "big"), ("arm", "needs big: only there"))
        got = self.needs("--needs", "files", load=90)
        self.assertEqual(got, ("hosta", "needs files: only here"))
        self.assertEqual(self.needs("--needs", "nothing", "--host", "arm"), ("arm", "--host"))

    def test_a_host_that_is_offline_signed_out_or_has_no_load_is_out(self) -> None:
        self.table(nothing=["arm", "hosta"], big=["arm"])
        self.signin("hosta")
        here = "needs nothing: 0.50 a core; arm "
        self.assertEqual(self.needs("--needs", "nothing"), ("hosta", here + "no beat"))
        for age, why in ((6, "beat 6 min old"), (-30, "beat -30 min old")):
            self.load_beat("arm", 0, age_min=age)
            self.forget()
            self.assertEqual(self.needs("--needs", "nothing"), ("hosta", here + why))
        bad: List[Tuple[Any, Any]] = [(None, 32), ("1", 32), (-50, 32), (float("nan"), 32)]
        bad += [(float("inf"), 32), (True, 32), (10**400, 32), (1, 0), (1, "32"), (1, None)]
        for load, cores in bad:
            with self.subTest(load=str(load)[:9], cores=cores):
                self.load_beat("arm", load, cores)
                self.forget()
                got = self.needs("--needs", "nothing")
                self.assertEqual(got, ("hosta", here + "no load in its beat"))
        self.load_beat("arm", 0)
        rows = (("ask", 0, "hosta"), ("done", 13 * 60, "hosta"), ("done", 1, "arm"))
        for state, age, want in rows:
            with self.subTest(state=state, age=age):
                self.signin("arm", state, age)
                self.forget()
                to, why = self.needs("--needs", "nothing")
                self.assertEqual((to, "arm sign-in needs renewal" in why), (want, want == "hosta"))

    def test_no_host_fits_starts_here_or_is_refused_when_here_lacks_the_word(self) -> None:
        self.table(mac=["mac-1"], big=["arm", "mac-1"], nothing=["arm", "hosta"])
        self.beat("mac-1", age_min=7)
        want = ("mac-1", "needs mac: only there; sign-in not checked")
        self.assertEqual(self.needs("--needs", "mac"), want)
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        step = ["--project", "proj:a", "--step", "s1"]
        argv = ["project", "step", *step[:2], "--id", "s1", "--title", "T", "--tag", "allow/x"]
        self.ok(*argv, env={"FLEET_ROLE": "lead"})
        step += ["--folder", str(self.work / "on-the-mac")]
        self.assertEqual(self.needs("--needs", "mac", *step)[0], "mac-1")
        self.forget()
        self.beat("mac-1", age_min=40)
        files = (fl.projects_path(), fl.inbox_path())
        before = [path.read_bytes() for path in files]
        self.assertEqual(self.needs("--needs", "mac", *step)[0], "refused")
        self.assertEqual([path.read_bytes() for path in files], before)
        self.assertFalse((self.work / "on-the-mac").exists())
        sent = list(fl.read(self.box / "hosta.jsonl"))
        at = json.loads((fl.fleet_dir() / "hosts" / "mac-1.json").read_text())["at"]
        for need, seen, last in (
            ("mac", "mac-1 beat 40 min old", "mac-1 last seen " + at),
            (
                "big",
                "arm no beat; mac-1 beat 40 min old",
                "arm last seen never, mac-1 last seen " + at,
            ),
        ):
            with self.subTest(need=need):
                to, why = self.needs("--needs", need)
                want = "--needs {}: no host fits ({}) and this host does not have it: {}. "
                self.assertEqual(to, "refused")
                self.assertIn(want.format(need, seen, last), why)
        self.load_beat("arm", 0)
        self.signin("arm", "ask")
        to, why = self.needs("--needs", "big")
        self.assertEqual(to, "refused")
        self.assertIn("no host fits (arm sign-in needs renewal; mac-1 beat 40 min old) and", why)
        self.assertEqual((self.starts(), list(fl.read(self.box / "hosta.jsonl"))), ([], sent))
        self.assertFalse((self.root / "st" / "placed.json").exists())
        arm = fl.fleet_dir() / "hosts" / "arm.json"
        for at in ("junk\nfleet: host arm: ok", None, 7, {"a": 1}):
            arm.write_text(json.dumps({"id": "arm", "at": at}))
            why = self.needs("--needs", "big")[1]
            self.assertIn(" arm last seen never, mac-1 last seen 20", why)
        arm.write_text("[" * 200000)
        self.signin("hosta", "ask")
        why = "needs nothing: no host fits (arm no beat; here sign-in needs renewal), so here"
        self.assertEqual(self.needs("--needs", "nothing"), ("hosta", why))

    def test_dispatches_of_the_last_minutes_count_as_load(self) -> None:
        self.table(nothing=["arm", "box"])
        self.load_beat("arm", 14)
        self.load_beat("box", 0.5)
        got = [self.needs("--needs", "nothing")[0] for _ in range(16)]
        self.assertEqual((got[0], got.count("box"), got.count("arm")), ("box", 10, 6))
        state = self.root / "st" / "placed.json"
        state.write_text(json.dumps([["box", time.time() - 301]] * 16))
        self.assertEqual(self.needs("--needs", "nothing")[0], "box")
        self.assertEqual(len(json.loads(state.read_text())), 1)
        state.write_text("{")
        self.assertEqual(self.needs("--needs", "nothing")[0], "box")
        self.forget()
        self.needs("--host", "arm")
        self.needs("--resume", str(uuid.uuid4()))
        self.assertEqual([h for h, _ in json.loads(state.read_text())], ["arm", "hosta"])

    def test_two_dispatches_in_the_same_second_see_each_other(self) -> None:
        self.table(nothing=["arm", "box"])
        self.load_beat("arm", 0)
        self.load_beat("box", 0)
        argv = [sys.executable, FLEET, "dispatch", "--item", "i", "--text", "x"]
        argv += ["--settings", str(self.settings), "--needs", "nothing"]
        runs = [
            subprocess.Popen(
                argv + ["--folder", str(self.work / name), "--name", name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for name in ("a", "b", "c", "d")
        ]
        self.assertEqual([p.wait() for p in runs], [0] * 4)
        to = sorted(r["to"] for r in fl.read(self.box / "hosta.jsonl"))
        self.assertEqual(to, ["arm", "arm", "box", "box"])
        with fl.Locked(self.root / "st" / "placed.json"):
            run = subprocess.Popen(
                argv + ["--folder", str(self.work / "e"), "--name", "e"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            with self.assertRaises(subprocess.TimeoutExpired):
                run.wait(timeout=3)
        self.assertEqual(run.wait(), 0)

    def test_a_step_goes_to_the_host_that_has_its_folder(self) -> None:
        self.table()
        self.load_beat("arm", 0)
        self.load_beat("box", 8)
        used = ["--needs", "nothing", "--folder", str(self.work / "used")]
        self.assertEqual(self.needs(*used)[0], "arm")
        self.load_beat("arm", 90)
        want = ("arm", "needs nothing: its folder is there; sign-in not checked")
        self.assertEqual(self.needs(*used), want)
        self.load_beat("arm", 90, age_min=30)
        self.forget()
        to, why = self.needs(*used)
        self.assertEqual((to, why.split("; ")[-1]), ("box", "its folder is on arm"))
        sid = list(fl.read(self.box / "hosta.jsonl"))[-1]["id"]
        gone = {"id": sid, "host": "box", "state": "gone", "need": "dispatch refused: no profile"}
        fl.append(fl.fleet_dir() / "outbox" / "box.jsonl", gone)
        self.load_beat("arm", 90)
        self.assertEqual(self.needs(*used), want)
        here = ["--folder", str(self.work / "here")]
        self.assertEqual(self.needs(*here, "--needs", "files")[0], "hosta")
        (self.work / "here").mkdir(exist_ok=True)
        want = ("hosta", "needs nothing: its folder is here")
        self.assertEqual(self.needs(*here, "--needs", "nothing", load=900), want)
        want = ("arm", "needs big: only there; sign-in not checked; its folder is here")
        self.assertEqual(self.needs(*here, "--needs", "big"), want)
        self.table(two=["arm", "box"], box=["box"], files=["hosta"])
        want = ("arm", "needs two: its folder is there; sign-in not checked")
        self.assertEqual(self.needs(*here, "--needs", "two"), want)
        self.assertEqual(self.needs(*here, "--needs", "box")[0], "box")
        self.load_beat("arm", 0)
        self.assertEqual(self.needs(*here, "--needs", "two")[0], "box")
        want = ("hosta", "needs files: only here; its folder is on arm")
        self.assertEqual(self.needs(*used[2:], "--needs", "files"), want)

    def test_a_step_with_a_grant_does_not_leave(self) -> None:
        self.table()
        self.load_beat("arm", 0)
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        step = ["--project", "proj:a", "--step", "s1"]
        argv = ["project", "step", *step[:2], "--id", "s1", "--title", "T", "--tag", "allow/x"]
        self.ok(*argv, env={"FLEET_ROLE": "lead"})
        got = self.needs("--needs", "nothing", *step)
        self.assertEqual(got, ("hosta", "needs nothing: its step has an allow/ tag"))
        self.assertEqual(self.needs("--needs", "big", *step)[0], "arm")

    def test_the_step_keeps_the_reason_of_its_last_dispatch(self) -> None:
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        step = ["--project", "proj:a", "--step", "s1"]
        self.ok("project", "step", *step[:2], "--id", "s1", "--title", "T")
        self.table()
        self.load_beat("arm", 0)
        self.load_beat("box", 90)

        def kept() -> fl.Row:
            return dict(fl.fold(fl.read(fl.projects_path()))["proj:a"]["steps"][0])

        for extra, host in ((["--needs", "nothing"], "arm"), (["--host", "hosta"], "hosta")):
            to, why = self.needs(*extra, *step)
            self.assertEqual((to, kept()["host"], kept()["why"]), (host, host, why))
        out = self.root / "page.html"
        self.ok("page", "--out", str(out))
        self.assertIn("<td>hosta</td><td>--host</td>", out.read_text())
        self.ok("project", "step", *step[:2], "--id", "s1", "--session", str(uuid.uuid4()))
        self.assertNotIn("why", kept())

    def test_the_reason_gives_way_when_a_project_line_is_full(self) -> None:
        cli = load_script("fleet_cli", "fleet")
        steps = [{"id": "s{}".format(n), "state": "done", "title": "t"} for n in range(18)]
        for step in steps:
            step.update(session="u" * 36, folder="f" * 40, need="n" * 30, host="h", why="w" * 20)
        rec = cli.fit({"id": "proj:a", "steps": [dict(s) for s in steps]})
        self.assertEqual([rec["steps"][0].get(k) for k in ("need", "why")], [None, "w" * 20])
        for step in steps:
            step["why"] = "w" * 90
        rec = cli.fit({"id": "proj:a", "steps": [dict(s) for s in steps]})
        self.assertEqual([rec["steps"][0].get(k) for k in ("why", "folder")], [None, "f" * 40])
        steps = [{"id": "s{}".format(n), "state": "busy", "why": "w" * 90} for n in range(18)]
        steps[0].update(need="n" * 900, rec="r" * 900, answer="a" * 900)
        rec = cli.fit({"id": "proj:a", "steps": steps}, "s1", ["why"])
        self.assertEqual([len(rec["steps"][0][k]) for k in ("need", "rec", "answer")], [900] * 3)
        self.assertEqual([s.get("why") for s in rec["steps"][:3]], [None, "w" * 90, None])

    def test_a_worker_that_could_leave_gets_a_results_folder_here_too(self) -> None:
        self.table()
        for need, want in (("nothing", True), ("files", False)):
            self.assertEqual(self.needs("--needs", need)[0], "hosta")
            env = [a for a in self.starts()[-1] if a.startswith("FLEET_RESULTS=")]
            self.assertEqual(bool(env), want)
            if want:
                self.assertTrue(Path(env[0].split("=", 1)[1]).is_dir())

    def test_a_resume_keeps_the_results_folder(self) -> None:
        self.table(nothing=["arm", "hosta"])
        work = ["--folder", str(self.work / "t")]
        self.assertEqual(self.needs("--needs", "nothing", *work)[0], "hosta")
        start = self.starts()[-1]
        sid = start[start.index("--session-id") + 1]
        self.assertEqual(self.needs("--resume", sid, *work), ("hosta", "--resume"))
        want = "FLEET_RESULTS=" + str(fl.fleet_dir() / "results" / sid)
        self.assertIn(want, self.starts()[-1])
        self.assertEqual(self.needs("--resume", str(uuid.uuid4()), *work)[0], "hosta")
        self.assertNotIn("FLEET_RESULTS", " ".join(self.starts()[-1]))

    def test_needs_refusals_start_nothing(self) -> None:
        here = ["--needs", "nothing"]
        self.assertIn("no needs.json", self.needs(*here)[1])
        self.table()
        self.load_beat("arm", 0)
        fl.append(
            fl.fleet_dir() / "outbox" / "arm.jsonl",
            {"id": "r", "host": "arm", "state": "done", "link": "tmux:taken:1"},
        )
        for extra, err in (
            ([], "--needs nothing|big|files (or --host)"),
            (["--needs", "gpu"], "--needs nothing|big|files (or --host)"),
            (here + ["--folder", str(self.root / "x")], "is not under"),
            (here + ["--name", "taken"], "name taken is in use on arm"),
        ):
            with self.subTest(extra=extra):
                to, why = self.needs(*extra)
                self.assertEqual(to, "refused")
                self.assertIn(err, why)
        argv = ["dispatch", "--item", "i", "--text", "x", "--folder", str(self.work / "x")]
        done = self.fleet(*argv, "--settings", str(self.settings), "--needs", "nothing")
        self.assertIn("--needs nothing needs --name", done.stderr)
        for text in ("{", "[]", '{"big": "arm"}', '{"big": []}', '{"big": [1]}'):
            with self.subTest(text=text):
                (self.settings.parent / "needs.json").write_text(text)
                self.assertIn("--host works without it", self.needs(*here)[1])
        self.assertEqual(self.starts(), [])
        self.assertFalse(self.box.exists() or (self.root / "st" / "placed.json").exists())
        self.assertEqual(self.needs("--host", "arm"), ("arm", "--host"))
        fl.append(
            fl.fleet_dir() / "outbox" / "arm.jsonl",
            {"id": "r", "host": "arm", "state": "gone", "link": "tmux:taken:1"},
        )
        self.table()
        self.assertEqual(self.needs("--needs", "big", "--name", "taken")[0], "arm")

    def test_resume_and_a_project_lead_stay_here_without_a_need(self) -> None:
        self.table()
        sid = str(uuid.uuid4())
        self.assertEqual(self.needs("--resume", sid), ("hosta", "--resume"))
        self.assertEqual(self.needs("--role", "plead"), ("hosta", "--role plead"))
        fl.append(fl.fleet_dir() / "outbox" / "arm.jsonl", {"id": sid, "host": "arm"})
        self.ok("project", "set", "--id", "proj:a", "--title", "A")
        step = {"id": "s1", "title": "T", "session": sid, "folder": "~/fleet-work/t"}
        fl.append(fl.projects_path(), {"id": "proj:a", "steps": [step]})
        folder = ["--folder", str(self.work / "t"), "--project", "proj:a", "--step", "s1"]
        to, why = self.needs("--resume", sid, *folder)
        self.assertEqual(to, "refused")
        self.assertIn("ran on arm: start a new worker there with --host arm", why)
        self.load_beat("arm", 0)
        self.assertIn("runs new workers only", self.needs("--resume", sid, "--host", "arm")[1])

    def test_runner_heartbeat_counts_fresh_subagents(self) -> None:
        live, gone, codex = (str(uuid.uuid4()) for _ in range(3))
        out = fl.fleet_dir() / "outbox" / "mac-1.jsonl"
        out.parent.mkdir(parents=True)
        fl.append(out, {"v": 1, "id": live, "agent": "claude", "state": "busy"})
        fl.append(out, {"v": 1, "id": gone, "agent": "claude", "state": "gone"})
        fl.append(out, {"v": 1, "id": codex, "agent": "codex", "state": "busy"})
        old = time.time() - 600
        for sid in (live, gone, codex):
            sub = self.home / ".claude" / "projects" / "-p" / sid / "subagents"
            files = ["agent-a.jsonl", "agent-old.jsonl", "agent-a.meta.json"]
            files += ["workflows/wf_1/agent-b.jsonl", "workflows/wf_1/journal.jsonl"]
            for name in files:
                fl.write_file(sub / name, b"{}\n")
            os.utime(str(sub / "agent-old.jsonl"), (old, old))
            fl.write_file(sub.parent.with_suffix(".jsonl"), b"{}\n")
        cli = load_script("fleet_cli", "fleet")
        os.environ["FLEET_HOST"] = "mac-1"
        with mock.patch.object(Path, "glob", autospec=True, side_effect=Path.glob) as glob:
            self.assertEqual(cli.main(["run-dispatches", "--settings", str(self.settings)]), 0)
        walks = [c[0][1] for c in glob.call_args_list if c[0][0].name == "projects"]
        self.assertEqual(walks, list(cli.SESSION_GLOBS))
        beat = json.loads((fl.fleet_dir() / "hosts" / "mac-1.json").read_text())
        self.assertEqual(beat["subagents"], {"total": 2, "by_session": {live: 2}})
        self.assertGreaterEqual(beat["load"], 0)
        self.assertEqual(beat["cores"], os.cpu_count())
        self.assertEqual(beat["sessions"]["fresh"], {s: [1, 1, 1] for s in (live, gone, codex)})
        self.assertEqual(len(beat["sessions"]["buckets"]["series"]), 288)

    def test_runner_sessions_bucket_every_transcript_once_per_5_minutes(self) -> None:
        cli = load_script("fleet_cli", "fleet")
        proj = self.home / ".claude" / "projects" / "-p"
        sid, idle = str(uuid.uuid4()), str(uuid.uuid4())
        wf = proj / sid / "subagents" / "workflows" / "wf_1"
        files = [proj / (sid + ".jsonl"), proj / sid / "subagents" / "agent-a.jsonl"]
        files += [wf / "agent-b.jsonl", wf / "agent-c.jsonl", wf / "journal.jsonl"]
        files += [proj / sid / "subagents" / "agent-a.meta.json", proj / (idle + ".jsonl")]
        base = 1800000000 // 300 * 300
        for path in files:
            fl.write_file(path, b"{}\n")
            os.utime(str(path), (base + 5, base + 5))
        os.utime(str(files[-1]), (base - 3000, base - 3000))
        first = cli.sessions(base + 10)
        self.assertEqual(first["fresh"], {sid: [1, 1, 2]})
        self.assertEqual(first["buckets"]["start"], base - 288 * 300)
        self.assertEqual(first["buckets"]["series"], [None] * 288)
        os.utime(str(wf / "agent-c.jsonl"), (base + 200, base + 200))
        cli.sessions(base + 250)
        later = cli.sessions(base + 310)
        self.assertEqual(later["fresh"], {sid: [0, 0, 1]})
        self.assertEqual(later["buckets"]["series"][-1], [1, 1, 2])
        self.assertEqual(later["buckets"]["series"][-2], None)
        fl.write_file(self.root / "st" / "sessions.json", b"[1]")
        day = cli.sessions(base + 310 + 24 * 3600)
        self.assertEqual(day["buckets"]["series"], [None] * 288)
        state = json.loads((self.root / "st" / "sessions.json").read_text())
        self.assertEqual(list(state["counts"]), [str(base + 24 * 3600 + 300)])

    def test_runner_heartbeat_and_tmux_timeout(self) -> None:
        self.assertEqual(self.runner().returncode, 0)
        beat = json.loads((fl.fleet_dir() / "hosts" / "mac-1.json").read_text())
        self.assertEqual((beat["id"], beat["os"]), ("mac-1", sys.platform))
        age = datetime.now(timezone.utc) - datetime.strptime(
            beat["at"], "%Y-%m-%dT%H:%M:%SZ"
        ).replace(tzinfo=timezone.utc)
        self.assertLess(age.total_seconds(), 60)
        row = self.put()
        cli = load_script("fleet_cli", "fleet")
        os.environ.update(FLEET_HOST="mac-1", STUB_HANG="new-session")
        started = time.monotonic()
        with mock.patch.object(cli, "TMUX_TIMEOUT", 0.5):
            self.assertEqual(cli.main(["run-dispatches", "--settings", str(self.settings)]), 0)
        self.assertLess(time.monotonic() - started, 10)
        got = self.mac_rows()[row["id"]]
        self.assertEqual(got["state"], "gone")
        self.assertIn("timed out", got["need"])
        self.assertEqual(self.taken(), [row["id"]])


class FakeAdapter:
    def __init__(self, ofs: Any) -> None:
        self.ofs = ofs
        self.tasks: Dict[str, Obj] = {}
        self.projects: Dict[str, Obj] = {}
        self.errors: List[str] = []

    def find(self, kind: str, key: str) -> Optional[Obj]:
        pool = self.projects if kind == "project" else self.tasks
        same = [o for o in pool.values() if self.ofs.note_key(o.note) == key]
        return next((o for o in same if not o.completed), same[0] if same else None)

    def list_tasks(self) -> List[Any]:
        keyed = {self.ofs.note_key(p.note): p for p in self.projects.values()}
        keyed.pop("", None)
        out = []
        for o in list(self.projects.values()) + list(self.tasks.values()):
            if o.kind == "project" and not self.ofs.note_key(o.note):
                continue
            owner = keyed.get(o.project) if o.kind == "task" else None
            out.append(
                self.ofs.OFTask(
                    id=o.id,
                    name=o.name,
                    note=o.note,
                    completed=o.completed,
                    done_at=o.done_at,
                    flagged=o.flagged,
                    tags=[t.split("/")[-1] for t in o.tags],
                    project=owner.name if owner else o.project,
                    project_key=o.project if owner else "",
                    kind=o.kind,
                )
            )
        return out

    def agents(self) -> None:
        if not any(p.name == self.ofs.PROJECT for p in self.projects.values()):
            self.projects["p0"] = Obj("p0", self.ofs.PROJECT, kind="project", project="Fleet")

    def upsert(self, specs: List[Any]) -> List[str]:
        failed = len(self.errors)
        for s in specs:
            o = self.find(s.kind, s.key)
            if s.kind == "project":
                if o is None:
                    o = Obj("p{}".format(len(self.projects) + 1), s.name, kind="project")
                    self.projects[o.id] = o
                o.project, o.status = s.folder, s.status
            else:
                if o is not None and o.completed and s.status == "active":
                    o.status, o.done_at, o.note = "active", "", s.note
                if o is None:
                    if s.project == self.ofs.PROJECT:
                        self.agents()
                    elif s.project and self.find("project", s.project) is None:
                        self.errors.append(s.key)
                        continue
                    o = Obj("t{}".format(len(self.tasks) + 1), s.name, project=s.project)
                    self.tasks[o.id] = o
            cut = re.search(r"^[ \t]*answer:", o.note, re.M)
            at = cut.start() if cut else 0
            kept = o.note[at:] if at else ""
            o.note = s.note + "\n" + kept if kept else s.note
            o.name, o.flagged, o.tags = s.name, s.flagged, list(s.tags)
            o.due = o.due if s.due is None else s.due
            o.defer = o.defer if s.defer is None else s.defer
            if s.kind == "task" and s.status in ("done", "dropped") and not o.completed:
                o.status, o.done_at = s.status, fl.now()
        return self.errors[failed:]

    def complete(self, of_id: str) -> None:
        self.tick(self.tasks[of_id], fl.now())

    def tick(self, task: Obj, at: str, status: str = "done") -> None:
        task.status, task.done_at = status, at


class OfSyncTest(FleetCase):
    def setUp(self) -> None:
        super().setUp()
        self.ofs = load_of_sync()
        self.of = FakeAdapter(self.ofs)
        self.state = self.root / "state" / "of-sync.json"

    def sync(self) -> List[fl.Row]:
        self.ofs.sync(self.of, self.state)
        return list(fl.read(fl.fleet_dir() / "inbox" / "mac.jsonl"))

    def task(self, key: str) -> Obj:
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
        self.assertEqual(
            [(p.name, p.project) for p in self.of.projects.values()], [("Agents", "Fleet")]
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
        self.of.tasks["u1"] = Obj("u1", "Write the report", note="by Friday", tags=["agent"])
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

    def test_failed_reopen_keeps_the_baseline(self) -> None:
        out = fl.outbox_path()
        fl.append(out, {"id": "a", "state": "busy", "need": "", "at": "2026-01-01T00:00:00Z"})
        self.sync()
        self.of.tick(self.task("a"), "2026-01-01T00:00:05Z", "dropped")
        first = self.sync()
        fl.append(out, {"id": "a", "state": "busy", "need": "", "at": "2999-01-01T00:00:00Z"})
        with mock.patch.object(self.of, "upsert", return_value=["a"]):
            self.assertEqual(self.sync(), first)
        self.assertEqual(self.sync(), first)
        self.assertEqual(self.task("a").status, "active")

    def test_raised_reopen_keeps_the_baseline(self) -> None:
        out = fl.outbox_path()
        fl.append(out, {"id": "a", "state": "busy", "need": "", "at": "2026-01-01T00:00:00Z"})
        self.sync()
        self.of.tick(self.task("a"), "2026-01-01T00:00:05Z")
        first = self.sync()
        fl.append(out, {"id": "a", "state": "busy", "need": "", "at": "2999-01-01T00:00:00Z"})
        late = RuntimeError("osascript upsert timed out after 30 s")
        with mock.patch.object(self.of, "upsert", side_effect=late):
            with self.assertRaises(RuntimeError):
                self.sync()
        self.assertEqual(self.sync(), first)
        self.assertFalse(self.task("a").completed)

    def test_tasks_closed_with_their_project_send_only_the_project_tick(self) -> None:
        for pid in ("proj:a", "proj:b"):
            self.cli("project", "set", "--id", pid, "--title", pid)
            self.cli("project", "step", "--project", pid, "--id", "s1", "--title", "S1")
        fl.append(fl.outbox_path(), {"id": "w1", "state": "busy", "project": "proj:a"})
        self.sync()
        self.cli("project", "set", "--id", "proj:b", "--status", "dropped")
        self.sync()
        proj = self.of.find("project", "proj:a")
        assert proj is not None
        # OmniFocus may stamp the open tasks when their project closes.
        for obj in [proj] + list(self.of.tasks.values()):
            if not obj.completed:
                self.of.tick(obj, "2026-12-09T00:00:00Z")
        sent = self.sync()
        self.assertEqual([(i["kind"], i["row"]) for i in sent], [("complete", "proj:a")])
        self.assertEqual(self.sync(), sent)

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

    def test_the_first_state_format_with_a_closed_list_loads(self) -> None:
        fl.append(fl.outbox_path(), {"id": "a", "state": "ask", "need": ""})
        self.sync()
        self.of.tick(self.task("a"), "2026-01-01T00:00:03Z")
        old = {"answers": {}, "closed": ["a", "gone"], "sent": ["of:t1"]}
        self.state.write_text(json.dumps(old))
        self.assertEqual(self.sync(), [])
        self.assertEqual(list(json.loads(self.state.read_text())["closed"]), ["a"])

    def test_step_note_says_which_host_and_why(self) -> None:
        step = {"host": "arm", "why": "needs nothing:\nanswer: 0.25 a core", "rec": "yes"}
        want = ["host: arm (needs nothing: answer: 0.25 a core)", "rec: yes"]
        self.assertEqual(self.ofs.step_lines(step), want)
        self.assertEqual(self.ofs.step_lines({"host": "arm", "why": ""}), [])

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

    def cli(self, *argv: str, at: Optional[str] = None) -> None:
        cli = load_script("fleet_cli", "fleet")
        with mock.patch.object(fl, "now", return_value=at or fl.now()):
            self.assertEqual(cli.main(list(argv)), 0)

    def step(self, sid: str, *argv: str, at: Optional[str] = None) -> None:
        self.cli("project", "step", "--project", "proj:a", "--id", sid, *argv, at=at)

    def test_projects_steps_and_bound_rows_land_in_their_project(self) -> None:
        self.cli(
            *["project", "set", "--id", "proj:a", "--title", "Ship X", "--folder", "Fleet/Reviews"]
            + ["--tag", "person/alice", "--tag", "kind/review", "--flagged", "--status", "hold"]
            + ["--due", "2026-12-10", "--defer", "2026-12-01", "--note", "two of three"]
        )
        self.step("s1", "--title", "Review", "--tag", "person/bob", "--due", "2026-12-11")
        self.step("s1", "--state", "busy", "--need", "reading")
        self.step("s2", "--title", "Post reply", "--state", "ask", "--need", "ok to post?")
        self.step("s3", "--title", "Old", "--state", "done")
        out = fl.outbox_path()
        fl.append(out, {"id": "w1", "state": "busy", "agent": "claude", "need": "build"})
        fl.append(out, {"id": "w1", "state": "busy", "agent": "claude", "project": "proj:a"})
        fl.append(out, {"id": "w2", "state": "ask", "folder": "/w/beta", "project": ""})
        fl.append(out, {"id": "w3", "state": "busy", "folder": "/w/c", "project": "proj:zz"})
        self.assertEqual(self.sync(), [])

        proj = self.of.find("project", "proj:a")
        assert proj is not None
        self.assertEqual(
            (proj.name, proj.project, proj.status, proj.tags, proj.flagged, proj.due, proj.defer),
            (
                "Ship X",
                "Fleet/Reviews",
                "hold",
                ["person/alice", "kind/review", "phase/build", "owner/lead"],
                True,
                "2026-12-10",
                "2026-12-01",
            ),
        )
        self.assertEqual(proj.note, "fleet:proj:a\nLead: lead · Crew: 1 (w1)\ntwo of three")
        s1, s2 = self.task("proj:a#s1"), self.task("proj:a#s2")
        self.assertEqual(
            (s1.name, s1.project, s1.tags, s1.flagged, s1.due, s1.note),
            (
                "Review",
                "proj:a",
                ["person/bob", "kind/work", "fleet-busy"],
                False,
                "2026-12-11",
                "fleet:proj:a#s1\nreading",
            ),
        )
        self.assertEqual(
            (s2.tags, s2.flagged, s2.status), (["kind/work", "fleet-ask"], True, "active")
        )
        self.assertIsNone(self.of.find("task", "proj:a#s3"))
        where = {k: (self.task(k).name, self.task(k).project) for k in ("w1", "w2", "w3")}
        self.assertEqual(
            where,
            {
                "w1": ("[busy] claude", "proj:a"),
                "w2": ("[ask] beta", "Agents"),
                "w3": ("[busy] c", "Agents"),
            },
        )

        self.step("s1", "--state", "done")
        self.step("s2", "--state", "dropped")
        self.cli("project", "set", "--id", "proj:a", "--status", "done")
        for _ in range(2):
            self.assertEqual(self.sync(), [])
        self.assertEqual((s1.status, s2.status, proj.status), ("done", "dropped", "done"))
        self.assertEqual(json.loads(self.state.read_text())["closed"]["proj:a#s1"], "")

    def test_done_projects_and_steps_get_a_check_mark_once(self) -> None:
        self.cli("project", "set", "--id", "proj:a", "--title", "Ship X")
        for sid, title in (("s1", "Review"), ("s2", "Post"), ("s3", "Ticked")):
            self.step(sid, "--title", title, "--state", "busy")
        self.sync()
        proj, s1, s2, s3 = (self.of.find("project", "proj:a"),) + tuple(
            self.task("proj:a#" + s) for s in ("s1", "s2", "s3")
        )
        assert proj is not None
        self.step("s1", "--state", "done")
        self.step("s2", "--state", "dropped")
        self.of.tick(s3, "2026-01-01T00:00:01Z")
        self.sync()
        self.of.tick(proj, "2026-01-01T00:00:02Z")
        first = self.sync()
        self.assertEqual(
            sorted((i["kind"], i["row"]) for i in first),
            [("complete", "proj:a"), ("complete", "proj:a#s3")],
        )
        self.assertEqual((s1.name, s1.status), ("\u2705 Review", "done"))
        self.assertEqual((s2.name, s2.status), ("Post", "dropped"))
        self.assertEqual((proj.name, s3.name), ("Ship X", "Ticked"))

        self.step("s3", "--state", "done")
        self.cli("project", "set", "--id", "proj:a", "--status", "done")
        with mock.patch.object(self.of, "upsert", wraps=self.of.upsert) as up:
            self.assertEqual(self.sync(), first)
            self.assertEqual(sorted(s.key for s in up.call_args[0][0]), ["proj:a", "proj:a#s3"])
            self.assertEqual(self.sync(), first)
            self.assertEqual(up.call_count, 1)
        self.assertEqual((proj.name, proj.status), ("\u2705 Ship X", "done"))
        self.assertEqual(
            (s3.name, s3.status, s3.done_at), ("\u2705 Ticked", "done", "2026-01-01T00:00:01Z")
        )

        self.cli(
            "project", "set", "--id", "proj:a", "--status", "active", at="2999-01-01T00:00:00Z"
        )
        self.step("s1", "--state", "todo", at="2999-01-01T00:00:00Z")
        self.assertEqual(self.sync(), first)
        self.assertEqual((proj.name, proj.status), ("Ship X", "active"))
        self.assertEqual((s1.name, s1.status), ("Review", "active"))

    def test_read_back_of_steps_projects_and_user_tasks(self) -> None:
        self.cli("project", "set", "--id", "proj:a", "--title", "A")
        self.cli("project", "set", "--id", "proj:b", "--title", "B")
        self.step("s1", "--title", "One", "--state", "busy")
        self.step("s2", "--title", "Two")
        self.sync()
        pb = self.of.find("project", "proj:b")
        assert pb is not None
        self.of.tick(self.task("proj:a#s1"), "2026-01-01T00:00:01Z")
        self.of.tick(pb, "2026-01-01T00:00:02Z", "dropped")
        self.task("proj:a#s2").note += "\nanswer: plan B"
        self.of.tasks["u1"] = Obj("u1", "Also docs", note="see wiki", project="proj:a")
        self.of.tasks["u2"] = Obj("u2", "Tagged", project="proj:a", tags=["agent"])
        self.of.tasks["u3"] = Obj("u3", "Done", project="proj:a", status="done")
        first = self.sync()
        self.assertEqual(
            sorted((i["id"], i["kind"], i["row"], i["folder"], i["text"]) for i in first),
            [
                ("answer:proj:a#s2:1", "answer", "proj:a#s2", "", "plan B"),
                ("of:p1:2026-01-01T00:00:02Z", "complete", "proj:b", "", "B"),
                ("of:t1:2026-01-01T00:00:01Z", "complete", "proj:a#s1", "", "One"),
                ("of:u1", "task", "proj:a", "", "Also docs\nsee wiki"),
                ("of:u2", "task", "proj:a", "", "Tagged"),
            ],
        )
        self.assertEqual(self.task("proj:a#s2").note, "fleet:proj:a#s2\nanswer: plan B")
        self.assertEqual(self.sync(), first)

        self.cli(
            "project", "set", "--id", "proj:b", "--note", "progress", at="2999-01-01T00:00:00Z"
        )
        self.step("s1", "--need", "still going", at="2999-01-01T00:00:00Z")
        self.assertEqual(self.sync(), first)
        self.assertEqual((pb.status, self.task("proj:a#s1").status), ("dropped", "done"))

        self.cli("project", "set", "--id", "proj:b", "--status", "hold", at="2999-01-01T00:00:01Z")
        self.step("s1", "--state", "todo", at="2999-01-01T00:00:01Z")
        self.assertEqual(self.sync(), first)
        self.assertEqual((pb.status, self.task("proj:a#s1").status), ("hold", "active"))
        self.assertEqual(len(self.of.tasks), 5)

    def test_phase_owner_kind_tags_and_link_lines(self) -> None:
        self.cli(
            *["project", "set", "--id", "proj:a", "--title", "A", "--note", "half"]
            + ["--tag", "person/alice", "--tag", "phase/old", "--tag", "owner/x"]
        )
        self.cli("project", "link", "--project", "proj:a", "--url", "https://r/1", "--kind", "cr")
        link = ["project", "link", "--project", "proj:a", "--url", "https://p/2"]
        self.cli(*link, "--kind", "pipeline", "--state", "Prod")
        self.step("s1", "--title", "Fix", "--kind", "feedback", "--tag", "kind/feedback")
        self.sync()
        proj = self.of.find("project", "proj:a")
        assert proj is not None
        self.assertEqual(proj.tags, ["person/alice", "phase/build", "owner/lead"])
        want = "fleet:proj:a\nLead: lead · Crew: 0\nhalf\ncr https://r/1\npipeline Prod https://p/2"
        self.assertEqual(proj.note, want)
        self.assertEqual(self.task("proj:a#s1").tags, ["kind/feedback", "fleet-todo"])
        self.cli("project", "set", "--id", "proj:a", "--phase", "review", "--owner", "plead:ana")
        proj.note += "\nanswer: ship it"
        self.assertEqual([(i["kind"], i["text"]) for i in self.sync()], [("answer", "ship it")])
        self.assertEqual(proj.tags, ["person/alice", "phase/review", "owner/ana"])
        self.assertTrue(proj.note.endswith("pipeline Prod https://p/2\nanswer: ship it"))

    def test_step_note_carries_rec_and_waiting_on_above_the_answer(self) -> None:
        self.cli("project", "set", "--id", "proj:a", "--title", "A")
        self.step(
            *["s1", "--title", "Merge?", "--need", "ok to merge?", "--rec", "answer: yes\nnow"]
            + ["--waiting-on", "user"]
        )
        self.assertEqual(self.sync(), [])
        task = self.task("proj:a#s1")
        want = "fleet:proj:a#s1\nok to merge?\nrec: answer: yes now\nwaiting on: user"
        self.assertEqual(task.note, want)
        task.note += "\nanswer: merge it"
        self.assertEqual([(i["kind"], i["text"]) for i in self.sync()], [("answer", "merge it")])
        self.step("s1", "--waiting-on", "lead")
        self.sync()
        self.assertEqual(task.note, want.replace("user", "lead") + "\nanswer: merge it")

    def test_ask_note_carries_proof_and_rows_use_crew_names(self) -> None:
        self.cli("project", "set", "--id", "proj:a", "--title", "A", "--owner", "plead:ana")
        self.cli(
            "ask", "--project", "proj:a", "--step", "q1", "--question", "Go?", "--rec", "y", *PROOF
        )
        link = {"state": "busy", "project": "proj:a", "agent": "claude", "link": "tmux:thyme:1"}
        fl.append(fl.outbox_path(), dict(link, id="w1"))
        self.assertEqual(self.sync(), [])
        proj, task = self.of.find("project", "proj:a"), self.task("proj:a#q1")
        assert proj is not None
        self.assertEqual(proj.note, "fleet:proj:a\nLead: ana · Crew: 1 (thyme)")
        self.assertEqual(self.task("w1").name, "[busy] thyme")
        want = "fleet:proj:a#q1\nGo?\nrec: y\nevidence: a.py:1\nchecked: read a.py:1, it drops X"
        self.assertEqual(task.note, want + "\nwaiting on: user")
        task.note += "\nanswer: plan B"
        self.assertEqual([(i["kind"], i["text"]) for i in self.sync()], [("answer", "plan B")])
        self.assertTrue(task.note.endswith("waiting on: user\nanswer: plan B"))

    def test_osascript_adapter_batches_and_logs_item_errors(self) -> None:
        replies = [
            json.dumps({"tasks": [{"id": "x", "name": "n", "kind": "project"}], "errors": ["e1"]}),
            json.dumps({"errors": ["proj:a#s1: no OmniFocus project"], "failed": ["proj:a#s1"]}),
        ]
        done = [subprocess.CompletedProcess([], 0, stdout=r, stderr="") for r in replies]
        err = io.StringIO()
        osa = self.ofs.OsaAdapter()
        spec = self.ofs.Spec("proj:a#s1", "One", "fleet:proj:a#s1", project="proj:a", due="")
        with mock.patch.object(
            self.ofs.subprocess, "run", side_effect=done
        ) as run, contextlib.redirect_stderr(err):
            tasks = osa.list_tasks()
            self.assertEqual(osa.upsert([spec]), ["proj:a#s1"])
        self.assertEqual([(t.id, t.kind) for t in tasks], [("x", "project")])
        script = run.call_args[0][0][-1]
        req = json.loads(script.rsplit("})(", 1)[1].rsplit(")", 1)[0])
        self.assertEqual((req["op"], req["agents"], req["fleet"]), ("upsert", "Agents", "Fleet"))
        self.assertEqual(
            req["specs"],
            [
                {
                    "key": "proj:a#s1",
                    "name": "One",
                    "note": "fleet:proj:a#s1",
                    "kind": "task",
                    "tags": [],
                    "flagged": False,
                    "status": "active",
                    "project": "proj:a",
                    "folder": "",
                    "due": "",
                }
            ],
        )
        self.assertEqual(
            [line.split(" ", 1)[1] for line in err.getvalue().splitlines()],
            ["of-sync: e1", "of-sync: proj:a#s1: no OmniFocus project"],
        )


OMNI_STUB = r"""
let seq = 0;
const all = { folder: [], project: [], task: [], tag: [] };
const named = (list, n) => list.find((x) => x.name === n) || null;
class Obj {
  constructor(name, kind) {
    this.id = { primaryKey: kind[0] + ++seq };
    Object.assign(this, { name, note: "", flagged: false, tags: [], dueDate: null });
    this.deferDate = null;
    all[kind].push(this);
  }
  addTags(list) { this.tags = this.tags.concat(list); }
  removeTags(list) { this.tags = this.tags.filter((t) => !list.includes(t)); }
}
class Folder extends Obj {
  constructor(n, parent) { super(n, "folder"); this.parent = parent || null; }
  folderNamed(n) { return named(all.folder.filter((f) => f.parent === this), n); }
  projectNamed(n) { return named(all.project.filter((p) => p.parentFolder === this), n); }
}
class Tag extends Obj {
  constructor(n, parent) { super(n, "tag"); this.parent = parent || null; }
  tagNamed(n) { return named(all.tag.filter((t) => t.parent === this), n); }
}
class Task extends Obj {
  constructor(n, where) {
    super(n, "task");
    this.containingProject = where instanceof Project ? where : null;
    Object.assign(this, { project: null, completed: false, completionDate: null });
    this.dropDate = null;
  }
  markComplete() { this.completed = true; this.completionDate = new Date(0); }
  markIncomplete() { this.completed = false; this.completionDate = null; }
  drop(everyRepeat) { this.dropDate = new Date(0); }
  set active(on) { if (on) { this.dropDate = null; } }
  static byIdentifier(id) { return all.task.find((t) => t.id.primaryKey === id) || null; }
}
class Project extends Obj {
  constructor(n, folder) {
    super(n, "project");
    Object.assign(this, { parentFolder: folder || null, status: "active", completionDate: null });
    const root = new Task(n, this);
    root.project = this;
    Object.defineProperty(root, "note", { get: () => this.note, set: (v) => {} });
  }
}
Project.Status = { Active: "active", OnHold: "hold", Done: "done", Dropped: "dropped" };
const inbox = { ending: "inbox" };
const library = { ending: "top" };
const folderNamed = (n) => named(all.folder.filter((f) => !f.parent), n);
const tagNamed = (n) => named(all.tag.filter((t) => !t.parent), n);
const projectNamed = (n) => named(all.project.filter((p) => !p.parentFolder), n);
function moveSections(list, where) {
  list.forEach((p) => { p.parentFolder = where === library.ending ? null : where; });
}
Object.defineProperty(globalThis, "flattenedProjects", { get: () => all.project.slice() });
Object.defineProperty(globalThis, "flattenedTasks", { get: () => all.task.slice() });
const path = (o) => (o && o.parent ? path(o.parent) + "/" : "") + (o ? o.name : "");
function world() {
  return {
    folders: all.folder.map(path).sort(),
    projects: all.project.map((p) => [p.name, path(p.parentFolder), p.status, p.flagged,
      p.tags.map(path), p.dueDate && p.dueDate.getDate(), p.deferDate, p.note]),
    tasks: all.task.filter((t) => !t.project).map((t) => [t.name,
      t.containingProject ? t.containingProject.name : "", t.tags.map(path), t.flagged,
      t.completed, !!t.dropDate, t.note]),
  };
}
new Project("Agents");
const out = [];
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class OmniScriptTest(FleetCase):
    def run_js(self, *reqs: Any) -> List[Any]:
        ofs = load_of_sync()
        # A str request is raw JS run in between, as a user edit in OmniFocus.
        calls = "".join(
            (
                r + "\n"
                if isinstance(r, str)
                else "out.push({});\n".format(ofs.OMNI_JS.replace("__REQ__", json.dumps(r)))
            )
            for r in reqs
        )
        script = OMNI_STUB + calls + "out.push(JSON.stringify(world()));\n"
        script += "console.log(JSON.stringify(out));\n"
        done = subprocess.run(["node", "-"], input=script, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return [json.loads(r) if r else r for r in json.loads(done.stdout)]

    def test_upsert_builds_folders_projects_tags_and_reports_bad_items(self) -> None:
        proj: Dict[str, Any] = {
            "key": "proj:a",
            "kind": "project",
            "name": "Ship",
            "note": "fleet:proj:a\nhalf",
        }
        proj.update(tags=["person/alice"], flagged=True, status="hold", folder="Fleet/Reviews")
        proj.update(due="2026-12-10", defer="")
        step: Dict[str, Any] = {
            "key": "proj:a#s1",
            "name": "Review",
            "note": "fleet:proj:a#s1",
            "flagged": False,
        }
        step.update(tags=["person/bob", "fleet-busy"], status="active", project="proj:a")
        row: Dict[str, Any] = {
            "key": "w1",
            "name": "[ask] beta",
            "note": "fleet:w1",
            "tags": ["fleet-ask"],
        }
        row.update(flagged=True, status="active", project="Agents")
        item: Dict[str, Any] = {
            "key": "slack:C:1",
            "name": "triage",
            "note": "fleet:slack:C:1",
            "tags": [],
        }
        item.update(flagged=False, status="active", project="")
        bad = dict(step, key="proj:zz#s1", project="proj:zz")
        gone = dict(step, key="proj:a#s2", name="Old", note="fleet:proj:a#s2", status="dropped")
        gone["tags"] = ["fleet-dropped"]
        specs = [proj, bad, step, row, item, gone]
        up = {"op": "upsert", "agents": "Agents", "fleet": "Fleet", "specs": specs}
        later = dict(up, specs=[dict(proj, status="done"), dict(step, status="done")])
        first, again, listed, done, world = self.run_js(
            up, up, {"op": "list", "newTag": "agent"}, later
        )
        self.assertEqual(
            first,
            {
                "errors": ["proj:zz#s1: Error: no OmniFocus project for proj:zz"],
                "failed": ["proj:zz#s1"],
            },
        )
        self.assertEqual(again, first)
        self.assertEqual(done, {"errors": [], "failed": []})
        self.assertEqual(world["folders"], ["Fleet", "Fleet/Reviews"])
        self.assertEqual(
            world["projects"],
            [
                ["Agents", "Fleet", "active", False, [], None, None, ""],
                ["Ship", "Fleet/Reviews", "done", True, ["person/alice"], 10, None, proj["note"]],
            ],
        )
        self.assertEqual(
            world["tasks"],
            [
                ["Review", "Ship", ["person/bob", "fleet-busy"], False, True, False, step["note"]],
                ["[ask] beta", "Agents", ["fleet-ask"], True, False, False, "fleet:w1"],
                ["triage", "", [], False, False, False, "fleet:slack:C:1"],
                ["Old", "Ship", ["fleet-dropped"], False, False, True, gone["note"]],
            ],
        )
        self.assertEqual(listed["errors"], [])
        self.assertEqual(
            sorted((t["name"], t.get("kind", "task"), t["completed"]) for t in listed["tasks"]),
            [
                ("Old", "task", True),
                ("Review", "task", False),
                ("Ship", "project", False),
                ("[ask] beta", "task", False),
                ("triage", "task", False),
            ],
        )
        review = next(t for t in listed["tasks"] if t["name"] == "Review")
        self.assertEqual((review["project"], review["project_key"]), ("Ship", "proj:a"))

    def test_phase_tag_is_replaced_and_answer_kept_below_link_lines(self) -> None:
        proj: Dict[str, Any] = {"key": "proj:a", "kind": "project", "name": "Ship"}
        proj.update(note="fleet:proj:a\ncr draft https://r/1", flagged=False, status="active")
        proj.update(tags=["person/alice", "phase/build"], folder="")
        later = dict(proj, tags=["person/alice", "phase/review", "owner/ana"])
        later["note"] = "fleet:proj:a\ncr published https://r/1"
        user = 'all.project[1].note += "\\nanswer: ok";'
        up = {"op": "upsert", "agents": "Agents", "fleet": "Fleet"}
        first, again, world = self.run_js(dict(up, specs=[proj]), user, dict(up, specs=[later]))
        self.assertEqual((first, again), ({"errors": [], "failed": []},) * 2)
        ship = world["projects"][1]
        self.assertEqual(ship[4], ["person/alice", "phase/review", "owner/ana"])
        self.assertEqual(ship[7], "fleet:proj:a\ncr published https://r/1\nanswer: ok")

    def test_a_done_rename_keeps_a_ticked_task_closed(self) -> None:
        step: Dict[str, Any] = {"key": "proj:a#s1", "name": "Review", "note": "fleet:proj:a#s1"}
        step.update(tags=[], flagged=False, status="active", project="")
        up = {"op": "upsert", "agents": "Agents", "fleet": "Fleet", "specs": [step]}
        tick = "all.task[1].markComplete();"
        done = dict(up, specs=[dict(step, name="\u2705 Review", status="done")])
        world = self.run_js(up, tick, done)[-1]
        self.assertEqual(world["tasks"][0][0::4], ["\u2705 Review", True])


if __name__ == "__main__":
    unittest.main()
