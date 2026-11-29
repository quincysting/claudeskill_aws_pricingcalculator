#!/usr/bin/env python3
"""
Save an AWS Pricing Calculator estimate via the Save API, then read it back
to confirm the stored copy matches what was sent.

Usage:
  python calc_save.py estimate.json --costs priced.json   # calc_price.py output (SKILL.md Steps 5-6)
  python calc_save.py estimate.json --local-only          # validate only, no upload

A link is uploaded only when every service carries the calculator's own cost: without
--costs, or with services calc_price.py could not price, it refuses unless told otherwise
(--unverified, --allow-unpriced). After saving, the stored copy is read back and re-priced:
every service must open at the cost it was saved with. The URL and an audit record
(engine version, price file hashes, per-service costs) are written next to the estimate.
"""

import argparse
import copy
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    from calc_utils import (CALCULATOR_URL, SAVE_API, console_safe, curl_post, fetch_estimate,
                            iter_services, parse_estimate_key, read_json, service_fingerprint, unwrap_body)
    from calc_validate import report, validate_estimate
    from calc_build import _total
    import calc_price
except ImportError:
    sys.path.insert(0, str(Path(__file__).parent))
    from calc_utils import (CALCULATOR_URL, SAVE_API, console_safe, curl_post, fetch_estimate,
                            iter_services, parse_estimate_key, read_json, service_fingerprint, unwrap_body)
    from calc_validate import report, validate_estimate
    from calc_build import _total
    import calc_price


