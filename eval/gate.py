"""Quality gate: compare a run with the saved baseline of the same subset, and with fixed floors.

FAIL when any of these is true (all limits are `eval_*` settings in app/core/config.py):
  * a gated metric dropped by more than `eval_max_drop_points` against the baseline;
  * a gated metric could be measured in the baseline but not now;
  * a metric is below its floor in `eval_min_scores`;
  * more permission leaks than `eval_max_permission_leaks` (0);
  * the 95th-percentile answer time is more than `eval_gate_speed_pct` % slower than the baseline.

Baselines live in `eval/reports/baseline_<subset>.json`, so a 50-question run is never compared
with a 150-question run.
"""

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.core.config import Settings


@dataclass
class GateResult:
    passed: bool
    failures: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # metric → {"baseline": x, "now": y, "change": y - x}
    changes: dict[str, dict] = field(default_factory=dict)
    baseline_run: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def baseline_path(settings: Settings, subset: str) -> Path:
    return Path(settings.eval_reports_dir) / f"baseline_{subset}.json"


def load_baseline(settings: Settings, subset: str) -> dict | None:
    p = baseline_path(settings, subset)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def save_baseline(results: dict, settings: Settings) -> Path:
    p = baseline_path(settings, results["subset"])
    p.parent.mkdir(parents=True, exist_ok=True)
    keep = {k: results[k] for k in ("subset", "run", "created", "question_ids", "setup", "summary")}
    p.write_text(json.dumps(keep, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return p


def check(results: dict, baseline: dict | None, settings: Settings) -> GateResult:
    summary = results["summary"]
    now = summary["metrics"]
    g = GateResult(passed=True)

    for name, floor in settings.eval_min_scores.items():
        value = now.get(name)
        if value is None:
            g.failures.append(f"{name} could not be measured (floor {floor:g})")
        elif value < floor:
            g.failures.append(f"{name} is {value:g}, below the floor of {floor:g}")

    leaks = summary["permission_leaks"]
    if len(leaks) > settings.eval_max_permission_leaks:
        g.failures.append(f"{len(leaks)} permission leak(s): {', '.join(leaks)}")

    if baseline is None:
        g.notes.append("No baseline yet: this run becomes the baseline.")
    else:
        g.baseline_run = baseline.get("run")
        before = baseline["summary"]["metrics"]
        if set(baseline.get("question_ids", [])) != set(results.get("question_ids", [])):
            g.notes.append("The questions differ from the baseline's (golden set changed).")
        for name in settings.eval_gated_metrics:
            b, n = before.get(name), now.get(name)
            if b is None:
                continue
            if n is None:
                g.failures.append(f"{name} was {b:g} in the baseline but could not be measured")
                continue
            change = round(n - b, 1)
            g.changes[name] = {"baseline": b, "now": n, "change": change}
            if change < -settings.eval_max_drop_points:
                g.failures.append(f"{name} dropped {-change:g} points ({b:g} → {n:g}); "
                                  f"limit {settings.eval_max_drop_points:g}")  # fmt: skip
        b95 = baseline["summary"]["speed"].get("p95_seconds")
        n95 = summary["speed"].get("p95_seconds")
        if b95 and n95:
            slower = (n95 / b95 - 1) * 100
            g.changes["p95_seconds"] = {"baseline": b95, "now": n95, "change": round(n95 - b95, 2)}
            if slower > settings.eval_gate_speed_pct:
                g.failures.append(f"answers are {slower:.0f}% slower at the 95th percentile "
                                  f"({b95:g} s → {n95:g} s); limit "
                                  f"{settings.eval_gate_speed_pct:g}%")  # fmt: skip
    g.passed = not g.failures
    return g
