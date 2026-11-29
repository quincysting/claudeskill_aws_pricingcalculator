# Loop analysis and determinism

How the skill gets from a document to a calculator link, where the old flow was
non-deterministic, what replaced it, and the evidence that the replacement gives the
calculator's own numbers.

## The old loop

```
spec → build/validate → load into a calculator.aws tab (browser MCP/extension)
     → run browser_readback.js, poll every 20 s → copy result.lines in 15-line slices
     → judge "more than ~10% off?" → fix → repeat → save --costs readback.jsonl
```

| Step | Why the result could vary between runs |
|---|---|
| Browser tool | Needs Chrome DevTools MCP or the Claude in Chrome extension: blocked in many enterprises |
| Loading the estimate | Depends on timing (the tab writes a fresh estimate after a hash change; the loader raced it) |
| Read-back | Scraped `innerText` with regexes; waited for "total unchanged for 3 s"; slow services read early |
| Tool limits | 45 s script timeouts and 1,000-character truncation forced polling and manual slicing |
| Copying lines | The model re-typed JSON lines into a file; a dropped line means a missing service |
| "~10% away" | A judgment call with no fixed rule, and no limit on fix passes |
| Build | Random `uuid4` ids and a wall-clock `createdOn`: the same spec never gave the same file |
| Prices | Fetched live each run, unrecorded: a re-run days later couldn't explain a changed number |

## The new loop

```
spec ─ calc_build.py ─▶ exit 1 ─▶ fix the named field ─┐   (max 3 passes, stop if an error repeats)
  ▲                     exit 0                          │
  │                       ▼                             │
  │              calc_price.py ─▶ exit 1 (inError/readOnly) ─┘
  │                exit 0 / exit 2 (unsupported: your figure is kept and flagged)
  │                       ▼
  └── no loop ── calc_save.py --costs priced.json ─▶ live re-price ─▶ save ─▶ read back + re-price ─▶ URL + audit record
```

Every transition is an exit code or a printed `[ERROR]`; the tolerance check is a
computed column (`--tolerance`, default 10%), not an impression. `calc_price.py` is a
pure function of (estimate, definition files, price files):

- **No randomness**: ids come from the spec's structure (uuid5); `SOURCE_DATE_EPOCH` fixes `createdOn`.
- **No hidden state**: all decimal arithmetic uses an explicit context (a test sets the
  process-wide context to 5 digits and round-down: results don't move); the input estimate is not mutated.
- **Pinned inputs**: `CALC_SNAPSHOT` stores every response (gzip, fixed mtime); `CALC_OFFLINE`
  replays with no network. Output lists every input's SHA-256 and publication date.
- **Fail closed**: components it doesn't port make the service `unsupported` with a reason,
  checked up front even where they'd sit hidden or unused (region-switching cards, derived
  dropdowns); a file missing offline is an error. Nothing is ever priced at a guessed 0.
- **No stale results**: each priced service carries a fingerprint of its configuration;
  `calc_save.py --costs` refuses a `priced.json` made for an edited spec or another estimate,
  and refuses `inError`/`readOnly` services.

## What the engine is

A port of the calculator.aws recompute ("rehydrate") module, the code behind "Update
estimate", read from the public bundle (2026-11, `42c3e45d-...`). It copies:

- decimal.js-light with 20 significant digits and half-up rounding (0 / x is 0, x / 0 throws,
  x^0 is 1, loose strings like `" 5"` throw), the bundle's "safe" Decimal (falsy/NaN/booleans
  become 0), and its `Number()` round trip after every operation
- JavaScript semantics where they differ from Python: `Math.min/max` propagate NaN,
  `toFixed` rounds the exact binary value with ties away from zero, missing inputs are
  `undefined` (so `displayIf` comparisons with them are false, not "equal to 0")
- unit tables (file size, frequency, duration, throughput, utilization) copied from the bundle
- the rehydrate rules: required inputs filled from defaults, optional ones 0, hidden inputs
  dropped per card, the operand rules ("Not doing Math" when a required operand is 0 or NaN),
  tiers, rounding, max/min, snapshots, concatenate/replace/pricingComboV2 lookups,
  displayAutomation card hiding, and global ("Any") prices merged into each region
- cost rollup per cost type and the "priceUpdated" / "inError" / "readOnly" statuses

EC2 (`calc_ec2.py`: instance price lists, On-Demand / Savings Plans / Reserved / Spot, workload
shapes), data transfer (`calc_dt.py`) and table inputs (`calc_ipm.py`: RDS, Aurora, ElastiCache,
OpenSearch, DocumentDB, Redshift, MSK, EMR, WorkSpaces, SageMaker, ...) are ported the same way.
Dedicated Hosts are ported too. Not ported
(reported `unsupported`, and `calc_save.py` refuses to publish them without `--allow-unpriced`):
EC2 Dedicated Instances (tenancy `dedicated`) and the Windows workloads calculator. AWS Support
plans are not built by the skill.

## Evidence

