# Copyright (c) 2026 re-v0
# SPDX-License-Identifier: MPL-2.0
#
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""`hermeticus mcp`: Hermeticus as a Model Context Protocol server, for agents that call MCP tools:
IBM Bob, Zed's own agent, Claude Code, or any other MCP client. JSON-RPC 2.0, one message per line
on stdin/stdout; anything else goes to stderr.

The calling agent hands a task to the local model: Hermeticus works on it in the project directory,
with its own tools and in its own sandbox, and answers with what it found or did and the diffs of the
files it changed. Nothing leaves the machine except that answer."""
from __future__ import annotations

import asyncio
import difflib
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

from . import __version__
from . import server as srv
from . import setup
from .acp import _stdio, title, wait_health
from .agent import Agent
from .config import DATA_DIR, Config
from .gguf import human
from .llm import Timings
from .sandbox import SandboxError, too_broad
from .tools import ToolResult, clip

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")    # newest first
NAME = "hermeticus"
RESULT_LIMIT = 24_000           # characters of answer + diffs handed back to the calling agent

TOOLS = [
    {"name": "hermeticus_task",
     "title": "Hand a task to the local model (Hermeticus)",
     "description": (
         "Give a self-contained coding task to Hermeticus, an agent running a LOCAL model on this "
         "machine, in this project directory and in its sandbox (it cannot read or write outside the "
         "project). Use it for work that does not need you: reading through code, writing or fixing a "
         "file, small refactors, explaining code, drafting tests. It answers with its findings or a "
         "summary of what it did, plus a diff of every file it changed. mode 'plan' only reads and "
         "answers; 'edit' may change files. It runs commands (tests, builds) only with "
         "allow_commands=true. Pass the returned session to continue the same conversation. A local "
         "model is slower and less capable than you: give it one clear task with the file names."),
     "inputSchema": {
         "type": "object",
         "properties": {
             "task": {"type": "string", "description": "What to do, with the files or symbols involved."},
             "mode": {"type": "string", "enum": ["plan", "edit"], "default": "edit",
                      "description": "plan: read-only, answer or plan; edit: may change files."},
             "allow_commands": {"type": "boolean", "default": False,
                                "description": "Let it run shell commands (in its sandbox, no network) "
                                               "without asking. Off: commands outside its read-only list "
                                               "are refused."},
             "session": {"type": "string",
                         "description": "Continue an earlier hermeticus_task conversation (its session id)."},
             "project": {"type": "string",
                         "description": "Absolute path of the project directory to work in (the one you have "
                                        "open). Needed when the server was not started in it."},
         },
         "required": ["task"],
         "additionalProperties": False},
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}},
    {"name": "hermeticus_status",
     "title": "Local model and sandbox status",
     "description": "Which local model Hermeticus would use (server, model, context size), whether its "
                    "server is running, and the project directory and sandbox it works in.",
     "inputSchema": {"type": "object", "properties": {
         "project": {"type": "string", "description": "Absolute path of the project directory (optional)."}},
         "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
]
INSTRUCTIONS = ("Hermeticus runs a local model on this machine. hermeticus_task hands it a task in this "
                "project; it works in a sandbox and returns its answer and diffs. Check hermeticus_status "
                "first if you are not sure a local model is available. Pass project (the absolute path of the "
                "project you have open) unless this server was started in it.")


def log(*a: Any) -> None:
    print("hermeticus-mcp:", *a, file=sys.stderr, flush=True)


def unified(path: str, before: str, after: str) -> str:
    return "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                        f"a/{path}", f"b/{path}", n=2))


class Task:
    """One hermeticus_task conversation: an Agent whose UI collects the answer and the diffs, and
    reports each step as MCP progress."""

    def __init__(self, conn: "Connection", root: Path):
        self.conn = conn
        cfg = Config.load()
        cfg.workdir = str(root)
        self.agent = Agent(cfg, self)
        self.sid = self.agent.session_file.stem + "-mcp-" + uuid.uuid4().hex[:4]
        self.agent.session_file = DATA_DIR / "sessions" / f"{self.sid}.json"
        self.answer: list[str] = []
        self.diffs: dict[str, tuple[str, str]] = {}       # path -> (first before, last after) this call
        self.steps = 0
        self.progress_token: Any = None
        self.allow_commands = False
        self.connected = False

    # ---- UI (agent.py's UI protocol) ----
    def _progress(self, message: str) -> None:
        self.steps += 1
        if self.progress_token is not None:
            self.conn.notify("notifications/progress", {"progressToken": self.progress_token,
                                                        "progress": self.steps, "message": message[:200]})

    def reasoning(self, text: str) -> None:
        pass

    def content(self, text: str) -> None:
        self.answer.append(text)

    def info(self, text: str) -> None:
        self._progress(text)

    def request_done(self, t: Timings) -> None:
        pass

    def tool_call(self, name: str, args: dict) -> None:
        self.answer = []                                   # the answer is what comes after the last call
        self._progress(title(name, args))

    def tool_result(self, name: str, args: dict, result: ToolResult) -> None:
        change = self.agent.tools.last_change
        if name in ("edit", "write") and result.ok and change:
            path, before, after = change
            before, after = before or "", after or ""          # a new file has no before
            rel = self._rel(path)
            first = self.diffs.get(rel, (before, ""))[0]
            self.diffs[rel] = (first, after)
            self.agent.tools.last_change = None

    async def confirm(self, name: str, args: dict) -> str:
        if self.allow_commands and name == "bash":
            return "y"
        if name == "skill":
            return ("n:only the user can change their own skills (scope global) or delete skills; "
                    "save it in this project (scope project) instead")
        return ("n:the agent that gave you this task did not allow commands (allow_commands is off). "
                "Do without, and say in your answer what you would have run.")

    async def ask(self, question: str, options: list[str]) -> str:
        return ""                                          # nobody to ask: it decides and says so

    def _rel(self, path: Path | str) -> str:
        try:
            return str(Path(path).resolve().relative_to(self.agent.root))
        except ValueError:
            return str(path)

    # ---- the work ----
    async def ensure_server(self) -> str:
        """Connect, or start the default server profile when server_autostart allows it without
        asking (nobody can answer a question here). '' or why not."""
        a = self.agent
        try:
            si = await a.connect()
            if si.n_ctx or si.model not in ("", "?"):
                self.connected = True
                return ""
        except Exception as e:  # noqa: BLE001
            log("connect:", e)
        name = srv.default_profile()
        mode = a.cfg.server_autostart
        if not name or mode == "never":
            return (f"No local model server answers at {a.cfg.url}. Ask the user to start one "
                    f"(llama-server or Ollama), or to run `hermeticus` once: /setup makes a server profile.")
        p = srv.profiles()[name]
        loading = await asyncio.to_thread(srv.port_listening, p.port)
        if not loading:
            if mode == "ask":
                return (f"The local model server is not running. Ask the user to start it with "
                        f"`hermeticus serve {name}` (Hermeticus is set to ask before starting it).")
            if mode == "auto":
                r = await asyncio.to_thread(setup.room, p)
                if r.fits is not True:
                    room = f" (it needs about {human(r.need)}, {human(r.have)} is free)" if r.need and r.have else ""
                    if r.free:
                        room += f"; Ollama holds {r.holders()}, and that command offers to unload it"
                    return (f"The local model server '{name}' is not running and may not fit in free "
                            f"memory{room}. Ask the user to start it with `hermeticus serve {name}`.")
        self._progress(f"starting the local model server '{name}'")
        last = [0.0]

        def progress(line: str, secs: float) -> None:
            if secs - last[0] >= 5 and line.strip():
                last[0] = secs
                self._progress(f"{secs:.0f}s · {line.strip()[-120:]}")
        try:
            if loading:
                await wait_health(p.url, 600, progress)
            else:
                pid = await asyncio.to_thread(srv.start, p, a.cfg.kv_slots)
                await srv.wait_ready(p, pid, on_progress=progress)
        except (srv.ServerStartError, TimeoutError) as e:
            return f"Could not start the local model server '{name}': {str(e)[:1000]}"
        await a.use_server(p.url)
        si = await a.connect()
        self.connected = bool(si.n_ctx or si.model not in ("", "?"))
        return "" if self.connected else f"'{name}' started, but does not answer at {p.url}."

    async def run(self, text: str, mode: str, allow_commands: bool, token: Any) -> tuple[str, bool]:
        self.progress_token, self.allow_commands = token, allow_commands
        self.answer, self.diffs, self.steps = [], {}, 0
        c = self.agent.cfg
        c.mode = "plan" if mode == "plan" else "build"
        c.approve = "auto" if allow_commands else "edits"
        if not self.connected and (why := await self.ensure_server()):
            return why, True
        await self.agent.turn(text)
        return self.report(), False

    def report(self) -> str:
        a = self.agent
        answer = "".join(self.answer).strip() or "(no answer)"
        parts = [answer]
        diffs = [unified(p, b, after) for p, (b, after) in self.diffs.items() if b != after]
        if diffs:
            parts.append("Changed files: " + ", ".join(p for p, (b, after) in self.diffs.items() if b != after))
            body = "\n".join(diffs)
            room = max(2000, RESULT_LIMIT - len(answer) - 400)
            if len(body) > room:
                body = body[:room] + "\n… (diff cut; the files on disk are complete)"
            parts.append("```diff\n" + body.rstrip() + "\n```")
        model = a.server.model or a.cfg.model or "?"
        parts.append(f"[session {self.sid} · {model} · {self.steps} steps · {a.stats.tool_calls} tool calls]")
        return clip("\n\n".join(parts), RESULT_LIMIT + 2000)


class Connection:
    """reader: an async function returning the next line (b'' at the end); write: bytes -> None."""

    def __init__(self, reader, write, root: Path | None = None):
        self.reader, self.write = reader, write
        self.root = root
        self.client_roots = False
        self.tasks: dict[str, Task] = {}
        self.running: dict[Any, asyncio.Task] = {}        # request id -> its work (for cancellation)
        self.pending: dict[int, asyncio.Future] = {}
        self.next_id = 0
        self.initialized = False

    def _write(self, msg: dict) -> None:
        self.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())

    def notify(self, method: str, params: dict) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    async def request(self, method: str, params: dict, timeout: float = 10) -> Any:
        self.next_id += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[self.next_id] = fut
        self._write({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self.pending.pop(self.next_id, None)
            return None

    def reply(self, mid: Any, result: Any = None, error: tuple[int, str] | None = None) -> None:
        msg: dict = {"jsonrpc": "2.0", "id": mid}
        if error:
            msg["error"] = {"code": error[0], "message": error[1]}
        else:
            msg["result"] = result if result is not None else {}
        self._write(msg)

    async def serve(self) -> None:
        while line := await self.reader():
            try:
                msg = json.loads(line)
            except ValueError:
                self.reply(None, error=(-32700, "parse error"))
                continue
            if not isinstance(msg, dict):
                self.reply(None, error=(-32600, "invalid request"))
                continue
            if "method" not in msg:                                  # the client's answer to our request
                fut = self.pending.pop(msg.get("id"), None)
                if fut and not fut.done():
                    fut.set_result(msg.get("result") if "error" not in msg else None)
                continue
            asyncio.create_task(self.dispatch(msg))
        for job in self.running.values():                            # the client went away
            job.cancel()
        for t in self.tasks.values():
            t.agent.save()
            await t.agent.close()

    async def workspace(self, project: str = "") -> Path:
        """The project: --root, else the calling agent's project argument, else the directory the client
        started us in, else the client's first root (MCP roots). Never $HOME or /: the sandbox refuses
        those."""
        if project:
            p = check_project(project)
            if self.root and p != self.root:
                raise SandboxError(f"this server works only in {self.root} (started with --root)")
            return p
        if self.root:
            return self.root
        cwd = Path.cwd().resolve()
        if not too_broad(cwd) or not self.client_roots:
            return cwd
        res = await self.request("roots/list", {})
        for r in (res or {}).get("roots") or []:
            uri = str(r.get("uri", ""))
            if uri.startswith("file://"):
                from urllib.parse import unquote, urlparse
                return Path(unquote(urlparse(uri).path)).resolve()
        return cwd

    async def dispatch(self, msg: dict) -> None:
        method, mid, p = msg["method"], msg.get("id"), msg.get("params") or {}
        try:
            if method == "initialize":
                asked = str(p.get("protocolVersion", ""))
                self.client_roots = "roots" in (p.get("capabilities") or {})
                self.initialized = True
                self.reply(mid, {"protocolVersion": asked if asked in VERSIONS else VERSIONS[0],
                                 "capabilities": {"tools": {"listChanged": False}},
                                 "serverInfo": {"name": NAME, "title": "Hermeticus", "version": __version__},
                                 "instructions": INSTRUCTIONS})
            elif method == "ping":
                self.reply(mid, {})
            elif method.startswith("notifications/"):
                if method == "notifications/cancelled":
                    job = self.running.get((p or {}).get("requestId"))
                    if job:
                        job.cancel()
            elif not self.initialized and mid is not None:
                self.reply(mid, error=(-32002, "initialize first"))
            elif method == "tools/list":
                self.reply(mid, {"tools": TOOLS})
            elif method == "tools/call":
                job = asyncio.current_task()
                if job is not None:
                    self.running[mid] = job
                try:
                    text, failed = await self.call(str(p.get("name", "")), p.get("arguments") or {},
                                                   (p.get("_meta") or {}).get("progressToken"))
                except asyncio.CancelledError:
                    return                                           # cancelled: no reply (MCP)
                finally:
                    self.running.pop(mid, None)
                self.reply(mid, {"content": [{"type": "text", "text": text}], "isError": failed})
            elif method in ("resources/list", "prompts/list"):
                self.reply(mid, {method.split("/")[0]: []})
            elif mid is not None:
                self.reply(mid, error=(-32601, f"method not found: {method}"))
        except Exception as e:  # noqa: BLE001 - never let one message end the connection
            log(method, repr(e))
            if mid is not None:
                self.reply(mid, error=(-32603, str(e)))

    async def call(self, name: str, args: dict, token: Any) -> tuple[str, bool]:
        """A tool call: (text for the calling agent, is it an error)."""
        project = str(args.get("project") or "").strip()
        if name == "hermeticus_status":
            return await self.status(project), False
        if name != "hermeticus_task":
            return f"unknown tool: {name}", True
        text = str(args.get("task", "")).strip()
        if not text:
            return "task is empty: say what Hermeticus should do", True
        sid = str(args.get("session") or "")
        if sid:
            t = self.tasks.get(sid)
            if not t:
                return f"no session {sid!r} in this connection: start a new one without session", True
        else:
            try:
                t = Task(self, await self.workspace(project))
            except SandboxError as e:
                return f"Hermeticus cannot work here: {e}", True
            self.tasks[t.sid] = t
        try:
            return await t.run(text, str(args.get("mode", "edit")), bool(args.get("allow_commands")), token)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - the model server failed: tell the calling agent
            log("task:", repr(e))
            return f"Hermeticus failed: {type(e).__name__}: {e}", True
        finally:
            t.agent.save()

    async def status(self, project: str = "") -> str:
        try:
            root = await self.workspace(project)
            cfg = Config.load()
            cfg.workdir = str(root)
            from .sandbox import Sandbox
            sb = Sandbox(root, cfg.sandbox, cfg.git_write, cfg.ro_paths)
            box = sb.describe()
        except SandboxError as e:
            return f"Hermeticus cannot work here: {e}"
        lines = [f"project: {root}", f"sandbox: {box}"]
        found = await srv.scan(cfg.url, headers=cfg.auth(cfg.url))
        here = [d for d in found if d.url.rstrip("/") == cfg.url.rstrip("/")]
        if here:
            d = here[0]
            lines.append(f"model server: {d.kind} at {d.url}, model {d.model or '?'}"
                         + (f", context {d.n_ctx}" if d.n_ctx else ""))
        else:
            name = srv.default_profile()
            lines.append(f"model server: none answers at {cfg.url}"
                         + (f"; default profile '{name}' (server_autostart = {cfg.server_autostart})" if name else
                            "; no server profile (the user can make one with /setup in `hermeticus`)"))
        others = [d for d in found if d not in here]
        if others:
            lines.append("also running: " + ", ".join(f"{d.kind} {d.model or '?'} at {d.url}" for d in others))
        return "\n".join(lines)


def check_project(project: str) -> Path:
    """A project directory another agent names: it must exist, and it must look like a project, not a
    place it could use the local model to read (not $HOME or /, nothing hidden like ~/.ssh, and under
    your home unless it is a git repository)."""
    p = Path(project).expanduser()
    if not p.is_absolute():
        raise SandboxError(f"project must be an absolute path, not {project!r}")
    p = p.resolve()
    if not p.is_dir():
        raise SandboxError(f"no such directory: {p}")
    if too_broad(p):
        raise SandboxError(f"refusing to work in {p}: name a project directory")
    if any(part.startswith(".") for part in p.parts):
        raise SandboxError(f"refusing to work in {p}: a hidden directory is not a project")
    if not p.is_relative_to(Path.home().resolve()) and not (p / ".git").exists():
        raise SandboxError(f"refusing to work in {p}: outside your home directory and not a git repository")
    return p


def zed_command() -> tuple[str, list[str]]:
    """How Zed should start this Hermeticus as an MCP server (the project comes with each call)."""
    from .zed import agent_command
    cmd, args = agent_command()
    return cmd, [a for a in args if a != "acp"] + ["mcp"]


# ---- registering Hermeticus in IBM Bob ----
def bob_command() -> tuple[str, list[str]]:
    """How Bob should start this Hermeticus: the same installation that is running now."""
    from .zed import agent_command
    cmd, args = agent_command()
    return cmd, [a for a in args if a != "acp"] + ["mcp"]


def register_bob(root: Path) -> str:
    """Add Hermeticus to the project's .bob/mcp.json (other servers stay; the old file is kept as
    mcp.json.bak). Returns what was done."""
    root = root.resolve()
    if too_broad(root) or not root.is_dir():
        raise ValueError(f"{root} is not a project directory")
    path = root / ".bob" / "mcp.json"
    data: dict = {}
    if path.exists():
        text = path.read_text("utf-8")
        try:
            data = json.loads(text) if text.strip() else {}
        except ValueError as e:
            raise ValueError(f"{path} is not valid JSON ({e}); fix it first") from None
        if not isinstance(data, dict):
            raise ValueError(f"{path} does not hold a JSON object")
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError(f"mcpServers in {path} is not an object")
    cmd, args = bob_command()
    entry = {"command": cmd, "args": args + ["--root", str(root)], "cwd": str(root),
             "alwaysAllow": ["hermeticus_status"], "disabled": False}
    old = servers.get(NAME)
    if isinstance(old, dict) and all(old.get(k) == v for k, v in entry.items() if k != "alwaysAllow"):
        return ""
    if isinstance(old, dict) and isinstance(old.get("alwaysAllow"), list):
        entry["alwaysAllow"] = old["alwaysAllow"]            # the user's own choices stay
    servers[NAME] = entry
    path.parent.mkdir(exist_ok=True)
    if path.exists():
        path.with_name("mcp.json.bak").write_text(path.read_text("utf-8"), "utf-8")
    tmp = path.with_name(f".mcp.json.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8")
    tmp.replace(path)
    return f"{'updated' if old else 'added'} Hermeticus in {path}"


def bob_cli(argv: list[str]) -> int:
    root = Path(argv[0] if argv else ".").expanduser()
    try:
        done = register_bob(root)
    except (ValueError, OSError) as e:
        print(f"hermeticus bob: {e}", file=sys.stderr)
        return 1
    print(done or f"Hermeticus is already in {root.resolve() / '.bob' / 'mcp.json'}")
    print("In Bob: Settings → MCP shows the 'hermeticus' server for this project. Raise its network "
          "timeout (up to 5 minutes): a local model needs longer than the default minute.")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[2:] if argv is None else argv)
    root = None
    if "--root" in argv:
        i = argv.index("--root")
        if i + 1 >= len(argv):
            print("hermeticus mcp: --root needs a directory", file=sys.stderr)
            return 2
        root = Path(argv[i + 1]).expanduser().resolve()
        if too_broad(root) or not root.is_dir():
            print(f"hermeticus mcp: {root} is not a project directory", file=sys.stderr)
            return 2

    async def run() -> None:
        reader, write = _stdio()
        await Connection(reader, write, root).serve()
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    return 0
