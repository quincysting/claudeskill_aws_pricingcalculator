"""
Table inputs (columnFormIPM) for calc_price.py: a port of the calculator's PLC 2.0 price
lookup and the table's price entries. This covers RDS, Aurora, ElastiCache, OpenSearch,
DocumentDB, Neptune, Redshift, MemoryDB, EMR, FSx, WorkSpaces, SageMaker and others.

1. The saved row picks a selector combination from the service's
   primary-selector-aggregations.json: an exact match, else the best-scoring one. A
   best match that changes a selected value is an error on load, as in the calculator.
2. That combination's index.json lists metered units; the row's values filter them.
3. The units' prices become hourly/upfront/monthly rates (riPricingTypes) and tiers.
4. The rates become the table's cost entries (Reserved, Savings Plan, Hourly, Monthly)
   under the component's calculationId names, plus the row's exported values.

Port of calculator.aws bundle (2026-11): PLC2 getData (aggregation match, index fetch,
component tree, metered unit filter, rate and tier extraction), remap helpers,
ColumnFormIPM getState (price entries, exported values and tags), and the rehydrate's
required-cell defaults.
"""

import math
import re
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from calc_ec2 import sp_effective_hourly, sp_monthly, sp_upfront
from calc_js import CTX, CalcError, dec, dec_fixed, js_number, js_str, to_fixed, truthy
from calc_utils import curl_get

PLC2 = "https://calculator.aws/pricing/2.0/meteredUnitMaps"
HOURS_IN_MONTH = 730
DEFAULT_PRIORITY = {"Instance Type": 20, "TermType": 10}
CELL_DEFAULTS = {"autoSuggest": "defaultValue", "dropDown": "defaultValue", "utilization": "defaultValue",
                 "textInput": "defaultValue"}
_FILES: dict = {}
_MISSING = object()  # a key JS would read as undefined


# ---------------------------------------------------------------------------
# JS object and string helpers
# ---------------------------------------------------------------------------
def js_keys(obj: Any) -> list:
    """Object.keys order: array-index keys ascending, then the rest in insertion order."""
    if not isinstance(obj, dict):
        return []
    idx = [k for k in obj if isinstance(k, str) and re.fullmatch(r"0|[1-9]\d*", k) and int(k) < 2 ** 32 - 1]
    return sorted(idx, key=int) + [k for k in obj if k not in idx]


