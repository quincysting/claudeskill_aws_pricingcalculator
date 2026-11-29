"""
Offline tests for calc_price.py: the JavaScript number semantics it must copy, the unit
conversions, displayIf, cost rollup and a synthetic service end to end (no network).

Run:  python tests/test_price.py     (or: pytest tests/)
"""

import math
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import calc_price as cp  # noqa: E402


# --- JavaScript value semantics -------------------------------------------------------
def test_to_fixed_matches_number_to_fixed():
    assert cp.to_fixed(1.005, 2) == "1.00"     # binary value is 1.00499..., JS gives 1.00
    assert cp.to_fixed(0.125, 2) == "0.13"     # exact tie: JS rounds away from zero (Python's round: 0.12)
    assert cp.to_fixed(2.5, 0) == "3" and cp.to_fixed(-2.5, 0) == "-3"
    assert cp.to_fixed("12", 2) == "12.00" and cp.to_fixed(None, 2) == "NaN"


def test_js_number_and_parse_float():
    assert cp.js_number("") == 0 and cp.js_number(" 5 ") == 5 and cp.js_number(True) == 1
    assert math.isnan(cp.js_number("5abc")) and math.isnan(cp.js_number(None)) and math.isnan(cp.js_number({}))
    assert cp.js_parse_float("5abc") == 5 and math.isnan(cp.js_parse_float("")) and cp.js_parse_float(2.5) == 2.5


def test_safe_decimal():
    """The bundle's Decimal: falsy, NaN, booleans and infinities are 0."""
    for v in ("", None, 0, False, True, math.nan, math.inf, "abc"):
        assert cp.dec(v) == 0, v
    assert cp.dec(0.1) == Decimal("0.1") and cp.dec("0.4000000000") == Decimal("0.4")


def test_math_commands():
    assert cp.execute("multiplication", ["0.1", "0.2"], {}) == 0.02          # decimal, not 0.020000000000000004
    assert cp.execute("multiplication", ["5"], {}) == 0                      # one operand: 0
    assert cp.execute("division", ["10", "0", "2"], {}) == 0                 # divide by 0: 0, and stays 0
    assert cp.execute("subtraction", ["1", "5"], {"minValue": 0}) == 0       # floored at minValue
    assert cp.execute("addition", ["1"], {}) == "1"                          # one operand comes back as-is
    assert math.isnan(cp.execute("Maximum", ["3", None], {}))                # Math.max with undefined
    assert cp.execute("rounding", {"value": "2.1", "data": {"method": "roundUp", "factor": "1"}}, {}) == 3
    assert cp.execute("rounding", {"value": "2.5", "data": {"method": "standard", "factor": "1"}}, {}) == 3


def test_min_max_propagate_nan():
    """Python's min/max ignore NaN; Math.min/max don't. A hidden tiered input must cost 0."""
    assert math.isnan(cp.js_min(32000, math.nan)) and math.isnan(cp.js_max(math.nan, 0))
    tiers = [{"startOfTier": 0, "endOfTier": 100, "price": "1"}, {"startOfTier": 101, "endOfTier": -1, "price": "0.5"}]
    assert cp.tier_cost(tiers, None) == 0
    assert cp.tier_cost(tiers, 150) == 125  # 100 x 1 + 50 x 0.5 (tier 2 starts at the previous end, 100)
    assert cp.tier_cost(tiers, "40") == 40


# --- unit conversions -------------------------------------------------------------------
def test_frequency():
    comp = {"options": [{"id": "perHour"}, {"id": "perMonth"}, {"id": "millionPerMonth"}],
            "outputFrequency": {"id": "perMonth"}}
    assert cp.frequency("1", comp, "perHour") == "730.00"
    assert cp.frequency("5", comp, "millionPerMonth") == "5000000.00"
    assert cp.frequency("7", comp, "perMonth") == "7.00"


