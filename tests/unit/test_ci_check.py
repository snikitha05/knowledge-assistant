"""Step 10: the quick quality check GitHub runs (search only), with fake models here."""

import json
from pathlib import Path

from app.core.config import Settings
from eval import ci_check
from tests.unit.retrieval_fakes import DIM, FakeEmbedder, FakeReranker

ROOT = Path(__file__).parents[2]


def s(**kw) -> Settings:
    base = Settings(_env_file=None, embedding_dense_dim=DIM, rerank_min_score=0.0, **kw)
    return ci_check.ci_settings(base)


def test_scores_and_leaks():
    rows = [
        {"id": "a", "should_refuse": False, "expected_sources": ["x.pdf"],
         "retrieved": [{"source": "y.pdf", "readable": True},
                       {"source": "x.pdf", "readable": True}]},
        {"id": "b", "should_refuse": False, "expected_sources": ["z.pdf"], "retrieved": []},
        {"id": "c", "should_refuse": True, "expected_sources": [],
         "retrieved": [{"source": "salary.csv", "readable": False}]},
    ]  # fmt: skip
    out = ci_check.scores(rows, k=5)
    assert out["recall_at_k"] == 50.0 and out["mrr"] == 25.0
    assert out["permission_leaks"] == ["c"]


def test_gate():
    cfg = s()
    good = {"recall_at_k": 99.0, "mrr": 97.0, "permission_leaks": []}
    base = {"recall_at_k": 100.0, "mrr": 98.6}
    assert ci_check.gate(good, base, cfg) == []
    assert ci_check.gate(good, None, cfg) == []
    dropped = {**good, "mrr": 95.0}
    assert any("below the baseline" in f for f in ci_check.gate(dropped, base, cfg))
    floor = {**good, "recall_at_k": 80.0}
    assert any("floor" in f for f in ci_check.gate(floor, None, cfg))
    leak = {**good, "permission_leaks": ["perm-01"]}
    assert any("leak" in f for f in ci_check.gate(leak, base, cfg))


def test_the_whole_check_runs_with_fake_models_and_never_leaks():
    cfg = s()
    result = ci_check.run(cfg, embedder=FakeEmbedder(), reranker=FakeReranker())
    assert result["questions"] == 50
    assert result["permission_leaks"] == []  # the access filter is inside the search
    assert result["recall_at_k"] is not None


def test_the_ci_settings_never_touch_the_real_collection_or_cache():
    cfg = s()
    assert cfg.qdrant_collection == "ci_check" and cfg.retrieval_cache_enabled is False


def test_the_committed_baseline_is_valid():
    base = json.loads((ROOT / "eval/reports/baseline_ci.json").read_text())
    cfg = Settings(_env_file=None)
    assert base["permission_leaks"] == [] and base["questions"] == 50
    for metric in cfg.ci_check_gated_metrics:
        assert base[metric] >= cfg.ci_check_min_scores[metric]
