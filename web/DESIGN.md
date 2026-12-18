---
name: devbox web
description: Glanceable control room for many coding-agent tmux sessions on one remote host.
colors:
  bell-dark: "#fde047"
  bell-light: "#835a03"
  danger-dark: "#fca5a5"
  danger-light: "#bb2020"
  working-dark: "#67e8f9"
  working-light: "#077b97"
typography:
  micro:
    fontFamily: "var(--mono)"
    fontSize: "11px"
    fontWeight: 500
  meta:
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.4
  body:
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.45
  title:
    fontSize: "15px"
    fontWeight: 500
    lineHeight: 1.3
  heading:
    fontSize: "18px"
    fontWeight: 600
    lineHeight: 1.25
  code:
    fontFamily: "var(--mono)"
    fontSize: "13px"
    fontWeight: 400
rounded:
  row: "6px"
  control: "8px"
  card: "10px"
  pill: "999px"
spacing:
  xxs: "2px"
  xs: "4px"
  sm: "6px"
  md: "8px"
  lg: "12px"
  xl: "16px"
  xxl: "20px"
  section: "24px"
---

# Design System: devbox web

## Overview

**North star: "the control room board".** One glance answers three questions in this order: what is blocked on me, what is still running, what finished that I have not read. Everything else is secondary and stays visible, not hidden.

Principles, in priority order:

1. **Glanceable state.** Every session's state is readable without hovering, clicking or reading prose: icon + colour + word, the same encoding in sidebar, card, tab and detail.
2. **Density over minimalism.** Removing a field, a group, a count or a line is a regression unless the user approved it. Fix hierarchy with size, weight and colour, never by deleting.
3. **One click to what is blocked.** A blocked session is always on screen (sticky Needs you) and one click attaches it. Selection must never hide that a row is blocked.
4. **The user sets semantics.** What a state means (quiet, thresholds, what the title count counts) is the user's call. Design only changes how a known meaning is shown.

Must never be removed (numbers refer to sections of the must-keep inventory, `design/inventory.md`, kept outside the repo):

| # | Keep |
|---|---|
| 1 | `(N)` title count, alert favicon, theme-color meta |
| 2 | brand, host chip, workspace palette with `/`, agent picker, connection status slot, theme button |
| 3 | six groups in fixed order with counts; sticky Needs you even when empty; collapsible Idle and Archived (`Archived N · M needs you`); row order frozen under pointer; resizable sidebar; SR live region |
| 4 | row: state icon, name (dated prefix dimmed), bell badge, age, why line, tint, tooltip, SR text, one-click attach, right-click archive/restore |
| 5 | lanes with counts and empty text, Mark all seen, full cards (status, title, summary, task meter, artifact pills, `+N`, model), hover Open / Mark seen, Recent by topic shelves, j/k/Enter/e |
| 6 | rail: latest artifacts, recent files, keyboard hint; selected: state banner, title, sub line, Open, Mark seen, where it stands, tasks, artifacts, latest ask, goal, files, same topic, foot |
| 7 | Overview tab per-tone counts, session tab state word, close, drag-drop copy, terminal bar status, Artifacts popover, file preview |
| 8 | notes panel with day arrows, open count, saved, carry over |
| 9 | four presets x dark/light, previews, check mark |

## Colors

Colour is assigned by **role**, not by look. Theme presets (Sunset, Aurora, Iris, Mono) change only the action role; state colours are fixed across all four so a state reads the same everywhere. All values come from `uiTokens()` in `src/theme.ts`; never hard-code a hex in `styles.css`.

| Role | Variable | Sunset | Aurora | Iris | Mono | Use |
|---|---|---|---|---|---|---|
| Action / focus | `--accent` | #f472b6 / #ba2165 | #2dd4bf / #0e7069 | #818cf8 / #4f46e5 | #52a8ff / #0068d6 | focus ring, links, selected outline, primary hover |
| Primary button | `--grad` + `--on-accent` | theme gradient | | | | the one primary action per view (Open terminal) |
| Selection | `--selected` | #381e2d / #fbe5ef | #10322f / #e2efee | #21233a / #eae9fc | #102233 / #e0edfa | selected item that has no state tint |
| Needs you (waiting, bell) | `--bell`, `--bell-bg` | #fde047 / #835a03 | same | same | same | icon, why line, status, tint |
| Error | `--danger`, `--danger-bg` | #fca5a5 / #bb2020 | same | same | same | icon, error line, tint |
| Working | `--hl-type` today, `--working` planned | #67e8f9 / #077b97 | same | same | same | working arc, nothing else |
| New (done, unread) | `--accent` + `--grad` today, fixed `--fresh` planned | varies (bug) | | | | dot and word only |
| Quiet (running, silent) | `--bell` today | user decides | | | | see Do's and Don'ts |
| Idle | `--dim` | | | | | no icon, dim age |
| Tag / pill | `--border` edge, `--raised` fill, `--dim` or `--text` text | | | | | artifact pills, host chip, kbd, meter |
| Border, hairline | `--line-1` | | | | | dividers inside a panel |
| Border, strong | `--line-2` | | | | | panel and section edges |
| Border, component | `--border` | | | | | card, pill, input at rest |
| Border, interactive | `--control` | | | | | hover edge, control outline |
| Text 1 | `--text` | | | | | names, titles, body that must be read |
| Text 2 | `--dim` | | | | | meta, age, summary, group counts |
| Text 3 | `--dim` at 400 inside a `--dim` or 500 run (`.name-prefix`) | | | | | dated prefixes, separators, `when` |

