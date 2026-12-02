# Cookbook

Recipe-style use cases for the **Alternatives Partner API (v3)**, grouped from simple to complex. Each entry lists what it does, why it's useful, the API recipe, and a ready-to-run script in [`examples/`](examples/).

Base URL: `https://api.altdmp.io/v3/partners/`. All money fields are USD-normalized (`_usd`). Full reference: https://docs.altdmp.io/

Every script imports the shared client in [`api_client.py`](api_client.py), which handles auth, token caching, paging, and rate-limit cooldowns. They all accept the same switches:

| Switch | Meaning |
| --- | --- |
| `-n, --limit` | max rows to fetch / return |
| `-s, --sort` | ordering field; prefix `-` for descending. Use `=`, e.g. `--sort=-latest_valuation_usd` |
| `-f, --format` | `csv` (default) or `json` |
| `-o, --output` | write to a file; without it, output prints to the screen |

> **Sorting.** Recipes backed by a list endpoint sort **server-side** by passing `ordering` as a query param, so `--sort` gives a true global top-N. Sub-resource lists (an allocator's investments, commitments, news, fund performance) sort server-side the same way. A few recipes still sort client-side because they rank on values computed per row (IRR in fund benchmarking, shared-company counts in the syndicate map, fund commitments split into one row per LP) or read from fixed-order routes (cap tables, a company's investors); there `--sort` orders only the fetched window, so raise `-n` to widen it.

Run everything from the repo root with the virtualenv active (see [README](README.md)).

---

## Simple recipes (single endpoint)

### 1. Company enrichment / CRM auto-fill
**What:** Look up a company by name or registration number; pull profile, funding, latest valuation, trading status, financials.
**Why:** Keep your deal CRM current without manual data entry.
**Script:** [`examples/enrich_company.py`](examples/enrich_company.py)

```python
client.get("capital-receivers/", params={"search": "shopback"})
# or by registration number:
client.get("capital-receivers/", params={"registration_number": "201411189G"})
# then the full detail (display_name lives under legal_entity):
client.get(f"capital-receivers/{uuid}/")   # funding, financials[], legal_entity
```

```bash
python examples/enrich_company.py shopback
python examples/enrich_company.py --reg 201411189G --format json
```

### 2. Live deal-flow sourcing
**What:** Find companies currently raising, filtered by theme and geography.
**Why:** Turn "who's in market right now" into a repeatable query.
**Script:** [`examples/sourcing_raising_now.py`](examples/sourcing_raising_now.py)

```python
client.post("capital-receivers/", {
    "filters": {"all": [
        {"op": "eq", "field": "is_raising_now", "value": True},
        {"op": "in", "field": "themes_keys", "value": ["themes_payments"]},
        {"op": "eq", "field": "headquarters_country_iso_alpha3", "value": "SGP"},
    ]},
}, params={"limit": 50, "ordering": "-latest_valuation_usd"})   # limit & ordering are query params; the body takes only `filters`
```

```bash
python examples/sourcing_raising_now.py --country SGP -n 25
python examples/sourcing_raising_now.py --themes themes_payments themes_digital_neo_banking
```

### 3. Competitor / co-investor portfolio pull
**What:** Pick any investor and pull their entire portfolio.
**Why:** See what rivals are backing and where they concentrate.
**Script:** [`examples/investor_portfolio.py`](examples/investor_portfolio.py)

```python
inv = client.get("capital-allocators/", params={"search": "Wavemaker"})["results"][0]
client.get(f"capital-allocators/{inv['uuid']}/investments/")
```

```bash
python examples/investor_portfolio.py Wavemaker -n 50
python examples/investor_portfolio.py "East Ventures" --sort=-total_invested_usd
```

### 4. Founder / director background check
**What:** Look up a person and see track record, roles, and prior-company associations.
**Why:** Lightweight diligence and reference-checking.
**Script:** [`examples/person_background.py`](examples/person_background.py)

```python
person = client.get("people/", params={"search": "Shanru"})["results"][0]
client.get(f"people/{person['uuid']}/roles/")        # filter by role client-side
client.get(f"people/{person['uuid']}/investments/")
```

```bash
python examples/person_background.py "Shanru Lai" --role founder
python examples/person_background.py "Henry Chan" --investments
```

