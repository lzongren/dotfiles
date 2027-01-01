# dotfiles

My personal configuration files for various tools and applications.

## Contents

### [Vim/MacVim](vim/)
MacVim/Vim configuration with modern plugins for code completion, linting, and formatting.
- Plugin manager: vim-plug
- Completion: coc.nvim
- Linting/Formatting: ALE with Black for Python
- Multiple language support (Python, Ruby, JavaScript, Scala, etc.)

### [Ghostty](ghostty/)
Terminal emulator configuration.
- Theme: Catppuccin Latte in light mode, Catppuccin Mocha in dark mode, following the system
- Font: JetBrains Mono Nerd Font 14pt
- vim-style split navigation, tab switching, shell integration

### [bin](bin/)
Personal scripts for `~/.local/bin`.
- `dev` — open a project workspace with claude, yazi, and lazygit in tmux
- `devbox` — connect to a remote dev host or launch remote Claude Code/Codex sessions with explicit flags over mosh + tmux (see [remote-dev](remote-dev/))
- `devbox-status.30s.sh` — SwiftBar menu-bar plugin showing remote session status
- `dotfiles-tools` — install, verify, update, inspect, and roll back versioned tool releases

The scripts are released together as `tools-vX.Y.Z` because `devbox` and its
support files must stay compatible. Each installation preserves complete
releases under `~/.local/opt/dotfiles-tools/`, then atomically switches a
`current` symlink. See [release/README.md](release/README.md) for installation,
release, and rollback commands.

### [remote-dev](remote-dev/)
Work on a remote dev host from your laptop with local files kept in sync.
- mosh + tmux for a durable, persistent remote session
- Mutagen for two-way file sync (no fragile network mounts)
- Host and folders configured via a gitignored `~/.config/devbox/config`

### [Hammerspoon](hammerspoon/)
Always-on-top floating widget showing remote devbox session status
(see [remote-dev README](remote-dev/README.md#session-status-at-a-glance) for the architecture).
- Color-coded: 🔔 yellow (needs attention), green (active), orange (stale), gray (detached)
- Click a session row to jump to its Ghostty tab (or open one)
- Draggable, toggle with Ctrl+Opt+D, refreshes every 30s via `devbox status --raw`

### [fleet](fleet/)
Every Claude Code and Codex session on every host as one row in a synced folder, mirrored to OmniFocus (see [fleet/README.md](fleet/README.md)).

### [MarkEdit](markedit/)
Extensions for the MarkEdit markdown editor.
- `install.sh` — downloads and installs the latest MarkEdit-preview extension (Mermaid, KaTeX, syntax highlighting)

## Setup

Navigate to each subdirectory for specific setup instructions.

## Quick Links
- [MacVim Setup](vim/README.md)
- [Ghostty Setup](ghostty/README.md)
- [MarkEdit Setup](markedit/README.md)
- [Remote Dev Setup](remote-dev/README.md)
