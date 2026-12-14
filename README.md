# BulkMedia

Download everything you saved on Instagram, sorted into the folders you already made.
Also takes plain link lists and YouTube channels, YouTube playlists or TikTok users.

![Choosing what to download: seven collections, with the folder, format, login and speed next to them](docs/images/app.png)

It has two parts:

1. **The userscript** runs on instagram.com in your own browser and exports the
   links of your saved collections to a JSON file.
2. **The app** reads that file and downloads the posts, one folder per collection.

BulkMedia replaces [IGbulkDL](https://github.com/doncezart/IGbulkDL) and
[IGbulkCollector](https://github.com/doncezart/IGbulkCollector).

> [!WARNING]
> Automated access is against Instagram's terms. Accounts can be slowed down, logged
> out or restricted, and that risk is yours. Keep the speed on *Balanced* or *Gentle*,
> and only download what you are allowed to keep. This project is not affiliated with
> Instagram, YouTube or TikTok.

## Install the app

### Windows

1. Download **BulkMedia-windows.zip** from the
   [latest release](https://github.com/doncezart/bulkmedia/releases/latest).
2. Unpack it to a folder of your own, for example `Documents\BulkMedia`.
3. Start **BulkMedia.exe**. You do not need Python.

It needs Windows 10 or 11 with Microsoft's
[WebView2](https://developer.microsoft.com/microsoft-edge/webview2/), which nearly every PC
already has.

The app is not signed, so Windows may say it comes from an unknown publisher. To start it
anyway, press **More info**, then **Run anyway**. If you would rather not, use the Python
version below: it is the same program.

Logs, settings and downloads stay in that folder. To update BulkMedia, unpack the new
version over the old one.

### With Python

For macOS, Linux, the command line, or if you prefer to run the source. You need
[Python 3.10 or newer](https://www.python.org/downloads/).

```
git clone https://github.com/doncezart/bulkmedia.git
cd bulkmedia
pip install -r requirements.txt
python app.py
```

### Two optional tools

**Settings → Updates and tools** shows whether they are found, and installs them on Windows.

| Tool | Why | Get it |
|---|---|---|
| ffmpeg | Best video quality, MP3, cover art | Windows: **Install ffmpeg**. Otherwise your package manager. |
| Deno or Node 22+ | YouTube needs a JavaScript runtime | Windows: **Install Deno**. Otherwise [deno.com](https://deno.com). |

BulkMedia is developed on Windows. The command line should also work on macOS and
Linux; reports are welcome.

## Install the userscript

1. Install [Tampermonkey](https://www.tampermonkey.net/) in your browser.
2. Open **[ig-bulk-collector.user.js](https://raw.githubusercontent.com/doncezart/bulkmedia/main/userscript/ig-bulk-collector.user.js)**
   and press **Install**.

In Chrome, Edge, Vivaldi and other Chromium browsers, Tampermonkey also needs
permission to run userscripts. It shows you how if that is missing.

**Updates are automatic.** Tampermonkey checks the same address from time to time. To
check now, open Tampermonkey's menu and choose *Check for userscript updates*.

Coming from IG Bulk Collector? Installing this replaces it and keeps your index.

## Use it

<img src="docs/images/userscript.png" alt="The userscript panel" width="260" align="right">

1. Open your **Saved** page on instagram.com and expand the panel at the top right.
2. Press **Start Scan**. It reads your saved posts through the same requests the
   page makes. You can stop at any time and continue later.
3. Press **Download JSON**.
4. Drop that file on BulkMedia. It shows how many posts are new in each collection.
   Check the folder, format, login and speed on the right, then press **Download**.

Next time, **Scan New** finds only what you saved since. The app skips everything it
already has, so loading a full export again is fine too.

The **Library** shows everything you have saved, with search and filters. Posts that could
not be saved are under **Failed**, grouped by reason, with a button to try them again.

![The Library with a saved post open](docs/images/library.png)

The panel also works on profiles, Explore and Reels. There it scrolls the page and
collects the links it passes.

Posts you moved between collections or unsaved are only noticed by a full rescan:
**Clear**, then **Start Scan**.

<br clear="right">

## Private and age-restricted posts

Public posts are downloaded without your login. For the rest, BulkMedia can use a
`cookies.txt` file: see [docs/cookies.md](docs/cookies.md).

**That file is your login. Never share it, upload it or attach it to an issue.**

| Use my login | What it does |
|---|---|
| Only if needed (default) | Tries without your login first, uses it only for posts that need it |
| Always | Uses it for every request |
| Never | Skips posts that need it |

You can change this next to the Download button at any time. If private posts are skipped
while a download runs, you can allow your login for just those posts. They are then tried
again at the end.

## Can this get my account banned?

It can. Automated access is against Instagram's terms, so there is always some risk,
and nobody outside Instagram knows where the limits are. What you can control is how
much is done with your account:

| Step | Uses your account? |
|---|---|
| Scanning your saved posts | Always. Only you can see them |
| Downloading public posts | No |
| Downloading private or age-restricted posts | Yes, if you added a `cookies.txt` |

BulkMedia keeps that part small:

- The userscript pauses 2 to 4.5 seconds between pages, rests regularly, and stops when
  Instagram says to slow down.
- If Instagram blocks downloads without login, the run stops and asks you. It does not
  quietly continue with your account.
- At most 50 Instagram posts a day are downloaded with your login, at a slow pace. You
  can change the number in **Settings → Login**. It is a cautious guess, not a known
  safe limit.

**Safest way to use it:** scan now and then, download at the *Balanced* or *Gentle* speed,
and leave out the `cookies.txt`.

### Does a VPN or proxy help?

Only for downloads without login. It keeps them apart from the address you normally use
Instagram from. It does nothing for requests with your login, because the login itself
says who you are.

A VPN needs no setup here. For a proxy, use **Settings → Speed and network** or
`--proxy socks5://host:port`. Requests with your login never go through it, and if it
stops working the run stops instead of using your own address. Scanning happens in your
browser, so the proxy does not apply there.

## When something fails

| You see | Do this |
|---|---|
| "Failed to parse JSON", or every post fails | **Settings → Updates and tools → Check for update**, or with Python `pip install -U -r requirements.txt`. Sites change often and yt-dlp follows. |
| Private posts are skipped | Add a `cookies.txt` in **Settings → Login** |
| "The site asked us to slow down" | BulkMedia waits 30 s, 1, 2 and 5 minutes, then stops. Wait an hour, choose a slower speed, start again. It continues where it stopped. |
| "Today's limit … is reached" | Posts that need your login wait for another day. Start again tomorrow, or change the limit in **Settings → Login**. |
| YouTube fails or has only low quality | Install Deno in **Settings → Updates and tools** |

## Command line

```
python ig_download.py export.json                        # every collection
python ig_download.py export.json --collections 123,456  # some of them
python ig_download.py links.txt my-folder                # a plain list
python ig_download.py export.json my-folder --new-posts  # only what is not logged yet
python ig_download.py --profile https://www.youtube.com/@channel my-folder
```

Useful options: `--pace gentle`, `--named-folders`, `--retry-failed`, `--dry-run`,
`--format mp3`, `--cookies cookies.txt`, `--login-limit 50`, `--filename-template "{author}_{shortcode}"`.
`python ig_download.py --help` lists all of them.

## More

- [docs/formats.md](docs/formats.md): the export file, logs, and the details file with creators and captions
- [ROADMAP.md](ROADMAP.md): what is planned
- [CONTRIBUTING.md](CONTRIBUTING.md): running the tests, releasing the userscript
- [SECURITY.md](SECURITY.md): reporting a vulnerability

[MIT](LICENSE) © 2026 Don Cezar. Built on
[yt-dlp](https://github.com/yt-dlp/yt-dlp),
[instaloader](https://github.com/instaloader/instaloader),
[curl_cffi](https://github.com/lexiforest/curl_cffi) and
[pywebview](https://pywebview.flowrl.com/). The Windows download also contains these and
other packages under their own licences, some of them GPL. The texts are in
`_internal\licenses`.
