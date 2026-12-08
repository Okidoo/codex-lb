# Context: model-source audio speech

## Purpose

Operators can serve OpenAI text-to-speech (`POST /v1/audio/speech`) through
codex-lb. A configured OpenAI-compatible model source does the synthesis.

## Decisions

- **Model source only.** ChatGPT subscription accounts have no generic speech
  endpoint. The proxy therefore returns `model_not_found` when no source
  qualifies. It does not try a subscription account.
- **Separate flag.** Speech gets its own `supports_audio_speech` flag. A source
  that transcribes audio may not synthesize it, so the transcription flag is
  not reused.
- **Buffered response.** The proxy reads the whole upstream body, then returns
  it with the upstream content type. Speech output is short, so buffering is
  acceptable.
- **Usage.** Binary audio carries no token usage. An `sse` speech stream
  reports usage in its `speech.audio.done` event. A key with token limits must
  request `stream_format: "sse"`, or the proxy answers `502 usage_unavailable`.

## Example

An operator creates a source with base URL `https://api.openai.com/v1`, an
OpenAI API key, the model `gpt-4o-mini-tts`, and the "Audio speech" capability.
A client then sends:

```bash
curl https://codex.example.com/v1/audio/speech \
  -H "Authorization: Bearer $CODEX_LB_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"gpt-4o-mini-tts","input":"Bonjour","voice":"alloy"}' \
  --output bonjour.mp3
```

## Failure modes

- `404 model_not_found`: no enabled source declares speech for the model.
- `502 usage_unavailable`: a limited key received audio without usage.
- `502 model_source_unreachable`: the source did not answer.
- Upstream HTTP errors pass through with their status and envelope.
