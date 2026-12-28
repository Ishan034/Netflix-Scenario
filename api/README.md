# Top Picks API

`GET /recommendations/{user_id}` implements `contracts/top_picks_response.schema.json` (contract v1.0).

- All 300 title vectors from `models/title_vectors.csv` (including TT-0300, the new series released Friday 2026-11-20) are loaded into a Qdrant collection (dot-product distance) at startup.
- A member's vector from `models/member_vectors.csv` is the query. Titles the member played in `data/clean/viewing_events_train.csv` are excluded with a Qdrant filter. Nothing else is filtered, so the new series stays eligible.
- 200: exactly 10 picks, highest score first, unique `title_id`, with `title_name` and `primary_genre` taken from the catalog.
- 404: `{"detail", "user_id"}` for any member without a vector (unknown or malformed id). There is no fallback list.

```bash
pip install -r requirements.txt
uvicorn api.app:app             # embedded Qdrant
QDRANT_URL=http://localhost:6333 uvicorn api.app:app   # Qdrant server
python -m pytest tests          # contract tests over all 599 members
```
