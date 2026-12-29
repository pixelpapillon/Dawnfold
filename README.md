# Dawnfold

**A personal newspaper that opens from the edge of your screen.**

Click the little paper tab to unfold today's edition. Read six stories over coffee, open the originals that catch your eye, and jot down a note at the bottom. Press **Esc** to tuck the paper away. The sidebar remembers where you stopped.

<p align="center">
  <img src="docs/images/tab.webp" width="36" alt="The collapsed Dawnfold tab on the right edge of the desktop">
  &nbsp;
  <img src="docs/images/receipt.webp" width="332" alt="The macOS sidebar in Receipt, with a coffee cup masthead, numbered stories and a reason for each pick">
  &nbsp;
  <img src="docs/images/editorial.webp" width="332" alt="The same edition in Editorial, with a serif headline and red section labels">
</p>

<p align="center"><sub>A sample edition in the macOS sidebar, shown in Receipt and Editorial.</sub></p>

## Install on Mac

[**Download Dawnfold for Apple Silicon**](https://github.com/pixelpapillon/Dawnfold/releases/download/v0.5.0-mac.1/Dawnfold-macOS-AppleSilicon.dmg) · [Release notes and checksum](https://github.com/pixelpapillon/Dawnfold/releases/tag/v0.5.0-mac.1)

On macOS 14 or later, open the disk image, drag **Dawnfold** into **Applications**, then open it. The app includes Python. This preview uses a local signature. If macOS blocks the download, use the local build below.

### Installing with an AI assistant

Ask your assistant to **install Dawnfold on this Mac and walk me through the choices**. The assistant can follow these steps directly.

1. Check for Apple Silicon, macOS 14+ and Apple's command line tools. If Dawnfold is already installed, open it and ask before replacing anything.
2. On a new installation, run the commands below. The installer verifies the bundled runtime, builds the app in a temporary directory, installs it in the user's Applications folder and opens it.
3. Ask **“Would you like to connect Codex, Claude Code or OpenCode? Which project folder?”** Leave it off by default. Only connect the exact folder the reader selects. Ask separately whether those topics should shape Today.
4. Ask **“Would you like to configure a reading model now, or start with the daily paper?”** Offer Ollama or a supported API. Let the reader enter any API key in the app. Do not request a key in chat or reuse an assistant's credentials.

```sh
git clone --depth 1 --branch v0.5.0-mac.1 https://github.com/pixelpapillon/Dawnfold.git
cd Dawnfold
bash platforms/macos/install.sh
```

**Read today's paper** starts with public feeds and local reading feedback. You can make both choices later in Settings. [Mac installation guide](platforms/macos/README.md) · [Assistant instructions](AGENTS.md)

## What goes into the paper?

Imagine you follow astronomy. The first story might be about a telescope. The next could be a railway reopening on the other side of the world. Then you find a library that lends seeds. The little **Why this story** line tells you how each one made the cut.

- **Choose your interests.** Follow a topic, add a phrase or mute a subject.
  The default edition makes room for two world stories and one discovery when
  the feeds have enough material. Drag **Exploration** to preview up to three
  discoveries before saving.
- **Teach it by reading.** Opening an original, saving a story and skipping one
  shape future editions. A save carries more weight than a read. The influence
  fades over 90 days.
- **Follow a story over time.** Pick **Track this story** from the ··· menu.
  When a later report looks related, Dawnfold links back to the earlier one.
  Search your local archive or revisit the last 60 days under **Past editions**.
- **Set the type.** Choose Receipt, Editorial, Terminal, Quiet or Workspace.
  Each theme remembers whether you prefer headlines first or full summaries.

## Bring a project into the mix

If you're building a search tool, your recent work can help Dawnfold pick a story about retrieval. Go to **Settings → Connected assistants & projects**, choose a folder for **Codex**, **Claude Code** or **OpenCode**, then enable **Use project and recurring topics in Today**.

Dawnfold keeps topic signals on your device. Pause a project while you take a break, mark it complete when you ship, or disconnect it to clear its signals. You can also paste your own messages or import a **DeepSeek Harness** `session.v4.jsonl` file and choose which suggested topics to follow.

## Ask for a second reading

In **Settings → Reading model**, choose **Ollama**, **DeepSeek**, **OpenAI** or **Anthropic**. Test the connection with a sample and pick English or Simplified Chinese for the briefs. For DeepSeek, start with `deepseek-flash`.

Open a single story's **AI reading brief** or choose **Review edition…** in Today. The review pairs a short brief and a public importance score with an excerpt you can check against the source. When a related report is available from the past two weeks, you can open its dated source alongside today's story.

Cloud requests need your confirmation. Dawnfold sends public headlines and summary excerpts. Your notes, reading history and project conversations stay local. A proposed change to the order takes effect only if you approve it. [Model setup and review rules](docs/model-integration.md)

## How it works

The local Python service collects RSS and Atom feeds, groups overlapping coverage and stores articles in SQLite. The [selector](patchcue/selection.py) uses your preferences and local signals to put together a daily edition. Background refreshes can fill a gap without moving the stories you've already seen. The [editorial pass](patchcue/editorial.py) runs on the published edition when you ask for it.

The Mac sidebar uses AppKit and WKWebView. The browser, command line and phone export all use that edition. [Architecture](docs/architecture.md) · [Security and data handling](SECURITY.md)

## Take it with you

Choose **Download offline summaries** for a printable HTML copy. For a portable edition, use **Settings → Take today's edition with you**. The [DshGo plugin](integrations/dsh-go/dawnfold-today/README.md) can also display a local or exported edition.

Install the CLI with `python3 -m pip install .` and read the cached edition from a terminal or an MCP client.

```sh
dawnfold today
dawnfold today --json
python3 -m patchcue.mcp
```

[Scheduled editions](deploy/README.md) · [Earlier PatchCue commands](docs/legacy-cli.md)

## Other ways to read

For a browser session, run `python3 -m patchcue sidebar` with Python 3.11+ and open [the local reader](http://127.0.0.1:8765/). Earlier desktop previews are available for [Windows](https://github.com/pixelpapillon/Dawnfold/releases/tag/v0.4.0) and [Linux](platforms/linux/README.md).

## Development

```sh
python3 -m unittest discover -s tests -v
```

[Contributing](CONTRIBUTING.md) · [Roadmap](docs/roadmap.md) · [MIT license](LICENSE)
