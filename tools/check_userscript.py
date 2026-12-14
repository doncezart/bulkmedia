"""Fail when a userscript change would not reach the people who installed it.

    python tools/check_userscript.py [base-commit]

Checks the parts of the header that updates depend on. With a base commit, also
checks that a changed script has a higher @version.
"""

import re
import subprocess
import sys

PATH = "userscript/ig-bulk-collector.user.js"
RAW = f"https://raw.githubusercontent.com/doncezart/bulkmedia/main/{PATH}"
FIXED = {
    "name": "IG Bulk Collector",
    "namespace": "https://github.com/doncezart/IGbulkCollector",
    "updateURL": RAW,
    "downloadURL": RAW,
}


def header(text):
    block = text.split("// ==/UserScript==")[0]
    return dict(re.findall(r"^// @(\S+)[ \t]+(.+?)[ \t]*$", block, re.M))


def version(text):
    value = header(text).get("version", "")
    if not re.fullmatch(r"\d+(\.\d+)+", value):
        sys.exit(f"@version must look like 1.2.3, found {value!r}")
    return tuple(int(n) for n in value.split("."))


def main():
    with open(PATH, encoding="utf-8") as f:
        new = f.read()
    for key, want in FIXED.items():
        if header(new).get(key) != want:
            sys.exit(f"@{key} must stay {want!r}, otherwise existing users stop getting updates")
    current = version(new)
    base = sys.argv[1] if len(sys.argv) > 1 else ""
    if base.strip("0"):
        old = subprocess.run(["git", "show", f"{base}:{PATH}"], capture_output=True)
        before = old.stdout.decode("utf-8").replace("\r\n", "\n")
        if old.returncode == 0 and before != new and current <= version(before):
            sys.exit("the userscript changed: raise @version, or nobody gets the update")
    print("userscript ok, version", ".".join(map(str, current)))


if __name__ == "__main__":
    main()
