<p align="center"><img src="assets/logo.svg" width="220" alt="Hermeticus"></p>

# Hermeticus

A lightweight terminal coding agent, made mainly for local models.

OpenCode annoyed me. It felt big, and with a local model you pay for that: the whole prompt has to be read before the first word comes out. So I made my own harness, with a short prompt, a handful of tools and actual sandboxing.

I haven't benchmarked it against other agents, so I'm not claiming it's faster or better. It's light and it does what I made it for. If that's what you want, use it.

Supports [llama.cpp](https://github.com/ggml-org/llama.cpp), [Ollama](https://ollama.com) and other OpenAI-compatible endpoints (with limited functionality).

![Starting a model server in a narrow terminal](assets/screenshots/start.png)

![A session: the model at work, with the sidebar](assets/screenshots/session.png)

## Features

- Minimal system prompt (~800 characters) and nine tools.
- Prompt cache reuse, including between sessions.
- The agent stays in the project directory, its shell runs in bubblewrap (Linux) or sandbox-exec (macOS).
- Build, auto-accept edits and read-only planning modes.
- File editing, searching and shell execution.
- Diagnostics after edits from a language server (clangd, pyright, rust-analyzer, gopls, …) where one is installed, otherwise syntax checks.
- Session persistence and context compaction.
- Undo, git diff and commit integration.
- Context, token, GPU memory and energy usage statistics.
- Model server management and benchmarking.
- Image attachments for multimodal models.
- Skills the agent writes for itself, custom commands, hooks and themes.
- Works inside [Zed](https://zed.dev)'s agent panel (Agent Client Protocol).
- An MCP server, so other agents (IBM Bob, Zed's own agent, Claude Code, …) can hand tasks to the local model.

## Requirements

- Linux or macOS
- Python >= 3.11
- Bubblewrap on Linux (macOS has sandbox-exec built in)
- A model with tool calling support
- llama-server, Ollama or a compatible API endpoint

Optional: `ripgrep`, Nerd Font, `wl-clipboard` or `xclip`.

Without bubblewrap, shell execution is disabled.

I use Hermeticus on Linux; macOS and FreeBSD I only test in CI. FreeBSD works without shell execution. Windows is not supported.

## Installation

Packages for Arch Linux, Debian and Ubuntu, Fedora, FreeBSD and macOS are on the [releases page](https://github.com/Voyd0Molnar/hermeticus/releases). Apart from the Arch one, they bring their own Python libraries and need only Python 3.11 or newer.

```sh
sudo pacman -U hermeticus-*-any.pkg.tar.zst      # Arch Linux
sudo apt install ./hermeticus_*_all.deb          # Debian, Ubuntu
sudo dnf install ./hermeticus-*.noarch.rpm       # Fedora
sudo pkg add hermeticus-*-freebsd*.pkg           # FreeBSD
tar -xzf hermeticus-*-macos.tar.gz               # macOS: then run bin/hermeticus
```

From source, using [uv](https://docs.astral.sh/uv/):

```sh
uv tool install .
```

Arch Linux, from source:

```sh
./packaging/arch/build.sh --nocheck
sudo pacman -U packaging/arch/hermeticus-*.pkg.tar.zst
```

## Usage

```sh
hermeticus ~/code/project
```

Or simply run `hermeticus` inside your project directory.

Hermeticus detects running local model servers. `/setup` can find local GGUF models and configure llama-server, including context size and memory requirements.

When no server runs, Hermeticus shows a menu of your profiles (and the models of a running Ollama), best first: the one you used last, then what fits in the free memory, then the fastest one measured by `/bench`. If it fits, it starts by itself after 5 seconds (`server_pick_seconds`); any key stops the countdown. With a single profile that fits there is no menu at all. `server_autostart` changes that: `ask` (menu, no countdown), `always` (the best one, no menu) or `never`. In Zed the default profile wakes up with your first message. Nothing is ever downloaded.

If a model does not fit because Ollama keeps another one loaded, Hermeticus names it and asks: unload it and start, start anyway, or cancel. It always asks, since another program may be using that model. When the server stops, it offers to load the model back with the same context, pinned again if it was. `hermeticus server start|stop` ask the same in a terminal; without one (a systemd service, a script) nothing is unloaded. `hermeticus server restore` loads back what is still missing. In Zed and over MCP you are only told what holds the memory.

### CLI

```sh
hermeticus . -p "Explain main.py"
hermeticus . -c
hermeticus . --plan
```

### Commands

| Command    | Function                          |
| ---------- | --------------------------------- |
| `/setup`   | Configure a local model server    |
| `/model`   | Switch model                      |
| `/server`  | Manage model servers              |
| `/ctx`     | Change context size               |
| `/context` | Context usage                     |
| `/usage`   | Session statistics                |
| `/bench`   | Benchmark server configurations   |
| `/undo`    | Revert last turn                  |
| `/diff`    | Show changes                      |
| `/commit`  | Generate and confirm a git commit |
| `/resume`  | Resume a session                  |
| `/cd`      | Change project                    |
| `/add-dir` | Add a read-only directory         |
| `/skills`  | Show or delete skills             |
| `/help`    | Everything else                   |

Commands with choices (`/approve`, `/sandbox`, `/server`, `/ctx`, `/bench`, `/effort`, `/theme`) open a menu when typed alone.

`/effort` sets how hard the model thinks, from `none` to `max`. A model that knows fewer levels gets the nearest one it has: gpt-oss has only low, medium and high, so `none` runs as low and `max` as high.

Custom commands can be defined as Markdown files in `.hermeticus/commands/`.

### Skills

A skill is a procedure written down once: how to build and release this project, how to run its tests, a fix that took a while to find. Each skill is a folder with a `SKILL.md`:

```markdown
---
name: release
description: How to cut a release of this project
---
1. Bump the version in pyproject.toml and packaging/arch/PKGBUILD.
2. ...
```

The agent sees only the names and descriptions (in its system prompt), reads a whole skill with its `skill` tool when the task calls for it, and saves a new or better one when it learns something worth repeating. You can also just ask it to ("save this as a skill").

They live in two folders, the project's first: `.hermeticus/skills/` (this project) and `~/.config/hermeticus/skills/` (every project). Saving a project skill is a file edit like any other; saving to your own skills or deleting one always asks first. `/skills` lists them: enter shows one, `d` deletes it (or `/skills rm NAME`). Deleting a skill is deleting its folder, so a file manager or `rm -r` does the same. A new skill is listed from the next session on (the system prompt stays the same within a session, so its cache does too); `skills = false` turns them off.

### Zed

`/zed` (or `hermeticus zed [DIR]` from a shell) opens the project in Zed, with Hermeticus already added to Zed's agents: in the agent panel, `+` then Hermeticus. It is added as an MCP server too (see below), so Zed's own agent can hand work to the local model. `/zed FILE:LINE` opens a file too. Zed's other settings and comments stay as they are; a copy of the file is kept next to it.

The entry it adds to Zed's `settings.json`:

```json
"agent_servers": {
  "Hermeticus": {
    "type": "custom",
    "command": "hermeticus",
    "args": ["acp"],
    "env": {}
  }
}
```

It works on the project Zed has open, in the same sandbox, with the same settings and server profiles. Zed shows the messages, the tool calls with their diffs and the task list, and asks for the approvals. The modes (ask, accept edits, plan, auto) are in Zed's mode menu. Hermeticus's commands are in Zed's `/` menu (`/undo`, `/compact`, `/context`, `/diff`, `/effort`, your own commands, …), and a thread reopened from Zed's history continues where it stopped, with its prompt cache.

### MCP: a tool for other agents

`hermeticus mcp` is a Model Context Protocol server (stdio), so any agent that calls MCP tools can hand work to your local model. It has two tools:

- `hermeticus_task`: a task for the local model. Hermeticus works on it in the project, in its sandbox, and answers with what it found or did and a diff of each file it changed. `mode: "plan"` only reads; commands run only with `allow_commands: true`, which the calling agent's approval prompt shows you. The answer ends with a session id; passing it back continues the same conversation.
- `hermeticus_status`: which model would answer, whether its server is running, the project and the sandbox.

The project is the one given with `--root`, else the one the calling agent names (`project`, an absolute path), else the directory the server was started in. A named project must exist and look like one: not your home or `/`, nothing hidden (such as `~/.ssh`), and under your home unless it is a git repository. A model server that is not running starts only if `server_autostart` allows it without asking; nobody can answer a question there. The model may ask the calling agent nothing either: it decides and says what it assumed. Progress goes out with each step (`notifications/progress`), and cancelling the call stops the task.

A local model takes longer than most clients' default MCP timeout (a minute in IBM Bob and in Zed): raise it.

**IBM Bob.** Bob cannot run another agent, but it calls MCP tools. `hermeticus bob [DIR]` adds Hermeticus to the project's `.bob/mcp.json` (other servers stay; the old file is kept as `mcp.json.bak`):

```json
{
  "mcpServers": {
    "hermeticus": {
      "command": "/usr/bin/hermeticus",
      "args": ["mcp", "--root", "/home/you/project"],
      "cwd": "/home/you/project",
      "alwaysAllow": ["hermeticus_status"],
      "disabled": false
    }
  }
}
```

The timeout is in Bob's MCP settings (up to 5 minutes).

**Zed.** `/zed` adds it to Zed's `context_servers`; the agent names the project with each call:

```json
"context_servers": {
  "hermeticus": { "command": "/usr/bin/hermeticus", "args": ["mcp"], "env": {} }
}
```

Its tools show as `mcp:hermeticus:hermeticus_task` in Zed's tool permissions; the timeout is `context_server_timeout` (seconds, up to 600).

**Others** (Claude Code, an MCP inspector, …): start `hermeticus mcp --root /path/to/project`, for example `claude mcp add hermeticus -- hermeticus mcp --root "$PWD"`.

## Sandboxing

I wanted the agent to work on a project, not have unrestricted access to my entire filesystem.

- File operations are restricted to the project directory.
- Shell commands run inside bubblewrap on Linux and sandbox-exec on macOS. On macOS the shell sees the system and the developer tools, but not `/Users`, `/Volumes` or the shared temp directories, and gets a private home and temp directory of its own.
- Network access is disabled by default.
- Environment variables are cleared, except for a short list such as `PATH` and `LANG`.
- Additional directories and toolchains can be mounted read-only.
- `.git` is read-only unless explicitly permitted, nested repositories included; a repository the agent creates inside the project is removed again.
- No unrestricted execution mode.

The sandbox is not an absolute security guarantee. System directories such as `/etc` and `/sys` remain readable. Hermeticus itself and the model server run outside the sandbox.

## Configuration

`~/.config/hermeticus/config.toml`

```toml
url = "http://127.0.0.1:8080"
approve = "ask"
sandbox = "strict"
effort = "low"
auto_compact = 0.80
server_autostart = "ask"
theme = "native"
```

Full configuration is available in [config.py](src/hermeticus/config.py).

Server profiles are stored in `~/.config/hermeticus/servers.toml`.

API keys can be passed using `HERMETICUS_API_KEY`.

## Data and privacy

```
~/.config/hermeticus/
~/.local/share/hermeticus/
~/.local/state/hermeticus/
```

Sessions, statistics and prompt caches are stored locally and unencrypted. Saved caches can take several GB of disk space, so Hermeticus keeps the 2 newest (`kv_keep`) for at most 14 days (`kv_days`, 0 = no age limit) and removes files that belong to no session. It says so each time: which file, how big and why. The conversations themselves stay. `hermeticus server status` lists the caches and what goes next.

Hermeticus itself communicates only with the model server, and checks local ports (8080-8090, 11434) to find one. No telemetry, update checks or automatic downloads.

## Limitations

- Ollama doesn't expose the tokenizer and cache interfaces required for some features.
- Intel GPU statistics are implemented but untested on actual hardware.
- Developed on Arch Linux. Other distributions haven't been properly tested.
- It's made for my own setup first.

## Tests

```sh
uv run pytest
```

No actual model required.

## Support

[buymeacoffee.com/voyd0molnar](https://buymeacoffee.com/voyd0molnar)

## License

[MPL-2.0](LICENSE).

Copyright (c) 2026 re-v0.
