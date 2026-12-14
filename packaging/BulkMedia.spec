# PyInstaller recipe for the Windows app. Build it from the project folder with:
#
#     pip install -r requirements.txt -r packaging/requirements.txt
#     pyinstaller packaging/BulkMedia.spec --noconfirm
#
# The result is dist/BulkMedia/: a folder rather than one big exe, because that
# starts faster and is flagged less often by virus scanners.
import importlib.metadata
import os
import re
import shutil
import sys

from PyInstaller.utils.hooks import collect_all, copy_metadata
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct,
    VSVersionInfo)

ROOT = os.path.dirname(SPECPATH)
with open(os.path.join(ROOT, "app.py"), encoding="utf-8") as f:
    VERSION = re.search(r'^VERSION = "([0-9.]+)"', f.read(), re.M)[1]
NUMBERS = tuple(int(n) for n in (VERSION + ".0.0.0").split(".")[:4])

datas = [(os.path.join(ROOT, "frontend"), "frontend"), (os.path.join(ROOT, "LICENSE"), ".")]
binaries = []
hidden = ["self_test"]
for package in ("yt_dlp", "yt_dlp_ejs", "curl_cffi"):
    d, b, h = collect_all(package)
    datas += d
    binaries += b
    hidden += h
datas += copy_metadata("yt-dlp")  # engine_setup compares versions with it

# The licence texts of everything in the bundle have to travel with it.
for dist in importlib.metadata.distributions():
    for file in dist.files or ():
        if ".dist-info" in str(file) and re.match(r"(licen[cs]e|copying|notice|authors)",
                                                  file.name, re.I):
            datas.append((str(dist.locate_file(file)), f"licenses/{dist.name}"))
python_license = os.path.join(sys.base_prefix, "LICENSE.txt")
if os.path.exists(python_license):
    datas.append((python_license, "licenses/Python"))

# A newer yt-dlp can be added later and may use any part of the standard library,
# so all of it is included, apart from what only makes sense for developers.
SKIP = {"idlelib", "lib2to3", "test", "tkinter", "turtle", "turtledemo", "ensurepip",
        "venv", "antigravity", "this", "pydoc_data"}
hidden += [name for name in sys.stdlib_module_names
           if name not in SKIP and not name.startswith("_")]

a = Analysis(
    [os.path.join(ROOT, "app.py")],
    pathex=[ROOT],
    datas=datas,
    binaries=binaries,
    hiddenimports=hidden,
    excludes=["tkinter", "pytest", "PyInstaller", "numpy", "PIL"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="BulkMedia",
    console=False,
    upx=False,
    icon=os.path.join(SPECPATH, "icon.ico"),
    version=VSVersionInfo(
        ffi=FixedFileInfo(filevers=NUMBERS, prodvers=NUMBERS),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("FileDescription", "BulkMedia"),
                StringStruct("ProductName", "BulkMedia"),
                StringStruct("FileVersion", VERSION),
                StringStruct("ProductVersion", VERSION),
                StringStruct("LegalCopyright", "MIT License, Don Cezar"),
                StringStruct("OriginalFilename", "BulkMedia.exe"),
            ])]),
            VarFileInfo([VarStruct("Translation", [1033, 1200])]),
        ]),
)
COLLECT(exe, a.binaries, a.datas, name="BulkMedia", upx=False)
# Must sit next to the exe. Without it the app crashes after a download, see the file.
shutil.copy(os.path.join(SPECPATH, "BulkMedia.exe.config"), os.path.join(DISTPATH, "BulkMedia"))
