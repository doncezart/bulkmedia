# Security

Please report vulnerabilities privately through **Security → Report a vulnerability**
on GitHub, not in a public issue. Only the latest version is supported.

Never include a `cookies.txt` or session file in a report. It is a login.

## What BulkMedia does with your data

- It has no server, account or analytics. It connects to the sites you download from
  and, if you press *Download ffmpeg*, to gyan.dev. That download is checked against
  the SHA-256 published on the same site.
- `cookies.txt` is read locally and sent only to the site it belongs to.
- The userscript runs on instagram.com with no special permissions (`@grant none`),
  keeps its index in your browser and sends nothing anywhere else. Your userscript
  manager fetches updates from this repository.
