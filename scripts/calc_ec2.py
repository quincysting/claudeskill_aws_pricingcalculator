"""
EC2 (ec2Enhancement) for calc_price.py: a port of the calculator's EC2 code.

- the instance price list: the calculator's own EC2 price query over the public ec2-calc
  files (On-Demand and Reserved rates per instance type), as its estimate loader builds it
- the per-instance Savings Plans rates (compute-instance-savings-plan-ec2-calc files)
- rehydrate of the EC2 inputs: instance search, workload, pricing strategy, metrics
- the workload shapes (constant, daily, weekly, monthly) and the strategy maths behind
  the cost displays (On-Demand, Savings Plans, Standard/Convertible Reserved, Spot)

Shared Instances and Dedicated Hosts (dedicatedhost-calc files, per-family Standard RIs).
Dedicated Instances are refused as unsupported: the calculator charges one per-region fee
across all of them and moves it between services in estimate order.

Port of calculator.aws bundle (2026-11): EC2 price query and ec2PriceFetcher, rehydrate
(ze: ec2InstanceSearch, workload, ec2AdvPricingStrategyV2, ec2AdvPricingMetrics),
workload utilization, savings plan helpers, generateAdvancePricingValues.
"""

import math
import re
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from calc_js import (
    _LIGHT_DECIMAL,
    CTX,
    CalcError,
    Unsupported,
    d_div,
    dec,
    dec_fixed,
    js_max,
    js_number,
    js_parse_float,
    js_str,
    to_fixed,
    truthy,
)
from calc_utils import curl_get, load_locations

EC2_INPUTS = {"ec2InstanceSearch", "workload", "ec2AdvPricingStrategyV2", "ec2AdvPricingMetrics"}
EC2_CALC = "https://calculator.aws/pricing/2.0/meteredUnitMaps/ec2/USD/current/ec2-calc/{region}"
SAVINGS_PLAN = ("https://b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/computesavingsplan/USD/current/"
                "compute-instance-savings-plan-ec2-calc/{type}/{region}/{os}/{sw}/{tenancy}/index.json")
CURRENCY = "USD"
HOURS_IN_MONTH, HOURS_IN_DAY, DAYS_IN_YEAR, MONTHS = 730, 24, 365, 12
HOURS_PER_WEEK, AVG_WEEKS_IN_MONTH = 168, 4.345238095238095
RESERVED, ON_DEMAND = "Reserved", "On-Demand"
DAYS = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")

# Saved selectedOS -> price file "Operating System" / "Pre Installed S/W"
OS_SELECTORS = {
    "linux": ("Linux", "NA"), "rhel": ("RHEL", "NA"), "rhel-web": ("RHEL", "SQL Web"),
    "rhel-std": ("RHEL", "SQL Std"), "rhel-enterprise": ("RHEL", "SQL Ent"),
    "rhel-ha": ("Red Hat Enterprise Linux with HA", "NA"),
    "rhel-ha-std": ("Red Hat Enterprise Linux with HA", "SQL Std"),
    "rhel-ha-enterprise": ("Red Hat Enterprise Linux with HA", "SQL Ent"), "suse": ("SUSE", "NA"),
    "linux-std": ("Linux", "SQL Std"), "linux-web": ("Linux", "SQL Web"), "linux-enterprise": ("Linux", "SQL Ent"),
    "windows": ("Windows", "NA"), "windows-std": ("Windows", "SQL Std"), "windows-web": ("Windows", "SQL Web"),
    "windows-enterprise": ("Windows", "SQL Ent"), "ubuntu-pro": ("Ubuntu Pro", "NA"),
}
TENANCY = {"shared": "Shared", "dedicated": "Dedicated", "host": "Host"}
TERM = {"1 Year": "1yr", "3 Year": "3yr", "1yr": "1 year", "3yr": "3 year"}  # rehydrate's own table
PAYMENT = {"Full": "AllUpfront", "All": "AllUpfront", "Partial": "PartialUpfront", "None": "NoUpfront",
           "NoUpfront": "No Upfront", "PartialUpfront": "Partial Upfront", "AllUpfront": "All Upfront"}
SP_PAYMENT = {"None": "No Upfront", "Partial": "Partial Upfront", "AllUpfront": "All Upfront",
              "All": "All Upfront", "Full": "All Upfront"}
MODEL = {"convertible": "Yes", "standard": "No"}
YEARS = {"1 Year": 1, "3 Year": 3, "1yr": 1, "3yr": 3}
SAVINGS_COST = {"cost-optimized": "monthlyCost", "instance-savings": "instanceSavingsCost",
                "compute-savings": "computeSavingsCost"}
PLANS = [f"{m}:{t}:{p}" for m in ("computeSavings", "convertible", "instanceSavings", "standard")
         for t in ("1yr", "3yr") for p in ("AllUpfront", "NoUpfront", "PartialUpfront")]

_FILES: dict = {}  # url -> parsed JSON (this run)
WS_RE = re.compile(r"\s")  # JS /\s/g
_LISTS: dict = {}  # price list key -> {instance type: instance price object}


# ---------------------------------------------------------------------------
# Small JS helpers
# ---------------------------------------------------------------------------
def raw_dec(x) -> Decimal:
    """new Decimal(x) of plain decimal.js-light (no safe wrapper): undefined/NaN/junk throw."""
    if isinstance(x, Decimal):
        return x
    if isinstance(x, bool) or x is None or isinstance(x, (dict, list)):
        raise CalcError(f"[DecimalError] Invalid argument: {js_str(x)}")
    if isinstance(x, (int, float)):
        if not math.isfinite(x):
            raise CalcError(f"[DecimalError] Invalid argument: {x}")
        return Decimal(repr(x)) if isinstance(x, float) else Decimal(x)
    s = str(x)
    if not _LIGHT_DECIMAL.fullmatch(s[1:] if s.startswith("-") else s):
        raise CalcError(f"[DecimalError] Invalid argument: {s}")
    return Decimal(s)


