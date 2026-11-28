import json

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import SCHOOL_A
from skynet import runs
from skynet.agent import execute_run
from skynet.api import create_app
from skynet.budget import ProviderError
from skynet.clock import FIXTURE_NOW, FixedClock
from skynet.llm import OpenAICompatibleModel, ScriptedModel


def auth(token="dispatcher-a-token", key=None):
    headers = {"Authorization": f"Bearer {token}"}
    if key:
        headers["Idempotency-Key"] = key
    return headers


BODY = {"level": 1, "disruption_id": "D1"}


@pytest.fixture
def client(world, tmp_path):
    app = create_app(
        tmp_path / "test.db",
        clock=FixedClock(),
        model_factory=lambda: ScriptedModel([ProviderError("http", 403)]),
    )
    with TestClient(app) as client:
        yield client


def test_health_needs_no_token(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_create_then_read(client):
    created = client.post("/v1/runs", json=BODY, headers=auth(key="k1"))
    assert created.status_code == 202
    run_id = created.json()["run_id"]
    run = client.get(f"/v1/runs/{run_id}", headers=auth("viewer-a-token")).json()
    assert run["reason_code"] == "PROVIDER_DENIED"
    assert "dispatcher-a-token" not in json.dumps(run)


def test_same_key_replays_and_changed_payload_conflicts(client):
    first = client.post("/v1/runs", json=BODY, headers=auth(key="k1")).json()
    again = client.post("/v1/runs", json=BODY, headers=auth(key="k1")).json()
    assert first == again
    for change in ({"disruption_id": "D2"}, {"level": 2}):
        changed = client.post("/v1/runs", json=BODY | change, headers=auth(key="k1"))
        assert changed.status_code == 409


def test_access_control(client):
    run_id = client.post("/v1/runs", json=BODY, headers=auth(key="k1")).json()[
        "run_id"
    ]
    assert client.post("/v1/runs", json=BODY).status_code in (401, 422)
    assert client.get(f"/v1/runs/{run_id}", headers=auth("nope")).status_code == 401
    assert (
        client.get(
            f"/v1/runs/{run_id}", headers=auth("dispatcher-b-token")
        ).status_code
        == 404
    )
    viewer = client.post("/v1/runs", json=BODY, headers=auth("viewer-a-token", "k2"))
    assert viewer.status_code == 403
    foreign = client.post(
        "/v1/runs", json=BODY, headers=auth("dispatcher-b-token", "k3")
    )
    assert foreign.status_code == 404


def test_missing_key_and_extra_fields_are_rejected(client):
    assert client.post("/v1/runs", json=BODY, headers=auth()).status_code == 422
    spoofed = BODY | {"school_id": "school_b"}
    response = client.post("/v1/runs", json=spoofed, headers=auth(key="k1"))
    assert response.status_code == 422


def test_restart_fails_unfinished_runs(world, tmp_path):
    run_id, _ = runs.create_run(
        world.conn,
        scope=SCHOOL_A,
        actor_id="dispatcher-a",
        level=1,
        disruption_id="D1",
        key="k",
        now=FIXTURE_NOW,
    )
    with TestClient(create_app(tmp_path / "test.db")) as client:
        run = client.get(f"/v1/runs/{run_id}", headers=auth()).json()
    assert run["reason_code"] == "INTERRUPTED_BY_RESTART"


def model_with(handler):
    return OpenAICompatibleModel(
        base_url="http://model.test/v1",
        model="m",
        api_key="k",
        transport=httpx.MockTransport(handler),
    )


def test_real_adapter_omits_an_empty_tool_list():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "x"}}]})

    model_with(handler).complete([], [], 5)
    assert "tools" not in sent[0]


def test_real_adapter_waits_for_token_allowance_before_asking_again():
    waits = []
    headers = {"x-ratelimit-remaining-tokens": "0", "x-ratelimit-limit-tokens": "6000"}
    model = OpenAICompatibleModel(
        base_url="http://model.test/v1",
        model="m",
        api_key="k",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, headers=headers, json={"choices": [{"message": {"content": "x"}}]}
            )
        ),
        sleep=waits.append,
    )
    model.complete([], [], 60)
    assert waits == []  # nothing is known before the first reply
    model.complete([], [], 60)
    assert 8 < waits[0] < 10  # about 900 tokens at 100 per second


def test_provider_signature_is_returned_with_the_tool_call(world):
    signature = {"google": {"thought_signature": "abc"}}
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        call = {
            "id": "1",
            "function": {"name": "read_snapshot", "arguments": "{}"},
            "extra_content": signature,
        }
        message = {"tool_calls": [call]} if len(sent) == 1 else {"content": "x"}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    run_id, _ = runs.create_run(
        world.conn,
        scope=SCHOOL_A,
        actor_id="dispatcher-a",
        level=1,
        disruption_id="D1",
        key="sig",
        now=FIXTURE_NOW,
    )
    execute_run(world.conn, run_id, SCHOOL_A, model=model_with(handler), clock=FixedClock())
    echoed = sent[1]["messages"][2]["tool_calls"][0]
    assert echoed["extra_content"] == signature


def test_real_adapter_parses_tool_calls():
    message = {
        "content": None,
        "tool_calls": [
            {"id": "1", "function": {"name": "read_weather", "arguments": "{}"}}
        ],
    }
    model = model_with(
        lambda request: httpx.Response(200, json={"choices": [{"message": message}]})
    )
    reply = model.complete([], [], 5)
    assert reply.tool_calls[0].name == "read_weather"
    assert reply.input_tokens is None


@pytest.mark.parametrize(
    "response, kind, retry_after",
    [
        (httpx.Response(429, headers={"Retry-After": "2"}), "http", 2),
        (httpx.Response(403), "http", None),
        (httpx.Response(200, json={"nope": 1}), "malformed", None),
    ],
)
def test_real_adapter_errors(response, kind, retry_after):
    with pytest.raises(ProviderError) as caught:
        model_with(lambda request: response).complete([], [], 5)
    assert (caught.value.kind, caught.value.retry_after) == (kind, retry_after)
