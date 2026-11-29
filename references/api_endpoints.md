# API Endpoints

Taken from the calculator's own `config.js` (calculator.aws). All are public
CloudFront endpoints; the scripts call them through `curl`.

| Purpose | Method + URL |
|---|---|
| Service catalog | `GET https://d1qsjq9pzbk1k6.cloudfront.net/manifest/en_US.json` |
| Service definition | `GET https://d1qsjq9pzbk1k6.cloudfront.net/data/{serviceCode}/en_US.json` |
| Regions per service | `GET https://d1qsjq9pzbk1k6.cloudfront.net/data/{serviceCode}/regionList/publish.json` (`inclusionList`) |
| Save estimate | `POST https://dnd5zrqcec4or.cloudfront.net/Prod/v2/saveAs` |
| Load saved estimate | `GET https://d3knqfixx3sbls.cloudfront.net/{savedKey}` |
| View in browser | `https://calculator.aws/#/estimate?id={savedKey}` |
| Table pricing combinations | `GET https://calculator.aws/pricing/2.0/meteredUnitMaps/{dir}/USD/current/{mapping}/{Location}/primary-selector-aggregations.json` (gzip) |
| Price file (per mapping) | `GET https://calculator.aws/` + `mappingDefinitionURL` with `[currency]` = `USD` (`calc_price.py`) |
| Region list | `GET https://b0.p.awsstatic.com/locations/1.0/aws/current/locations.json` (code → pricing name, e.g. `eu-west-1` → `EU (Ireland)`) |
| EC2 instance prices | `GET https://calculator.aws/pricing/2.0/meteredUnitMaps/ec2/USD/current/ec2-calc/{Location}/primary-selector-aggregations.json`, then `.../{TermType}/{Tenancy}/{Operating System}/{Pre Installed S/W}/{License Model}[/{Lease}/{Purchase}/{Offering}]/{Current Generation}/index.json` |
| EC2 Savings Plans rates | `GET https://b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/computesavingsplan/USD/current/compute-instance-savings-plan-ec2-calc/{instance type}/{Location}/{Operating System}/{Pre Installed S/W}/{Tenancy}/index.json` |
| Table (PLC 2.0) metadata | `GET https://calculator.aws/` + a `.../metadata.json` `mappingDefinitionURL` (manifest, selectors, locations) |
| Table prices | `GET https://calculator.aws/pricing/2.0/meteredUnitMaps/{serviceId}/USD/current/{source}/{Location}/primary-selector-aggregations.json`, then `.../{selector values...}/index.json` (encodeURI, `+` as `%2B`) |

Hosts to allow through a proxy: `d1qsjq9pzbk1k6.cloudfront.net`, `calculator.aws`,
`b0.p.awsstatic.com`, and for saving `dnd5zrqcec4or.cloudfront.net`, `d3knqfixx3sbls.cloudfront.net`.

## EC2, data transfer and table pricing (what calc_price.py reads)

- **EC2**: the On-Demand and Reserved rates per instance type come from the `ec2-calc`
  index files for the saved OS (`linux` → `Linux`/`NA`, `windows-std` → `Windows`/`SQL Std`,
  ...) and tenancy; Reserved files only for the saved term and payment. Savings Plans use the
  per-instance file above (`"ComputeSavingsPlans 1 year No Upfront"` etc.).
- **Data transfer** (`dataTransferV2`): the regional `datatransfer-calc.json` entries
  (`DataTransfer External Outbound ...`, `InterRegion Outbound to ...`, `IntraRegion`) become
  tier tables per (source, destination); a pair without its own price uses the region's
  most common one; intra-region is billed both ways. Saved entries:
  `{"entryType", "value", "unit": "gb_month"|"tb_month", "toRegion"|"fromRegion"}`, with
  `"External"` for the internet and `"External-5G-Carrier"` for carrier.
- **Tables** (`columnFormIPM`): the saved row picks an aggregation entry (exact, else
  best match; a best match that changes a chosen value is "Invalid Selection" = `inError`),
  then its `index.json` units are filtered by the row and priced as Reserved / Savings Plan
  / Hourly / Monthly. A cell without `selectorId` (utilization) is saved under `"undefined"`.

## Price files

`{"manifest": {"hawkFilePublicationDate", ...}, "regions": {"<Location>": {"<metered unit>":
{"price": "<string>"}}}}`. Entries under `Any`, `any`, `""`, `all`, `All`, `All regions` are
global: the calculator merges them into every regional entry (regional prices win).
Services with `disableRegionSupport` fall back to the global entry.

Unknown service codes return **403** (S3 AccessDenied XML), not 404.

## Manifest

`{"awsServices": [{"serviceCode", "name", "isActive": "true"|"false",
"disableConfigure", "templates", "searchKeywords", ...}]}`. Only services with
`isActive == "true"` load in the calculator. The manifest's `regions` field is
not a complete region list; use the regionList endpoint.

## Service definition