def js_parse_int(x) -> float:
    """parseInt(x, 10)."""
    m = re.match(r"\s*([+-]?\d+)", js_str(x) if not isinstance(x, str) else x)
    return float(int(m.group(1))) if m else math.nan


def num_fixed(x, dp: int) -> float:
    """+Number(x).toFixed(dp)."""
    return js_number(to_fixed(x, dp))


def or_(x: Any, default: Any) -> Any:
    """x || default."""
    return x if truthy(x) else default


def get(obj, key: Any) -> Any:
    """obj[key] that throws like JS when obj is undefined/null."""
    if obj is None:
        raise CalcError(f"Cannot read properties of undefined (reading '{key}')")
    return obj.get(key) if isinstance(obj, dict) else None


def region_name(code) -> str | None:
    return next((v["name"] for v in load_locations().values() if v.get("code") == code), None)


def fetch(url: str, used: set) -> dict:
    used.add(url)
    if url not in _FILES:
        _FILES[url] = curl_get(url)
    return _FILES[url]


def fetch_settled(url: str, used: set) -> dict | None:
    """Promise.allSettled: a price file the server doesn't have is skipped, as in the calculator.
    Anything else (no network, a file missing from an offline snapshot) still fails."""
    try:
        return fetch(url, used)
    except RuntimeError as e:
        if re.match(r"HTTP 4\d\d", str(e)):
            return None
        raise


def url_of(path: str) -> str:
    return quote(path, safe=":/()")  # what fetch() sends for "US East (N. Virginia)/..."


# ---------------------------------------------------------------------------
# Instance price list (the calculator's EC2 price query, On-Demand + Reserved)
# ---------------------------------------------------------------------------
def _camel(key: str) -> str:
    if not re.search(r"\s", key):
        return key.lower()
    parts = re.split(r"\s", re.sub(r"[/@:#]", "", key, count=1))
    return "".join(p.lower() if i == 0 else p[:1].upper() + p[1:].lower() for i, p in enumerate(parts))


def _rate_key(term, unit, payment, offering, lease) -> str:
    if term == "OnDemand":
        return "onDemand"
    if term == "Reserved":
        return f"{js_str(offering)}:{js_str(lease)}:{payment}:{js_str(unit).lower() if unit is not None else 'undefined'}"
    return ""


def _plan_rates(years: float, hrs, quantity, payment):
    """T(): a Reserved plan's rates from its hourly and upfront ("Quantity") prices."""
    if hrs is None:
        return None
    quantity = 0 if quantity is None else quantity
    monthly = HOURS_IN_MONTH * js_number(hrs)
    adjusted = js_number(quantity) / (MONTHS * years) + monthly
    return {"adjustedMonthlyRate": {CURRENCY: adjusted}, "effectiveHourlyRate": {CURRENCY: js_number(hrs)},
            "monthlyRate": {CURRENCY: monthly}, "upfrontRate": {CURRENCY: js_number(quantity)}}


def price_list(os_id: Any, region: Any, tenancy: Any, lease, purchase, reserved: bool, used: set) -> dict:
    """{instance type: {"attributes", "onDemandRate", "price"}} for one (OS, region, tenancy,
    term, payment), as the calculator's loader fetches it. Reserved files are read only when
    the strategy needs them (`reserved`); every other strategy reads only On-Demand rates."""
    key = (js_str(os_id), js_str(region), js_str(tenancy), lease, js_str(purchase), reserved)
    if key in _LISTS:
        for url in _LISTS[key][1]:
            used.add(url)
        return _LISTS[key][0]
    name = region_name(region)
    if name is None:
        raise CalcError(f"no pricing region for {region}")
    os_name, sw = OS_SELECTORS.get(os_id, ("Linux", "NA")) if isinstance(os_id, str) else ("Linux", "NA")
    ten = tenancy_label(tenancy)
    base = EC2_CALC.format(region=name)
    if ten == "Host":  # Dedicated Hosts: per-family On-Demand files of dedicatedhost-calc
        base = base.replace("ec2-calc", "dedicatedhost-calc")
    urls = [url_of(base + "/primary-selector-aggregations.json")]
    agg = fetch(urls[0], used)
    paths = []
    for a in agg.get("aggregations") or []:
        s = a.get("selectors") or {}
        if ten == "Host":
            if s.get("TermType") == "OnDemand":
                paths.append(f"{base}/OnDemand/{js_str(s.get('Instance Type'))}/{js_str(s.get('vCPU'))}/"
                             f"{js_str(s.get('Physical Cores'))}/index.json")
            continue
        if (s.get("Tenancy"), s.get("License Model"), s.get("Operating System"), s.get("Pre Installed S/W")) != \
                (ten, "No License required", os_name, sw):
            continue
        opt = "".join("" if s.get(k) == "" else f"/{js_str(s.get(k))}"
                      for k in ("LeaseContractLength", "PurchaseOption", "OfferingClass"))
        path = (f"{base}/{s.get('TermType')}/{ten}/{os_name}/{sw}/No License required{opt}/"
                f"{s.get('Current Generation')}/index.json")
        if "Reserved" in path:
            if not reserved or (lease and f"{lease}yr" not in path) or (purchase and purchase not in path):
                continue
        paths.append(path)
    items: dict = {}
    for path in paths:  # joinData: rates merged per instance type, attributes from its first file
        urls.append(url_of(path))
        data = fetch_settled(urls[-1], used)
        if data is None:
            continue
        for t in ((data.get("regions") or {}).get(name) or {}).values():
            term = t.get("TermType") or (data.get("manifest") or {}).get("source")
            if not isinstance(t.get("PurchaseOption"), str):
                raise CalcError(f"price entry without PurchaseOption in {path}")
            payment = re.sub(r"\s", "", t["PurchaseOption"], count=1)
            rate = {_rate_key(term, t.get("Unit"), payment, t.get("OfferingClass"), t.get("LeaseContractLength")):
                    js_number(t.get("price"))}
            itype = t.get("Instance Type")
            if itype in items:
                items[itype]["rate"].update(rate)
            else:
                items[itype] = {"rate": rate, **{_camel(k): v for k, v in t.items() if not re.fullmatch(
                    r"rateCode|price|TermType|OfferingClass|PurchaseOption|Unit|LeaseContractLength", k)}}
    if not items:
        raise CalcError(f"ec2PriceFetcher: data is empty ({os_name}/{sw}/{ten} in {name})")
    out = {}
    for itype, e in items.items():
        r = e["rate"]
        price = {}
        for plan in PLANS:
            years = js_parse_int(plan[plan.index("yr:") - 1])
            p = _plan_rates(years, r.get(f"{plan}:hrs"), r.get(f"{plan}:quantity"), plan.split(":")[2])
            if p:
                price[plan] = p
        attrs = {"aws:region": region, "aws:service": "ec2", "aws:ec2:tenancy": ten}
        for k in ("currentGeneration", "ecu", "instanceFamily", "instanceType", "memory", "networkPerformance",
                  "operatingSystem", "physicalProcessor", "preInstalledSw", "storage", "vcpu", "gpu",
                  "physicalCores"):
            attrs[f"aws:ec2:{k}"] = e.get(k)
        out[itype] = {"attributes": attrs, "onDemandRate": {CURRENCY: r.get("onDemand")}, "price": price}
    _LISTS[key] = (out, urls)
    return out


