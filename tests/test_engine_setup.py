"""Updating yt-dlp inside the packaged app, and the other downloads. No network."""
import hashlib
import io
import json
import os
import sys
import zipfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import engine_setup as es  # noqa: E402


def wheel(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


class Response(io.BytesIO):
    headers = {}


@pytest.fixture
def web(monkeypatch):
    """Replaces the internet with a dict of address -> bytes."""
    pages = {}
    monkeypatch.setattr(es.urllib.request, "urlopen",
                        lambda req, timeout=None: Response(pages[req.full_url]))
    return pages


def publish(web, name, version, files, requires=(), python=">=3.10", sha=None, pin=False):
    data = wheel(files)
    url = f"https://files.example/{name}-{version}-py3-none-any.whl"
    web[url] = data
    page = json.dumps({
        "info": {"version": version, "requires_python": python,
                 "requires_dist": list(requires)},
        "urls": [{"packagetype": "sdist", "filename": "x.tar.gz", "url": "no", "digests": {}},
                 {"packagetype": "bdist_wheel", "filename": url.rsplit("/", 1)[1], "url": url,
                  "digests": {"sha256": sha or hashlib.sha256(data).hexdigest()}}]}).encode()
    web[es.PYPI_URL.format(name=f"{name}/{version}" if pin else name)] = page


GOOD = {"yt_dlp/__init__.py": "MARK = 'new'\n"}


@pytest.fixture
def clean_imports():
    """Put the real yt-dlp back after a test has swapped it."""
    path = list(sys.path)
    mods = {k: v for k, v in sys.modules.items()
            if k.split(".")[0] in ("yt_dlp", "yt_dlp_ejs")}
    yield
    sys.path[:] = path
    es._forget_ytdlp()
    sys.modules.update(mods)


def test_update_brings_the_matching_youtube_part_and_is_used(tmp_path, web, clean_imports):
    publish(web, "yt-dlp", "2099.1.2", GOOD,
            requires=["brotli; extra == 'default'", "yt-dlp-ejs==0.9.1; extra == 'default'"])
    publish(web, "yt-dlp-ejs", "0.9.1", {"yt_dlp_ejs/__init__.py": ""}, pin=True)
    assert es.update_ytdlp(str(tmp_path), "2026.12.06") == "2099.1.2"
    assert es.downloaded_version(str(tmp_path)) == "2099.1.2"
    folder = tmp_path / "app-data" / "engine"
    assert sorted(os.listdir(folder)) == ["2099.1.2", "current.json"]
    assert (folder / "2099.1.2" / "yt_dlp_ejs").is_dir()

    assert es.activate_ytdlp(str(tmp_path)) == "2099.1.2"
    import yt_dlp
    assert yt_dlp.MARK == "new"
    # pressing the button again before or after the restart does nothing
    assert es.update_ytdlp(str(tmp_path), "2026.12.06") is None


def test_up_to_date_downloads_nothing(tmp_path, web):
    publish(web, "yt-dlp", "2026.12.6", GOOD)
    assert es.update_ytdlp(str(tmp_path), "2026.12.06") is None
    assert not (tmp_path / "app-data").exists()


def test_wrong_checksum_changes_nothing(tmp_path, web):
    publish(web, "yt-dlp", "2099.1.2", GOOD, sha="0" * 64)
    with pytest.raises(RuntimeError, match="checksum"):
        es.update_ytdlp(str(tmp_path), "2026.12.06")
    assert es.downloaded_version(str(tmp_path)) is None
    assert os.listdir(tmp_path / "app-data" / "engine") == []


def test_update_for_a_newer_python_is_refused(tmp_path, web):
    publish(web, "yt-dlp", "2099.1.2", GOOD, python=">=3.99")
    with pytest.raises(RuntimeError, match="newer BulkMedia"):
        es.update_ytdlp(str(tmp_path), "2026.12.06")


def test_broken_update_falls_back_to_the_bundled_one(tmp_path, web, clean_imports):
    publish(web, "yt-dlp", "2099.1.2", {"yt_dlp/__init__.py": "import not_there\n"})
    es.update_ytdlp(str(tmp_path), "2026.12.06")
    assert es.activate_ytdlp(str(tmp_path)) is None
    import yt_dlp
    assert yt_dlp.version.__version__
    assert es.downloaded_version(str(tmp_path)) is None  # not tried again


def test_older_download_gives_way_to_a_newer_app(tmp_path, web, monkeypatch):
    publish(web, "yt-dlp", "2027.1.1", GOOD)
    es.update_ytdlp(str(tmp_path), "2026.12.06")
    monkeypatch.setattr(es, "bundled_version", lambda: "2027.2.1")
    assert es.activate_ytdlp(str(tmp_path)) is None
    assert es.downloaded_version(str(tmp_path)) is None


def test_old_version_record_next_to_the_new_one(tmp_path, monkeypatch):
    for version in ("2026.1.1", "2099.10.1", "2099.9.1"):
        info = tmp_path / f"yt_dlp-{version}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: yt-dlp\nVersion: {version}\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    assert es.bundled_version() == "2099.10.1"


def test_pointer_cannot_leave_the_engine_folder(tmp_path):
    folder = tmp_path / "app-data" / "engine"
    folder.mkdir(parents=True)
    for bad in ("../../evil", "..", "", "2027.1/../.."):
        (folder / "current.json").write_text(json.dumps({"version": bad}))
        assert es.downloaded_version(str(tmp_path)) is None, bad


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_deno_is_checked_and_unpacked(tmp_path, web):
    data = wheel({"deno.exe": "program", "readme.txt": "no"})
    web[es.DENO_URL] = data
    web[es.DENO_SHA_URL] = (b"\r\nAlgorithm : SHA256\r\nHash      : "
                            + hashlib.sha256(data).hexdigest().upper().encode() + b"\r\n")
    assert es.download_deno(str(tmp_path)) == str(tmp_path / "deno.exe")
    assert os.listdir(tmp_path) == ["deno.exe"]
    web[es.DENO_URL] = data + b"x"
    with pytest.raises(RuntimeError, match="checksum"):
        es.download_deno(str(tmp_path))


def test_packaged_app_stores_next_to_the_exe(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "BulkMedia.exe"))
    assert es.data_dir() == str(tmp_path)


def test_packaged_app_uses_the_home_folder_when_it_may_not_write(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "missing" / "BulkMedia.exe"))
    monkeypatch.setattr(es.os.path, "expanduser", lambda p: str(tmp_path / "home"))
    assert es.data_dir() == str(tmp_path / "home" / "BulkMedia")
