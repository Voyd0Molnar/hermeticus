# Copyright (c) 2026 re-v0
# SPDX-License-Identifier: MPL-2.0
#
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Skills: procedures written down once and used again, by you or by the agent itself.

A skill is a folder with a SKILL.md (the Agent Skills layout):

    ---
    name: release
    description: How to cut a release of this project
    ---
    1. Bump the version in pyproject.toml ...

Two places, the project's first: <project>/.hermeticus/skills/NAME/ and
~/.config/hermeticus/skills/NAME/. The system prompt lists only names and descriptions; the agent
reads a whole skill with the skill tool when it needs it, and saves what it learns the same way.
Deleting a skill is deleting its folder (/skills does it for you)."""
from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from .config import CONFIG_PATH

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
MAX_LISTED = 40                 # skills named in the system prompt
MAX_BODY = 20_000               # characters of one SKILL.md


@dataclass
class Skill:
    name: str
    description: str
    path: Path                  # the skill's folder
    scope: str                  # "project" | "global"

    @property
    def file(self) -> Path:
        return self.path / "SKILL.md"


def global_dir() -> Path:
    return CONFIG_PATH.parent / "skills"


def project_dir(root: Path) -> Path:
    return root / ".hermeticus" / "skills"


def check_name(name: str) -> str:
    name = str(name or "").strip().lower()
    if not NAME_RE.fullmatch(name):
        raise ValueError(f"bad skill name {name!r}: lowercase letters, digits and '-', up to 64 characters")
    return name


def parse(text: str) -> tuple[dict[str, str], str]:
    """The frontmatter (name, description, ...) and the body of a SKILL.md."""
    meta: dict[str, str] = {}
    m = re.match(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", text, re.S)
    if not m:
        return meta, text.strip()
    for line in m.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() and not key.startswith((" ", "\t")):
            meta[key.strip().lower()] = value.strip().strip("\"'")
    return meta, text[m.end():].strip()


def _read(folder: Path, scope: str) -> Skill | None:
    f = folder / "SKILL.md"
    if not f.is_file() or not NAME_RE.fullmatch(folder.name):
        return None
    try:
        meta, body = parse(f.read_text("utf-8", "replace")[:MAX_BODY])
    except OSError:
        return None
    desc = meta.get("description") or next((l.strip("# ").strip() for l in body.splitlines() if l.strip()), "")
    return Skill(folder.name, " ".join(desc.split())[:200], folder, scope)


def all_skills(root: Path) -> list[Skill]:
    """Every skill, sorted by name; a project skill hides a global one of the same name."""
    found: dict[str, Skill] = {}
    for scope, base in (("global", global_dir()), ("project", project_dir(root))):
        if not base.is_dir():
            continue
        for folder in sorted(base.iterdir()):
            if folder.is_dir() and (s := _read(folder, scope)):
                found[s.name] = s
    return [found[n] for n in sorted(found)]


def find(root: Path, name: str, scope: str = "") -> Skill | None:
    name = check_name(name)
    for s in all_skills(root) if not scope else _in_scope(root, scope):
        if s.name == name:
            return s
    return None


def _in_scope(root: Path, scope: str) -> list[Skill]:
    base = project_dir(root) if scope == "project" else global_dir()
    if not base.is_dir():
        return []
    return [s for f in sorted(base.iterdir()) if f.is_dir() and (s := _read(f, scope))]


def listing(root: Path) -> str:
    """The part of the system prompt that names the skills ('' when there are none)."""
    skills = all_skills(root)
    if not skills:
        return ""
    rows = [f"- {s.name}: {s.description[:120]}" for s in skills[:MAX_LISTED]]
    more = f"\n- … {len(skills) - MAX_LISTED} more (skill use NAME still works)" if len(skills) > MAX_LISTED else ""
    return "\n\nSkills (read one with skill action=use before doing that kind of task):\n" + "\n".join(rows) + more


def use(root: Path, name: str) -> str:
    s = find(root, name)
    if not s:
        names = ", ".join(x.name for x in all_skills(root)) or "none yet"
        raise ValueError(f"no skill {name!r} (skills: {names})")
    meta, body = parse(s.file.read_text("utf-8", "replace")[:MAX_BODY])
    extra = sorted(str(p.relative_to(s.path)) for p in s.path.rglob("*") if p.is_file() and p.name != "SKILL.md")
    files = f"\n\nOther files of this skill (in {s.path}): {', '.join(extra[:20])}" if extra else ""
    return f"Skill {s.name} ({s.scope}): {s.description}\n\n{body}{files}"


def save(root: Path, name: str, description: str, content: str, scope: str = "project") -> Skill:
    """Write (or rewrite) a skill. The agent's own body text; the frontmatter is made here."""
    name = check_name(name)
    description = " ".join(str(description or "").split())[:200]
    if not description:
        raise ValueError("a skill needs a description: one line saying when to use it")
    body = str(content or "").strip()
    if body.startswith("---"):
        _, body = parse(body)                      # it wrote its own frontmatter: ours wins
    if not body:
        raise ValueError("a skill needs content: the steps, commands and pitfalls")
    if len(body) > MAX_BODY:
        raise ValueError(f"skill too long ({len(body)} characters, max {MAX_BODY}): keep the essentials")
    base = project_dir(root) if scope == "project" else global_dir()
    folder = base / name
    folder.mkdir(parents=True, exist_ok=True)
    desc = description.replace("\n", " ")
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n\n{body}\n", "utf-8")
    return Skill(name, description, folder, "project" if scope == "project" else "global")


def delete(root: Path, name: str, scope: str = "") -> Skill:
    """Remove a skill's folder: the one in scope, else the one the agent sees (the project's first)."""
    s = find(root, name, scope)
    if not s:
        raise ValueError(f"no skill {name!r}" + (f" in the {scope} skills" if scope else ""))
    if s.path.is_symlink():                        # a skill linked in from elsewhere: only the link goes
        s.path.unlink()
    else:
        shutil.rmtree(s.path)
    return s
