"""
Recipe 15 — Bulk investor portfolios.

Pick a set of investors (capital allocators) and pull every one's portfolio.
Like every recipe, it prints CSV to the screen by default: one row per
investor and company (the Portfolio sheet below). -f json prints the same rows
as JSON, and -o writes either to a file. -f xlsx -o FILE.xlsx writes an Excel
workbook with three sheets:

    Investors  one row per investor: name, type, HQ, portfolio count, USD invested
    Portfolio  one row per investor and company: every field investments/ returns,
               plus the company's sector, industry, themes, HQ country and stage
    Overlap    companies held by two or more of the selected investors

Investors are chosen by filter in select_investors(). With no flags it uses
DEFAULT_FILTERS: investors headquartered in Singapore whose stated mandate
includes FinTech. Each selection flag (--country, --type, --techs, --themes,
--industries, --invests-in) replaces the default for its own field and keeps
the rest; --no-defaults drops them all.

How the flags combine: several values for one flag match any of them
(--country SGP IDN is HQ in Singapore or Indonesia); different flags must all
match (--country SGP --techs techs_fintech is HQ in Singapore and a FinTech
mandate). --search adds "name contains this text" on top, and
--startup-investors keeps only firms that hold at least one startup.

Valid values: ISO alpha-3 country codes for --country and --invests-in; keys
for --type, --techs and --themes; industry codes for --industries. List them
with
    python examples/reference_data.py --categories capital_allocator_types techs themes
    python examples/reference_data.py --type industries
    python examples/reference_data.py --type countries

To run it over investors you already track, replace select_investors()'s body
with a hard-coded list of UUIDs; see the comment inside it. There is no flag
for a UUID list or file.

Endpoints:
    POST capital-allocators/                   (select investors by filter)
    POST capital-allocators/                   (batch: name, type and HQ for up to
                                                1000 investors per call)
    GET  capital-allocators/{uuid}/investments/ (per investor: one row per company)
    GET  reference-data/?type=industries       (once: sector names)
    POST capital-receivers/                    (batch: sector/country for up to
                                                1000 companies per call)

Examples:
    python examples/bulk_portfolios.py                       # defaults: HQ SGP, FinTech; CSV to screen
    python examples/bulk_portfolios.py --country IDN         # FinTech investors in Indonesia
    python examples/bulk_portfolios.py --type ca_type_venture_capital_firm -n 25 -f xlsx -o out/sg_fintech_vcs.xlsx
    python examples/bulk_portfolios.py --no-defaults --country SGP --themes themes_payments -o out/portfolio.csv
    python examples/bulk_portfolios.py --no-defaults --country IDN --industries 10 --startup-investors -f json -o out/portfolio.json

-n is how many investors to pull (default 10), not a row cap: each investor
brings its whole portfolio. --sort picks which ones come first when more match
than -n allows; the default is the largest stated investment count. Other
useful fields: dry_powder, cheque_size_avg, target_allocation, display_name.
Prefix "-" for largest first and pass it with "=" (--sort=-dry_powder), or
argparse reads it as a flag. It orders the investor selection only; output
rows keep the order they were pulled in.

-f xlsx needs -o, since a workbook can't print to the screen, and -o FILE.xlsx
needs -f xlsx.

Note: total_invested_usd on investments/ counts primary investments only, and
is 0 (not null) when no amount is recorded. The Investors sheet reports how
many of each investor's rows are 0 so the total isn't read as complete.
"""

import sys
import time
from collections import defaultdict
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from api_client import AltClient, build_parser, emit, pick, run  # noqa: E402

# investments/ and the capital-receivers/ batch both cap a page at 1000 rows,
# and the batch takes at most 1000 UUIDs in one IN filter.
PAGE_SIZE = 1000
MAX_BATCH_UUIDS = 1000


class CountingClient(AltClient):
    """AltClient that counts data calls, so the run can report its cost."""

    calls = 0

    def get(self, *args, **kwargs):
        self.calls += 1
        return super().get(*args, **kwargs)

    def post(self, *args, **kwargs):
        self.calls += 1
        return super().post(*args, **kwargs)


