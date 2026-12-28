"""Top Picks API: GET /recommendations/{user_id}, backed by Qdrant.

Implements contracts/top_picks_response.schema.json (Top Picks Recommendation Response
Contract v1.0):
- 200: exactly 10 picks, ordered by score (highest first), unique title_id, four item
  fields taken from the title catalog.
- 404: ErrorResponse {detail, user_id} for any member without a vector. No fallback list.

At startup all 300 title vectors (models/title_vectors.csv, including the new series
released on Friday 2026-11-20) are loaded into a Qdrant collection. A member's played
titles (every title they have in data/clean/viewing_events_train.csv) are excluded
with a Qdrant filter, so a title is hidden only if that member played it.

Data reload: on every request the API checks the four data files (catalog, title vectors,
member vectors, played events). If any changed since the last load, it rebuilds the Qdrant
collection from them and swaps it in before answering, so changes show up without a
restart. If the new data fails validation (e.g. not 300 title vectors), the API keeps
serving the last good data and logs the error.

Qdrant runs embedded in-process by default; set QDRANT_URL to use a Qdrant server.
Run: uvicorn api.app:app
"""
import logging
import os
import threading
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
DATA_FILES = (CATALOG, TITLE_VECTORS, MEMBER_VECTORS, PLAYED_EVENTS)
log = logging.getLogger("uvicorn.error")  # shows up in the uvicorn server log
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
def load_members() -> dict:
    mv = pd.read_csv(MEMBER_VECTORS, index_col="member_id")
    return dict(zip(mv.index, mv.to_numpy(dtype=float).tolist()))


def load_played() -> dict:
    ev = pd.read_csv(PLAYED_EVENTS, usecols=["member_id", "title_id"])
    played: dict = {}
    for m, t in zip(ev.member_id, ev.title_id):
        played.setdefault(m, set()).add(t)
    return {m: sorted(ts) for m, ts in played.items()}


class TitleIndex:
    """All catalog title vectors in one Qdrant collection (dot-product distance)."""

    def __init__(self, collection: str):
        self.collection = collection
        catalog = pd.read_csv(CATALOG).set_index("title_id")
        tv = pd.read_csv(TITLE_VECTORS).set_index("title_id")
        if len(tv) != EXPECTED_TITLES or set(tv.index) != set(catalog.index):
            raise RuntimeError(f"expected {EXPECTED_TITLES} title vectors matching the catalog, got {len(tv)}")
        self.dim = tv.shape[1]

        url = os.environ.get("QDRANT_URL")
        self.client = QdrantClient(url=url, api_key=os.environ.get("QDRANT_API_KEY")) if url \
            else QdrantClient(":memory:")
        if self.client.collection_exists(collection):
            self.client.delete_collection(collection)
        self.client.create_collection(
            collection, vectors_config=models.VectorParams(size=self.dim, distance=models.Distance.DOT))
        if url:  # payload indexes only take effect on a Qdrant server
            self.client.create_payload_index(collection, "title_id", models.PayloadSchemaType.KEYWORD)
        self.client.upsert(collection, wait=True, points=[
            models.PointStruct(
                id=int(tid.split("-")[1]), vector=vec.tolist(),
                payload={"title_id": tid, "title_name": catalog.at[tid, "title_name"],
                         "primary_genre": catalog.at[tid, "primary_genre"]})
            for tid, vec in tv.iterrows()])
        n = self.client.count(collection, exact=True).count
        if n != EXPECTED_TITLES:
            raise RuntimeError(f"Qdrant holds {n} title vectors, expected {EXPECTED_TITLES}")

    def close(self):
        """Drop this collection (matters on a shared Qdrant server)."""
        try:
            self.client.delete_collection(self.collection)
        except Exception:  # best effort
            log.exception("could not delete Qdrant collection %s", self.collection)


