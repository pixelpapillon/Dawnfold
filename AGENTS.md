# Installing Dawnfold for a reader

Follow this guide when someone asks you to install the Mac app. For source changes, see [CONTRIBUTING.md](CONTRIBUTING.md).

- Check `uname -m`, `sw_vers -productVersion`, and `xcode-select -p`. The bundled installer needs Apple Silicon, macOS 14+ and Swift 6.4. If Apple tools are absent, offer the system installer and wait for completion.
- Check both Applications folders and whether Dawnfold is already running. If it is installed, offer to open the existing copy. Ask before upgrading. Keep the user's reading database intact.
- For a new install, use `bash platforms/macos/install.sh` from the tagged checkout described in the [README](README.md). The script downloads a pinned Python distribution, checks its digest, builds a local app, installs it without administrator privileges and opens it.
- Check `curl -fsS http://127.0.0.1:8765/api/health` for `{"service":"patchcue-news"}`. The paper can still be fetching its first stories. Report the app path and whether the service is running.
- Ask the reader whether to connect **Codex, Claude Code or OpenCode**. Ask for a specific project folder and whether its topics should influence Today. Guide the reader to **Settings → Connected assistants & projects**. Only the reader's explicit choice authorizes a connection. Do not scan for histories, guess a project or enable personalization by default.
- Independently ask whether to configure **Ollama, DeepSeek, OpenAI or Anthropic**, or leave the model off. Guide the reader to **Settings → Reading model**. Let the reader enter any key directly in the app. Do not ask for a key in chat, read another application's credentials or make a paid test request on the reader's behalf.
- When the reader skips both choices, the default edition works with local reading feedback. Do not change Gatekeeper settings or remove quarantine attributes.
