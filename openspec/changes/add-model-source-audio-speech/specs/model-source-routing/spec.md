# model-source-routing Delta

## ADDED Requirements

### Requirement: Model sources declare an audio speech capability

Each model source MUST carry a persisted `supports_audio_speech` boolean
capability flag. The flag MUST default to disabled, so a source created or
migrated without an explicit value MUST NOT be treated as speech-capable. The
model-source create, read, and update contracts MUST expose the flag, and the
stored value MUST survive a round trip through those contracts.

#### Scenario: existing sources default to disabled

- **GIVEN** a model source row that predates the audio speech capability
- **WHEN** the schema migration runs
- **THEN** the source reports `supports_audio_speech` as disabled

#### Scenario: capability round-trips through the API

- **WHEN** a client creates or updates a model source with the audio speech
  capability enabled
- **THEN** reading the source back reports the capability as enabled

### Requirement: Audio speech routes only to capable model sources

The system SHALL expose `POST /v1/audio/speech` and MUST serve it only from an
enabled `openai_compatible` model source that declares the audio speech
capability and has the requested model enabled. Speech requests MUST NOT fall
back to subscription-backed accounts. A source-restricted API key MUST select
only inside its source set.

#### Scenario: no capable source is a model error

- **GIVEN** no enabled model source declares the audio speech capability for
  the requested model
- **WHEN** a client posts to `/v1/audio/speech`
- **THEN** the proxy returns 404 with an OpenAI-format error envelope using
  code `model_not_found`
- **AND** the request is not routed to a subscription-backed account

#### Scenario: capability-marked request is denied before routing

- **WHEN** a request to `/v1/audio/speech` carries the required-capability
  header
- **THEN** the proxy denies it before reading the body or selecting a source

### Requirement: Audio speech forwarding preserves the payload and the audio

Beyond the validated `model` and `input` fields, the proxy MUST forward the
speech payload to the source's `/audio/speech` endpoint verbatim. On success,
the proxy MUST return the upstream body and content type unchanged. Upstream
HTTP errors MUST pass through with their status and error envelope.

#### Scenario: capable source serves the request

- **GIVEN** an enabled model source declaring the audio speech capability with
  the requested model enabled
- **WHEN** a client posts to `/v1/audio/speech` with extra OpenAI fields
- **THEN** the source receives those fields unchanged
- **AND** the client receives the upstream audio bytes and content type

### Requirement: Audio speech usage settles or fails closed

The proxy MUST read token usage from the `speech.audio.done` event when the
source answers with a `text/event-stream` body. A binary audio body MUST be
treated as reporting no usage. When the caller's API key requires usage for
settlement and the source reported none, the proxy MUST fail closed with
`502 usage_unavailable` and MUST release the reservation.

#### Scenario: sse usage settles a limited key

- **GIVEN** an API key with a token limit
- **WHEN** the source answers with an `sse` speech stream whose
  `speech.audio.done` event reports usage
- **THEN** the proxy settles that usage against the key
- **AND** returns the stream body to the client

#### Scenario: binary audio fails closed for a limited key

- **GIVEN** an API key with a token limit
- **WHEN** the source answers with binary audio and no usage
- **THEN** the proxy returns 502 with code `usage_unavailable`
- **AND** no reservation stays in the `reserved` state

### Requirement: Audio speech attempts are logged like other source routes

Every speech attempt dispatched to a model source MUST produce a request-log
entry: `success` on a forwarded response, and `error` on a forwarding, usage,
or settlement failure. The entry MUST carry the upstream status code when the
source returned an HTTP response. A request rejected before source selection
succeeds MUST NOT produce a request-log entry.

#### Scenario: upstream error is logged

- **WHEN** the source answers with an HTTP error
- **THEN** the proxy records an `error` request-log entry with the upstream
  status code

#### Scenario: unknown model is not logged

- **WHEN** no source qualifies for the requested model
- **THEN** the proxy writes no request-log entry