> Search on the full name directly. Roles come back as a small per-person list, so `--role` filters them client-side — matching on either the role key or its display name.

### 5. Market-wide deal flow
**What:** Every funding round across the market inside a date window — no company list needed — ranked by date or by size.
**Why:** Answers "what closed last quarter, and what were the biggest rounds" in one query, instead of walking companies one at a time and discarding everything outside the window.
**Script:** [`examples/deal_flow.py`](examples/deal_flow.py)

```python
client.post("capital-receivers/deals/", {
    "filters": {"all": [
        {"op": "gte", "field": "date", "value": "2026-06-01"},
        {"op": "in",  "field": "deal_transaction_type_key", "value": ["seed"]},
    ]},
}, params={"limit": 200, "ordering": "-total_deal_size_usd"})
```

```bash
python examples/deal_flow.py --since 2026-06-01 -n 25
python examples/deal_flow.py --since 2026-06-01 --sort=-total_deal_size_usd --min-size 10000000
python examples/deal_flow.py --since 2026-01-01 --until 2026-03-31 --deal-type seed series_a
python examples/deal_flow.py --since 2026-06-01 --sort=-no_shares_sold -n 25
```

> **A market-wide query needs a date lower bound** — `eq`, `in`, `gt`, `gte` or `range`. An upper bound alone (`lte`) is rejected, so the result set is always bounded. To scope to companies you already hold instead, pass a `capital_receiver_uuid` IN filter (up to 1000 — see recipe 11).

> **Deal size comes in three fields.** `deal_size_usd` holds the round size when the deal's provenance is not Reported; `reported_deal_size_usd` holds it when it is. Exactly one of the pair is populated and the other is `null`. `total_deal_size_usd` is the same number without that split, so it is the one to filter, sort and read — sorting on `deal_size_usd` parks every Reported deal at the end of the result set.

> **Secondary share counts are on the row.** `no_shares_bought` and `no_shares_sold` total the shares in the deal's Secondary transactions that name a buyer or a seller. Both are `null` on a deal with no such transaction, so sorting on `-no_shares_sold` ranks deals by shares changing hands and parks primary-only rounds at the end — the same null-sorts-last behavior as `deal_size_usd`. Expect M&A and buyouts near the top, not only secondary rounds: an acquisition is recorded as Secondary transactions. Add `--deal-type` to narrow it.

> **Deal rows carry the company inline.** Each row has a nested `capital_receiver` block: `uuid` (the capital receiver profile UUID, the one `capital-receivers/{uuid}/` takes) plus `legal_entity` with its own `uuid`, `display_name` and `registration_numbers`. So a market-wide window is labelled from the one deals query — no per-company lookup to resolve names. The flat `capital_receiver_uuid` is still on every row for consumers already joining on it.

> **Deal rows carry their source documents.** `source_file_attachments` lists the documents a deal cites, each `{uuid, url, type: {name, key}, title}`, and is empty when it cites none. Partners only ever get customer-visible documents; internal-use ones are never returned. `url` is signed and expires after about an hour, so fetch the deal again for a fresh link rather than storing it.

> **Taxonomy filters take a key or a display name.** `deal_transaction_type_key`, `allocation_type_key`, `allocation_subtype_key` and `provenance_key` match the stable keys that the response and `reference-data` both carry. Their name-matching siblings (`deal_transaction_type`, `allocation_type`, …) are case-sensitive, so build against the keys.

---

## Medium recipes (multi-call, light analysis)

### 6. Thematic market map
**What:** Landscape of every company in a theme + geography + stage, with valuation and revenue, ranked.
**Why:** Underpins sector theses and competitive maps.
**Script:** [`examples/market_map.py`](examples/market_map.py)

```python
client.post("capital-receivers/", {
    "filters": {"all": [
        {"op": "in",  "field": "themes_keys", "value": ["themes_payments"]},
        {"op": "eq",  "field": "headquarters_country_iso_alpha3", "value": "SGP"},
        {"op": "gte", "field": "year_founded", "value": 2018},
    ]},
}, params={"limit": 1000})
```

```bash
python examples/market_map.py --themes themes_payments --country SGP -n 50
python examples/market_map.py --themes themes_ai_genai_ml --founded-after 2018
```

