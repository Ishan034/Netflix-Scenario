"""Fair test with one cutoff date: train on Aug 17 - Nov 9, score on Nov 10 - 16.

- Training data: data/clean/viewing_events_train.csv (every event before 2026-11-10).
- Held-out data: data/clean/viewing_events_holdout.csv (2026-11-10 to 2026-11-16). Never used
  in training, for the model or for the popular list.
- Both files are joined to the title catalog on title_id (unknown titles dropped).
- Scored members: those with training history who watched at least one title after the
  cutoff that they had not watched before it. A hit means at least one of those titles is
  in the member's top 10.
- Both top-10 lists exclude titles the member watched before the cutoff. The popular list
  counts views per title in the training data only and is the same ranking for everyone.
- Same two-tower model and settings as scripts/train_two_tower.py; every run is logged to
  Weights & Biases with WANDB_API_KEY read from .env.

Usage: python scripts/fair_test_nov10.py
"""
import json
import os
import random
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn.functional as F
import wandb
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from train_two_tower import CFG, TwoTower  # noqa: E402  same model and settings

ROOT = Path(__file__).resolve().parent.parent
TRAIN = ROOT / "data/clean/viewing_events_train.csv"
HELD_OUT = ROOT / "data/clean/viewing_events_holdout.csv"
CATALOG = ROOT / "Netflix title catalog, November 2026.csv"
CUTOFF = "2026-11-10"
OUT_REPORT = ROOT / "reports"