| Check | Result | Command |
|---|---|---|
| Conformance with the live calculator | **3,811 / 3,811** identical (`serviceCost` every key to the cent, status, sub-services; 5 estimates the calculator refuses to load, reported as `loadErrors`) | `python tests/check_conformance.py` |
| Coverage of that suite | 3,806 service cases over 429 service codes (incl. sub-services) in 6 regions (us-east-1, us-west-2, eu-west-1, ap-northeast-1, ap-south-1, sa-east-1): 390 EC2 (incl. 80 Dedicated Host), 160 data transfer, 353 table-input cases, 178 group-service cases, UI defaults + seeded non-zero variants (random valid units, dropdowns, decimals) | |
| Save-time checks | the estimate about to be uploaded is re-priced against live prices (any snapshot ignored) and refused on any difference or load error; the stored copy is read back and re-priced; a stale `priced.json` and a reordered estimate were refused end to end before upload | `python tests/test_price.py` |
| Offline replay | 38 recorded cases (incl. EC2 On-Demand / SP / RI / Spot, data transfer, Aurora, DocumentDB) reproduce the calculator's numbers with no network | `python tests/test_determinism.py` |
| Repeatability | 25 runs in one process; 4 processes with different `PYTHONHASHSEED` write byte-identical files | same |
| Order independence | 5 shuffles, root vs nested groups: identical per-service results | same |
| Isolation | changed global decimal context, input not mutated, reproducible build | same |
| Semantics | toFixed ties, NaN min/max, tiers, unit conversions, displayIf, rollup, status | `python tests/test_price.py` |
| EC2 / data transfer / table rules | strategy maths, workload shapes, host Reserved rates, tier walks, most-common pricing, JS key order, cell defaults, loader failures — vs hand-computed values | `python tests/test_services.py` |

How the cases were captured: each batch of 50 services was written to a calculator.aws
tab's `sessionStorage` (`awspc-root-estimate-v1`), the page reloaded, and the
calculator's re-priced `serviceCost`/`status` read back once it stopped changing. The
calculator's results and the hashes of every input file at capture time are in
`tests/conformance/cases.json.gz`.

Bugs this testing found and fixed during the port: NaN handling in min/max (a hidden io2
input priced EBS at $3,544 instead of $8.00), global prices missing from regional entries
(Shield, CloudWatch, Route 53, QuickSight and others), list-valued `refer` keys, and the
process-wide decimal context leaking into rounding. An independent review against the bundle
then found paths the recorded cases don't reach; each is fixed with a regression test in
`tests/test_price.py`: decimal.js-light division/power/parsing, `toDecimalPlaces` without places,
`endOfTier: "-1"` as a string, JS `$&` replacement patterns, template-level displayAutomation
(`excludeRegion`, template `displayIf`, a trace shared across templates), the recompute's
price-map fallback rules, and a stale `priced.json` being accepted after the ids became stable.

Porting EC2, data transfer and tables, the live comparison found these calculator behaviours,
each now copied (none is documented anywhere): a table's utilization column is saved under the
key `"undefined"`; a table's exported cells reach `replace`/`concatenate` and `displayIf`
through a separate "dynamic values" map (RDS storage, SQL Server unbundled licensing); an
invalid table row is `inError`, not `readOnly`; data transfer prices a pair without its own
rate at the region's most common rate; the EC2 Savings Plans rate comes from a per-instance file.

**Estimates the calculator can't load at all.** The calculator fetches EC2 price lists once
per estimate. If that step throws, it drops the whole estimate and the link opens as an
empty "My Estimate" (seen live). `calc_price.py` replays that step for the estimate and
reports `loadErrors` (exit 1); `calc_save.py` refuses to upload. Known triggers: a Dedicated
Host Standard RI after a non-Standard Dedicated Host service with the same region, term and
payment (order matters: reversed, it loads); a Dedicated Host family without price data; an
EC2 service without `selectedOS`; an OS/region with no EC2 price data.

## Keeping it right

AWS changes prices (new files, same engine) and occasionally the calculator code.
`tests/check_conformance.py` exits 1 when a case differs while every input file is
unchanged (an engine bug), and 3 when inputs changed since capture (re-capture; the
engine may still be right). Re-run it after calculator releases.

## Enterprise notes

- Network: HTTPS to `d1qsjq9pzbk1k6.cloudfront.net` (definitions), `calculator.aws`
  (`/pricing/2.0/...` price files), `b0.p.awsstatic.com` (region list), and for saving
  `dnd5zrqcec4or.cloudfront.net` / `d3knqfixx3sbls.cloudfront.net`. curl honours
  `HTTPS_PROXY` and the system CA store.
- Air-gapped: record a snapshot where the internet is allowed, copy the folder, run with
  `CALC_SNAPSHOT` + `CALC_OFFLINE=1`. Pricing works offline; saving a link needs network: the save API,
  and the live price files, because `calc_save.py` re-prices the estimate against what AWS serves
  now before upload and again after (a snapshot can be older than the prices the link will show).
- Saved links are public to anyone holding the URL and can't be deleted. Treat
  `calc_save.py` as publishing; `--local-only` validates without uploading.