Values are dark / light. Text 3 is weight-only on purpose: a third grey would drop under the 4.6:1 floor `readable()` enforces.

**The one-hue-one-job rule.** Each hue means one thing. Needs-you yellow is not also "warning"; accent is not also "new". Known violations to fix, one at a time: new uses the accent (collides with error in Sunset/Iris light, with working in Aurora, renders as plain text in Mono); quiet and connection warnings borrow `--bell`; working borrows a syntax token.

**The state-survives-selection rule.** Selection adds an accent outline or inset; it never replaces a state tint. A selected blocked row still looks blocked.

**The equal-alarm rule.** `--danger-bg` must be at least as strong against `--bg` as `--bell-bg` (dark today: 1.2 vs 1.5, wrong way round).

## Typography

System UI stack for chrome, `--mono` for code, paths, kbd and the terminal. Five sizes plus mono; the bottom stays dense, the top opens up (adjacent step at the top >= 1.2).

| Step | Size / weight | Gets | Mapped from today |
|---|---|---|---|
| micro | 11 mono / 500 | kbd, `.file-dir`, theme-mini prompt | 11 |
| meta | 12 / 400 | ages, group heads, why line (500), card meta, buttons, tab word, detail sub/foot, file meta, palette root/age, conn detail | 12 |
| body | 13 / 400 | session row, card name, card status (every tone, one size), summary, lane count, detail state, notes, palette input, menus; body base | 12.5, 13, 14 (base) |
| title | 15 / 500 | card title, unnamed card name, detail title, file title, brand + h1, markdown prose | 14, 15, 16 (h1) |
| heading | 18 / 600 | lane title, detail h2, conn page title | 16 |
| code | 13 mono / 400 | file text and gutter, markdown code blocks (matches the terminal) | 12.5 |

Weights, one job each:

| Weight | Job |
|---|---|
| 400 | body, summary, meta, age |
| 500 | names, labels, buttons, titles (size makes titles, not bold); the sidebar why line |
| 600 | headings; the one attention line per item (sidebar name + action chip, waiting/error card status, detail state banner); unread names in the sidebar |
| 700 | markdown `strong` only |

Never two stacked 600 lines in one item. Never change a field's size when its state changes. Ages and counts use tabular numbers.

## Layout

Three columns: sidebar (resizable, persisted), main (tabs: Overview or a terminal), detail rail. Spacing comes only from the scale `2 4 6 8 12 16 20 24`; 8 is the default gap.

Sidebar row anatomy:

```
 10px                                                         10px
 |[icon 14] name 13/500|600  [title 12/400 dim, calm rows] [bell] age 12 tabular|  min 30px
 |          why line 12/500 in state colour, ellipsized (waiting/bell/error)    |  46px with why
```

Card anatomy (Overview):

```
 [icon] name 13/500 ............................ age 12
 status 13/600 in state colour   (the ask; omitted for calm tones)
 title 15/500
 summary 13/400 dim, 2-line clamp
 meta 12: task meter + done/total, up to 2 pills, +N, model
```

Rules: attention rows are taller than calm rows (46 vs 30) and that difference stays. Age is right-aligned on every row and card. Lane order equals sidebar group order. Per-widget layout changes happen only after type, weight and colour passes are done.

## Elevation & Depth

Flat, tonal layering: `--bg` < `--surface` < `--tile` < `--raised`. Shadows only `--elev-1` (cards at rest in light) and `--elev-2` (popovers, menus, palette). No glow, no blur.

## Shapes

Radius by size: row 6, control 8, card 10, pill 999. State is carried by tint + full border in the state colour, not by a side stripe (the 3px card edge is slated for replacement, keeping the signal).

## Components

- **Session row:** see anatomy. Tint for waiting/bell (`--bell-bg`) and error (`--danger-bg`); selected adds the accent outline. One click attaches.
- **Card:** tile on `--tile`, `--line-1` border, radius 10; hover shows Open and Mark seen; selected = accent border, state tint kept.
- **Tab:** icon, name 13/500, state word 12/600 in state colour; active = raised tile + gradient underline.
- **Detail state banner:** tone icon + label + `· age`, boxed in the state tint for waiting and error alike.
- **Pill / chip:** `--border` edge, 12px, radius 999, `--dim` text unless it is a link.

## Do's and Don'ts

### Do:
- **Do** use one short and one long label per state everywhere (sidebar, card, tab, banner, SR text).
- **Do** keep state never colour-only: icon shape + word + SR text, contrast >= 4.6:1 via `readable()`.
- **Do** check every change in all 4 presets x dark/light against the baselines.

### Don't:
- **Don't** remove or hide any inventory item, group, count or line to "clean up". Ask first.
- **Don't** run Impeccable `quieter` or `distill`; use `typeset`, `clarify`, `colorize`, `layout`.
- **Don't** give quiet the Needs-you look or a neutral look until the user picks its meaning; until then quiet is `--bell` at 500, never louder.
- **Don't** pick an age escalation threshold or change what the title count counts; those are user decisions.
- **Don't** add tokens beyond `--working` and `--fresh` without the user.
