# Hit Rate@10: two-tower vs. popular top 10

| Model | Hit Rate@10 |
|---|---|
| Two-tower (64-d member / 64-d title, 10 epochs) | 0.5220 |
| Popular top 10 (training view counts) | 0.1915 |

- Scored members: 590 (each member's last watched title held out; 9 members had no other events and were not scored).
- Training events: 3226 of 3982 after the catalog join (3982 in `viewing_events_train.csv`). All of a member's events on the held-out title are excluded from training.
- Titles the member already watched in training are excluded from both top-10 lists.
- Popular top 10: TT-0276, TT-0051, TT-0026, TT-0076, TT-0001, TT-0176, TT-0129, TT-0005, TT-0002, TT-0053
- W&B run: https://forge.coreweave.com/wandb/ishansingh034-none/netflix-two-tower/runs/vcp4epf3