- `version`: current definition version (the builder copies it)
- `templates[]`: `{id, title, cards[]}`. `id` is the `estimateFor` value.
  `cards[].inputSection.components[]` are the inputs, `cards[].mathsSection`
  the formulas the calculator evaluates.
- Group services (`subType: "subServiceSelector"`, e.g. S3, DynamoDB):
  `templates` is a list of sub-service codes and `templateId` is the group's
  `estimateFor`.
- `mappingDefinitions[]`: price files the calculator loads, relative to
  calculator.aws (`pricing/2.0/meteredUnitMaps/...`). For `PLC_2.0` mappings
  (`.../{mapping}/metadata.json`), the sibling
  `{Location}/primary-selector-aggregations.json` lists every column combination
  a `columnFormIPM` table can be priced with, e.g. `{"Compute Family": "m5.large",
  "vCPU": "2", ...}`. `{Location}` is the pricing region name, URL-encoded:
  `US East (N. Virginia)`, `EU (Ireland)` (not "Europe"), `AWS GovCloud (US)`.

## In-progress estimate (browser)

The calculator keeps the estimate being edited in the tab's `sessionStorage`,
key `awspc-root-estimate-v1`, value `{"estimate": <estimate shape below>}`.
Writing it and reloading `https://calculator.aws/#/estimate` opens it editable
and prices every service (status, cost and `configSummary` are written back to
the same key; `status` is `"priceUpdated"` when the stored `serviceCost` object
differed, even by an extra `"upfront": 0`). Switching a tab to `#/estimate` first
stores a fresh empty estimate, so write the key again after the switch.
`calc_build.py --js` generates that snippet. Nothing leaves the browser until
someone clicks Share.

## Save API

Request headers: `Content-Type: application/json`, `Origin:
https://calculator.aws`, `Referer: https://calculator.aws/`. Body: the estimate.

Response: `{"statusCode": 201, "body": "{\"message\": \"...\", \"savedKey\": \"<40 hex>\"}"}`
(200 before 2026-11; `calc_save.py` accepts any 2xx with a `savedKey`).
`body` is a JSON string. Saved estimates are public to anyone with the key,
immutable, and (as of 2026-11) do not expire.

## Estimate shape

```json
{
  "name": "...",
  "services": {},
  "groups": {
    "grp-<uuid>": {
      "name": "...",
      "services": {
        "<serviceCode>-<uuid>": {
          "serviceCode": "...", "region": "us-east-1", "estimateFor": "<template id>",
          "version": "<definition version>", "description": null,
          "calculationComponents": {"<component id>": {"value": "...", "unit": "..."}},
          "serviceCost": {"monthly": 0, "upfront": 0},
          "serviceName": "...", "regionName": "...", "configSummary": "..."
        }
      },
      "groups": {}, "groupSubtotal": {}, "totalCost": {"monthly": 0, "upfront": 0}
    }
  },
  "groupSubtotal": {}, "totalCost": {"monthly": 0, "upfront": 0}, "support": {},
  "metaData": {"locale": "en_US", "currency": "USD", "createdOn": "...", "source": "calculator-platform"}
}
```

A group service entry replaces `calculationComponents` with
`"subServices": [<service entries>]` and uses the group's `templateId` as
`estimateFor`. The stored copy comes back identical, plus
`metaData.estimateId`.

## Saved value shapes by input type

From the calculator's load ("rehydrate") code:

| subType | Saved entry |
|---|---|
| numericInput, percentInput | `{"value": "<number>"}` (percent: 0-100) |
| fileSize | `{"value": "<n>", "unit": "<size>\|<freq>"}`, freq `NA` when the input has no frequency list |
| frequency | `{"value": "<n>", "unit": "<option id>"}` (e.g. `perMonth`) |
| throughput | `{"value": "<n>", "unit": "<option value>"}` (e.g. `mbps`) |
| durationInput | `{"value": "<n>", "unit": "<option value>"}` (e.g. `hr`, `hours`) |
| dropdown | `{"value": "<option id>"}` (string, exact) |
| radioTiles | `{"value": "<option value>"}` |
| checkbox | `{"value": true}` |
| dataTransferV2 | `{"value": [{"entryType": "INBOUND"\|"OUTBOUND"\|"INTRA_REGION", "value": "<n>", "unit": "...", "fromRegion"/"toRegion": "..."}]}` |
| columnFormIPM | `{"value": [{"<selectorId>": {"value": "..."}, ...}]}` (one row); a utilization column has no selectorId and is saved as `"undefined": {"value": {"unit": "100", "selectedId": "%Utilized/Month"}}` |
| ec2AdvPricingStrategyV2 | on-demand `{"selectedOption": "on-demand", "utilizationValue": "100", "utilizationUnit": "%Utilized/Month"}`; commitments `{"selectedOption", "term": "1 Year"\|"3 Year", "upfrontPayment": "None"\|"Partial"\|"All", "model"}`; spot `{"selectedOption": "spot", "spotDiscountPercentage": "60"}` |
