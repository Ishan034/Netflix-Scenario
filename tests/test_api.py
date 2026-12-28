"""Contract tests for GET /recommendations/{user_id}. Run: python -m pytest tests"""
import json
from pathlib import Path

import jsonschema
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from api.app import app

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((ROOT / "contracts/top_picks_response.schema.json").read_text())
ERROR_SCHEMA = {**SCHEMA["$defs"]["ErrorResponse"], "$defs": SCHEMA["$defs"]}
CATALOG = pd.read_csv(ROOT / "Netflix title catalog, November 2026.csv").set_index("title_id")
TV = pd.read_csv(ROOT / "models/title_vectors.csv").set_index("title_id")
MV = pd.read_csv(ROOT / "models/member_vectors.csv").set_index("member_id")
PLAYED = pd.read_csv(ROOT / "data/clean/viewing_events_train.csv").groupby("member_id").title_id.agg(set)
NEW_SERIES = CATALOG.index[CATALOG.is_new_series.astype(str).str.lower() == "true"].tolist()


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def all_responses(client):
    return {m: client.get(f"/recommendations/{m}") for m in MV.index}


def test_all_300_titles_loaded_including_new_series(client):
    store = app.state.data.store
    assert store.client.count(store.collection, exact=True).count == 300
    assert NEW_SERIES == ["TT-0300"]
    ids = {p.payload["title_id"] for p in store.client.scroll(store.collection, limit=1000)[0]}
    assert ids == set(CATALOG.index)


def test_every_member_gets_a_valid_contract_response(all_responses):
    assert len(all_responses) == 599
    for member, r in all_responses.items():
        assert r.status_code == 200, member
        body = r.json()
        jsonschema.validate(body, SCHEMA)
        recs = body["recommendations"]
        assert body["user_id"] == member
        assert len(recs) == 10
        assert len({x["title_id"] for x in recs}) == 10, "duplicate title_id"
        scores = [x["score"] for x in recs]
        assert scores == sorted(scores, reverse=True), "not ordered by score"
        for x in recs:
            row = CATALOG.loc[x["title_id"]]
            assert x["title_name"] == row.title_name and x["primary_genre"] == row.primary_genre
            assert x["title_id"] not in PLAYED.get(member, set()), "played title shown"


def test_picks_equal_brute_force_dot_product_over_unplayed_titles(all_responses):
    """Proves nothing but played titles is filtered out, so the new series stays eligible."""
    T = TV.to_numpy()
    for member, r in all_responses.items():
        scores = T @ MV.loc[member].to_numpy()
        order = [t for t in TV.index[np.argsort(-scores, kind="stable")] if t not in PLAYED.get(member, set())]
        got = [x["title_id"] for x in r.json()["recommendations"]]
        expected_scores = sorted((scores[TV.index.get_loc(t)] for t in order), reverse=True)[:10]
        assert np.allclose([x["score"] for x in r.json()["recommendations"]], expected_scores, atol=1e-4)
        assert set(got) <= set(order[:12])  # ties at float precision may swap neighbours


def test_new_series_stays_eligible_for_every_member(client):
    """TT-0300 (released Friday 2026-11-20) is unplayed, so the played-title filter must never drop it."""
    from qdrant_client import models
    store = app.state.data.store
    for member in MV.index:
        played = store.played.get(member, [])
        hits = store.client.query_points(
            store.collection, query=store.members[member], limit=300,
            query_filter=models.Filter(must_not=[
                models.FieldCondition(key="title_id", match=models.MatchAny(any=played))]) if played else None,
        ).points
        assert "TT-0300" in {h.payload["title_id"] for h in hits}, member


@pytest.mark.parametrize("user_id", ["M-10327", "M-99999", "m-10042", "not-a-member", "M-1004"])
def test_unknown_member_gets_404_without_fallback(client, user_id):
    r = client.get(f"/recommendations/{user_id}")
    assert r.status_code == 404
    body = r.json()
    jsonschema.validate(body, ERROR_SCHEMA)
    assert body["user_id"] == user_id
    assert "recommendations" not in body
