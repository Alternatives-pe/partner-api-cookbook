"""
Recipe 16 — Export the people at a list of investors or companies.

Give it organization names or UUIDs and get one row per role: who works there
(or did), their role type and title, dates, and their email and LinkedIn URL.
Open the CSV in Excel to filter out junior people and click through to
LinkedIn.

Endpoints:
    GET  capital-allocators/?search=...   (resolve investor names; UUIDs skip this)
    GET  capital-receivers/?search=...    (resolve company names, with --type receivers)
    GET  reference-data/?type=enums       (once, only with --role: valid role types)
    POST people/roles/                    (everyone at up to 1000 organizations per call)

Examples:
    python examples/org_contacts.py "East Ventures" "500 Global"
    python examples/org_contacts.py --file investors.txt -o out/contacts.csv
    python examples/org_contacts.py --file investors.txt --current-only --role director -o out/directors.csv
    python examples/org_contacts.py --type receivers Carousell --format json
    python examples/org_contacts.py 8847e71c-4c45-4778-8b97-a98f12e2db9d

--file takes one organization per line. A .csv file uses its first column
(quote names that contain a comma); any other file uses each whole line. A
header row and lines starting with # are skipped. Every input is
reported on stderr: what each name resolved to, and any name that matched
nothing or more than one organization, so you can fix it and rerun. Store the
UUIDs it prints to skip the name search next time.

--type picks what the inputs are: allocators (investors, the default) or
receivers (companies). One run handles one type; for both, run it twice with
different -o files. A UUID must be of the chosen type: a capital allocator
UUID, or with --type receivers a capital receiver UUID. A legal entity UUID,
or a UUID of the other type, isn't an error; it returns no rows and is listed
under "No people found". The UUID column is named capital_allocator_uuid or
capital_receiver_uuid to match.

A CSV written with -o opens cleanly in Excel, names with accents included.
-n caps the number of rows (default: no cap).
"""

import csv
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from api_client import AltClient, build_parser, emit, pick, sort_records, run  # noqa: E402

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)

# POST people/roles/ takes at most 1000 organization UUIDs per request.
MAX_BATCH_UUIDS = 1000
# How many search matches to read per name. Search is a "contains" match and
# isn't ranked, so a short name ("GIC") can match dozens of firms; the exact
# match has to be found among them.
SEARCH_LIMIT = 100
SEARCH_MAX = 500  # stop paging a name's search after this many results

TYPES = {
    # --type: (search endpoint, roles filter field, organization field on each role
    #          row that holds the profile UUIDs, name path on a search row)
    "allocators": ("capital-allocators/", "capital_allocator_uuid",
                   "capital_allocator_uuids", "display_name"),
    "receivers": ("capital-receivers/", "capital_receiver_uuid",
                  "capital_receiver_uuid", "legal_entity.display_name"),
}

HEADER_WORDS = {"name", "names", "uuid", "uuids", "organization", "organisation",
                "investor", "investors", "company", "companies"}


def read_inputs(args):
    """Organization names and UUIDs from the command line and --file, in order.

    A .csv file is read as CSV and its first column used, so a name with a
    comma must be quoted there. Any other file is read one whole line per
    organization, so "Sequoia Capital India, LLC" stays one name.
    """
    items = list(args.orgs)
    if args.file:
        with open(args.file, newline="", encoding="utf-8-sig") as fh:
            if args.file.lower().endswith(".csv"):
                values = [row[0].strip() if row else "" for row in csv.reader(fh)]
            else:
                values = [line.strip() for line in fh]
        first = True
        for value in values:
            if not value or value.startswith("#"):
                continue
            # A header is the first value kept, wherever it sits in the file.
            if first and value.lower() in HEADER_WORDS:
                first = False
                continue
            first = False
            items.append(value)
    return list(dict.fromkeys(items))  # drop repeats, keep order