### 7. Cap table & ownership analysis for a target
**What:** For a company, pull who owns what, percentages, and (for managed cap tables) amounts invested.
**Why:** Core diligence input.
**Script:** [`examples/captable.py`](examples/captable.py)

```python
detail = client.get(f"capital-receivers/{uuid}/")
detail["captable_source"]["type"]              # "managed" or "snapshot" — check first
client.get(f"capital-receivers/{uuid}/captable/")
client.get(f"capital-receivers/{uuid}/investors/")   # managed only; snapshot -> HTTP 400
```

```bash
python examples/captable.py shopback
python examples/captable.py shopback --investors        # investor-centric aggregates
```

> **Check `captable_source.type` first.** `managed` = transaction-derived positions with amounts; `snapshot` = point-in-time percentages only, and `/investors/` returns HTTP 400. The script handles both and picks the right columns.

### 8. Fund benchmarking
**What:** Compare IRR/TVPI/DPI/RVPI across funds by vintage to benchmark a GP or screen funds.
**Why:** Directly relevant to PE — LP diligence and GP comparison.
**Script:** [`examples/fund_benchmark.py`](examples/fund_benchmark.py)

```python
funds = client.post("funds/", {
    "filters": {"all": [{"op": "gte", "field": "vintage_year", "value": 2016}]},
}, params={"limit": 20})
for f in funds["results"]:
    f["latest_fund_size"]                           # fund size, on the list row
    client.get(f"funds/{f['uuid']}/performance/")   # IRR/DPI/RVPI/TVPI per record
```

```bash
python examples/fund_benchmark.py --vintage-from 2016 --vintage-to 2020 --sort=-irr
```

> Performance metrics are **not** on the fund list — fetch them per fund. `net_multiple` is TVPI.

> **Fund size and fee terms are on the list row.** `GET`/`POST funds/` and `capital-allocators/{uuid}/funds/` return `latest_fund_size` (the newest AUM record, in the shape `funds/{uuid}/aum/` returns, or `null`) and `management_fee_percentage`, `carry_percentage`, `hurdle_percentage` and `gp_commitment_percentage`. Read them from the row instead of calling `/aum/` per fund. None of the five can be filtered or sorted on.

### 9. Co-investor / syndicate network mapping
**What:** Aggregate cap tables across a sector to see who co-invests with whom.
**Why:** Surfaces syndicate partners and competitive overlap.
**Script:** [`examples/syndicate_map.py`](examples/syndicate_map.py)

```python
# For each sourced company, pull its investors, then build a co-occurrence
# graph of investor pairs client-side.
for uuid in company_uuids:
    client.get(f"capital-receivers/{uuid}/investors/")
```

```bash
python examples/syndicate_map.py --themes themes_payments --companies 60
python examples/syndicate_map.py --themes themes_fintech --country SGP --min-shared 2
```

---

## Complex recipes (the PE-move differentiators)

### 10. PE buyout / target screening engine
**What:** Screen for mature, profitable, growing businesses by combining financial filters with a per-company profitability check.
**Why:** The headline use case for a VC moving into PE — shifts sourcing from fast-growth startups to cash-flowing, consolidation-ready businesses.
**Script:** [`examples/pe_screener.py`](examples/pe_screener.py)

```python
hits = client.post("capital-receivers/", {
    "filters": {"all": [
        {"op": "gte", "field": "latest_operating_revenue_usd", "value": 10_000_000},
        {"op": "gte", "field": "operating_revenue_growth_yoy_pct", "value": 0},
        {"op": "eq",  "field": "trading_status_name", "value": "Operating"},
    ]},
}, params={"limit": 200})
# Earnings are not directly filterable — confirm EBT > 0 per company:
for h in hits["results"]:
    client.get(f"capital-receivers/{h['uuid']}/financials/")
```

```bash
python examples/pe_screener.py --min-revenue 25000000 --min-growth 0 --country SGP --profitable-only
```

### 11. Portfolio / watchlist monitoring
**What:** Track owned and target companies for new rounds, valuation changes, financial updates, and news, and diff against the previous run.
**Why:** Replaces manual portfolio surveillance — schedule it and alert on deltas.
**Script:** [`examples/watchlist_monitor.py`](examples/watchlist_monitor.py)

