import time

from fastapi.testclient import TestClient

from skynet import inspector, rules, runs

PAGE = {"X-Inspector": "1"}


def finished(client) -> dict:
    for _ in range(200):
        state = client.get("/api/state").json()
        if state["session"] and not state["running"]:
            return state
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def start(client, **body):
    assert client.post("/api/start", json=body, headers=PAGE).status_code == 200
    return finished(client)


def kinds(state):
    return {e["kind"] for e in state["entries"]}


def test_records_llm_code_checks_and_apply(tmp_path):
    originals = (rules.validate, runs.add_event)
    client = TestClient(inspector.create_app(tmp_path))
    state = start(client, level=2, scenario="mistake")

    assert state["state"] == "awaiting_approval"
    assert {"to_llm", "from_llm", "tool", "code_check", "handoff", "state"} <= kinds(state)
    assert any("AIRCRAFT_NOT_OPERATIONAL" in e["title"] for e in state["entries"])
    for action in ("approve", "apply"):
        client.post("/api/act", json={"action": action}, headers=PAGE)
    assert client.get("/api/state").json()["state"] == "applied"
    # Recording must leave the service's functions as they were.
    assert (rules.validate, runs.add_event) == originals


def test_level_1_and_outside_change(tmp_path):
    client = TestClient(inspector.create_app(tmp_path))
    assert start(client, level=1, scenario="good")["state"] == "completed"

    start(client, level=2, scenario="good")
    for action in ("approve", "ground_a2", "apply"):
        client.post("/api/act", json={"action": action}, headers=PAGE)
    state = client.get("/api/state").json()
    assert state["state"] == "stale"
    assert any("STALE_SNAPSHOT" in e["title"] for e in state["entries"])


def test_only_the_page_may_act(tmp_path):
    client = TestClient(inspector.create_app(tmp_path))
    assert client.post("/api/start", json={}).status_code == 403
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400
