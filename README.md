# AWS Pricing Calculator Skill

Generate shareable [AWS Pricing Calculator](https://calculator.aws) URLs from architecture descriptions, blog posts, or solution documents. Use them for MAP (Migration Acceleration Program) funding applications, customer proposals, and internal cost reviews.

**How is this different from the AWS Pricing MCP?** The AWS Pricing MCP looks up unit prices (e.g. "$0.0416/hr for t3.medium"). This skill goes end-to-end. It discovers the calculator's live input schemas, builds and validates the estimate JSON, prices it with the calculator's own math, and saves it to the calculator. The result is a URL stakeholders can open and edit, showing the numbers the calculator itself computes.

You don't need a browser. `calc_price.py` is a port of the calculator's recompute engine, the code behind "Update estimate". It reads the same public definition and price files calculator.aws loads, so it works where browser extensions and browser MCP servers aren't allowed. It fetches prices from AWS's public price files on every run, so when AWS changes a price, the skill and the calculator pick up the change together.

The engine matched the live calculator to the cent on all 3,811 recorded cases: 3,806 priced services (429 service codes, 6 regions) and 5 whole estimates that the calculator refuses to load. The services include 390 EC2 cases (On-Demand, Savings Plans, Reserved, Spot, Dedicated Hosts), 353 table-input cases (RDS, Aurora, OpenSearch, MSK, ...) and 160 data transfer cases. The same input always gives byte-identical output. Per-service counts are in [docs/coverage.md](docs/coverage.md), and the method and evidence in [docs/determinism.md](docs/determinism.md).

Right before uploading, `calc_save.py` re-prices the exact estimate against the prices AWS serves at that moment. It refuses to upload if any service would open at a different cost, or if the calculator would fail to load the estimate. After saving, it reads the stored copy back and prices it again. Every link comes with an audit record that lists the engine version, the SHA-256 and publication date of each price file, and the cost of each service.

## How it works

![Workflow: Claude writes a spec, builds and validates it against the calculator's live schemas, prices it with the calculator's own math on AWS's live price files, checks the prices again before saving, saves a shareable link, then reads the stored copy back and re-prices it](docs/workflow-v3.png)

Diagram source: [`docs/workflow.html`](docs/workflow.html).

## Install

```bash
npx skills add quincysting/claudeskill_aws_pricingcalculator
```

Or clone it as `~/.claude/skills/aws-pricing-calculator/`:

```bash
git clone https://github.com/quincysting/claudeskill_aws_pricingcalculator ~/.claude/skills/aws-pricing-calculator
```

## Prerequisites

| Prerequisite | Required for | Notes |
|---|---|---|
| Python 3.10+ | scripts | stdlib only, no `pip install` |
| curl | scripts | all HTTP goes through curl |
| [AWS Pricing MCP Server](https://github.com/awslabs/mcp/tree/main/src/aws-pricing-mcp-server) | optional | a sanity check of your own expected cost; never used for the saved numbers |

You don't need a browser, browser extension or browser MCP server. The scripts need network access to the calculator's public CloudFront hosts (listed in [docs/determinism.md](docs/determinism.md#enterprise-notes)). For offline pricing, use a recorded snapshot.

## What it does

1. Extracts the services and usage assumptions from the source document.
2. Discovers each service's schema from the live calculator definitions: input ids, valid option and unit ids, defaults, and when each input is visible. `--skeleton` writes a starting spec, with table inputs set to the calculator's default row.
3. Builds the estimate and fills `version` / `estimateFor` from the live definition. Group services such as S3 and DynamoDB work too.
4. Validates every input the way the calculator loads it. It catches unknown ids, invalid enum values, wrong units, missing inputs that would load as 0, table rows missing from the calculator's pricing data, inactive services and bad regions.
5. Prices every service with the calculator's own math (`calc_price.py`), including EC2, table-based services, data transfer and group services. It flags any service more than 10% away from your own expectation. When it can't price a service exactly, it reports the service as `unsupported` instead of guessing.
6. Checks the costs against live prices, saves the estimate, reads the stored copy back and re-prices it, then writes the URL and the audit record.

## Coverage

calculator.aws offers 435 services you can add to an estimate. 429 of them have live-verified cases, 5 are menus whose services are all verified, and one (the Windows workloads calculator) is refused. [docs/coverage.md](docs/coverage.md) lists every one with its case count and regions, starting with the 66 most used. A service that isn't in calculator.aws can't be priced by this skill either.

The engine refuses these and gives the reason:

| Not supported | What to do instead |
|---|---|
| EC2 Dedicated Instances (tenancy `dedicated`) | use shared tenancy or Dedicated Hosts if that is what the design means |
| The Windows Server / SQL Server on EC2 calculator (`windowsWorkloads`) | price the same instances with Amazon EC2 + EBS |
| AWS Support plans | add Support in the calculator after opening the link |

`calc_save.py` won't upload an estimate with an unsupported service unless you pass `--allow-unpriced`. The report then marks that service's cost as your own figure.

## Why validation matters

When someone opens a saved estimate, the calculator recomputes every service from `calculationComponents`. Small format mistakes change the result without any error:

| Mistake | What the calculator did (observed) |
|---|---|
| EC2 `pricingStrategy: "onDemand"` (should be `"on-demand"`) | service turned Read-only |
| fileSize `"unit": "gb"` (should be `"gb\|NA"`) | storage value dropped ("30 undefined") |
| Secrets Manager duration `730` with no unit | read as 730 days: $19.52 instead of $0.86 |
| dropdown value not an option id | silently falls back to the default option |
| optional input left out | loads as 0, not as the UI default |
| MSK broker `"kafka.m5.large"` (should be `"m5.large"`) | row rejected, MSK priced at $0.00 ("Required input") |
| RDS Oracle edition `"Standard Edition Two"` (should be `"Standard Two"`) | "Invalid Selection", another edition priced |
| OpenSearch master / UltraWarm tables left out | default rows priced: 3 masters + 2 UltraWarm nodes |
| Dedicated Host Standard RI listed after a non-Standard Dedicated Host service with the same region, term and payment | the calculator drops the whole estimate, and the link opens empty |

`calc_build.py`, `calc_price.py` and `calc_save.py` refuse to write or upload estimates with these errors.

## Service formats

`references/service_formats.md` has ready spec blocks, all priced in the calculator (2026-11-08): EC2 (with On-Demand, Savings Plans, Reserved and Spot strategies), EBS, S3 (group), Secrets Manager, Managed Apache Flink, AppStream, RDS for Oracle, MSK Provisioned, OpenSearch.

For any other active service, start from `calc_discover.py --skeleton`, which fills table inputs from the calculator's pricing data.

## Usage

Invoke via `/aws-pricing-calculator` or phrases like:

- "Create an AWS cost estimate for this architecture"
- "Generate a pricing calculator URL for this blog post"
- "Cost this architecture on AWS"

## Standalone CLI

```bash
cd scripts
python calc_discover.py --list database                          # find service codes
python calc_discover.py amazonElasticBlockStore                  # inputs, ids, units
python calc_discover.py amazonElasticBlockStore --skeleton spec.json
python calc_build.py spec.json -o estimate.json                  # build + validate
python calc_price.py estimate.json -o priced.json                # the calculator's own costs, no browser
python calc_save.py estimate.json --costs priced.json            # live check, save, read back, audit record
python calc_fetch.py "https://calculator.aws/#/estimate?id=..." --spec spec.json   # edit an existing one
```

`calc_price.py` exits 0 when every service is priced, 1 on a calculator error (fix the spec), and 2 when a service is unsupported. `calc_save.py --local-only` validates without uploading. Saved links are public to anyone with the URL, and they can't be deleted.

## Prices and reproducibility

Unit prices come from AWS's public price files, the same ones calculator.aws loads, fetched on every run. `priced.json` and the audit record list each file's SHA-256 and publication date, so you can trace every number to the file it came from. The skill doesn't use the AWS Pricing MCP for these numbers.

To pin prices for an audit or an offline run, set `CALC_SNAPSHOT=./prices`. The scripts record every file on first use, and `CALC_OFFLINE=1` then replays them with no network. `SOURCE_DATE_EPOCH` makes `calc_build.py` output byte-identical. Saving ignores the snapshot: `calc_save.py` always checks against the prices AWS serves now, because those are the prices the link will show.

## Tests

```bash
python tests/test_calc.py           # offline: validation, build, save helpers
python tests/test_price.py          # offline: engine semantics (JS number rules, units, tiers, displayIf), save checks
python tests/test_services.py       # offline: EC2, data transfer and table rules vs hand-computed values
python tests/test_determinism.py    # offline: recorded snapshot replays the calculator's numbers; repeat runs,
                                    #   separate processes, shuffled order give byte-identical output
python tests/check_conformance.py   # network: 3,811 cases the live calculator priced, must match to the cent
python tests/check_formats.py       # network: re-validate documented formats
python tests/gen_coverage.py --check  # network: docs/coverage.md matches the cases and the live service list
```
(or `pytest tests/` for the offline ones)

`check_conformance.py` exits 1 when a case differs while every price file is unchanged (an engine bug), and 3 when AWS has changed price files since the cases were captured. Re-run it after calculator releases.

## License

MIT
