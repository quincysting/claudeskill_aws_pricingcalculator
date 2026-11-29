"""
Offline tests for the EC2, data transfer and table (columnFormIPM) ports: the rules each
copies from the calculator, checked against values worked out by hand from its formulas.
The end-to-end check against the live calculator is tests/check_conformance.py.

  python -m pytest tests/test_services.py -q
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import calc_dt  # noqa: E402
import calc_ec2 as ec2  # noqa: E402
import calc_ipm as ipm  # noqa: E402
from calc_js import CalcError  # noqa: E402


def _raises(exc, fn, *args):
    try:
        fn(*args)
    except exc:
        return True
    raise AssertionError(f"{fn.__name__}{args} did not raise {exc.__name__}")


# --- EC2 ----------------------------------------------------------------------------------
def _od(rate, hours, data):
    util = {"workloadType": "consistent", "data": data}
    return {"radioValue": "on-demand", "onDemandRate": rate, "onDemandHours": hours,
            "selectedResOption": {"workloadUtilization": util, "reservedCount": data, "ondemandCount": 0}}


def test_ec2_on_demand():
    r = ec2.advance_pricing(_od(0.0416, 730, "1"), "shared")
    assert r["onDemandCost"] == "30.368000" and r["totalInstanceHours"] == 730
    r = ec2.advance_pricing(_od(0.0416, 730, "3"), "shared")          # 3 instances full time
    assert r["onDemandCost"] == "91.104000" and r["totalInstanceHours"] == 2190
    r = ec2.advance_pricing(_od(0.0416, "1000", "2"), "shared")       # 1000 h over 2 instances: 500 h each
    assert r["onDemandCost"] == "41.600000" and r["onDemandHours"] == 500


def test_ec2_reserved_savings_spot():
    ri = {"radioValue": "standard", "selectedResOption": {"singleUpfrontCost": 109, "singleMonthlyCost": 9.052,
                                                          "workloadUtilization": {"reservedCount": 1}}}
    r = ec2.advance_pricing(ri, "shared")
    assert (r["upfrontCost"], r["monthlyCost"], r["totalInstanceHours"]) == ("109.000000", "9.052000", "730")
    sp = {"radioValue": "compute-savings", "onDemandRate": 0.0416,
          "selectedResOption": {"term": "1 Year", "singleUpfrontCost": 0, "singleMonthlyCost": 21.9,
                                "workloadUtilization": {"reservedCount": "1", "onDemandHours": 0}}}
    r = ec2.advance_pricing(sp, "shared")
    assert r["computeSavingsCost"] == "21.900000" and r["onDemandCost"] == "0.000000"
    spot = {"radioValue": "spot", "onDemandRate": 0.0416, "onDemandHours": 730, "spotDiscount": "60"}
    assert ec2.advance_pricing(spot, "shared")["onDemandCost"] == "12.147200"
    assert ec2.advance_pricing(0, "shared")["onDemandCost"] == 0           # strategy left at 0: no cost
    _raises(CalcError, ec2.advance_pricing, None, "shared")               # undefined: the calculator throws
    _raises(ec2.Unsupported, ec2.advance_pricing, _od(0.1, 730, "1"), "dedicated")


def test_ec2_savings_plan_helpers():
    up = ec2.sp_upfront(1, "0.1", "All Upfront")                          # 0.1 x 8760 h
    assert up == "876.000000000000"
    assert ec2.sp_effective_hourly(1, "0.1", up) == "0.000000000000"
    assert ec2.sp_monthly(ec2.sp_effective_hourly(3, "0.05", ec2.sp_upfront(3, "0.05", "Partial Upfront"))) \
        == "18.250000000000"                                              # half paid upfront: 0.025/h x 730


def test_ec2_utilization_hours():
    assert ec2.utilization_hours("100", "%Utilized/Month") == 730
    assert ec2.utilization_hours("0", "%Utilized/Month") == 0             # "0" is a value: 0 hours
    assert ec2.utilization_hours(0, "%Utilized/Month") == 730             # number 0 is "not set": full month
    assert ec2.utilization_hours("200", "Hours/Month") == "200"           # passed through as typed
    assert abs(ec2.utilization_hours("8", "Hours/Day") - 8 / 24 * 730) < 1e-9


def test_ec2_workload_shapes():
    days = ec2.daily_days({"workloadType": "daily", "data": [
        {"baseline": "1", "peak": "3", "hours": "8", "minutes": "0",
         "days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]}]})
    u = ec2.workload_utilization(days, "on-demand")
    assert (u["reservedCount"], u["ondemandCount"]) == (3, 0) and abs(u["reservedHours"] - 869.0476) < 1e-9
    u = ec2.workload_utilization(days, "compute-savings", "500")          # only the first instance passes 500 h
    assert (u["reservedCount"], u["ondemandCount"]) == (1, 2) and abs(u["onDemandHours"] - 347.619) < 1e-9
    weekly = {"workloadType": "weekly", "data": {"baseline": {"value": "1"}, "peak": {"value": "4"},
                                                 "days": {"value": "2"}, "hours": {"value": "6"},
                                                 "minutes": {"value": "0"}}}
    u = ec2.workload_utilization(weekly, "on-demand")
    assert u["reservedCount"] == 4 and abs(u["reservedHours"] - 1433.9286) < 1e-9
    monthly = {"workloadType": "monthly", "data": {"baseline": {"value": "2"}, "peak": {"value": "5"},
                                                   "days": {"value": "3"}, "hours": {"value": "4"},
                                                   "minutes": {"value": "15"}}}
    u = ec2.workload_utilization(monthly, "on-demand")
    assert u["reservedCount"] == 3 and u["reservedHours"] == 1688.75     # monthly counts are not summed
    assert ec2.workload_utilization(monthly, "standard") == {"reservedCount": 7}
    _raises(CalcError, ec2.workload_utilization, {"workloadType": "hourly"}, "on-demand")
    _raises(CalcError, ec2.check_workload, {"workloadType": "consistent", "data": "abc"})
    _raises(CalcError, ec2.check_workload, {"workloadType": "daily", "data": [{"days": "Monday"}]})


def test_ec2_js_helpers():
    _raises(CalcError, ec2.raw_dec, None)                                 # plain decimal.js-light throws
    _raises(CalcError, ec2.raw_dec, " 5")
    assert str(ec2.raw_dec(0.1)) == "0.1" and ec2.js_parse_int("3 Year") == 3
    assert ec2._camel("Pre Installed S/W") == "preInstalledSw" and ec2._camel("Instance Type") == "instanceType"
    assert ec2._rate_key("Reserved", "Hrs", "PartialUpfront", "standard", "1yr") == "standard:1yr:PartialUpfront:hrs"


# --- Data transfer ------------------------------------------------------------------------
REGIONS = {"us-east-1": "US East (N. Virginia)", "eu-west-1": "EU (Ireland)", "us-west-2": "US West (Oregon)",
           "ap-northeast-1": "Asia Pacific (Tokyo)", "sa-east-1": "South America (Sao Paulo)"}
PRICES = {
    "DataTransfer External Outbound First 10 TB": {"price": "0.09", "StartingRange": "0", "EndingRange": "10240"},
    "DataTransfer External Outbound Next 40 TB": {"price": "0.085", "StartingRange": "10240", "EndingRange": "51200"},
    "DataTransfer External Outbound Over 50 TB": {"price": "0.07", "StartingRange": "51200", "EndingRange": "Inf"},
    "DataTransfer InterRegion Outbound to EU Ireland": {"price": "0.02", "To Location": "EU (Ireland)"},
    "DataTransfer InterRegion Outbound to US West Oregon": {"price": "0.02", "To Location": "US West (Oregon)"},
    "DataTransfer InterRegion Outbound to Tokyo": {"price": "0.09", "To Location": "Asia Pacific (Tokyo)"},
    "DataTransfer IntraRegion": {"price": "0.01"},
    "DataTransfer External Inbound": {"price": "0.0"},
    "Something else": {"price": "9"},
}


def test_data_transfer():
    saved = calc_dt.region_table
    calc_dt.region_table = lambda: dict(REGIONS)
    calc_dt._TABLES.clear()
    try:
        def cost(*entries):
            return calc_dt.transfer_value(list(entries), "us-east-1", "dt", PRICES)
        out = lambda to, v, u="gb_month": {"entryType": "OUTBOUND", "toRegion": to, "value": v, "unit": u}  # noqa
        assert cost(out("External", "15", "tb_month")) == 1356.8          # 10 TB x 0.09 + 5 TB x 0.085
        assert cost(out("eu-west-1", "100")) == 2.0                       # the pair's own price
        assert cost(out("sa-east-1", "100")) == 2.0                       # no pair: the region's most common price
        assert cost(out("ap-northeast-1", "100")) == 9.0                  # an uncommon pair keeps its price
        assert cost({"entryType": "INTRA_REGION", "value": "100", "unit": "gb_month"}) == 2.0  # both directions
        assert cost({"entryType": "INBOUND", "fromRegion": "External", "value": "100", "unit": "gb_month"}) == 0
        assert cost(out("External", "abc")) == 0 and cost(out("", "100")) == 0  # bad value / no destination
        assert cost() == 0
        _raises(CalcError, calc_dt.transfer_value, "x", "us-east-1", "dt", PRICES)
        _raises(CalcError, calc_dt.transfer_value, [], "us-east-1", "dt", None)  # no prices for the region
    finally:
        calc_dt.region_table = saved
        calc_dt._TABLES.clear()


# --- Tables (columnFormIPM) ---------------------------------------------------------------
def test_ipm_js_key_order():
    assert ipm.js_keys({"b": 1, "10": 2, "2": 3, "a": 4, "01": 5}) == ["2", "10", "b", "a", "01"]


def test_ipm_entries_per_pricing_model():
    assert ipm._entries("Reserved", {"hourly": 0.5, "upfront": 1000}, 2, None, None, None) == [
        {"type": "monthly", "value": "730.0000"}, {"type": "upfront", "value": "2000.0000"}]
    half = {"unit": "50", "selectedId": "%Utilized/Month"}
    assert ipm._entries("Hourly", {"hourly": 0.5}, 2, half, None, None)[0]["value"] == "365.0000"
    assert ipm._entries("Hourly", {"hourly": 0.5}, 0, None, None, None)[0]["value"] == "0.0000"
    assert ipm._entries("Monthly", {"hourly": 0, "monthly": 12.5}, 3, None, None, None) == [
        {"type": "monthly", "value": "37.5000"}]
    assert ipm._entries("SavingsPlan", {"hourly": 0.1}, 1, None, "1yr", "No Upfront") == [
        {"type": "monthly", "value": "73.0000"}, {"type": "upfront", "value": "0.0000"}]
    assert ipm._entries("SavingsPlan", {"hourly": 0.1}, 1, None, "1yr", "All Upfront")[1]["value"] == "876.0000"
    _raises(CalcError, ipm._entries, "Other", {}, 1, None, None, None)


def test_ipm_rates_and_tiers():
    prices = {"a": {"price": "0.1", "StartingRange": "0", "EndingRange": "100", "kind": "x"},
              "b": {"price": "0.05", "StartingRange": "100", "EndingRange": "Inf", "kind": "x"}}
    item = {"pricingUnitModel": {"riPricingTypes": {"hourly": [{"kind": "x"}]}}}
    assert ipm._rates(prices, ["a", "b"], item) == {"hourly": 0.05}       # the last matching unit wins
    assert ipm._tiers(prices, ["a", "b"], [{"kind": "x"}]) == [
        {"startOfTier": 0.0, "endOfTier": 100.0, "price": 0.1}, {"startOfTier": 100.0, "endOfTier": -1.0, "price": 0.05}]
    gap = {**prices, "b": {**prices["b"], "StartingRange": "150"}}
    assert ipm._tiers(gap, ["a", "b"], [{"kind": "x"}]) is None          # tiers must chain from 0 to Inf
    _raises(CalcError, ipm._rates, prices, ["a", "b"], {"pricingUnitModel": {}})  # "*" needs exactly one unit


def test_ipm_cell_defaults_and_tags():
    comp = {"row": [{"selectorId": "Engine", "type": "dropDown", "defaultValue": "Redis",
                     "validations": {"required": True}},
                    {"type": "utilization", "defaultValue": {"unit": "100", "selectedId": "%Utilized/Month"},
                     "validations": {"required": True}},
                    {"selectorId": "Nodes", "type": "textInput", "defaultValue": 1}]}
    row = ipm.fill_cells(comp, None)[0]
    assert row == {"Engine": {"value": "Redis"},
                   "undefined": {"value": {"unit": "100", "selectedId": "%Utilized/Month"}}}  # optional cells stay out
    assert ipm.fill_cells(comp, {"value": [{"Engine": {"value": "Valkey"}}]})[0]["Engine"] == {"value": "Valkey"}
    _raises(CalcError, ipm.fill_cells, comp, {"value": []})
    assert ipm.tag_value("1,024.5 GiB", {"numeric": True}) == 1024.5
    assert ipm.tag_value(" 16 ", {}) == 16.0 and ipm.tag_value("NA", {}) == "NA"
    assert ipm.utilization_total({"unit": "40", "selectedId": "Hours/Week"}) == 40 / 168 * 730
    assert ipm.utilization_total(None) == 730


def test_ec2_dedicated_host_reserved_rates():
    name = "US East (N. Virginia)"
    agg = {"aggregations": [{"selectors": {"TermType": "OnDemand", "Instance Type": "m5", "vCPU": "96",
                                           "Physical Cores": "48"}}]}
    rows = {"q": {"LeaseContractLength": "1yr", "PurchaseOption": "PartialUpfront", "Unit": "Quantity", "price": "13000"},
            "h": {"LeaseContractLength": "1yr", "PurchaseOption": "PartialUpfront", "Unit": "Hrs", "price": "1.5"},
            "n": {"LeaseContractLength": "3yr", "PurchaseOption": "NoUpfront", "Unit": "Hrs", "price": "2"}}
    files = {"aggregations": agg, "reserved": {"regions": {name: rows}}}
    saved = ec2.fetch
    ec2.fetch = lambda url, used: files["aggregations" if url.endswith("aggregations.json") else "reserved"]
    try:
        r = ec2.host_reserved("m5", name, set())
        p = r["standard:1yr:PartialUpfront"]
        assert p["upfrontRate"] == {"USD": 13000.0}                   # Quantity row, whichever comes first
        assert p["effectiveHourlyRate"] == {"USD": 1.5} and p["monthlyRate"] == {"USD": 1095.0}
        assert r["standard:3yr:NoUpfront"]["upfrontRate"] == {"USD": 0}
        assert ec2.host_reserved("mac1", name, set()) == {}            # families without host RIs
        _raises(CalcError, ec2.host_reserved, "zz9", name, set())
    finally:
        ec2.fetch = saved


def test_ec2_loader_check_matches_calculator_load_failures():
    """Observed on calculator.aws: a Dedicated Host Standard RI that shares its price list with
    an *earlier* non-Standard host service makes the calculator drop the whole estimate."""
    def host(model, family, option):
        return {"serviceCode": "ec2Enhancement", "region": "us-east-1", "calculationComponents": {
            "tenancy": {"value": "host"}, "instanceType": {"value": family},
            "pricingStrategy": {"value": {"selectedOption": option, "term": "3 Year", "upfrontPayment": "All",
                                          "model": model}}}}
    sp, ri = host("instanceSavings", "m8azn", "instance-savings"), host("standard", "r6a", "standard")
    saved = ec2.price_list, ec2.host_reserved, ec2.region_name
    ec2.price_list = lambda *a: {"m8azn": {}, "r6a": {}}
    ec2.host_reserved = lambda fam, name, used: {} if fam == "r6a" else (_ for _ in ()).throw(CalcError("no"))
    ec2.region_name = lambda code: "US East (N. Virginia)"
    try:
        assert ec2.loader_check({"services": {"a": sp, "b": ri}}, set())            # this order fails to load
        assert ec2.loader_check({"services": {"b": ri, "a": sp}}, set()) == []      # this one loads
        assert ec2.loader_check({"services": {"a": sp}, "groups": {"g": {"services": {"b": ri}}}}, set())
        assert ec2.loader_check({"services": {"b": host("standard", "zz9", "standard")}}, set())  # unknown family
        shared = {"serviceCode": "ec2Enhancement", "region": "us-east-1",
                  "calculationComponents": {"tenancy": {"value": "shared"}}}
        assert ec2.loader_check({"services": {"s": shared}}, set())                  # no selectedOS: loader throws
    finally:
        ec2.price_list, ec2.host_reserved, ec2.region_name = saved


# --- regressions from the second review ----------------------------------------------------
def test_js_number_and_string_forms():
    from calc_js import js_number, js_str, to_fixed
    assert [js_str(x) for x in (2.5e-05, 1e-7, 1e21, 100.0, 0.1)] == ["0.000025", "1e-7", "1e+21", "100", "0.1"]
    assert js_number([]) == 0 and js_number([5]) == 5 and js_number(["7"]) == 7
    assert js_number([1, 2]) != js_number([1, 2])                           # NaN
    assert js_str([1, None, "a"]) == "1,,a" and to_fixed(-0.0, 2) == "0.00"
    assert ec2.js_parse_int(2.5e-05) == 0                                   # parseInt("0.000025")


def test_ec2_loader_check_saved_shapes():
    saved = ec2.price_list, ec2.region_name
    ec2.price_list = lambda *a: {"t3.medium": {}}
    ec2.region_name = lambda code: "US East (N. Virginia)"
    try:
        def svc(cc):
            return {"services": {"a": {"serviceCode": "ec2Enhancement", "region": "us-east-1",
                                       "calculationComponents": cc}}}
        assert ec2.loader_check(svc({"tenancy": {}, "selectedOS": {"value": "linux"}}), set())   # undefined tenancy
        assert ec2.loader_check(svc({"selectedOS": "linux"}), set()) == []                      # "linux".value: loads
        assert ec2.loader_check(svc({"selectedOS": {"value": "linux"}, "pricingStrategy": {"value": {
            "term": "1 Year", "upfrontPayment": ["None"]}}}), set())                             # a.replace throws
        assert ec2.loader_check(svc({"selectedOS": {"value": ["linux"]}}), set()) == []         # no crash
    finally:
        ec2.price_list, ec2.region_name = saved
    assert ec2.tenancy_label("host") == "Host" and ec2.tenancy_label("Dedicated") == "Dedicated"
    _raises(CalcError, ec2.tenancy_label, None)


def test_ipm_saved_table_shapes():
    comp = {"row": [{"selectorId": "Engine", "type": "dropDown", "defaultValue": "Redis",
                     "validations": {"required": True}}]}
    assert ipm.fill_cells(comp, None)[0] == {"Engine": {"value": "Redis"}}    # nothing saved: default row
    _raises(CalcError, ipm.fill_cells, comp, "x")                             # saved, but not an object
    _raises(CalcError, ipm.fill_cells, comp, [])
