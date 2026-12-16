"""Bulk domain import from a vendor price list (.xlsx / .csv)."""

import io
import zipfile
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.admin_console.models import AdminAuditLog
from apps.admin_console.services import backlink_import
from apps.admin_console.services.tokens import issue_token
from apps.analyzer.models.backlinks import BacklinkProduct, BacklinkProvider
from shared.exceptions import ValidationError

PREVIEW = reverse("admin_console:backlink-import-preview")


def bulk_url(slug):
    return reverse("admin_console:backlink-domain-bulk", kwargs={"slug": slug})


from xml.sax.saxutils import escape  # noqa: E402


def xlsx(rows: list[list[str]], *, doctype: bool = False) -> bytes:
    """A minimal real .xlsx: shared strings, one sheet, like Excel writes."""
    strings: list[str] = []

    def sid(v):
        if v not in strings:
            strings.append(v)
        return strings.index(v)

    sheet_rows = []
    for r, row in enumerate(rows, start=1):
        cells = "".join(
            f'<c r="{chr(65 + c)}{r}" t="s"><v>{sid(v)}</v></c>' for c, v in enumerate(row) if v != ""
        )
        sheet_rows.append(f'<row r="{r}">{cells}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    dtd = '<!DOCTYPE x [<!ENTITY a "aaaa">]>' if doctype else ""
    sst = (
        f'<?xml version="1.0"?>{dtd}<sst {ns}>'
        + "".join(f"<si><t>{escape(s)}</t></si>" for s in strings)
        + "</sst>"
    )
    sheet = f'<?xml version="1.0"?><worksheet {ns}><sheetData>{"".join(sheet_rows)}</sheetData></worksheet>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/sharedStrings.xml", sst)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


TEMPLATE_HEADER = [
    "Site",
    "Link type",
    "Domain type",
    "DA",
    "DR",
    "Spam score",
    "Organic traffic",
    "Country",
    "Niches",
    "Our cost",
    "Currency",
    "Customer price",
    "Delivery days",
]
PRICE_LIST = [
    TEMPLATE_HEADER,
    [
        "http://www.kalatublog.com/",
        "Follow",
        "Niche Blogs",
        "70",
        "62",
        "3",
        "12,000",
        "IN",
        "real estate",
        "2600",
        "INR",
        "",
        "",
    ],
    [
        "value-design.net",
        "Dofollow",
        "Business & Corporate",
        "69",
        "58",
        "1",
        "5000",
        "",
        "tech",
        "2600 INR",
        "",
        "",
        "10",
    ],
    [],
    TEMPLATE_HEADER,  # repeated part-way down
    [
        "https://houseimprovementnews.com/",
        "NoFollow",
        "News & Media",
        "54",
        "40",
        "1",
        "5000",
        "",
        "tech",
        "2600",
        "INR",
        "4000",
        "",
    ],
    ["not a domain", "Follow", "Niche Blogs", "50", "40", "1", "5000", "", "tech", "2600", "INR", "", ""],
    ["value-design.net", "Follow", "Niche Blogs", "69", "58", "1", "5000", "", "tech", "2600", "INR", "", ""],
]


class ParserTests(TestCase):
    def parse(self, data, name="list.xlsx", **kw):
        return backlink_import.parse(data, name, **kw)

    def test_reads_the_template(self):
        r = self.parse(xlsx(PRICE_LIST))
        self.assertEqual(
            [row["domain"] for row in r["rows"]],
            ["kalatublog.com", "value-design.net", "houseimprovementnews.com"],
        )
        first, second, third = r["rows"]
        self.assertEqual(
            (
                first["link_rel"],
                first["domain_type"],
                first["domain_authority"],
                first["domain_rank"],
                first["spam_score"],
            ),
            ("follow", "niche_blog", 70, 62, 3),
        )
        self.assertEqual(
            (first["monthly_traffic"], first["country"], first["niche_tags"]), (12000, "IN", ["real estate"])
        )
        self.assertEqual(
            (first["wholesale"], first["retail"], first["currency"], first["lead_time_days"]),
            ("2600.00", "3380.00", "INR", 7),  # cost + 30%
        )
        self.assertEqual(
            (second["link_rel"], second["domain_type"], second["lead_time_days"]),
            ("follow", "business_corporate", 10),
        )
        self.assertEqual(
            (third["link_rel"], third["do_follow"]), ("nofollow", False)
        )
        self.assertEqual(r["skipped"], 2)  # the blank row and the repeated header
        self.assertEqual(
            [(e["row"], e["domain"]) for e in r["errors"]], [(7, "not a domain"), (8, "value-design.net")]
        )

    def test_customer_price_is_always_cost_plus_commission(self):
        rows = self.parse(xlsx(PRICE_LIST))["rows"]
        # The third row's own Customer price column (4000) is ignored.
        for r in rows:
            self.assertEqual(Decimal(r["retail"]), (Decimal(r["wholesale"]) * Decimal("1.30")).quantize(Decimal("0.01")))

    def test_required_cells(self):
        r = self.parse(
            xlsx(
                [
                    TEMPLATE_HEADER,
                    ["a.com", "", "Niche Blogs", "50", "40", "1", "5000", "", "tech", "100", "USD", "", ""],
                    ["b.com", "Follow", "", "50", "40", "1", "5000", "", "tech", "100", "USD", "", ""],
                    [
                        "c.com",
                        "Follow",
                        "Niche Blogs",
                        "",
                        "40",
                        "1",
                        "5000",
                        "",
                        "tech",
                        "100",
                        "USD",
                        "",
                        "",
                    ],
                    [
                        "d.com",
                        "Follow",
                        "Niche Blogs",
                        "50",
                        "",
                        "1",
                        "5000",
                        "",
                        "tech",
                        "100",
                        "USD",
                        "",
                        "",
                    ],
                    ["e.com", "Follow", "Niche Blogs", "50", "40", "1", "5000", "", "", "100", "USD", "", ""],
                    [
                        "f.com",
                        "Follow",
                        "Niche Blogs",
                        "50",
                        "40",
                        "",
                        "5000",
                        "",
                        "tech",
                        "100",
                        "USD",
                        "",
                        "",
                    ],
                    ["g.com", "Follow", "Niche Blogs", "50", "40", "1", "", "", "tech", "100", "USD", "", ""],
                ]
            )
        )
        self.assertEqual(r["rows"], [])
        self.assertEqual(
            [e["message"].split(":")[0] for e in r["errors"]],
            ["Link type", "Domain type", "DA", "DR", "Niches", "Spam score", "Organic traffic"],
        )

    def test_link_and_domain_types_from_the_file(self):
        r = self.parse(
            xlsx(
                [
                    TEMPLATE_HEADER,
                    [
                        "a.com",
                        "Follow",
                        "SaaS & Technology",
                        "50",
                        "40",
                        "1",
                        "5000",
                        "",
                        "tech",
                        "100",
                        "USD",
                        "",
                        "",
                    ],
                    ["b.com", "nofollow", "edu", "50", "40", "1", "5000", "", "tech", "100", "USD", "", ""],
                    [
                        "c.com",
                        "Sponsored",
                        "E-commerce & Retail",
                        "50",
                        "40",
                        "1",
                        "5000",
                        "",
                        "tech",
                        "100",
                        "USD",
                        "",
                        "",
                    ],
                    [
                        "d.com",
                        "UGC",
                        "Forums & Communities",
                        "50",
                        "40",
                        "1",
                        "5000",
                        "",
                        "tech",
                        "100",
                        "USD",
                        "",
                        "",
                    ],
                    [
                        "e.com",
                        "Homepage banner",
                        "News & Media",
                        "50",
                        "40",
                        "",
                        "",
                        "",
                        "tech",
                        "100",
                        "USD",
                        "",
                        "",
                    ],
                    ["f.com", "Follow", "Casino", "50", "40", "1", "5000", "", "tech", "100", "USD", "", ""],
                ]
            )
        )
        self.assertEqual(
            [(x["domain"], x["link_rel"], x["domain_type"]) for x in r["rows"]],
            [
                ("a.com", "follow", "saas_technology"),
                ("b.com", "nofollow", "educational"),
                ("c.com", "sponsored", "ecommerce_retail"),
                ("d.com", "ugc", "forum_community"),
            ],
        )
        self.assertEqual([(e["row"], e["domain"]) for e in r["errors"]], [(6, "e.com"), (7, "f.com")])
        self.assertIn("Homepage banner", r["errors"][0]["message"])
        self.assertIn("Casino", r["errors"][1]["message"])

    def test_only_usd_and_inr(self):
        r = self.parse(
            "site,link type,domain type,da,dr,spam score,organic traffic,niches,cost\nfoo.com,follow,news,50,40,1,5000,tech,\u00a3100\nbar.com,follow,news,50,40,1,5000,tech,$100\n".encode(),
            "a.csv",
        )
        self.assertEqual([x["domain"] for x in r["rows"]], ["bar.com"])
        self.assertIn("Currency", r["errors"][0]["message"])

    def test_plain_numbers_use_the_chosen_currency(self):
        row = self.parse(
            b"site,link type,domain type,da,dr,spam score,organic traffic,niches,cost\nfoo.com,follow,news,50,40,1,5000,tech,100\n",
            "a.csv",
            currency="INR",
        )["rows"][0]
        self.assertEqual((row["currency"], row["wholesale"], row["retail"]), ("INR", "100.00", "130.00"))

    def test_old_vendor_lists_say_what_is_missing(self):
        old = [
            ["SR", "Site", "DA", "NO OF LINKS", "cost"],
            ["1", "kalatublog.com", "70", "3 Dofollow links", "2600 INR"],
        ]
        r = self.parse(xlsx(old))
        self.assertEqual(r["rows"], [])
        self.assertIn("Domain type", r["errors"][0]["message"])

    def test_refuses_unsafe_or_wrong_files(self):
        for data, name, msg in [
            (xlsx(PRICE_LIST, doctype=True), "x.xlsx", "XML features"),
            (b"PKnot a zip", "x.xlsx", "valid .xlsx"),
            (b"hello", "x.pdf", ".xlsx or .csv"),
            (b"", "x.csv", "empty"),
            (b"a" * (backlink_import.MAX_FILE_BYTES + 1), "x.csv", "over 1 MB"),
            (b"name,cost\nfoo,1\n", "x.csv", "Site or Domain"),
            (b"site,da\nfoo.com,1\n", "x.csv", "cost column"),
        ]:
            with self.assertRaises(ValidationError, msg=name) as ctx:
                self.parse(data, name)
            self.assertIn(msg, ctx.exception.detail)

    def test_row_cap(self):
        csv = "site,cost\n" + "".join(f"d{i}.com,1\n" for i in range(backlink_import.MAX_ROWS + 5))
        with self.assertRaises(ValidationError):
            self.parse(csv.encode(), "big.csv")


class ImportApiTests(TestCase):
    def setUp(self):
        staff = User.objects.create_user(
            username="ops", email="ops@optiminastic.com", password="x" * 12, is_staff=True
        )
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(staff)}")
        self.vendor = BacklinkProvider.objects.create(
            slug="gp_sites", display_name="GP Sites", is_enabled=False
        )

    def preview(self, **extra):
        f = SimpleUploadedFile("Real Estate Sites - GP.xlsx", xlsx(PRICE_LIST))
        return self.client.post(PREVIEW, {"file": f, **extra}, format="multipart")

    def test_needs_staff(self):
        self.assertIn(APIClient().post(PREVIEW, {}, format="multipart").status_code, (401, 403))
        self.assertIn(APIClient().post(bulk_url("gp_sites"), {}, format="json").status_code, (401, 403))
        user = User.objects.create_user(username="c", email="c@acme.com", password="x" * 12)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(user)}")
        self.assertIn(c.post(bulk_url("gp_sites"), {"domains": [{}]}, format="json").status_code, (401, 403))

    def test_preview_writes_nothing(self):
        res = self.preview()
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(len(res.json()["rows"]), 3)
        self.assertEqual(res.json()["error_count"], 2)
        self.assertFalse(BacklinkProduct.objects.exists())

    def test_preview_without_a_customer_price_column(self):
        f = SimpleUploadedFile(
            "a.csv",
            b"site,link type,domain type,da,dr,spam score,organic traffic,niches,cost\nfoo.com,follow,news,50,40,1,5000,tech,1\n",
        )
        res = self.client.post(PREVIEW, {"file": f}, format="multipart")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["rows"][0]["retail"], "1.30")

    def test_bulk_add_saves_and_skips_what_the_vendor_already_sells(self):
        rows = self.preview().json()["rows"]
        BacklinkProduct.objects.create(
            provider=self.vendor, sku="x", domain="kalatublog.com", link_type="guest_post"
        )
        res = self.client.post(bulk_url("gp_sites"), {"domains": rows}, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual((res.json()["added"], res.json()["skipped"]), (2, ["kalatublog.com"]))
        p = BacklinkProduct.objects.get(domain="value-design.net")
        self.assertEqual(
            (p.wholesale_price_cents, p.retail_price_cents, p.currency), (260000, 338000, "INR")
        )  # customer price = cost + 30%
        self.assertEqual(
            (p.extras["link_rel"], p.extras["domain_type"], p.domain_rank),
            ("follow", "business_corporate", 58),
        )
        self.assertEqual(AdminAuditLog.objects.get(action="backlink_domains_imported").detail["added"], 2)

    def test_bulk_rows_are_validated_again(self):
        rows = self.preview().json()["rows"]
        rows[1]["wholesale"] = "-1"  # tampered after the preview
        res = self.client.post(bulk_url("gp_sites"), {"domains": rows}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("Row 2", res.json()["detail"])
        self.assertFalse(BacklinkProduct.objects.exists())

    def test_integrated_vendor_needs_listing_ids(self):
        BacklinkProvider.objects.create(slug="fatjoe", display_name="FATJOE")
        rows = self.preview().json()["rows"]
        res = self.client.post(bulk_url("fatjoe"), {"domains": rows}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("listing ID", res.json()["detail"])

    def test_vendor_form_accepts_an_imported_list(self):
        rows = self.preview().json()["rows"]
        res = self.client.post(
            reverse("admin_console:backlink-vendor-create"),
            {"display_name": "Real Estate GP", "domains": rows},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.json()["domains_added"], 3)


class CountryAndNumberTests(TestCase):
    HEAD = "site,link type,domain type,da,dr,spam score,organic traffic,country,niches,cost\n"

    def parse(self, body: str) -> dict:
        from apps.admin_console.services import backlink_import

        return backlink_import.parse((self.HEAD + body).encode(), "a.csv")

    def test_country_names_become_codes(self):
        rows = self.parse(
            "a.com,follow,news,50,40,1,5000,United States,tech,10\n"
            "b.com,follow,news,50,40,1,5000,United Kingdom,tech,10\n"
            "c.com,follow,news,50,40,1,5000,Pakistan,tech,10\n"
            "d.com,follow,news,50,40,1,5000,in,tech,10\n"
            "e.com,follow,news,50,40,1,5000,USA,tech,10\n"
        )["rows"]
        self.assertEqual([r.get("country") for r in rows], ["US", "GB", "PK", "IN", "US"])

    def test_unknown_country_is_left_blank_not_guessed(self):
        row = self.parse("a.com,follow,news,50,40,1,5000,Atlantis,tech,10\n")["rows"][0]
        self.assertEqual(row.get("country", ""), "")

    def test_spam_score_na_imports_without_a_score(self):
        rows = self.parse(
            "a.com,follow,news,50,40,N/A,5000,India,tech,10\n"
            "b.com,follow,news,50,40,na,5000,India,tech,10\n"
            "c.com,follow,news,50,40,-,5000,India,tech,10\n"
        )["rows"]
        self.assertEqual([r["spam_score"] for r in rows], [None, None, None])

    def test_empty_spam_score_is_still_required(self):
        r = self.parse("a.com,follow,news,50,40,,5000,India,tech,10\n")
        self.assertEqual(r["rows"], [])
        self.assertIn("Spam score", r["errors"][0]["message"])

    def test_other_text_in_a_number_cell_says_which_cell(self):
        r = self.parse("a.com,follow,news,N/A,40,1,5000,India,tech,10\n")
        self.assertEqual(r["errors"][0]["message"], "DA is \u201cN/A\u201d. Enter a number (it's required).")

    def test_na_spam_score_is_saved_as_unknown(self):
        from django.contrib.auth import get_user_model
        from rest_framework.test import APIClient

        from apps.analyzer.models.backlinks import BacklinkProduct, BacklinkProvider

        staff = get_user_model().objects.create_user(username="ops", email="ops@optiminastic.com", password="x" * 12, is_staff=True)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(staff)}")
        BacklinkProvider.objects.create(slug="acme", display_name="Acme")
        rows = self.parse("a.com,follow,news,50,40,N/A,5000,India,tech,10\n")["rows"]
        self.assertEqual(client.post(bulk_url("acme"), {"domains": rows}, format="json").status_code, 201)
        self.assertIsNone(BacklinkProduct.objects.get().extras["spam_score"])


class CountryCodeTests(TestCase):
    def test_lookup(self):
        from apps.admin_console.countries import country_code

        self.assertEqual(
            [country_code(x) for x in ["Mexico", "mexico ", "Russia", "UAE", "Côte d'Ivoire", "ZZ", ""]],
            ["MX", "MX", "RU", "AE", "CI", "", ""],
        )