# --------------------------------------------------------------------------- #
# 1. Choose the investors.
# --------------------------------------------------------------------------- #

# The selection used when no flag says otherwise: investors headquartered in
# Singapore whose stated mandate includes FinTech. Keys are POST
# capital-allocators/ filter fields; every value is a list, sent as an `in`.
# Each CLI flag below replaces the default for its own field and leaves the
# others in place; --no-defaults starts from an empty selection.
DEFAULT_FILTERS = {
    "headquarters_country_iso_alpha3": ["SGP"],
    "preferred_techs_keys": ["techs_fintech"],
}

# CLI flag (argparse dest) -> the filter field it sets.
FLAG_FIELDS = {
    # Annotation-backed: matches firms whose legal entity has this HQ.
    # Individual investors (people) have no HQ and never match.
    "country": "headquarters_country_iso_alpha3",
    "type": "types_keys",
    "techs": "preferred_techs_keys",
    "themes": "preferred_themes_keys",
    # Codes match down the tree: "10" also matches 1001 and 100101.
    "industries": "preferred_industries_codes",
    "invests_in": "preferred_countries_iso_alpha3",
}
COUNTRY_FIELDS = {"headquarters_country_iso_alpha3", "preferred_countries_iso_alpha3"}


def build_filters(args):
    """DEFAULT_FILTERS with each flag the user passed laid over it."""
    fields = {} if args.no_defaults else {k: list(v) for k, v in DEFAULT_FILTERS.items()}
    for dest, field in FLAG_FIELDS.items():
        value = getattr(args, dest)
        if value:
            fields[field] = value
    filters = [{"op": "in", "field": field,
                "value": [v.upper() for v in values] if field in COUNTRY_FIELDS else values}
               for field, values in fields.items()]
    if args.startup_investors:
        # The one filter on actual holdings. It is computed per request and is
        # much slower than the others (~15s on a country-wide query).
        filters.append({"op": "eq", "field": "has_startup_investments", "value": True})
    return filters


def select_investors(client, args):
    """Return the capital allocator UUIDs to pull, at most ``args.limit`` of them.

    This is the one place investors are chosen. To pull investors you already
    track instead of a filtered selection, replace the body with your list
    (these two are 500 Global and Wavemaker Group):

        def select_investors(client, args):
            return [
                "8847e71c-4c45-4778-8b97-a98f12e2db9d",
                "f80754f5-16c7-4aac-9cab-4149285c7220",
            ]

    Everything after this function works from UUIDs alone.

    The preferred_* fields are what a firm says it invests in (its stated
    mandate), not what its portfolio actually holds; nothing on the list
    endpoint filters on actual investments except has_startup_investments.
    """
    filters = build_filters(args)
    print(f"Investor filters: {filters or 'none'}", file=sys.stderr)

    # A page holds at most 1000 rows, so -n above that takes several pages. The
    # server ends every ordering in the firm's id, so offset pages never skip
    # or repeat a firm.
    params = {"ordering": args.sort, "offset": 0}
    if args.search:
        params["search"] = args.search
    uuids, count = [], 0
    while len(uuids) < args.limit:
        params["limit"] = min(PAGE_SIZE, args.limit - len(uuids))
        if filters:
            page = client.post("capital-allocators/", {"filters": {"all": filters}},
                               params=params)
        else:
            page = client.get("capital-allocators/", params=params)
        count = page.get("count") or 0
        results = page.get("results", [])
        uuids += [row["uuid"] for row in results]
        if not results or not page.get("next"):
            break
        params["offset"] += len(results)
    print(f"{count} investors match; pulling {len(uuids)}.", file=sys.stderr)
    return uuids[:args.limit]


# --------------------------------------------------------------------------- #
# 2. Pull each investor and its portfolio.
# --------------------------------------------------------------------------- #

