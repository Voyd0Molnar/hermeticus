"""Skills: folders with a SKILL.md, listed in the system prompt, read and written by the agent."""
import asyncio
import os
from pathlib import Path

import pytest

from hermeticus import skills
from hermeticus.agent import Agent
from hermeticus.config import Config
from hermeticus.tools import approval_key, needs_approval


@pytest.fixture(autouse=True)
def own_config(tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "CONFIG_PATH", tmp_path / "cfg" / "hermeticus" / "config.toml")


def write(folder: Path, text: str) -> None:
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(text)


def test_listing_project_hides_global_and_frontmatter_is_read(ws):
    write(skills.global_dir() / "release", "---\nname: release\ndescription: global way\n---\nsteps")
    write(skills.project_dir(ws) / "release", "---\nname: release\ndescription: \"this project's way\"\n---\nbump")
    write(skills.project_dir(ws) / "plain", "# Plain notes\nno frontmatter here")
    write(skills.project_dir(ws) / "Bad Name", "---\ndescription: x\n---\ny")
    found = {s.name: s for s in skills.all_skills(ws)}
    assert set(found) == {"release", "plain"}
    assert found["release"].scope == "project" and found["release"].description == "this project's way"
    assert found["plain"].description == "Plain notes"
    text = skills.listing(ws)
    assert "- release: this project's way" in text and "- plain: Plain notes" in text


def test_save_use_delete(ws):
    s = skills.save(ws, "Build-It", "how to build", "1. make\n2. make test", "project")
    assert s.name == "build-it" and s.file == skills.project_dir(ws) / "build-it" / "SKILL.md"
    assert s.file.read_text().startswith("---\nname: build-it\ndescription: how to build\n---\n")
    (s.path / "check.sh").write_text("make test\n")
    out = skills.use(ws, "build-it")
    assert "1. make" in out and "check.sh" in out and "(project)" in out
    g = skills.save(ws, "notes", "everywhere", "---\nname: evil\ndescription: x\n---\nbody", "global")
    assert g.path.parent == skills.global_dir() and "name: notes" in g.file.read_text()
    assert skills.delete(ws, "build-it").scope == "project" and not s.path.exists()
    with pytest.raises(ValueError, match="no skill"):
        skills.use(ws, "build-it")
    with pytest.raises(ValueError, match="bad skill name"):
        skills.save(ws, "../x", "d", "c")
    with pytest.raises(ValueError, match="description"):
        skills.save(ws, "x", "", "c")


def test_deleting_a_linked_skill_keeps_its_target(ws, tmp_path):
    real = tmp_path / "shared"
    write(real, "---\ndescription: shared\n---\nbody")
    skills.project_dir(ws).mkdir(parents=True)
    (skills.project_dir(ws) / "shared").symlink_to(real)
    skills.delete(ws, "shared")
    assert real.is_dir() and (real / "SKILL.md").exists()


def test_approvals():
    use = {"action": "use", "name": "x"}
    proj = {"action": "save", "name": "x", "description": "d", "content": "c"}
    glob = {**proj, "scope": "global"}
    rm = {"action": "delete", "name": "x"}
    assert not needs_approval("skill", use, set())
    assert needs_approval("skill", proj, set()) and not needs_approval("skill", proj, {"edit"})
    assert needs_approval("skill", glob, {"edit"}) and needs_approval("skill", rm, {"edit"})
    assert approval_key("skill", proj) == "edit" and approval_key("skill", glob) == "skill"
    assert not needs_approval("skill", rm, {"skill"})


class UI:
    def __init__(self, answer="n"):
        self.answer, self.asked = answer, []

    def reasoning(self, t): pass
    def content(self, t): pass
    def tool_call(self, n, a): pass
    def tool_result(self, n, a, r): pass
    def request_done(self, t): pass
    def info(self, t): pass

    async def confirm(self, name, args):
        self.asked.append(name)
        return self.answer

    async def ask(self, q, o):
        return ""


def test_agent_tool_modes_and_prompt(ws, server):
    write(skills.project_dir(ws) / "deploy", "---\ndescription: ship it\n---\nrsync")
    ui = UI("n")
    a = Agent(Config(url=server, workdir=str(ws), approve="edits"), ui)
    assert "- deploy: ship it" in a.messages[0]["content"]
    res = asyncio.run(a._run_tool("skill", {"action": "use", "name": "deploy"}, []))
    assert res.ok and "rsync" in res.text and not ui.asked
    res = asyncio.run(a._run_tool("skill", {"action": "save", "name": "lint", "description": "run the linter",
                                            "content": "ruff check"}, []))
    assert res.ok and (skills.project_dir(ws) / "lint" / "SKILL.md").exists() and not ui.asked
    res = asyncio.run(a._run_tool("skill", {"action": "save", "name": "mine", "description": "d", "content": "c",
                                            "scope": "global"}, []))
    assert not res.ok and ui.asked == ["skill"] and not (skills.global_dir() / "mine").exists()
    res = asyncio.run(a._run_tool("skill", {"action": "delete", "name": "lint"}, []))
    assert not res.ok and (skills.project_dir(ws) / "lint").exists()
    a.cfg.mode = "plan"
    res = asyncio.run(a._run_tool("skill", {"action": "save", "name": "p", "description": "d", "content": "c"}, []))
    assert not res.ok and "PLAN" in res.text
    asyncio.run(a.close())


def test_skills_off(ws, server):
    write(skills.project_dir(ws) / "deploy", "---\ndescription: ship it\n---\nrsync")
    a = Agent(Config(url=server, workdir=str(ws), skills=False), UI())
    assert "deploy" not in a.messages[0]["content"]
    res = asyncio.run(a._run_tool("skill", {"action": "use", "name": "deploy"}, []))
    assert "turned off" in res.text
    asyncio.run(a.close())


def test_tui_skills_lists_shows_and_deletes(ws, server):
    from test_sessions import send

    from hermeticus.tui import HermeticusApp, PickerScreen, SessionScreen
    write(skills.project_dir(ws) / "deploy", "---\ndescription: ship it\n---\nrsync -av dist/ host:")
    write(skills.global_dir() / "notes", "---\ndescription: my notes\n---\nkeep it short")

    async def main():
        app = HermeticusApp(Config(url=server, workdir=str(ws)))
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.5)
            await send(app, pilot, "/skills")
            assert isinstance(app.screen, SessionScreen) and [v for _, v in app.screen.items] == \
                ["project:deploy", "global:notes"]
            await pilot.press("enter")                               # shows it
            await pilot.pause(0.4)
            assert not isinstance(app.screen, SessionScreen)
            assert any("rsync -av" in (w.source or "") for w in app.query(".note"))
            await send(app, pilot, "/skills")
            await pilot.press("down", "d")
            await pilot.pause(0.2)
            assert type(app.screen) is PickerScreen and "Delete this skill" in app.screen.title_text
            await pilot.press("down", "enter")
            await pilot.pause(0.3)
            assert not (skills.global_dir() / "notes").exists() and (skills.project_dir(ws) / "deploy").exists()
            await pilot.press("escape")
            await pilot.pause(0.2)
            await send(app, pilot, "/skills rm deploy")
            assert not (skills.project_dir(ws) / "deploy").exists()
    asyncio.run(main())