def test_duration_rounds_up():
    comp = {"dropDownDuration": [{"value": "hr"}, {"value": "day"}], "outputDurationUnit": "day"}
    assert cp.duration("730", comp, "hr") == Decimal("30.42")   # 30.4166... rounded up
    assert cp.duration("5", comp, "day") == "5"                  # same unit: value as saved
    assert cp.duration("5", comp, "week") == "5"                 # unknown unit: no conversion


def test_file_size_and_utilization():
    comp = {"dropDownSize": [{"id": "gb"}, {"id": "tb"}], "outputSize": "gb"}
    assert cp.file_size("1", comp, "tb|NA") == 1024.0
    assert cp.file_size("1", comp, "pb|NA") is None              # not an option: value lost
    assert cp.utilization("12", {}, "hoursPerDay") == 365.0


# --- displayIf, rollup, status, price files ----------------------------------------------
def test_display_if_missing_value_is_false():
    """A missing input is not 0 to displayIf: `== 0` on it is false."""
    no_pricing = lambda name: None  # noqa: E731
    cond = {"==": [{"type": "component", "id": "x"}, 0]}
    assert cp.display_if(cond, {}, no_pricing) is False
    assert cp.display_if(cond, {"x": None}, no_pricing) is False
    assert cp.display_if(cond, {"x": {"value": "0"}}, no_pricing) is True
    sel = {"==": [{"type": "component", "id": "kind"}, "ssd"]}
    assert cp.display_if(sel, {"kind": {"value": {"selectedId": "ssd"}}}, no_pricing) is True
    assert cp.display_if({"not": sel}, {}, no_pricing) is True
    assert cp.display_if({">": [{"type": "component", "id": "n"}, 5]}, {"n": {"value": "6"}}, no_pricing) is True


def test_rollup_and_status():
    assert cp.rollup([{"costType": "Monthly", "value": 0.1}, {"costType": "Monthly", "value": 0.2},
                      {"costType": "Upfront", "value": 5}]) == {"monthly": 0.3, "upfront": 5.0}
    assert cp.rollup([]) == {}
    assert cp.cost_status({"monthly": 5, "upfront": 0}, {"monthly": 5}) == "priceUpdated"  # extra key differs
    assert cp.cost_status({"monthly": 5.001}, {"monthly": 5}) is None                         # same to the cent
    assert cp.cost_status({}, {"monthly": 5}) is None


def test_split_regions_merges_global_prices():
    regional, nonregional = cp.split_regions({"Any": {"fee": {"price": "3000"}, "x": {"price": "1"}},
                                              "US East (N. Virginia)": {"x": {"price": "2"}}})
    assert regional["US East (N. Virginia)"] == {"x": {"price": "2"}, "fee": {"price": "3000"}}
    assert "Any" not in regional and nonregional == {"Any": {"fee": {"price": "3000"}, "x": {"price": "1"}}}


# --- a synthetic service end to end -------------------------------------------------------
DEFN = {
    "serviceName": "Fake", "mappingDefinitions": [{"mappingDefinitionName": "m", "mappingDefinitionURL": "fake.json"}],
    "templates": [{"id": "t", "cards": [{
        "inputSection": {"components": [
            {"type": "input", "subType": "dropdown", "id": "kind", "defaultDropDownItem": "ssd",
             "options": [{"id": "ssd"}, {"id": "hdd"}], "validations": {"required": True}},
            {"type": "input", "subType": "numericInput", "id": "count", "validations": {"required": True},
             "defaultValue": 2},
            {"type": "input", "subType": "numericInput", "id": "iops",
             "displayIf": {"==": [{"type": "component", "id": "kind"}, "hdd"]}},
            {"type": "pricing", "subType": "singlePricePoint", "id": "p", "mappingDefinitionName": "m",
             "meteredUnit": {"allRegions": "Unit"}},
            {"type": "pricing", "subType": "singlePricePoint", "id": "pi", "mappingDefinitionName": "m",
             "meteredUnit": {"allRegions": "Iops"}},
        ]},
        "mathsSection": [{"components": [
            {"type": "maths", "subType": "basicMaths", "id": "cost", "operation": "multiplication",
             "decimalPlaces": 2, "operands": [{"variableId": "count", "required": True},
                                              {"variableId": "p", "required": True}]},
            {"type": "maths", "subType": "basicMaths", "id": "icost", "operation": "multiplication",
             "operands": [{"variableId": "iops", "required": True}, {"variableId": "pi", "required": True}]},
            {"type": "display", "subType": "priceDisplay", "costType": "Monthly", "subTotalRefer": "cost"},
            {"type": "display", "subType": "priceDisplay", "costType": "Monthly", "subTotalRefer": "icost"},
        ]}],
    }]}],
}
PRICES = {"regions": {"US East (N. Virginia)": {"Unit": {"price": "1.2500000000"}, "Iops": {"price": "0.5"}}}}


