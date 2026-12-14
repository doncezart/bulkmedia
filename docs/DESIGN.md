# BulkMedia — Interface Design

Quiet dark UI: near-black surfaces separated by small brightness steps and 1px
borders, one light primary action per screen, coral only for attention and
failure, green only for success.

## Principles

- **One question per screen.** The empty state asks for a file; the loaded state
  shows what will be downloaded and one button that says exactly what happens
  ("Download 2,280 links").
- **Summarise settings, don't show them.** The Run card shows five lines (Save to,
  Format, File names, Login, Pace). Each opens the settings drawer at its
  section. Everything else lives in the drawer and persists in `localStorage`.
- **Infer the mode.** Export → one folder per collection; link list or profile →
  one folder; earlier log → only links not logged yet. No mode dropdown.
- **The screen you set up on is the screen you watch.** While running, the
  collection list shows per-collection progress and the Run card becomes the
  progress panel (counter, saved / failed / skipped, ETA, Stop).
- **Plain sentences for problems.** Throttling, login walls and missing tools
  appear as one-line banners with a link to the setting that fixes them.

## Tokens (`frontend/tokens.css`)

| Group | Tokens |
|---|---|
| Surfaces | `--bg #09090b`, `--s1 #101012`, `--s2 #16161a`, `--s3 #1d1d22`, `--s4 #26262c` |
| Lines | `--line #222227`, `--line-2 #303037` |
| Text | `--tx #ededf0`, `--tx-2 #a3a2ab`, `--tx-3 #6f6e78` |
| Attention | `--accent #ff686f` (+ `-soft`, `-line`) |
| Status | `--ok #3ccf82`, `--warn #e0aa45` |
| Action | `--action #ededf0`, `--action-tx #0a0a0c` |
| Shape | 14 / 10 / 7 / 5 px radii |

## Layout

- **Rail (76px):** Download, Library; at the bottom an engine-health dot
  (green / amber / red) and Settings.
- **Download:** centred drop target (Choose file / Paste links) → source line,
  collection list, Run card (sticky, right) → live progress in place.
  Collapsible Activity log under the list.
- **Library:** search (`/`), Saved / Failed tabs with counts, collection / type /
  site filters, Collabs and Used-cookies chips, slim table, preview drawer.
- **Settings drawer (420px):** Output, Format, File names, Login, Pace, Metadata,
  Engine, with a section nav that tracks scroll. Changes save instantly.

Below 900px the Run card stacks under the list; below 1040px the Library hides
the Collection column, below 900px the date.

## Shortcuts

`Ctrl+1` Download · `Ctrl+2` Library · `Ctrl+,` Settings · `/` search ·
`Esc` close drawer · `↑↓` / `J K` move through Library rows · `Enter` preview ·
`Ctrl+Enter` confirm pasted links.

## Files

- `frontend/tokens.css`, `frontend/app.css`, `frontend/index.html`,
  `frontend/app.js` (bump the `?v=` suffix in `index.html` after edits: WebView2
  caches aggressively).