```python
# One batch call reads every company's change watermark. aggregate_updated_at moves
# when the company or anything shown on it changes, so a company whose value (and
# deal signals) match the last run is not re-fetched at all.
client.post("capital-receivers/", {
    "filters": {"all": [{"op": "in", "field": "uuid", "value": watchlist}]},
}, params={"limit": 1000, "ordering": "uuid"})
# One batch call covers the whole watchlist's deal history; each row carries the
# company it belongs to, so group client-side by capital_receiver_uuid — and read
# the company's name off the row's nested capital_receiver block, not a second call.
client.post("capital-receivers/deals/", {
    "filters": {"all": [
        {"op": "in", "field": "capital_receiver_uuid", "value": watchlist},
    ]},
}, params={"limit": 200, "ordering": "-date"})
for uuid in may_have_changed:
    client.get(f"capital-receivers/{uuid}/financials/")
    client.get(f"capital-receivers/{uuid}/news/")
# The script snapshots these to a state file and reports what changed.
```

```bash
python examples/watchlist_monitor.py c16a0ffd-4dbb-4f7b-a9ca-a3a47f93be67 0e0b0078-15d1-4d9c-b84a-6a862890f306
python examples/watchlist_monitor.py --file watchlist.txt
```

### 12. LP / fundraising intelligence
**What:** Map fund/LP commitment relationships — the commitments into a fund, or the funds an LP backs.
**Why:** Useful as you scale a PE vehicle.
**Script:** [`examples/lp_intelligence.py`](examples/lp_intelligence.py)

```python
client.get(f"funds/{fund_uuid}/commitments/")            # LPs into a fund (transactions[].buyer)
client.get(f"capital-allocators/{lp_uuid}/commitments/") # funds a given LP backs (by name)
```

```bash
python examples/lp_intelligence.py --lp GIC
python examples/lp_intelligence.py --fund "Bain Capital Asia III"
```

> The fund-side feed now names the committing LPs: each commitment carries `transactions[]`, and each transaction's `buyer` is the LP (uuid, name, type). The `--fund` view expands these into one row per LP. The `--lp` view is the reverse lens — the funds a given LP backs. Only a firm's Commitment (LP) profile has commitments (its Equity or Debt profile returns an empty page), so `--lp` searches with the `preferred_allocation_type_key` filter set to `allocation_type_commitment` and prefers an exact name match.

### 13. Auditor / service-provider signal
**What:** Use auditor and professional-services links as a diligence and network cross-check.
**Why:** A quieter quality/credibility signal.
**Script:** [`examples/service_providers.py`](examples/service_providers.py)

```python
client.get("service-providers/", params={
    "service_type": "service_provider_type_audit", "search": "Deloitte"})
```

```bash
python examples/service_providers.py --search Deloitte
python examples/service_providers.py --service-type service_provider_type_audit -n 50
```

### 14. Incremental sync
**What:** Pull only the companies, investors, funds, people, or service providers that changed since the last run, and keep a high-water mark for the next one.
**Why:** Keeps a local copy current for a fraction of the requests a full re-fetch costs.
**Script:** [`examples/incremental_sync.py`](examples/incremental_sync.py)

```python
# aggregate_updated_at moves when the record or anything shown on it changes.
# Page by keyset on (aggregate_updated_at, uuid), never by offset: a record edited
# mid-pull jumps to the end and an offset walk would skip a row.
for record in client.paginate_changed("capital-receivers/", since="2026-09-24T00:00:00Z"):
    store[record["uuid"]] = record   # a record edited mid-pull comes round twice; the later copy wins
# Each page after the first asks for everything after the last row's (value, uuid):
# {"all": [{"op": "gte", "field": "aggregate_updated_at", "value": V},
#          {"any": [{"op": "gt", "field": "aggregate_updated_at", "value": V},
#                   {"op": "gt", "field": "uuid", "value": U}]}]}
# with params={"ordering": "aggregate_updated_at,uuid", "limit": 1000}
```

```bash
python examples/incremental_sync.py                    # companies changed since the last run
python examples/incremental_sync.py --entity funds --days 30
python examples/incremental_sync.py --since 2026-09-24T00:00:00Z --no-save
```