def js_equals(a: Any, b: Any) -> bool:
    """Ramda equals for the JSON values compared here (selector objects of strings)."""
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(js_equals(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(js_equals(x, y) for x, y in zip(a, b))
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return type(a) is type(b) and a == b or (isinstance(a, (int, float)) and isinstance(b, (int, float)) and a == b)


def amp(v: Any) -> Any:
    """The table's value normalizer: "&amp;" back to "&"."""
    return v.replace("&amp;", "&") if isinstance(v, str) and "&amp;" in v else v


def encode_uri(s: str) -> str:
    return quote(s, safe=";,/?:@&=+$-_.!~*'()#")


def js_regex(pattern: Any) -> "re.Pattern":
    """new RegExp(pattern), close enough for metered-unit patterns; invalid ones throw."""
    if isinstance(pattern, re.Pattern):
        return pattern
    try:
        return re.compile(js_str(pattern))
    except re.error as e:
        raise CalcError(f"Invalid regular expression: /{js_str(pattern)}/: {e}") from None


def fetch(path: str, used: set) -> Any:
    url = PLC2 + encode_uri(path).replace("+", "%2B")
    used.add(url)
    if url not in _FILES:
        _FILES[url] = curl_get(url)
    return _FILES[url]


def utilization_total(u: Any) -> Any:
    """Monthly hours of a utilization cell value {unit, selectedId}."""
    hours: Any = HOURS_IN_MONTH
    if isinstance(u, dict) and truthy(u.get("unit")) and truthy(u.get("selectedId")):
        v, sel = js_number(u["unit"]), u["selectedId"]
        hours = {"%Utilized/Month": v / 100 * HOURS_IN_MONTH, "Hours/Day": v / 24 * HOURS_IN_MONTH,
                 "Hours/Week": v / 168 * HOURS_IN_MONTH}.get(sel, hours)
        if sel in ("Hours/Month", "Hourly"):
            hours = u["unit"]
    return hours


# ---------------------------------------------------------------------------
# Remap (keyName / keyValue / constant)
# ---------------------------------------------------------------------------
def remap_names(names: list, remap: Any) -> list:
    kn = (remap or {}).get("keyName") if isinstance(remap, dict) else None
    return [kn.get(n) or n for n in names] if kn else names


def _remap_one(obj: dict, remap: dict) -> dict:
    kn, kv, const = remap.get("keyName") or {}, remap.get("keyValue") or {}, remap.get("constant") or {}
    out = {}
    for k, v in obj.items():
        out[kn.get(k) or k] = (kv.get(v) if isinstance(v, str) else None) or v
    out.update(const)
    return {**obj, **out}


def remap_aggregations(aggs: list, remap: Any) -> list:
    if not remap:
        return aggs
    out = []
    for a in aggs:
        first = js_keys(a)[0]
        out.append({**a, first: _remap_one(a[first], remap)})
    return out


def remap_prices(prices: Any, remap: Any) -> Any:
    if not remap:
        return prices
    return {k: _remap_one(v, remap) for k, v in (prices or {}).items()}


# ---------------------------------------------------------------------------
# getData: aggregation match, index file, component tree, metered units, rates
# ---------------------------------------------------------------------------
def _match(region_name: str, items: list, inputs: dict, priority: Any, region: str, used: set) -> dict:
    currency = items[0]["manifest"].get("currencyCode")
    results, names = [], []
    for i, item in enumerate(items):
        m = item.get("manifest") or {}
        excluded = m.get("excludedRegions")
        if isinstance(excluded, list) and region in excluded:
            continue
        for n in remap_names(list(m.get("primarySelectors") or []) + list(m.get("secondarySelectors") or []),
                             item.get("remap")):
            if n not in names:
                names.append(n)
        path = f"/{m.get('serviceId')}/{currency}/current/{m.get('source')}/{region_name}/" \
               f"primary-selector-aggregations.json"
        if i > 0:
            try:
                results.append(fetch(path, used))
            except RuntimeError as e:  # additional pricing artifacts the server lacks fail quietly
                if not re.match(r"HTTP 4\d\d", str(e)):
                    raise  # a network failure is not "no such file": never a different number
                results.append(None)
        else:
            results.append(fetch(path, used))
    aggs, ends = [], []
    for t, data in enumerate(results):
        if data is None:
            continue
        item = items[t]  # the bundle indexes items by result position (skips shift it)
        found = data.get("aggregations") or []
        const = (item.get("remap") or {}).get("constant") if isinstance(item.get("remap"), dict) else None
        if const:
            found = [a for a in found if all((a.get("selectors") or {}).get(k, _MISSING) in (_MISSING, v)
                                             for k, v in const.items())]
        ends.append((ends[t - 1] if t - 1 >= 0 and t - 1 < len(ends) else 0) + len(found))
        aggs.extend(remap_aggregations(found, item.get("remap")))
    weights = priority or DEFAULT_PRIORITY
    if not inputs:
        if not aggs:
            raise CalcError("no aggregations")
        return {"aggs": aggs, "selectors": aggs[0]["selectors"], "item": items[0], "best": False, "diff": []}
    wanted = {k: v for k, v in inputs.items() if k in names}
    selected, best, best_score, best_at = None, {}, 0, None
    item = None
    for a_i, a in enumerate(aggs):
        sel = a.get("selectors") or {}
        if js_equals(sel, wanted):
            selected = {**wanted, **sel}
            t = next((i for i, e in enumerate(ends) if e > a_i), -1)
            item = items[t] if 0 <= t < len(items) else None
            break
        if selected is None:
            score, w = 0, len(names)
            for n in names:
                if sel.get(n, _MISSING) == wanted.get(n, _MISSING):
                    score += weights[n] * w if weights.get(n) else w
                w -= 1
            if score > best_score:
                best, best_score = sel, score
                best_at = next((i for i, e in enumerate(ends) if e > a_i), -1)
    diff, changed = [], False
    if selected is None:
        for k in wanted:
            if truthy(best.get(k)) and best.get(k) != wanted[k]:
                changed = True
                diff.append(k)
        selected = {**wanted, **best}
        item = items[best_at] if best_at is not None and 0 <= best_at < len(items) else None
    return {"aggs": aggs, "selectors": selected, "item": item, "best": changed, "diff": diff}


def _index(region_name: str, region: str, currency: Any, item: Any, selectors: dict, used: set) -> tuple:
    if not isinstance(item, dict):
        raise CalcError("Cannot destructure the selected pricing item (no aggregation matched)")
    m, remap = item.get("manifest") or {}, item.get("remap")
    names = remap_names(list(m.get("primarySelectors") or []) + list(m.get("secondarySelectors") or []), remap)
    values = {**selectors, "Location": region_name, "From Location": region_name}
    parts = []
    for n in names:
        v = values.get(n)
        kv = remap.get("keyValue") if isinstance(remap, dict) else None
        if kv:
            v = next((k for k, x in kv.items() if x == v), v)
        parts.append(v)
    path = f"/{m.get('serviceId')}/{currency}/current/{m.get('source')}/" + \
           "/".join(js_str(p) for p in parts if truthy(p)) + "/index.json"
    data = fetch(path, used)
    sets = data.get("sets") or {}
    first = js_keys(sets)[0] if sets else None
    return remap_prices((data.get("regions") or {}).get(region_name), remap), (sets.get(first) if first else None)


def _tree_add(tree: dict, sel: dict, key: str, dependent: Any = None) -> str | None:
    if not tree.get(key):
        tree[key] = {}
    if truthy(sel.get(key)):
        if dependent:
            deps = dependent if isinstance(dependent, list) else [dependent]

            def walk(node, rest):
                first = sel.get(rest[0])
                ks = js_str(first)
                if not node.get(ks):
                    node[ks] = {}
                if len(rest) > 1:
                    walk(node[ks], rest[1:])
                else:
                    node[ks][js_str(sel.get(key))] = None
            walk(tree[key], deps)
        else:
            k = js_str(sel.get(key))
            tree[key][k] = tree[key].get(k) or None
    elif key not in sel:
        tree[key] = None
        return key
    return None


def _component_tree(prices: Any, aggs: list, selectors: dict, primary: Any, secondary: list, rows: list) -> dict:
    if isinstance(primary, str):
        pk, tags = primary, None
    else:
        pk = js_keys(primary)[0]
        tags = primary[pk]
    tree = {"selectedPrimaryKey": selectors.get(pk), "primaryKey": {"value": {}}, "secondaryKey": {"value": {}}}
    deps = {r["selectorId"]: r["dependent"] for r in rows if r.get("selectorId") and r.get("dependent")}
    missing: list = []
    for a in aggs:
        sel = a.get("selectors") or {}
        _tree_add(tree["primaryKey"]["value"], sel, pk)
        if isinstance(tags, list) and tags:
            pv = tree["primaryKey"]["value"][pk]
            if not isinstance(pv, dict):
                raise CalcError(f"Cannot read properties of null (primary key {pk!r})")
            k = js_str(sel.get(pk))
            cur = pv.get(k) if isinstance(pv, dict) else None
            pv[k] = {t: cur[t] if isinstance(cur, dict) and truthy(cur.get(t)) else sel.get(t) for t in tags}
        if selectors.get(pk, _MISSING) == sel.get(pk, _MISSING):
            for s in secondary or []:
                gone = _tree_add(tree["secondaryKey"]["value"], sel, s, deps.get(s))
                if gone and gone not in missing:
                    missing.append(gone)
    pv = tree["primaryKey"]["value"].get(pk)
    if pv and isinstance(tags, list) and tags:
        tree["primaryKey"]["value"][pk] = {
            k: v for k, v in pv.items()
            if not (isinstance(v, dict) and all(not truthy(v.get(t)) or v.get(t) in ("NA", "N/A") for t in tags))}
    if missing:
        for entry in (prices or {}).values():
            for s in missing:
                _tree_add(tree["secondaryKey"]["value"], entry, s, deps.get(s))
        for s in missing:
            v = tree["secondaryKey"]["value"].get(s)
            if v is not None:
                tree["secondaryKey"]["value"][s] = {k: v[k] for k in sorted(js_keys(v))}
    tree["dependents"] = deps
    return tree


def _first_leaf(node: Any) -> Any:
    if not node:
        return None
    k = js_keys(node)[0] if js_keys(node) else None
    if not isinstance(k, str):
        return None
    return _first_leaf(node[k]) if truthy(node[k]) else k


def _descend(node: Any, path: list) -> Any:
    head = path.pop(0)
    if head in js_keys(node):
        return head if not path else _descend(node[head], path)
    return js_keys(node)[0] if js_keys(node) else None


def _metered_units(sets: list, item: Any, tree: dict, inputs: dict, selectors: dict, rows: list,
                   service: Any) -> list:
    if len(sets) == 1:
        return sets
    model, remap = item.get("pricingUnitModel") or {}, item.get("remap") or {}
    branches = {**tree["primaryKey"]["value"], **tree["secondaryKey"]["value"]}
    chosen = {**inputs, **selectors}
    patterns: list = []
    for key in js_keys(branches):
        t = chosen[key] if truthy(chosen.get(key)) else _first_leaf(branches[key])
        row = next((r for r in rows if r.get("selectorId") == key and r.get("dependent")), None)
        if row:
            chain = (row["dependent"] if isinstance(row["dependent"], list) else [row["dependent"]]) + [key]
            vals = [chosen.get(c) for c in chain if truthy(chosen.get(c))]
            if len(vals) == len(chain):
                t = _descend(branches[key], vals)
        if any(v == t for v in (remap.get("constant") or {}).values()):
            continue
        rk = next((k for k, v in (remap.get("keyValue") or {}).items() if v == t), None)
        t = rk if rk is not None else t
        if truthy(t):
            patterns.append(t)
    ri = (model.get("riPaymentOptions") if isinstance(model, dict) else None) or {}
    for k in js_keys(ri):
        if k in patterns:
            v = ri[k]
            patterns.append(re.compile("(" + "|".join(v) + ")") if isinstance(v, list) else v)
            break
    out = []
    for unit in sets:
        ok = True
        for p in patterns:
            if isinstance(p, str) and re.fullmatch(r"/.*/", p):
                p = js_regex(p[1:-1])
            if not js_regex(p).search(js_str(unit)):
                if service in ("directconnect", "es"):
                    if not isinstance(p, str):
                        raise CalcError("t.replace is not a function")
                    if not _comma_match(js_str(unit), p):
                        ok = False
                        break
                else:
                    ok = False
                    break
        if ok:
            out.append(unit)
    return out


def _comma_match(unit: str, t: str) -> bool:
    if js_regex(re.sub(r",+", "", t)).search(unit):
        return True
    if "," in t and ", " not in t:
        return re.sub(r",+", "", t.replace(",", ", ")) in unit
    return False


def _price_of(conditions: list, entry: Any) -> float | None:
    for cond in conditions:
        key, ok = "price", True
        for k, v in cond.items():
            if not k.startswith("$") and (entry.get(k, _MISSING) if isinstance(entry, dict) else _MISSING) != v:
                ok = False
                break
            if k == "$overridePriceKeyWith":
                key = v
        if ok:
            return js_number(entry.get(key))
    return None


def _rates(prices: Any, units: list, item: dict) -> dict:
    model = item.get("pricingUnitModel") or {}
    found = model.get("riPricingTypes") if isinstance(model, dict) else None
    types: dict = found if found else {"hourly": "*"}
    out: dict[str, Any] = {k: 0 for k in js_keys(types)}
    for u in units:
        entry = (prices or {}).get(u) if isinstance(prices, dict) else None
        for name in js_keys(types):
            cond = types[name]
            if cond == "*":
                if len(units) != 1:
                    raise CalcError("riPricingTypes cannot be set as asterisk(*) if there's more than one "
                                    "selected metered unit data.")
                if entry is None:
                    raise CalcError("Cannot read properties of undefined (reading 'price')")
                out[name] = js_number(entry.get("price"))
                break
            if isinstance(cond, list) and cond:
                if entry is None:
                    raise CalcError("Cannot read properties of undefined")
                p = _price_of(cond, entry)
                if p is not None:
                    out[name] = p
    return out


def _num(v: Any) -> float:
    return js_number(v) if isinstance(v, (int, float)) and not isinstance(v, bool) or \
        (isinstance(v, str) and v.strip()) else math.nan


def _tiers(prices: Any, units: list, cond: list) -> list | None:
    by_start: dict = {}
    for u in units:
        entry = (prices or {}).get(u) if isinstance(prices, dict) else None
        if entry is None:
            continue
        p = _price_of(cond, entry)
        if p is None:
            continue
        start = _num(entry.get("StartingRange"))
        end = -1.0 if entry.get("EndingRange") == "Inf" else _num(entry.get("EndingRange"))
        if not (math.isfinite(start) and math.isfinite(end) and math.isfinite(p)):
            return None
        by_start[start] = {"startOfTier": start, "endOfTier": end, "price": p}
    tiers = sorted(by_start.values(), key=lambda t: t["startOfTier"])
    ok = tiers and tiers[0]["startOfTier"] == 0 and all(
        t["endOfTier"] == -1 if i == len(tiers) - 1 else t["endOfTier"] == tiers[i + 1]["startOfTier"]
        for i, t in enumerate(tiers))
    return tiers if ok else None


def get_data(region: str, region_name: str, manifest: dict, comp: dict, inputs: dict, used: set) -> dict:
    """getData: the table's pricing for one saved row."""
    available = manifest.get("availableLocation")
    if isinstance(available, list) and region_name not in available:
        raise CalcError(f"Price data is not available from this location: {region_name}")
    items = [{"name": "default", "manifest": manifest, "pricingUnitModel": comp.get("pricingUnitModel") or {},
              "remap": comp.get("remap")}] + list(comp.get("additionalPricingData") or [])
    m = _match(region_name, items, inputs, comp.get("prioritizedKey"), region, used)
    prices, sets = _index(region_name, region, manifest.get("currencyCode"), m["item"], m["selectors"], used)
    primary, secondary = comp.get("primaryKey"), comp.get("secondaryKey") or []
    if not primary:
        raise CalcError("getData call error. Missing required parameters: primaryKey")
    tree = _component_tree(prices, m["aggs"], m["selectors"], primary, secondary, comp.get("row") or [])
    for k in js_keys(tree["secondaryKey"]["value"]):
        if not truthy(tree["secondaryKey"]["value"][k]):
            inputs.pop(k, None)
    diff = [d for d in m["diff"] if d not in tree["dependents"]]
    best = m["best"] and bool(diff)
    if not isinstance(sets, list):
        raise CalcError("index.json without a metered unit set")
    units = _metered_units(sets, m["item"], tree, inputs, m["selectors"], comp.get("row") or [],
                           manifest.get("serviceId"))
    rates = _rates(prices, units, m["item"])
    types = ((m["item"].get("pricingUnitModel") or {}).get("riPricingTypes")) or {}
    tiers = {k: t for k in js_keys(types) if isinstance(types[k], list) for t in [_tiers(prices, units, types[k])] if t}
    return {"pricing": rates, "pricingTiers": tiers, "tree": tree, "best": best}


# ---------------------------------------------------------------------------
# ColumnFormIPM: the table's price entries (getState) and the rehydrate defaults
# ---------------------------------------------------------------------------
def _by_prefix(values: dict) -> dict:
    out = {}
    for k, v in values.items():
        hit = next((p for p in ("count", "term", "purchaseOption", "utilization", "pricingModel")
                    if k.startswith(p)), None)
        if hit:
            out[hit] = v
    return out


def _model(values: dict, mapping: dict, pricing: dict) -> Any:
    chosen = _by_prefix(values).get("pricingModel")
    table = _by_prefix(mapping).get("pricingModel")
    m = table.get(js_str(chosen)) if isinstance(table, dict) else ""
    if m is None or m == "" or (isinstance(m, (dict, list)) and not m):
        monthly = pricing.get("monthly")
        m = "Monthly" if truthy(monthly) and dec(monthly) > 0 else "Hourly"
    return m


def _years(term: Any) -> float:
    if isinstance(term, (int, float)) and not isinstance(term, bool):
        return term
    if isinstance(term, str):
        n = js_number(term[:1])
        return -1 if math.isnan(n) else n
    return -1


def _entries(model: str, rates: dict, count: Any, util: Any, term: Any, purchase: Any) -> list:
    hourly, monthly, upfront = rates.get("hourly"), rates.get("monthly"), rates.get("upfront")
    n = count if truthy(count) else 0
    if model == "Reserved":
        h = 0 if hourly is None else hourly
        up = 0 if upfront is None else upfront
        return [{"type": "monthly", "value": dec_fixed(CTX.multiply(CTX.multiply(dec(h), HOURS_IN_MONTH), dec(n)), 4)},
                {"type": "upfront", "value": dec_fixed(CTX.multiply(dec(up), dec(n)), 4)}]
    if model == "SavingsPlan":
        years = _years(term)
        up = sp_upfront(years, hourly, purchase)
        month = sp_monthly(sp_effective_hourly(years, hourly, up))
        f = dec_fixed(CTX.multiply(dec(month), dec(n)), 4)
        return [{"type": "monthly", "value": dec_fixed(dec(math.ceil(100 * js_number(f)) / 100), 4)},
                {"type": "upfront", "value": dec_fixed(CTX.multiply(dec(up), dec(n)), 4)}]
    if model == "Hourly":
        hours = utilization_total(util)
        return [{"type": "monthly", "value": dec_fixed(CTX.multiply(CTX.multiply(dec(hourly), dec(hours)), dec(n)), 4)},
                {"type": "upfront", "value": 0}]
    if model == "Monthly":
        if truthy(js_number(hourly)):
            hours = utilization_total(util)
            a = CTX.multiply(CTX.multiply(dec(hourly), dec(hours)), dec(n))
            value = dec_fixed(CTX.add(dec(dec_fixed(a, 4)), dec(dec_fixed(CTX.multiply(dec(monthly), dec(n)), 4))), 4)
        else:
            value = dec_fixed(CTX.multiply(dec(monthly), dec(n)), 4)
        return [{"type": "monthly", "value": value}]
    raise CalcError(f"Cannot read properties of null (pricing model {model!r})")


def fill_cells(comp: dict, saved: Any) -> list:
    """The rehydrate's defaults for required table cells; the saved table, or one empty row."""
    if not truthy(saved):  # nothing saved: one empty row, filled from defaults
        value = [{}]
    elif not isinstance(saved, dict):
        raise CalcError("saved table entry is not an object")
    else:
        value = saved.get("value")
    if not isinstance(value, list) or not value:
        raise CalcError("table value is not a list with a row")
    row = value[0]
    if not isinstance(row, dict):
        raise CalcError("table row is not an object")
    for cell in comp.get("row") or []:
        required = (cell.get("validations") or {}).get("required") or cell.get("validation")
        if not required:
            continue
        field = CELL_DEFAULTS.get(cell.get("type"))
        if field is None:
            raise CalcError(f"no default mapping for table cell type {cell.get('type')!r}")
        key = js_str(cell.get("selectorId"))  # a cell without selectorId is saved under "undefined"
        cur = row.get(key) or {}
        filled = isinstance(cur, dict) and cur.get("value", "") != ""
        has = field in cell or ("rehydrate" + field[0].upper() + field[1:]) in cell
        if not filled and has:
            rf = "rehydrate" + field[0].upper() + field[1:]
            v = cell[rf] if rf in cell else cell[field]
            new = dict(cur) if isinstance(cur, dict) else {}
            if new.get("value", "") == "":
                new["value"] = v if isinstance(v, dict) else js_str(v)
            row[key] = new
    return value


def _cell_value(cell: Any) -> Any:
    """A saved cell's value, or its selectedId when the value is an object (utilization)."""
    v = cell.get("value") if isinstance(cell, dict) else None
    return v.get("selectedId") if isinstance(v, dict) else v


def table_prices(comp: dict, saved: Any, region: Any, region_name: Any, metadata: dict, used: set) -> dict:
    """getState: {"prices": [{type, value, tiers?}], "tags": [{id, value}], "state": {...}}."""
    rows = fill_cells(comp, saved)
    row = rows[0]
    inputs = {k: amp(_cell_value(v)) for k, v in row.items()}
    manifest = {"source": metadata["manifest"].get("source"), "serviceId": metadata["manifest"].get("serviceId"),
                "currencyCode": metadata["manifest"].get("currencyCode"),
                "availableLocation": (metadata.get("regionAttributes") or {}).get("Location"),
                "primarySelectors": metadata.get("primarySelectors"),
                "secondarySelectors": metadata.get("secondarySelectors")}
    data = get_data(region, region_name, manifest, comp, inputs, used)
    if data["best"]:
        raise CalcError("Best Match produced invalid options")
    exported, mapping, tags = {}, {}, []
    for cell in comp.get("row") or []:
        sid = js_str(cell.get("selectorId"))
        if cell.get("exportValueAs") and truthy(row.get(sid)):
            exported[cell["exportValueAs"]] = row[sid].get("value") if isinstance(row[sid], dict) else None
            if cell.get("mappingValue"):
                mapping[cell["exportValueAs"]] = cell["mappingValue"]
        if cell.get("exportTagsAsValue") and truthy(inputs.get(sid)):
            node = ((data["tree"]["primaryKey"]["value"]) or {}).get(sid)
            if not isinstance(node, dict):
                raise CalcError(f"no {sid} in the component tree")
            r = node.get(js_str(inputs[sid]))
            if not isinstance(r, dict):
                raise CalcError("Cannot use 'in' operator on a non-object tag row")
            tags = []
            for t, spec in cell["exportTagsAsValue"].items():
                if t in r:
                    tags.append({"id": spec.get("id"), "value": tag_value(r[t], spec)})
    pricing = data["pricing"]
    ids = comp.get("calculationId") or {}
    if comp.get("disableCalculation"):
        prices = []
        for k in js_keys(pricing):
            if ids.get(k):
                e = {"type": ids[k], "value": pricing[k]}
                if data["pricingTiers"].get(k):
                    e["tiers"] = data["pricingTiers"][k]
                prices.append(e)
    else:
        v = _by_prefix(exported)
        count = js_number(v.get("count"))
        model = _model(exported, mapping, pricing)
        prices = [{**e, "type": ids.get(e["type"]) or e["type"]}
                  for e in _entries(model, pricing, count, v.get("utilization"), v.get("term"), v.get("purchaseOption"))]
    for k, val in exported.items():
        cell = next((c for c in comp.get("row") or [] if c.get("exportValueAs") == k), None)
        if cell and cell.get("type") == "utilization" and isinstance(val, dict):
            val = js_number(utilization_total(val)) if truthy(js_number(utilization_total(val))) else 0
        prices.append({"type": k, "value": val})
    return {"prices": prices, "tags": tags, "state": {"initialState": {"value": row}}}


def tag_value(v: Any, spec: dict) -> Any:
    """Q(): a tag value, parsed as a number when it looks like one ("numeric" tags: 1,024.5 -> 1024.5)."""
    r = v.strip() if isinstance(v, str) else v
    if spec.get("numeric"):
        m = re.match(r"-?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?", js_str("" if r is None else r))
        return js_number(m.group(0).replace(",", "")) if m else None
    n = js_number(r)
    return r if math.isnan(n) else n


def to_number(x: Any) -> Any:
    return x if isinstance(x, (int, float, Decimal)) else js_number(x)


__all__ = ["table_prices", "fill_cells", "get_data", "to_fixed"]