HOST_NO_RESERVED = ["mac1", "mac2", "mac2-m1ultra", "mac2-m2", "mac2-m2pro", "r3", "i2", "p4d"]


def host_reserved(itype: Any, name: str, used: set) -> dict:
    """Standard Reserved rates of one Dedicated Host family, as the price fetcher adds them for a
    saved host + Standard RI (dedicatedhost-calc/Reserved/{family}/{vCPU}/{cores}/index.json)."""
    if itype in HOST_NO_RESERVED:
        return {}
    base = EC2_CALC.format(region=name).replace("ec2-calc", "dedicatedhost-calc")
    agg = fetch(url_of(base + "/primary-selector-aggregations.json"), used)
    found = next((a for a in agg.get("aggregations") or []
                  if (a.get("selectors") or {}).get("Instance Type") == itype), None)
    if found is None:
        raise CalcError(f"Dedicated Host family {itype!r} not in the price data")
    sel = found["selectors"]
    data = fetch_settled(url_of(f"{base}/Reserved/{js_str(itype)}/{js_str(sel.get('vCPU'))}/"
                                f"{js_str(sel.get('Physical Cores'))}/index.json"), used)
    plans: dict = {}
    for e in (((data or {}).get("regions") or {}).get(name) or {}).values():
        years = js_parse_int(e.get("LeaseContractLength"))
        pay = re.sub(r"\s", "", js_str(e.get("PurchaseOption")))
        key = f"standard:{js_str(years)}yr:{pay}"
        hourly = js_parse_float(e.get("price"))
        monthly = js_parse_float(sp_monthly(hourly))
        hours = {"monthlyRate": monthly, "adjustedMonthlyRate": hourly / (MONTHS * years) + monthly,
                 "savingsPlanRate": monthly, "effectiveHourlyRate": hourly}
        if key in plans:
            if e.get("Unit") == "Hrs":
                plans[key].update(hours)
            else:
                plans[key]["upfrontRate"] = 0 if pay == "NoUpfront" else hourly
        else:
            plans[key] = {**(hours if e.get("Unit") == "Hrs" else {}),
                          "upfrontRate": 0 if pay == "NoUpfront" else hourly}
    return {k: {f: {CURRENCY: v} for f, v in p.items()} for k, p in plans.items()}


def savings_plan_rate(instance: Any, plan: str, used: set) -> Any:
    """He(): the instance's Savings Plans hourly rate for "<model>:<1yr|3yr>:<Payment>"."""
    a = instance.get("attributes") or {}
    model, term, payment = (plan.split(":") + [None, None])[:3]
    name = region_name(a.get("aws:region"))
    label = f"{'EC2InstanceSavingsPlans' if model == 'instanceSavings' else 'ComputeSavingsPlans'} " \
            f"{js_str(TERM.get(js_str(term)))} {js_str(PAYMENT.get(js_str(payment)))}"
    url = url_of(SAVINGS_PLAN.format(type=a.get("aws:ec2:instanceType"), region=name,
                                     os=a.get("aws:ec2:operatingSystem"), sw=a.get("aws:ec2:preInstalledSw"),
                                     tenancy=a.get("aws:ec2:tenancy")))
    try:
        data = fetch(url, used)
    except RuntimeError as e:
        if re.match(r"HTTP 4\d\d", str(e)):  # no such file: the calculator fails this service
            raise CalcError(f"Failed to retrieve price for EC2 savings plan ({url})") from None
        raise
    try:
        return data["regions"][name][label]["price"]
    except (KeyError, TypeError):
        raise CalcError(f"Failed to retrieve price for EC2 savings plan {label!r}") from None


# ---------------------------------------------------------------------------
# Savings plan helpers (upfront / effective hourly / monthly, 12 places)
# ---------------------------------------------------------------------------
def _upfront_share(payment) -> Decimal:
    return {"NoUpfront": Decimal(0), "No Upfront": Decimal(0), "PartialUpfront": Decimal("0.5"),
            "Partial Upfront": Decimal("0.5"), "AllUpfront": Decimal(1), "All Upfront": Decimal(1)}.get(payment,
                                                                                                    Decimal(0))