def search(client, endpoint, item, name_path):
    """Search results for a name, paging on until an exact match turns up.

    Search is a "contains" match and isn't ranked, so a short name can have
    its exact match far down the list. Reads at most SEARCH_MAX results.
    """
    rows, count, offset = [], 0, 0
    while offset < SEARCH_MAX:
        page = client.get(endpoint, params={"search": item, "limit": SEARCH_LIMIT,
                                            "offset": offset})
        count = page.get("count") or 0
        rows += page.get("results", [])
        if any((pick(r, name_path) or "").strip().lower() == item.lower() for r in rows):
            break
        if not page.get("next"):
            break
        offset += SEARCH_LIMIT
    return rows, count


def resolve(client, inputs, kind):
    """Map each input to its organization's profile UUIDs, or report why it can't be.

    Returns {input: [uuid, ...]} for the resolved ones. A name resolves when
    exactly one firm has that exact name (case-insensitive). Several profiles
    of the same firm (e.g. its Equity and Debt investor profiles) count as one
    firm, and all of them are kept: a role can point at one profile rather
    than the firm's legal entity. Failing that, a search with a single result
    is used and reported as a partial match. Everything else is reported and
    left out.
    """
    endpoint, _, _, name_path = TYPES[kind]
    resolved = {}
    for item in inputs:
        if UUID_RE.match(item):
            print(f"  {item}: UUID, used as given", file=sys.stderr)
            resolved[item] = [item.lower()]
            continue
        rows, count = search(client, endpoint, item, name_path)
        exact = [r for r in rows if (pick(r, name_path) or "").strip().lower() == item.lower()]
        firms = {}
        for r in exact:
            # One firm can have several investor profiles on the same legal entity.
            firms.setdefault(pick(r, "legal_entity.uuid") or r["uuid"], r)
        if len(firms) == 1:
            profiles = [r["uuid"] for r in exact]
            print(f"  '{item}' -> {pick(exact[0], name_path)} ({', '.join(profiles)})",
                  file=sys.stderr)
        elif not exact and count == 1:
            profiles = [rows[0]["uuid"]]
            print(f"  '{item}' -> {pick(rows[0], name_path)} ({profiles[0]}) "
                  f"[partial match: check it]", file=sys.stderr)
        else:
            candidates = exact or rows
            total = len(firms) if exact else count
            if total == 0:
                print(f"  '{item}': NO MATCH", file=sys.stderr)
            else:
                shown = "; ".join(f"{pick(r, name_path)} ({r['uuid']})" for r in candidates[:5])
                more = f"; +{total - 5} more" if total > 5 else ""
                print(f"  '{item}': AMBIGUOUS, {total} matches: {shown}{more}",
                      file=sys.stderr)
            continue
        resolved[item] = profiles
    return resolved


def role_filter(client, role):
    """A role type key, or a role type name (any case), as a filter clause."""
    types = client.get("reference-data/", params={"type": "enums"})["enums"]["person_role_types"]
    for t in types:
        if role.lower() in (t["key"].lower(), t["name"].lower(),
                            t["key"].lower().removeprefix("person_association_")):
            return {"op": "in", "field": "role_type_key", "value": [t["key"]]}
    valid = ", ".join(f"{t['name']} ({t['key']})" for t in types)
    raise SystemExit(f"Unknown --role '{role}'. Valid role types: {valid}")


def fetch_roles(client, uuids, kind, extra_filters):
    """Every role at these organizations, in batches of up to 1000 UUIDs."""
    _, field, _, _ = TYPES[kind]
    rows = []
    for start in range(0, len(uuids), MAX_BATCH_UUIDS):
        chunk = uuids[start:start + MAX_BATCH_UUIDS]
        body = {"filters": {"all": [{"op": "in", "field": field, "value": chunk},
                                    *extra_filters]}}
        # The route returns rows in a fixed order (it rejects `ordering`), so
        # offset pages are stable.
        rows += list(client.paginate_post("people/roles/", body, page_size=1000))
    return rows


