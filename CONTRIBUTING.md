# Contributing

Bug reports, fixes and reports from macOS or Linux are all welcome.

```
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest tests -q
```

The tests never touch the network. Please add one for every bug you fix.

| Part | Where |
|---|---|
| Download engine and command line | `ig_download.py` |
| Desktop window | `app.py`, `frontend/` ([design notes](docs/DESIGN.md)) |
| Updating yt-dlp, fetching ffmpeg and Deno | `engine_setup.py` |
| Windows app | `packaging/`, `self_test.py` |
| Userscript | `userscript/ig-bulk-collector.user.js` |

After changing CSS or JavaScript in `frontend/`, raise the `?v=` numbers in
`index.html`. The window caches those files.

## Trying the userscript without Instagram

```
python tests/fake_instagram.py
```

This serves a pretend saved page with the real script on it. The top of the file lists
how to add posts, simulate throttling and so on.

## Releasing the userscript

Everyone who installed it updates from `main`, so a merge is a release.

- Raise `@version` with every change. Without that nobody gets the update. CI checks it.
- Never change `@name`, `@namespace` or the file's path. Any of them cuts existing
  users off from updates.

## The Windows app

```
pip install -r requirements.txt -r packaging/requirements.txt
pyinstaller packaging/BulkMedia.spec --noconfirm
```

This makes `dist/BulkMedia/`. Use a fresh virtual environment, because everything
installed there can end up in the app. To check the result without opening a window:

```
dist\BulkMedia\BulkMedia.exe --self-test result.json
```

To release, set `VERSION` in `app.py` and push a matching tag such as `v1.0.0`. GitHub
then builds and checks the app and prepares a draft release for you to publish.

## Before you open an issue or pull request

Remove personal data: cookies, real exports, logs, account names. Never attach a
`cookies.txt`.