def _term_hours(years) -> Decimal:
    return CTX.multiply(CTX.multiply(dec(years), DAYS_IN_YEAR), HOURS_IN_DAY)


def sp_upfront(years, rate, payment) -> str:
    return to_fixed(float(CTX.multiply(_upfront_share(payment), CTX.multiply(dec(rate), _term_hours(years)))), 12)


def sp_effective_hourly(years, rate, upfront) -> str:
    hours = _term_hours(years)
    total = CTX.multiply(dec(rate), hours)
    return to_fixed(float(d_div(CTX.subtract(total, dec(upfront)), hours)), 12)


def sp_monthly(hourly) -> str:
    return to_fixed(float(CTX.multiply(dec(hourly), HOURS_IN_MONTH)), 12)


# ---------------------------------------------------------------------------
# Workloads
# ---------------------------------------------------------------------------
def _gt(a, b) -> bool:
    x, y = js_number(a), js_number(b)
    return x > y  # NaN compares false, as in JS


def _daily(w: Any, breakeven: Any) -> dict:
    data = w.get("data")
    if not isinstance(data, list):
        raise CalcError("daily workload: data is not a list")
    per: dict[str, dict[str, Any]] = {d: {"peak": 0, "baseline": 0, "totalHours": 0, "totalInstance": 0}
                                      for d in DAYS}
    top: float = 0
    for e in data:
        e = e or {}
        hours = num_fixed(js_number(e.get("hours")) + js_number(e.get("minutes")) / 60, 4)
        most = js_max(js_number(e.get("peak")), js_number(e.get("baseline")))
        if top < most:
            top = most
        for day, on in (e.get("days") or {}).items():
            if isinstance(on, dict) and truthy(on.get("value")) and day in per:
                per[day] = {"peak": e.get("peak"), "baseline": e.get("baseline"), "totalInstance": most,
                            "totalHours": hours}

    def hours_on(n, d):
        if n <= js_number(d["baseline"]):
            return HOURS_IN_DAY
        return d["totalHours"] if n <= js_number(d["totalInstance"]) else 0
    reserved = on_demand = 0
    reserved_hours = on_demand_hours = 0.0
    n = 0
    while n < top:
        week = 0
        for day in DAYS:
            week = week + js_number(hours_on(n + 1, per[day]))
        week = num_fixed(week, 4)
        month = min(num_fixed(week * AVG_WEEKS_IN_MONTH, 4), 730)
        if month > 0:
            if _gt(month, breakeven):
                reserved_hours += month
                reserved += 1
            else:
                on_demand_hours += month
                on_demand += 1
        n += 1
    return {"reservedCount": reserved, "ondemandCount": on_demand, "reservedHours": reserved_hours,
            "onDemandHours": on_demand_hours}


def _span(data: Any, cap: float) -> float:
    def v(k):
        return get(get(data, k), "value")
    u = js_number(v("days")) * HOURS_IN_DAY + js_number(v("hours")) + js_number(v("minutes")) / 60
    u = 0 if math.isnan(u) else u  # `|| 0`
    return min(u, cap)


def _sum_buckets(rows: list, accumulate_count: bool) -> dict:
    acc: dict[str, Any] = {"reservedHours": 0, "reservedCount": 0, "onDemandHours": 0, "ondemandCount": 0}
    for count, hours, kind in rows:
        h, c = ("reservedHours", "reservedCount") if kind == RESERVED else ("onDemandHours", "ondemandCount")
        acc[h] = acc[h] + hours
        acc[c] = (acc[c] + js_parse_int(count)) if accumulate_count else js_parse_int(count)
    return acc


def _monthly(w: Any, breakeven: Any) -> dict:
    data = get(w, "data")
    f = _span(data, 730)
    base, peak = get(get(data, "baseline"), "value"), get(get(data, "peak"), "value")
    extra = js_number(peak) - js_number(base)
    kind = RESERVED if _gt(f, breakeven) else ON_DEMAND
    return _sum_buckets([(or_(base, 0), js_number(base) * HOURS_IN_MONTH, RESERVED),
                         (extra, num_fixed(extra * f, 4), kind)], accumulate_count=False)


def _weekly(w: Any, breakeven: Any) -> dict:
    data = get(w, "data")
    f = _span(data, HOURS_PER_WEEK)
    base, peak = get(get(data, "baseline"), "value"), get(get(data, "peak"), "value")
    extra = js_number(peak) - js_number(base)
    normalized = f * AVG_WEEKS_IN_MONTH
    peak_kind = (RESERVED if _gt(normalized, breakeven) else ON_DEMAND) if normalized > 0 else ""
    base_kind = RESERVED if _gt(HOURS_IN_MONTH, breakeven) else ON_DEMAND
    return _sum_buckets([(or_(base, 0), js_number(base) * HOURS_IN_MONTH, base_kind),
                         (extra, num_fixed(extra * normalized, 4), peak_kind)], accumulate_count=True)


def _consistent(w: Any, breakeven: Any) -> dict:
    return {"reservedCount": w.get("data"), "ondemandCount": 0,
            "reservedHours": js_number(w.get("data")) * HOURS_IN_MONTH, "onDemandHours": 0}


SHAPES = {"daily": _daily, "monthly": _monthly, "weekly": _weekly, "consistent": _consistent}


