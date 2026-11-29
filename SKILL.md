---
name: aws-pricing-calculator
description: >
  Generate shareable AWS Pricing Calculator (calculator.aws) URLs from
  architecture descriptions, blog posts, solution documents or sizing CSVs.
  Use for "AWS cost estimate", "pricing calculator", "calculator URL",
  "cost this architecture", "estimate for this blog post", "MAP estimate".
  Discovers live service schemas, builds and validates the estimate JSON,
  prices it with the calculator's own math (no browser needed), and saves it.
---

# AWS Pricing Calculator Skill

Scripts live in `~/.claude/skills/aws-pricing-calculator/scripts/` (below: `$S`).
Python 3 stdlib + curl only. No browser, browser extension or MCP server is needed.

## How the calculator treats a saved estimate

Know this before building anything. Each point was confirmed in the browser.

1. **The shared link first shows the saved `serviceCost` values.** These are
   whatever the skill wrote, right or wrong.
2. **"Update estimate"** (needed to edit) **recomputes every service from
   `calculationComponents`** with the calculator's own prices. A service whose
   saved cost was off gets a **"Cost updated"** badge and the new number.
3. If a service's components can't be loaded (bad enum value, wrong shape), it
   becomes **Read-only** and keeps its saved cost. You'll see the blue "not
   compatible with the latest calculator" banner.
4. Inputs are unforgiving:
   - A dropdown value that isn't an option id **silently falls back** to the default option.
   - A unit that isn't a unit id **drops the value**.
   - An optional input left out loads as **0**, not as its UI default. A missing
     table input (`columnFormIPM`) is the exception: it gets the **default row**
     (OpenSearch: 3 dedicated masters + 2 UltraWarm nodes).
   - A table cell (instance type, family, edition) that isn't in the calculator's
     pricing data is rejected ("Invalid Selection"): another value is priced, or
     none ("Required input").
   - Fields belonging to another template are ignored.

