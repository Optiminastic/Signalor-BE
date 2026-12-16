"""Bulk import of a vendor's domains from a spreadsheet (.xlsx or .csv).

The template (``admin/public/backlink-domains-template.xlsx``) has::

    Site | Link type | Domain type | DA | DR | Spam score | Organic traffic | Country | Niches |
    Our cost | Currency | Delivery days

Columns are matched by header name, with common synonyms, so vendor price lists
with their own headings (Site, DA, NO OF LINKS, cost...) work too. Required per
row: site, link type, domain type, DA, DR, spam score, organic traffic, niches and our cost. There is no
customer price column: the customer price is always our cost plus the commission
(BACKLINK_COMMISSION_PCT). A Customer price column in an older sheet is ignored.

Parsing is read-only: it returns validated rows and per-row errors. Writing
happens in ``backlink_catalog`` after the admin has seen the preview.

Untrusted file: size-capped, uncompressed parts capped (zip bombs), XML with a
DTD/entity declaration refused outright (entity expansion), row count capped.
No dependency beyond the standard library.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree as ET

from shared.exceptions import ValidationError

from ..backlink_fields import DOMAIN_TYPES
from ..countries import country_code
from .backlink_catalog import customer_price

MAX_FILE_BYTES = 1024 * 1024  # 1 MB: a 1,000-row price list is ~60 KB
MAX_PART_BYTES = 20 * 1024 * 1024  # any single uncompressed xlsx part
MAX_ROWS = 1000

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

# Header synonyms -> field. Matched after lowercasing and stripping non-letters.
HEADERS = {
    "domain": ("site", "domain", "url", "website", "sitename", "domainname", "websiteurl"),
    "domain_authority": ("da", "domainauthority", "mozda"),
    "domain_rank": ("dr", "domainrating", "domainrank", "ahrefsdr"),
    "monthly_traffic": (
        "traffic",
        "monthlytraffic",
        "organictraffic",
        "organic",
        "traffictomonth",
        "trafficmo",
    ),
    "links": ("nooflinks", "links", "numberoflinks"),
    "link_rel": (
        "linktype",
        "link",
        "rel",
        "linkrel",
        "linkattribute",
        "attribute",
        "follow",
        "dofollow",
        "followtype",
    ),
    "domain_type": ("domaintype", "sitetype", "websitetype", "typeofsite", "type"),
    "spam_score": ("spamscore", "spam", "ss", "mozspamscore"),
    "wholesale": ("cost", "ourcost", "price", "wholesale", "wholesaleprice", "vendorprice", "buyprice"),
    "retail": ("customerprice", "retail", "retailprice", "sellprice", "sellingprice", "ourprice"),
    "currency": ("currency", "curr"),
    "country": ("country", "geo", "countrycode"),
    "niche_tags": ("niche", "niches", "category", "categories"),
    "lead_time_days": ("tat", "delivery", "deliverydays", "leadtime", "turnaround", "tatdays"),
    "sku": ("listingid", "sku", "id", "vendorid", "productid"),
    "title": ("title", "name", "notes"),
}
_LOOKUP = {syn: field for field, syns in HEADERS.items() for syn in syns}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z]", "", (text or "").lower())


REL_ALIASES = {
    "follow": "follow",
    "dofollow": "follow",
    "yes": "follow",
    "nofollow": "nofollow",
    "no": "nofollow",
    "sponsored": "sponsored",
    "relsponsored": "sponsored",
    "paid": "sponsored",
    "ugc": "ugc",
    "relugc": "ugc",
    "usergenerated": "ugc",
    "usergeneratedcontent": "ugc",
}
REL_ALIASES = {_norm(k): v for k, v in REL_ALIASES.items()}
LINK_REL_HELP = "Use Follow, NoFollow, Sponsored or UGC."

DOMAIN_TYPE_ALIASES = {_norm(label): code for code, label in DOMAIN_TYPES.items()}
DOMAIN_TYPE_ALIASES.update({_norm(code): code for code in DOMAIN_TYPES})
DOMAIN_TYPE_ALIASES.update(
    {
        "news": "news_media",
        "media": "news_media",
        "newsandmedia": "news_media",
        "blog": "niche_blog",
        "blogs": "niche_blog",
        "nicheblog": "niche_blog",
        "business": "business_corporate",
        "corporate": "business_corporate",
        "edu": "educational",
        "education": "educational",
        "educational": "educational",
        "gov": "government",
        "government": "government",
        "research": "research_statistics",
        "statistics": "research_statistics",
        "industrypublication": "industry_publication",
        "tradepublication": "industry_publication",
        "directory": "business_directory",
        "businessdirectory": "business_directory",
        "directories": "business_directory",
        "review": "review_ratings",
        "reviews": "review_ratings",
        "ratings": "review_ratings",
        "forum": "forum_community",
        "forums": "forum_community",
        "community": "forum_community",
        "saas": "saas_technology",
        "tech": "saas_technology",
        "technology": "saas_technology",
        "local": "local_regional",
        "regional": "local_regional",
        "nonprofit": "nonprofit_association",
        "ngo": "nonprofit_association",
        "association": "nonprofit_association",
        "ecommerce": "ecommerce_retail",
        "retail": "ecommerce_retail",
        "shopping": "ecommerce_retail",
    }
)
NUMBER_LABELS = {
    "domain_authority": "DA",
    "domain_rank": "DR",
    "monthly_traffic": "Organic traffic",
    "spam_score": "Spam score",
}
DOMAIN_TYPE_HELP = "Use one of the domain types in the template, e.g. News & Media or Niche Blogs."

_SYMBOLS = {"$": "USD", "₹": "INR", "£": "GBP", "€": "EUR"}
# GBP/EUR are recognised so the row error names them; only USD and INR are accepted.
_CODES = {"USD", "INR", "GBP", "EUR"}
_ALIASES = {"RS": "INR", "RUPEES": "INR", "DOLLAR": "USD", "DOLLARS": "USD", "POUND": "GBP", "POUNDS": "GBP"}


def _key(header: str) -> str:
    return re.sub(r"[^a-z]", "", (header or "").lower())


# ── Reading the file into a grid of strings ─────────────────────────────────


def _safe_xml(raw: bytes):
    head = raw[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in raw.upper():
        raise ValidationError(
            "This spreadsheet contains XML features we don't accept. Re-save it from Excel or Google Sheets."
        )
    return ET.fromstring(raw)


def _read_part(z: zipfile.ZipFile, name: str) -> bytes:
    info = z.getinfo(name)
    if info.file_size > MAX_PART_BYTES:
        raise ValidationError("This spreadsheet is too large to import.")
    return z.read(name)


def _col_index(ref: str) -> int:
    letters = "".join(ch for ch in ref if ch.isalpha())
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch.upper()) - 64)
    return n - 1


def _xlsx_grid(data: bytes) -> list[list[str]]:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValidationError("That isn't a valid .xlsx file.") from exc
    names = set(z.namelist())
    shared: list[str] = []
    if "xl/sharedStrings.xml" in names:
        root = _safe_xml(_read_part(z, "xl/sharedStrings.xml"))
        shared = ["".join(t.text or "" for t in si.iter(f"{_NS}t")) for si in root.findall(f"{_NS}si")]
    # The first sheet in workbook order.
    sheet = "xl/worksheets/sheet1.xml"
    if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
        wb = _safe_xml(_read_part(z, "xl/workbook.xml"))
        first = wb.find(f"{_NS}sheets/{_NS}sheet")
        rels = _safe_xml(_read_part(z, "xl/_rels/workbook.xml.rels"))
        if first is not None:
            rid = first.get(f"{_REL_NS}id")
            for rel in rels:
                if rel.get("Id") == rid:
                    target = rel.get("Target", "").lstrip("/")
                    sheet = target if target.startswith("xl/") else f"xl/{target}"
    if sheet not in names:
        raise ValidationError("Couldn't find a worksheet in that file.")
    root = _safe_xml(_read_part(z, sheet))
    grid: list[list[str]] = []
    for row in root.iter(f"{_NS}row"):
        if len(grid) > MAX_ROWS + 1:
            raise ValidationError(f"Import up to {MAX_ROWS} domains at a time.")
        cells: dict[int, str] = {}
        for c in row.findall(f"{_NS}c"):
            kind = c.get("t")
            if kind == "inlineStr":
                value = "".join(t.text or "" for t in c.iter(f"{_NS}t"))
            else:
                value = c.findtext(f"{_NS}v") or ""
                if kind == "s" and value.isdigit() and int(value) < len(shared):
                    value = shared[int(value)]
            cells[_col_index(c.get("r", "A"))] = value.strip()
        # Keep the sheet's own row numbers, so "row 7" in an error is row 7 in Excel.
        number = int(row.get("r") or len(grid) + 1)
        while len(grid) < number - 1 and len(grid) <= MAX_ROWS + 1:
            grid.append([])
        width = max(cells) + 1 if cells else 0
        grid.append([cells.get(i, "") for i in range(min(width, 60))])
    return grid


def _csv_grid(data: bytes) -> list[list[str]]:
    text = data.decode("utf-8-sig", errors="replace")
    grid = []
    for i, row in enumerate(csv.reader(io.StringIO(text))):
        if i > MAX_ROWS + 1:
            raise ValidationError(f"Import up to {MAX_ROWS} domains at a time.")
        grid.append([cell.strip() for cell in row[:60]])
    return grid


def read_grid(data: bytes, filename: str) -> list[list[str]]:
    if not data:
        raise ValidationError("The file is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise ValidationError("The file is over 1 MB. Split it into smaller files.")
    name = (filename or "").lower()
    if name.endswith(".xlsx") or data[:2] == b"PK":
        return _xlsx_grid(data)
    if name.endswith(".csv") or name.endswith(".txt"):
        return _csv_grid(data)
    raise ValidationError("Upload an .xlsx or .csv file.")


# ── Turning rows into domain payloads ───────────────────────────────────────


def _money(text: str, default_currency: str) -> tuple[Decimal | None, str]:
    """'2600 INR' -> (2600, 'INR'); '$120.50' -> (120.50, 'USD'); '1,200' -> (1200, default)."""
    raw = (text or "").strip()
    if not raw:
        return None, default_currency
    currency = default_currency
    for sym, code in _SYMBOLS.items():
        if sym in raw:
            currency = code
    word = re.search(r"[A-Za-z]{2,7}", raw)
    if word:
        w = word.group(0).upper()
        currency = w if w in _CODES else _ALIASES.get(w, w)
    number = re.search(r"\d[\d,]*(?:\.\d+)?", raw)
    if not number:
        return None, currency
    try:
        return Decimal(number.group(0).replace(",", "")), currency
    except InvalidOperation:
        return None, currency


def _int(text: str) -> int | None:
    m = re.search(r"\d[\d,]*", text or "")
    if not m:
        return None
    try:
        return int(m.group(0).replace(",", ""))
    except ValueError:
        return None


def _follow(text: str) -> bool:
    t = _key(text)
    return not ("nofollow" in t or t in {"no", "false", "n"})


def _header_map(row: list[str]) -> dict[int, str]:
    mapping: dict[int, str] = {}
    for i, cell in enumerate(row):
        field = _LOOKUP.get(_key(cell))
        if field and field not in mapping.values():
            mapping[i] = field
    return mapping


def parse(
    data: bytes,
    filename: str,
    *,
    currency: str = "USD",
    lead_time_days: int = 7,
) -> dict:
    """Validated domain rows plus row errors. Writes nothing."""
    from ..serializers import SPAM_UNKNOWN, BacklinkDomainRequestSerializer, first_error

    grid = read_grid(data, filename)
    header_at = next((i for i, row in enumerate(grid[:10]) if "domain" in _header_map(row).values()), None)
    if header_at is None:
        raise ValidationError("Couldn't find a header row with a Site or Domain column.")
    mapping = _header_map(grid[header_at])
    if "wholesale" not in mapping.values():
        raise ValidationError("Couldn't find a cost column (Cost, Price or Our cost).")

    rows: list[dict] = []
    errors: list[dict] = []
    seen: set[tuple[str, str]] = set()
    skipped = 0
    for line, cells in enumerate(grid[header_at + 1 :], start=header_at + 2):
        values = {field: (cells[i] if i < len(cells) else "") for i, field in mapping.items()}
        if not any(values.values()):
            skipped += 1
            continue
        if _key(values.get("domain", "")) in HEADERS["domain"]:
            skipped += 1  # a header row repeated part-way down
            continue
        cost, cur = _money(values.get("wholesale", ""), currency)
        if values.get("currency"):
            code = values["currency"].strip().upper()
            cur = _ALIASES.get(code, code)
        # Link type: the file's Link type column, else "Dofollow"/"Nofollow" in a NO OF LINKS column.
        raw_rel = values.get("link_rel", "").strip()
        if raw_rel:
            rel = REL_ALIASES.get(_norm(raw_rel))
        elif values.get("links"):
            rel = "follow" if _follow(values["links"]) else "nofollow"
        else:
            rel = ""
        if raw_rel and rel is None:
            errors.append(
                {
                    "row": line,
                    "domain": values.get("domain", "")[:120],
                    "message": f"Link type \u201c{raw_rel[:40]}\u201d isn't one we know. {LINK_REL_HELP}",
                }
            )
            continue
        raw_type = values.get("domain_type", "").strip()
        domain_type = DOMAIN_TYPE_ALIASES.get(_norm(raw_type), "") if raw_type else ""
        if raw_type and not domain_type:
            errors.append(
                {
                    "row": line,
                    "domain": values.get("domain", "")[:120],
                    "message": f"Domain type \u201c{raw_type[:40]}\u201d isn't one we know. {DOMAIN_TYPE_HELP}",
                }
            )
            continue
        payload = {
            "domain": values.get("domain", ""),
            "link_rel": rel,
            "domain_type": domain_type,
            "wholesale": str(cost) if cost is not None else "",
            "currency": cur,
            "lead_time_days": _int(values.get("lead_time_days", "")) or lead_time_days,
            "niche_tags": [
                t.strip().lower() for t in re.split(r"[,;/|]", values.get("niche_tags", "")) if t.strip()
            ][:10],
        }
        not_a_number = ""
        for field in ("domain_authority", "domain_rank", "monthly_traffic", "spam_score"):
            raw = values.get(field, "").strip()
            n = _int(raw)
            if n is not None:
                payload[field] = n
            elif field == "spam_score" and raw.lower() in SPAM_UNKNOWN:
                payload[field] = "N/A"  # not known: saved without a spam score
            elif raw and not not_a_number:
                not_a_number = f"{NUMBER_LABELS[field]} is \u201c{raw[:20]}\u201d. Enter a number{' or N/A' if field == 'spam_score' else ''} (it's required)."
        if not_a_number:
            errors.append({"row": line, "domain": values.get("domain", "")[:120], "message": not_a_number})
            continue
        # "United States" -> US; an unrecognised country is left blank (it's optional).
        if values.get("country") and country_code(values["country"]):
            payload["country"] = country_code(values["country"])
        if values.get("sku"):
            payload["sku"] = values["sku"].strip()
        title = values.get("title") or values.get("links") or ""
        if title:
            payload["title"] = title.strip()[:300]

        # Leave blanks out so a missing required cell reads "This field is required."
        payload = {k: v for k, v in payload.items() if v not in ("", None, [])}
        body = BacklinkDomainRequestSerializer(data=payload)
        if not body.is_valid():
            errors.append(
                {"row": line, "domain": payload["domain"][:120], "message": first_error(body.errors)}
            )
            continue
        clean = body.validated_data
        key = (clean["domain"], clean["link_type"])
        if key in seen:
            errors.append(
                {
                    "row": line,
                    "domain": clean["domain"],
                    "message": "Listed twice in this file; kept the first.",
                }
            )
            continue
        seen.add(key)
        # Customer price for the preview only; saving recomputes it from the cost.
        rows.append(to_json(clean) | {"retail": str(customer_price(clean["wholesale"]))})
    return {"rows": rows, "errors": errors[:200], "error_count": len(errors), "skipped": skipped}


def to_json(clean: dict) -> dict:
    """A validated domain as plain JSON (Decimals as strings) for the preview and the form."""
    return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in clean.items()}
