import pytest

from reposcope.eval import Result, acc_at_k, aggregate, all_at_k, mrr, recall_at_k


def test_acc_any_gold_in_top_k() -> None:
    ranked = ["a.py", "b.py", "c.py"]
    assert acc_at_k(ranked, {"b.py"}, 1) == 0.0
    assert acc_at_k(ranked, {"b.py"}, 2) == 1.0
    assert acc_at_k(ranked, {"b.py", "z.py"}, 3) == 1.0  # any, not all


def test_all_at_k_requires_every_gold() -> None:
    ranked = ["a.py", "b.py", "c.py"]
    assert all_at_k(ranked, {"a.py", "c.py"}, 2) == 0.0
    assert all_at_k(ranked, {"a.py", "c.py"}, 3) == 1.0
    assert all_at_k(ranked, {"a.py", "z.py"}, 10) == 0.0


def test_recall_and_mrr() -> None:
    ranked = ["x", "a", "y", "b"]
    assert recall_at_k(ranked, {"a", "b"}, 2) == 0.5
    assert recall_at_k(ranked, {"a", "b"}, 4) == 1.0
    assert mrr(ranked, {"a", "b"}) == 0.5
    assert mrr(ranked, {"q"}) == 0.0


def test_duplicates_are_collapsed() -> None:
    ranked = ["x", "x", "x", "a"]
    assert acc_at_k(ranked, {"a"}, 2) == 1.0
    assert mrr(ranked, {"a"}) == 0.5


def test_empty_inputs() -> None:
    assert acc_at_k([], {"a"}, 5) == 0.0
    assert acc_at_k(["a"], set(), 5) == 0.0
    assert all_at_k(["a"], set(), 5) == 0.0
    assert recall_at_k(["a"], set(), 5) == 0.0
    assert mrr([], set()) == 0.0
    assert acc_at_k(["a"], {"a"}, 100) == 1.0  # k larger than ranking


def test_invalid_k() -> None:
    with pytest.raises(ValueError):
        acc_at_k(["a"], {"a"}, 0)


def _r(iid: str, repo: str, files: list[str], gold: set[str], funcs: set[str] | None = None) -> Result:
    return Result(
        instance_id=iid,
        repo=repo,
        ranked_files=files,
        ranked_functions=["f.py::g"],
        gold_files=frozenset(gold),
        gold_functions=frozenset(funcs or set()),
        cost_usd=0.01,
        latency_s=2.0,
        tokens=100,
    )


def test_aggregate_overall_and_per_repo() -> None:
    results = [
        _r("1", "o/a", ["x.py", "y.py"], {"x.py"}, {"f.py::g"}),
        _r("2", "o/a", ["x.py", "y.py"], {"y.py"}),
        _r("3", "o/b", ["q.py"], {"z.py"}),
    ]
    agg = aggregate(results, ks=(1, 2))
    ov = agg["overall"]
    assert ov["n"] == 3
    assert ov["file"]["acc@1"] == pytest.approx(1 / 3)
    assert ov["file"]["acc@2"] == pytest.approx(2 / 3)
    assert ov["file"]["mrr"] == pytest.approx((1 + 0.5 + 0) / 3)
    # only instance 1 has gold functions
    assert ov["function"]["n"] == 1
    assert ov["function"]["acc@1"] == 1.0
    assert ov["cost_usd_total"] == pytest.approx(0.03)
    assert ov["tokens_mean"] == 100
    assert set(agg["per_repo"]) == {"o/a", "o/b"}
    assert agg["per_repo"]["o/a"]["file"]["acc@2"] == 1.0
    assert agg["per_repo"]["o/b"]["file"]["acc@2"] == 0.0
    assert agg["per_repo"]["o/b"]["function"] == {"n": 0.0}


def test_aggregate_empty() -> None:
    agg = aggregate([])
    assert agg["overall"]["n"] == 0
    assert agg["per_repo"] == {}


def test_percentile_nearest_rank_and_latency_fields() -> None:
    from reposcope.eval.metrics import percentile

    xs = [float(i) for i in range(1, 21)]           # 1..20
    assert percentile(xs, 95) == 19.0 and percentile(xs, 50) == 10.0 and percentile(xs, 100) == 20.0
    assert percentile([], 95) == 0.0
    with pytest.raises(ValueError):
        percentile(xs, 0)
    rs = [Result(str(i), "r", [], [], frozenset(), frozenset(), latency_s=x) for i, x in enumerate(xs)]
    o = aggregate(rs)["overall"]
    assert (o["latency_s_p50"], o["latency_s_p95"], o["latency_s_max"]) == (10.0, 19.0, 20.0)
