"""Top Picks lookup page.

Start the API, then this page:
    uvicorn api.app:app
    streamlit run ui/streamlit_app.py

Enter a member ID (the contract's user_id) to get that member's top 10 picks from
GET /recommendations/{user_id} on the local FastAPI service (TOP_PICKS_API_URL, default
http://localhost:8000).

- Every lookup makes a new, live GET call. Responses are never cached, so looking up the
  same member again asks the API again.
- Every lookup is kept and shown as its own entry, newest first.
- latency_ms on each entry is measured on this page around the live GET call (request sent
  to full response body received). The page also shows the p95 of all lookups this session
  against the 50 ms target.
- As the contract requires of the client, 200 bodies are validated against the contract
  schema and 404 bodies against #/$defs/ErrorResponse. A response that does not validate,
  or repeats a title_id, is dropped. A 404 shows no Top Picks row.
"""
import json
import os
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import jsonschema
import numpy as np
import pandas as pd
import requests
import streamlit as st

API_URL = os.environ.get("TOP_PICKS_API_URL", "http://localhost:8000").rstrip("/")
P95_TARGET_MS = 50.0
SCHEMA = json.loads((Path(__file__).resolve().parent.parent
                     / "contracts/top_picks_response.schema.json").read_text())
ERROR_SCHEMA = {**SCHEMA["$defs"]["ErrorResponse"], "$defs": SCHEMA["$defs"]}


@st.cache_resource
def http_session() -> requests.Session:
    """One keep-alive HTTP connection pool. Only the connection is reused, never a response."""
    return requests.Session()


def valid(body, schema) -> bool:
    try:
        jsonschema.validate(body, schema)
        return True
    except jsonschema.ValidationError:
        return False


def lookup(member_id: str) -> dict:
    """Make one live GET /recommendations/{user_id} call and time it."""
    url = f"{API_URL}/recommendations/{quote(member_id, safe='')}"
    entry = {"member_id": member_id, "at": datetime.now().strftime("%H:%M:%S"), "url": url}
    start = time.perf_counter()
    try:
        resp = http_session().get(url, timeout=10, headers={"Cache-Control": "no-cache"})
    except requests.RequestException as exc:
        entry.update(latency_ms=(time.perf_counter() - start) * 1000, kind="unreachable", message=str(exc))
        return entry
    entry["latency_ms"] = (time.perf_counter() - start) * 1000   # measured around the live GET only
    entry["status"] = resp.status_code

    try:
        body = resp.json()
    except ValueError:
        body = None
    if resp.status_code == 200 and body is not None and valid(body, SCHEMA) \
            and len({r["title_id"] for r in body["recommendations"]}) == len(body["recommendations"]):
        entry.update(kind="picks", picks=body["recommendations"], server_ms=body.get("latency_ms"))
    elif resp.status_code == 404 and body is not None and valid(body, ERROR_SCHEMA):
        entry.update(kind="not_found", message=body["detail"])
    else:
        entry.update(kind="invalid")
    return entry


def p95(values):
    return float(np.percentile(values, 95)) if values else None


# ---- page --------------------------------------------------------------------------------
st.set_page_config(page_title="Top Picks", page_icon="🎬", layout="centered")
st.title("Top Picks")
st.caption(f"Each lookup calls `GET {API_URL}/recommendations/{{user_id}}` live.")

if "lookups" not in st.session_state:
    st.session_state.lookups = []

with st.form("lookup", clear_on_submit=False):
    member_id = st.text_input("Member ID (user_id)", placeholder="M-10042").strip()
    submitted = st.form_submit_button("Get Top Picks", type="primary")

if submitted:
    if member_id:
        st.session_state.lookups.insert(0, lookup(member_id))
    else:
        st.warning("Enter a member ID.")

lookups = st.session_state.lookups
if lookups:
    timed = [e["latency_ms"] for e in lookups if e["kind"] != "unreachable"]
    p = p95(timed)
    c1, c2, c3 = st.columns([1, 1, 1])
    c1.metric("Lookups this session", len(lookups))
    c2.metric("p95 latency_ms", f"{p:.1f}" if p is not None else "–")
    c3.metric("Target", f"< {P95_TARGET_MS:.0f} ms",
              delta=None if p is None else ("met" if p < P95_TARGET_MS else "missed"),
              delta_color="normal" if p is None or p < P95_TARGET_MS else "inverse")
    if st.button("Clear lookups"):
        st.session_state.lookups = []
        st.rerun()

for n, e in zip(range(len(lookups), 0, -1), lookups):
    with st.container(border=True):
        st.markdown(f"**Lookup {n} · {e['member_id']}** · {e['at']} · "
                    f"latency_ms **{e['latency_ms']:.1f}**")
        if e["kind"] == "picks":
            df = pd.DataFrame(e["picks"])
            df.insert(0, "Rank", range(1, len(df) + 1))
            st.dataframe(df.rename(columns={"title_id": "Title ID", "title_name": "Title",
                                            "primary_genre": "Genre", "score": "Score"}),
                         hide_index=True, width="stretch",
                         column_config={"Score": st.column_config.NumberColumn(format="%.4f")})
            if e.get("server_ms") is not None:
                st.caption(f"Server build time (the response's own latency_ms): {e['server_ms']:.1f} ms")
        elif e["kind"] == "not_found":
            st.info(f"No Top Picks for this member (HTTP 404). {e['message']}")
        elif e["kind"] == "unreachable":
            st.error(f"Could not reach the Top Picks service at {API_URL}: {e['message']}")
        else:
            st.error(f"HTTP {e['status']}: the response does not match the contract, so it was dropped.")
