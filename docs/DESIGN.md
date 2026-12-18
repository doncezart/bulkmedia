# Interface design

A dark, quiet interface where the saved posts are the colour. Coral marks the one main
action, amber means "look at this", green means done.

## Principles

- **Everything you can change looks changeable.** Buttons, menus and fields have a visible
  outline. Plain text is never clickable unless it is underlined.
- **The choices that matter are on the screen where you start.** Folder, format, login, speed
  and file names sit next to the Download button, each with one sentence about what the
  selected option does. The rest is in Settings.
- **Real numbers.** The headline, every row and the button say how many posts are new, read
  from the logs (`source_progress` in `ig_download.py`).
- **Say what happened and offer the fix.** Skipped private posts come with "Allow it for
  private posts", failed posts are grouped by what can be done about them.
- **File names are built, not picked.** Parts are clicked, typed or dragged into place, and the
  resulting name is shown below them. The same builder is in the Download panel and in Settings.
- **Nothing about the account changes silently.** A login setting only changes when the user
  presses something that says so.
- **Plain words.** Login file, speed, folder. Not cookies mode, pace or output base.

## Screens

| Screen | What is on it |
|---|---|
| Download, nothing loaded | Drop area, *Choose file*, *Paste links*, and the three steps for a first use |
| Download, ready | Collections with covers and counts; the settings panel and Download button on the right |
| Download, choosing posts | The new posts of one collection as pictures, each with a tick. Only for files with previews |
| Download, running | Posts saved so far, one progress bar segment per collection, what is being skipped, the pictures as they arrive. *Show log* has the details |
| Library | Collections on the left, pictures in the middle, details of the selected post on the right |
| Library, Failed | Groups by reason, each with a count, an explanation and a button |
| Settings | One page with sections, a search box, and *Use the default* next to everything that was changed |

Covers are the downloaded files themselves. They load when they scroll into view, and videos
are unloaded again when they leave it.

## Colours and type

Tokens are in `frontend/tokens.css`. The font is Segoe UI Variable, with sizes 26 (headline),
20 (section), 14 (text) and 13 (explanations). The selected option in a group is a light fill
with dark text, so it does not depend on colour.

Every control is drawn in this style, including opened dropdowns (`appearance: base-select`;
browsers without it show their own list). The focus outline only appears while moving with Tab.

The window works from 960 × 640.

## Shortcuts

`Ctrl+1` Download, `Ctrl+2` Library, `Ctrl+,` Settings, `/` search, `Esc` close the details
or the post chooser, Shift and click to tick several posts at once,
arrow keys or `J` `K` move through the Library, `Ctrl+Enter` confirm pasted links.

## Files

`frontend/index.html`, `app.css`, `tokens.css` and `app.js`, without a build step. Settings are
described once in `SECTIONS` and `OPT` in `app.js`, and both the Download panel and the
Settings page are drawn from them. Raise the `?v=` numbers in `index.html` after changing a
file, because WebView2 keeps old copies.

Opened in a browser instead of the app, the page works without the engine: files can be read
and a download is simulated.
