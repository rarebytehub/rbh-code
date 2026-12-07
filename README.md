# RBH Code

An AI coding agent for your terminal and browser, by [Rare Byte Hub](https://rarebytehub.com).

It reads your project, edits files, runs commands and tests, and searches the web. You stay in control with permission modes.

**Documentation:** [docs.rarebytehub.com/rbh-code](https://docs.rarebytehub.com/rbh-code)

![RBH Code in the terminal](docs/terminal.png)

## Highlights

- Terminal UI and a browser version (`rbhcode web`)
- Works with Anthropic, OpenAI, Gemini, OpenRouter, DeepSeek, xAI, Mistral, Groq, Ollama, LM Studio, and any OpenAI- or Anthropic-compatible URL
- Built-in tools: files, search, shell, git, tests, web search, images
- MCP servers and skills
- Saved chats you can resume
- Safe by default: files outside your project are blocked
- And more. Run `rbhcode --help` for all options, or type `/help` inside the app for commands and shortcuts

## Screenshots

**Browser version** (`rbhcode web`)

![RBH Code in the browser](docs/web.png)

## Install

### Linux, macOS and WSL

```bash
curl -fsSL https://raw.githubusercontent.com/rarebytehub/rbh-code/main/install.sh | sh
```

The installer creates a private environment in `~/.local/share/rbhcode` and adds the `rbhcode` command to `~/.local/bin`. Open a new terminal when it finishes.

### Windows

**Option 1: WSL**

If you do not have WSL, run `wsl --install` in PowerShell and restart. Then open the WSL terminal and follow the Linux, macOS and WSL steps above. Keep your projects inside WSL (for example `~/projects`), not in `/mnt/c`.

**Option 2: pipx**

Needs Python 3.11 or newer and pipx:

```bash
pipx install https://github.com/rarebytehub/rbh-code/archive/refs/tags/v0.1.0.tar.gz
```

The installer script does not run in PowerShell or CMD.

### Install from source

For developers, or if you prefer not to use the installer. Needs Python 3.11 or newer and git.

Use a virtual environment. You must activate it every time you open a new terminal before running `rbhcode`.

```bash
git clone https://github.com/rarebytehub/rbh-code.git
cd rbh-code
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install .
```

This install does not update automatically. To update, run `git pull`, then `pip install .` again inside the activated virtual environment.

## Quick start

Go to your project folder and run:

```bash
rbhcode
```

More ways to run it:

```bash
rbhcode "fix the failing test"   # start with a prompt
rbhcode -p "explain this repo"   # one prompt, then exit
rbhcode web                      # open in the browser
rbhcode -c                       # continue the last chat
rbhcode provider list            # manage providers
```

Run `rbhcode --help` for all options.

## Permission modes

Choose one with `--mode`:

| Mode | What it does |
|---|---|
| `plan` | Read-only |
| `ask` | Asks before everything |
| `edit` | Edits files freely, asks before commands (default) |
| `auto` | Never asks |

## Configuration

Copy `config.example.toml` to `~/.config/rbhcode/config.toml` and edit it.

A project can also have its own `.rbhcode/config.toml`. For safety, MCP servers are only allowed in the user config.

## License

MIT. See [LICENSE](LICENSE). Third-party files are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
