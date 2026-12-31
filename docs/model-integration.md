# Report comparisons and reading models

Open a story’s options and choose **Compare reports**. Dawnfold
looks for earlier coverage in the last 14 days and shows the publisher
excerpts it can compare. On Today, a newer observation of the same report can
appear alongside the printed version. Previous editions retain their original
text and source links.

The comparison works with the model Off, the default for every new reader.
An incomplete, missing or unverified excerpt stays visible with its source
link and an explanation of the evidence gap.

## Optional model setup

Open **Settings → Reading model**. Choose a provider and enter the provider’s
exact model ID. **Test model** sends a short synthetic prompt to the selected
provider. **Save model** applies the configuration.

- **Ollama** uses the service on your device and a downloaded model. Disable
  Ollama cloud features for local-only inference. [Ollama local FAQ](https://docs.ollama.com/faq)
- **DeepSeek**, **OpenAI** and **Anthropic** use their official API endpoints.
  Enter the provider’s API key for the current session. On macOS, you can
  choose **Save this key in macOS Keychain**. A shell or launcher can also supply
  `DAWNFOLD_DEEPSEEK_API_KEY`, `DAWNFOLD_OPENAI_API_KEY` or
  `DAWNFOLD_ANTHROPIC_API_KEY`. Dawnfold checks the session key, Keychain and
  the environment in that order. [DeepSeek model IDs](https://api-docs.deepseek.com/quick_start/pricing/)

## Review source excerpts

1. Open a report comparison with usable source material, then choose
   **Review with model…**. The preview lists the provider, model and exact
   excerpts available for review.
2. Choose the send button labeled with your provider to send that request once. The provider receives public
   headlines and publisher excerpts under request-local IDs. Provider
   retention and account charges follow the provider’s terms.
3. Read the passages selected from the two reports, then use the original
   link with each excerpt to check the wider context. Dawnfold copies the wording
   from the publisher excerpts. A replacement needs changed wording from both
   reports. An addition or removal needs the corresponding passage from its report.
4. Choose **Cancel review** or close the comparison to discard its preview or cancel its result. A canceled,
   expired or failed request leaves the local excerpts available.

Project paths, assistant prompts, notes, reading feedback and library IDs stay
on the device. Model review is a reading action. Selecting stories, refreshing
sources, opening a comparison and exporting an edition run locally.

## Service behavior

The preview freezes the outbound payload and expires after a short interval. A
single confirmation can send it. A change to the relevant evidence, edition or
model invalidates a pending result. Closing the panel prevents a late result
from appearing. A request already sent to a provider may still finish there.

Cloud endpoints are fixed and requests reject redirects. The Ollama connection
uses the loopback address and bypasses system proxies. The gateway bounds
response time, response size and output length. A failure shows the local
comparison and leaves the choice to start another review with the reader.

The model returns request-local reference IDs and a controlled hint. Dawnfold
checks that the IDs belong to the correct report and copies the chosen source
text. The published order and summaries come from the local edition. Credentials
and model responses stay out of backups and portable exports.

## Verification

Run the loopback HTTP tests with synthetic reports and a mocked model transport.

```sh
python3 -m unittest discover -s tests -p 'test_vnext*.py'
```

The suite covers frozen editions, changed observations, exact preview-to-request
matching, single confirmation, cancellation, provider changes, and connected
project permissions after a restore.

For further evaluation, distinguish click data from source-evidence accuracy.
MIND and EB-NeRD provide impression and behavior data. The background-summary
and news timeline projects offer corpora for checking historical coverage. Each
dataset has separate access and usage terms. [MIND](https://msnews.github.io/) ·
[EB-NeRD](https://github.com/jppol-ai/ebnerd-benchmark) ·
[Background summaries](https://github.com/amazon-science/background-summaries) ·
[News timelines](https://github.com/complementizer/news-tls)
