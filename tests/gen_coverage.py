"""
Write docs/coverage.md from the recorded conformance cases and the calculator's live service
list: the most-used services with their case counts, then every service you can add in
calculator.aws with its status. Needs network (or CALC_SNAPSHOT/CALC_OFFLINE).

  python tests/gen_coverage.py            # rewrite docs/coverage.md
  python tests/gen_coverage.py --check    # exit 1 if docs/coverage.md is out of date
"""

import argparse
import gzip
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from calc_utils import load_manifest, load_service  # noqa: E402

CASES = ROOT / "tests" / "conformance" / "cases.json.gz"
OUT = ROOT / "docs" / "coverage.md"

COMMON = [
    ("Compute", ["ec2Enhancement", "awsFargate", "aWSLambda", "awsEks", "amazonElasticContainerRegistry",
                 "awsElasticDisasterRecovery", "awsApplicationMigrationSvc"]),
    ("Storage", ["amazonElasticBlockStore", "amazonSimpleStorageServiceGroup", "amazonEFS", "amazonFSx", "awsBackup",
                 "aWSStorageGateway", "aWSTransferForSFTP"]),
    ("Databases", ["amazonRDSMySQLDB", "amazonRDSPostgreSQLDB", "amazonRDSForSQLServer", "amazonRdsForOracle",
                   "amazonRDSMariaDB", "amazonAuroraMySQLCompatible", "amazonRDSAuroraPostgreSQLCompatibleDB",
                   "amazonDynamoDb", "amazonElastiCache", "amazonDocumentDB", "amazonRedshift",
                   "awsDatabaseMigrationService"]),
    ("Networking", ["amazonVirtualPrivateCloud", "networkAddressTranslationNatGatewayVpc", "transitGatewayVpc",
                    "vpnConnectionVpc", "awsPrivateLinkVpc", "elasticLoadBalancing", "applicationLoadBalancer",
                    "networkLoadBalancer", "amazonCloudFront", "amazonRoute53", "awsDirectConnect", "aWSDataTransfer",
                    "amazonNetworkFirewall"]),
    ("Security & management", ["awsKeyManagementService", "awsSecretsManager", "awsWebApplicationFirewall",
                               "awsShield", "amazonGuardDuty", "awsSecurityHub", "amazonInspector", "awsConfig",
                               "awsCloudTrail", "amazonCloudWatch", "awsSystemsManager", "aWSDirectoryService",
                               "amazonCognito"]),
    ("Analytics & integration", ["amazonElasticsearchService", "awsGlue", "amazonAthena", "amazonKinesisDataStreams",
                                 "amazonManagedStreamingForApacheKafkaMsk", "amazonSimpleQueueService",
                                 "amazonSimpleNotificationService", "awsStepFunctions", "amazonEventBridge",
                                 "amazonMQ", "amazonApiGateway", "amazonQuickSight"]),
    ("End-user & AI", ["amazonWorkspaces", "amazonBedrock"]),
]

REFUSED = {"windowsWorkloads": "not supported: a separate calculator (machine cards, its own licensing maths)"}

TAIL = """## Not supported (refused, never guessed)

| What | Why | What to do |
|---|---|---|
| EC2 Dedicated Instances (tenancy `dedicated`) | the calculator charges one $2/h per-region fee across all dedicated services and moves it between them in estimate order | Shared tenancy or Dedicated Hosts if that is the design; otherwise `--allow-unpriced` and say so |
| Windows Server / SQL Server on EC2 calculator (`windowsWorkloads`) | a separate calculator (machine cards, its own instance and licensing maths) | price the same instances with Amazon EC2 + EBS |
| AWS Support plans (estimate `support`) | not built by the skill yet | add Support in the calculator after opening the link |

## Estimates the calculator can't load

Found live: a Dedicated Host Standard RI after a non-Standard Dedicated Host service with the same
region, term and payment makes calculator.aws drop the whole estimate (the link opens empty).
`calc_price.py` reports this as `loadErrors` and `calc_save.py` refuses to upload; see
[determinism.md](determinism.md).
"""


