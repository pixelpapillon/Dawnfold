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

## Read your first edition

Try the browser reader from a checkout with **Python 3.11+**. The reader uses the Python standard library. You can start with the built-in feeds and skip account setup.

```sh
git clone https://github.com/pixelpapillon/Dawnfold.git
cd Dawnfold
python3 -m patchcue sidebar
```

Open [today's paper](http://127.0.0.1:8765/) and keep the terminal running while you read. On Windows, use `py -3` in place of `python3`.

| Where you read | How to start |
| --- | --- |
| **macOS** | [Build the AppKit sidebar](platforms/macos/README.md) with macOS 14+, Swift 6.4 and Python 3.11+. Run `bash platforms/macos/build.sh`, then `open platforms/macos/build/Dawnfold.app`. |
| **Windows** | [Download the x64 test build](https://github.com/pixelpapillon/Dawnfold/releases/tag/v0.4.0) or run `dotnet run --project desktop` with the .NET 10 SDK, WebView2 and Python 3.11+. |
| **Linux** | Run `python3 platforms/linux/patchcue-news` to open the local browser reader. [Launcher guide](platforms/linux/README.md) |
| **Phone** | Export the edition as JSON and open it in the [offline phone reader](docs/mobile-reader.md). |

For edition review and DeepSeek, build from **main**.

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

The Mac and Windows sidebars share the same reader in WKWebView and WebView2. The browser, command line and phone export all use that edition. [Architecture](docs/architecture.md) · [Security and data handling](SECURITY.md)

## Take it with you

Choose **Download offline summaries** for a printable HTML copy. For a portable edition, use **Settings → Take today's edition with you**. The [DshGo plugin](integrations/dsh-go/dawnfold-today/README.md) can also display a local or exported edition.

Install the CLI with `python3 -m pip install .` and read the cached edition from a terminal or an MCP client.

```sh
dawnfold today
dawnfold today --json
python3 -m patchcue.mcp
```

[Scheduled editions](deploy/README.md) · [Earlier PatchCue commands](docs/legacy-cli.md)

## Development

```sh
python3 -m unittest discover -s tests -v
```

[Contributing](CONTRIBUTING.md) · [Roadmap](docs/roadmap.md) · [MIT license](LICENSE)
