import { probeScript } from './insights.js'
import type { AGENT_CHOICES } from '../src/shared/validate.js'

type Agent = (typeof AGENT_CHOICES)[number]

export const AGENT_COMMANDS: Record<Agent, string> = {
  cc: 'if command -v claude >/dev/null 2>&1 && claude --version >/dev/null 2>&1; then claude --continue || exec claude; exit; fi; printf "devbox: Claude Code is not installed or failed to start on this remote host.\\n"; printf "devbox: install/fix claude on the remote, then run devbox --cc again.\\n"; exec "${SHELL:-/bin/sh}" -l',
  codex: 'if command -v codex >/dev/null 2>&1 && codex --version >/dev/null 2>&1; then exec codex resume --last; fi; printf "devbox: Codex is not installed or failed to start on this remote host.\\n"; printf "devbox: install/fix codex on the remote, then run devbox --codex again.\\n"; exec "${SHELL:-/bin/sh}" -l',
  shell: '',
}

const SCRIPT = `import os, shutil, subprocess
tmux = shutil.which("tmux") or "tmux"
quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
if subprocess.run([tmux, "list-sessions"], **quiet).returncode != 0:
    print("noserver")
elif subprocess.run([tmux, "has-session", "-t", "=" + ARGS["name"]], **quiet).returncode == 0:
    print("exists")
elif not os.path.isdir(ARGS["path"]):
    print("gone")
else:
    command = [ARGS["command"]] if ARGS["command"] else []
    started = subprocess.run([tmux, "new-session", "-d", "-s", ARGS["name"], "-c", ARGS["path"]] + command, env=dict(os.environ, LANG="C.UTF-8"), **quiet)
    print("created" if started.returncode == 0 else "failed")
`

export function reviveScript(name: string, dir: string, agent: Agent): string {
  return probeScript(SCRIPT, { name, path: dir, command: AGENT_COMMANDS[agent] })
}

export function isRemoteDir(value: unknown): value is string {
  return typeof value === 'string' && value.startsWith('/') && value.length <= 4096 && !/[\0\n\r]/.test(value)
}
