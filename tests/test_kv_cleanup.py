# Copyright (c) 2026 re-v0
# SPDX-License-Identifier: MPL-2.0
#
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Saved prompt caches: old and orphaned ones go, and never silently."""
import asyncio
import os
import time

from hermeticus import server as srv
from hermeticus.config import Config


def cache(stem: str, days: float, indexed: bool = True):
    f = srv.kv_dir() / f"hermeticus-{stem}.bin"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x" * 2048)
    if indexed:
        srv.kv_remember(f"{stem}.json", f.name, "http://127.0.0.1:8080", "m")
    t = time.time() - days * 86400
    os.utime(f, (t, t))
    return f


def names(cs):
    return sorted(c.name.removeprefix("hermeticus-").removesuffix(".bin") for c in cs)


def test_reasons_and_what_stays():
    new, second, third = cache("new", 0), cache("second", 1), cache("third", 2)
    old, orphan, saving = cache("old", 20), cache("orphan", 1, False), cache("saving", 0, False)
    other = srv.kv_dir() / "mine.bin"                   # not a file of ours
    other.write_text("x")
    os.utime(other, (0, 0))
    gone = srv.prune_kv(keep=3, days=14)
    assert {n: c.why for c in gone for n in names([c])} == {"old": "20 days old", "orphan": "belongs to no session"}
    assert all(f.exists() for f in (new, second, third, saving, other)) and not old.exists() and not orphan.exists()
    assert set(srv._kv_index()) == {"new.json", "second.json", "third.json"}
    saving.unlink()
    assert [c.why for c in srv.prune_kv(keep=2, days=14)] == ["more than the 2 newest"] and not third.exists()


def test_no_age_limit_and_the_open_session_is_spared():
    old = cache("old", 400)
    assert srv.prune_kv(days=0) == [] and srv.prune_kv(days=14, spare="old.json") == [] and old.exists()
    assert names(srv.prune_kv(days=14)) == ["old"]


def test_text_names_each_file_size_and_reason():
    cache("a", 20)
    cache("b", 30)
    text = srv.removed_text(srv.prune_kv())
    assert "removed 2 saved prompt caches" in text and "conversations stay" in text and "kv_days" in text
    assert "hermeticus-a.bin" in text and "20 days old" in text and "hermeticus-b.bin" in text and "30 days" in text


def test_told_once_at_the_next_start():
    cache("a", 20)
    cache("b", 20)
    srv.tell_later(srv.prune_kv(keep=2, days=25) + srv.prune_kv(keep=1, days=0))
    srv.tell_later(srv.prune_kv())
    assert names(srv.told_later()) == ["a", "b"] and srv.told_later() == []


def test_tui_cleans_at_startup_and_says_so(ws):
    from hermeticus.tui import HermeticusApp

    async def main():
        app = HermeticusApp(Config(url="http://127.0.0.1:1", workdir=str(ws), server_autostart="never"))
        said = []
        info = app.info

        async def spy(text, *a, **k):
            said.append(text)
            return await info(text, *a, **k)
        app.info = spy
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.5)
            assert not old.exists()
            assert any("hermeticus-old.bin" in t and "20 days old" in t for t in said)
            cache("late", 20)
            app._quitting = True                          # the window is closing: kept for the terminal
            await app._clean_kv()
            assert names(app.kv_removed) == ["late"]
    old = cache("old", 20)
    asyncio.run(main())


def test_status_lists_caches_and_what_goes_next(capsys):
    fresh, old = cache("fresh", 1), cache("old", 20)
    assert srv.cli(["server", "status"]) == 0
    out = capsys.readouterr().out
    line = {n: next(x for x in out.splitlines() if f"hermeticus-{n}.bin" in x) for n in ("fresh", "old")}
    assert "20 days old" in line["old"] and "next start" in line["old"] and "next start" not in line["fresh"]
    assert fresh.exists() and old.exists()                # status only looks
