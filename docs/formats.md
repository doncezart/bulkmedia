# File formats

## The export

Written by the userscript, read by the app. See [example_export.json](../example_export.json).

```json
{
  "app": "bulkmedia-collector",
  "version": 2,
  "flavor": "total",
  "platform": "instagram",
  "exportedAt": "2026-10-16T23:51:59.669Z",
  "totalLinks": 3,
  "collections": {
    "17800000000000001": ["https://www.instagram.com/p/EXAMPLE0001/"],
    "uncategorized": ["https://www.instagram.com/reel/EXAMPLE0003/"]
  },
  "collection_names": { "17800000000000001": "Japan 2026" },
  "collection_meta": {
    "17800000000000001": { "name": "Japan 2026", "platform": "instagram", "source_kind": "saved" }
  },
  "previews": { "EXAMPLE0001": "https://scontent.cdninstagram.com/…" }
}
```

- Collections are keyed by id, because names can repeat. Names are for display and
  folder names.
- Files from older userscript versions, which have ids only, still load.
- A post that is in two collections is downloaded into both folders.
- `previews` is only there when *Include previews* was on: one small picture per post,
  by shortcode. The links expire after a few days. The app only follows `https` links to
  Instagram's picture servers and keeps the pictures in `app-data/previews`
  (**Settings → Saving → Saved previews** clears them).

## Logs

Every collection has a log, `<collection>.json`, in the app folder. It is how BulkMedia
knows what it already has. If a file with that name exists and is not a log, the log is
called `<collection>.log.json`.

## The details file

`<collection>.media.json`, or `media_metadata.json` for a run over several collections.
One record per post, schema `bulkmedia.media-metadata/1`:

```json
{
  "url": "https://www.instagram.com/p/EXAMPLE0001/",
  "media_id": "EXAMPLE0001",
  "platform": "instagram",
  "status": "ok",
  "media_type": "video",
  "creators": [
    { "username": "creator.one", "id": "1000000001", "role": "author", "full_name": "Creator One" },
    { "username": "creator.two", "id": "1000000002", "role": "coauthor", "full_name": "Creator Two" }
  ],
  "creator_count": 2,
  "coauthor_check": "detected",
  "caption": "…",
  "upload_date": "20261011",
  "like_count": 29624,
  "saved_path": "…"
}
```

More fields are included when the site provides them: size, duration, hashtags,
mentions, tagged users, sponsors, location. Anything unknown is `null` or empty.

`coauthor_check` is `detected`, `none_found`, or `unavailable` when it could not be
checked. Co-authors come from data yt-dlp has already fetched. `--coauthor-source`
controls the fallbacks and `--no-metadata` turns the lookup off.

## File name tags

| Tag | Meaning |
|---|---|
| `{shortcode}`, `{media_id}` | The post's id |
| `{author}`, `{uploader}`, `{channel}` | Who posted it |
| `{upload_date}`, `{date}` | Date posted, date downloaded |
| `{index}`, `{index:04d}` | Position in the run |
| `{title}`, `{duration}`, `{resolution}`, `{platform}` | About the file |
| `{like_count}`, `{comment_count}`, `{view_count}` | When the site shows them |

Without an id tag, the id is added at the end so two posts never share a name.
Posts with several slides get `_01`, `_02` and so on at the end. The few photo posts that
only the backup downloader (instaloader) can read are always named by shortcode.
