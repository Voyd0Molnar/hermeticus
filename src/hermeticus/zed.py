# Copyright (c) 2026 re-v0
# SPDX-License-Identifier: MPL-2.0
#
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Zed from Hermeticus: `/zed` and `hermeticus zed` open the project in Zed, with Hermeticus already
registered in Zed's settings twice: as an agent (agent_servers), so its agent panel offers it right
away, and as an MCP server (context_servers), so Zed's own agent can hand tasks to the local model.

Zed's settings.json is JSON with comments and trailing commas. It is changed by inserting text (the
user's comments and layout stay), checked afterwards, and put back if the result does not read."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

NAME = "Hermeticus"
NAME_MCP = "hermeticus"                 # the MCP server (its tools show as mcp:hermeticus:...)
BINARIES = ("zeditor", "zed", "zedit", "zed-editor")      # Arch packages it as zeditor


def find() -> str:
    for b in BINARIES:
        if path := shutil.which(b):
            return path
    return ""


def settings_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "zed" / "settings.json"


def agent_command() -> tuple[str, list[str]]:
    """How Zed should start this Hermeticus: the same installation that is running now."""
    me = Path(sys.argv[0])
    if me.name == "hermeticus" and me.exists():
        return str(me.resolve()), ["acp"]
    if found := shutil.which("hermeticus"):
        return found, ["acp"]
    return sys.executable, ["-m", "hermeticus", "acp"]


def loads_jsonc(text: str):
    """Zed's settings: JSON plus // and /* */ comments and trailing commas (strings left alone)."""
    out, i, n, in_str = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.append(c)
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        else:
            out.append(c)
        i += 1
    return json.loads(re.sub(r",(\s*[}\]])", r"\1", "".join(out)) or "{}")


def _entry(indent: str) -> str:
    cmd, args = agent_command()
    inner = indent + "  "
    return (f'{indent}"{NAME}": {{\n{inner}"type": "custom",\n{inner}"command": {json.dumps(cmd)},\n'
            f'{inner}"args": {json.dumps(args)},\n{inner}"env": {{}}\n{indent}}}')


def _mcp_entry(indent: str) -> str:
    from .mcp import zed_command
    cmd, args = zed_command()
    inner = indent + "  "
    return (f'{indent}"{NAME_MCP}": {{\n{inner}"command": {json.dumps(cmd)},\n'
            f'{inner}"args": {json.dumps(args)},\n{inner}"env": {{}}\n{indent}}}')


def _insert(text: str, data: dict, section: str, entry: str, key: str, path: Path) -> str | None:
    """text with entry added under section (None when key is already there)."""
    servers = data.get(section)
    if isinstance(servers, dict) and key in servers:
        return None
    if not text.strip():
        return "{\n  \"" + section + "\": {\n" + entry + "\n  }\n}\n"
    if isinstance(servers, dict):
        m = re.search(r'"' + section + r'"\s*:\s*\{', text)
        if not m:
            raise ValueError(f"cannot find {section} in {path}")
        comma = "," if servers else ""
        return text[:m.end()] + "\n" + entry + comma + text[m.end():]
    end = text.rstrip().rfind("}")
    before = text[:end].rstrip()
    # a comma after the previous setting, unless there is one already (Zed allows trailing ones)
    sep = "" if before.endswith(("{", ",")) else ","
    return before + sep + "\n  \"" + section + "\": {\n" + entry + "\n  }\n" + text[end:]


def register(path: Path | None = None) -> str:
    """Add Hermeticus to Zed's agent_servers and context_servers. Returns what was done ('' when both
    were there). Raises ValueError when the settings file cannot be read as JSON (it is then left as
    it was)."""
    path = path or settings_path()
    old = text = path.read_text() if path.exists() else ""
    added = []
    for section, entry, key, what in (("agent_servers", _entry("    "), NAME, "agents"),
                                      ("context_servers", _mcp_entry("    "), NAME_MCP, "MCP servers")):
        data = loads_jsonc(text) if text.strip() else {}
        if not isinstance(data, dict):
            raise ValueError(f"{path} is not a JSON object")
        new = _insert(text, data, section, entry, key, path)
        if new is not None:
            loads_jsonc(new)                          # never leave a file Zed cannot read
            text = new
            added.append(what)
    if not added:
        return ""
    path.parent.mkdir(parents=True, exist_ok=True)
    if old:
        backup = path.with_name(path.name + ".bak-hermeticus")
        if not backup.exists():
            backup.write_text(old)
    path.write_text(text)
    return f"added {NAME} to Zed's {' and '.join(added)} in {path}"


def open_in_zed(root: Path, target: str = "") -> str:
    """Open the project (and a file, path:line) in Zed, detached from Hermeticus. '' or why not."""
    binary = find()
    if not binary:
        return "Zed is not installed (no zeditor or zed on PATH)"
    argv = [binary, str(root)] + ([target] if target else [])
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True, cwd=str(root))
    except OSError as e:
        return f"cannot start {binary}: {e}"
    return ""


def open_project(root: Path, target: str = "") -> list[str]:
    """Register if needed, then open. Lines to show the user."""
    out = []
    try:
        if done := register():
            out.append(done + ": in Zed's agent panel, + then " + NAME + "; Zed's own agent can also hand "
                       "tasks to the local model (hermeticus_task)")
    except (ValueError, OSError) as e:
        out.append(f"Zed settings not changed: {e}")
    out.append(open_in_zed(root, target) or f"opened {root}" + (f" ({target})" if target else "") + " in Zed")
    return out
