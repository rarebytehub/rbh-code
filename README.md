# RBH Code

A modular AI coding agent for your terminal, by [Rare Byte Hub](https://rarebytehub.com).

It reads your project, edits files, runs commands and tests, and searches the web. You stay in control with permission modes.

## Features

- Terminal UI, plus a browser version (`rbhcode web`)
- Works with Anthropic, OpenAI, Gemini, OpenRouter, DeepSeek, xAI, Mistral, Groq, Ollama, LM Studio, and any OpenAI- or Anthropic-compatible URL
- Built-in tools: files, search, shell, git, tests, web search and fetch, images
- MCP servers and skills support
- Saved chats you can resume
- Safe by default: files outside your project are blocked

## Install

Needs Python 3.11 or newer.

```bash
pip install .
```

## Quick start

Set an API key for your provider, then run `rbhcode` inside your project:

```bash
export ANTHROPIC_API_KEY="your-key"
rbhcode
```

Other ways to run it:

```bash
rbhcode "fix the failing test"      # start with a prompt
rbhcode -p "explain this repo"      # one prompt, then exit
rbhcode web                         # open in the browser
rbhcode -c                          # continue the last chat
rbhcode provider list               # manage providers
```

Use `rbhcode --help` to see all options.

## Permission modes

Pick one with `--mode`:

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

MIT. See [LICENSE](LICENSE). Bundled third-party files are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