def fetch_investors(client, uuids):
    """Name, type and HQ for every investor, keyed by UUID: one call per 1000.

    The list row carries legal_entity.headquarters, so no per-investor detail
    call is needed. A UUID missing from the result doesn't exist or isn't
    covered by your entitlements.
    """
    out = {}
    for start in range(0, len(uuids), MAX_BATCH_UUIDS):
        chunk = uuids[start:start + MAX_BATCH_UUIDS]
        body = {"filters": {"all": [{"op": "in", "field": "uuid", "value": chunk}]}}
        for row in client.paginate_post("capital-allocators/", body,
                                        params={"ordering": "uuid"}, page_size=PAGE_SIZE):
            out[row["uuid"]] = {
                "investor_name": row.get("display_name"),
                "investor_uuid": row["uuid"],
                # The firm behind the profile; profiles sharing it share a portfolio.
                "investor_entity_uuid": (pick(row, "legal_entity.uuid")
                                         or pick(row, "person.uuid") or row["uuid"]),
                "investor_type": "|".join(t.get("name") or "" for t in row.get("types") or []),
                "hq_country": pick(row, "legal_entity.headquarters.country_iso_alpha3"),
                "domicile_country": pick(row, "legal_entity.domicile_country.iso_alpha3"),
                "profile_type": row.get("profile_type_key"),
                "stated_count_of_investments": row.get("stated_count_of_investments"),
            }
    return out


def fetch_portfolio(client, uuid):
    """Every row of capital-allocators/{uuid}/investments/ (one row per company).

    The server builds the whole portfolio on every page request, so pull it in
    pages of 1000, the maximum, to keep the page count down.
    """
    return list(client.paginate(f"capital-allocators/{uuid}/investments/",
                                params={"ordering": "-total_invested_usd"},
                                page_size=PAGE_SIZE))


def pull_all(client, uuids):
    """Investor rows and portfolio rows. One failing investor doesn't stop the run.

    One firm can have several allocator profiles (e.g. an Equity "Fund Manager"
    and a Debt "Private Debt Firm" profile) on the same legal entity, and
    investments/ returns the legal entity's portfolio for each of them. The
    portfolio is pulled once per legal entity; a later profile of the same
    entity gets an Investors row with a note, not a second copy of the rows.
    """
    investors, portfolio = [], []
    known = fetch_investors(client, uuids)
    pulled = {}  # legal entity / person UUID -> name of the profile already pulled
    for i, uuid in enumerate(uuids, 1):
        info = known.get(uuid)
        if info is None:
            print(f"[{i}/{len(uuids)}] {uuid}: skipped — not found or not entitled",
                  file=sys.stderr)
            investors.append({"investor_uuid": uuid, "error": "not found or not entitled"})
            continue
        entity = info["investor_entity_uuid"]
        if entity in pulled:
            note = f"same legal entity as {pulled[entity]}; portfolio listed there"
            print(f"[{i}/{len(uuids)}] {info['investor_name']}: {note}", file=sys.stderr)
            investors.append({**info, "note": note})
            continue
        try:
            rows = fetch_portfolio(client, uuid)
        except requests.RequestException as exc:
            # HTTPError (404, 403, a 429 that outlasted the retry cap, ...) and
            # network errors. The message already carries the X-Request-ID.
            print(f"[{i}/{len(uuids)}] {uuid}: skipped — {exc}", file=sys.stderr)
            investors.append({**info, "error": str(exc)})
            continue
        pulled[entity] = f"{info['investor_name']} ({uuid})"
        print(f"[{i}/{len(uuids)}] {info['investor_name']}: {len(rows)} companies",
              file=sys.stderr)
        investors.append({
            **info,
            "portfolio_count": len(rows),
            "currently_held_count": sum(1 for r in rows if (r.get("shares_currently_held") or 0) > 0),
            "total_invested_usd": sum(r.get("total_invested_usd") or 0 for r in rows),
            "rows_without_usd_amount": sum(1 for r in rows if not r.get("total_invested_usd")),
            "error": None,
            "note": None,
        })
        for row in rows:
            portfolio.append({"investor_name": info["investor_name"],
                              "investor_uuid": uuid,
                              "investor_entity_uuid": entity, **row})
    return investors, portfolio


# --------------------------------------------------------------------------- #
# 3. Add company sector and country from one batch call per 1000 companies.
# --------------------------------------------------------------------------- #

