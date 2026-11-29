#!/usr/bin/env python3
"""
Price an estimate without a browser: a port of the AWS Pricing Calculator's own
recompute ("rehydrate") engine, the code that runs when you click "Update estimate".

It reads the same public files the calculator reads (service definitions and
pricing/2.0/meteredUnitMaps price files), evaluates each service's mathsSection the
way calculator.aws does (decimal.js-light, 20 significant digits, half-up; the same
operand rules, unit conversions, tiers and rounding), and totals the price displays
per cost type. Same input, same price files -> same numbers, every run.

EC2 (calc_ec2.py), data transfer (calc_dt.py) and table inputs such as RDS, ElastiCache
or OpenSearch (calc_ipm.py) are ported the same way. Fail closed: a service that uses a
component this port does not implement (EC2 Dedicated Instances/Hosts, the Windows
workloads calculator) is reported "unsupported" with the reason, never priced with a guess.

Usage:
  python calc_price.py estimate.json                 # table of calculator costs
  python calc_price.py estimate.json -o priced.json  # for calc_save.py --costs priced.json

Port of calculator.aws bundle (2026-11): recompute module ("Not doing Math"), unit
libraries (calculateFileSize, performFrequencyCalculation, calculateDuration,
performThroughputCalculation, calculateUtilizationValue), tier math, displayIf.
"""

import argparse
import contextlib
import json
import math
import os
import re
import sys
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, ROUND_UP
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))  # sibling modules, also when imported from elsewhere
from calc_dt import region_table, transfer_value  # noqa: E402
from calc_ipm import table_prices  # noqa: E402
from calc_ec2 import EC2_INPUTS, ec2_input, ec2_math, loader_check  # noqa: E402
from calc_js import (  # noqa: E402
    CTX,
    CalcError,
    Unsupported,
    d_div,
    d_pow,
    dec,
    dec_fixed,
    defined,
    is_empty,
    js_equals,
    js_max,
    js_min,
    js_number,
    js_parse_float,
    js_str,
    round_dp,
    to_fixed,
    truthy,
)
from calc_utils import (  # noqa: E402
    FETCHED,
    LOCATIONS_URL,
    PRICING_BASE,
    SERVICE_DEF_URL,
    console_safe,
    curl_get,
    load_locations,
    load_service,
    read_json,
    service_fingerprint,
)

ENGINE_VERSION = "calc_price/1 (calculator.aws bundle 2026-11)"
HIDDEN = "!HIDDEN"
REQUIRED_DEFAULTS = {  # rehydrate fills missing *required* inputs from these definition fields
    "numericInput": {"value": "defaultValue"}, "frequency": {"value": "defaultValue", "unit": "defaultFrequency"},
    "fileSize": {"value": "defaultValue", "unit": "defaultOption"},
    "throughput": {"value": "defaultValue", "unit": "defaultThroughput"}, "percentInput": {"value": "defaultValue"},
    "dropdown": {"value": "defaultDropDownItem"}, "durationInput": {"value": "defaultValue", "unit": "defaultDuration"},
    "radioTiles": {"value": "defaultSelection"}, "utilization": {"value": "defaultValue", "unit": "defaultDuration"},
}
PLAIN_INPUTS = set(REQUIRED_DEFAULTS) | {"inputField", "sqlPassiveNode", "checkbox", "regionSelector",
                                         "workloadDropdown", "pricingTablePLC2"}
UNSUPPORTED_INPUTS = {"pricingStrategy", "priceSelector", "instanceFinder", "ec2AdvPricingStrategy",
                      "windowsWorkloadStorage", "templateDynamicCards", "conditionalCheckboxes",
                      "workloadsConditionalComponent", "workloadsInstanceSearch", "inputField", "sqlPassiveNode",
                      "workloadDropdown", "pricingTablePLC2", "regionSelector"}
UNSUPPORTED_MATHS = {"workloadInstanceMath",
                     "workloadStorageMath", "dedicatedHostsMath"}

# Unit tables, copied from the bundle's unit libraries.
# frequency: output unit -> input unit -> rate (negative = divide by it)
FREQUENCY_RATES = {"perMillisecond": {"perSecond": -1000.0, "perMinute": -60000.0, "perHour": -3600000.0, "perDay": -86400000.0, "perWeek": -604800000.0, "perMonth": -2628000000.0, "thousandPerMonth": -2628000.0, "hundredThousandPerMonth": -26280.0, "millionPerMonth": -2628.0, "billionPerMonth": -2.628, "trillionPerMonth": -0.002628}, "perSecond": {"perMillisecond": 1000.0, "perMinute": -60.0, "perHour": -3600.0, "perDay": -86400.0, "perWeek": -604800.0, "perMonth": -2628000.0, "thousandPerMonth": -2628.0, "hundredThousandPerMonth": -26.28, "millionPerMonth": -2.628, "billionPerMonth": -0.002628, "trillionPerMonth": -2.628e-06}, "perMinute": {"perMillisecond": 60000.0, "perSecond": 60.0, "perHour": -60.0, "perDay": -1440.0, "perWeek": -10080.0, "perMonth": -43800.0, "thousandPerMonth": -43.8, "hundredThousandPerMonth": -0.438, "millionPerMonth": -0.0438, "billionPerMonth": -4.38e-05, "trillionPerMonth": -4.38e-08}, "perHour": {"perMillisecond": 3600000.0, "perSecond": 3600.0, "perMinute": 60.0, "perDay": -24.0, "perWeek": -168.0, "perMonth": -730.0, "thousandPerMonth": -0.73, "hundredThousandPerMonth": -0.0073, "millionPerMonth": -0.00073, "billionPerMonth": -7.3e-07, "trillionPerMonth": -7.3e-10}, "perDay": {"perMillisecond": 86400000.0, "perSecond": 86400.0, "perMinute": 1440.0, "perHour": 24.0, "perWeek": -7.0, "perMonth": -30.416666666666668, "thousandPerMonth": -0.030416666666666668, "hundredThousandPerMonth": -0.0003041666666666667, "millionPerMonth": -3.0416666666666666e-05, "billionPerMonth": -3.041666666666667e-08, "trillionPerMonth": -3.0416666666666667e-11}, "perWeek": {"perMillisecond": 604800000.0, "perSecond": 604800.0, "perMinute": 10080.0, "perHour": 168.0, "perDay": 7.0, "perMonth": -4.345238095238095, "thousandPerMonth": -0.004345238095238095, "hundredThousandPerMonth": -4.345238095238095e-05, "millionPerMonth": -4.345238095238095e-06, "billionPerMonth": -4.345238095238095e-09, "trillionPerMonth": -4.345238095238095e-12}, "perMonth": {"perMillisecond": 2628000000.0, "perSecond": 2628000.0, "perMinute": 43800.0, "perHour": 730.0, "perWeek": 4.345238095238095, "perDay": 30.416666666666668, "thousandPerMonth": 1000.0, "hundredThousandPerMonth": 100000.0, "millionPerMonth": 1000000.0, "billionPerMonth": 1000000000.0, "trillionPerMonth": 1000000000000.0}}
# fileSize: input unit -> output unit -> multiplier
SIZE_RATES = {"bytes": {"kb": 0.0009765625, "mb": 9.5367432e-07, "gb": 9.31323e-10, "tb": 9.094947e-13, "pb": 8.8817e-16}, "kb": {"bytes": 1024.0, "mb": 0.0009765625, "gb": 9.5367432e-07, "tb": 9.31323e-10, "pb": 9.094947e-13}, "mb": {"bytes": 1048576.0, "kb": 1024.0, "gb": 0.0009765625, "tb": 9.5367432e-07, "pb": 9.31322e-10}, "gb": {"bytes": 1073741824.0, "kb": 1048576.0, "mb": 1024.0, "tb": 0.0009765625, "pb": 9.53674e-07}, "tb": {"bytes": 1099511627776.0, "kb": 1099511627.78, "mb": 1048576.0, "gb": 1024.0, "pb": 0.00097656}, "pb": {"bytes": 1125899906842624.0, "kb": 1099511627776.0, "mb": 1073741824.0, "gb": 1048576.0, "tb": 1024.0}}
TIME_RATES = {"sec": {"min": 60.0, "hour": 3600.0, "day": 86400.0, "week": 604800.0, "month": 2628000.0}, "min": {"sec": 0.016667, "hour": 60.0, "day": 1440.0, "week": 10080.0, "month": 43800.0}, "hour": {"sec": 0.000277778, "min": 0.0166667, "day": 24.0, "week": 168.0, "month": 730.0}, "month": {"sec": 3.8e-08, "min": 2e-06, "hour": 0.00136986, "day": 0.0328767, "week": 0.230137}, "week": {"sec": 1.65e-07, "min": 9.92e-06, "hour": 0.00595, "day": 0.142857, "month": 4.34524}, "day": {"sec": 1.1574e-05, "min": 0.000694444, "hour": 0.0416667, "week": 7.0, "month": 30.4167}}
SECONDS_PER = {"sec": 1, "min": 60, "hr": 3600, "day": 86400, "week": 604800, "month": 2628000, "year": 31536000}
THROUGHPUT_RATES = {"kbps": {"gbps": 1048576, "mbps": 1024}, "mbps": {"kbps": -1024, "gbps": 1024},
                    "gbps": {"kbps": -1048576, "mbps": -1024}}  # output -> input, negative = divide