def _with_fakes(fn):
    saved = cp.load_service, cp.load_price_file, cp.region_locations
    cp.load_service = lambda code: DEFN
    cp.load_price_file = lambda url: PRICES
    cp.region_locations = lambda: {"us-east-1": "US East (N. Virginia)"}
    cp._SPLIT.clear()
    try:
        return fn()
    finally:
        cp.load_service, cp.load_price_file, cp.region_locations = saved
        cp._SPLIT.clear()


def test_service_end_to_end():
    def run():
        svc = {"serviceCode": "fake", "region": "us-east-1", "estimateFor": "t",
               "serviceCost": {"monthly": 3.75},
               "calculationComponents": {"kind": {"value": "ssd"}, "count": {"value": "3"}, "iops": {"value": "100"}}}
        p = cp.price_service(svc)
        assert p["serviceCost"] == {"monthly": 3.75} and p["status"] is None  # iops hidden for ssd: not priced
        svc["calculationComponents"]["kind"] = {"value": "hdd"}
        assert cp.price_service(svc)["serviceCost"] == {"monthly": 53.75}     # + 100 x 0.5
        del svc["calculationComponents"]["count"]                            # required: default 2 is used
        assert cp.price_service(svc)["serviceCost"] == {"monthly": 52.5}
        assert cp.price_service(svc)["status"] == "priceUpdated"
    _with_fakes(run)


def test_unsupported_is_reported_not_guessed():
    defn = {"templates": [{"id": "t", "cards": [{"inputSection": {"components": [
        {"type": "input", "subType": "pricingStrategy", "id": "table"}]}}]}], "mappingDefinitions": []}

    def run():
        cp.load_service = lambda code: defn
        try:
            cp.price_service({"serviceCode": "x", "region": "us-east-1", "estimateFor": "t",
                              "calculationComponents": {"table": {"value": [{}]}}})
        except cp.Unsupported as e:
            assert "pricingStrategy" in str(e)
        else:
            raise AssertionError("expected Unsupported")
    _with_fakes(run)


# --- regressions from review (each checked against the bundle) ---------------------------
def _raises(exc, fn, *args):
    try:
        fn(*args)
    except exc:
        return True
    raise AssertionError(f"{fn.__name__}{args} did not raise {exc.__name__}")


def test_decimal_light_division_and_power():
    """The bundled library is decimal.js-light: 0/x is 0, x/0 throws, x^0 is 1."""
    assert cp.execute("division", ["0", None], {}) == 0                     # 0 / 0: zero dividend wins
    _raises(cp.CalcError, cp.execute, "division", ["5", None], {})          # 5 / 0: "Division by zero"
    _raises(cp.CalcError, cp.execute, "division", ["5", "abc"], {})
    assert cp.execute("exponent", ["0", "0"], {}) == 1 and cp.execute("exponent", ["2", "10"], {}) == 1024
    _raises(cp.CalcError, cp.execute, "exponent", ["0", "-1"], {})


def test_decimal_light_rejects_loose_strings():
    for s in (" 5", "+5", "0x10", "5 "):
        _raises(cp.CalcError, cp.dec, s)
    assert cp.dec("-5") == -5 and cp.dec("5.") == 5 and cp.dec(".5") == Decimal("0.5") and cp.dec("1e3") == 1000