def fetch_sector_names(client):
    """2-character sector code -> name, from one reference-data call.

    A company can be tagged at group or leaf level only (e.g. 0802 with no 08),
    so its sector is read off the first two characters of each code.
    """
    rows = client.get("reference-data/", params={"type": "industries"}).get("industries", [])
    return {r["code"]: r["description"] for r in rows if len(r["code"]) == 2}


def fetch_companies(client, cr_uuids):
    """Sector, industry, themes, HQ country and stage per capital receiver UUID."""
    if not cr_uuids:
        return {}
    sectors = fetch_sector_names(client)
    out = {}
    cr_uuids = sorted(cr_uuids)
    for start in range(0, len(cr_uuids), MAX_BATCH_UUIDS):
        chunk = cr_uuids[start:start + MAX_BATCH_UUIDS]
        body = {"filters": {"all": [{"op": "in", "field": "uuid", "value": chunk}]}}
        for co in client.paginate_post("capital-receivers/", body,
                                       params={"ordering": "uuid"}, page_size=PAGE_SIZE):
            industries = co.get("industries") or []
            # Industry codes are a tree: 2-char sector, 4-char group, 6-char leaf.
            # A company can be tagged at any mix of levels; report each sector
            # once, and the codes no other tag on the company refines.
            codes = [x["code"] for x in industries]
            leaves = [x for x in industries
                      if not any(c != x["code"] and c.startswith(x["code"]) for c in codes)]
            out[co["uuid"]] = {
                "company_hq_country": pick(co, "legal_entity.headquarters.country_iso_alpha3"),
                "company_sectors": "|".join(dict.fromkeys(
                    sectors.get(c[:2], c[:2]) for c in codes)),
                "company_industries": "|".join(f"{x['code']} {x['description']}"
                                               for x in leaves if len(x["code"]) > 2),
                "company_themes": "|".join(t.get("name") for t in co.get("themes") or []
                                           if t.get("name")),
                "company_latest_stage": pick(co, "funding.latest_investment_stage_name"),
            }
    return out


def overlap_rows(portfolio):
    """Companies held by two or more of the selected investors.

    Holders are counted by the firm behind each profile (investor_entity_uuid),
    not by name: two unrelated firms can share a display name.
    """
    by_company = defaultdict(list)
    for row in portfolio:
        key = row.get("legal_entity_uuid") or row.get("capital_receiver_uuid")
        if key:
            by_company[key].append(row)
    rows = []
    for rows_for_co in by_company.values():
        holders = {r["investor_entity_uuid"]: r.get("investor_name") or r["investor_uuid"]
                   for r in rows_for_co}
        if len(holders) < 2:
            continue
        first = rows_for_co[0]
        rows.append({
            "capital_receiver_name": first.get("capital_receiver_name"),
            "capital_receiver_uuid": first.get("capital_receiver_uuid"),
            "legal_entity_uuid": first.get("legal_entity_uuid"),
            "investor_count": len(holders),
            "investors": "|".join(sorted(holders.values())),
            "combined_invested_usd": sum(r.get("total_invested_usd") or 0 for r in rows_for_co),
            "company_hq_country": first.get("company_hq_country"),
            "company_sectors": first.get("company_sectors"),
        })
    rows.sort(key=lambda r: (-r["investor_count"], -r["combined_invested_usd"]))
    return rows


# --------------------------------------------------------------------------- #
# 4. Write the workbook.
# --------------------------------------------------------------------------- #

def write_xlsx(path, sheets):
    """Write {sheet name: list of flat dicts} to an .xlsx, one sheet each."""
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        columns = list(dict.fromkeys(k for r in rows for k in r)) or ["(no rows)"]
        ws.append(columns)
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for r in rows:
            # API text is data, not formulas: drop the control characters
            # openpyxl refuses (it would fail at save, after every API call),
            # and keep text starting with "=" a plain string.
            ws.append([ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v
                       for v in (r.get(c) for c in columns)])
            for cell in ws[ws.max_row]:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    cell.data_type = "s"
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for idx, col in enumerate(columns, 1):
            width = max([len(str(col))] + [len(str(r.get(col) or "")) for r in rows[:200]])
            ws.column_dimensions[get_column_letter(idx)].width = min(max(width + 2, 10), 50)
            if col.endswith("_usd"):
                for cell in ws.iter_cols(min_col=idx, max_col=idx, min_row=2):
                    for c in cell:
                        c.number_format = "#,##0"
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    print(f"Wrote {path} ({', '.join(f'{n}: {len(r)} rows' for n, r in sheets.items())})",
          file=sys.stderr)