UTILIZATION_MAX = {"percentagePerMonth": 100, "hoursPerDay": 24, "hoursPerWeek": 168, "hoursPerMonth": 730,
                   "minutesPerDay": 1440, "minutesPerMonth": 43800}
MAGIC_WORDS = {"[ZERO_COST]": 0}


# ---------------------------------------------------------------------------
# Math commands
# ---------------------------------------------------------------------------
def _reduce(values: list, fn):
    if not values:
        raise CalcError("Reduce of empty array with no initial value")
    acc = values[0]
    for v in values[1:]:
        acc = fn(acc, v)
    return acc


def _max_min(values: list, pick) -> float:
    nums = [js_number(v) for v in values]
    if not nums:
        return -math.inf if pick is max else math.inf
    return js_max(*nums) if pick is max else js_min(*nums)


def execute(op: str | None, values, comp: dict):
    if op == "addition":
        return _reduce(values, lambda a, b: float(CTX.add(dec(a), dec(b))))
    if op == "subtraction":
        lo = comp.get("minValue")

        def sub(a, b):
            n = float(CTX.subtract(dec(a), dec(b)))
            return lo if lo is not None and not is_empty(lo) and js_number(lo) > n else n
        return _reduce(values, sub)
    if op == "division":
        return 0 if len(values) <= 1 else _reduce(
            values, lambda a, b: 0 if js_parse_float(b) == 0 else float(d_div(dec(a), dec(b))))
    if op == "multiplication":
        return 0 if len(values) <= 1 else _reduce(values, lambda a, b: float(CTX.multiply(dec(a), dec(b))))
    if op == "exponent":
        return 0 if len(values) <= 1 else _reduce(values, lambda a, b: float(d_pow(dec(a), dec(b))))
    if op in ("Maximum", "maximum"):
        return _max_min(values, max)
    if op in ("Minimum", "minimum"):
        return _max_min(values, min)
    if op == "variable":
        return values
    if op == "rounding":
        data, value = values["data"], values["value"]
        method = data.get("method")
        if data.get("toDecimal"):
            rm = {"standard": ROUND_HALF_UP, "roundUp": ROUND_CEILING, "roundDown": ROUND_FLOOR}.get(method)
            if data.get("decimalPlaces") is None:  # toDecimalPlaces(undefined) leaves the value as it is
                return float(dec(value))
            return float(round_dp(dec(value), int(data["decimalPlaces"]), rm))
        v, f = js_number(value), js_number(data.get("factor"))
        if method not in ("roundUp", "roundDown", "standard"):
            raise CalcError(f"unknown rounding method {method!r}")
        if f == 0:
            return v
        if math.isnan(v) or math.isnan(f):
            return math.nan
        q = v / f
        return {"roundUp": math.ceil, "roundDown": math.floor,
                "standard": lambda z: math.floor(z + 0.5)}[method](q) * f
    if op == "tieredPricingMath":
        return tier_cost(values["tieredPrice"], values["value"])
    if op == "snapShotMaths":  # EBS snapshots: initial full copy + half of each change per snapshot
        size, price = values.get("ebsStorage"), values.get("snapShotPricing")
        changed, per_month = values.get("amountSnapShotChanged"), values.get("snapShotFrequency")
        nonzero = lambda v: not math.isnan(js_parse_float(v)) and js_parse_float(v) != 0  # noqa: E731
        if not (nonzero(per_month) and nonzero(size) and nonzero(changed)):
            return 0
        initial = float(CTX.multiply(dec(size), dec(price)))
        each = float(CTX.multiply(dec(changed), dec(price)))
        incremental = float(CTX.multiply(dec(float(CTX.divide(dec(each), 2))), dec(per_month)))
        return float(CTX.add(dec(initial), dec(incremental)))
    return ec2_math(op, values)


def tier_cost(tiers, value) -> float:
    """Tiered price for `value` (float arithmetic, as in the bundle). A missing value is
    NaN there, so no tier gets a quantity."""
    t = js_number(value)
    total, prev_end = 0.0, math.nan
    for n, tier in enumerate(tiers if isinstance(tiers, list) else []):
        start, end, price = js_number(tier.get("startOfTier")), js_number(tier.get("endOfTier")), tier.get("price")
        open_ended = tier.get("endOfTier") == -1 and not isinstance(tier.get("endOfTier"), (str, bool))  # -1 === l
        if n == 0:
            span = math.inf if open_ended else end - start
            qty = js_max(js_min(span, t), 0)
        elif not open_ended:
            qty = js_max(js_min(end - prev_end, t - prev_end), 0)
        else:
            qty = js_max(t - prev_end, 0)
        prev_end = end
        if qty > 0:
            total += qty * js_number(price)
    return total


