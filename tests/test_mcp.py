"""Hermeticus as an MCP server: what IBM Bob (or any MCP client) sees over stdio."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from conftest import requires_sandbox

import hermeticus
from hermeticus import mcp

SRC = Path(hermeticus.__file__).resolve().parent.parent


class Client:
    """Plays Bob: starts `hermeticus mcp`, sends requests, collects progress."""

    def __init__(self, url: str, tmp: Path, *args: str, cwd: Path | None = None):
        env = {**os.environ, "PYTHONPATH": str(SRC), "HERMETICUS_URL": url, "HERMETICUS_SERVER_AUTOSTART": "never",
               "XDG_CONFIG_HOME": str(tmp / "cfg"), "XDG_DATA_HOME": str(tmp / "data"), "XDG_STATE_HOME": str(tmp / "st")}
        self.p = subprocess.Popen([sys.executable, "-m", "hermeticus", "mcp", *args], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, text=True, bufsize=1,
                                  cwd=cwd)
        self.msgs: list[dict] = []
        self.next = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            self.msgs.append(json.loads(line))           # every line on stdout must be JSON-RPC

    def send(self, msg):
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()

    def call(self, method, params=None, timeout=30):
        self.next += 1
        mid = self.next
        self.send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})
        end = time.time() + timeout
        while time.time() < end:
            for m in self.msgs:
                if m.get("id") == mid and "method" not in m:
                    return m
            time.sleep(0.05)
        raise TimeoutError(method)

    def start(self):
        r = self.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "bob", "version": "1"}})
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return r

    def tool(self, name, args, token=None, timeout=30):
        params = {"name": name, "arguments": args}
        if token is not None:
            params["_meta"] = {"progressToken": token}
        r = self.call("tools/call", params, timeout)["result"]
        return r["content"][0]["text"], r["isError"]

    def close(self):
        self.p.stdin.close()
        self.p.wait(10)


@pytest.fixture
def bob(server, tmp_path, ws):
    c = Client(server, tmp_path, "--root", str(ws))
    yield c
    c.close()


def test_initialize_and_tools(bob):
    r = bob.start()["result"]
    assert r["protocolVersion"] == "2025-06-18" and r["serverInfo"]["name"] == "hermeticus"
    assert "tools" in r["capabilities"] and r["instructions"]
    assert bob.call("ping")["result"] == {}
    tools = {t["name"]: t for t in bob.call("tools/list")["result"]["tools"]}
    assert set(tools) == {"hermeticus_task", "hermeticus_status"}
    assert tools["hermeticus_task"]["inputSchema"]["required"] == ["task"]
    assert "error" in bob.call("nope/nothing")


def test_unknown_protocol_version_gets_the_newest(server, tmp_path, ws):
    c = Client(server, tmp_path, "--root", str(ws))
    try:
        r = c.call("initialize", {"protocolVersion": "1999-01-01", "capabilities": {}})["result"]
        assert r["protocolVersion"] == mcp.VERSIONS[0]
    finally:
        c.close()


def test_a_task_edits_and_returns_the_diff_with_progress(bob, ws):
    bob.start()
    text, err = bob.tool("hermeticus_task", {"task": "edit it"}, token="t1")
    assert not err and (ws / "hello.txt").read_text() == "hi\n", text
    assert "Changed files: hello.txt" in text and "+hi" in text and "```diff" in text
    assert "[session " in text
    prog = [m["params"] for m in bob.msgs if m.get("method") == "notifications/progress"]
    assert prog and prog[0]["progressToken"] == "t1" and "hello.txt" in prog[0]["message"]
    # the same conversation goes on
    sid = text.rsplit("[session ", 1)[1].split()[0]
    text2, err2 = bob.tool("hermeticus_task", {"task": "look around", "session": sid})
    assert not err2 and f"[session {sid} " in text2 and "Changed files" not in text2
    _, err3 = bob.tool("hermeticus_task", {"task": "x", "session": "missing"})
    assert err3


def test_plan_mode_changes_nothing(bob, ws):
    bob.start()
    text, err = bob.tool("hermeticus_task", {"task": "edit it", "mode": "plan"})
    assert not err and not (ws / "hello.txt").exists() and "Changed files" not in text


def test_commands_need_allow_commands(bob, ws):
    bob.start()
    text, err = bob.tool("hermeticus_task", {"task": "bash"})
    assert not err and "user denied" in text and "sandboxed" not in text
    _, err = bob.tool("hermeticus_task", {"task": ""})
    assert err


@requires_sandbox
def test_allowed_commands_run_in_the_sandbox(bob, ws):
    bob.start()
    text, err = bob.tool("hermeticus_task", {"task": "bash", "allow_commands": True})
    assert not err and "sandboxed" in text, text


@requires_sandbox
def test_cancelled_task_gets_no_reply(bob, ws):
    bob.start()
    bob.next += 1
    mid = bob.next
    bob.send({"jsonrpc": "2.0", "id": mid, "method": "tools/call",
              "params": {"name": "hermeticus_task", "arguments": {"task": "sleepy", "allow_commands": True}}})
    time.sleep(1.5)
    bob.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": mid}})
    assert bob.call("ping")["result"] == {}                   # still serving
    time.sleep(5)
    assert not any(m.get("id") == mid and "method" not in m for m in bob.msgs)


def test_status(bob, ws, server):
    bob.start()
    text, err = bob.tool("hermeticus_status", {})
    assert not err and f"project: {ws}" in text and "sandbox:" in text and server in text


def test_refuses_home_as_the_project(server, tmp_path):
    r = subprocess.run([sys.executable, "-m", "hermeticus", "mcp", "--root", str(Path.home())],
                       env={**os.environ, "PYTHONPATH": str(SRC)}, capture_output=True, text=True, timeout=20)
    assert r.returncode == 2 and "not a project directory" in r.stderr


def test_without_root_it_uses_the_directory_bob_starts_it_in(server, tmp_path, ws):
    c = Client(server, tmp_path, cwd=ws)
    try:
        c.start()
        text, _ = c.tool("hermeticus_status", {})
        assert f"project: {ws}" in text
    finally:
        c.close()


def test_register_bob_keeps_other_servers(ws):
    bob_dir = ws / ".bob"
    bob_dir.mkdir()
    (bob_dir / "mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "extra": 1}))
    assert mcp.register_bob(ws).startswith("added")
    data = json.loads((bob_dir / "mcp.json").read_text())
    entry = data["mcpServers"]["hermeticus"]
    assert data["mcpServers"]["other"] == {"command": "x"} and data["extra"] == 1
    assert entry["args"][-3:] == ["mcp", "--root", str(ws)] and entry["cwd"] == str(ws)
    assert entry["alwaysAllow"] == ["hermeticus_status"] and entry["disabled"] is False
    assert json.loads((bob_dir / "mcp.json.bak").read_text())["mcpServers"] == {"other": {"command": "x"}}
    entry["alwaysAllow"] = ["hermeticus_status", "hermeticus_task"]          # the user's choice
    entry["command"] = "/old/hermeticus"
    (bob_dir / "mcp.json").write_text(json.dumps(data))
    assert mcp.register_bob(ws).startswith("updated")
    again = json.loads((bob_dir / "mcp.json").read_text())["mcpServers"]["hermeticus"]
    assert again["alwaysAllow"] == ["hermeticus_status", "hermeticus_task"] and again["command"] != "/old/hermeticus"
    assert mcp.register_bob(ws) == ""


def test_register_bob_refuses_broken_json_and_home(ws):
    (ws / ".bob").mkdir()
    (ws / ".bob" / "mcp.json").write_text("{nope")
    with pytest.raises(ValueError, match="not valid JSON"):
        mcp.register_bob(ws)
    with pytest.raises(ValueError, match="not a project"):
        mcp.register_bob(Path.home())


def test_the_calling_agent_names_the_project(server, tmp_path, ws):
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / ".git").mkdir()
    c = Client(server, tmp_path, cwd=tmp_path)                       # Zed: no --root, no roots
    try:
        c.start()
        text, err = c.tool("hermeticus_status", {"project": str(ws)})
        assert not err and f"project: {ws}" in text
        text, err = c.tool("hermeticus_task", {"task": "edit it", "project": str(ws)})
        assert not err and (ws / "hello.txt").exists()
        for bad, why in ((str(tmp_path / ".hidden"), "hidden"), ("ws", "absolute"),
                         (str(tmp_path / "outside"), "not a git repository"), (str(tmp_path / "nope"), "no such")):
            text, err = c.tool("hermeticus_task", {"task": "look around", "project": bad})
            assert err and why in text, (bad, text)
    finally:
        c.close()


def test_root_wins_over_another_project(bob, tmp_path, ws):
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    bob.start()
    text, err = bob.tool("hermeticus_task", {"task": "look around", "project": str(other)})
    assert err and "--root" in text
    _, err = bob.tool("hermeticus_status", {"project": str(ws)})
    assert not err
