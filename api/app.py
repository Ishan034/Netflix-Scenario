"""Top Picks API: GET /recommendations/{user_id}, backed by Qdrant.

Implements contracts/top_picks_response.schema.json (Top Picks Recommendation Response
Contract v1.0):
- 200: exactly 10 picks, ordered by score (highest first), unique title_id, four item
  fields taken from the title catalog.
- 404: ErrorResponse {detail, user_id} for any member without a vector. No fallback list.

On startup all 300 title vectors (models/title_vectors.csv, including the new series
released on Friday 2026-11-20) are loaded into a Qdrant collection. A member's played
titles (every title they have in data/clean/viewing_events_train.csv) are excluded
with a Qdrant filter, so a title is hidden only if that member played it.

Qdrant runs embedded in-process by default; set QDRANT_URL to use a Qdrant server.
Run: uvicorn api.app:app
"""
import os
import time
from contextlib import asynccontextmanager
from enum import Enum
from pathlib import Path
from typing import Annotated, Optional

import pandas as pd
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from qdrant_client import QdrantClient, models

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "Netflix title catalog, November 2026.csv"
TITLE_VECTORS = ROOT / "models/title_vectors.csv"
MEMBER_VECTORS = ROOT / "models/member_vectors.csv"
PLAYED_EVENTS = ROOT / "data/clean/viewing_events_train.csv"
COLLECTION = "titles"
N_PICKS = 10
EXPECTED_TITLES = 300


# ---- response models (field names, patterns and enum exactly as in the contract) ----------
class Genre(str, Enum):
    Drama = "Drama"
    Comedy = "Comedy"
    Thriller = "Thriller"
    Crime = "Crime"
    Documentary = "Documentary"
    SciFi = "Sci-Fi"
    Fantasy = "Fantasy"
    Romance = "Romance"
    Horror = "Horror"
    Action = "Action"
    Animation = "Animation"
    Reality = "Reality"


class RecommendationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title_id: Annotated[str, Field(pattern=r"^TT-\d{4}$")]
    title_name: Annotated[str, Field(min_length=1)]
    primary_genre: Genre
    score: float


class RecommendationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: Annotated[str, Field(pattern=r"^M-\d{5}$")]
    recommendations: Annotated[list[RecommendationItem], Field(min_length=N_PICKS, max_length=N_PICKS)]
    latency_ms: Annotated[Optional[float], Field(ge=0)] = None


class ErrorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    detail: Annotated[str, Field(min_length=1)]
    user_id: str


# ---- data + Qdrant ------------------------------------------------------------------------
class Store:
    def __init__(self):
        catalog = pd.read_csv(CATALOG).set_index("title_id")
        tv = pd.read_csv(TITLE_VECTORS).set_index("title_id")
        mv = pd.read_csv(MEMBER_VECTORS).set_index("member_id")

        if len(tv) != EXPECTED_TITLES or set(tv.index) != set(catalog.index):
            raise RuntimeError(f"expected {EXPECTED_TITLES} title vectors matching the catalog, got {len(tv)}")
        if (dim := tv.shape[1]) != mv.shape[1]:
            raise RuntimeError("member and title vectors have different dimensions")

        self.members = {m: row.tolist() for m, row in mv.iterrows()}
        ev = pd.read_csv(PLAYED_EVENTS, usecols=["member_id", "title_id"])
        self.played = ev.groupby("member_id").title_id.agg(lambda s: sorted(set(s))).to_dict()

        url = os.environ.get("QDRANT_URL")
        self.client = QdrantClient(url=url, api_key=os.environ.get("QDRANT_API_KEY")) if url \
            else QdrantClient(":memory:")
        if self.client.collection_exists(COLLECTION):
            self.client.delete_collection(COLLECTION)
        self.client.create_collection(
            COLLECTION, vectors_config=models.VectorParams(size=dim, distance=models.Distance.DOT))
        if url:  # payload indexes only take effect on a Qdrant server
            self.client.create_payload_index(COLLECTION, "title_id", models.PayloadSchemaType.KEYWORD)
        self.client.upsert(COLLECTION, wait=True, points=[
            models.PointStruct(
                id=int(tid.split("-")[1]), vector=vec.tolist(),
                payload={"title_id": tid, "title_name": catalog.at[tid, "title_name"],
                         "primary_genre": catalog.at[tid, "primary_genre"]})
            for tid, vec in tv.iterrows()])
        n = self.client.count(COLLECTION, exact=True).count
        if n != EXPECTED_TITLES:
            raise RuntimeError(f"Qdrant holds {n} title vectors, expected {EXPECTED_TITLES}")

    def top_picks(self, user_id: str) -> list[RecommendationItem]:
        played = self.played.get(user_id, [])
        hits = self.client.query_points(
            COLLECTION, query=self.members[user_id], limit=N_PICKS, with_payload=True,
            query_filter=models.Filter(must_not=[
                models.FieldCondition(key="title_id", match=models.MatchAny(any=played))]) if played else None,
        ).points
        items = [RecommendationItem(title_id=h.payload["title_id"], title_name=h.payload["title_name"],
                                    primary_genre=h.payload["primary_genre"], score=h.score) for h in hits]
        items.sort(key=lambda i: i.score, reverse=True)
        if len(items) != N_PICKS or len({i.title_id for i in items}) != N_PICKS:
            raise RuntimeError(f"could not build {N_PICKS} unique picks for {user_id}")
        return items


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.store = Store()
    yield


app = FastAPI(title="Top Picks API", version="1.0", lifespan=lifespan)


@app.get("/recommendations/{user_id}", response_model=RecommendationResponse,
         responses={404: {"model": ErrorResponse}})
def recommendations(user_id: str):
    start = time.perf_counter()
    store: Store = app.state.store
    if user_id not in store.members:
        return JSONResponse(status_code=404, content=ErrorResponse(
            detail=f"No Top Picks available: unknown member '{user_id}'.", user_id=user_id).model_dump())
    picks = store.top_picks(user_id)
    return RecommendationResponse(user_id=user_id, recommendations=picks,
                                  latency_ms=round((time.perf_counter() - start) * 1000, 3))
