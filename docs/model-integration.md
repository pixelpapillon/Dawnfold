# Reading models

Dawnfold's standard edition uses local selection rules, publisher summaries and
local reading feedback. The reading model is an optional provider for single-story
briefs. It starts Off. Feed collection, recommendation, and saved editions work
with the model off or unavailable.

## Setup

Open **Settings → Reading model**. Choose a provider, enter the exact model ID,
and pick the brief language. **Test model** makes one inference request using
synthetic text. **Save model** applies the settings. A failed test is separate
from saving the profile.

- **Ollama** uses the Ollama service on this computer and a downloaded model.
  Disable cloud features in Ollama for local-only inference. Dawnfold does not
  download or start models. See [the Ollama local FAQ](https://docs.ollama.com/faq).
- **OpenAI** and **Anthropic** use their official API endpoints. A key entered in
  the UI stays in the running Dawnfold service's memory. A shell or launcher can
  alternatively supply `DAWNFOLD_OPENAI_API_KEY` or
  `DAWNFOLD_ANTHROPIC_API_KEY` to that process. The UI's session key takes
  precedence. A connected coding assistant does not grant model API access.

Open an article's options, select **AI reading brief**, and choose to generate.
For a cloud provider, the button names the recipient before sending the public
headline and publisher summary. A brief identifies its model and source scope.
Provider data retention and account charges follow that provider's terms.

## Implementation boundaries

- `model_settings.py` validates provider, model ID, and brief language. It builds
  the probe and article inputs from separate allowlists. Only the preferences
  are stored in the database. Keys and generated briefs stay out of exports and
  backups. The selected article has no access to tool calls or private context.
- `model_gateway.py` maps the task to Ollama Chat, OpenAI Chat Completions, or
  Anthropic Messages. Endpoints are fixed, redirects are rejected, and the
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

## Recommendation experiments

If briefs show enough reader value to justify model-assisted selection, use a
small shortlist of ordinary candidates. Keep its outputs in evaluation until
held-out feedback, coverage and source diversity justify an opt-in release.
The selector should accept only known candidate IDs and a bounded score delta.
The host must still enforce six stories, world and discovery slots, dedup,
mutes, and snapshot stability. Track costs, latency, rate limits, missing
evidence, and fallback behavior in the evaluation as separate measures.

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