def workload_utilization(w: Any, strategy: Any, breakeven: Any = 0) -> dict:
    """How many instances run reserved vs on demand, and for how many hours."""
    kind = get(w, "workloadType")
    if strategy in ("reserved", "standard", "convertible"):
        if kind == "consistent":
            count = js_number(w.get("data"))
        elif kind == "daily":
            count: float = 0
            for e in w.get("data") or []:
                r = js_number((e or {}).get("baseline")) + js_number((e or {}).get("peak"))
                count = r if r > count else count
        elif kind in ("monthly", "weekly"):
            d = get(w, "data")
            count = js_number(get(get(d, "peak"), "value")) + js_number(get(get(d, "baseline"), "value"))
        else:
            count = 0
        return {"reservedCount": count}
    if kind not in SHAPES:
        raise CalcError(f"workload type {kind!r}")
    return {**SHAPES[kind](w, breakeven), "breakeven": breakeven, "workloadType": kind}


def daily_days(w):
    """We(): a daily workload's day lists become {day: {"value": true}}."""
    if isinstance(w, dict) and w.get("workloadType") == "daily":
        data = []
        for e in w.get("data") or []:
            if not isinstance((e or {}).get("days"), list):
                raise CalcError("daily workload: days is not a list")
            data.append({**e, "days": {d: {"value": True} for d in e["days"]}})
        return {**w, "data": data}
    return w


def utilization_hours(value, unit):
    """Hours a part-time On-Demand instance runs per month."""
    hours = HOURS_IN_MONTH
    if truthy(value) and truthy(unit):
        v = js_number(value)
        hours = {"%Utilized/Month": v / 100 * HOURS_IN_MONTH, "Hours/Day": v / HOURS_IN_DAY * HOURS_IN_MONTH,
                 "Hours/Week": v / HOURS_PER_WEEK * HOURS_IN_MONTH}.get(unit, hours)
        if unit in ("Hours/Month", "Hourly"):
            hours = value
    return or_(hours, 0)


def breakeven_hours(upfront, on_demand_rate, effective_rate, term) -> str:
    years = YEARS.get(term)
    months = CTX.multiply(raw_dec(years), MONTHS)
    od_month = CTX.multiply(raw_dec(on_demand_rate), HOURS_IN_MONTH)
    eff_month = CTX.multiply(raw_dec(effective_rate), HOURS_IN_MONTH)
    total = CTX.add(d_div(raw_dec(upfront), months), eff_month)
    share = Decimal(0) if od_month == 0 else d_div(total, od_month)
    return dec_fixed(CTX.multiply(share, HOURS_IN_MONTH), 4)


def calculate_costs(upfront, monthly, on_demand_rate, workload, strategy, effective_rate, term) -> dict:
    be = breakeven_hours(upfront, on_demand_rate, effective_rate, term) if on_demand_rate is not None \
        else on_demand_rate
    util = workload_utilization(workload, strategy, be)
    count = js_number(or_(util.get("reservedCount"), 0))
    on_demand = js_number(on_demand_rate) * js_number(or_(util.get("onDemandHours"), 0))
    if strategy in ("reserved", "convertible", "standard"):
        count += js_number(or_(util.get("ondemandCount"), 0))
        on_demand = 0
    total = count * js_number(monthly) + on_demand
    return {"totalUpfrontCost": dec_fixed(dec(count * js_number(upfront)), 2),
            "totalMonthlyCost": dec_fixed(dec(total), 2), "singleUpfrontCost": js_number(upfront),
            "singleMonthlyCost": js_number(monthly), "workloadUtilization": util}


# ---------------------------------------------------------------------------
# Rehydrate of the EC2 inputs
# ---------------------------------------------------------------------------
def _saved_term(saved: dict):
    """(lease years, purchase option label) from the saved pricing strategy, as ze() reads them."""
    entry = saved.get("pricingStrategy")
    value = entry.get("value") if isinstance(entry, dict) else None
    value = value if truthy(value) else {}
    term = value.get("term") if isinstance(value, dict) else None
    pay = value.get("upfrontPayment") if isinstance(value, dict) else None
    years = None
    if isinstance(term, str):
        n = js_parse_int(term[:1])
        years = None if math.isnan(n) else int(n)
    labels: dict[Any, Any] = {"Full": "All Upfront", "All": "All Upfront", "Partial": "Partial Upfront",
                              "None": "No Upfront"}
    label = labels.get(pay, pay) if isinstance(pay, str) else pay
    return years, label


def tenancy_label(t: Any) -> str:
    """The loader's query tenancy: the saved value with its first letter upper-cased
    ("shared" -> "Shared"); anything but a string throws in the calculator."""
    if not isinstance(t, str):
        raise CalcError("Cannot read properties of undefined (reading 'charAt')")
    return t[:1].upper() + t[1:]


def saved_tenancy(cc: dict) -> Any:
    """The loader's tenancy: selectedTenancy, else tenancy, else "shared" (JS truthiness)."""
    sel, ten = cc.get("selectedTenancy"), cc.get("tenancy")
    if truthy(sel):
        return sel.get("value") if isinstance(sel, dict) else None
    if truthy(ten):
        return ten.get("value") if isinstance(ten, dict) else None
    return "shared"


def _tenancy(states: dict) -> Any:
    t = states.get("tenancy")
    v = t.get("value") if isinstance(t, dict) else None
    return v.get("selectedId") if isinstance(v, dict) and v.get("selectedId") else "shared"


