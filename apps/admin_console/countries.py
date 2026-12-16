"""Country names to ISO 3166-1 alpha-2 codes, for reading vendor spreadsheets.

Vendors write countries as names ("United States"), codes ("US") or common
short forms ("USA", "UK"). ``country_code`` turns any of those into the two-letter
code we store, or "" when it doesn't recognise the value (country is optional,
so an unknown name is left blank rather than guessed).
"""

from __future__ import annotations

import re
import unicodedata

_CODES = """
AD Andorra|AE United Arab Emirates|AF Afghanistan|AG Antigua and Barbuda|AL Albania|AM Armenia|AO Angola|
AR Argentina|AT Austria|AU Australia|AZ Azerbaijan|BA Bosnia and Herzegovina|BB Barbados|BD Bangladesh|
BE Belgium|BF Burkina Faso|BG Bulgaria|BH Bahrain|BI Burundi|BJ Benin|BN Brunei|BO Bolivia|BR Brazil|
BS Bahamas|BT Bhutan|BW Botswana|BY Belarus|BZ Belize|CA Canada|CD Democratic Republic of the Congo|
CF Central African Republic|CG Republic of the Congo|CH Switzerland|CI Ivory Coast|CL Chile|CM Cameroon|
CN China|CO Colombia|CR Costa Rica|CU Cuba|CV Cape Verde|CY Cyprus|CZ Czech Republic|DE Germany|
DJ Djibouti|DK Denmark|DM Dominica|DO Dominican Republic|DZ Algeria|EC Ecuador|EE Estonia|EG Egypt|
ER Eritrea|ES Spain|ET Ethiopia|FI Finland|FJ Fiji|FR France|GA Gabon|GB United Kingdom|GD Grenada|
GE Georgia|GH Ghana|GM Gambia|GN Guinea|GQ Equatorial Guinea|GR Greece|GT Guatemala|GW Guinea-Bissau|
GY Guyana|HK Hong Kong|HN Honduras|HR Croatia|HT Haiti|HU Hungary|ID Indonesia|IE Ireland|IL Israel|
IN India|IQ Iraq|IR Iran|IS Iceland|IT Italy|JM Jamaica|JO Jordan|JP Japan|KE Kenya|KG Kyrgyzstan|
KH Cambodia|KM Comoros|KN Saint Kitts and Nevis|KP North Korea|KR South Korea|KW Kuwait|KZ Kazakhstan|
LA Laos|LB Lebanon|LC Saint Lucia|LI Liechtenstein|LK Sri Lanka|LR Liberia|LS Lesotho|LT Lithuania|
LU Luxembourg|LV Latvia|LY Libya|MA Morocco|MC Monaco|MD Moldova|ME Montenegro|MG Madagascar|
MK North Macedonia|ML Mali|MM Myanmar|MN Mongolia|MO Macau|MR Mauritania|MT Malta|MU Mauritius|
MV Maldives|MW Malawi|MX Mexico|MY Malaysia|MZ Mozambique|NA Namibia|NE Niger|NG Nigeria|NI Nicaragua|
NL Netherlands|NO Norway|NP Nepal|NZ New Zealand|OM Oman|PA Panama|PE Peru|PG Papua New Guinea|
PH Philippines|PK Pakistan|PL Poland|PR Puerto Rico|PS Palestine|PT Portugal|PY Paraguay|QA Qatar|
RO Romania|RS Serbia|RU Russia|RW Rwanda|SA Saudi Arabia|SB Solomon Islands|SC Seychelles|SD Sudan|
SE Sweden|SG Singapore|SI Slovenia|SK Slovakia|SL Sierra Leone|SM San Marino|SN Senegal|SO Somalia|
SR Suriname|SS South Sudan|SV El Salvador|SY Syria|SZ Eswatini|TD Chad|TG Togo|TH Thailand|
TJ Tajikistan|TL Timor-Leste|TM Turkmenistan|TN Tunisia|TO Tonga|TR Turkey|TT Trinidad and Tobago|
TW Taiwan|TZ Tanzania|UA Ukraine|UG Uganda|US United States|UY Uruguay|UZ Uzbekistan|VA Vatican City|
VC Saint Vincent and the Grenadines|VE Venezuela|VN Vietnam|WS Samoa|XK Kosovo|YE Yemen|ZA South Africa|
ZM Zambia|ZW Zimbabwe
"""

# Other names vendors use for the same country.
_ALIASES = {
    "usa": "US",
    "us": "US",
    "unitedstatesofamerica": "US",
    "america": "US",
    "uk": "GB",
    "greatbritain": "GB",
    "britain": "GB",
    "england": "GB",
    "scotland": "GB",
    "wales": "GB",
    "uae": "AE",
    "emirates": "AE",
    "russianfederation": "RU",
    "korea": "KR",
    "republicofkorea": "KR",
    "czechia": "CZ",
    "turkiye": "TR",
    "viet nam": "VN",
    "cotedivoire": "CI",
    "swaziland": "SZ",
    "burma": "MM",
    "holland": "NL",
    "thenetherlands": "NL",
    "macedonia": "MK",
    "eastimor": "TL",
    "drc": "CD",
    "drcongo": "CD",
    "congo": "CG",
    "ksa": "SA",
}


def _key(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()  # Côte -> Cote
    return re.sub(r"[^a-z]", "", plain.lower())


_BY_NAME: dict[str, str] = {}
for _entry in _CODES.replace("\n", "").split("|"):
    _code, _name = _entry.strip().split(" ", 1)
    _BY_NAME[_key(_name)] = _code
_VALID = set(_BY_NAME.values())
_BY_NAME.update({_key(k): v for k, v in _ALIASES.items()})


def country_code(value: str) -> str:
    """The two-letter code for a country name or code; "" if not recognised."""
    text = value.strip()
    if not text:
        return ""
    if len(text) == 2 and text.upper() in _VALID:
        return text.upper()
    return _BY_NAME.get(_key(text), "")
