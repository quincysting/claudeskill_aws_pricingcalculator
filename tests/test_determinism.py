"""
Determinism tests, offline: a recorded snapshot (tests/fixtures/snapshot, CALC_OFFLINE=1) of
the definitions and price files for 38 cases the real calculator priced
(tests/fixtures/determinism_cases.json: EBS, Secrets Manager, Flink, Shield, Route 53, QuickSight,
DynamoDB, API Gateway; EC2 On-Demand / Savings Plans / Reserved / Spot / daily workload; data
transfer; Aurora and DocumentDB tables; in us-east-1 / eu-west-1 / ap-northeast-1 / sa-east-1,
plus calculator error cases). Price maps added for the EC2/data transfer/table cases are trimmed
to those four regions plus the global entries: the only parts the engine reads for them.

  - replay gives the calculator's own numbers (cost to the cent and status)
  - 25 repeated runs, separate processes with different hash seeds, shuffled service order and
    regrouped estimates all give identical results (byte-identical output files)
  - a changed global decimal context can't leak in; pricing doesn't mutate its input
  - building the same spec twice gives a byte-identical estimate
  - a file missing from the snapshot is an error, never a silent 0

Run:  python tests/test_determinism.py     (or: pytest tests/)
"""

import contextlib
import copy
import decimal
import hashlib
import json
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import calc_build  # noqa: E402
import calc_dt  # noqa: E402
import calc_ec2  # noqa: E402
import calc_ipm  # noqa: E402
import calc_price  # noqa: E402
import calc_utils  # noqa: E402

SNAPSHOT = ROOT / "tests" / "fixtures" / "snapshot"
CASES = json.loads((ROOT / "tests" / "fixtures" / "determinism_cases.json").read_text())["cases"]


@contextlib.contextmanager
def offline(snapshot: Path = SNAPSHOT):
    """Price from the snapshot only, with every in-process cache emptied first."""
    saved = {k: os.environ.get(k) for k in ("CALC_SNAPSHOT", "CALC_OFFLINE")}
    os.environ.update(CALC_SNAPSHOT=str(snapshot), CALC_OFFLINE="1")
    fresh()
    try:
        yield
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        fresh()


def fresh() -> None:
    for f in (calc_utils.load_service, calc_utils.load_locations, calc_utils.load_manifest, calc_utils.load_regions):
        f.cache_clear()
    calc_price._PRICE_FILES.clear()
    calc_price._SPLIT.clear()
    for cache in (calc_ec2._FILES, calc_ec2._LISTS, calc_dt._TABLES, calc_ipm._FILES):
        cache.clear()
    calc_utils.FETCHED.clear()


def canonical(x) -> str:
    return json.dumps(x, sort_keys=True, separators=(",", ":"))


def estimate_of(cases: list) -> dict:
    est = calc_build.build_estimate({"name": "determinism", "services": []})
    est["metaData"]["createdOn"] = "2026-11-29T00:00:00.000Z"
    est["services"] = {c["id"]: c["service"] for c in cases}
    return est


def same_as_calculator(got: dict, calc: dict) -> bool:
    return (got["serviceCost"] == calc["serviceCost"] and (got["status"] or None) == calc["status"]
            and [s["serviceCost"] for s in got["subServices"]] == [s["serviceCost"] for s in calc["subServices"]])


def test_replay_gives_the_calculator_numbers():
    with offline():
        for c in CASES:
            got = calc_price.price_service(c["service"])
            assert same_as_calculator(got, c["calculator"]), (c["id"], got, c["calculator"])


def test_repeated_runs_are_identical():
    with offline():
        first = canonical(calc_price.price_estimate(estimate_of(CASES)))
    for _ in range(25):
        with offline():
            assert canonical(calc_price.price_estimate(estimate_of(CASES))) == first


