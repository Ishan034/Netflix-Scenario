"""Two-tower recommender (PyTorch) vs. popular top-10 baseline, scored by Hit Rate@10.

Data   : data/clean/viewing_events_train.csv joined to the title catalog on title_id
         (events whose title_id is not in the catalog are dropped).
Holdout: each member's last watched title (latest event_datetime, ties broken by event_id).
         Every event of that member on that title is removed from training.
Logging: every run is logged to Weights & Biases. WANDB_API_KEY is read from .env
         (git-ignored) and is never written in code.

Usage: python scripts/train_two_tower.py
"""
import json
import os
import random
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import torch.nn.functional as F
import wandb
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
EVENTS = ROOT / "data/clean/viewing_events_train.csv"
CATALOG = ROOT / "Netflix title catalog, November 2026.csv"
OUT_MODEL = ROOT / "models"
OUT_REPORT = ROOT / "reports"

CFG = dict(member_dim=64, title_dim=64, epochs=10, batch_size=256, lr=1e-2,
           weight_decay=1e-5, k=10, seed=42)


class TwoTower(nn.Module):
    """Member tower: ID embedding -> MLP. Title tower: ID + genre + type embeddings -> MLP."""

    def __init__(self, n_members, n_titles, n_genres, n_types, dim_m, dim_t):
        super().__init__()
        self.member_emb = nn.Embedding(n_members, dim_m)
        self.member_mlp = nn.Sequential(nn.Linear(dim_m, dim_m), nn.ReLU(), nn.Linear(dim_m, dim_m))
        self.title_emb = nn.Embedding(n_titles, dim_t)
        self.genre_emb = nn.Embedding(n_genres, dim_t)
        self.type_emb = nn.Embedding(n_types, dim_t)
        self.title_mlp = nn.Sequential(nn.Linear(dim_t, dim_t), nn.ReLU(), nn.Linear(dim_t, dim_t))

    def members(self, idx):
        return self.member_mlp(self.member_emb(idx))

    def titles(self, idx, genre, ttype):
        return self.title_mlp(self.title_emb(idx) + self.genre_emb(genre) + self.type_emb(ttype))


def hit_rate(topk: np.ndarray, targets: np.ndarray) -> float:
    return float((topk == targets[:, None]).any(axis=1).mean())


