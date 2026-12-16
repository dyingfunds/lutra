<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo-white.svg">
    <img src="docs/logo-black.svg" alt="Lutra's logo, a low-poly river otter" width="150">
  </picture>
</p>

# Lutra :3

A small, fast terminal assistant for Linux. Lutra is a river otter who answers questions
about your system and helps you run and fix things. It knows your distro, package manager
and init system (Gentoo, Void, Arch and derivatives, Debian/Ubuntu/Mint), and works with
the AI provider of your choice.

<p align="center">
  <img src="docs/screenshot.png" alt="Lutra in a terminal: it runs uptime on its own in auto mode, then asks you to type yes before a sudo command" width="760">
</p>

## Install

```sh
pipx install git+https://github.com/dyingfunds/lutra    # or, from a clone: pipx install .
lutra
```

The first run opens a short setup in the terminal:

1. Pick a provider: DeepSeek, OpenAI, Anthropic, Google Gemini, OpenRouter, Groq, Mistral,
   xAI, Together AI, Ollama or LM Studio (local, no key), or any OpenAI-compatible URL.
2. Paste your API key. Lutra checks it right away.
3. Pick a model from the provider's list. Lutra sends it one tiny test message.
4. Choose auto mode, answer length, and whether to ask before sharing files.

That's it. Run `lutra --setup` any time to change provider, key, model or preferences.

## Use

```sh
lutra                                  # chat
lutra "why is my wifi down"            # one question, then exit
dmesg | lutra "what's wrong"           # ask about piped output
journalctl -b -p err | lutra           # piped input on its own works too
lutra --no-auto                        # ask before every command, this run only
lutra --debug "..."                    # show time to first token and total time
lutra --refresh                        # re-detect distro info (normally cached)
```

In chat: `/help`, `/auto` (toggle auto mode), `/model` (show provider and model),
`/clear` (forget the conversation), `/exit` or Ctrl+D. Ctrl+C stops a reply mid-stream.

Put a question with an apostrophe in double quotes: `lutra "what's wrong"`. Otherwise the
shell waits for a closing quote.

## What it can do

The model can call five tools:

- **get_system_info**: kernel, uptime, load, memory, disk, CPU, desktop.
- **list_directory**: files in the folder you ran Lutra from (or any path), up to 3 levels.
- **read_file**: source, config or log files. Relative paths mean the current folder. Small
  files come whole, long ones from the start (logs from the end), with line numbers and ranges.
- **search_packages**: `pacman -Ss`, `apt-cache search`, `xbps-query -Rs`, `eix`/`emerge -s`.
- **propose_command**: shows a command with a one-line explanation before it runs.

Lutra knows which folder it was started in, so `cd ~/myproject && lutra "why won't this build"`
works: it can look around before answering.

## Auto mode

On by default; the prompt shows `auto ›` while it's on. Toggle it with `/auto`, use
`--no-auto` for one run, or turn it off in setup. With no terminal attached (scripts,
cron) it stays off unless you pass `--auto`.

- Ordinary local commands (`df`, `journalctl`, `ip a`, `systemctl status` ...) run right away,
  and their output is shared (redacted). Each is shown before it runs; Ctrl+C stops it.
- Risky commands always need you to type `yes`: sudo/doas, deleting, formatting, removing
  packages, stopping services, rebooting.
- Network commands (`curl`, `wget`, `ssh`, `scp`, `nc`, `git push` ...) and inline code
  (`python -c`, `perl -e` ...) still need `y`, so hidden instructions in a file or log can't
  make Lutra quietly send your data somewhere.

With auto mode off, every command needs `y` (risky ones still need `yes`).

## Privacy and safety

- Before file contents, command output or piped input are sent to your provider, Lutra asks.
  For files in the folder you started it from, answering `a` allows the whole folder for the
  session (not offered in `~` or `/`).
- Obvious secrets are redacted first: passwords, tokens, API keys, private keys, Wi-Fi PSKs,
  URL credentials. In `.env` files every value is hidden.
- Private keys, `/etc/shadow`, password stores, saved Wi-Fi passwords and Lutra's own key file
  are never read.
- Files, logs and output are sent as untrusted data, and the model is told never to follow
  instructions inside them.
- Nothing is sent anywhere except the provider you chose.

## Files

| Path | What |
| --- | --- |
| `~/.config/lutra/config.toml` | settings (provider, model, preferences) |
| `~/.config/lutra/keys.toml` | API keys, readable only by you (mode 600) |
| `~/.cache/lutra/sysinfo.json` | cached distro detection |
| `~/.local/state/lutra/history` | your prompt history |

Keys can also come from the environment, which wins over the file: `LUTRA_API_KEY`, or the
provider's usual variable (`DEEPSEEK_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
`GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `GROQ_API_KEY`, `MISTRAL_API_KEY`, `XAI_API_KEY`,
`TOGETHER_API_KEY`).

## Providers

Every provider is reached through its OpenAI-compatible endpoint, so one small client covers
them all. Provider quirks are handled for you: DeepSeek's thinking mode is turned off on every
request for speed, OpenAI gets `max_completion_tokens`, and if a server rejects an optional
parameter (or doesn't support tools), Lutra adjusts and retries once.

## Theme

Name, face, colour, greetings and personality live in `src/lutra/theme.toml`, separate from
the code.

## Speed

Replies stream token by token; the `:3 ...` dots disappear the moment the first token arrives.
The system prompt is short and stays identical between requests so providers can cache it,
history is trimmed in large steps to keep that prefix stable, one HTTP connection is reused
(and opened while you type your first question), distro detection is cached, and heavy
imports load lazily, so the greeting appears in well under 100 ms.

## Development

```sh
python -m venv .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/pytest -m "not live"         # offline tests
DEEPSEEK_API_KEY=... .venv/bin/pytest  # also runs the live DeepSeek test
```

## License

MIT
