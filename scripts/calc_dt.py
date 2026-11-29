"""
Data transfer (dataTransferV2 inputs) for calc_price.py: a port of the calculator's data
transfer pricing. The regional datatransfer-calc entries become tiered price tables
(inbound by destination and source, outbound by source and destination, intra-region),
each saved entry picks its table (the pair's own price, else the region's most common
price), and the cost is the sum of tier quantity x price (intra-region counts twice).

Port of calculator.aws bundle (2026-11): data transfer price processor (convertPLC2prices,
processRegularPrices, most-common/uncommon split), entry tier selection, entry cost, and
the rehydrate of dataTransferV2 (Number(total.toFixed(6))).
"""

from decimal import Decimal
from typing import Any

from calc_js import CTX, CalcError, dec, dec_fixed, js_number, js_str
from calc_utils import load_locations

INBOUND, OUTBOUND, INTRA = "INBOUND", "OUTBOUND", "INTRA_REGION"
GB_IN_TB = 1024
TB_MONTH = "tb_month"
INBOUND_TYPES = {"InterRegion Inbound", "AWS Inbound", "External Inbound", "External Carrier Inbound"}
OUTBOUND_TYPES = {"InterRegion Outbound", "AWS Outbound", "External Outbound", "External Carrier Outbound"}
# Region codes the bundle knows that the published region list lacks (it appends them).
BUNDLE_ONLY_REGIONS = {"External": "Internet", "External-5G-Carrier": "Carrier", "cloudfront": "Amazon CloudFront",
                       "cn-north-1": "China (Beijing)", "cn-northwest-1": "China (Ningxia)",
                       "other": "All other regions", "all": "All regions", "us-isob-east-1": "US ISOB East (Ohio)",
                       "us-iso-east-1": "US ISO East", "us-iso-west-1": "US ISO WEST"}

_TABLES: dict = {}  # (mapping name, region) -> processed price tables


def region_table() -> dict:
    """The calculator's region code -> name map: the published list, then the bundle's extras."""
    table = {v["code"]: v["name"] for v in load_locations().values() if "code" in v}
    for code, name in BUNDLE_ONLY_REGIONS.items():
        table.setdefault(code, name)
    return table


def _entries(region: str, prices: dict) -> list:
    """convertPLC2prices: "DataTransfer <type> ..." keys -> entries with from/to region codes."""
    codes = list(region_table().items())
    out = []
    for key, p in prices.items():
        head, *words = key.split(" ")
        if head.lower() != "datatransfer" or key.endswith("GB0240"):
            continue
        kind = "External Carrier" if "Carrier" in words else (words[0] if words else None)
        direction = None
        if kind == "IntraRegion":
            transfer = kind
        else:
            direction = "Inbound" if "Inbound" in words else "Outbound"
            transfer = f"{js_str(kind)} {direction}"

        def code_of(field):
            if "Carrier" in js_str(kind):
                return "External-5G-Carrier"
            if "External" in js_str(kind):
                return kind
            if field == "From Location":
                return None
            return next((c for c, n in codes if p.get(field) == n), None)
        if direction == "Inbound":
            to, frm = region, code_of("From Location")
        elif direction == "Outbound":
            to, frm = code_of("To Location"), region
        else:
            to = frm = region
        if to and frm:
            out.append({"to": to, "from": frm, "start": p.get("StartingRange") or 0,
                        "end": p.get("EndingRange") or "Inf", "type": transfer, "price": p.get("price")})
    return out


def _unique_key(tiers: list) -> str:
    return ";".join(f"Start:{js_str(t['startRange'])},End:{js_str(t['endRange'])},Price:{js_str(t['price'])}"
                    for t in tiers)


def _post(table: dict) -> dict:
    for entry in table.values():
        entry["tiers"].sort(key=lambda t: t["startRange"])
        entry["uniqueKey"] = _unique_key(entry["tiers"])
    return table


def _most_common(by_left: dict) -> dict:
    """The tier table most destinations (sources) of each region share; ties: the last one seen."""
    out = {}
    for left, inner in by_left.items():
        groups: dict = {}
        for entry in inner.values():
            g = groups.setdefault(entry["uniqueKey"], {"count": 0, "entry": entry})
            g["count"] += 1
        ranked = sorted(groups.values(), key=lambda g: g["count"])  # stable, like Array.sort
        out[left] = ranked[-1]["entry"] if ranked else None
    return out


def _uncommon(by_left: dict, common: dict) -> dict:
    out = {}
    for left, inner in by_left.items():
        keep = {k: e for k, e in inner.items() if e["uniqueKey"] != (common.get(left) or {}).get("uniqueKey")}
        if keep:
            out[left] = keep
    return out