So accuracy comes from **correct `calculationComponents`** (enforced by
`calc_validate.py`), and the link agrees with the calculator only when `serviceCost`
holds **the calculator's own numbers**. `calc_price.py` computes those numbers
without a browser: it runs a port of the calculator's recompute engine on the same
public definition and price files the calculator loads. It matched the live
calculator to the cent on 3,811 of 3,811 recorded cases (429 service codes incl. EC2,
table inputs and data transfer, 6 regions, plus estimates the calculator can't load); see
`docs/determinism.md` and `docs/coverage.md`.

## Workflow

Every step is a script with an exit code. Decide from exit codes and printed
`[ERROR]` lines, not from impressions.

### Step 1: Extract the architecture and write down assumptions

From the doc or description, list each service with region (default
`us-east-1`), instance types, counts, hours/utilization, storage, requests and
data transfer. Write these as an **assumptions table**; it goes into the final
answer. If the source leaves a cost driver unstated (hours/day, GB/month,
request volume), pick a stated assumption. Don't silently use a default.

### Step 2: Get the exact input formats

1. Check `references/service_formats.md` for a ready block (9 services, all
   browser-verified, plus EC2 Savings Plans / Reserved / Spot strategies).
2. Otherwise:
   ```bash
   python $S/calc_discover.py --list <keyword>              # find service codes
   python $S/calc_discover.py <code> [<code> ...]           # ids, option ids, unit ids, visibility
   python $S/calc_discover.py <code> ... --skeleton spec.json   # spec with every visible input at its UI default
   ```
   The skeleton marks the EC2 instance type `SET-INSTANCE-TYPE`, and validation
   fails until you replace it. Table inputs get the calculator's default row,
   completed from the pricing data; change the counts and instance types, and set
   unused tables (masters, UltraWarm) to 0 nodes rather than deleting them.
   Group services (S3 `amazonSimpleStorageServiceGroup`, DynamoDB `amazonDynamoDb`)
   list their sub-services. Discover those codes and put them under `subServices`.
3. Inputs printed as "no documented format": ask the user to configure that service
   once in calculator.aws and share the link, then
   `python $S/calc_fetch.py "<url>" --spec ui_spec.json` gives the exact format.

### Step 3: Fill the spec

Edit `spec.json` (format in `calc_build.py` docstring). Rules:
- Use the **ids** printed after `value ids:` / `unit ids:`, as strings, exactly.
- Spell out every input that matters. Missing optional inputs become 0.
- Watch multiplier dropdowns and unit fields. "5 million requests" is either
  `{"value": "5", "unit": "millionPerMonth"}` or `5000000` with `perMonth`.
- Review UI defaults you keep. Example: EBS `snapshotFrequency` defaults to 2x daily.
- Don't set `version`, `estimateFor` (unless picking a non-default template) or
  `serviceName`; the builder fills them from the live definition.
- `monthlyCost` / `upfrontCost`: your independent expectation, a sanity check only
  (from the source document, or the AWS Pricing MCP `get_pricing` if it happens to be
  available). Step 5 flags services more than 10% away. It never becomes the saved cost:
  the link always carries the calculator's own number from `calc_price.py`.

### Step 4: Build and validate

```bash
python $S/calc_build.py spec.json -o estimate.json
```
Exit 0 and `OK`: continue. Exit 1: fix every `[ERROR]` (each names the valid ids or
table values) and run it again. Read the `[WARNING]`/`[NOTE]` lines: "uses 0" lists
inputs you left out, "default row" lists tables the calculator will fill in.

### Step 5: Price it with the calculator's math

```bash
python $S/calc_price.py estimate.json -o priced.json
```
It prints, per service, the calculator's monthly and upfront cost, your `monthlyCost`,
and the calculator's status.
- **Exit 0**: every service priced.
- **Exit 1**: a service is `inError` ("Required input": a missing field or a rejected
  table row) or `readOnly` (a format the calculator can't load). Fix the spec, back to Step 4.
- **Exit 2**: some services are `unsupported`: the engine refuses to guess. What it
  doesn't port: EC2 **Dedicated Instances** (tenancy `dedicated`: the calculator shares one
  per-region fee across services) and the **Windows workloads** calculator. Use shared
  tenancy or Dedicated Hosts (`host`) where that is what you mean; otherwise tell the user,
  because `calc_save.py` won't publish an unpriced service without `--allow-unpriced`.
- Everything else is the calculator's own math, including EC2 (On-Demand, Savings Plans,
  Reserved, Spot, workload shapes), table inputs (RDS, Aurora, ElastiCache, OpenSearch,
  DocumentDB, Redshift, MSK, EMR, WorkSpaces, SageMaker, ...) and data transfer.
- A line marked `<-- N% from yours` is more than 10% (`--tolerance`) from your
  expectation: check units, multipliers and counts before trusting either number.

### Step 6: Save

```bash
python $S/calc_save.py estimate.json --costs priced.json
```
`--costs` writes the calculator's own `serviceCost` into each priced service, so the
link opens with no "Cost updated" badges. It refuses to upload when:
- a service is `inError`/`readOnly`, or `priced.json` was made for an edited spec;
- a service is unpriced (`unsupported`) — pass `--allow-unpriced` only if the user accepts
  that its cost is their own figure until someone clicks "Update estimate";
