# RBH Code

An AI coding agent for your terminal and browser, by [Rare Byte Hub](https://rarebytehub.com).

It reads your project, edits files, runs commands and tests, and searches the web. You stay in control with permission modes.

![RBH Code in the terminal](docs/terminal.png)

## Features

- Terminal UI and a browser version (`rbhcode web`)
- Works with Anthropic, OpenAI, Gemini, OpenRouter, DeepSeek, xAI, Mistral, Groq, Ollama, LM Studio, and any OpenAI- or Anthropic-compatible URL
- Built-in tools: files, search, shell, git, tests, web search, images
- MCP servers and skills
- Saved chats you can resume
- Safe by default: files outside your project are blocked

## Screenshots

**Browser version** (`rbhcode web`)

![RBH Code in the browser](docs/web.png)

## Install

Needs Python 3.11 or newer. First, get the code:

```bash
git clone https://github.com/rarebytehub/rbh-code.git
cd rbh-code
```

**Option 1: pipx (recommended).** Run `rbhcode` from any folder. No need to activate anything.

```bash
pipx install .
```

**Option 2: venv.** You must activate it every time you open a new terminal.

```bash
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install .
```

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
