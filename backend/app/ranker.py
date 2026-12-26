"""Features and the LightGBM ranker for orphan-payment matching.

Like matching.py, this module must never read the stored source record on payments.
Training labels are passed in by the caller.
"""
import random

import numpy as np
from lightgbm import LGBMClassifier

from app.matching import OrderIndex, OrderRec, Orphan

FEATURES = [
    "ratio_total", "ratio_balance", "rel_diff_total", "rel_diff_balance",
    "gap_hours", "balance_frac", "linked_frac", "fully_paid", "log_amount",
    "n_candidates", "total_diff_rank", "balance_diff_rank", "gap_rank",
]


def _rank01(values: np.ndarray) -> np.ndarray:
    """0 for the smallest value, 1 for the largest."""
    n = len(values)
    if n <= 1:
        return np.zeros(n)
    return np.argsort(np.argsort(values, kind="stable"), kind="stable") / (n - 1)


def candidate_features(orphan: Orphan, cands: list[OrderRec]) -> np.ndarray:
    a = float(orphan.amount)
    amount = np.array([c.amount for c in cands], dtype=float)
    linked = np.array([c.linked for c in cands], dtype=float)
    gap = np.array([(orphan.captured_at - c.created_at).total_seconds() / 3600
                    for c in cands])
    balance = amount - linked
    rel_total = (a - amount) / a
    rel_balance = (a - balance) / a
    return np.column_stack([
        a / amount,
        a / np.maximum(balance, 1.0),
        rel_total,
        rel_balance,
        gap,
        balance / amount,
        linked / amount,
        (balance <= 0).astype(float),
        np.log1p(amount),
        np.full(len(cands), float(len(cands))),
        _rank01(np.abs(rel_total)),    # how good is this candidate relative to the rest
        _rank01(np.abs(rel_balance)),
        _rank01(gap),
    ])


def training_rows(orphans: list[Orphan], truth: dict[int, int], index: OrderIndex,
                  rng: random.Random, max_negatives: int = 50):
    """All positives plus up to max_negatives random candidates per orphan.

    Features are computed on the full candidate set first, so rank and crowding
    features mean the same thing in training and at evaluation time.
    """
    xs, ys = [], []
    for orphan in orphans:
        cands = index.candidates(orphan.captured_at)
        ids = [c.id for c in cands]
        true_id = truth[orphan.id]
        if true_id not in ids:
            continue  # the true order is outside the window: nothing to learn from
        feats = candidate_features(orphan, cands)
        pos = ids.index(true_id)
        negatives = [i for i in range(len(ids)) if i != pos]
        if len(negatives) > max_negatives:
            negatives = rng.sample(negatives, max_negatives)
        keep = [pos] + negatives
        label = np.zeros(len(keep))
        label[0] = 1.0
        xs.append(feats[keep])
        ys.append(label)
    return np.vstack(xs), np.concatenate(ys)


def fit_ranker(x: np.ndarray, y: np.ndarray) -> LGBMClassifier:
    model = LGBMClassifier(n_estimators=200, learning_rate=0.05, num_leaves=31,
                           min_child_samples=20, random_state=0, verbose=-1)
    model.fit(x, y)
    return model


def rank_candidates(model: LGBMClassifier, orphan: Orphan,
                    index: OrderIndex) -> tuple[int | None, float]:
    """The most likely order and its score, or (None, 0.0) with no candidates.

    Scores are not calibrated probabilities: training subsampled the negatives.
    Use them to rank and to trade coverage against precision, not as real odds.
    """
    cands = index.candidates(orphan.captured_at)
    if not cands:
        return None, 0.0
    scores = model.predict_proba(candidate_features(orphan, cands))[:, 1]
    best = int(np.argmax(scores))
    return cands[best].id, float(scores[best])