def test_separate_processes_write_identical_files():
    with tempfile.TemporaryDirectory() as tmp:
        est = Path(tmp, "estimate.json")
        est.write_text(json.dumps(estimate_of(CASES)), encoding="utf-8")
        digests = set()
        for seed in ("0", "1", "4242", "random"):
            out = Path(tmp, f"priced_{seed}.json")
            env = {**os.environ, "PYTHONHASHSEED": seed, "CALC_SNAPSHOT": str(SNAPSHOT), "CALC_OFFLINE": "1"}
            subprocess.run([sys.executable, str(ROOT / "scripts" / "calc_price.py"), str(est), "-o", str(out)],
                           env=env, capture_output=True, check=False)
            digests.add(hashlib.sha256(out.read_bytes()).hexdigest())
        assert len(digests) == 1, digests


def test_service_order_and_grouping_do_not_matter():
    with offline():
        base = calc_price.price_estimate(estimate_of(CASES))["priced"]
    for seed in range(5):
        cases = CASES[:]
        random.Random(seed).shuffle(cases)
        est = estimate_of([])
        half = len(cases) // 2  # half at the root, half in nested groups
        est["services"] = {c["id"]: c["service"] for c in cases[:half]}
        est["groups"] = {"grp-a": {"name": "a", "services": {c["id"]: c["service"] for c in cases[half:half + 5]},
                                   "groups": {"grp-b": {"name": "b", "services": {
                                       c["id"]: c["service"] for c in cases[half + 5:]}}}}}
        with offline():
            got = calc_price.price_estimate(est)["priced"]
        assert {k: canonical(v) for k, v in got.items()} == {k: canonical(v) for k, v in base.items()}


def test_global_decimal_context_cannot_leak_in():
    with offline():
        expected = canonical(calc_price.price_estimate(estimate_of(CASES))["priced"])
    ctx = decimal.getcontext()
    saved = ctx.prec, ctx.rounding
    ctx.prec, ctx.rounding = 5, decimal.ROUND_DOWN
    try:
        with offline():
            assert canonical(calc_price.price_estimate(estimate_of(CASES))["priced"]) == expected
    finally:
        ctx.prec, ctx.rounding = saved


def test_pricing_does_not_mutate_the_estimate():
    est = estimate_of(CASES)
    before = copy.deepcopy(est)
    with offline():
        calc_price.price_estimate(est)
    assert est == before


def test_build_is_reproducible():
    spec = {"name": "repro", "groups": [{"name": "g", "services": [
        {k: c["service"][k] for k in ("serviceCode", "region", "calculationComponents") if k in c["service"]}
        for c in CASES[:6] if "calculationComponents" in c["service"]]}]}
    os.environ["SOURCE_DATE_EPOCH"] = "1764374400"
    try:
        with offline():
            a = canonical(calc_build.build_estimate(copy.deepcopy(spec)))
        with offline():
            b = canonical(calc_build.build_estimate(copy.deepcopy(spec)))
        assert a == b
        edited = copy.deepcopy(spec)
        edited["groups"][0]["services"][0]["calculationComponents"] = {}
        with offline():
            c = calc_build.build_estimate(edited)
        assert sorted(c["groups"]) == sorted(json.loads(a)["groups"])  # same ids after an edit
        assert sorted(next(iter(c["groups"].values()))["services"]) == \
            sorted(next(iter(json.loads(a)["groups"].values()))["services"])
    finally:
        del os.environ["SOURCE_DATE_EPOCH"]


def test_missing_snapshot_file_fails_closed():
    with tempfile.TemporaryDirectory() as empty, offline(Path(empty)):
        try:
            calc_price.price_service(CASES[0]["service"])
        except RuntimeError as e:
            assert "CALC_OFFLINE" in str(e)
        else:
            raise AssertionError("expected an error without network or snapshot")


def test_provenance_names_every_input():
    with offline():
        result = calc_price.price_estimate(estimate_of(CASES))
    index = dict(line.rstrip("\n").split("\t")[::-1] for line in (SNAPSHOT / "index.tsv").open(encoding="utf-8"))
    assert result["inputs"] and set(result["inputs"]) <= set(index)
    for url, meta in result["inputs"].items():
        import gzip
        body = gzip.decompress((SNAPSHOT / index[url]).read_bytes())
        assert meta["sha256"] == hashlib.sha256(body).hexdigest()


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"ok  {name}")
    print(f"\n{len(tests)} passed")