class Store:
    """One consistent snapshot: title index + member vectors + played titles."""

    def __init__(self, titles: TitleIndex, members: dict, played: dict):
        if members and len(next(iter(members.values()))) != titles.dim:
            raise RuntimeError("member and title vectors have different dimensions")
        self.titles, self.members, self.played = titles, members, played
        self.client, self.collection = titles.client, titles.collection

    def top_picks(self, user_id: str) -> list[RecommendationItem]:
        played = self.played.get(user_id, [])
        hits = self.client.query_points(
            self.collection, query=self.members[user_id], limit=N_PICKS, with_payload=True,
            query_filter=models.Filter(must_not=[
                models.FieldCondition(key="title_id", match=models.MatchAny(any=played))]) if played else None,
        ).points
        items = [RecommendationItem(title_id=h.payload["title_id"], title_name=h.payload["title_name"],
                                    primary_genre=h.payload["primary_genre"], score=h.score) for h in hits]
        items.sort(key=lambda i: i.score, reverse=True)
        if len(items) != N_PICKS or len({i.title_id for i in items}) != N_PICKS:
            raise RuntimeError(f"could not build {N_PICKS} unique picks for {user_id}")
        return items


def file_signature(path: Path) -> tuple:
    st = path.stat()
    return st.st_mtime_ns, st.st_size


class ReloadingStore:
    """Serves the current Store and reloads whatever data file changed, checked on every request.

    Only the changed part is reloaded: member vectors or played titles are a quick re-read;
    a change to the catalog or title vectors rebuilds the Qdrant collection.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self.generation = 0
        self.signatures = {f: file_signature(f) for f in DATA_FILES}
        self.store = Store(TitleIndex(f"{COLLECTION}_0"), load_members(), load_played())
        self.last_error: Optional[str] = None

    def current(self) -> Store:
        try:
            sigs = {f: file_signature(f) for f in DATA_FILES}
        except OSError as exc:              # a file is missing mid-write: keep serving
            log.warning("data files unreadable, keeping last good data: %s", exc)
            return self.store
        if sigs != self.signatures:
            with self._lock:
                if sigs != self.signatures:  # another request may have reloaded already
                    self._reload(sigs)
        return self.store

    def _reload(self, sigs: dict):
        changed = {f for f in DATA_FILES if sigs[f] != self.signatures.get(f)}
        self.signatures = sigs               # don't retry the same broken files on every request
        old = self.store
        new_titles = None
        try:
            if changed & {CATALOG, TITLE_VECTORS}:
                new_titles = TitleIndex(f"{COLLECTION}_{self.generation + 1}")
            new = Store(new_titles or old.titles,
                        load_members() if MEMBER_VECTORS in changed else old.members,
                        load_played() if PLAYED_EVENTS in changed else old.played)
        except Exception as exc:
            if new_titles is not None:
                new_titles.close()
            self.last_error = str(exc)
            log.error("data reload failed, keeping last good data: %s", exc)
            return
        self.store = new
        self.generation += 1
        self.last_error = None
        log.info("reloaded %s (generation %d)", ", ".join(sorted(f.name for f in changed)), self.generation)
        if new_titles is not None:
            old.titles.close()

@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.data = ReloadingStore()
    yield


app = FastAPI(title="Top Picks API", version="1.0", lifespan=lifespan)


@app.get("/recommendations/{user_id}", response_model=RecommendationResponse,
         responses={404: {"model": ErrorResponse}})
def recommendations(user_id: str):
    start = time.perf_counter()
    store: Store = app.state.data.current()   # reloads first if any data file changed
    if user_id not in store.members:
        return JSONResponse(status_code=404, content=ErrorResponse(
            detail=f"No Top Picks available: unknown member '{user_id}'.", user_id=user_id).model_dump())
    picks = store.top_picks(user_id)
    return RecommendationResponse(user_id=user_id, recommendations=picks,
                                  latency_ms=round((time.perf_counter() - start) * 1000, 3))
