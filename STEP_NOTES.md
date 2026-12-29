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

## Step: Streamlit Top Picks page

**Prompt:** "The Streamlit page must call GET /recommendations/{user_id} on the local FastAPI service, with the entered member ID in place of {user_id}."

**Changes**
- `ui/streamlit_app.py`: Streamlit page with a Member ID box. On submit it calls `GET {API}/recommendations/{member_id}` on the local FastAPI service, with the entered ID in place of `{user_id}` (URL-encoded). The service address defaults to `http://localhost:8000` and can be changed with `TOP_PICKS_API_URL`.
  - 200: shows the 10 picks as a table (rank, title ID, title, genre, score).
  - 404: shows no Top Picks row, only the service's `detail` message.
  - As the contract asks of the client, 200 bodies are validated against the contract schema and 404 bodies against `ErrorResponse`. Anything that doesn't validate, or repeats a `title_id`, is dropped with an error message.
  - If the service can't be reached, the page says so.
- `requirements.txt`: added `streamlit` and `requests`.

**Run:** `uvicorn api.app:app` then `streamlit run ui/streamlit_app.py`.

**Checks:** ran both locally and drove the page in a headless browser. M-10042 showed 10 picks ordered by score, and the API log shows `GET /recommendations/M-10042` → 200. M-10327 showed no picks row, and the log shows `GET /recommendations/M-10327` → 404.

## Step: Top Picks lookup page with live calls, lookup history and latency

**Prompt (summary):** runnable Streamlit file started with `streamlit run`; `user_id` as input and the top 10 picks as output; every lookup shown separately and calling the API again; p95 < 50 ms; `latency_ms` shown on every lookup, measured around the live `GET /recommendations/{user_id}` call.

**Changes**
- `ui/streamlit_app.py` rewritten:
  - Every submit makes a new live GET. Responses are never cached; only the HTTP connection is reused (keep-alive).
  - Every lookup is kept in the session and shown as its own entry, newest first: lookup number, member ID, time, `latency_ms`, then the 10 picks (or the 404 message).
  - `latency_ms` is timed on the page around the GET call alone, from sending the request to receiving the full body. The response's own server-side `latency_ms` is shown separately underneath.
  - A summary shows the number of lookups, the p95 of `latency_ms` this session, and whether the 50 ms target is met. A "Clear lookups" button resets the history.
  - Contract checks from the previous step are kept (invalid responses dropped, 404 shows no picks row).

**Checks**
- Browser test: 7 lookups (M-10042 three times, M-10327, M-10001, `bad id`, M-10600) produced 7 separate entries and 7 GET calls in the API log, including each repeat of M-10042. Each entry showed `latency_ms` (1.9–18.8 ms; the first call is slowest).
- Benchmark: 2,000 live calls across all 599 members plus M-10327 gave p50 3.5 ms, p95 3.9 ms, p99 5.1 ms, max 7.2 ms.

**Assumptions and limits**
- p95 is measured from the page's side (network + API), over the lookups in the current browser session. Measured here with the API on the same machine; a remote API or a slower machine will add time.
- The API loads vectors and viewing history once at startup. Calling it again returns fresh results only for what the API itself holds: changes to the data files show up after the API is restarted.
- The lookup history lives in the browser session and is lost on a page refresh.

## Step: API data reload

**Prompt:** "Add data reload" (answer to: should the API reload member data on each request so changes show without a restart?)

**Changes**
- `api/app.py`:
  - On every request the API checks the modification time and size of its four data files: the catalog, `models/title_vectors.csv`, `models/member_vectors.csv` and `data/clean/viewing_events_train.csv`. Checking takes microseconds.
  - If a file changed, only that part is reloaded before the request is answered. A change to member vectors or viewing history is a quick re-read. A change to the catalog or title vectors builds a new Qdrant collection, swaps it in and drops the old one.
  - If the new data fails validation (for example, not exactly 300 title vectors), the API keeps serving the last good data, logs the error, and doesn't retry until the files change again.
  - Reloads are serialised with a lock and logged in the uvicorn log (`reloaded <file> (generation N)`).
  - The loaders for member vectors and viewing history are faster (about 16 ms each before).
- `tests/test_reload.py`: 5 new tests, on private copies of the data files:
  - a newly played title disappears on the next request
  - a new member is served and a removed member gets a 404
  - invalid data keeps the last good data
  - unchanged files never reload
  - a viewing-history change keeps the Qdrant collection, while a title-vector change rebuilds it
- `tests/test_api.py`: updated for the new store.
- `api/README.md`: documents the reload.

**Checks**
- All 14 tests pass.
- Live, on a copy of the repo: steady p95 3.7 ms. The first request after a change took 13.1 ms (viewing history), 9.8 ms (member vectors) and 33.3 ms (title vectors), all under 50 ms.
- On the Streamlit page, M-10042's top pick TT-0003 disappeared on the next lookup after a play of TT-0003 was added to the viewing file, with no API restart.

**Limits**
- Changes are picked up when a file's modification time or size changes. Overwriting a file with the same size within the same instant would not be noticed, which is unlikely in practice.
- A file caught half-written can fail to load. The API then keeps the last good data until the file changes again.

## Step: Example lookup (M-10105)

**Prompt:** "Run it, then look up a member from the review list. Once the page is done, send me a screenshot of that member's 10 titles with the response time, and your prompt notes are pushed to the public GitHub repo." No review list was found in the repo or the uploads, so the member was chosen as the best example ("select it on random or the best suited one which makes a good example").