def _cost(p: dict) -> dict:
    """serviceCost exactly as the calculator stored it: it marks a service "Cost updated"
    when the saved object differs, even by an extra "upfront": 0 or rounding.
    calc_price.py gives the whole object ("serviceCost"); the browser read-back gives monthly/upfront."""
    if isinstance(p.get("serviceCost"), dict):  # calc_price.py: the calculator's object, keys as they are
        return {k: v for k, v in p["serviceCost"].items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    cost = {k: p.get(k) for k in ("monthly", "upfront") if isinstance(p.get(k), (int, float))
            and not isinstance(p.get(k), bool)}
    cost.setdefault("monthly", 0)
    return cost


def load_unsupported(path: str) -> dict:
    """Services calc_price.py could not price exactly: {service id: {"reason", ...}}."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data.get("unsupported", {}) if isinstance(data, dict) else {}


def load_readback(path: str) -> tuple[dict, list[dict]]:
    """browser_readback.js output: the full JSON result, or its `lines` saved as JSON Lines.
    Returns (priced, mismatches)."""
    text = Path(path).read_text(encoding="utf-8-sig").strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict) and "priced" in data:  # full result (a one-line .jsonl is a record, not this)
            return data["priced"], data.get("mismatches", [])
    except json.JSONDecodeError:
        pass
    priced, mismatches = {}, []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as e:
            raise ValueError(f"{path} line {n} is not valid JSON ({e}); copy that line again") from None
        if "mismatch" in rec:
            mismatches.append(rec["mismatch"])
        elif "summary" in rec:
            p = priced.setdefault(rec["id"], {"subServices": []})
            if rec.get("sub") is None:
                p["configSummary"] = p.get("configSummary", "") + rec["summary"]
            else:
                subs = p.setdefault("subServices", [])
                while len(subs) <= rec["sub"]:
                    subs.append({})
                subs[rec["sub"]]["configSummary"] = subs[rec["sub"]].get("configSummary", "") + rec["summary"]
        else:
            p = priced.setdefault(rec["id"], {"subServices": []})
            p.update(monthly=rec.get("monthly"), upfront=rec.get("upfront"), status=rec.get("status"))
            subs = p.setdefault("subServices", [])
            for i, (m, u) in enumerate(rec.get("sub", [])):
                while len(subs) <= i:
                    subs.append({})
                subs[i].update(monthly=m, upfront=u)
    return priced, mismatches


def apply_costs(estimate: dict, priced: dict, unsupported: dict | None = None) -> tuple[dict, list[str], list[str]]:
    """Copy the calculator's own costs and config summaries (calc_price.py or browser_readback.js
    `priced`, keyed by service id) into a copy of the estimate and recompute the totals.
    Services calc_price.py reported as unsupported keep their own cost, with a warning.
    Returns (estimate, errors, warnings)."""
    est = copy.deepcopy(estimate)
    errors, warnings = [], []
    unsupported = unsupported or {}

    def node(n: dict) -> None:
        for sid, svc in n.get("services", {}).items():
            p = priced.get(sid)
            name = svc.get("serviceName", sid)
            record = p if isinstance(p, dict) else unsupported.get(sid)
            if isinstance(record, dict) and record.get("fingerprint") not in (None, service_fingerprint(svc)):
                errors.append(f"{name}: priced for a different configuration (spec edited after pricing, or "
                              "another estimate); run calc_price.py on this estimate.json again")
                continue
            if not isinstance(p, dict) and sid in unsupported:
                warnings.append(f"{name}: not priced by calc_price.py ({unsupported[sid].get('reason')}); "
                                f"keeping your monthlyCost ${svc.get('serviceCost', {}).get('monthly', 0):,.2f}. "
                                "The calculator recomputes it on \"Update estimate\"")
                continue
            if not isinstance(p, dict):
                errors.append(f"{name}: not in the read-back (was the same estimate.json priced?)")
                continue
            if p.get("status") == "inError":
                errors.append(f"{name}: the calculator could not price it (Required input); fix and rebuild")
            elif p.get("status") == "readOnly":
                errors.append(f"{name}: the calculator can't load it (Read-only, it would keep the old cost); "
                              "fix the format and rebuild")
            elif p.get("status") not in (None, "priceUpdated"):
                warnings.append(f"{name}: calculator status {p.get('status')!r}")
            if not isinstance(p.get("monthly"), (int, float)) and not isinstance(p.get("serviceCost"), dict):
                errors.append(f"{name}: no calculator cost in the read-back (taken before pricing finished?)")
            subs, psubs = svc.get("subServices", []), p.get("subServices") or []
            if len(subs) != len(psubs):
                errors.append(f"{name}: {len(subs)} sub-services here, {len(psubs)} in the read-back")
            svc["serviceCost"] = _cost(p)
            if p.get("configSummary"):
                svc["configSummary"] = p["configSummary"]
            for sub, ps in zip(subs, psubs):
                sub["serviceCost"] = _cost(ps)
                if ps.get("configSummary"):
                    sub["configSummary"] = ps["configSummary"]
        for g in n.get("groups", {}).values():
            node(g)
            g["totalCost"] = _total(g.get("services", {}), g.get("groups", {}))

    node(est)
    est["totalCost"] = _total(est.get("services", {}), est.get("groups", {}))
    return est, errors, warnings


def _fingerprint(estimate: dict) -> list:
    # Compare values, not JSON text: the API stores 0.0 as 0.
    items = [[s.get("serviceCode"), s.get("calculationComponents"), s.get("subServices")]
             for s in iter_services(estimate)]
    return sorted(items, key=lambda i: json.dumps(i, sort_keys=True))


def save_estimate(estimate: dict) -> dict:
    """POST estimate. Returns {"savedKey", "url"}; raises if the API did not return a key."""
    resp = curl_post(SAVE_API, estimate)
    body = unwrap_body(resp)
    key = body.get("savedKey") if isinstance(body, dict) else None
    status = resp.get("statusCode", 200) if isinstance(resp, dict) else 200
    if not key or not str(status).startswith("2"):  # 201 Created since 2026-11
        raise RuntimeError(f"Save API returned no savedKey: {json.dumps(resp)[:500]}")
    key = parse_estimate_key(key)
    return {"savedKey": key, "url": CALCULATOR_URL.format(key=key)}


def verify_saved(key: str, sent: dict) -> tuple[bool, dict]:
    """Read the saved estimate back and compare services/components. Returns (same, stored)."""
    stored = fetch_estimate(key)
    return _fingerprint(stored) == _fingerprint(sent), stored


def verify_costs(stored: dict) -> tuple[list[str], list[str], dict]:
    """Re-price an estimate the way the calculator does when the link is opened, against the
    price files AWS serves now (a pinned CALC_SNAPSHOT is ignored here): every service must
    come back at the cost it carries (no "Cost updated", no error) and the estimate must load.
    Returns (problems, unpriced services, calc_price result)."""
    with calc_price.live():
        result = calc_price.price_estimate(stored)
    names = dict(calc_price.all_services(stored))
    problems = [f"the calculator would not load this estimate (the link opens empty): {e}"
                for e in result.get("loadErrors", [])]
    for sid, p in result["priced"].items():
        if p.get("status") is not None:
            svc = names[sid]
            problems.append(f"{svc.get('serviceName') or sid}: opens as {p['status']!r} "
                            f"(calculator {p.get('serviceCost')}, saved {svc.get('serviceCost')})")
    unpriced = [f"{u.get('serviceName') or sid}: cost not verifiable ({u.get('reason')})"
                for sid, u in result["unsupported"].items()]
    return problems, unpriced, result


def audit_record(estimate: dict, saved: dict, check: dict, problems: list[str], unpriced: list[str]) -> dict:
    """What the link was built from: engine, price files (SHA-256, publication date), costs."""
    return {
        "name": estimate.get("name"), "url": saved["url"], "savedKey": saved["savedKey"],
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "engine": check.get("engine"), "verified": not problems and not unpriced, "problems": problems,
        "unverifiedServices": unpriced, "pricesCheckedLive": True,
        "totalCost": estimate.get("totalCost"),
        "services": [{"id": sid, "serviceCode": s.get("serviceCode"), "serviceName": s.get("serviceName"),
                      "region": s.get("region"), "serviceCost": s.get("serviceCost"),
                      "pricedBy": "calc_price.py" if sid in check.get("priced", {}) else "author (unverified)"}
                     for sid, s in calc_price.all_services(estimate)],
        "inputs": check.get("inputs"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Save estimate to AWS Pricing Calculator")
    parser.add_argument("estimate_json", help="Path to estimate JSON file")
    parser.add_argument("--local-only", action="store_true", help="Validate only, don't upload")
    parser.add_argument("--no-validate", action="store_true", help="Skip validation")
    parser.add_argument("--costs", metavar="PRICED",
                        help="calc_price.py -o output (or a browser_readback.js result): "
                             "use the calculator's own costs, then save")
    parser.add_argument("--allow-unpriced", action="store_true",
                        help="upload even if calc_price.py could not price some services (their cost is "
                             "your own figure until someone clicks Update estimate)")
    parser.add_argument("--unverified", action="store_true",
                        help="upload without --costs: your monthlyCost values, not checked against the calculator")
    args = parser.parse_args()
    console_safe()
    estimate = read_json(args.estimate_json)

    if args.costs:
        try:
            priced, mismatches = load_readback(args.costs)
        except ValueError as e:
            print(f"ERROR: {e}")
            sys.exit(1)
        estimate, errors, warnings = apply_costs(estimate, priced, load_unsupported(args.costs))
        for m in mismatches:
            warnings.append(f"{m.get('service')}: estimate page ${m.get('estimatePage')} vs its edit page "
                            f"${m.get('editPage')} (calculator inconsistency; the link shows the estimate page)")
        for w in warnings:
            print(f"  [WARNING] {w}")
        try:
            load_errors = json.loads(Path(args.costs).read_text(encoding="utf-8-sig")).get("loadErrors") or []
        except (json.JSONDecodeError, OSError, AttributeError):
            load_errors = []
        errors += [f"the calculator would not load this estimate (empty link): {e}" for e in load_errors]
        unpriced = load_unsupported(args.costs)
        if unpriced and not (args.allow_unpriced or args.local_only):
            errors.append(f"{len(unpriced)} service(s) not priced by calc_price.py: the link would show your own "
                          "figures for them, and the calculator changes them when the estimate is opened. "
                          "Pass --allow-unpriced to upload anyway")
        for e in errors:
            print(f"  [ERROR] {e}")
        if errors:
            print("\nNot saving: fix the errors above.")
            sys.exit(1)
        Path(args.estimate_json).write_text(json.dumps(estimate, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Applied the calculator's costs to {args.estimate_json}")

    if not args.costs and not (args.local_only or args.unverified):
        print("ERROR: no --costs: these are your own monthlyCost values, not the calculator's. Run "
              "calc_price.py estimate.json -o priced.json, then calc_save.py estimate.json --costs priced.json "
              "(or pass --unverified to upload them as they are).")
        sys.exit(1)
    services = list(iter_services(estimate))
    total = estimate.get("totalCost", {}).get("monthly", 0)
    source = "calculator costs applied" if args.costs else "your monthlyCost values"
    print(f"Estimate: {estimate.get('name', 'Unknown')}  ({len(services)} services, "
          f"total ${total:,.2f}/mo, {source})")

    if not args.no_validate:
        errors = report(validate_estimate(estimate))  # notes too: inputs left at 0 change the price
        if errors:
            print(f"\n{errors} validation error(s); not uploading. Use --no-validate to override.")
            sys.exit(1)
        print("Validation OK")
    if args.local_only:
        return

    print("\nChecking the estimate against the live price files before upload...")
    problems, unpriced, _ = verify_costs(estimate)
    blocking = [p for p in problems if not args.unverified or "would not load" in p]
    if unpriced and not args.allow_unpriced:
        blocking += unpriced
    if blocking:
        print("Not uploading: the link would not open at these costs:")
        for p in blocking:
            print(f"  - {p}")
        print("Re-run calc_price.py (without CALC_SNAPSHOT if prices may have moved) and use its priced.json.")
        sys.exit(1)
    print("\nSaving to AWS Pricing Calculator...")
    result = save_estimate(estimate)
    print(f"Calculator URL:\n  {result['url']}")

    url_path = Path(args.estimate_json).with_name(Path(args.estimate_json).stem + "_url.txt")
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    url_path.write_text(
        f"{estimate.get('name', 'Estimate')}\nGenerated: {ts}\nKey: {result['savedKey']}\n"
        f"URL: {result['url']}\n", encoding="utf-8")
    print(f"Saved URL: {url_path}")

    try:
        same, stored = verify_saved(result["savedKey"], estimate)
        print("Round-trip check: stored estimate matches" if same
              else "WARNING: stored estimate differs from what was sent")
        problems, unpriced, check = verify_costs(stored)
    except Exception as e:  # the URL exists either way; say plainly that it is unchecked
        print(f"VERIFICATION FAILED: could not re-price the stored estimate ({e}). "
              "Open the URL and check before sharing it.")
        sys.exit(1)
    if not same:
        problems.insert(0, "the stored estimate's services/inputs differ from what was sent")
    record = Path(args.estimate_json).with_name(Path(args.estimate_json).stem + "_url.json")
    record.write_text(json.dumps(audit_record(estimate, result, check, problems, unpriced), indent=2),
                      encoding="utf-8")
    print(f"Audit record: {record}")
    if problems:
        print("\nVERIFICATION FAILED: the link may not open at these costs. Do not share it until fixed:")
        for p in problems:
            print(f"  - {p}")
        sys.exit(1)
    cost = estimate.get("totalCost", {})
    if unpriced:  # only reachable with --allow-unpriced
        print(f"Calculator check: {len(check['priced'])} priced service(s) open at the saved cost; "
              f"{len(unpriced)} NOT verified (your own figures):")
        for u in unpriced:
            print(f"  - {u}")
        return
    print(f"Calculator check: all {len(check['priced'])} service(s) open at the saved cost "
          f"(total ${cost.get('monthly', 0):,.2f}/mo, ${cost.get('upfront', 0):,.2f} upfront)")


if __name__ == "__main__":
    main()