def main():
    load_dotenv(ROOT / ".env")
    if not os.environ.get("WANDB_API_KEY"):
        raise SystemExit("WANDB_API_KEY not found: add it to .env in the repo root (git-ignored).")

    random.seed(CFG["seed"]); np.random.seed(CFG["seed"]); torch.manual_seed(CFG["seed"])

    # ---- data: join to catalog, drop events with unknown titles --------------------------
    cat = pd.read_csv(CATALOG)
    ev = pd.read_csv(EVENTS)
    n_raw = len(ev)
    ev = ev.merge(cat[["title_id", "primary_genre", "title_type"]], on="title_id", how="inner")
    n_joined = len(ev)

    # ---- holdout: each member's last watched title ----------------------------------------
    ev = ev.sort_values(["member_id", "event_datetime", "event_id"])
    holdout = ev.groupby("member_id").tail(1)
    pair = ev.set_index(["member_id", "title_id"]).index
    held_pairs = holdout.set_index(["member_id", "title_id"]).index
    train = ev[~pair.isin(held_pairs)]                      # never train on the held-out title
    assert train.merge(holdout[["member_id", "title_id"]]).empty
    scored = holdout[holdout.member_id.isin(train.member_id)]  # members with >=1 training event

    # ---- index maps (title space = full catalog) ------------------------------------------
    members = sorted(ev.member_id.unique())
    m_ix = {m: i for i, m in enumerate(members)}
    titles = cat.title_id.tolist()
    t_ix = {t: i for i, t in enumerate(titles)}
    genres = sorted(cat.primary_genre.unique()); g_ix = {g: i for i, g in enumerate(genres)}
    types = sorted(cat.title_type.unique()); y_ix = {y: i for i, y in enumerate(types)}
    t_genre = torch.tensor(cat.primary_genre.map(g_ix).values)
    t_type = torch.tensor(cat.title_type.map(y_ix).values)
    all_t = torch.arange(len(titles))

    tr_m = torch.tensor(train.member_id.map(m_ix).values)
    tr_t = torch.tensor(train.title_id.map(t_ix).values)

    # seen-in-training mask, used to exclude already-watched titles from every top 10
    seen = torch.zeros(len(members), len(titles), dtype=torch.bool)
    seen[tr_m, tr_t] = True

    run = wandb.init(project="netflix-two-tower", job_type="train", config={
        **CFG, "events_file": EVENTS.name, "n_events_raw": n_raw, "n_events_joined": n_joined,
        "n_train_events": len(train), "n_members": len(members), "n_titles": len(titles),
        "n_scored_members": len(scored)})

    # ---- train: full softmax over the catalog ---------------------------------------------
    model = TwoTower(len(members), len(titles), len(genres), len(types), CFG["member_dim"], CFG["title_dim"])
    opt = torch.optim.Adam(model.parameters(), lr=CFG["lr"], weight_decay=CFG["weight_decay"])
    n = len(tr_m)
    for epoch in range(1, CFG["epochs"] + 1):
        model.train()
        perm = torch.randperm(n); total = 0.0
        for s in range(0, n, CFG["batch_size"]):
            b = perm[s:s + CFG["batch_size"]]
            logits = model.members(tr_m[b]) @ model.titles(all_t, t_genre, t_type).T
            loss = F.cross_entropy(logits, tr_t[b])
            opt.zero_grad(); loss.backward(); opt.step()
            total += loss.item() * len(b)
        wandb.log({"epoch": epoch, "train_loss": total / n})
        print(f"epoch {epoch:2d}  loss {total / n:.4f}")

    # ---- evaluate Hit Rate@10 -------------------------------------------------------------
    k = CFG["k"]
    model.eval()
    with torch.no_grad():
        M = model.members(torch.arange(len(members)))
        T = model.titles(all_t, t_genre, t_type)
    s_m = torch.tensor(scored.member_id.map(m_ix).values)
    targets = scored.title_id.map(t_ix).values

    scores = (M[s_m] @ T.T).masked_fill(seen[s_m], float("-inf"))
    model_top = scores.topk(k, dim=1).indices.numpy()

    # popular list: view counts per title in the training data only, same ranking for everyone
    counts = torch.zeros(len(titles)).index_add_(0, tr_t, torch.ones(len(tr_t)))
    pop_scores = counts.expand(len(s_m), -1).clone().masked_fill(seen[s_m], float("-inf"))
    pop_top = pop_scores.topk(k, dim=1).indices.numpy()
    popular_top10 = [titles[i] for i in counts.topk(k).indices.tolist()]

    hr_model, hr_pop = hit_rate(model_top, targets), hit_rate(pop_top, targets)
    print(f"HR@{k}  two-tower {hr_model:.4f}   popular {hr_pop:.4f}   ({len(scored)} members)")

    # ---- save artifacts -------------------------------------------------------------------
    OUT_MODEL.mkdir(exist_ok=True); OUT_REPORT.mkdir(exist_ok=True)
    torch.save({"state_dict": model.state_dict(), "config": CFG, "members": members, "titles": titles,
                "genres": genres, "types": types}, OUT_MODEL / "two_tower.pt")
    pd.DataFrame(M.numpy(), index=pd.Index(members, name="member_id"),
                 columns=[f"d{i}" for i in range(CFG["member_dim"])]).round(6).to_csv(OUT_MODEL / "member_vectors.csv")
    pd.DataFrame(T.numpy(), index=pd.Index(titles, name="title_id"),
                 columns=[f"d{i}" for i in range(CFG["title_dim"])]).round(6).to_csv(OUT_MODEL / "title_vectors.csv")

    report = {"metric": f"HitRate@{k}", "two_tower": round(hr_model, 4), "popular_top10": round(hr_pop, 4),
              "scored_members": len(scored), "members_without_training_history": len(holdout) - len(scored),
              "train_events": len(train), "events_after_catalog_join": n_joined, "events_raw": n_raw,
              "popular_top10_titles": popular_top10, "wandb_run": run.url, "config": CFG}
    (OUT_REPORT / "hit_rate_report.json").write_text(json.dumps(report, indent=2))
    (OUT_REPORT / "hit_rate_report.md").write_text(
        f"# Hit Rate@{k}: two-tower vs. popular top 10\n\n"
        f"| Model | Hit Rate@{k} |\n|---|---|\n"
        f"| Two-tower (64-d member / 64-d title, {CFG['epochs']} epochs) | {hr_model:.4f} |\n"
        f"| Popular top 10 (training view counts) | {hr_pop:.4f} |\n\n"
        f"- Scored members: {len(scored)} (each member's last watched title held out; "
        f"{len(holdout) - len(scored)} members had no other events and were not scored).\n"
        f"- Training events: {len(train)} of {n_joined} after the catalog join ({n_raw} in "
        f"`{EVENTS.name}`). All of a member's events on the held-out title are excluded from training.\n"
        f"- Titles the member already watched in training are excluded from both top-10 lists.\n"
        f"- Popular top 10: {', '.join(popular_top10)}\n"
        f"- W&B run: {run.url}\n")

    wandb.summary.update({f"hr@{k}_two_tower": hr_model, f"hr@{k}_popular": hr_pop})
    wandb.log({"hit_rate": wandb.Table(columns=["model", f"hr@{k}"],
                                       data=[["two_tower", hr_model], ["popular_top10", hr_pop]])})
    art = wandb.Artifact("two_tower_model", type="model")
    for f in ["two_tower.pt", "member_vectors.csv", "title_vectors.csv"]:
        art.add_file(str(OUT_MODEL / f))
    art.add_file(str(OUT_REPORT / "hit_rate_report.json"))
    run.log_artifact(art)
    run.finish()


if __name__ == "__main__":
    main()