def tier_list(value):
    """The tiers a tieredPricingMath reads: a priced tier list, or one tier at a flat price."""
    if isinstance(value, dict):
        if isinstance(value.get("value"), list):
            return value["value"]
        if isinstance(value.get("tiers"), list):
            return value["tiers"]
        value = value.get("value")
    if isinstance(value, str) and value.strip():
        value = js_number(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return [{"startOfTier": 0, "endOfTier": -1, "price": value}]
    return None


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
def fill_required_default(comp: dict, entry):
    """Missing parts of a *required* input come from the definition's defaults."""
    st = comp.get("subType")
    if st not in PLAIN_INPUTS or not (comp.get("validations") or {}).get("required") and not comp.get("validation"):
        return entry
    fields = REQUIRED_DEFAULTS.get(st)
    if fields is None:
        raise CalcError(f"required {st} {comp.get('id')} has no default mapping")
    out = dict(entry or {})
    has = lambda f: f in comp or "rehydrate" + f[0].upper() + f[1:] in comp  # noqa: E731
    if not all(has(f) for f in fields.values()):
        return out
    if out and all(k in out and out[k] != "" for k in fields):  # null counts as present, as in JS
        return out
    for key, f in fields.items():
        if key in out and out[key] != "":
            continue
        rf = "rehydrate" + f[0].upper() + f[1:]
        v = comp[rf] if rf in comp else comp[f]
        if isinstance(v, dict):
            out[key] = f"{v.get('size')}|{v.get('frequency')}" if st == "fileSize" else v
        else:
            out[key] = js_str(v) if not isinstance(v, list) else v
    return out


def file_size(value, comp: dict, unit: str | None):
    sizes = [s.get("id") for s in comp.get("dropDownSize") or []]
    freqs = [f.get("id") for f in comp.get("dropDownFrequency") or []]
    ids = [f"{s}|NA" for s in sizes] if not freqs else [f"{s}|{f}" for s in sizes for f in freqs]
    if unit not in ids:
        return None
    parts = unit.split("|")
    steps = [(comp.get("outputSize"), SIZE_RATES)]
    if comp.get("outputFrequency") and comp.get("outputFrequency") != "NA":
        steps.append((comp.get("outputFrequency"), TIME_RATES))
    acc = value
    for i, (out, table) in enumerate(steps):
        if not out or parts[i] == out:
            continue
        try:
            rate = table[parts[i]][out]
        except KeyError:
            raise CalcError(f"no {parts[i]}->{out} conversion for {comp.get('id')}") from None
        acc = float(CTX.multiply(dec(acc if truthy(acc) else "0"), dec(rate)))
    return acc


def frequency(value, comp: dict, unit: str | None):
    out = (comp.get("outputFrequency") or {}).get("id")
    if not truthy(value) and value != 0:
        value = "0"
    if not isinstance(comp.get("outputFrequency"), dict):
        raise CalcError(f"{comp.get('id')}: no outputFrequency")
    if unit not in {o.get("id") for o in comp.get("options") or []}:  # checked first: the lookup comes first
        raise CalcError(f"frequency unit {unit!r} not an option of {comp.get('id')}")
    if out == unit:
        calc = value
    else:
        rate = FREQUENCY_RATES.get(out or "", {}).get(unit or "")
        if rate is None:
            raise CalcError(f"no {unit}->{out} frequency conversion")
        d = CTX.multiply(dec(value), dec(rate)) if rate > 0 else CTX.divide(dec(value), dec(-rate))
        dp = comp.get("decimalPlaces")
        calc = float(dec_fixed(d, int(dp)) if dp is not None else dec_fixed(d))
    return to_fixed(calc, comp.get("decimalPlaces") or 2)


def duration(value, comp: dict, unit: str | None):
    out = comp.get("outputDurationUnit")
    if unit not in {o.get("value") for o in comp.get("dropDownDuration") or []}:
        unit = None
    if not unit or not out or unit == out:
        return value if truthy(value) else 0
    if not truthy(value):
        return 0
    d = CTX.divide(CTX.multiply(dec(value), SECONDS_PER[unit]), SECONDS_PER[out])
    return round_dp(d, 2, ROUND_UP)


def throughput(value, comp: dict, unit: str | None):
    opts = {str(o.get("value")) for o in comp.get("options") or []}
    out = (comp.get("outputThroughput") or {}).get("value")
    if not truthy(value) or unit not in opts:
        return 0
    if out == unit:
        return value
    rate = THROUGHPUT_RATES.get(out or "", {}).get(unit or "")
    if rate is None:
        raise CalcError(f"no {unit}->{out} throughput conversion for {comp.get('id')}")
    return float(CTX.multiply(dec(value), rate) if rate > 0 else CTX.divide(dec(value), -rate))


def utilization(value, comp: dict, unit: str | None):
    if unit not in UTILIZATION_MAX:
        raise CalcError(f"utilization unit {unit!r} not valid")
    if value is None or is_empty(value) or math.isnan(js_number(value)):
        return ""
    hours = js_number(value) / UTILIZATION_MAX[unit] * 730
    if comp.get("roundUpToHours"):
        return math.ceil(hours)
    dp = comp.get("decimalPlaces")
    return float(round_dp(dec(hours), 4 if dp is None else int(dp), ROUND_UP))


def input_value(comp: dict, entry: dict):
    """(value for the maths, component state value for displayIf)."""
    st, v, unit = comp.get("subType"), entry.get("value"), entry.get("unit")
    if st == "numericInput":
        return v, v
    if st == "checkbox":
        return v, v
    if st == "percentInput":
        m = float(CTX.divide(dec(v), 100)) if truthy(v) else None
        return m, m
    if st == "dropdown":
        if isinstance(v, (dict, list)):
            return None, None
        return v, {"selectedId": v}
    if st == "radioTiles":
        if not any(o.get("value") == v for o in comp.get("radioOptions") or []):
            raise CalcError(f"{v!r} is not an option of {comp.get('id')}")
        return v, v
    if st == "frequency":
        m = frequency(v, comp, unit)
        return m, m
    if st == "durationInput":
        m = duration(v, comp, unit)
        return m, m
    if st == "fileSize":
        m = file_size(v, comp, unit)
        return m, m
    if st == "throughput":
        m = throughput(v, comp, unit)
        return m, m
    if st == "utilization":
        m = utilization(v, comp, unit)
        return m, m
    raise Unsupported(f"input subType {st!r}")


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------
GLOBAL_KEYS = ["Any", "any", "", "all", "All", "All regions"]  # non-regional entries of a price file


def split_regions(regions: dict) -> tuple[dict, dict]:
    """(regional, non-regional): every regional entry also gets the global prices it lacks."""
    glob = {}
    for k in GLOBAL_KEYS:
        if k in regions:
            glob.update(regions[k])
    regional = {r: {**v, **{k: g for k, g in glob.items() if k not in v}}
                for r, v in regions.items() if r not in GLOBAL_KEYS}
    return regional, {k: regions[k] for k in GLOBAL_KEYS if k in regions}


def first_global(entries: dict) -> dict | None:
    return next((entries[k] for k in GLOBAL_KEYS if entries.get(k)), None)


class Prices:
    """Price files by mappingDefinitionName for one service definition, loaded on first use."""

    def __init__(self, defn: dict):
        self.urls = {m["mappingDefinitionName"]: m["mappingDefinitionURL"]
                     for m in defn.get("mappingDefinitions") or [] if m.get("mappingDefinitionName")}
        self.no_regions = bool(defn.get("disableRegionSupport"))
        self.used: set = set()  # price file URLs this service read (provenance)

    def _split(self, name: str | None) -> tuple[dict, dict] | None:
        url = self.urls.get(name)
        if not url:
            return None
        if url.endswith("/metadata.json"):
            raise Unsupported(f"PLC 2.0 price map {name!r} (table/data-transfer pricing)")
        full = PRICING_BASE + url.replace("[currency]", "USD")
        self.used.add(full)
        if full not in _SPLIT:
            _SPLIT[full] = split_regions(load_price_file(full).get("regions") or {})
        return _SPLIT[full]

    def plc_metadata(self, name: str | None) -> dict | None:
        """A PLC 2.0 map's metadata.json (manifest, selectors, locations): table inputs read it."""
        url = self.urls.get(name)
        if not url or not url.endswith("/metadata.json"):
            return None
        full = PRICING_BASE + url.replace("[currency]", "USD")
        self.used.add(full)
        return load_price_file(full)

    def region(self, name: str | None, location: str | None, fallback: bool = True) -> dict | None:
        """Prices for `location` as the recompute loads them: the regional entries, or the global
        ones when the file has no regional entry at all. disableRegionSupport services fall back
        to the first global entry of that map (`fallback=False`: displayIf's view, no fallback)."""
        split = self._split(name)
        if split is None:
            return None
        regions = split[0] or split[1]
        found = regions.get(location)
        if found is None and fallback and self.no_regions:
            found = first_global(regions)
        return found

    def automation_units(self, location: str | None) -> dict:
        """Metered units displayAutomation checks cards against (data transfer maps excluded)."""
        units = {}
        for name in self.urls:
            if name.startswith("datatransfer"):
                continue
            try:
                split = self._split(name)
            except Unsupported:
                continue
            regional, nonregional = split or ({}, {})
            units.update(regional.get(location) or (first_global(nonregional) if self.no_regions else None) or {})
        return units


_PRICE_FILES: dict = {}
_SPLIT: dict = {}


def reset_caches() -> None:
    """Forget every definition and price file read in this process."""
    import calc_dt
    import calc_ec2
    import calc_ipm
    import calc_utils
    for f in (calc_utils.load_service, calc_utils.load_locations, calc_utils.load_manifest, calc_utils.load_regions):
        f.cache_clear()
    for cache in (_PRICE_FILES, _SPLIT, calc_ec2._FILES, calc_ec2._LISTS, calc_dt._TABLES, calc_ipm._FILES):
        cache.clear()


@contextlib.contextmanager
def live():
    """Price against the files AWS serves now: CALC_SNAPSHOT/CALC_OFFLINE are ignored inside,
    so a check of what a link will show can't pass on pinned (possibly older) prices."""
    saved = {k: os.environ.pop(k, None) for k in ("CALC_SNAPSHOT", "CALC_OFFLINE")}
    reset_caches()
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v
        reset_caches()


def load_price_file(url: str) -> dict:
    if url not in _PRICE_FILES:
        _PRICE_FILES[url] = curl_get(url)
    return _PRICE_FILES[url]


def price_component(comp: dict, prices: Prices, location: str | None, values: dict):
    st = comp.get("subType")
    if st == "staticPricePoint":
        return comp.get("value")
    region = prices.region(comp.get("mappingDefinitionName"), location)

    def key(k, var):
        return values.get(var) if var else (k or "price")
    if st == "singlePricePoint":
        mu = comp.get("meteredUnit") or {}
        unit = values[mu["originalId"]] if mu.get("originalId") in values else (
            mu.get("allRegions") or mu.get(location))
        return ((region or {}).get(unit) or {}).get(key(comp.get("key"), comp.get("variableKeyId"))) or 0
    if st == "pricingComboV2":
        ref = (comp.get("refers") or [None])[0]
        if not (ref and ref.get("variableId")):
            return 0
        name = values.get(ref["variableId"])
        if region is None:
            raise CalcError(f"no {comp.get('mappingDefinitionName')} pricing in {location}")
        if isinstance(name, str) and name in region:
            return region[name].get(key(ref.get("key"), ref.get("variableKeyId")))
        return MAGIC_WORDS.get(name, 0) if isinstance(name, str) else 0
    if st == "tieredPricing":
        by_region = comp.get("tiers")
        tiers = (by_region.get(location_code(location)) or by_region.get("allRegions")) \
            if isinstance(by_region, dict) else None
        if not isinstance(tiers, list):  # the bundle maps over it: TypeError
            raise CalcError(f"{comp.get('id')}: no tiers for {location}")
        return {"value": [{**t, "price": ((region or {}).get(t.get("meteredUnit")) or {}).get("price", 0)}
                          for t in tiers]}
    raise Unsupported(f"pricing subType {st!r}")


def js_replace_all(s: str, find: str, repl: str) -> str:
    """s.replace(new RegExp(escape(find), "g"), repl): repl's $$, $&, $` and $' are patterns."""
    if not find:  # an empty pattern matches between every character
        positions = list(range(len(s) + 1))
    else:
        positions, i = [], s.find(find)
        while i >= 0:
            positions.append(i)
            i = s.find(find, i + len(find))
    if not positions:
        return s
    out, last = [], 0
    for pos in positions:
        end = pos + len(find)

        def sub(m: re.Match, pos=pos, end=end) -> str:
            return {"$$": "$", "$&": s[pos:end], "$`": s[:pos], "$'": s[end:]}[m.group(0)]
        out += [s[last:pos], re.sub(r"\$[$&`']", sub, repl)]
        last = end
    return "".join(out) + s[last:]


def concatenate(operands, states: dict) -> str:
    out = []
    for o in operands or []:
        if o and o.get("variableId"):
            s = states.get(o["variableId"]) or {}
            v = s.get("initialState") or s.get("value")
            if isinstance(v, str):
                out.append(v)
        elif o and o.get("constant"):
            out.append(js_str(o["constant"]))
    return "".join(out)


def replace(comp: dict, states: dict):
    s = states.get(comp.get("originalId"))
    if not s:
        return {}
    v = s.get("initialState") or s.get("value")
    if not isinstance(v, str):
        return v
    for r in comp.get("replacements") or []:
        if isinstance(r.get("originalString"), str) and isinstance(r.get("replaceString"), str):
            v = js_replace_all(v, r["originalString"], r["replaceString"])
    return v


def location_code(location: str | None) -> str | None:
    return next((code for code, name in region_locations().items() if name == location), None)


def region_locations() -> dict:
    return {v["code"]: v["name"] for v in load_locations().values() if v.get("code")}


# ---------------------------------------------------------------------------
# displayIf
# ---------------------------------------------------------------------------
def display_if(cond, states: dict, pricing) -> bool:
    """The calculator's displayIf (matchObject): missing values compare false, not 0."""
    def lookup(o):
        if not isinstance(o, dict):
            return None
        if o.get("type") == "meteredUnit":
            unit = o.get("meteredUnit")
            if o.get("id") is not None:
                unit = lookup({"type": "component", "id": o["id"]})
            if unit is None:
                return None
            data = pricing(o.get("mappingDefinitionName"))
            return ((data or {}).get(unit) or {}).get("price") if isinstance(unit, str) else None
        if o.get("type") == "component":
            v = (states.get(o.get("id")) or {}).get("value") if isinstance(states.get(o.get("id")), dict) else None
            return v["selectedId"] if isinstance(v, dict) and v.get("selectedId") else v
        return None

    def both_numbers(a, b) -> tuple[Any, Any]:
        x, y = js_number(a), js_number(b)
        if math.isnan(x) and math.isnan(y):
            return js_str(a), js_str(b)
        return (0 if math.isnan(x) else x), (0 if math.isnan(y) else y)

    def ev(c) -> bool:
        try:
            if not isinstance(c, dict) or not c:
                return False
            op, args = next(iter(c.items()))
            if op == "exists":
                return defined(lookup(args))
            if op == "and":
                return all(ev(x) for x in args)
            if op == "or":
                return any(ev(x) for x in args)
            if op == "not":
                return not ev(args)
            if op in ("checkboxChecked", "checkboxNotChecked"):
                return truthy(lookup(args)) == (op == "checkboxChecked")
            if op in ("==", ">", ">=", "<", "<="):
                if len(args) != 2:
                    return False
                a, b = lookup(args[0]), lookup(args[1])
                a, b = (a if defined(a) else args[0]), (b if defined(b) else args[1])
                if op == "==":
                    if a is None or b is None:
                        return False
                    return js_equals(a, b) or js_number(a) == js_number(b)
                x, y = both_numbers(a, b)
                return {">": x > y, ">=": x >= y, "<": x < y, "<=": x <= y}[op]
        except (TypeError, ValueError, KeyError, AttributeError):
            return False
        return False
    return ev(cond)


def automation_display(cond, units: dict) -> bool:
    """displayAutomation's card condition: only metered-unit "exists" counts."""
    def ev(c, neg=False):
        if not isinstance(c, dict) or not c:
            return not neg
        op, args = next(iter(c.items()))
        if op == "exists":
            if isinstance(args, dict) and args.get("type") == "meteredUnit" and args.get("meteredUnit"):
                return units.get(args["meteredUnit"]) is not None
            return not neg
        if op == "and":
            return all(ev(x, neg) for x in args)
        if op == "or":
            return any(ev(x, neg) for x in args)
        if op == "not":
            return not ev(args, not neg)
        return not neg
    return ev(cond)


def combo_units(comp: dict, components: list) -> list | str:
    """Metered units a pricingComboV2 refer can produce: the dropdown's option ids passed
    through the concatenate/replace chain in front of it. "invalid" or "runtime" otherwise."""
    chain, seen, cur = [comp], set(), dict(comp)
    while True:
        if cur.get("id"):
            if cur["id"] in seen:
                return "invalid"
            seen.add(cur["id"])
        st = cur.get("subType")
        if st == "dropdown":
            break
        if st == "concatenate":
            ref = next((o["variableId"] for o in reversed(cur.get("operands") or [])
                        if isinstance(o, dict) and o.get("variableId")), None)
        elif st == "replace":
            reps = cur.get("replacements")
            ok = isinstance(reps, list) and all(isinstance(r, dict) and isinstance(r.get("originalString"), str)
                                                and isinstance(r.get("replaceString"), str) for r in reps)
            ref = cur.get("originalId") if ok else None
        else:
            ref = None
        if not ref:
            return "invalid"
        nxt = next((c for c in components if c.get("id") == ref), None)
        if nxt is None:
            exported = any(c.get("type") == "input" and c.get("subType") == "columnFormIPM"
                           and any(r.get("exportValueAs") == ref for r in c.get("row") or []) for c in components)
            return "runtime" if exported else "invalid"
        cur = dict(nxt)
        chain.append(cur)
        if cur.get("subType") not in ("concatenate", "replace", "dropdown"):
            return "invalid"
    opts = cur.get("options") or []
    if not opts or not all(isinstance(o, dict) and isinstance(o.get("id"), str) and o["id"] for o in opts):
        return "invalid"
    steps = []
    for c in reversed(chain[:-1]):
        if c.get("subType") == "concatenate":
            pre = next((o["constant"] for i, o in enumerate(c.get("operands") or []) if i == 0 and "constant" in o), "")
            post = next((o["constant"] for i, o in enumerate(c.get("operands") or []) if i > 0 and "constant" in o), "")
            steps.append(lambda v, a=pre, b=post: re.sub(r"\s{2,}", " ", f"{a} {v} {b}").strip())
        else:
            for r in c.get("replacements") or []:
                if isinstance(r.get("originalString"), str) or isinstance(r.get("replaceString"), str):
                    steps.append(lambda v, a=r.get("originalString"), b=r.get("replaceString"): v.replace(a, b))
    out = []
    for o in opts:
        v = o["id"]
        for f in steps:
            v = f(v)
        out.append(v)
    return out


def visible_templates(defn: dict, prices: Prices, location: str | None, region: str | None) -> list:
    """The templates the calculator works with. With displayAutomation it drops cards whose
    prices don't exist in the region, then templates that are excluded for the region, hidden
    by their own displayIf, a lone data-transfer card, or left without cards."""
    templates = [t for t in defn.get("templates") or [] if isinstance(t, dict)]
    if not defn.get("displayAutomation"):
        return templates
    units = prices.automation_units(location)
    trace: list = []  # pricingComboV2 units: the bundle accumulates them across cards and templates
    out = []
    for template in templates:
        t = dict(template)
        if t.get("subType") != "subService" and "cards" in t:
            t["cards"] = visible_cards(t.get("cards") or [], units, trace, location)
        cards = t.get("cards")
        if t.get("subType") == "subService":
            shown = True
        elif region in (t.get("excludeRegion") or []):
            shown = False
        elif isinstance(cards, list) and any(c.get("cardType") == "dataTransferV2" for c in cards):
            shown = len(cards) != 1
        else:
            shown = "cards" not in t or len(cards or []) != 0
        if shown and (not t.get("displayIf") or automation_display(t["displayIf"], units)):
            out.append(t)
    return out


def visible_cards(cards: list, units: dict, trace: list, location: str | None) -> list:
    """displayAutomation's card filter: a card stays if its prices exist in the region."""
    everything = [c for card in cards for c in (card.get("inputSection") or {}).get("components") or []]
    kept = []
    for card in cards:
        comps = (card.get("inputSection") or {}).get("components") or []
        has_table = any(c.get("type") == "input" and c.get("subType") == "columnFormIPM" for c in comps)
        used, combo_state = set(), "valid"
        for c in comps:
            if c.get("type") != "pricing" or c.get("subType") != "pricingComboV2":
                continue
            refs = c.get("refers")
            if not isinstance(refs, list) or any(r is None for r in refs):
                combo_state = "invalid"
                break
            for r in refs:
                ref = next((x for x in everything if x.get("id") == r.get("variableId")), None) \
                    if isinstance(r.get("variableId"), str) and r["variableId"] else None
                got = combo_units(ref, everything) if ref else "invalid"
                if got == "invalid":
                    combo_state = "invalid"
                    break
                if got == "runtime":
                    combo_state = "runtime"
                elif combo_state == "valid":
                    trace.append(got)
            if combo_state == "invalid":
                break
        if combo_state == "valid":
            used.update(u for t in trace for u in t)
        for c in comps:
            if c.get("type") == "pricing" and c.get("subType") == "singlePricePoint":
                mu = c.get("meteredUnit") or {}
                used.add(mu.get(location_code(location)) or mu.get("allRegions"))
            elif c.get("type") == "pricing" and c.get("subType") == "tieredPricing":
                tiers = c.get("tiers") or {}
                region_tiers = tiers.get(location_code(location)) or tiers.get("allRegions") or []
                used.update(t.get("meteredUnit") for t in region_tiers)
        used.discard(None)
        if has_table:  # shown if its PLC price maps cover the region; kept here, and the table input
            shown = True  # itself is refused as unsupported if this template is the one priced
        else:
            shown = (not used or (all if len(used) == 1 else any)(units.get(u) is not None for u in used))
        if (not card.get("displayIf") or automation_display(card["displayIf"], units)) and shown:
            kept.append(card)
    return kept


# ---------------------------------------------------------------------------
# One service, as the calculator rehydrates it
# ---------------------------------------------------------------------------
UNPORTED_SUBTYPES = {"regionSelector", "pricingTablePLC2", "templateDynamicCards"}
UNPORTED_KEYS = ("deriveFrom", "mappingIds")  # value derived from another component / another service


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def check_ported(cards: list) -> None:
    """Refuse up front what the port doesn't implement, even where it would sit unused or
    hidden (a region-switching card, a derived dropdown): never a silent wrong number."""
    for card in cards:
        if card.get("cardType") == "machineSpecification" or card.get("repeatable"):
            raise Unsupported(f"card type {card.get('cardType') or 'repeatable'!r}")
        for c in _walk([card.get("inputSection"), card.get("mathsSection")]):
            if c.get("subType") in UNPORTED_SUBTYPES:
                raise Unsupported(f"component subType {c.get('subType')!r}")
            hit = next((k for k in UNPORTED_KEYS if k in c), None)
            if hit:
                raise Unsupported(f"{hit} on {c.get('id')!r}")


def _is_js_zero(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == 0


class _Service:
    def __init__(self, svc: dict):
        self.svc = svc
        self.defn = load_service(svc.get("serviceCode"))
        self.location = region_locations().get(svc.get("region"))
        self.prices = Prices(self.defn)
        self.saved = json.loads(json.dumps(svc.get("calculationComponents") or {}))
        self.states = dict(self.saved)  # the calculator's calculationComponents after rehydrate
        self.values = {}                # its value map (inputs, prices, maths results)
        self.sub_totals = []
        self.missing, self.on_error, self.errors, self.other_errors = set(), set(), [], []
        self.dynamic = {}               # table cells/tags exported by name (seen by concatenate/replace)
        self.card_values = {}

    def pricing(self, name):
        try:
            return self.prices.region(name, self.location, fallback=False) if self.location else None
        except Unsupported:
            return None  # PLC maps aren't in the displayIf pricing list

    def run(self) -> None:
        templates = visible_templates(self.defn, self.prices, self.location, self.svc.get("region"))
        tid = self.svc.get("estimateFor") or (templates[0].get("id") if templates else None)
        template = next((t for t in templates if t.get("id") == tid), None) or next(
            (t for t in templates if t.get("mappingFromTemplate") == tid), None)
        if template is None:
            return  # no matching template: the calculator prices nothing
        cards = template.get("cards") or []
        check_ported(cards)
        for card in cards:
            comps = (card.get("inputSection") or {}).get("components") or []
            card_conditional = "displayIf" in card
            self.card_values = {}  # this card's concatenate/replace results (they win over dynamic values)
            for c in comps:  # a table's exported cells, from the saved row, before the card runs
                if c.get("subType") == "columnFormIPM":
                    saved_row = (self.states.get(c.get("id")) or {}).get("value")                         if isinstance(self.states.get(c.get("id")), dict) else None
                    row = saved_row[0] if isinstance(saved_row, list) and saved_row else None
                    if not row:
                        continue
                    for cell in c.get("row") or []:
                        if cell.get("exportValueAs") and cell.get("selectorId"):
                            self.dynamic[cell["exportValueAs"]] = row.get(cell["selectorId"])
            for c in comps:
                if (c.get("validations") or {}).get("required") and not ("displayIf" in c or card_conditional) \
                        and c.get("id") not in self.saved:
                    self.missing.add(c.get("id"))
            card_errors = []
            for comp in comps:
                try:
                    self.component(comp)
                except CalcError as e:
                    if not ("displayIf" in comp or card_conditional):
                        self.on_error.add(comp.get("id"))
                        card_errors.append(str(e))
            if card_errors:
                self.errors.append("; ".join(card_errors))
            if card.get("mathsSection"):
                try:
                    self.maths(card)
                except CalcError as e:
                    self.errors.append(str(e))
                    self.other_errors.append(str(e))

    def component(self, comp: dict) -> None:
        cid, typ, st = comp.get("id"), comp.get("type"), comp.get("subType")
        if typ == "pricing":
            if st in ("concatenate", "replace"):
                view = {**self.states, **self.dynamic, **self.card_values}
                v = concatenate(comp.get("operands"), view) if st == "concatenate" else replace(comp, view)
                self.values[cid], self.states[cid] = v, {"value": v}
                self.card_values[cid] = {"value": v}
            elif st == "ec2PriceFetcher":  # a UI loader; the price list comes in with the instance
                self.values[cid] = None
            else:
                self.values[cid] = price_component(comp, self.prices, self.location, self.values)
            return
        if typ != "input":
            return
        if st == "columnFormIPM":
            try:
                self.table(comp)
            except CalcError as e:  # the calculator's message names the component type
                raise CalcError(f"columnFormIPM {cid}: {e}") from None
            return
        if cid in self.saved and self.saved[cid] is None and st in PLAIN_INPUTS and \
                not ((comp.get("validations") or {}).get("required") or comp.get("validation")):
            raise CalcError(f"Cannot read properties of null (reading 'initialState') for {cid}")
        entry = fill_required_default(comp, self.saved.get(cid))
        required = (comp.get("validations") or {}).get("required")
        if entry is None or is_empty(entry):
            if required and "displayIf" not in comp:
                raise CalcError(f"Could not parse saved value for {cid}")
            entry = {"value": 0, "unit": ""}
        v = entry.get("value")
        if _is_js_zero(v) and st != "priceSelector":  # the bundle runs priceSelector even at 0
            self.values[cid], self.states[cid] = v, None
        elif st in REQUIRED_DEFAULTS or st == "checkbox":
            m, shown = input_value(comp, entry)
            self.values[cid] = m
            self.states[cid] = {"initialState": v if st == "dropdown" else entry, "value": shown}
        elif st in EC2_INPUTS:
            self.values[cid], self.states[cid] = ec2_input(st, comp, entry, self)
        elif st == "dataTransferV2":
            if not truthy(v):
                self.values[cid], self.states[cid] = 0, None
            else:  # [] too: the calculator loads the region's data transfer prices either way
                name = comp.get("mappingDefinitionName")
                cost = transfer_value(v, self.svc.get("region"), name,
                                      self.prices.region(name, self.location, fallback=False))
                self.values[cid], self.states[cid] = cost, {"value": cost}
        elif st in UNSUPPORTED_INPUTS:
            raise Unsupported(f"input subType {st!r}")
        else:  # not an input the calculator evaluates (alert, text, ...)
            self.values[cid], self.states[cid] = None, None

    def table(self, comp: dict) -> None:
        """A columnFormIPM table: its price entries and exported values go into the value map."""
        meta = self.prices.plc_metadata(comp.get("mappingDefinitionName"))
        if not isinstance(meta, dict) or not isinstance(meta.get("manifest"), dict):
            raise CalcError(f"IPM: no PLC 2.0 metadata for {comp.get('mappingDefinitionName')!r}")
        region = self.svc.get("region")
        saved = json.loads(json.dumps(self.saved.get(comp.get("id")))) if comp.get("id") in self.saved else None
        out = table_prices(comp, saved, region, region_table().get(region), meta, self.prices.used)
        for e in out["prices"]:
            self.values[e["type"]] = e["value"]
            if e.get("tiers"):
                self.values[f"{e['type']}#tiers"] = e["tiers"]
        self.states[comp.get("id")] = out["state"]
        for t in out["tags"]:
            self.values[t["id"]] = t["value"]
            self.dynamic[t["id"]] = {"value": t["value"]}

    def maths(self, card: dict) -> None:
        view = {**self.states, **self.dynamic}  # displayIf also sees the tables' exported values
        pricing = self.pricing
        if card.get("displayIf") and not display_if(card["displayIf"], view, pricing):
            return
        for comp in (card.get("inputSection") or {}).get("components") or []:
            if "displayIf" in comp and not display_if(comp["displayIf"], view, pricing):
                cid = comp.get("id")
                self.values.pop(cid, None)
                self.states.pop(cid, None)
                view.pop(cid, None)
        values = self.values

        def qe(o):
            if o.get("constant") is not None:
                return o["constant"]
            var = o.get("variableId")
            return values.get(var) if isinstance(var, str) else None

        for section in card["mathsSection"]:
            for comp in section.get("components") or []:
                typ, st = comp.get("type"), comp.get("subType")
                shown = display_if(comp["displayIf"], view, pricing) if "displayIf" in comp else True
                if typ in ("maths", "variable") and shown:
                    self.math(comp, qe, view)
                if typ == "display" and st == "priceDisplay" and comp.get("subTotalRefer"):
                    self.sub_totals.append({"costType": comp.get("costType") or "",
                                            "value": float(dec(values.get(comp["subTotalRefer"])))})
                if st == "ec2PriceDisplay":  # one field of the EC2 strategy maths' result
                    ref = values.get(comp.get("refer"))
                    if ref is None:
                        raise CalcError(f"{comp.get('id')}: no EC2 pricing result")
                    self.sub_totals.append({"costType": comp.get("costType") or "",
                                            "value": ref.get(comp.get("path")) if isinstance(ref, dict) else None})

    def math(self, comp: dict, qe, view: dict) -> None:
        values, cid, st = self.values, comp.get("id"), comp.get("subType")
        operands = comp.get("operands")
        op = comp.get("operation") or st
        if st in UNSUPPORTED_MATHS:
            raise Unsupported(f"maths subType {st!r}")
        if not isinstance(operands, list) and operands is not None:
            raise CalcError(f"{cid}: operands must be a list")
        if st == "rounding":
            if not operands:
                raise CalcError(f"{cid}: rounding needs an operand")
            b = {"value": qe(operands[0]), "data": comp}
        elif st == "tieredPricingMath":
            i, o = values.get(comp.get("inputRefer")), values.get(comp.get("tieredPricingRefer"))
            tiers = tier_list(o if isinstance(o, dict) else
                              {"value": o, "tiers": values.get(f"{comp.get('tieredPricingRefer')}#tiers")})
            if isinstance(i, str):
                i = js_parse_float(i)
                i = 0 if math.isnan(i) else i
            b = {"tieredPrice": tiers, "value": i}
        elif st == "variable":
            ref = comp.get("refer")  # a JS Map lookup: a list key never matches
            b = values.get(ref) if isinstance(ref, str) else None
        elif st == "snapShotMaths":
            b = {o.get("operand"): qe(o) for o in operands or []}
        elif st == "ec2AdvPricingStrategyMath":  # [strategy, tenancy, region, service id]
            if operands is None:
                b = None
            elif not operands or operands[0] is None:
                raise CalcError(f"{cid}: no pricing strategy operand")
            else:
                b = [qe(operands[0]), qe(operands[1]), self.svc.get("region"), None] if len(operands) > 1                     else qe(operands[0])
        elif st == "ec2Variable":
            ref = comp.get("refer")
            b = {"refer": values.get(ref) if isinstance(ref, str) else None, "path": comp.get("path")}
        else:
            if operands is None:
                raise CalcError(f"{cid}: no operands")
            b = [v for v in (qe(o) for o in operands) if v != HIDDEN]
        ops = operands or []
        all_required = operands is not None and all(
            o is not None and (o.get("required") or o.get("constant") is not None) for o in ops)
        bypass = st == "maxMin" and comp.get("allowZero") is True and all_required
        zero_ok = comp.get("isZeroValid")

        def valid(v) -> bool:
            t = js_parse_float(v)
            if zero_ok:
                return t >= 0
            return (op not in ("multiplication", "addition") or t != 0) and not math.isnan(t)
        ok = operands is None or not any(
            (o.get("required") or (truthy(o.get("constant")) and op == "subtraction")) and not valid(qe(o))
            for o in ops)
        if (b is not None and ok) or bypass:
            args = [v for v in b or [] if v is not None] if op == "multiplication" else b
            r = execute(op, args, comp)
            if comp.get("decimalPlaces"):
                r = to_fixed(r, int(comp["decimalPlaces"]))
            values[cid], view[cid] = r, {"value": r}
        else:  # "Not doing Math"
            values[cid], view[cid] = 0, {"value": 0}

    def status(self, cost: dict, sub: bool = False) -> str | None:
        if self.errors and not sub and any("columnFormIPM" in e and "Best Match" in e for e in self.errors):
            return "inError"  # a table row the price data can't match: the calculator asks for input
        if self.errors:
            return "inError" if self.on_error <= self.missing and not self.other_errors else "readOnly"
        return cost_status(self.svc.get("serviceCost"), cost)


def rollup(sub_totals: list) -> dict:
    """serviceCost from the price displays: summed per cost type, then rounded to cents."""
    sums = {}
    for s in sub_totals:
        k = s["costType"].lower()
        sums[k] = sums.get(k, 0) + js_parse_float(s["value"])
    return {k: float(dec_fixed(dec(v), 2)) + 0.0 for k, v in sums.items()}  # + 0.0: -0 as 0, like JSON in JS


def cost_status(old: dict | None, new: dict) -> str | None:
    """"priceUpdated" when the saved serviceCost differs from the recomputed one."""
    old, new = old or {}, new or {}
    if not (old and new):
        return None
    keys = list(new) if len(new) > len(old) else list(old)
    same = all(to_fixed(js_number(old.get(k)), 2) == to_fixed(js_number(new.get(k)), 2) for k in keys)
    return None if same else "priceUpdated"


def price_service(svc: dict, used: set | None = None) -> dict:
    """The calculator's own serviceCost and status for one estimate service entry.
    Raises Unsupported when a component can't be evaluated exactly. `used` collects the
    URLs of every file the result depends on."""
    used = set() if used is None else used
    used.update({LOCATIONS_URL, SERVICE_DEF_URL.format(code=svc.get("serviceCode"))})
    defn = load_service(svc.get("serviceCode"))
    if defn.get("subType") == "subServiceSelector":
        if defn.get("mappingFromSubServices"):
            raise Unsupported("mappingFromSubServices (sub-services merged into the parent)")
        subs, statuses, merged, group_sub_totals = [], [], {}, []
        for sub in svc.get("subServices") or []:
            used.add(SERVICE_DEF_URL.format(code=sub.get("serviceCode")))
            s = _Service(sub)
            s.run()
            used.update(s.prices.used)
            cost = rollup(s.sub_totals)
            status = s.status(cost, sub=True) if s.errors else None
            if status:
                statuses.append(status)
            subs.append({"serviceCost": cost, "status": status,
                         "monthly": cost.get("monthly"), "upfront": cost.get("upfront")})
            for k, v in cost.items():
                merged[k] = merged.get(k, 0) + v
            group_sub_totals += s.sub_totals
        status = ("readOnly" if "readOnly" in statuses else "inError") if statuses else \
            cost_status(svc.get("serviceCost"), rollup(group_sub_totals))
        return {"serviceCost": merged, "monthly": merged.get("monthly"), "upfront": merged.get("upfront"),
                "status": status, "subServices": subs}
    s = _Service(svc)
    s.run()
    used.update(s.prices.used)
    cost = rollup(s.sub_totals)
    out = {"serviceCost": cost, "monthly": cost.get("monthly"), "upfront": cost.get("upfront"),
           "status": s.status(cost), "subServices": []}
    if s.errors:
        out["errors"] = s.errors
    return out


def price_estimate(estimate: dict) -> dict:
    """{"priced": {service id: ...}, "unsupported": {service id: {...}}, "priceFiles": {...}}.
    `priced` has the shape browser_readback.js produces, so calc_save.py --costs takes it."""
    priced, unsupported, used = {}, {}, set()
    try:  # problems that make the calculator drop the whole estimate
        load_errors = loader_check(estimate, used)
    except (KeyError, TypeError, AttributeError, IndexError, ValueError, ArithmeticError) as e:
        load_errors = [f"engine error replaying the calculator's EC2 loader ({type(e).__name__}: {e}); "
                       "please report"]
    for sid, svc in all_services(estimate):
        try:
            priced[sid] = {**price_service(svc, used), "fingerprint": service_fingerprint(svc)}
        except Unsupported as e:
            unsupported[sid] = {"serviceCode": svc.get("serviceCode"), "serviceName": svc.get("serviceName"),
                                "reason": str(e), "fingerprint": service_fingerprint(svc)}
        except RuntimeError as e:
            if not re.match(r"HTTP 4\d\d", str(e)):
                raise  # no network / a file missing from an offline snapshot: stop, don't guess
            unsupported[sid] = {"serviceCode": svc.get("serviceCode"), "serviceName": svc.get("serviceName"),
                                "reason": f"a price file it needs is not available ({e})",
                                "fingerprint": service_fingerprint(svc)}
        except (KeyError, TypeError, AttributeError, IndexError, ValueError, ArithmeticError) as e:
            # An input shape the port didn't anticipate: fail closed for this service (never a
            # guessed number, never a crash of the whole estimate). Network/snapshot errors still raise.
            unsupported[sid] = {"serviceCode": svc.get("serviceCode"), "serviceName": svc.get("serviceName"),
                                "reason": f"engine error ({type(e).__name__}: {e}); please report",
                                "fingerprint": service_fingerprint(svc)}
    # Provenance: every file these numbers depend on. Same hashes -> same result, every run.
    inputs = {url: {"sha256": FETCHED.get(url), **({"published": (_PRICE_FILES[url].get("manifest") or {}).get(
        "hawkFilePublicationDate")} if url in _PRICE_FILES else {})} for url in sorted(used)}
    out = {"engine": ENGINE_VERSION, "priced": priced, "unsupported": unsupported, "inputs": inputs}
    if load_errors:
        out["loadErrors"] = load_errors
    return out


def all_services(node: dict):
    """(service id, entry) for root services and every nested group."""
    yield from (node.get("services") or {}).items()
    for g in (node.get("groups") or {}).values():
        yield from all_services(g)


def deviation(expected, got) -> float | None:
    """|calculator - your monthlyCost| / your monthlyCost (None when you set no expectation)."""
    if not isinstance(expected, (int, float)) or not expected:
        return None
    return abs((got or 0) - expected) / abs(expected)


def main() -> None:
    parser = argparse.ArgumentParser(description="Price an estimate with the calculator's own math, no browser")
    parser.add_argument("estimate_json")
    parser.add_argument("-o", "--output", help="Write the result here (input for calc_save.py --costs)")
    parser.add_argument("--tolerance", type=float, default=0.10,
                        help="flag services this far from your monthlyCost (default 0.10 = 10%%)")
    args = parser.parse_args()
    console_safe()
    estimate = read_json(args.estimate_json)
    result = price_estimate(estimate)
    names = dict(all_services(estimate))
    total, flagged = {"monthly": 0.0, "upfront": 0.0}, []
    print(f"{'Service':<40} {'Region':<14} {'Monthly':>12} {'Upfront':>11} {'Yours':>12}  Status")
    for sid, p in result["priced"].items():
        svc = names[sid]
        for k in total:
            total[k] += p.get(k) or 0
        mine = js_number((svc.get("serviceCost") or {}).get("monthly")) \
            if isinstance(svc.get("serviceCost"), dict) else math.nan
        mine = None if math.isnan(mine) else mine
        dev = deviation(mine, p.get("monthly"))
        mark = f"  <-- {dev:.0%} from yours" if dev is not None and dev > args.tolerance else ""
        if mark:
            flagged.append(svc.get("serviceName") or sid)
        print(f"{js_str(svc.get('serviceName') or svc.get('serviceCode'))[:40]:<40} {js_str(svc.get('region') or ''):<14} "
              f"{p.get('monthly') or 0:>12,.2f} {p.get('upfront') or 0:>11,.2f} {mine or 0:>12,.2f}  "
              f"{p['status'] or 'ok'}{mark}")
        for e in p.get("errors", []):
            print(f"    [ERROR] {e}")
    for sid, u in result["unsupported"].items():
        print(f"{(u['serviceName'] or u['serviceCode'])[:40]:<40} {names[sid].get('region', ''):<14} "
              f"{'-':>12} {'-':>11} {(names[sid].get('serviceCost') or {}).get('monthly', 0):>12,.2f}  "
              f"unsupported: {u['reason']}")
    print(f"{'Total (priced services)':<55} {total['monthly']:>12,.2f} {total['upfront']:>11,.2f}")
    if flagged:
        print(f"\n{len(flagged)} service(s) more than {args.tolerance:.0%} from your monthlyCost: check units, "
              "multipliers and counts in the spec before trusting either number.")
    if args.output:
        Path(args.output).write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"\nSaved: {args.output}")
    for e in result.get("loadErrors", []):
        print(f"\n[FATAL] the calculator would not load this estimate (the link would open empty): {e}")
    failed = bool(result.get("loadErrors")) or any(p["status"] in ("inError", "readOnly")
                                                   for p in result["priced"].values())
    sys.exit(1 if failed else 2 if result["unsupported"] else 0)


if __name__ == "__main__":
    main()