- there is no `--costs` at all (`--unverified` overrides; don't use it for funding requests).

Right before uploading it re-prices the exact estimate it is about to publish against the
price files AWS serves now (ignoring any `CALC_SNAPSHOT`) and refuses ("Not uploading") if
any service would open at a different cost or the calculator would not load the estimate
(e.g. a stale `priced.json`, services reordered, or prices moved since a snapshot). After
saving it reads the stored copy back, re-prices it live again and fails loudly (exit 1,
"VERIFICATION FAILED") if anything differs. It writes `<estimate>_url.txt` and `<estimate>_url.json` (audit record: engine,
every price file's SHA-256 and publication date, per-service costs). Only share a link
whose run ended with "Calculator check: all N service(s) open at the saved cost".
The URL is public to anyone who has it; say so if the content is sensitive. Saved
estimates can't be deleted, so save once.

### Step 7: Report

Give the user:
1. The calculator URL, and the result of the calculator check
2. A table: service, configuration, monthly, upfront, and the source of each number
   (`calc_price.py`, or "your estimate (unverified)" for any `--allow-unpriced` service)
3. Monthly, upfront and 12-month totals
4. The assumptions table, plus any service left unsupported or flagged in Step 5
5. The audit record path (`*_url.json`)

## Loop rules

The only loop is Steps 4-5: fix, rebuild, re-price.
- Each pass must change the spec in response to a specific `[ERROR]` or status line.
- Stop after **3 passes**, or as soon as the same error comes back unchanged, and
  report what is still failing. Don't loop on `unsupported` (it doesn't change) or on
  the tolerance flag (that is a question for the spec's author, not a script error).
- Never edit `priced.json` or `serviceCost` by hand.

## Reproducible runs (audit, CI, air-gapped)

| Setting | Effect |
|---|---|
| `SOURCE_DATE_EPOCH=<unix time>` | `calc_build.py` output is byte-identical for the same spec (ids are always derived from the spec) |
| `CALC_SNAPSHOT=<dir>` | every definition and price file is stored there on first use and reused after: prices are pinned |
| `CALC_OFFLINE=1` | with `CALC_SNAPSHOT`: no network at all; a missing file is an error, never a silent 0 |

`priced.json` lists every input file with its SHA-256 and publication date, so any
number can be traced to the exact AWS price file it came from.

## Optional: browser read-back

If a browser tool is available and allowed, `scripts/browser_readback.js` reads the
numbers straight from calculator.aws, unsupported services included (load the estimate
with `calc_build.py --js load.js` in a new calculator.aws tab, run the read-back, save
its `lines` as JSONL for `calc_save.py --costs`). See `references/troubleshooting.md`.
It is never required.

## Tools

| Script | Purpose |
|---|---|
| `calc_discover.py` | List services; show inputs, option/unit ids, visibility; `--skeleton` (tables included) |
| `calc_build.py` | Spec → estimate JSON, auto-fills version/template, validates; `--js` browser loader |
| `calc_validate.py` | Validate an estimate JSON against live definitions and table pricing data |
| `calc_price.py` | The calculator's own costs and status per service, no browser; `-o` for `--costs` |
| `calc_js.py`, `calc_ec2.py`, `calc_dt.py`, `calc_ipm.py` | Engine modules used by `calc_price.py`: JavaScript number rules, EC2, data transfer, table inputs |
| `calc_save.py` | Apply calculator costs (`--costs`), validate, live re-check, save, re-price the stored copy, URL + audit record |
| `calc_fetch.py` | Download a saved estimate; `--spec` turns it into an editable spec |
| `browser_readback.js` | Optional page function: costs read from calculator.aws itself |
| `calc_utils.py` | Endpoints, curl helpers, snapshot/offline mode, caching |

Editing an existing estimate: `calc_fetch.py <url> --spec spec.json`, edit,
build, price, save. Saved estimates are immutable, so this produces a new URL.

## References

| File | Contents |
|---|---|
| `references/service_formats.md` | Ready spec blocks and the format rules that break estimates |
| `references/troubleshooting.md` | Symptom → cause → fix |
| `references/api_endpoints.md` | Endpoints, payload shapes, hosts to allow through a proxy |
| `docs/determinism.md` | Loop analysis, how the engine is verified, what it doesn't cover |
| `docs/coverage.md` | Every calculator.aws service with its live-verified case count and status; what is refused |
