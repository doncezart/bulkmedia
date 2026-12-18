"""Shared test setup."""
import pytest

import ig_download as ig


@pytest.fixture(autouse=True)
def ffmpeg_present(monkeypatch):
    """Act as if ffmpeg is installed, so results don't depend on the machine.

    Without it the engine rightly warns first and drops the embedding steps,
    which changes what several tests see. Tests about a missing ffmpeg patch
    ig.ffmpeg_exe themselves, and that wins over this.
    """
    monkeypatch.setattr(ig, "ffmpeg_exe", lambda: "ffmpeg")
