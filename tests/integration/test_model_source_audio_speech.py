from __future__ import annotations

import json

import pytest
from aiohttp import web
from sqlalchemy import select

from app.db.models import ApiKeyUsageReservation, RequestLog
from app.db.session import SessionLocal
from app.modules.api_keys.repository import ApiKeysRepository
from tests.integration.model_source_helpers import (
    _create_model_source,
    _enable_api_key_auth,
    _free_port,
    stub_source_upstreams,
)

pytestmark = pytest.mark.integration

_AUDIO_BYTES = b"ID3\x04\x00fake-mp3-audio"


@pytest.fixture
async def source_upstream():
    async with stub_source_upstreams() as start:
        yield start


async def _create_key(async_client, name: str, source_id: str, *, limited: bool = False) -> tuple[str, str]:
    body: dict[str, object] = {"name": name, "assignedSourceIds": [source_id]}
    if limited:
        body["limits"] = [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1_000}]
    created = await async_client.post("/api/api-keys/", json=body)
    assert created.status_code == 200
    return created.json()["key"], created.json()["id"]


@pytest.mark.asyncio
async def test_source_audio_speech_returns_audio_and_passes_payload(async_client, source_upstream) -> None:
    await _enable_api_key_auth(async_client)
    captured: dict[str, object] = {}
    model = "gpt-4o-mini-tts"

    async def speak(request: web.Request) -> web.Response:
        captured["path"] = request.path
        captured["authorization"] = request.headers.get("authorization")
        captured["payload"] = await request.json()
        return web.Response(body=_AUDIO_BYTES, content_type="audio/mpeg")

    base_url = await source_upstream(speak)
    source_id = await _create_model_source(
        async_client,
        name="speaker",
        model=model,
        base_url=base_url,
        supports_audio_speech=True,
    )
    key, _key_id = await _create_key(async_client, "speech-source-key", source_id)

    response = await async_client.post(
        "/v1/audio/speech",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": model,
            "input": "Bonjour",
            "voice": "alloy",
            "response_format": "mp3",
            "instructions": "Parle lentement.",
        },
    )

    assert response.status_code == 200
    assert response.content == _AUDIO_BYTES
    assert response.headers["content-type"] == "audio/mpeg"
    assert captured["path"] == "/v1/audio/speech"
    assert captured["authorization"] == "Bearer token-speaker"
    # Extra OpenAI params pass through verbatim.
    assert captured["payload"] == {
        "model": model,
        "input": "Bonjour",
        "voice": "alloy",
        "response_format": "mp3",
        "instructions": "Parle lentement.",
    }

    async with SessionLocal() as session:
        result = await session.execute(select(RequestLog).where(RequestLog.model == model))
        log = result.scalar_one()
        assert log.account_id is None
        assert log.model_source_id == source_id
        assert log.source == "model_source"
        assert log.status == "success"


@pytest.mark.asyncio
async def test_source_audio_speech_sse_usage_settles_limited_key(async_client, source_upstream) -> None:
    await _enable_api_key_auth(async_client)
    model = "sse-tts"
    events = [
        {"type": "speech.audio.delta", "audio": "AAAA"},
        {"type": "speech.audio.done", "usage": {"input_tokens": 14, "output_tokens": 101, "total_tokens": 115}},
    ]
    sse_body = "".join(f"data: {json.dumps(event)}\n\n" for event in events).encode()

    async def speak(_request: web.Request) -> web.Response:
        return web.Response(body=sse_body, content_type="text/event-stream")

    base_url = await source_upstream(speak)
    source_id = await _create_model_source(
        async_client,
        name="sse-speaker",
        model=model,
        base_url=base_url,
        supports_audio_speech=True,
    )
    key, key_id = await _create_key(async_client, "speech-sse-key", source_id, limited=True)

    response = await async_client.post(
        "/v1/audio/speech",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": model, "input": "Bonjour", "voice": "alloy", "stream_format": "sse"},
    )

    assert response.status_code == 200
    assert response.content == sse_body
    assert response.headers["content-type"].startswith("text/event-stream")

    async with SessionLocal() as session:
        limits = await ApiKeysRepository(session).get_limits_by_key(key_id)
        assert limits[0].current_value == 115
        reservations = await session.execute(
            select(ApiKeyUsageReservation).where(ApiKeyUsageReservation.status == "reserved")
        )
        assert reservations.scalars().all() == []
        result = await session.execute(select(RequestLog).where(RequestLog.model == model))
        log = result.scalar_one()
        assert log.input_tokens == 14
        assert log.output_tokens == 101
        assert log.status == "success"