def test_rounding_to_decimal_without_places_keeps_the_value():
    data = {"method": "roundUp", "toDecimal": True}
    assert cp.execute("rounding", {"value": "1.234", "data": data}, {}) == 1.234
    assert cp.execute("rounding", {"value": "1.234", "data": {**data, "decimalPlaces": 1}}, {}) == 1.3


def test_open_ended_tier_is_the_number_minus_one():
    assert cp.tier_cost([{"startOfTier": 0, "endOfTier": "-1", "price": "1"}], 10) == 0   # "-1" !== -1
    assert cp.tier_cost([{"startOfTier": 0, "endOfTier": -1, "price": "1"}], 10) == 10


def test_replace_uses_js_replacement_patterns():
    assert cp.js_replace_all("x", "x", "$&-y") == "x-y"
    assert cp.js_replace_all("a.b.c", ".", "$$") == "a$b$c"
    assert cp.js_replace_all("aXbXc", "X", "[$`]") == "a[a]b[aXb]c"
    assert cp.js_replace_all("ab", "", "-") == "-a-b-" and cp.js_replace_all("ab", "z", "$1") == "ab"


def test_frequency_unit_must_be_an_option_even_when_it_is_the_output():
    comp = {"options": [{"id": "perHour"}], "outputFrequency": {"id": "perMonth"}}
    _raises(cp.CalcError, cp.frequency, "10", comp, "perMonth")


def test_tiered_pricing_without_tiers_is_an_error():
    prices = cp.Prices({"mappingDefinitions": []})
    _raises(cp.CalcError, cp.price_component, {"subType": "tieredPricing", "tiers": {}}, prices, "X", {})


def test_unported_features_are_refused():
    for card in ({"cardType": "machineSpecification"},
                 {"inputSection": {"components": [{"id": "a", "subType": "dropdown", "deriveFrom": {"refer": "b"}}]}},
                 {"inputSection": {"components": [{"id": "r", "subType": "regionSelector", "displayIf": {}}]}},
                 {"mathsSection": [{"components": [{"id": "d", "subType": "templateDynamicCards"}]}]}):
        _raises(cp.Unsupported, cp.check_ported, [card])
    cp.check_ported([{"inputSection": {"components": [{"id": "n", "subType": "numericInput"}]}}])


def test_region_lookup_follows_the_recompute_price_map():
    files = {"regional": {"regions": {"Any": {"fee": {"price": "1"}}, "US East (N. Virginia)": {"x": {"price": "2"}}}},
             "global": {"regions": {"Any": {"fee": {"price": "3"}}}}}
    saved = cp.load_price_file
    cp.load_price_file = lambda url: files[url.rsplit("/", 1)[1]]
    cp._SPLIT.clear()
    try:
        defn = {"mappingDefinitions": [{"mappingDefinitionName": n, "mappingDefinitionURL": n} for n in files]}
        p = cp.Prices({**defn, "disableRegionSupport": True})
        assert p.region("regional", "US East (N. Virginia)") == {"x": {"price": "2"}, "fee": {"price": "1"}}
        assert p.region("regional", "EU (Ireland)") is None           # regional entries exist: no global fallback
        assert p.region("global", "EU (Ireland)") == {"fee": {"price": "3"}}
        assert cp.Prices(defn).region("global", "EU (Ireland)") is None  # only with disableRegionSupport
    finally:
        cp.load_price_file = saved
        cp._SPLIT.clear()


def test_display_automation_filters_templates():
    units = {"present": {"price": "1"}}
    prices = cp.Prices({"mappingDefinitions": []})
    prices.automation_units = lambda location: units
    card = {"inputSection": {"components": []}}
    defn = {"displayAutomation": True, "templates": [
        {"id": "kept", "cards": [card]},
        {"id": "excluded", "excludeRegion": ["us-east-1"], "cards": [card]},
        {"id": "no-price", "displayIf": {"exists": {"type": "meteredUnit", "meteredUnit": "missing"}}, "cards": [card]},
        {"id": "emptied", "cards": [{"inputSection": {"components": [
            {"type": "pricing", "subType": "singlePricePoint", "meteredUnit": {"allRegions": "missing"}}]}}]},
        {"id": "lone-transfer", "cards": [{"cardType": "dataTransferV2", "inputSection": {"components": []}}]},
    ]}
    got = [t["id"] for t in cp.visible_templates(defn, prices, "US East (N. Virginia)", "us-east-1")]
    assert got == ["kept"], got


