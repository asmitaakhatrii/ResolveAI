"""Score orphan-payment matchers against the answer key (evaluation only)."""
import sys

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.config import DATABASE_URL
from app.matching import MATCHERS, load_index, load_orphans
from app.models import FaultLabel, Order, Payment


def load_truth(session: Session, run_id: str) -> tuple[dict[int, int], str]:
    """Map each orphaned payment id to its true order id. Evaluation and training only."""
    labels = session.execute(
        select(FaultLabel.entity_id, FaultLabel.details)
        .where(FaultLabel.run_id == run_id, FaultLabel.fault_type == "orphan_payment")
    ).all()
    scope = labels[0][1].get("scope", "any") if labels else "any"

    ids = [entity_id for entity_id, _ in labels]
    true_external = {}
    for i in range(0, len(ids), 1000):
        for pid, raw in session.execute(
                select(Payment.id, Payment.raw).where(Payment.id.in_(ids[i:i + 1000]))):
            true_external[pid] = raw["order_id"]
    order_ids = dict(session.execute(select(Order.external_id, Order.id)).all())
    return {pid: order_ids[ext] for pid, ext in true_external.items()}, scope


def load_adjusted_orders(session: Session) -> set[int]:
    """Ids of orders whose total was adjusted by noise injection."""
    rows = session.execute(text(
        "SELECT id FROM orders WHERE JSON_EXTRACT(raw, '$._adjusted_from') IS NOT NULL"
    )).all()
    return {r[0] for r in rows}


def evaluate_matching(session: Session, run_id: str) -> dict:
    truth, scope = load_truth(session, run_id)
    index = load_index(session)
    orphans = [o for o in load_orphans(session) if o.id in truth]
    results = {}
    for name, matcher in MATCHERS.items():
        matched = correct = 0
        for orphan in orphans:
            guess = matcher(orphan, index)
            if guess is None:
                continue
            matched += 1
            correct += guess == truth[orphan.id]
        results[name] = {"n": len(orphans), "matched": matched, "correct": correct}
    return {"scope": scope, "results": results}


def print_report(run_id: str, report: dict) -> None:
    results = report["results"]
    n = next(iter(results.values()))["n"] if results else 0
    print(f"run: {run_id}   orphan scope: {report['scope']}   orphans: {n}")
    print(f"{'matcher':18}{'matched':>9}{'correct':>9}{'coverage':>10}"
          f"{'precision':>11}{'accuracy':>10}")
    for name, r in results.items():
        coverage = r["matched"] / r["n"] if r["n"] else 0.0
        precision = r["correct"] / r["matched"] if r["matched"] else 0.0
        accuracy = r["correct"] / r["n"] if r["n"] else 0.0
        print(f"{name:18}{r['matched']:>9}{r['correct']:>9}{coverage:>10.3f}"
              f"{precision:>11.3f}{accuracy:>10.3f}")


if __name__ == "__main__":
    engine = create_engine(DATABASE_URL)
    with Session(engine) as s:
        run_id = sys.argv[1] if len(sys.argv) > 1 else s.scalar(
            select(FaultLabel.run_id).limit(1))
        print_report(run_id, evaluate_matching(s, run_id))
    engine.dispose()