> Start each pull a few minutes before the last high-water mark (`--overlap`, default 5): two changes saved at nearly the same moment can become visible in the opposite order to their timestamps. The value can also move when only data the API does not show changed, and removals are never reported, so compare the UUIDs you hold against a full pull now and then. See [Incremental Sync](https://docs.altdmp.io/#incremental-sync).

### 15. Bulk investor portfolios
**What:** Pick a set of investors by filter, pull every one's portfolio, and see which companies they hold in common.
**Why:** Competitive and co-investor mapping across a whole peer group in one run, instead of one investor at a time (recipe 3).
**Script:** [`examples/bulk_portfolios.py`](examples/bulk_portfolios.py)

```python
# 1. Choose investors. With no flags the script uses DEFAULT_FILTERS: HQ in
#    Singapore and a stated FinTech mandate.
uuids = [r["uuid"] for r in client.post("capital-allocators/", {
    "filters": {"all": [
        {"op": "in", "field": "headquarters_country_iso_alpha3", "value": ["SGP"]},
        {"op": "in", "field": "preferred_techs_keys", "value": ["techs_fintech"]},
    ]},
}, params={"limit": 10, "ordering": "-stated_count_of_investments"})["results"]]
# 2. Name, type and HQ (legal_entity.headquarters) for every investor, 1000 per call,
#    so this also works when select_investors() returns a hard-coded list.
client.post("capital-allocators/", {
    "filters": {"all": [{"op": "in", "field": "uuid", "value": uuids}]},
}, params={"limit": 1000, "ordering": "uuid"})
# 3. Per investor: its portfolio, one row per company.
for uuid in uuids:
    client.paginate(f"capital-allocators/{uuid}/investments/", page_size=1000)
# 4. Sector, HQ country and stage for every company, 1000 per call.
client.post("capital-receivers/", {
    "filters": {"all": [{"op": "in", "field": "uuid", "value": company_uuids}]},
}, params={"limit": 1000, "ordering": "uuid"})
```

```bash
python examples/bulk_portfolios.py                                  # defaults, CSV to screen
python examples/bulk_portfolios.py --country IDN -o out/portfolio.csv
python examples/bulk_portfolios.py --type ca_type_venture_capital_firm -n 25 -f xlsx -o out/sg_fintech_vcs.xlsx
python examples/bulk_portfolios.py --no-defaults --country SGP --themes themes_payments
python examples/bulk_portfolios.py --country SGP IDN -n 50 --sort=-dry_powder -f xlsx -o out/sea_fintech.xlsx
```

> **Output.** CSV or JSON is the Portfolio table: one row per investor and company, with every field `investments/` returns plus the company's sectors, industries, themes, HQ country and latest stage. `-f xlsx -o FILE.xlsx` adds two sheets: Investors (one row per investor, with portfolio count and USD invested) and Overlap (companies two or more of the investors hold). `-n` caps the number of investors, not rows. Investors that produced no Portfolio rows (not found, failed, or a second profile of a firm already pulled) appear only in the xlsx Investors sheet and in the progress lines on stderr, not in the CSV or JSON.

> **Defaults and overrides.** Each selection flag (`--country`, `--type`, `--techs`, `--themes`, `--industries`, `--invests-in`) replaces the default for its own field and keeps the rest; `--no-defaults` drops them all. Several values for one flag match any of them (`--country SGP IDN`); different flags must all match. `--search` adds "name contains this text" on top of the filters. `--startup-investors` adds `has_startup_investments`, the only filter on what a firm actually holds. It is much slower than the others. The `preferred_*` fields are a firm's stated mandate, not its portfolio. List valid keys with `reference_data.py --categories capital_allocator_types techs themes`, industry codes with `--type industries` and country codes with `--type countries`.

> **How many, and which first.** `-n` is how many investors to pull (default 10); each brings its whole portfolio. When more investors match than `-n`, `--sort` decides which are kept: the default is `-stated_count_of_investments`, and `dry_powder`, `cheque_size_avg`, `target_allocation` and `display_name` also work. Pass a descending sort with `=`, as in `--sort=-dry_powder`. It orders the investor selection only, not the output rows.

> **One firm, several profiles.** A firm can have more than one allocator profile on the same legal entity, such as an Equity "Fund Manager" and a Debt "Private Debt Firm" profile, and `investments/` returns the same portfolio for each. The script pulls each legal entity's portfolio once; any later profile of that entity gets an Investors row with a `note` pointing to the one that holds the rows.

> **Use your own list of investors.** Investor selection lives in one function, `select_investors()`, which returns UUIDs. Replace its body to run over investors you already track:
> ```python
> def select_investors(client, args):
>     return ["8847e71c-4c45-4778-8b97-a98f12e2db9d",   # 500 Global
>             "f80754f5-16c7-4aac-9cab-4149285c7220"]   # Wavemaker Group
> ```

> **Read `total_invested_usd` with care.** It counts primary investments only and is `0`, not `null`, when no amount is recorded, so a sum understates what a firm invested. The Investors sheet counts each firm's rows with no amount in `rows_without_usd_amount`. `investments/` is one row per company, not per round: it has no round type, round date, ticket size per round, or lead flag.

### 16. Contacts at a list of investors or companies
**What:** Give it a list of investor or company names (or UUIDs) and get one row per person and role there: role type, title, dates, whether it's current, email and LinkedIn URL.
**Why:** Turns a shortlist into a contacts sheet you can filter in Excel, with no call per person.
**Script:** [`examples/org_contacts.py`](examples/org_contacts.py)

```python
# Names are resolved with search (UUIDs skip this step):
client.get("capital-allocators/", params={"search": "East Ventures", "limit": 100})
# Then everyone at up to 1000 organizations in one call. Each row carries the
# person's name and the organization's capital_allocator_uuids / capital_receiver_uuid,
# so rows match back to the UUIDs you sent.
client.post("people/roles/", {
    "filters": {"all": [
        {"op": "in", "field": "capital_allocator_uuid", "value": allocator_uuids},
        {"op": "in", "field": "role_type_key", "value": ["person_association_employee"]},  # optional
    ]},
}, params={"limit": 1000})
```

```bash
python examples/org_contacts.py "East Ventures" "500 Global"
python examples/org_contacts.py --file investors.txt -o out/contacts.csv
python examples/org_contacts.py --file investors.txt --current-only --role employee -o out/team.csv
python examples/org_contacts.py --type receivers Carousell --format json
```

> **Columns.** `organization_name`; `capital_allocator_uuid` (or `capital_receiver_uuid` with `--type receivers`), the profile UUID the input resolved to (a firm with several investor profiles lists each, separated by `|`); `legal_entity_uuid`, the company or firm behind it; `input`, the line it came from; then `person_name`, `person_uuid`, `role_type`, `title`, `start_date`, `end_date`, `is_current`, `email` and `linkedin_url`.

> **Input.** `--file` takes one name or UUID per line. A `.csv` file uses its first column, so quote a name that contains a comma; any other file uses each whole line, so "Sequoia Capital India, LLC" stays one name. A header row and `#` lines are skipped. `--type receivers` looks up companies instead of investors. One run handles one type, so run it twice for both. A UUID must be of the chosen type (a capital allocator UUID, or a capital receiver UUID with `--type receivers`); a legal entity UUID, or one of the other type, returns no rows and is listed under "No people found" rather than raising an error. See [`examples/sample_orgs.txt`](examples/sample_orgs.txt).

> **Name matching is reported, never silent.** Search is a "contains" match that isn't ranked, so the script pages through up to 500 matches per name until it finds one whose name matches exactly (any case). Several investor profiles of the same firm count as one firm, and roles are fetched for all of them. A name with no exact match is used only if the search found exactly one organization, and is flagged `[partial match: check it]`. Names with no match, or several, are listed on stderr with their candidates and left out. Each resolved name prints its UUID: store those to skip the search next time.

> **Filters.** `--role` takes a role type key or name: Director, Employee or Founder. `--current-only` keeps roles with no end date; the endpoint can't filter on end date, so the script drops past roles itself. `-n` caps rows (no cap by default).

> **Opens in Excel.** A CSV written with `-o` starts with a UTF-8 byte-order mark, so names with accents or non-Latin scripts show correctly when you double-click the file.

---

## Helper — reference data

Discover the valid filter keys (theme keys, deal types, service types, countries, …) used by the recipes above.
**Script:** [`examples/reference_data.py`](examples/reference_data.py)

```bash
python examples/reference_data.py --categories themes
python examples/reference_data.py --categories themes service_types allocation_deal_types
python examples/reference_data.py --type countries
python examples/reference_data.py --type industries   # sector / group / leaf codes for the industry filters
```

---

## Best practices

- **Cache the token.** Bearer tokens from `POST /v3/token/issue/` last 24h — reuse, don't re-issue per call. `AltClient` does this for you.
- **Wrap filters in a boolean group.** POST bodies need `{"filters": {"all": [...]}}` (or `any` / `not`) — a bare `{"op", "field", "value"}` is rejected. Operators: `eq`, `ne`, `in`, `nin`, `contains`, `gt`, `gte`, `lt`, `lte`, `range`, `isnull`.
- **Industry codes match down the tree, never up.** `industries_codes` (capital receivers) and `preferred_industries_codes` (capital allocators, funds) take 2-character sector, 4-character group and 6-character leaf codes, each starting with its parent's. A code matches itself and everything beneath it: `"16"` returns records tagged `16`, `1601` or any `16xxxx`. It never matches a parent: `"160101"` skips a record tagged only `16`, because that record isn't classified down to hospitals. Sending every child of a node is the same as sending the node, so send the parent code when you mean the whole branch. `eq`, `in` and `contains` all work this way on whole codes (`"1001"` never matches `041001`), and `ne`, `nin` and `ncontains` are their exact complement. Until 0.49 these fields matched flat, so a saved industry filter now returns more rows for a parent code and fewer for a `contains` that relied on substring matching. List the codes with `reference_data.py --type industries`.
- **`limit`/`offset`/`ordering` are query params, even for POST.** The JSON body accepts **only** `filters`; sending any other top-level key returns HTTP 400.
- **Sort server-side where you can.** Pass `ordering` as a query param on list endpoints for a true global top-N; an invalid field returns a 400 listing the valid ones. This holds for sub-resource lists too (an allocator's investments and commitments, a fund's commitments and performance, news). Fixed-order routes — cap tables, `financials/`, a company's `investors/`, a person's `roles/`, `reference-data/`, and the batch `aum/`, `performance/`, `news/`, `roles/`, `financials/` and `deal-share-types/` routes — return 400 for any `ordering`, so leave it off there. Fall back to client-side sorting only for rankings the API can't do: values computed per row (IRR, co-investment counts) or rows from a fixed-order route.
- **Sync incrementally on `aggregate_updated_at`.** Filter the list endpoints on it from just before your last run and page by keyset on `(aggregate_updated_at, uuid)` rather than by offset, as recipe 14 and `AltClient.paginate_changed()` do. `last_updated_at` is deprecated: it covers only the profile and its legal entity, and cannot be filtered.
- **Use the batch endpoints instead of a per-company loop.** `POST capital-receivers/deals/` takes a `capital_receiver_uuid` IN filter of up to 1000 UUIDs and returns rows that each carry that UUID, so one paginated call replaces one call per company. Those rows also carry the company inline under `capital_receiver` (name and registration numbers), so there is no name-resolution pass afterwards. A `date` filter alone is also valid there — that is the market-wide query in recipe 5.
- **Bootstrap reference data.** Cache `GET /reference-data/?type=enums` to get valid filter keys (theme keys, stages, etc.). See the helper above.
- **Check `captable_source.type`** before reading cap tables (`managed` vs `snapshot`).
- **Store UUIDs.** There are no integer IDs and no v2→v3 ID mapping.
- **Wait out a `429` for exactly as long as the API asks.** The response carries `Retry-After` in seconds — the time until the rolling window frees capacity — mirrored in the body as `retry_after_seconds`, alongside the `scope` and `dimension` that were limited (e.g. `scope=token.issue, dimension=ip`). `AltClient` sleeps for that and retries; a fixed backoff that fires early just consumes another slot. Token issuance has its own scope, so a job that starts a fresh process per entity hits it long before any data call does.
- **Quote `X-Request-ID` when reporting a problem.** Every response carries it, and it is the ID support uses to find that exact call in the API's logs. `AltClient` appends it to the message of every error it raises.
- **Handle the other errors:** `403` = subscription/entitlement gap (not a bug), `401` = bad or expired token, `400` = bad filter (e.g. `/investors/` on a snapshot company).
- **Money is USD-normalized** (`_usd` suffix) — no client-side FX.