def _instance_search(comp: dict, entry: dict, svc) -> tuple:
    states, saved = svc.states, svc.saved
    if states.get("selectedTenancy"):
        tenancy = get(states["selectedTenancy"], "value")
    elif states.get("tenancy"):
        tenancy = get(get(states["tenancy"], "value"), "selectedId")
    else:
        tenancy = "shared"
    if tenancy == "dedicated":
        raise Unsupported("EC2 Dedicated Instances (a per-region fee shared across services)")
    os_ref = ((comp.get("refers") or [{}])[0] or {}).get("variableId")
    os_id = get(states.get(os_ref), "initialState") if tenancy != "host" else "linux"
    years, purchase = _saved_term(saved)
    # The loader fetched the list under the *saved* OS and tenancy; another key finds nothing.
    loader_tenancy = saved_tenancy(saved)
    loader_os = get(saved.get("selectedOS"), "value") if loader_tenancy != "host" else "linux"
    if (loader_os, loader_tenancy) != (os_id, tenancy):
        raise CalcError("EC2 price list not loaded for this OS/tenancy (saved values differ from defaults)")
    strategy = get(saved.get("pricingStrategy") or {}, "value")
    reserved = isinstance(strategy, dict) and strategy.get("model") in ("standard", "convertible")
    prices = price_list(os_id, svc.svc.get("region"), tenancy, years, purchase, reserved, svc.prices.used)
    itype = entry.get("value")
    instance = prices.get(itype) if isinstance(itype, str) else None
    if instance is not None and tenancy == "host" and reserved and strategy.get("model") == "standard":
        instance = {**instance, "price": {**instance["price"],
                                          **host_reserved(itype, region_name(svc.svc.get("region")) or "", svc.prices.used)}}
    if instance is not None and instance["onDemandRate"][CURRENCY] is None:
        raise Unsupported(f"EC2 instance {itype} has no On-Demand rate in the price files")
    cols = {"instanceType": (instance or {}).get("attributes", {}).get("aws:ec2:instanceType")}
    return None, {"initialState": cols, "value": instance}


def _strategy(comp: dict, entry: dict, svc) -> tuple:
    states = svc.states
    tenancy = _tenancy(states)
    if tenancy == "dedicated":
        raise Unsupported("EC2 Dedicated Instances (a per-region fee shared across services)")
    a = entry.get("value")
    saved = states.get("pricingStrategy")
    option = (saved.get("value") or {}).get("selectedOption") if isinstance(saved, dict) and \
        isinstance(saved.get("value"), dict) else None
    instance = get(states.get("instanceType") or {}, "value")
    od_rate = get(get(instance, "onDemandRate"), CURRENCY)
    s: dict = {"radioValue": option}

    def workload():
        return get(get(states.get("workload"), "initialState"), "value")
    if option not in ("on-demand", "spot"):
        term, model, pay = get(a, "term"), get(a, "model"), get(a, "upfrontPayment")
        if not isinstance(term, str):
            raise CalcError("pricing strategy term is not a string")
        years = js_parse_int(term[:1])
        plan = f"{js_str(model)}:{js_str(TERM.get(term))}:{js_str(PAYMENT.get(pay))}"
        if model in ("instanceSavings", "computeSavings"):
            rate = savings_plan_rate(instance, plan, svc.prices.used)
            up = sp_upfront(years, rate, SP_PAYMENT.get(pay))
            hourly = sp_effective_hourly(years, rate, up)
            month = sp_monthly(hourly)
            g = {"effectiveHourlyRate": hourly, "upfrontRate": up, "monthlyRate": month}
        else:
            p = (get(instance, "price") or {}).get(plan)
            if not isinstance(p, dict):
                raise CalcError(f"no {plan} price for this instance")
            g = {k: v.get(CURRENCY) for k, v in p.items()}
        costs = calculate_costs(g.get("upfrontRate"), g.get("monthlyRate"), od_rate, daily_days(workload()),
                                option, g.get("effectiveHourlyRate"), term)
        costs.update(term=term, model=MODEL.get(model), payment=pay)
        s.update(selectedResOption=costs, onDemandRate=od_rate,
                 onDemandHours=costs["workloadUtilization"].get("onDemandHours"), spotDiscount=-1)
    else:
        w = workload()
        util = workload_utilization(daily_days(w), option)
        hours = js_number(or_(util.get("onDemandHours"), 0)) + js_number(or_(util.get("reservedHours"), 0))
        util.update(term="1 Year", workloadUtilization=w)
        s.update(selectedResOption=util, onDemandRate=od_rate)
        if option == "on-demand":
            used = utilization_hours(get(a, "utilizationValue"), get(a, "utilizationUnit")) \
                if get(w, "workloadType") == "consistent" else None
            s["onDemandHours"] = used if used is not None else hours
        elif isinstance(a, dict) and "spotDiscountPercentage" in a:
            s["spotDiscount"] = a["spotDiscountPercentage"]
            s["onDemandHours"] = hours
        else:  # Spot advisor lookup: the loader fills it only for the legacy EC2 calculator, so 0
            get(get(states.get("selectedOS"), "value"), "selectedLabel")
            get(states.get("instanceType"), "initialState")
            s["spotDiscount"] = 0
            s["onDemandHours"] = hours
    return s, {"initialState": s}


def check_workload(w) -> None:
    """The workload's config summary text, built during rehydrate, throws on these shapes."""
    kind = get(w, "workloadType")
    if not isinstance(kind, str):
        raise CalcError("workload: workloadType is not a string")
    data = w.get("data")
    if not math.isnan(js_number(data)):
        return
    for e in data if isinstance(data, list) else [data]:
        if e is None:
            raise CalcError("workload: empty row")
        if kind == "daily":
            if not isinstance(get(e, "days"), list):
                raise CalcError("workload: daily row without a days list")
        else:
            for k in ("baseline", "peak", "days", "hours", "minutes"):
                get(get(e, k), "value")


