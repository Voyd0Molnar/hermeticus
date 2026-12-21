# Copyright (c) 2026 re-v0
# SPDX-License-Identifier: MPL-2.0
#
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""A model that does not fit next to what Ollama holds: ask, unload, start, and load it back later."""
import asyncio
import time
from datetime import datetime, timedelta, timezone

import mock_ollama
import pytest
from test_server import free_port, mock_bin, write_profiles  # noqa: F401 - mock_bin is a fixture

from hermeticus import server as srv
from hermeticus import setup
from hermeticus.config import Config

GB = 1 << 30
QWEN = "qwen-mock:7b"
PINNED = "2319-04-02T23:32:03.35192729+02:00"       # what Ollama reports for keep_alive -1


def soon(minutes: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


@pytest.fixture
def ollama(monkeypatch):
    s = mock_ollama.start()
    monkeypatch.setattr(srv, "OLLAMA_PORT", s.server_address[1])
    mock_ollama.STATE.update(loaded=[QWEN], ps={QWEN: {"size": 12 * GB, "context_length": 8192, "expires_at": PINNED}})
    yield mock_ollama.STATE
    s.shutdown()


@pytest.fixture
def tight(monkeypatch, ollama):
    """16 GB in all, the profile needs 13: it fits only when Ollama holds nothing."""
    def fits(p):
        have = 16 * GB - sum(ollama["ps"][m]["size"] for m in ollama["loaded"])
        return 13 * GB <= have, 13 * GB, have
    monkeypatch.setattr(setup, "profile_fits", fits)


@pytest.fixture
def profile(mock_bin, monkeypatch):  # noqa: F811
    b, model = mock_bin
    port = free_port()
    write_profiles(f'default = "mock"\n[profiles.mock]\nbin = "{b}"\nmodel = "{model}"\nport = {port}\n')
    monkeypatch.setattr(srv, "LLAMA_PORTS", (port,))
    monkeypatch.setattr(srv, "gpus", lambda *a: [])
    yield port
    if rec := srv.running("mock"):
        srv.stop(rec["pid"], 5)


def held(name, gb, pinned=False):
    return srv.Held(name, gb * GB, 4096, time.time() + (400 * 86400 if pinned else 60))


@pytest.mark.parametrize("models,missing,names", [
    ([held("a", 4), held("b", 9)], 8, ["b"]),                       # one is enough: the small one stays
    ([held("a", 4), held("b", 9, True)], 3, ["a"]),                 # the pinned one stays
    ([held("a", 4), held("b", 9, True)], 8, ["b"]),                 # 'a' would not help: leave it alone
    ([held("a", 4), held("b", 9, True)], 12, ["a", "b"]),
    ([held("a", 4)], 30, ["a"]), ([], 5, [])])
def test_unloads_as_little_as_possible(models, missing, names):
    assert [h.name for h in setup.to_free(models, missing * GB)] == names


def test_loaded_models_and_their_expiry(ollama):
    h = srv.ollama_loaded()[0]
    assert (h.name, h.size, h.ctx, h.pinned) == (QWEN, 12 * GB, 8192, True) and "pinned" in h.label()
    ollama["ps"][QWEN]["expires_at"] = soon(5)
    assert not srv.ollama_loaded()[0].pinned
    for odd in ("0001-01-01T00:00:00Z", "", "nonsense"):
        ollama["ps"][QWEN]["expires_at"] = odd
        assert srv.ollama_loaded()[0].until == 0.0


def test_free_and_load_back_the_same_way(ollama):
    h = srv.ollama_loaded()
    assert srv.free_held("mock", h) == h and ollama["loaded"] == []
    assert [x.name for x in srv.freed("mock")] == [QWEN]
    assert srv.load_back(srv.freed("mock")[0]) == ""
    assert ollama["generate"][-1] == {"model": QWEN, "keep_alive": -1, "options": {"num_ctx": 8192}}
    assert srv.freed("mock") == []                                  # it is there again: nothing owed


def test_a_model_that_would_have_expired_is_not_offered(ollama):
    ollama["ps"][QWEN]["expires_at"] = soon(5)
    srv.free_held("mock", srv.ollama_loaded())
    h = srv.freed("mock")[0]
    srv.load_back(h)
    assert 200 < int(ollama["generate"][-1]["keep_alive"].rstrip("s")) <= 300     # the time it had left
    ollama["loaded"] = []
    f = srv._freed_file("mock")
    f.write_text(f.read_text().replace(str(h.until), str(time.time() - 1)))
    assert srv.freed("mock") == []


def test_last_used_profile_stays_first_when_unloading_would_help():
    a = setup.Choice("ollama:q", "q", fits=True)
    b = setup.Choice("profile:big", "big", fits=False, last=True, held="q (12 GB)")
    assert setup.rank([a, b])[0] is b
    b.held = ""
    assert setup.rank([a, b])[0] is a


async def until(pilot, cond, t=15.0):
    for _ in range(int(t / 0.1)):
        if cond():
            return True
        await pilot.pause(0.1)
    return False


def test_tui_asks_unloads_starts_and_offers_it_back(ws, ollama, tight, profile):
    from hermeticus.tui import HermeticusApp, PickerScreen

    async def main():
        app = HermeticusApp(Config(url=f"http://127.0.0.1:{profile}", workdir=str(ws), server_autostart="always",
                                   last_server="profile:mock"))
        async with app.run_test(size=(150, 44)) as pilot:
            def asks(text):
                return isinstance(app.screen, PickerScreen) and text in app.screen.title_text
            assert await until(pilot, lambda: asks("Ollama holds"))         # even with autostart = always
            assert QWEN in app.screen.title_text and "pinned" in app.screen.title_text
            assert ollama["loaded"] == [QWEN]                               # nothing before the answer
            await pilot.press("enter")
            assert await until(pilot, lambda: app.online and not app.busy)
            assert ollama["loaded"] == [] and srv.running("mock")
            app.server_action("stop", "mock")
            assert await until(pilot, lambda: asks("back into Ollama"))
            await pilot.press("enter")
            assert await until(pilot, lambda: ollama["loaded"] == [QWEN] and not app.busy)
            assert ollama["generate"][-1]["keep_alive"] == -1
            assert await until(pilot, lambda: not srv._freed_file("mock").exists())
    asyncio.run(main())


@pytest.mark.parametrize("keys,starts", [(("down", "enter"), True), (("escape",), False)])
def test_tui_start_anyway_and_cancel_unload_nothing(ws, ollama, tight, profile, keys, starts):
    from hermeticus.tui import HermeticusApp, PickerScreen

    async def main():
        app = HermeticusApp(Config(url=f"http://127.0.0.1:{profile}", workdir=str(ws), server_autostart="always",
                                   last_server="profile:mock"))
        async with app.run_test(size=(150, 44)) as pilot:
            assert await until(pilot, lambda: isinstance(app.screen, PickerScreen))
            await pilot.press(*keys)
            if starts:
                assert await until(pilot, lambda: app.online and not app.busy)
            else:
                await pilot.pause(1)
            assert bool(srv.running("mock")) is starts and ollama["loaded"] == [QWEN]
    asyncio.run(main())


def test_cli_asks_on_a_terminal(ollama, tight, profile, monkeypatch, capsys):
    monkeypatch.setattr(srv.sys.stdin, "isatty", lambda: True, raising=False)
    answers = iter(["c", "u", ""])
    monkeypatch.setattr("builtins.input", lambda q: next(answers))
    assert srv.cli(["server", "start", "mock"]) == 1 and ollama["loaded"] == [QWEN]      # cancelled
    assert "Ollama holds qwen-mock:7b (12.0 GB, pinned)" in capsys.readouterr().out
    assert srv.cli(["server", "start", "mock"]) == 0 and ollama["loaded"] == []
    assert srv.cli(["server", "stop", "mock"]) == 0 and ollama["loaded"] == [QWEN]       # Enter = yes


def test_cli_without_a_terminal_never_unloads(ollama, tight, profile, monkeypatch, capsys):
    monkeypatch.setattr(srv.sys.stdin, "isatty", lambda: False, raising=False)
    monkeypatch.setattr("builtins.input", lambda q: pytest.fail("asked without a terminal"))
    assert srv.cli(["server", "start", "mock"]) == 0
    assert ollama["loaded"] == [QWEN] and "Ollama holds" in capsys.readouterr().out
    srv.free_held("mock", srv.ollama_loaded())
    assert srv.cli(["server", "stop", "mock"]) == 0 and ollama["loaded"] == []
    assert "hermeticus server restore mock" in capsys.readouterr().out
    assert srv.cli(["server", "restore", "mock"]) == 0 and ollama["loaded"] == [QWEN]


def test_mcp_only_says_what_holds_the_memory(ws, ollama, tight, profile, monkeypatch):
    from hermeticus import mcp
    monkeypatch.setenv("HERMETICUS_URL", f"http://127.0.0.1:{profile}")
    t = mcp.Task(None, ws)
    text = asyncio.run(t.ensure_server())
    assert QWEN in text and "hermeticus serve mock" in text
    assert ollama["loaded"] == [QWEN] and not srv.running("mock")
