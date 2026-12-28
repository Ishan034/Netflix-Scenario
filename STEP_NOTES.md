# Step notes

One note per step, newest last.

## Step: Top Picks API (Qdrant + FastAPI)

**Prompt:** see [`api/PROMPT.md`](api/PROMPT.md). **Commit:** `77088b2`.

**Changes**
- `api/app.py`: FastAPI service with `GET /recommendations/{user_id}`, built to `contracts/top_picks_response.schema.json` (contract v1.0).
  - Loads all 300 title vectors from `models/title_vectors.csv` into a Qdrant collection at startup, including TT-0300 (*Pancake Summit*, the new series released Friday 2026-11-20). Startup fails if the count isn't exactly 300.
  - Ranks by dot product of member and title vectors and returns exactly 10 picks, highest score first, with no repeated `title_id`. Each pick has `title_id`, `title_name`, `primary_genre` and `score`, with name and genre from the catalog.
  - Hides only titles the member played in `data/clean/viewing_events_train.csv`, so the new series stays eligible.
  - Unknown or malformed member ids get a 404 `{"detail", "user_id"}` with no fallback list. M-10327 is in the contract's range but has no events, so it gets a 404.
  - Qdrant runs embedded by default; set `QDRANT_URL` to use a Qdrant server (not tested here).
- `api/README.md`: how to run the API and tests.
- `contracts/top_picks_response.schema.json`: copy of the response contract.
- `tests/test_api.py`: 9 contract tests.
- `requirements.txt`, and `.gitignore` entries for `__pycache__/` and `.pytest_cache/`.

**Checks:** all 9 tests pass. Every one of the 599 members gets a 200 that validates against the contract, matches a hand-computed ranking of unplayed titles, and never shows a played title. TT-0300 is never filtered out; its best rank for any member is 17th, so it doesn't currently reach a top 10, and pure score ranking was kept on purpose. Unknown and malformed ids get a 404 that validates against `ErrorResponse`.
