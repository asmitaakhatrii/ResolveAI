"""Score detector output against the answer key. The only module that reads fault_labels."""
import sys
from dataclasses import dataclass

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.config import DATABASE_URL
from app.detectors import detect_all
from app.models import FaultLabel


@dataclass
class Score:
    tp: int
    fp: int
    fn: int

    @property
    def precision(self) -> float:
        # zero_division convention: no detections means no false alarms
        return self.tp / (self.tp + self.fp) if (self.tp + self.fp) else 1.0

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if (self.tp + self.fn) else 1.0


def score(detected: set, truth: set) -> Score:
    return Score(tp=len(detected & truth), fp=len(detected - truth), fn=len(truth - detected))


def evaluate(session: Session, run_id: str) -> dict[str, Score]:
    detected: dict[str, set] = {}
    for f in detect_all(session):
        detected.setdefault(f.fault_type, set()).add((f.entity_type, f.entity_id))

    truth: dict[str, set] = {}
    labels = session.execute(select(
        FaultLabel.fault_type, FaultLabel.entity_type, FaultLabel.entity_id,
    ).where(FaultLabel.run_id == run_id)).all()
    for fault_type, entity_type, entity_id in labels:
        truth.setdefault(fault_type, set()).add((entity_type, entity_id))

    return {t: score(detected.get(t, set()), truth.get(t, set()))
            for t in sorted(set(detected) | set(truth))}


def print_report(results: dict[str, Score]) -> None:
    print(f"{'fault_type':22}{'TP':>6}{'FP':>6}{'FN':>6}{'precision':>11}{'recall':>9}")
    for fault_type, s in results.items():
        print(f"{fault_type:22}{s.tp:>6}{s.fp:>6}{s.fn:>6}{s.precision:>11.3f}{s.recall:>9.3f}")


if __name__ == "__main__":
    engine = create_engine(DATABASE_URL)
    with Session(engine) as s:
        run_id = sys.argv[1] if len(sys.argv) > 1 else s.scalar(select(FaultLabel.run_id).limit(1))
        print(f"run: {run_id}")
        print_report(evaluate(s, run_id))
    engine.dispose()