**Why M-10105:** among members who watched something between Nov 10 and 16, M-10105 has the most of those titles in their top 10: all 3 of 3. No other member has more than 2. Those Nov 10–16 views are not in the training file, so neither the model nor the API had seen them.
- Played in the training file, and hidden from the picks: TT-0064, TT-0051, TT-0063, TT-0055, TT-0054 (all Thriller).
- Watched Nov 10–16, and in the picks: TT-0053 *The Quiet Bidder* (rank 1), TT-0057 *Paper Alibi* (rank 6), TT-0058 *The Night Shift Ledger* (rank 10).

**Result:** with the API and the Streamlit page running, one lookup of M-10105 made one `GET /recommendations/M-10105` → 200 and showed 10 titles with `latency_ms` 16.9 (measured on the page around the live call; the server built the response in 3.1 ms). The first lookup after start-up is the slowest; the benchmark p95 is 3.9 ms.

Screenshot: [`docs/screenshots/M-10105_top_picks.png`](docs/screenshots/M-10105_top_picks.png)

| Rank | Title ID | Title | Genre | Score |
|---|---|---|---|---|
| 1 | TT-0053 | The Quiet Bidder | Thriller | 6.0954 |
| 2 | TT-0028 | Table for Nine Strangers | Comedy | 5.7203 |
| 3 | TT-0074 | Ferry Night Ledger | Crime | 5.2495 |
| 4 | TT-0035 | Plumber Plus One | Comedy | 5.1573 |
| 5 | TT-0068 | Parallel Lanes | Thriller | 5.0709 |
| 6 | TT-0057 | Paper Alibi | Thriller | 5.0039 |
| 7 | TT-0056 | Sealed Orders | Thriller | 4.8184 |
| 8 | TT-0033 | Substitute Teacher Shenanigans | Comedy | 4.6254 |
| 9 | TT-0075 | Velvet Alibi | Crime | 4.5426 |
| 10 | TT-0058 | The Night Shift Ledger | Thriller | 4.5176 |

## Step: Fair test with one cutoff date, and a timeline slide

**Prompt:** "Next is the fair test. On a slide, show a simple timeline with training data before your cutoff date and the held-out data after it. Add one plain sentence on why mixing the two would make the results look better than they really are."

The earlier Hit Rate numbers held out each member's last title, so there was no single cutoff date. As agreed, a new test was run with one cutoff so the slide matches it exactly.

**Changes**
- `scripts/fair_test_nov10.py`: trains the same two-tower model, with the same settings, only on `data/clean/viewing_events_train.csv` (Aug 17 – Nov 9, 3,982 views). It scores on `data/clean/viewing_events_holdout.csv` (Nov 10 – 16, 318 views), which is never used for training or for the popular list. The script checks that the two date ranges don't overlap. Logged to W&B: https://forge.coreweave.com/wandb/ishansingh034-none/netflix-two-tower/runs/bif7jcza
- `reports/fair_test_nov10.md` and `.json`: the results.
- Slide (private claude.ai link, downloadable as PowerPoint or PDF): https://claude.ai/artifact/H7nuxXpFZkBeet4cf84owd. It shows the timeline to scale, with training before the Nov 10 cutoff and held-out data after it, the two Hit Rates, and the sentence: "if held-out views were mixed into training, the model would be tested on answers it had already seen, so its score would look better than it really is."

**Results (Hit Rate@10, 194 members)**

| Model | Hit Rate@10 |
|---|---|
| Taste model (two-tower) | 0.6237 |
| Baseline (popular top 10) | 0.2629 |

**Notes**
- Scored members are those who watched at least one title after the cutoff that they hadn't watched before it; a hit means one of those titles is in their top 10. 56 members who only rewatched were not scored.
- These numbers aren't directly comparable with the earlier test (0.522 and 0.192). That test held out one title per member, while here a member can have several titles after the cutoff, and any one of them counts as a hit.

## Step: storyboard and presentation deck

**What changed.** A 13-slide deck, “Picks that feel like yours” (claude.ai Slides artifact, private until shared: https://claude.ai/artifact/PbtA9mHj32pC926RXMzX2j). The DoorDash and Shopify decks were used as references for structure and style: a cover with a KPI strip, chapter tags, one idea per slide, a source line and speaker notes on each slide. No code or data files changed.

**Structure** (hook → problem → solution demo → context → conclusion):
1. Cover: headline, 0.62 / 0.26 / Nov 10 / 2.45 ms strip, presenter Ishan Singh
2. Storyboard: five frames (irritated member closes the app → tools → Nov 10 split → two-tower → results)
3–4. Problem: the same popular top 10 for all 599 members; it missed the next new watch for 74% of scored members
5–7. Solution demo: the four-step idea, the M-10105 screenshot (16.9 ms) with run commands, and M-10105’s three Nov 10–16 titles at ranks 1, 6 and 10
8–10. Context: six build steps and tools, the two-tower diagram, the fair-test timeline
11–13. Conclusion: results, key insights, Now / Next / Later

**Numbers used, and where they come from.**
- Hit Rate@10 0.62 vs 0.26, 121 vs 51 of 194 members: `reports/fair_test_nov10.json` (single cutoff, Nov 10). The 0.52 / 0.19 leave-last-out figures are not used.
- Qdrant filtered search 2.27 ms p50, 2.45 ms p95: 3,000 timed searches with embedded (in-process) Qdrant on 300 titles. Not measured on a Qdrant server.
- 78% “latest title in favourite genre”: the leave-last-out check on 590 members.
- “Users find titles sooner and stay” is stated as an expectation, not a measured result. The deck names an A/B test as the next step.