def main():
    load_dotenv(ROOT / ".env")
    if not os.environ.get("WANDB_API_KEY"):
        raise SystemExit("WANDB_API_KEY not found: add it to .env in the repo root (git-ignored).")
    random.seed(CFG["seed"]); np.random.seed(CFG["seed"]); torch.manual_seed(CFG["seed"])
    k = CFG["k"]

    cat = pd.read_csv(CATALOG)
    keep = ["title_id", "primary_genre", "title_type"]
    train = pd.read_csv(TRAIN).merge(cat[keep], on="title_id", how="inner")
    held = pd.read_csv(HELD_OUT).merge(cat[keep], on="title_id", how="inner")
    assert train.event_datetime.max() < CUTOFF <= held.event_datetime.min(), "cutoff overlap"

    members = sorted(train.member_id.unique())
    m_ix = {m: i for i, m in enumerate(members)}
    titles = cat.title_id.tolist(); t_ix = {t: i for i, t in enumerate(titles)}
    genres = sorted(cat.primary_genre.unique()); types = sorted(cat.title_type.unique())
    t_genre = torch.tensor(cat.primary_genre.map({g: i for i, g in enumerate(genres)}).values)
    t_type = torch.tensor(cat.title_type.map({y: i for i, y in enumerate(types)}).values)
    all_t = torch.arange(len(titles))
    tr_m = torch.tensor(train.member_id.map(m_ix).values)
    tr_t = torch.tensor(train.title_id.map(t_ix).values)
    seen = torch.zeros(len(members), len(titles), dtype=torch.bool); seen[tr_m, tr_t] = True

    # members to score: have training history and watched something new after the cutoff
    targets = {}
    for m, g in held.groupby("member_id"):
        if m in m_ix:
            new = {t_ix[t] for t in g.title_id} - set(np.flatnonzero(seen[m_ix[m]].numpy()))
            if new:
                targets[m] = new
    no_history = held.loc[~held.member_id.isin(m_ix), "member_id"].nunique()
    only_rewatches = held.loc[held.member_id.isin(m_ix), "member_id"].nunique() - len(targets)

    run = wandb.init(project="netflix-two-tower", job_type="fair_test_nov10", config={
        **CFG, "cutoff": CUTOFF, "train_events": len(train), "held_out_events": len(held),
        "train_range": [train.event_datetime.min(), train.event_datetime.max()],
        "held_out_range": [held.event_datetime.min(), held.event_datetime.max()],
        "scored_members": len(targets)})

    model = TwoTower(len(members), len(titles), len(genres), len(types), CFG["member_dim"], CFG["title_dim"])
    opt = torch.optim.Adam(model.parameters(), lr=CFG["lr"], weight_decay=CFG["weight_decay"])
    n = len(tr_m)
    for epoch in range(1, CFG["epochs"] + 1):
        model.train(); perm = torch.randperm(n); total = 0.0
        for s in range(0, n, CFG["batch_size"]):
            b = perm[s:s + CFG["batch_size"]]
            loss = F.cross_entropy(model.members(tr_m[b]) @ model.titles(all_t, t_genre, t_type).T, tr_t[b])
            opt.zero_grad(); loss.backward(); opt.step(); total += loss.item() * len(b)
        wandb.log({"epoch": epoch, "train_loss": total / n})
        print(f"epoch {epoch:2d}  loss {total / n:.4f}")

    model.eval()
    with torch.no_grad():
        M = model.members(torch.arange(len(members))); T = model.titles(all_t, t_genre, t_type)
    scored = sorted(targets)
    s_m = torch.tensor([m_ix[m] for m in scored])
    model_top = (M[s_m] @ T.T).masked_fill(seen[s_m], float("-inf")).topk(k, dim=1).indices.numpy()
    counts = torch.zeros(len(titles)).index_add_(0, tr_t, torch.ones(len(tr_t)))
    pop_top = counts.expand(len(s_m), -1).clone().masked_fill(seen[s_m], float("-inf")) \
        .topk(k, dim=1).indices.numpy()

    def hr(top):
        return float(np.mean([bool(set(top[i]) & targets[m]) for i, m in enumerate(scored)]))

    hr_model, hr_pop = hr(model_top), hr(pop_top)
    print(f"HR@{k}  two-tower {hr_model:.4f}   popular {hr_pop:.4f}   ({len(scored)} members)")

    report = {
        "metric": f"HitRate@{k}", "cutoff": CUTOFF, "two_tower": round(hr_model, 4),
        "popular_top10": round(hr_pop, 4), "scored_members": len(scored),
        "train_events": len(train), "train_range": [train.event_datetime.min(), train.event_datetime.max()],
        "held_out_events": len(held), "held_out_range": [held.event_datetime.min(), held.event_datetime.max()],
        "not_scored_no_training_history": int(no_history), "not_scored_only_rewatches": int(only_rewatches),
        "popular_top10_titles": [titles[i] for i in counts.topk(k).indices.tolist()],
        "wandb_run": run.url, "config": CFG}
    OUT_REPORT.mkdir(exist_ok=True)
    (OUT_REPORT / "fair_test_nov10.json").write_text(json.dumps(report, indent=2))
    (OUT_REPORT / "fair_test_nov10.md").write_text(
        f"# Fair test: one cutoff date ({CUTOFF})\n\n"
        f"Train on {report['train_range'][0]} to {report['train_range'][1]} ({len(train)} events); "
        f"score on {report['held_out_range'][0]} to {report['held_out_range'][1]} ({len(held)} events). "
        "Nothing after the cutoff is used for training.\n\n"
        f"| Model | Hit Rate@{k} |\n|---|---|\n"
        f"| Taste model (two-tower, 64-d, {CFG['epochs']} epochs) | {hr_model:.4f} |\n"
        f"| Baseline (popular top 10 from training views) | {hr_pop:.4f} |\n\n"
        f"- Scored members: {len(scored)}, each with training history and at least one title watched after "
        f"the cutoff that they hadn't watched before it. A hit means one of those titles is in their top 10.\n"
        f"- Not scored: {no_history} members with no training history, {only_rewatches} who only rewatched.\n"
        "- Titles watched before the cutoff are excluded from both top-10 lists.\n"
        f"- W&B run: {run.url}\n")
    wandb.summary.update({f"hr@{k}_two_tower": hr_model, f"hr@{k}_popular": hr_pop})
    run.finish()


if __name__ == "__main__":
    main()