def price_tables(name: Any, region: Any, prices: dict) -> dict:
    """processRegularPrices for one region's data transfer entries."""
    key = (name, region)
    if key in _TABLES:
        return _TABLES[key]
    inbound: dict = {}
    outbound: dict = {}
    intra: dict = {}
    for e in _entries(region, prices):
        is_in, is_out = e["type"] in INBOUND_TYPES, e["type"] in OUTBOUND_TYPES
        is_intra = e["type"] == "IntraRegion" and e["from"] == e["to"]
        if not (is_in or is_out or is_intra):
            continue
        tier = {"startRange": float(dec(e["start"])),
                "endRange": None if e["end"] == "Inf" else float(dec(e["end"])),
                "price": float(dec(e["price"]))}
        if is_in or is_out:
            table, a, b = (inbound, e["to"], e["from"]) if is_in else (outbound, e["from"], e["to"])
            entry = table.setdefault(a, {}).setdefault(b, {"tiers": []})
        else:
            entry = intra.setdefault(e["from"], {"tiers": []})
        entry["tiers"].append(tier)
    for t in (inbound, outbound):
        for inner in t.values():
            _post(inner)
    _post(intra)
    common_in, common_out = _most_common(inbound), _most_common(outbound)
    _TABLES[key] = {"inboundUncommon": _uncommon(inbound, common_in), "outboundUncommon": _uncommon(outbound, common_out),
                    "inboundCommon": common_in, "outboundCommon": common_out, "intra": intra}
    return _TABLES[key]


def _tiers_for(tiers: list | None, quantity: Decimal) -> list | None:
    """The tiers a quantity (GB) reaches, each clipped to it."""
    if not tiers:
        return None
    t = float(quantity)
    out = []
    for tier in tiers:
        if tier["startRange"] <= t:
            end = t if not tier["endRange"] or tier["endRange"] > t else tier["endRange"]
            out.append({**tier, "endRange": end, "delta": end - tier["startRange"]})
    out.sort(key=lambda x: x["startRange"])
    return out or None


def entry_tiers(entry: dict, region: Any, tables: dict) -> list | None:
    kind = entry.get("entryType")
    key = entry.get("fromRegion") if kind == INBOUND else entry.get("toRegion") if kind == OUTBOUND else ""
    value = entry.get("value")
    qty = Decimal(0) if js_number(value) != js_number(value) else dec(value)  # isNaN(value) ? 0 : value
    if entry.get("unit") == TB_MONTH:
        qty = CTX.multiply(qty, GB_IN_TB)
    if not region:
        return None
    if kind == INTRA:
        e = tables["intra"].get(region)
        return _tiers_for(e["tiers"], qty) if e else None
    pairs = (tables["inboundUncommon"] if kind == INBOUND else tables["outboundUncommon"]).get(region)
    if pairs and isinstance(key, str) and pairs.get(key):
        return _tiers_for(pairs[key]["tiers"], qty)
    common = (tables["inboundCommon"] if kind == INBOUND else tables["outboundCommon"]).get(region)
    return _tiers_for(common["tiers"], qty) if common else None


def entry_cost(entry: dict, tiers: list | None) -> Decimal:
    """Tier quantity x price; intra-region transfer is billed in both directions."""
    kind, unit = entry.get("entryType"), entry.get("unit")
    key = entry.get("fromRegion") if kind == INBOUND else entry.get("toRegion") if kind == OUTBOUND else ""
    total = Decimal(0)
    if not (tiers and unit and (kind == INTRA or key)):
        return total
    if not kind:
        return total
    for t in tiers:
        part = CTX.multiply(dec(t["price"]), dec(t["delta"]))
        total = CTX.add(total, CTX.multiply(part, 2) if kind == INTRA else part)
    return total


def transfer_value(entries: Any, region: Any, name: Any, prices: dict | None) -> float:
    """The dataTransferV2 input's value: Number(sum of entry costs .toFixed(6))."""
    if prices is None:
        raise CalcError(f"Failed to retrieve DataTransfer PLC2 data during rehydration. Region: {region}")
    tables = price_tables(name, region, prices)
    if not isinstance(entries, list):
        raise CalcError("dataTransferV2 value is not a list")
    total = Decimal(0)
    for e in entries:
        if not isinstance(e, dict):
            raise CalcError("dataTransferV2 entry is not an object")
        total = CTX.add(total, dec(float(entry_cost(e, entry_tiers(e, region, tables)))))
    return float(dec_fixed(total, 6))
