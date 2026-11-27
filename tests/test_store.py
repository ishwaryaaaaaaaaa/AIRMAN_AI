import hashlib
import json

import pytest

from conftest import SCHOOL_A
from skynet import store
from skynet.db import transaction
from skynet.models import Scope


def test_fixtures_match_manifest():
    manifest = json.loads((store.DATA_DIR / "manifest.json").read_text("utf-8"))
    for entry in manifest["files"]:
        content = (store.DATA_DIR / entry["filename"]).read_bytes()
        assert hashlib.sha256(content).hexdigest() == entry["sha256"]


def test_snapshot_never_includes_the_other_school(world):
    text = store.read_snapshot(world.conn, SCHOOL_A).model_dump_json()
    assert "school_b" not in text and "B-A1" not in text


def test_other_school_cannot_see_school_a(world):
    school_b = Scope(school_id="school_b", base_id="base_1")
    snapshot = store.read_snapshot(world.conn, school_b)
    assert set(snapshot.aircraft) == {"B-A1"} and not snapshot.flights
    assert store.read_weather(world.conn, school_b) is None
    assert store.read_disruption(world.conn, school_b, "D1") is None


def test_update_bumps_version_and_revision_and_reset_restores(world):
    assert world.set("aircraft", "A2", state="grounded") == 2
    assert world.inputs()["snapshot"].aircraft["A2"].version == 2
    store.seed(world.conn)
    snapshot = world.inputs()["snapshot"]
    assert snapshot.snapshot_revision == 1
    assert snapshot.aircraft["A2"].state == "operational"


def test_failed_transaction_leaves_nothing_behind(world):
    with pytest.raises(RuntimeError):
        with transaction(world.conn, write=True):
            world.conn.execute("UPDATE scopes SET snapshot_revision = 99")
            raise RuntimeError("crash before commit")
    assert world.inputs()["snapshot"].snapshot_revision == 1
