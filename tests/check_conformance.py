"""
Conformance: re-price every recorded case with calc_price.py and compare with what the real
calculator computed for it (tests/conformance/cases.json.gz: 3,806 service cases over 429
service codes in 6 regions, UI defaults plus seeded non-zero variants, incl. EC2, data transfer
and table inputs; plus 5 whole estimates the calculator refuses to load, replayed through the
EC2 loader check).

A case passes only if serviceCost (every key, to the cent), status and every sub-service
cost are identical. Needs network, or CALC_SNAPSHOT/CALC_OFFLINE with a recorded snapshot.

  python tests/check_conformance.py            # all cases
  python tests/check_conformance.py --limit 200
  python tests/check_conformance.py --update-inputs   # all match: re-pin the input hashes

Exit 0: all match. 1: a mismatch while every input file is unchanged since capture (engine
bug). 3: mismatches, but AWS has changed input files since capture (re-capture the cases:
prices moved, the engine may still be right).
"""

import argparse
import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import calc_ec2  # noqa: E402
import calc_price  # noqa: E402
from calc_utils import FETCHED  # noqa: E402


def same(engine: dict, calc: dict) -> bool:
    return (engine.get("serviceCost") == calc["serviceCost"] and (engine.get("status") or None) == calc["status"]
            and [s["serviceCost"] for s in engine.get("subServices", [])] ==
            [s["serviceCost"] for s in calc["subServices"]])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--limit", type=int, help="check only the first N cases")
    parser.add_argument("--cases", default=str(ROOT / "tests" / "conformance" / "cases.json.gz"))
    parser.add_argument("--update-inputs", action="store_true",
                        help="after a run where every case matches, record the current input hashes")
    args = parser.parse_args()
    doc = json.loads(gzip.open(args.cases).read())
    cases = doc["cases"][:args.limit] if args.limit else doc["cases"]
    bad = []
    for c in cases:
        try:
            got = calc_price.price_service(c["service"])
        except calc_price.Unsupported as e:
            got = {"unsupported": str(e)}
        if not same(got, c["calculator"]):
            bad.append((c["id"], c["calculator"]["serviceCost"], c["calculator"]["status"],
                        got.get("serviceCost", got), got.get("status")))
    for e in doc.get("estimates", []) if not args.limit else []:  # whole estimates: does it load at all?
        fails = bool(calc_ec2.loader_check(e["estimate"], set()))
        if fails == e["loads"]:
            bad.append((e["id"], "loads" if e["loads"] else "dropped by the calculator", None,
                        "flagged as not loading" if fails else "loads", None))
    changed = sorted(u for u, sha in FETCHED.items() if doc["inputs"].get(u) not in (None, sha))
    total = len(cases) + (len(doc.get("estimates", [])) if not args.limit else 0)
    print(f"{total - len(bad)}/{total} cases match the calculator "
          f"(captured {doc['captured']}, {doc['calculator']})")
    for b in bad[:50]:
        print(f"  MISMATCH {b[0]}: calculator {b[1]} {b[2]}, engine {b[3]} {b[4]}")
    if changed:
        print(f"\n{len(changed)} input file(s) changed since capture, e.g.:")
        for u in changed[:10]:
            print(f"  {u}")
    if args.update_inputs and not bad and not args.limit:
        doc["inputs"] = dict(sorted({**doc["inputs"], **FETCHED}.items()))
        tmp = Path(args.cases).with_suffix(".tmp")
        tmp.write_bytes(gzip.compress(json.dumps(doc, separators=(",", ":")).encode(), mtime=0))
        tmp.replace(args.cases)
        print(f"Input hashes updated: {len(changed)} changed file(s) re-pinned")
        changed = []
    sys.exit(0 if not bad else 3 if changed else 1)


if __name__ == "__main__":
    main()
