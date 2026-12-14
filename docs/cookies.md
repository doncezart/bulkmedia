# Using cookies.txt

BulkMedia only needs this for private, age-restricted or login-only posts.

**A cookies.txt is your login.** Anyone who has it can use your account without your
password. Keep it on your computer, never send it to anyone and never attach it to a
GitHub issue.

1. Log in to the site in your browser.
2. Export the cookies in **Netscape format** with a browser extension. Choose an
   open-source one that works locally, such as
   [Get cookies.txt LOCALLY](https://github.com/kairi003/Get-cookies.txt-LOCALLY).
   Export only the site you need, not all sites.
3. Save the file as `cookies.txt` next to `app.py`. BulkMedia finds it on start. The
   repository's `.gitignore` keeps it out of git.
4. In **Settings → Login**, leave the mode on *Fallback*.

BulkMedia reads a copy and never changes your file.

If posts that worked before start to fail with "login required", the cookies have
probably expired: export them again. If the file ever leaves your computer, log out of
all sessions in the site's security settings. That makes it useless.
