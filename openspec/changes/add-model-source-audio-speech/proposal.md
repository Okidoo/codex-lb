## Why

OpenAI clients call `POST /v1/audio/speech` for text-to-speech. codex-lb has
no such route, so the proxy answers `405`. ChatGPT subscription accounts expose
no generic speech endpoint, so only an OpenAI-compatible model source can serve
this traffic. Model sources already gate chat, responses, audio transcriptions
and embeddings with capability flags. Speech needs the same flag.

## What Changes

- Add a persisted `supports_audio_speech` capability flag to model sources.
  The flag defaults to disabled, so existing sources keep their behavior.
- Expose the flag through the model-source create/read/update API contracts
  and the dashboard model-source form.
- Add `POST /v1/audio/speech`. The proxy routes it only to an enabled source
  that declares the speech capability for the requested model.
- Return `model_not_found` when no source qualifies. Speech never falls back
  to subscription accounts.
- Return the upstream audio bytes and content type unchanged.
- Read token usage from the `speech.audio.done` event of an `sse` speech
  stream. Fail closed with `usage_unavailable` when a limited API key needs
  usage and the source reported none.
- Record request logs with the same rules as the other model-source routes.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: the speech capability flag, its routing rule, and
  the `/v1/audio/speech` request and accounting contract.

## Impact

The change adds one boolean column with a `false` server default, one proxy
route, one forwarding helper and one repository lookup. It adds no setting and
no dependency. Sources that do not opt in are unaffected.
