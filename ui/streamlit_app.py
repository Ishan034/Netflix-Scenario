"""Top Picks page: calls GET /recommendations/{user_id} on the local FastAPI service.

Run the API first (uvicorn api.app:app), then: streamlit run ui/streamlit_app.py
Set TOP_PICKS_API_URL to point at a different service (default http://localhost:8000).

As the contract requires of the client, every 200 body is validated against the root
schema and every 404 body against #/$defs/ErrorResponse. A response that does not
validate (or repeats a title_id) is dropped, and a 404 shows no Top Picks row.
"""
import json
import os
from pathlib import Path
from urllib.parse import quote

import jsonschema
import pandas as pd
import requests
import streamlit as st

API_URL = os.environ.get("TOP_PICKS_API_URL", "http://localhost:8000").rstrip("/")
SCHEMA = json.loads((Path(__file__).resolve().parent.parent
                     / "contracts/top_picks_response.schema.json").read_text())
ERROR_SCHEMA = {**SCHEMA["$defs"]["ErrorResponse"], "$defs": SCHEMA["$defs"]}


def fetch_top_picks(member_id: str) -> requests.Response:
    return requests.get(f"{API_URL}/recommendations/{quote(member_id, safe='')}", timeout=10)


def is_valid(body, schema) -> bool:
    try:
        jsonschema.validate(body, schema)
    except jsonschema.ValidationError:
        return False
    return True


st.set_page_config(page_title="Top Picks", page_icon="🎬")
st.title("Top Picks")
st.caption(f"Service: `GET {API_URL}/recommendations/{{user_id}}`")

with st.form("lookup"):
    member_id = st.text_input("Member ID", placeholder="M-10042").strip()
    submitted = st.form_submit_button("Get Top Picks")

if submitted:
    if not member_id:
        st.warning("Enter a member ID.")
        st.stop()
    try:
        resp = fetch_top_picks(member_id)
    except requests.RequestException as exc:
        st.error(f"Could not reach the Top Picks service at {API_URL}: {exc}")
        st.stop()

    try:
        body = resp.json()
    except ValueError:
        body = None

    if resp.status_code == 200 and body is not None and is_valid(body, SCHEMA) \
            and len({r["title_id"] for r in body["recommendations"]}) == len(body["recommendations"]):
        st.subheader(f"Top Picks for {body['user_id']}")
        df = pd.DataFrame(body["recommendations"])
        df.insert(0, "rank", range(1, len(df) + 1))
        st.dataframe(df.rename(columns={"title_id": "Title ID", "title_name": "Title",
                                        "primary_genre": "Genre", "score": "Score", "rank": "Rank"}),
                     hide_index=True, use_container_width=True,
                     column_config={"Score": st.column_config.NumberColumn(format="%.4f")})
        if body.get("latency_ms") is not None:
            st.caption(f"Built in {body['latency_ms']:.1f} ms")
    elif resp.status_code == 404 and body is not None and is_valid(body, ERROR_SCHEMA):
        st.info(f"No Top Picks for {body['user_id']}. {body['detail']}")
    else:
        st.error(f"The service returned a response that does not match the contract "
                 f"(HTTP {resp.status_code}), so it was dropped.")
