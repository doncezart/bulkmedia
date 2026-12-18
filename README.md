<p align="center">
  <img src="assets/icon-256.png" alt="" width="96">
</p>

<h1 align="center">BulkMedia</h1>

<p align="center">
  Download everything you saved on Instagram, sorted into the collections you already made.
  <br>
  <sub>Previously known as <a href="https://github.com/doncezart/IGbulkDL">IGbulkDL</a> and <a href="https://github.com/doncezart/IGbulkCollector">IGbulkCollector</a>.</sub>
</p>

<p align="center">
  <a href="https://github.com/doncezart/bulkmedia/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/doncezart/bulkmedia?color=ff686f"></a>
  <a href="https://github.com/doncezart/bulkmedia/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/doncezart/bulkmedia/actions/workflows/tests.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/badge/licence-MIT-3a3a41"></a>
</p>

![BulkMedia showing seven collections with their new posts, and the folder, format, login and speed next to the Download button](docs/images/app.png)

## Overview

BulkMedia has two parts:

| | What it does |
|---|---|
| **The collector** | A userscript for instagram.com. It reads your saved posts in your own browser and exports the links, grouped by collection, to a JSON file. |
| **The app** | Reads that file and downloads the posts, one folder per collection. It remembers what it already has, so next time only new posts are downloaded. |

- **Videos, reels, photos and carousels**, in the best quality available
- **Your collections become folders**, named after the collection
- **Only new posts** on every later run, and failed posts can be retried with one click
- **Choose single posts by picture** before downloading (optional)
- **A Library** to search and filter everything you saved, by creator, caption, date or type
- **Careful with your account:** public posts are downloaded without your login, at a pace you choose
- Also takes plain link lists, YouTube channels and playlists, and TikTok users

> [!WARNING]
> Automated access is against Instagram's terms. Accounts can be slowed down, logged out
> or restricted, and that risk is yours. Keep the speed on *Balanced* or *Gentle*, and only
> download what you are allowed to keep. This project is not affiliated with Instagram,
> YouTube or TikTok.

## Quick start