def ec2_input(st: str, comp: dict, entry: dict, svc) -> tuple:
    """(value, component state) for an EC2 input, as the calculator's rehydrate returns them.
    `svc` is calc_price's _Service (region, saved and rehydrated components, used URLs)."""
    if st == "workload":
        check_workload(entry.get("value"))
    if st in ("workload", "ec2AdvPricingMetrics"):
        return entry.get("value"), {"initialState": {**entry, "value": entry.get("value")}}
    if st == "ec2InstanceSearch":
        return _instance_search(comp, entry, svc)
    if st == "ec2AdvPricingStrategyV2":
        return _strategy(comp, entry, svc)
    raise Unsupported(f"input subType {st!r}")


# ---------------------------------------------------------------------------
# Maths: generateAdvancePricingValues and ec2Variable
# ---------------------------------------------------------------------------
ZERO6 = "0.000000"  # the Dedicated per-region fee, always 0 for shared tenancy


def _on_demand(out: dict, e: dict, tenancy) -> None:
    rate, hours, opt = e.get("onDemandRate"), e.get("onDemandHours"), e.get("selectedResOption")
    util, rc, oc = get(opt, "workloadUtilization"), get(opt, "reservedCount"), get(opt, "ondemandCount")
    run, total = hours, hours
    reserved = or_(rc, or_(js_parse_int(util.get("reservedCount") if isinstance(util, dict) else None), 0))
    on_demand = or_(oc, or_(js_parse_int(util.get("ondemandCount") if isinstance(util, dict) else None), 0))
    count = Decimal(1)
    if isinstance(util, dict) and util.get("workloadType") == "consistent":
        data = util.get("data")
        if data is not None and not isinstance(data, (dict, list)):
            count = dec(data)
        else:  # g + y: JS adds numbers, concatenates if either is a string
            count = dec(js_str(on_demand) + js_str(reserved) if isinstance(on_demand, str) or
                        isinstance(reserved, str) else js_number(on_demand) + js_number(reserved))
        if _gt(hours, HOURS_IN_MONTH) and float(count) > 1:
            run = math.ceil(js_number(hours) / float(count))
        elif js_number(hours) <= HOURS_IN_MONTH and float(count) > 1:
            total = js_number(hours) * float(count)
    out["perRegionFee"] = ZERO6
    out["totalOnDemandCost"] = dec_fixed(CTX.multiply(CTX.multiply(dec(rate), count), dec(run)), 6)
    out["onDemandCost"] = dec_fixed(CTX.add(dec(out["totalOnDemandCost"]), dec(ZERO6)), 6)
    out["totalInstanceHours"] = total
    out["onDemandHours"] = run


def _reserved(out: dict, e: dict, tenancy) -> None:
    opt = get(e, "selectedResOption")
    up, month, util = get(opt, "singleUpfrontCost"), get(opt, "singleMonthlyCost"), get(opt, "workloadUtilization")
    count = or_(js_parse_int(get(util, "reservedCount")), 0) + or_(js_parse_int(get(util, "ondemandCount")), 0)
    out["totalInstanceHours"] = dec_fixed(CTX.multiply(dec(count), HOURS_IN_MONTH), 0)
    hourly = dec_fixed(d_div(dec(month), Decimal(HOURS_IN_MONTH)), 6)
    monthly = dec_fixed(CTX.multiply(CTX.multiply(dec(count), HOURS_IN_MONTH), dec(hourly)), 6)
    out["upfrontCost"] = dec_fixed(CTX.multiply(dec(count), dec(up)), 6)
    out["perRegionFee"] = ZERO6
    out["monthlyCost"] = dec_fixed(CTX.add(dec(monthly), dec(ZERO6)), 6)


def _savings(out: dict, e: dict, option: str) -> None:
    rate, opt = e.get("onDemandRate"), get(e, "selectedResOption")
    term, up, month, util = get(opt, "term"), get(opt, "singleUpfrontCost"), get(opt, "singleMonthlyCost"), \
        get(opt, "workloadUtilization")
    count, od_hours = or_(get(util, "reservedCount"), 0), or_(get(util, "onDemandHours"), 0)
    per_hour = js_number(month) / HOURS_IN_MONTH
    years = YEARS.get(term)
    months = CTX.multiply(dec(years), MONTHS)
    d_div(dec(up), months)  # the breakeven text divides by the term: throws when it is unknown
    hours = _term_hours(years)
    d_div(CTX.subtract(CTX.multiply(dec(get(opt, "savingsPlanRate")), hours), dec(get(opt, "totalUpfrontCost"))),
          hours)  # same for the effective-hourly-rate text
    out["onDemandCost"] = dec_fixed(dec(js_number(rate) * js_number(od_hours)), 6)
    out["upfrontCost"] = dec_fixed(dec(js_number(count) * js_number(up)), 6)
    out[SAVINGS_COST[option]] = dec_fixed(dec(js_number(count) * HOURS_IN_MONTH * per_hour), 6)
    out["totalInstanceHours"] = dec_fixed(CTX.add(CTX.multiply(dec(count), HOURS_IN_MONTH), dec(od_hours)), 0)


def _spot(out: dict, e: dict, tenancy) -> None:
    rate, hours, discount = e.get("onDemandRate"), e.get("onDemandHours"), e.get("spotDiscount")
    discount = 0 if discount == "" else discount
    full = CTX.multiply(dec(rate), dec(hours))
    share = d_div(CTX.subtract(Decimal(100), dec(discount)), Decimal(100))
    out["unitOnDemandCost"] = dec_fixed(CTX.multiply(full, share), 6)
    out["totalInstanceHours"] = hours
    out["perRegionFee"] = ZERO6
    out["onDemandCost"] = dec_fixed(CTX.add(dec(ZERO6), dec(out["unitOnDemandCost"])), 6)