def case_index(doc: dict):
    """code -> (number of cases it appears in, regions), and sub-service code -> group codes."""
    cases, regions, parents = defaultdict(int), defaultdict(set), defaultdict(set)

    def walk(svc: dict, region: str, seen: set, parent: str | None):
        code = svc.get("serviceCode")
        seen.add(code)
        regions[code].add(region)
        if parent:
            parents[code].add(parent)
        subs = svc.get("subServices")
        for sub in (subs.values() if isinstance(subs, dict) else subs or []):
            walk(sub, region, seen, code)

    seen_by_case = []
    for case in doc["cases"]:
        seen: set = set()
        walk(case["service"], case["service"].get("region"), seen, None)
        seen_by_case.append((seen, case["service"].get("region")))
        for code in seen:
            cases[code] += 1
    return cases, regions, parents, seen_by_case


def generate() -> str:
    doc = json.load(gzip.open(CASES))
    manifest = load_manifest()
    cases, regions, parents, seen_by_case = case_index(doc)
    shown, shown_regions = dict(cases), {c: set(r) for c, r in regions.items()}
    for code, entry in manifest.items():  # a group's sub-services are its templates in the manifest
        if entry.get("subType") == "subServiceSelector":
            members = {code, *(entry.get("templates") or [])}
            for sub in entry.get("templates") or []:
                parents[sub].add(code)
            hits = [region for seen, region in seen_by_case if seen & members]
            shown[code], shown_regions[code] = len(hits), set(hits)

    def name(code: str) -> str:
        return (manifest.get(code, {}).get("name") or code).strip()

    def structure(code: str) -> str:
        entry = manifest.get(code, {})
        if entry.get("subType") == "subServiceSelector":
            return f"group of {len(entry.get('templates') or [])}"
        return f"{len(load_service(code).get('templates') or [])} template(s)"

    bundle = doc["calculator"].replace("calculator.aws bundle ", "")[:8]
    lines = [
        "# Coverage",
        "",
        f"Generated by `tests/gen_coverage.py` from `tests/conformance/cases.json.gz` (calculator.aws bundle "
        f"{bundle}, captured {doc['captured']}) and the calculator's live service list.",
        "Every case was priced by the live calculator and by `calc_price.py`: identical cost (every key, to the",
        "cent) and status. *Cases* counts recorded estimates the service appears in (group services: the group",
        "plus its sub-services).",
        "",
        "## Frequently used services",
        "",
        "| Area | Service | Cases | Regions | Structure |",
        "|---|---|---|---|---|",
    ]
    for area, codes in COMMON:
        for code in codes:
            lines.append(f"| {area} | {name(code)} (`{code}`) | {shown[code]} | {len(shown_regions[code])} | {structure(code)} |")

    listed = sorted((c for c, e in manifest.items() if e.get("type") == "AWSService" and e.get("isActive") == "true"
                     and not e.get("disableConfigure")), key=lambda c: (name(c).lower(), c))
    rows, counts = [], defaultdict(int)
    for code in listed:
        entry = manifest[code]
        subs = (entry.get("templates") or []) if entry.get("subType") == "subServiceSelector" else []
        if code in REFUSED:
            status = REFUSED[code]
        elif cases[code]:
            status = "verified"
        elif subs and all(cases[s] for s in subs):
            status = f"menu: all {len(subs)} services in it verified"
        else:
            status = "no recorded case"
        counts[status.split(":")[0]] += 1
        part_of = ", ".join(name(p) for p in sorted(parents.get(code, ())))
        rows.append(f"| {name(code)} | `{code}` | {part_of} | {shown.get(code) or ''} | "
                    f"{len(shown_regions.get(code, ())) or ''} | {status} |")

    lines += [
        "",
        "## Every service in calculator.aws",
        "",
        f"All {len(listed)} services you can add to an estimate in calculator.aws today: "
        f"{counts['verified']} with live-verified cases, {counts['menu']} menus whose services are all verified, "
        f"{counts['not supported']} not supported"
        + (f", {counts['no recorded case']} with no recorded case yet" if counts["no recorded case"] else "")
        + ". A service missing from this list is not in calculator.aws, so the skill can't price it.",
        "",
        "| Service | Code | Part of | Cases | Regions | Status |",
        "|---|---|---|---|---|---|",
        *rows,
        "",
        TAIL,
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="exit 1 if docs/coverage.md is out of date")
    args = parser.parse_args()
    text = generate()
    if args.check:
        same = OUT.read_text(encoding="utf-8") == text
        print("docs/coverage.md is up to date" if same else "docs/coverage.md is out of date: run tests/gen_coverage.py")
        sys.exit(0 if same else 1)
    OUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
