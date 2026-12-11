
## 2026-12-12 · Leakage alarm replaced by a shuffled-label control

- **What:** CP1 P1.6. Old rule: raise if validation PR-AUC > 0.995. New rule: before training, train
  one model on shuffled labels (seed 1, 50 trees, no early stopping); raise if its validation
  PR-AUC > 0.5. A validation PR-AUC above 0.995 is printed as a note only.
- **Why unavoidable:** the old rule fired on real PaySim (seed 1 validation PR-AUC 1.0000) although
  the code does not leak: a shuffled-label model scored 0.055 on test (fraud rate 0.015), a planted
  leak scores 1.0. The separation comes from PaySim's exact-drain pattern (fraud amount equals the
  sender's balance), which is now documented in `docs/metrics.md`.
- **Affected:** `ml/train_champion.py`, `ml/train.py` (optional early stopping),
  `ml/final_test.py`, `tests/unit/test_train_champion.py`, `docs/checkpoints/CP1.md`,
  `PUSHKAR_WORKPLAN.md` P1.6. Supersedes master section 9's "Leakage alarm" bullet.
- **Approved by:** Pushkar, Harjot (pending)
