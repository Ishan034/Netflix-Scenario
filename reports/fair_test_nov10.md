# Fair test: one cutoff date (2026-11-10)

Train on 2026-08-17 to 2026-11-09 (3982 events); score on 2026-11-10 to 2026-11-16 (318 events). Nothing after the cutoff is used for training.

| Model | Hit Rate@10 |
|---|---|
| Taste model (two-tower, 64-d, 10 epochs) | 0.6237 |
| Baseline (popular top 10 from training views) | 0.2629 |

- Scored members: 194, each with training history and at least one title watched after the cutoff that they hadn't watched before it. A hit means one of those titles is in their top 10.
- Not scored: 0 members with no training history, 56 who only rewatched.
- Titles watched before the cutoff are excluded from both top-10 lists.
- W&B run: https://forge.coreweave.com/wandb/ishansingh034-none/netflix-two-tower/runs/bif7jcza