def main():
    parser = build_parser("Pull many investors' portfolios: CSV/JSON rows, or an "
                          "Investors/Portfolio/Overlap workbook with -f xlsx -o FILE.",
                          default_limit=10, formats=("csv", "json", "xlsx"),
                          limit_help="how many investors to pull (each brings its "
                                     "whole portfolio, so this is not a row cap)",
                          sort_help="which investors come first when more match than "
                                    "-n: stated_count_of_investments, dry_powder, "
                                    "cheque_size_avg, display_name...; '-' for largest "
                                    "first, passed with '=' (--sort=-dry_powder)")
    parser.set_defaults(sort="-stated_count_of_investments")
    sel = parser.add_argument_group(
        "investor selection",
        "Defaults to DEFAULT_FILTERS (HQ SGP, stated FinTech mandate). Each flag "
        "replaces the default for its own field. Values within one flag match any "
        "of them; different flags must all match. List valid keys with "
        "reference_data.py --categories capital_allocator_types techs themes, "
        "industry codes with --type industries, country codes with --type countries")
    sel.add_argument("--no-defaults", action="store_true",
                     help="ignore DEFAULT_FILTERS; use only the flags given")
    sel.add_argument("--country", nargs="+", metavar="ISO3",
                     help="investor HQ country, ISO alpha-3 (e.g. SGP IDN)")
    sel.add_argument("--type", nargs="+", metavar="KEY",
                     help="investor type key, e.g. ca_type_venture_capital_firm")
    sel.add_argument("--techs", nargs="+", metavar="KEY",
                     help="stated tech preference, e.g. techs_fintech")
    sel.add_argument("--themes", nargs="+", metavar="KEY",
                     help="stated theme preference, e.g. themes_payments")
    sel.add_argument("--industries", nargs="+", metavar="CODE",
                     help="stated industry preference; a sector code covers its children")
    sel.add_argument("--invests-in", nargs="+", metavar="ISO3",
                     help="stated target-country preference, ISO alpha-3")
    sel.add_argument("--startup-investors", action="store_true",
                     help="only investors with at least one startup in their portfolio (slower)")
    sel.add_argument("--search", help="investor name contains this text (added to "
                                       "the filters, not a replacement for them)")
    args = parser.parse_args()
    if args.format == "xlsx" and not args.output:
        parser.error("-f xlsx writes a file; add -o, e.g. -o out/portfolios.xlsx")
    if args.format != "xlsx" and (args.output or "").lower().endswith(".xlsx"):
        parser.error(f"-o {args.output} needs -f xlsx; without it the file would hold "
                     f"{args.format.upper()} text")

    client = CountingClient()
    started = time.monotonic()

    uuids = select_investors(client, args)
    if not uuids:
        print("No investors matched.", file=sys.stderr)
        return

    investors, portfolio = pull_all(client, uuids)

    cr_uuids = {r["capital_receiver_uuid"] for r in portfolio if r.get("capital_receiver_uuid")}
    companies = fetch_companies(client, cr_uuids)
    for row in portfolio:
        row.update(companies.get(row.get("capital_receiver_uuid")) or {})

    elapsed = time.monotonic() - started
    failed = sum(1 for i in investors if i.get("error"))
    print(f"{len(investors)} investors ({failed} failed), {len(portfolio)} portfolio rows, "
          f"{client.calls} API calls in {elapsed:.0f}s.", file=sys.stderr)

    if args.format == "xlsx":
        write_xlsx(args.output, {
            "Investors": investors,
            "Portfolio": portfolio,
            "Overlap": overlap_rows(portfolio),
        })
    else:
        emit(portfolio, fmt=args.format, output=args.output, excel=True)


if __name__ == "__main__":
    run(main)