@pytest.mark.asyncio
async def test_source_audio_speech_binary_fails_closed_for_limited_key(async_client, source_upstream) -> None:
    await _enable_api_key_auth(async_client)
    model = "binary-tts"

    async def speak(_request: web.Request) -> web.Response:
        return web.Response(body=_AUDIO_BYTES, content_type="audio/mpeg")

    base_url = await source_upstream(speak)
    source_id = await _create_model_source(
        async_client,
        name="binary-speaker",
        model=model,
        base_url=base_url,
        supports_audio_speech=True,
    )
    key, _key_id = await _create_key(async_client, "speech-limited-key", source_id, limited=True)

    response = await async_client.post(
        "/v1/audio/speech",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": model, "input": "Bonjour", "voice": "alloy"},
    )

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "usage_unavailable"
    async with SessionLocal() as session:
        reservations = await session.execute(
            select(ApiKeyUsageReservation).where(ApiKeyUsageReservation.status == "reserved")
        )
        assert reservations.scalars().all() == []


@pytest.mark.asyncio
async def test_source_audio_speech_unknown_model_returns_model_not_found(async_client) -> None:
    await _enable_api_key_auth(async_client)
    created = await async_client.post("/api/api-keys/", json={"name": "speech-404-key"})
    assert created.status_code == 200
    key = created.json()["key"]

    response = await async_client.post(
        "/v1/audio/speech",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": "no-such-tts", "input": "Bonjour", "voice": "alloy"},
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "model_not_found"
    async with SessionLocal() as session:
        result = await session.execute(select(RequestLog).where(RequestLog.model == "no-such-tts"))
        assert result.scalars().all() == []


@pytest.mark.asyncio
async def test_source_audio_speech_requires_speech_capability(async_client, source_upstream) -> None:
    await _enable_api_key_auth(async_client)
    model = "chat-only-model"

    async def never_called(_request: web.Request) -> web.Response:
        pytest.fail("a source without the speech capability must not receive speech requests")

    base_url = await source_upstream(never_called)
    source_id = await _create_model_source(async_client, name="chat-only", model=model, base_url=base_url)
    key, _key_id = await _create_key(async_client, "speech-capability-key", source_id)

    response = await async_client.post(
        "/v1/audio/speech",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": model, "input": "Bonjour", "voice": "alloy"},
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "model_not_found"


@pytest.mark.asyncio
async def test_source_audio_speech_upstream_error_passes_through_and_logs(async_client, source_upstream) -> None:
    await _enable_api_key_auth(async_client)
    model = "broken-tts"

    async def speak(_request: web.Request) -> web.Response:
        return web.json_response({"error": {"message": "voice exploded", "type": "invalid_request_error"}}, status=400)

    base_url = await source_upstream(speak)
    source_id = await _create_model_source(
        async_client,
        name="broken-speaker",
        model=model,
        base_url=base_url,
        supports_audio_speech=True,
    )
    key, _key_id = await _create_key(async_client, "speech-error-key", source_id)

    response = await async_client.post(
        "/v1/audio/speech",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": model, "input": "Bonjour", "voice": "nope"},
    )

    assert response.status_code == 400
    assert "voice exploded" in response.json()["error"]["message"]
    async with SessionLocal() as session:
        result = await session.execute(select(RequestLog).where(RequestLog.model == model))
        log = result.scalar_one()
        assert log.status == "error"
        assert log.model_source_id == source_id
        assert log.upstream_status_code == 400


@pytest.mark.asyncio
async def test_source_audio_speech_transport_failure_returns_unreachable(async_client) -> None:
    await _enable_api_key_auth(async_client)
    model = "unreachable-tts"
    source_id = await _create_model_source(
        async_client,
        name="unreachable-speaker",
        model=model,
        base_url=f"http://127.0.0.1:{_free_port()}/v1",
        supports_audio_speech=True,
    )
    key, _key_id = await _create_key(async_client, "speech-unreachable-key", source_id)

    response = await async_client.post(
        "/v1/audio/speech",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": model, "input": "Bonjour", "voice": "alloy"},
    )

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "model_source_unreachable"
