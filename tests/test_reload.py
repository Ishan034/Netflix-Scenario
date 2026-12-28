"""Data reload: the API picks up changed data files on the next request, without a restart."""
import os
import shutil
import time

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import api.app as appmod


@pytest.fixture
def client(tmp_path, monkeypatch):
    """API running on private copies of the data files, so the tests can change them."""
    paths = {}
    for name in ("CATALOG", "TITLE_VECTORS", "MEMBER_VECTORS", "PLAYED_EVENTS"):
        src = getattr(appmod, name)
        dst = tmp_path / src.name
        shutil.copy(src, dst)
        monkeypatch.setattr(appmod, name, dst)
        paths[name] = dst
    monkeypatch.setattr(appmod, "DATA_FILES", tuple(paths.values()))
    with TestClient(appmod.app) as c:
        c.paths = paths
        yield c


def touch_newer(path):
    """Make sure the file's mtime moves even on coarse-grained filesystems."""
    t = time.time() + 2
    os.utime(path, (t, t))


def picks(client, member):
    r = client.get(f"/recommendations/{member}")
    assert r.status_code == 200
    return [x["title_id"] for x in r.json()["recommendations"]]


def test_newly_played_title_is_hidden_on_next_request(client):
    before = picks(client, "M-10042")
    ev = pd.read_csv(client.paths["PLAYED_EVENTS"])
    row = ev.iloc[0].copy()
    row[["event_id", "member_id", "title_id", "event_datetime"]] = ["EV-999999", "M-10042", before[0], "2026-11-09"]
    pd.concat([ev, row.to_frame().T]).to_csv(client.paths["PLAYED_EVENTS"], index=False)
    touch_newer(client.paths["PLAYED_EVENTS"])

    after = picks(client, "M-10042")
    assert before[0] not in after
    assert after[:9] == before[1:10]
    assert appmod.app.state.data.generation == 1


def test_new_member_is_served_and_removed_member_gets_404(client):
    assert client.get("/recommendations/M-10327").status_code == 404
    mv = pd.read_csv(client.paths["MEMBER_VECTORS"])
    new = mv[mv.member_id == "M-10042"].assign(member_id="M-10327")
    mv = pd.concat([mv[mv.member_id != "M-10001"], new])
    mv.to_csv(client.paths["MEMBER_VECTORS"], index=False)
    touch_newer(client.paths["MEMBER_VECTORS"])

    assert client.get("/recommendations/M-10327").status_code == 200
    assert client.get("/recommendations/M-10001").status_code == 404


def test_invalid_data_keeps_last_good_data(client):
    before = picks(client, "M-10042")
    tv = pd.read_csv(client.paths["TITLE_VECTORS"])
    tv.iloc[:299].to_csv(client.paths["TITLE_VECTORS"], index=False)   # only 299 titles: invalid
    touch_newer(client.paths["TITLE_VECTORS"])

    assert picks(client, "M-10042") == before
    data = appmod.app.state.data
    assert data.generation == 0 and "300" in data.last_error
    assert data.store.client.count(data.store.collection, exact=True).count == 300


def test_unchanged_files_do_not_reload(client):
    for _ in range(20):
        picks(client, "M-10042")
    assert appmod.app.state.data.generation == 0


def test_played_change_keeps_qdrant_collection_and_title_change_rebuilds_it(client):
    data = appmod.app.state.data
    first = data.store.titles
    touch_newer(client.paths["PLAYED_EVENTS"])
    picks(client, "M-10042")
    assert data.generation == 1 and data.store.titles is first       # quick reload only

    touch_newer(client.paths["TITLE_VECTORS"])
    picks(client, "M-10042")
    assert data.generation == 2 and data.store.titles is not first   # collection rebuilt
    assert data.store.client.count(data.store.collection, exact=True).count == 300
