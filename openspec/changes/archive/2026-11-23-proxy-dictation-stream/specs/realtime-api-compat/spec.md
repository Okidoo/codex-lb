## ADDED Requirements

### Requirement: Private dictation streams through one subscription account

`WS /backend-api/dictation/stream` and its trailing-slash form MUST require a registered proxy key and apply the subscription transcription model allowlist and request-limit checks before selecting an account. The proxy MUST select one eligible account within the key's scope, hold its stream lease while connected, and use the account's resolved egress route. It MUST connect to the fixed ChatGPT dictation service over TLS, reject upstream redirects, and use only credentials obtained for the selected account. The downstream may offer the `chatgpt-dictation` subprotocol. The proxy MUST NOT reflect a credential-bearing subprotocol or relay the downstream key, arbitrary negotiation headers, or query parameters upstream. It MUST relay bounded text and binary frames bidirectionally, close both peers, and release the stream lease and key reservation on completion, failure, or cancellation. Transcripts, audio, credentials, and upstream denial details MUST NOT appear in proxy diagnostics or archives.

#### Scenario: A scoped key streams live audio

- **GIVEN** a registered key allowed to transcribe and a reachable eligible account
- **WHEN** a trusted client opens the dictation WebSocket and sends audio frames
- **THEN** the proxy relays the frames to the selected account and returns upstream text as it arrives
- **AND** it releases the account lease and key reservation once the session ends

#### Scenario: Authentication or upstream negotiation fails

- **WHEN** the client has no eligible key, the account pool is unavailable, or the upstream rejects the connection
- **THEN** the proxy returns an HTTP handshake denial and does not send audio or credentials to another account or host
