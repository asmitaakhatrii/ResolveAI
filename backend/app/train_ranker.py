"""Train the orphan-payment ranker and compare it with the rule baselines.

Orphans are split by their true order, so no order appears on both sides.
Evaluation covers every candidate order in the window, not a sample.
"""
import random
import sys

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.config import DATABASE_URL
from app.match_eval import load_adjusted_orders, load_truth
from app.matching import MATCHERS, load_index, load_orphans
from app.models import FaultLabel
from app.ranker import FEATURES, fit_ranker, rank_candidates, training_rows

TRAIN_FRACTION = 0.7
CONFIDENT = 0.9
SEGMENTS = ("all", "clean_order", "adjusted_order")


def split_orphans(orphans, truth, seed=0):
    orders = sorted({truth[o.id] for o in orphans})
    random.Random(seed).shuffle(orders)
    train_orders = set(orders[:int(len(orders) * TRAIN_FRACTION)])
    train = [o for o in orphans if truth[o.id] in train_orders]
    test = [o for o in orphans if truth[o.id] not in train_orders]
    return train, test


def _in_segment(segment: str, true_order: int, adjusted: set[int]) -> bool:
    if segment == "all":
        return True
    return (true_order in adjusted) == (segment == "adjusted_order")


def print_table(test, truth, adjusted, guesses) -> None:
    print(f"{'matcher':20}{'segment':16}{'n':>6}{'coverage':>10}"
          f"{'precision':>11}{'accuracy':>10}")
    for name, guess in guesses.items():
        for segment in SEGMENTS:
            rows = [(guess[o.id], truth[o.id]) for o in test
                    if _in_segment(segment, truth[o.id], adjusted)]
            n = len(rows)
            matched = sum(g is not None for g, _ in rows)
            correct = sum(g == t for g, t in rows if g is not None)
            coverage = matched / n if n else 0.0
            precision = correct / matched if matched else 0.0
            accuracy = correct / n if n else 0.0
            print(f"{name:20}{segment:16}{n:>6}{coverage:>10.3f}"
                  f"{precision:>11.3f}{accuracy:>10.3f}")
        print()


def main(session: Session, run_id: str) -> None:
    truth, _scope = load_truth(session, run_id)
    adjusted = load_adjusted_orders(session)
    index = load_index(session)
    orphans = [o for o in load_orphans(session) if o.id in truth]
    train, test = split_orphans(orphans, truth)
    print(f"run: {run_id}   orphans: {len(orphans)} "
          f"(train {len(train)}, test {len(test)})")

    x, y = training_rows(train, truth, index, random.Random(1))
    print(f"training rows: {len(y)} ({int(y.sum())} positive)")
    model = fit_ranker(x, y)

    guesses = {name: {o.id: matcher(o, index) for o in test}
               for name, matcher in MATCHERS.items()}
    ranked = {o.id: rank_candidates(model, o, index) for o in test}
    guesses["ranker"] = {i: best for i, (best, _p) in ranked.items()}
    guesses[f"ranker_p>={CONFIDENT}"] = {
        i: best if p >= CONFIDENT else None for i, (best, p) in ranked.items()}

    print()
    print_table(test, truth, adjusted, guesses)

    top = sorted(zip(FEATURES, model.feature_importances_), key=lambda t: -t[1])[:6]
    print("top features:", ", ".join(f"{name} ({int(score)})" for name, score in top))


if __name__ == "__main__":
    engine = create_engine(DATABASE_URL)
    with Session(engine) as s:
        rid = sys.argv[1] if len(sys.argv) > 1 else s.scalar(
            select(FaultLabel.run_id).limit(1))
        main(s, rid)
    engine.dispose()