## Why

Clients that display live dictation need a WebSocket dedicated to transcription. The existing upload endpoint handles complete recordings. The Codex Live Voice WebSocket attaches to an existing voice call.

## What Changes

- Add a transcription WebSocket for trusted backends with a registered proxy key.
- Relay the private ChatGPT dictation protocol using an eligible subscription account from the key's pool.
- Document the feature and validate the relay with a simulated upstream.

## Capabilities

### Modified Capabilities

- `realtime-api-compat`: define private streaming dictation.

## Impact

The change uses the existing subscription account pool, key restrictions, egress policy, and WebSocket relay. Base setup requires no additional configuration.
