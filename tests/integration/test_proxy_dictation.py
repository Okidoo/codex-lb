from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

import app.core.clients.proxy_websocket as connector
import app.modules.proxy._service.realtime_live as live_service
import app.modules.proxy.api as proxy_api
from app.core.auth import generate_unique_account_id
from app.core.clients.proxy import ProxyResponseError
from app.core.clients.proxy_websocket import UpstreamWebSocketMessage
from app.modules.proxy.load_balancer import LoadBalancer
from tests.integration.test_proxy_realtime_live import _auth_json

pytestmark = pytest.mark.integration

_DICTATION_PATH = "/backend-api/dictation/stream"


def _make_key(client: TestClient, **options) -> str:
    response = client.post("/api/api-keys/", json={"name": "dictation", **options})
    assert response.status_code == 200, response.text
    return response.json()["key"]


def _import_account(client: TestClient, account_id: str) -> str:
    email = f"{account_id}@example.com"
    auth = _auth_json(account_id, email)
    tokens = auth["tokens"]
    assert isinstance(tokens, dict)
    tokens["accessToken"] = f"access-token-for-{account_id}"
    imported = client.post(
        "/api/accounts/import",
        files={"auth_json": ("auth.json", json.dumps(auth), "application/json")},
    )
    assert imported.status_code == 200, imported.text
    return generate_unique_account_id(account_id, email)


class _DictationUpstream:
    def __init__(self, subprotocol: str = "chatgpt-dictation") -> None:
        self.messages: asyncio.Queue[UpstreamWebSocketMessage] = asyncio.Queue()
        self.messages.put_nowait(UpstreamWebSocketMessage(kind="text", text='{"type":"ready"}'))
        self.subprotocol = subprotocol
        self.audio: list[bytes] = []
        self.commands: list[str] = []
        self.closed = 0

    async def send_bytes(self, data: bytes) -> None:
        self.audio.append(data)
        self.messages.put_nowait(UpstreamWebSocketMessage(kind="text", text='{"type":"transcript.delta"}'))

    async def send_text(self, text: str) -> None:
        self.commands.append(text)
        if json.loads(text)["type"] == "audio.append":
            self.messages.put_nowait(UpstreamWebSocketMessage(kind="text", text='{"type":"transcript.segment"}'))
        else:
            self.messages.put_nowait(UpstreamWebSocketMessage(kind="close", close_code=1000))

    async def receive(self) -> UpstreamWebSocketMessage:
        return await self.messages.get()

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed += 1

    def response_header(self, name: str) -> str | None:
        return self.subprotocol if name.lower() == "sec-websocket-protocol" else None


@pytest.mark.parametrize("path", [_DICTATION_PATH, _DICTATION_PATH + "/"])
def test_dictation_requires_a_registered_key_even_when_default_auth_is_off(app_instance, path):
    with TestClient(app_instance, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        for headers in ({}, {"Authorization": "Bearer unknown"}):
            with pytest.raises(WebSocketDenialResponse) as denied:
                with client.websocket_connect(path, headers=headers):
                    pytest.fail("unregistered caller accepted")
            assert denied.value.status_code == 401
            assert denied.value.json()["error"]["code"] == "invalid_api_key"


def test_dictation_honors_the_key_model_allowlist(app_instance):
    with TestClient(app_instance, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        key = _make_key(client, allowedModels=["gpt-5"])
        with pytest.raises(WebSocketDenialResponse) as denied:
            with client.websocket_connect(_DICTATION_PATH, headers={"Authorization": f"Bearer {key}"}):
                pytest.fail("key without transcription scope accepted")
        assert denied.value.status_code == 403
        assert denied.value.json()["error"]["code"] == "model_not_allowed"


@pytest.mark.parametrize("selected_protocol", ["chatgpt-dictation", "openai-bearer.private-upstream-token"])
def test_dictation_relays_audio_with_one_scoped_lease_and_releases_resources(
    app_instance, monkeypatch, selected_protocol
):
    open_calls = []
    released_leases = []
    released_reservations = []
    upstream = _DictationUpstream(selected_protocol)
    expected_reservation = SimpleNamespace(reservation_id="dictation-reservation")
    original_release = LoadBalancer.release_account_lease

    async def fake_reserve(api_key, *, request_model, request_service_tier):
        assert api_key.account_assignment_scope_enabled
        assert request_model == "gpt-4o-transcribe"
        return expected_reservation

    async def record_reservation_release(reservation):
        released_reservations.append(reservation)

    async def record_lease_release(self, lease):
        released_leases.append(lease)
        await original_release(self, lease)

    async def open_dictation(access_token, *, route, timeout_seconds):
        assert timeout_seconds > 0
        open_calls.append((access_token, route))
        return upstream

    monkeypatch.setattr(proxy_api, "_enforce_request_limits", fake_reserve)
    monkeypatch.setattr(proxy_api, "_release_reservation", record_reservation_release)
    monkeypatch.setattr(LoadBalancer, "release_account_lease", record_lease_release)
    monkeypatch.setattr(live_service, "connect_dictation_websocket", open_dictation)

    with TestClient(app_instance, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        _import_account(client, "acc-dictation-excluded")
        account_id = _import_account(client, "acc-dictation-owner")
        key = _make_key(client, assignedAccountIds=[account_id])
        header = {"Authorization": f"Bearer {key}"}
        if selected_protocol == "chatgpt-dictation":
            with client.websocket_connect(_DICTATION_PATH, headers=header, subprotocols=[selected_protocol]) as ws:
                assert ws.accepted_subprotocol == selected_protocol
                assert ws.receive_json() == {"type": "ready"}
                ws.send_text('{"type":"audio.append","audio":"YXVkaW8="}')
                assert ws.receive_json() == {"type": "transcript.segment"}
                ws.send_bytes(b"audio sample")
                assert ws.receive_json() == {"type": "transcript.delta"}
                ws.send_text('{"type":"session.close"}')
                with pytest.raises(WebSocketDisconnect) as closed:
                    ws.receive_text()
                assert closed.value.code == 1000
        else:
            with pytest.raises(WebSocketDenialResponse) as denied:
                with client.websocket_connect(_DICTATION_PATH, headers=header, subprotocols=[selected_protocol]):
                    pytest.fail("credential-bearing subprotocol accepted")
            assert denied.value.status_code == 502
            assert "private-upstream-token" not in denied.value.text

    assert open_calls == [("access-token-for-acc-dictation-owner", None)]
    assert len(released_leases) == 1
    assert released_leases[0] is not None
    assert released_leases[0].account_id == account_id
    assert released_reservations == [expected_reservation]
    assert upstream.closed == 1
    if selected_protocol == "chatgpt-dictation":
        assert upstream.audio == [b"audio sample"]
        assert upstream.commands == ['{"type":"audio.append","audio":"YXVkaW8="}', '{"type":"session.close"}']


async def test_dictation_connector_denies_redirect_without_replay(monkeypatch):
    calls = []
    redirect = InvalidStatus(Response(307, "Temporary Redirect", Headers({"Location": "https://example.test"})))

    async def reject(connection):
        calls.append(connection.uri)
        assert connection.process_redirect(redirect) is redirect
        raise redirect

    monkeypatch.setattr(connector._DictationWebSocketConnect, "__await__", lambda self: reject(self).__await__())
    with pytest.raises(ProxyResponseError) as denied:
        await connector.connect_dictation_websocket("test-account-token", route=None, timeout_seconds=3)
    assert calls == ["wss://chatgpt.com/backend-api/dictation/stream?client_type=desktop"]
    assert denied.value.status_code == 502
    assert "example.test" not in str(denied.value.payload)