def test_save_refuses_stale_or_unloadable_results():
    import calc_save
    from calc_utils import service_fingerprint
    svc = {"serviceCode": "x", "region": "us-east-1", "calculationComponents": {"a": {"value": "1"}},
           "serviceCost": {"monthly": 1}, "serviceName": "X"}
    est = {"services": {"s1": svc}, "groups": {}}
    good = {"s1": {"serviceCost": {"monthly": 2.5}, "monthly": 2.5, "status": None, "subServices": [],
                   "fingerprint": service_fingerprint(svc)}}
    new, errs, _ = calc_save.apply_costs(est, good)
    assert not errs and new["services"]["s1"]["serviceCost"] == {"monthly": 2.5}
    stale = {"s1": {**good["s1"], "fingerprint": "0" * 64}}
    assert any("different configuration" in e for e in calc_save.apply_costs(est, stale)[1])
    ro = {"s1": {**good["s1"], "status": "readOnly"}}
    assert any("Read-only" in e for e in calc_save.apply_costs(est, ro)[1])
    _, errs, warns = calc_save.apply_costs(est, {}, {"s1": {"reason": "EC2", "fingerprint": service_fingerprint(svc)}})
    assert not errs and any("keeping your monthlyCost" in w for w in warns)


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"ok  {name}")
    print(f"\n{len(tests)} passed")


def test_unexpected_engine_error_is_contained_per_service():
    """A Python error inside one service marks that service unsupported; the rest still price."""
    saved = cp.price_service
    cp.price_service = lambda svc, used=None: (_ for _ in ()).throw(KeyError("boom")) \
        if svc.get("serviceCode") == "bad" else {"serviceCost": {"monthly": 1.0}, "monthly": 1.0, "upfront": None,
                                                 "status": None, "subServices": []}
    saved_loader = cp.loader_check
    cp.loader_check = lambda est, used: []
    try:
        r = cp.price_estimate({"services": {"a": {"serviceCode": "bad"}, "b": {"serviceCode": "good"}}})
        assert "engine error" in r["unsupported"]["a"]["reason"] and r["priced"]["b"]["monthly"] == 1.0
    finally:
        cp.price_service, cp.loader_check = saved, saved_loader


def test_saved_null_inputs():
    """Required input saved as null keeps null (no default); optional one saved as null throws."""
    comp = {"subType": "numericInput", "id": "n", "defaultValue": 5, "validations": {"required": True}}
    assert cp.fill_required_default(comp, {"value": None}) == {"value": None}
    assert cp.fill_required_default(comp, {}) == {"value": "5"}


def test_save_verification_is_live_and_counts_load_errors():
    import os
    import calc_save
    seen = {}

    def fake(est):
        seen["snapshot"] = os.environ.get("CALC_SNAPSHOT")
        return {"priced": {}, "unsupported": {}, "loadErrors": ["drops the estimate"]}
    saved, os.environ["CALC_SNAPSHOT"] = cp.price_estimate, "pinned"
    cp.price_estimate = fake
    try:
        problems, unpriced, _ = calc_save.verify_costs({"services": {}})
        assert seen["snapshot"] is None and os.environ["CALC_SNAPSHOT"] == "pinned"  # live inside, restored after
        assert any("would not load" in p for p in problems) and unpriced == []
    finally:
        cp.price_estimate = saved
        os.environ.pop("CALC_SNAPSHOT", None)
    assert calc_save._cost({"serviceCost": {"upfront": 5.0}}) == {"upfront": 5.0}   # no invented "monthly"
