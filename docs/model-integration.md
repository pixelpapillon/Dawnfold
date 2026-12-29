# Reading models

Dawnfold's standard edition uses local selection rules, publisher summaries and
local reading feedback. The reading model is an optional provider for single-story
briefs and on-demand edition reviews. It starts Off. Feed collection, recommendation, and saved editions work
with the model off or unavailable.

## Setup

Open **Settings → Reading model**. Choose a provider, enter the exact model ID,
and pick the brief language. **Test model** makes one inference request using
synthetic text. **Save model** applies the settings. A failed test is separate
from saving the profile.

- **Ollama** uses the Ollama service on this computer and a downloaded model.
  Disable cloud features in Ollama for local-only inference. Dawnfold does not
  download or start models. See [the Ollama local FAQ](https://docs.ollama.com/faq).
- **DeepSeek**, **OpenAI** and **Anthropic** use their official API endpoints. A key entered in
  the UI stays in the running Dawnfold service's memory. A shell or launcher can
  alternatively supply `DAWNFOLD_DEEPSEEK_API_KEY`, `DAWNFOLD_OPENAI_API_KEY` or
  `DAWNFOLD_ANTHROPIC_API_KEY` to that process. The UI's session key takes
  precedence. A connected coding assistant does not grant model API access.

Open an article's options, select **AI reading brief**, and choose to generate.
For a cloud provider, the button names the recipient before sending the public
headline and publisher summary. A brief identifies its model and source scope.
Provider data retention and account charges follow that provider's terms.

**DeepSeek** defaults to `deepseek-flash`. Choose `deepseek-v4-pro` to use Pro.
Both use the official chat endpoint with thinking disabled and JSON mode for
edition review. See [model IDs](https://api-docs.deepseek.com/quick_start/pricing/)
and [JSON output](https://api-docs.deepseek.com/guides/json_mode/).

## Reviewing a published edition

Open **Today → Review edition…** and confirm the provider. One request covers
up to six visible stories. It includes request-local IDs, headlines and publisher
excerpts, plus at most one related report from the preceding 14 days per story.
The service resolves the visible IDs and checks the model profile before sending.
Project paths, assistant prompts, reader notes, feedback and local IDs stay local.
A provider failure leaves the published edition available.

Expand **Sources** to compare the brief with the original text. Scores describe
public importance on a 0–10 scale. Local validation checks IDs, score bounds,
quoted substrings and numeric tokens. It cannot establish semantic entailment.
Background is a dated excerpt from an earlier publisher summary with a local
source link. Weak matches and unverifiable passages are omitted. Each missing
brief falls back to its publisher summary.

A difference of three points or more can suggest one adjacent swap between
ordinary reading or general-news articles. World, discovery, keyword, project,
recurring, followed and tracked stories stay in their positions. Only **Apply
suggested order** commits the new revision. The service stores the proposed
order in memory, checks the edition and provider again and consumes the proposal
once. The publication timestamp is preserved. No generated text or scores are
written to the edition, backups or portable exports.

## Implementation boundaries

- `model_settings.py` validates provider, model ID, and brief language. It builds
  the probe and article inputs from separate allowlists. Only the preferences
  are stored in the database. Keys and generated briefs stay out of exports and
  backups. The selected article has no access to tool calls or private context.
- `model_gateway.py` maps the task to Ollama Chat, DeepSeek or OpenAI Chat
  Completions, or Anthropic Messages. Endpoints are fixed, redirects are rejected, and the
  local transport bypasses system proxies. The gateway uses bounded text,
  response bytes and request timeouts. It returns a safe diagnostic on errors,
  and does not automatically retry or switch providers.
- The loopback service accepts only its normal same-origin JSON writes and lets
  one inference request run per service at a time. It resolves article IDs
  server-side. Selecting a provider, loading a page, refreshing a feed, reading
  a snapshot, and exporting a portable edition issue no inference requests.
- The article options keep publisher text separate from AI output. A failed or
  disabled provider leaves the local article and edition readable. Cloud opt-in
  is per brief. A model profile from another window must be reloaded.

## Evaluation

Run `python3 -m unittest tests.test_editorial_corpus tests.test_editorial_api
tests.test_editorial_replay tests.test_event_links` for synthetic, offline
tests. These cover two 14-day readers, shuffled candidate pools, historical
evidence, bilingual summaries, conflicts, private context, malformed output,
provider changes and simultaneous confirmations. The DSH import preview uses
only appended human messages. Epoch milliseconds are converted to seconds for
recent-day and direction counts. A preview changes no subscriptions.

For ranking research, [MIND](https://msnews.github.io/) provides impression
and click labels, and [EB-NeRD](https://github.com/jppol-ai/ebnerd-benchmark)
adds behavior and article metadata. For evaluating contextual excerpts, see
[background summaries](https://github.com/amazon-science/background-summaries)
and [news timelines](https://github.com/complementizer/news-tls).
These datasets are separate from the synthetic tests and require their own
access and usage terms. Click metrics and quote matching measure different
properties. Neither gives an estimate of reader satisfaction on its own.

Horizon separates provider configuration from editorial profiles.
Readwise and NewsBlur provide article-level AI actions. OpenCode and Codex
separate provider identity from project scope. Google and Meta describe
multi-stage recommendation, where application rules can cap the influence of
one scoring stage.

- [Horizon processing profiles](https://github.com/Thysrael/Horizon/blob/main/docs/profiles.md)
- [NewsBlur Ask AI](https://blog.newsblur.com/2026/01/16/ask-ai/)
- [Readwise Ghostreader](https://docs.readwise.io/reader/guides/ghostreader/overview)
- [OpenCode providers](https://opencode.ai/docs/providers/)
- [Codex configuration](https://learn.chatgpt.com/docs/config-file/config-reference)
- [Google recommendation stages](https://developers.google.com/machine-learning/recommendation/overview/types)
- [Meta Instagram Explore](https://engineering.fb.com/2023/08/09/ml-applications/scaling-instagram-explore-recommendations-system/)