def advance_pricing(e, tenancy="") -> dict:
    """generateAdvancePricingValues: the cost displays' values for one pricing strategy."""
    if e is None:
        raise CalcError("Cannot destructure undefined pricing strategy")
    if tenancy == "dedicated":
        raise Unsupported("EC2 Dedicated Instances (per-region fee shared across services)")
    opt = e.get("selectedResOption") if isinstance(e, dict) else None
    option = e.get("radioValue") if isinstance(e, dict) else None
    has_opt = opt != ""
    out: dict[str, Any] = {"onDemandCost": 0, "upfrontCost": 0, "monthlyCost": 0, "totalInstanceHours": 0,
           "instanceSavingsCost": 0, "computeSavingsCost": 0}
    if option == "on-demand":
        _on_demand(out, e, tenancy)
    elif option in SAVINGS_COST and has_opt:
        _savings(out, e, option)
    elif option in ("reserved", "convertible", "standard") and has_opt:
        _reserved(out, e, tenancy)
    elif option == "spot":
        _spot(out, e, tenancy)
    return out


def ec2_math(op: Any, b: Any) -> Any:
    if op == "ec2AdvPricingStrategyMath":
        return advance_pricing(b[0], b[1]) if isinstance(b, list) else advance_pricing(b)
    if op == "ec2Variable":
        refer = b.get("refer")
        if refer is None:
            raise CalcError(f"Cannot read properties of undefined (reading '{b.get('path')}')")
        return refer.get(b.get("path")) if isinstance(refer, dict) else None
    raise Unsupported(f"maths operation {op!r}")


# ---------------------------------------------------------------------------
# The estimate loader: EC2 price lists are fetched once per estimate, before any service is
# priced. When that step throws, the calculator drops the whole estimate (the link opens as
# an empty "My Estimate"), so these problems are fatal for the estimate, not one service.
# ---------------------------------------------------------------------------
def _loader_services(estimate: dict) -> list:
    """Services in the loader's order: root services, then each group's, depth first."""
    out: dict = {}

    def walk(services: Any, groups: Any) -> None:
        for sid, s in (services or {}).items():
            out[sid] = s
        for g in (groups or {}).values():
            walk((g or {}).get("services"), (g or {}).get("groups"))
    walk(estimate.get("services"), estimate.get("groups"))
    return [s for s in out.values()
            if isinstance(s, dict) and js_str(s.get("serviceCode")).lower() in ("ec2next", "ec2enhancement")]


def loader_check(estimate: dict, used: set) -> list:
    """Reasons the calculator would fail to load this estimate at all (empty list: it loads)."""
    keys: dict = {}
    for s in _loader_services(estimate):
        cc = s.get("calculationComponents") or {}
        name = s.get("serviceName") or s.get("serviceCode")
        tenancy = saved_tenancy(cc)
        os_entry = cc.get("selectedOS")
        if tenancy != "host" and os_entry is None:
            return [f"{name}: no selectedOS (the calculator's EC2 price loader throws)"]
        os_id = (os_entry.get("value") if isinstance(os_entry, dict) else None) if tenancy != "host" else "linux"
        years, purchase = _saved_term(cc)
        if years and truthy(purchase) and not isinstance(purchase, str):
            return [f"{name}: upfrontPayment is not text (the calculator's EC2 price loader throws)"]
        if not isinstance(tenancy, str):
            return [f"{name}: tenancy has no value (the calculator's EC2 price loader throws)"]
        strategy = (cc.get("pricingStrategy") or {}).get("value") if isinstance(cc.get("pricingStrategy"), dict) else None
        model = strategy.get("model") if isinstance(strategy, dict) else None
        standard_host = tenancy == "host" and model == "standard"
        if standard_host and not isinstance(cc.get("instanceType"), dict):
            return [f"{name}: Dedicated Host Standard RI without instanceType (the price loader throws)"]
        family = cc["instanceType"].get("value") if standard_host else None
        compact = WS_RE.sub("", purchase) if isinstance(purchase, str) else purchase
        term = f"-{years}yr-{compact}" if years and isinstance(purchase, str) and purchase else ""
        key = f"ec2-{js_str(os_id)}-{js_str(s.get('region'))}-{js_str(tenancy)}-{CURRENCY}" + term
        if key in keys:
            if standard_host:
                keys[key]["instances"].append(family)
        else:
            keys[key] = {"os": os_id, "tenancy": tenancy, "region": s.get("region"), "lease": years,
                         "purchase": purchase, "selected": family, "instances": [family], "name": name}
    for k in keys.values():
        try:
            prices = price_list(k["os"], k["region"], k["tenancy"], k["lease"], k["purchase"], False, used)
        except CalcError as e:
            return [f"{k['name']}: {e} (the calculator's EC2 price loader throws)"]
        except RuntimeError as e:
            if not re.match(r"HTTP 4\d\d", str(e)):
                raise
            return [f"{k['name']}: no EC2 price data for {k['region']} ({e})"]
        if tenancy_label(k["tenancy"]) != "Host":
            continue
        targets = k["instances"] if len(k["instances"]) > 1 else ([k["selected"]] if k["selected"] else [])
        name = region_name(k["region"])
        for fam in targets:
            look = fam or k["selected"]
            if look not in HOST_NO_RESERVED:
                if fam is None and look is None:
                    return [f"{k['name']}: a Dedicated Host Standard RI shares its price list ({k['region']}, "
                            f"{k['lease']}yr {k['purchase']}) with an earlier non-Standard Dedicated Host service; "
                            "the calculator then fails to load the whole estimate. Put the Standard RI service "
                            "first, or use another term/payment"]
                try:
                    host_reserved(look, name or "", used)
                except CalcError as e:
                    return [f"{k['name']}: {e} (the calculator's EC2 price loader throws)"]
            if fam not in prices:
                return [f"{k['name']}: Dedicated Host family {fam!r} has no On-Demand price list entry "
                        "(the calculator's EC2 price loader throws)"]
    return []