1. **Get the app:** download `BulkMedia-windows.zip` from the [latest release](https://github.com/doncezart/bulkmedia/releases/latest), unpack it and start `BulkMedia.exe`. (Other systems: [with Python](#with-python).)
2. **Get the collector:** install [Tampermonkey](https://www.tampermonkey.net/), then open [ig-bulk-collector.user.js](https://raw.githubusercontent.com/doncezart/bulkmedia/main/userscript/ig-bulk-collector.user.js) and press **Install**.
3. **Scan:** open your **Saved** page on instagram.com, press **Start Scan**, then **Download JSON**.
4. **Download:** drop the file on BulkMedia, check the options on the right and press **Download**.

## Install

### Windows

1. Download `BulkMedia-windows.zip` from the [latest release](https://github.com/doncezart/bulkmedia/releases/latest).
2. Unpack it to a folder of your own, for example `Documents\BulkMedia`.
3. Start `BulkMedia.exe`. Python is not needed.

Windows 10 or 11 with [WebView2](https://developer.microsoft.com/microsoft-edge/webview2/), which
nearly every PC already has. The app is not signed, so Windows may warn about an unknown
publisher: press **More info**, then **Run anyway**, or use the Python version below, which is
the same program.

Settings, logs and downloads stay in that folder. To update, unpack the new version over the
old one.

### With Python

For macOS, Linux, the command line, or to run the source. Needs
[Python 3.10 or newer](https://www.python.org/downloads/).

```sh
git clone https://github.com/doncezart/bulkmedia.git
cd bulkmedia
pip install -r requirements.txt
python app.py
```

BulkMedia is developed on Windows. macOS and Linux should work; reports are welcome.

### Optional tools

**Settings → Updates and tools** shows whether they are found, and installs them on Windows.

| Tool | Needed for | How to get it |
|---|---|---|
| ffmpeg | The best video quality, MP3, cover art in files | Windows: **Install ffmpeg**. Elsewhere: your package manager |
| Deno (or Node 22+) | YouTube | Windows: **Install Deno**. Elsewhere: [deno.com](https://deno.com) |

### The collector

1. Install [Tampermonkey](https://www.tampermonkey.net/).
2. Open [ig-bulk-collector.user.js](https://raw.githubusercontent.com/doncezart/bulkmedia/main/userscript/ig-bulk-collector.user.js) and press **Install**.

In Chrome, Edge, Vivaldi and other Chromium browsers, Tampermonkey also needs permission to
run userscripts; it shows you how. **Updates are automatic:** Tampermonkey checks the same
address now and then (or right away with *Check for userscript updates* in its menu).

Coming from IGbulkCollector? Installing this replaces it and keeps your index.

## How to use it

### 1. Scan your saved posts

<img src="docs/images/userscript.png" alt="The collector panel on instagram.com" width="250" align="right">

1. Open your **Saved** page on instagram.com and expand the panel at the top right.
2. Optional: tick **Include previews** to choose posts by picture later.
3. Press **Start Scan**. It reads your saved posts through the same requests the page makes,
   with pauses in between. You can stop at any time and continue later.
4. Press **Download JSON**.

Next time, **Scan New** only reads what you saved since the last scan.

The panel also works on profiles, Explore and Reels. There it scrolls the page and collects the
links it passes.

<br clear="right">

### 2. Download

Drop the file on BulkMedia, or press **Choose file**. Every collection shows how many posts are
new, already saved or failed. Untick the collections you don't want, check the options on the
right and press **Download**.

| | |
|:---:|:---:|
| ![The start screen](docs/images/start.png) | ![A download in progress](docs/images/running.png) |
| Drop a file, choose one or paste links | Posts appear as they are saved |

Load the same export again later and only the new posts are downloaded.

### 3. Choose single posts (optional)

With **Include previews** on, press **Choose posts** next to a collection and untick what you
don't want. Shift-click changes several at once. Posts you leave out stay out on later runs,
until you tick them again.

![Choosing posts by picture](docs/images/choose.png)

- The preview links come with the scan: no extra requests to Instagram.
- They expire after a few days, so the app saves the pictures when you open the file, without
  your login and through your proxy if you set one.
- Posts scanned before you turned it on have no preview: press **Clear**, then **Start Scan**.

### 4. Browse the Library

The **Library** shows everything you saved, with search, filters and the details of each post:
creators, co-authors, caption, date and likes. Posts that failed are under **Failed**, grouped by
reason, each with what you can do about it.

| | |
|:---:|:---:|
| ![The Library with a post open](docs/images/library.png) | ![Failed posts grouped by reason](docs/images/failed.png) |

## Options

The most used options sit next to the Download button. Everything is in **Settings**.

![Settings](docs/images/settings.png)

| Option | Choices | Default |
|---|---|---|
| **Save to** | Any folder. Each collection gets its own folder inside | `downloads` next to the app |
| **Name collection folders by** | Collection name, or number | Collection name |
| **File names** | Built from parts: post ID, creator, full name, date, number, title, duration, likes and more, plus your own text | Post ID |
| **Save as** | Media (videos and photos), Audio (MP3), Cover (only the picture) | Media |
| **Highest video quality** | Best, 1080p, 720p, 480p | Best |
| **Video file type** | MP4, MKV, WebM | MP4 |
| **MP3 quality** | 192, 256, 320 kbps | 192 kbps |
| **Write details into the file** / **Add cover to the file** | On or off | On / off |
| **Use my login** | Only if needed, Always, Never | Only if needed |
| **Daily limit with login** | 25, 50, 100, 250 posts, or no limit | 50 |
| **Speed** | No pause, Fast (0.5–1.5 s), Balanced (2–5 s), Gentle (5–12 s) | Balanced |
| **Proxy** | `host:port`, `http://…` or `socks5://user:pass@host:port` | None |
| **Save post details** | Creators, likes, place and tagged people, searchable in the Library | On |
| **Find co-authors** | Automatic, no extra requests, with my login, from the public page | Automatic |
| **Test run** | Checks the posts, downloads nothing | Off |

## Private and age-restricted posts

Public posts are downloaded without your login. For the rest, BulkMedia can use a `cookies.txt`
file from your browser: see [docs/cookies.md](docs/cookies.md).

> [!CAUTION]
> That file is your login. Never share it, upload it or attach it to an issue.

| Use my login | What happens |
|---|---|
| **Only if needed** | Tries without your login first, uses it only for posts that need it |
| **Always** | Uses it for every post |
| **Never** | Skips posts that need it |

If private posts are skipped during a run, you can allow your login for just those posts. They
are tried again at the end.

## Can this get my account banned?

It can. Nobody outside Instagram knows where the limits are. What you control is how much is
done with your account:

| Step | Uses your account? |
|---|---|
| Scanning your saved posts | Always (only you can see them) |
| Showing previews | No |
| Downloading public posts | No |
| Downloading private or age-restricted posts | Only if you added a `cookies.txt` |

BulkMedia keeps that part small:

- The collector pauses 2 to 4.5 seconds between pages, rests regularly, and stops when
  Instagram asks it to slow down.
- If Instagram blocks downloads without login, the run stops and asks you. It never quietly
  continues with your account.
- At most 50 posts a day use your login, at a slow pace. A cautious guess, not a known safe
  limit; change it in **Settings → Login**.

**Safest:** scan now and then, download at *Balanced* or *Gentle*, and leave out the `cookies.txt`.

### Does a VPN or proxy help?

Only for downloads without login: it keeps them apart from the address you normally use
Instagram from. It does nothing for requests with your login, because the login says who you
are. A VPN needs no setup. For a proxy, use **Settings → Speed and network** or `--proxy`. Login
requests never go through it, and if it stops working the run stops instead of using your own
address. Scanning happens in your browser, so the proxy does not apply there.

## Troubleshooting

| You see | Do this |
|---|---|
| "Failed to parse JSON", or every post fails | **Settings → Updates and tools → Check for update** (with Python: `pip install -U -r requirements.txt`). Sites change often and yt-dlp follows. |
| Private posts are skipped | Add a `cookies.txt` in **Settings → Login** |
| "The site asked us to slow down" | BulkMedia waits 30 s, 1, 2 and 5 minutes, then stops. Wait an hour, pick a slower speed and start again: it continues where it stopped. |
| "Today's limit … is reached" | Posts that need your login wait a day, or raise the limit in **Settings → Login** |
| YouTube fails or is low quality | Install Deno in **Settings → Updates and tools** |
| Moved or unsaved posts are still listed | Only a full rescan notices them: **Clear**, then **Start Scan** |

## Command line

```sh
python ig_download.py export.json                         # every collection
python ig_download.py export.json --collections 123,456   # some of them
python ig_download.py links.txt my-folder                 # a plain list of links
python ig_download.py export.json my-folder --new-posts   # only what is not logged yet
python ig_download.py --profile https://www.youtube.com/@channel my-folder
```

| Option | What it does |
|---|---|
| `--pace off\|fast\|balanced\|gentle` | Pause between posts |
| `--cookies cookies.txt`, `--cookies-mode fallback\|always\|never` | Login file and when to use it |
| `--login-limit 50` | Posts a day with your login (0 = no limit) |
| `--proxy socks5://host:port` | Proxy for downloads without login (also `BULKMEDIA_PROXY`) |
| `--named-folders` | Name folders after collections instead of numbers |
| `--filename-template "{author}_{shortcode}"` | File names |
| `--format mp4\|mp3`, `--video-quality 720p`, `--merge-container mkv` | Format and quality |
| `--retry-failed`, `--dry-run` | Try failed posts again, or check without downloading |

`python ig_download.py --help` lists all of them.

## More

- [docs/formats.md](docs/formats.md): the export file, logs, and the details file with creators and captions
- [docs/cookies.md](docs/cookies.md): getting a `cookies.txt`
- [ROADMAP.md](ROADMAP.md): what is planned
- [CONTRIBUTING.md](CONTRIBUTING.md): running the tests, releasing the collector
- [SECURITY.md](SECURITY.md): reporting a vulnerability
- The icon in several sizes is in [assets](assets)

## Licence

[MIT](LICENSE) © 2026 Don Cezar. Built on [yt-dlp](https://github.com/yt-dlp/yt-dlp),
[instaloader](https://github.com/instaloader/instaloader),
[curl_cffi](https://github.com/lexiforest/curl_cffi) and [pywebview](https://pywebview.flowrl.com/).
The Windows download also contains these and other packages under their own licences, some of
them GPL; the texts are in `_internal\licenses`.
