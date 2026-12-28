# API task prompt

Attached file: `Top_Picks_Recommendation_Response_Contract.json` (stored in this repo as `contracts/top_picks_response.schema.json`).

> According to the response contract build an API using Qdrant. First load All 300 title vectors, Friday's new series included, pick exactly 10 picks per member, picks are to be ordered by score from highest to lowest, no title_id appears twice. Four item fields matching the cataog. Unknown member gets a 404 error. Any played title is hidden, Friday's new series stays eligible. Unknown member gets a 404, no fallback