def to_rows(roles, resolved, kind):
    """One output row per role, labeled with the input(s) it came from.

    Returns the rows and, for each row, the set of inputs it matched.
    """
    _, filter_field, org_field, _ = TYPES[kind]
    by_uuid = {}
    for item, profiles in resolved.items():
        for uuid in profiles:
            by_uuid.setdefault(uuid, []).append(item)
    out, row_inputs = [], []
    for role in roles:
        org = role.get("organization") or {}
        profile_uuids = org.get(org_field) or []
        if isinstance(profile_uuids, str):
            profile_uuids = [profile_uuids]
        matched = [u for u in profile_uuids if u in by_uuid]
        inputs = list(dict.fromkeys(i for u in matched for i in by_uuid[u]))
        row_inputs.append(set(inputs))
        # The role points at a legal entity (org uuid) or, for some investors, at
        # the allocator profile itself (its legal entity is nested).
        legal_entity_uuid = (org.get("uuid") if org.get("profile_type") == "legalentity"
                             else pick(org, "legal_entity.uuid"))
        out.append({
            "organization_name": org.get("display_name"),
            # capital_allocator_uuid or capital_receiver_uuid: the profile UUID(s)
            # the input resolved to, as capital-allocators/{uuid}/ or
            # capital-receivers/{uuid}/ takes them. A firm with several investor
            # profiles lists each, separated by "|".
            filter_field: "|".join(matched) or None,
            "legal_entity_uuid": legal_entity_uuid,
            "input": "|".join(inputs),
            "person_name": role.get("person_display_name"),
            "person_uuid": role.get("person_uuid"),
            "role_type": pick(role, "role_type.name"),
            "title": role.get("title"),
            "start_date": role.get("start_date"),
            "end_date": role.get("end_date"),
            "is_current": role.get("is_current"),
            "email": role.get("email"),
            "linkedin_url": role.get("linkedin_url"),
        })
    return out, row_inputs


def main():
    parser = build_parser("Export the people at a list of investors or companies.",
                          default_limit=None)
    parser.add_argument("orgs", nargs="*", metavar="ORG",
                        help="organization names or UUIDs")
    parser.add_argument("--file", help="file with one organization name or UUID per line "
                                       "(a .csv file uses its first column; any other "
                                       "file uses each whole line)")
    parser.add_argument("--type", choices=sorted(TYPES), default="allocators",
                        help="allocators = investors, receivers = companies; "
                             "UUIDs must be of the same type")
    parser.add_argument("--current-only", action="store_true",
                        help="only roles with no end date")
    parser.add_argument("--role", help="only this role type, by key or name "
                                       "(director, employee or founder)")
    args = parser.parse_args()

    inputs = read_inputs(args)
    if not inputs:
        parser.error("provide organization names or UUIDs, or --file")

    client = AltClient()
    extra = [role_filter(client, args.role)] if args.role else []

    print(f"Resolving {len(inputs)} organizations ({args.type}):", file=sys.stderr)
    resolved = resolve(client, inputs, args.type)
    uuids = list(dict.fromkeys(u for profiles in resolved.values() for u in profiles))

    roles = fetch_roles(client, uuids, args.type, extra) if uuids else []
    rows, row_inputs = to_rows(roles, resolved, args.type)
    if args.current_only:
        # The endpoint can't filter on end date, so drop past roles here.
        # is_current is the API's "no end date" flag.
        kept = [(r, i) for r, i in zip(rows, row_inputs) if r["is_current"]]
        rows, row_inputs = [r for r, _ in kept], [i for _, i in kept]

    # Report every resolved input that ends up with no rows, after the filters.
    covered = set().union(*row_inputs) if row_inputs else set()
    no_roles = [item for item in resolved if item not in covered]
    if no_roles:
        which = "current people" if args.current_only else "people"
        if args.role:
            which += f" with role {args.role}"
        print(f"No {which} found for {len(no_roles)}: {', '.join(no_roles)} "
              f"(an unknown UUID also lands here)", file=sys.stderr)

    rows = sort_records(rows, args.sort)
    if args.limit:
        rows = rows[:args.limit]
    print(f"{len(resolved)} of {len(inputs)} organizations resolved; "
          f"{len(rows)} roles.", file=sys.stderr)
    emit(rows, fmt=args.format, output=args.output, excel=True)


if __name__ == "__main__":
    run(main)
