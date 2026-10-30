"""English copy tables for the faker documentation panel.

Every key in this module matches the Chinese source table one to one
(``faker_doc._LABELS``, ``faker_doc._NOTES`` and ``faker_locales._BASE``).
Keep both sides in sync: never add, drop or rename an entry here alone, and
let a drift guard compare the key sets.

Conventions:

- ``LABELS_EN`` values are noun phrases with no trailing period, mirroring
  ``faker_doc._LABELS`` (the caller appends the period).
- ``NOTES_EN`` values keep their own sentence punctuation, matching the
  Chinese habit of ending each note with a period.
- ``DEP_NOTE_EN`` is the English counterpart of the trailing note that
  ``faker_doc.faker_method_entries()`` appends for every entry of
  ``faker_doc._NEEDS_OPTIONAL_DEP``. It is a ``str.format`` template: the
  dependency name is interpolated as ``{dep}`` (currently only ``xml`` maps to
  ``xmltodict``).
- Method names, locale codes (``zh_CN``, ``ja_JP`` ...), parameter names and
  numeric limits are copied verbatim from the Chinese source.
- American spelling, terse documentation voice: no "Please", no greetings.

No Chinese characters appear in the values below on purpose. The one place a
native language name is shown (the self-name column of the locale table) lives
in ``faker_locales.py`` and is not duplicated here, so this module needs no
Chinese-text whitelist.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# 1. Labels: method name -> one-line description
# ---------------------------------------------------------------------------
#
# Missing names fall back to "Faker's xxx method" in the Chinese module; keep
# this table complete for the same reason.

LABELS_EN: dict[str, str] = {
    # ---------------- In-house: Chinese business helpers (most used in templates, listed first) ----------------
    "name": "Random full name",
    "first_name": "Random given name (without surname)",
    "last_name": "Random surname",
    "phone": "Random phone number (alias of phone_number)",
    "phone_number": "Random phone number",
    "mobile": "Random mainland China mobile number, operator selectable",
    "address": "Random detailed Chinese address",
    "city": "Random Chinese city name",
    "province": "Random Chinese province name",
    "company": "Random Chinese company name",
    "id_card": "Random mainland China ID card number",
    "id_card_cn": "Random mainland China ID card number (with GB11643 check digit)",
    "bank_card": "Random bank card number",
    "bank_card_cn": "Random mainland China bank card number (with Luhn check digit)",
    "plate_cn": "Random mainland China license plate number",
    "uscc": "Random Unified Social Credit Code (18 characters, with check digit)",
    "email": "Random email address",
    "ipv4": "Random IPv4 address",
    "ipv6": "Random IPv6 address",
    "user_agent": "Random browser User-Agent",
    "text": "Random text paragraph, maximum character count selectable",
    "sentence": "Random sentence",
    "paragraph": "Random paragraph",
    "uuid4": "Random UUID v4",
    "unix_timestamp": "Current Unix timestamp in seconds",
    "latitude": "Random latitude",
    "longitude": "Random longitude",
    "color_hex": "Random color hex value",
    "color_name": "Random color name",
    "file_ext": "Random file extension (without the dot)",
    "semver": "Random semantic version number",
    "currency_code": "Random ISO 4217 currency code",
    "language_tag": "Random BCP 47 language tag",
    # `locale` is deliberately absent: it is the "current locale" property
    # rather than a data generator and gets its own entry from
    # faker_locale_entries() (otherwise the two would collide on the same name
    # and break Vue's :key).
    # ---------------- Person ----------------
    "name_female": "Random female full name",
    "name_male": "Random male full name",
    "name_nonbinary": "Random nonbinary full name",
    "first_name_female": "Random female given name",
    "first_name_male": "Random male given name",
    "first_name_nonbinary": "Random nonbinary given name",
    "last_name_female": "Random female surname",
    "last_name_male": "Random male surname",
    "last_name_nonbinary": "Random nonbinary surname",
    "prefix": "Random name prefix (Mr./Dr. etc.)",
    "prefix_female": "Random female name prefix",
    "prefix_male": "Random male name prefix",
    "prefix_nonbinary": "Random nonbinary name prefix",
    "suffix": "Random name suffix (Jr./III etc.)",
    "suffix_female": "Random female name suffix",
    "suffix_male": "Random male name suffix",
    "suffix_nonbinary": "Random nonbinary name suffix",
    "job": "Random job title",
    "profile": "Random full profile (dict)",
    "simple_profile": "Random simplified profile (dict)",
    # ---------------- Address and geography ----------------
    "administrative_unit": "Random first-level administrative region",
    "building_number": "Random building number",
    "city_prefix": "Random city prefix (North/South etc.)",
    "city_suffix": "Random city suffix (town/ville etc.)",
    "country": "Random country name",
    "current_country": "Country name of the current locale",
    "country_code": "Random two-letter country code",
    "current_country_code": "Two-letter country code of the current locale",
    "country_calling_code": "Random international calling code",
    "postcode": "Random postal code",
    "postalcode": "Random postal code (US spelling)",
    "zipcode": "Random ZIP code (US ZIP format)",
    "zipcode_plus4": "Random ZIP+4 code (US only)",
    "postalcode_plus4": "Random ZIP+4 code (US only)",
    "zipcode_in_state": "Random ZIP code returned for a state (US only)",
    "postalcode_in_state": "Random postal code returned for a state (US only)",
    "postcode_in_state": "Random postal code returned for a state (US only)",
    "state": "Random state/province name",
    "state_abbr": "Random state/province abbreviation",
    "street_address": "Random street address",
    "street_name": "Random street name",
    "street_suffix": "Random street suffix",
    "secondary_address": "Random apartment/suite number",
    "license_plate": "Random license plate number (localized by locale)",
    "coordinate": "Random coordinate tuple",
    "latlng": "Random latitude/longitude tuple",
    "local_latlng": "Local random latitude/longitude tuple",
    "location_on_land": "Random land location coordinate",
    # ---------------- Contact details ----------------
    "basic_phone_number": "Random basic phone number (without formatting)",
    "msisdn": "Random MSISDN (international mobile station number)",
    # ---------------- Network and accounts ----------------
    "ascii_company_email": "Random ASCII company email",
    "ascii_email": "Random ASCII email",
    "ascii_free_email": "Random ASCII free email",
    "ascii_safe_email": "Random ASCII safe email (no middle name inserted)",
    "company_email": "Random company email",
    "free_email": "Random free email",
    "safe_email": "Random safe email (no middle name inserted)",
    "free_email_domain": "Random free email domain",
    "domain_name": "Random domain name",
    "domain_word": "Random domain word",
    "safe_domain_name": "Random safe domain name",
    "hostname": "Random hostname",
    "url": "Random URL",
    "uri": "Random URI",
    "uri_extension": "Random URI extension",
    "uri_page": "Random URI page fragment",
    "uri_path": "Random URI path",
    "tld": "Random top-level domain",
    "user_name": "Random username",
    "slug": "Random slug (URL-friendly string)",
    "mac_address": "Random MAC address",
    "ipv4_network_class": "Random IPv4 network class",
    "ipv4_private": "Random private-range IPv4 address (10./192.168. etc.)",
    "ipv4_public": "Random public IPv4 address",
    "http_method": "Random HTTP method",
    "http_status_code": "Random HTTP status code",
    "mime_type": "Random MIME type",
    "iana_id": "Random IANA ID",
    "ripe_id": "Random RIPE network ID",
    "nic_handle": "Random NIC handle",
    "nic_handles": "Random list of NIC handles",
    "password": "Random password",
    # ---------------- Payments and commerce ----------------
    "bank_country": "Random code of the country a bank belongs to",
    "bban": "Random BBAN (basic bank account number)",
    "iban": "Random IBAN",
    "swift": "Random SWIFT/BIC code",
    "swift8": "Random 8-character SWIFT code",
    "swift11": "Random 11-character SWIFT code",
    "credit_card_expire": "Random credit card expiration date",
    "credit_card_full": "Random full card number (with expiry and CVV)",
    "credit_card_number": "Random credit card number",
    "credit_card_provider": "Random credit card brand",
    "credit_card_security_code": "Random CVV",
    "currency": "Random currency code",
    "currency_name": "Random currency name",
    "currency_symbol": "Random currency symbol",
    "pricetag": "Random price tag",
    "company_suffix": "Random company suffix (Inc./Ltd. etc.)",
    "catch_phrase": "Random corporate catch phrase",
    "aba": "Random US bank account number",
    # ---------------- Barcodes and identifiers ----------------
    "ean": "Random EAN barcode",
    "ean8": "Random 8-digit EAN barcode",
    "ean13": "Random 13-digit EAN barcode",
    "localized_ean": "EAN barcode localized by locale",
    "localized_ean8": "8-digit EAN barcode localized by locale",
    "localized_ean13": "13-digit EAN barcode localized by locale",
    "isbn10": "Random ISBN-10",
    "isbn13": "Random ISBN-13",
    "upc_a": "Random UPC-A barcode",
    "upc_e": "Random UPC-E barcode",
    "sbn9": "Random SBN-9 book number",
    "vin": "Random vehicle identification number",
    "ein": "Random US Employer Identification Number (EIN)",
    "itin": "Random US Individual Taxpayer Identification Number (ITIN)",
    "ssn": "Random US Social Security number",
    "invalid_ssn": "Random invalid US Social Security number (for testing validation logic)",
    "passport_dates": "Random passport issue/expiry date range",
    "passport_dob": "Random date of birth on a passport",
    "passport_full": "Random complete passport record (dict)",
    "passport_gender": "Random passport gender marker",
    "passport_number": "Random passport number",
    "passport_owner": "Random passport holder name",
    "military_apo": "Random US military APO address",
    "military_dpo": "Random US military DPO address",
    "military_ship": "Random warship address",
    "military_state": "Random US military state code",
    "psv": "Random Icelandic personal identity number",
    # ---------------- Time and dates ----------------
    "am_pm": "Random AM/PM",
    "century": "Random century",
    "date": "Random date",
    "date_between": "Random date between the given start and end dates",
    "date_between_dates": "Random date between two dates",
    "date_object": "Random date object",
    "date_of_birth": "Random date of birth (18-80 years old by default)",
    "date_this_century": "Random date within this century",
    "date_this_decade": "Random date within this decade",
    "date_this_month": "Random date within this month",
    "date_this_year": "Random date within this year",
    "date_time": "Random datetime",
    "date_time_ad": "Random datetime in the Common Era",
    "date_time_between": "Random datetime between the given start and end",
    "date_time_between_dates": "Random datetime between two instants",
    "date_time_this_century": "Random datetime within this century",
    "date_time_this_decade": "Random datetime within this decade",
    "date_time_this_month": "Random datetime within this month",
    "date_time_this_year": "Random datetime within this year",
    "day_of_month": "Random day of the month",
    "day_of_week": "Random day of the week",
    "future_date": "Some day in the future",
    "future_datetime": "Some instant in the future",
    "past_date": "Some day in the past",
    "past_datetime": "Some instant in the past",
    "iso8601": "Random ISO-8601 time string",
    "month": "Random month number",
    "month_name": "Random month name",
    "time": "Random time (string)",
    "time_delta": "Random time interval (timedelta)",
    "time_object": "Random time object",
    "time_series": "Random time series",
    "timezone": "Random timezone",
    "unix_time": "Random Unix time (datetime)",
    "year": "Random year",
    # ---------------- Text and placeholders ----------------
    "bothify": "Generate a random string from a template (# becomes a digit, ? becomes a letter)",
    "hexify": "Generate a random hexadecimal string from a template",
    "lexify": "Generate a random letter string from a template",
    "numerify": "Generate a random digit string from a template",
    "md5": "MD5 hex digest of random content",
    "sha1": "SHA1 hex digest of random content",
    "sha256": "SHA256 hex digest of random content",
    "sentences": "Several random sentences",
    "paragraphs": "Several random paragraphs",
    "texts": "Several random blocks of text",
    "word": "One random word",
    "words": "Several random words",
    "get_words_list": "Word list by part of speech",
    "emoji": "Random emoji",
    "language_code": "Random ISO 639-1 language code",
    "language_name": "Random language name",
    # ---------------- Data formats ----------------
    "binary": "Random 0/1 string",
    "boolean": "Random boolean value",
    "null_boolean": "Random True/False/None",
    "csv": "Random CSV text",
    "tsv": "Random TSV text",
    "dsv": "Random text with a custom delimiter",
    "fixed_width": "Random fixed-width text",
    "json": "Random JSON text",
    "json_bytes": "Random JSON byte string",
    "xml": "Random XML text",
    "pystr_format": "Formatted random string",
    "pybool": "Random Python boolean",
    "pydecimal": "Random Decimal",
    "pydict": "Random dict",
    "pyfloat": "Random float",
    "pyint": "Random int",
    "pyiterable": "Random iterable object",
    "pylist": "Random list",
    "pyobject": "Random object (may be None)",
    "pyset": "Random set",
    "pystr": "Random str",
    "pystruct": "Random named tuple",
    "pytimezone": "Random timezone object",
    "pytuple": "Random tuple",
    # ---------------- Colors ----------------
    "color": "Random color name",
    "color_hsl": "Random HSL color",
    "color_hsv": "Random HSV color",
    "color_rgb": "Random RGB color",
    "color_rgb_float": "Random RGB float color",
    "hex_color": "Random hex color",
    "rgb_color": "Random RGB color string",
    "rgb_css_color": "Random CSS color",
    "safe_color_name": "Random safe color name",
    "safe_hex_color": "Random safe hex color",
    # ---------------- Platforms and devices ----------------
    "android_platform_token": "Random Android platform token",
    "ios_platform_token": "Random iOS platform token",
    "linux_platform_token": "Random Linux platform token",
    "mac_platform_token": "Random macOS platform token",
    "windows_platform_token": "Random Windows platform token",
    "chrome": "Random Chrome version",
    "firefox": "Random Firefox version",
    "safari": "Random Safari version",
    "opera": "Random Opera version",
    "internet_explorer": "Random IE version",
    "linux_processor": "Random Linux processor name",
    "mac_processor": "Random Mac processor name",
    "port_number": "Random port number",
    "unix_device": "Random Unix device name",
    "unix_partition": "Random Unix partition name",
    # ---------------- Random helpers shipped with Faker ----------------
    "random_digit": "Random single digit (0-9)",
    "random_digit_above_two": "Random digit from 2-9",
    "random_digit_not_null": "Random digit from 1-9",
    "random_digit_not_null_or_empty": "Random empty string or digit from 1-9",
    "random_digit_or_empty": "Random empty string or digit from 0-9",
    "random_element": "Pick one random element from the given sequence",
    "random_elements": "Pick several elements from the given sequence (list)",
    "random_choices": "Weighted random pick of several elements",
    "random_letter": "Random single letter",
    "random_letters": "Several random letters",
    "random_lowercase_letter": "Random lowercase letter",
    "random_uppercase_letter": "Random uppercase letter",
    "random_number": "Random number (including decimals)",
    "random_int": "Random integer",
    "random_sample": "Random sample without replacement",
    "randomize_nb_elements": "Randomly shuffle and truncate elements",
    # ---------------- Other ----------------
    "cryptocurrency": "Random cryptocurrency",
    "cryptocurrency_code": "Random cryptocurrency code",
    "cryptocurrency_name": "Random cryptocurrency name",
    "dga": "Random malware domain (for validating your blocking logic)",
    "file_extension": "Random file extension (with the dot)",
    "file_name": "Random file name",
    "file_path": "Random file path",
    "image": "Random placeholder image (base64 data URI)",
    "image_url": "Random image URL",
    "bs": "Random Base64 string",
    "tar": "Random tar archive (bytes)",
    "zip": "Random zip archive (bytes)",
}

# ---------------------------------------------------------------------------
# 2. Notes: only the ones that prevent a real mistake
# ---------------------------------------------------------------------------

NOTES_EN: dict[str, str] = {
    "text": "The minimum character count is 5 (a native Faker limit), and the maximum is automatically clamped to 10000 so a single template cannot exhaust memory.",
    "sentence": "The in-house version uses the base Faker provider, so short sentences read more like natural Chinese.",
    "paragraph": "The in-house version uses the base Faker provider.",
    "id_card": "Equivalent to id_card_cn(), kept for compatibility with older templates.",
    "id_card_cn": "The check digit is genuinely computed per GB11643, not a random 18-digit number.",
    "bank_card_cn": "The check digit is genuinely computed with the Luhn algorithm.",
    "uscc": "The check digit is genuinely computed per GB32100.",
    "mobile": "operator accepts 'mobile'/'unicom'/'telecom'; it is randomized when omitted.",
    "phone_number": "The in-house version returns a number that matches the locale by default; it now takes over Faker's native phone_number.",
    "ipv4": "The in-house version guarantees no collision with ipv4_private().",
    "uuid4": "Equivalent to the built-in uuid_v4(); the separate name simply reads better in templates.",
    "md5": "Equivalent to the built-in md5(); writing ${md5(...)} directly in a template is shorter.",
    "sha1": "Equivalent to the built-in sha1().",
    "sha256": "Equivalent to the built-in sha256().",
    "email": "In-house version; Faker's native set also offers variants such as ascii_email/free_email.",
    "texts": "The parameter is text_count.",
    "sentences": "The parameter is sentence_count.",
    "paragraphs": "The parameter is paragraph_count.",
    "words": "The parameter nb is the word count.",
    "random_element": "Faker's own random pick, equivalent to the built-in random_choice().",
    "random_choices": "Faker's own weighted pick, equivalent to the built-in random_weighted().",
    "random_sample": "Faker's own pick without replacement, equivalent to the built-in random_sample().",
    "random_int": "Faker's own random integer, equivalent to the built-in random_int().",
    "random_number": "Faker's own random number (including decimals).",
    "random_letters": "The parameter letter_count is the number of letters.",
    "dga": "Generates samples of malware domains, for validating your blocking logic.",
    "profile": "Returns a dict; its keys can be referenced directly in a JSON response template.",
    "passport_full": "Returns a dict.",
    "color_rgb": "Returns an RGBColor object, which is rendered as a string in templates.",
    "word": "The word list comes from the provider bundled with the locale.",
    "state": "Available only for locales with a local administrative-division implementation (such as de_DE/it_IT/pt_BR); under the Chinese and Japanese locales it raises an error instead of returning a US state name.",
    "state_abbr": "Same as above; only some locales have a local implementation.",
    "ein": "A US tax ID, available in the US only.",
    "itin": "A US taxpayer identification number, available in the US only.",
    "invalid_ssn": "A deliberately invalid SSN, available in the US only.",
    "military_apo": "US military APO/FPO address format, available in the US only.",
    "military_dpo": "US military DPO address format, available in the US only.",
    "military_ship": "Warship address format, available in the US only.",
    "military_state": "US military state code, available in the US only.",
    "zipcode": "35 locales have a local postal code format (ja_JP returns values like 655-1009); under the Chinese locale it falls back to a US ZIP code, so use postcode() when you need a local postal code.",
    "postalcode": "Uses the local format when a local implementation exists; under the Chinese locale it falls back to a US ZIP code.",
    "postcode": "Generic postal code; a local implementation exists under the Chinese locale.",
    "ssn": "US Social Security number; for a Chinese ID card use id_card_cn().",
}

#: Trailing note appended to entries listed in ``faker_doc._NEEDS_OPTIONAL_DEP``
#: (currently only ``xml`` -> ``xmltodict``). It is a ``str.format`` template:
#: ``DEP_NOTE_EN.format(dep="xmltodict")``.
DEP_NOTE_EN = (
    "**Requires {dep}** to run; calling it raises an error when the package is "
    "not installed. If you do not need images or XML, use the neighboring "
    "method instead."
)

# ---------------------------------------------------------------------------
# 3. Base language names: language code (ISO 639-1) -> English name
# ---------------------------------------------------------------------------
#
# Mirrors ``faker_locales._BASE``, which stores (Chinese name, self-name) for
# the same codes; only the English name is needed here.

BASE_LABELS_EN: dict[str, str] = {
    "ar": "Arabic",
    "az": "Azerbaijani",
    "bg": "Bulgarian",
    "bn": "Bengali",
    "bs": "Bosnian",
    "cs": "Czech",
    "da": "Danish",
    "de": "German",
    "dk": "Danish",  # legacy code, see the header notes in faker_locales.py
    "el": "Greek",
    "en": "English",
    "es": "Spanish",
    "et": "Estonian",
    "fa": "Persian",
    "fi": "Finnish",
    "fil": "Filipino",
    "fr": "French",
    "ga": "Irish",
    "he": "Hebrew",
    "hi": "Hindi",
    "hr": "Croatian",
    "hu": "Hungarian",
    "hy": "Armenian",
    "id": "Indonesian",
    "it": "Italian",
    "ja": "Japanese",
    "ka": "Georgian",
    "ko": "Korean",
    "la": "Latin",
    "lb": "Luxembourgish",
    "lt": "Lithuanian",
    "lv": "Latvian",
    "mt": "Maltese",
    "ne": "Nepali",
    "nl": "Dutch",
    "no": "Norwegian",
    "or": "Odia",
    "pl": "Polish",
    "pt": "Portuguese",
    "ro": "Romanian",
    "ru": "Russian",
    "sk": "Slovak",
    "sl": "Slovene",
    "sq": "Albanian",
    "sv": "Swedish",
    "sw": "Swahili",
    "ta": "Tamil",
    "th": "Thai",
    "tl": "Tagalog",
    "tr": "Turkish",
    "tw": "Tongan",  # not "Taiwan", see the header notes in faker_locales.py
    "uk": "Ukrainian",
    "vi": "Vietnamese",
    "yo": "Yoruba",
    "zh": "Chinese",
    "zu": "Zulu",
}

# ---------------------------------------------------------------------------
# 语言名与地区名（`faker_locales.py` 的 `label_en` / 手册语言表用）
# ---------------------------------------------------------------------------
#
# 两个表的键与 `faker_locales._REGION` / `_OVERRIDE` **逐键对应**，由
# `tests/test_function_description_en.py` 守住。地区名用英文常用名
# （`CZ` 取 Czechia、`KR` 取 South Korea），与 Faker 自己的 locale 文档口径一致。
REGION_LABELS_EN: dict[str, str] = {
    "AA": "Arab", "AE": "United Arab Emirates", "AL": "Albania", "AM": "Armenia",
    "AR": "Argentina", "AT": "Austria", "AU": "Australia", "AZ": "Azerbaijan",
    "BA": "Bosnia and Herzegovina", "BD": "Bangladesh", "BE": "Belgium",
    "BG": "Bulgaria", "BH": "Bahrain", "BR": "Brazil", "CA": "Canada",
    "CH": "Switzerland", "CL": "Chile", "CN": "China", "CO": "Colombia",
    "CY": "Cyprus", "CZ": "Czechia", "DE": "Germany", "DK": "Denmark",
    "EE": "Estonia", "EG": "Egypt", "ES": "Spain", "FI": "Finland",
    "FR": "France", "GB": "United Kingdom", "GE": "Georgia", "GH": "Ghana",
    "GR": "Greece", "HR": "Croatia", "HU": "Hungary", "ID": "Indonesia",
    "IE": "Ireland", "IL": "Israel", "IN": "India", "IR": "Iran",
    "IT": "Italy", "JO": "Jordan", "JP": "Japan", "KR": "South Korea",
    "LT": "Lithuania", "LU": "Luxembourg", "LV": "Latvia", "MS": "Malaysia",
    "MT": "Malta", "MX": "Mexico", "MY": "Malaysia", "NG": "Nigeria",
    "NL": "Netherlands", "NO": "Norway", "NP": "Nepal", "NZ": "New Zealand",
    "PH": "Philippines", "PK": "Pakistan", "PL": "Poland", "PS": "Palestine",
    "PT": "Portugal", "QC": "Quebec", "RO": "Romania", "RU": "Russia",
    "SA": "Saudi Arabia", "SE": "Sweden", "SI": "Slovenia", "SK": "Slovakia",
    "TH": "Thailand", "TR": "Turkey", "TW": "Taiwan", "UA": "Ukraine",
    "US": "United States", "VN": "Vietnam", "ZA": "South Africa",
}

# 与 `faker_locales._OVERRIDE` 同键。这些是**人工裁定**的名字：`zh_CN` 不叫
# "Chinese (China)"、`tw_GH` 是汤加语不是台湾（见 faker_locales 文件头坑 3）。
OVERRIDE_LABELS_EN: dict[str, str] = {
    "zh_CN": "Chinese (Simplified)",
    "zh_TW": "Chinese (Traditional)",
    "ar_AA": "Arabic",
    "ja_JP": "Japanese",
    "ko_KR": "Korean",
    "tw_GH": "Tongan",
    "th": "Thai",
    "es_ES": "Spanish (Spain)",
    "fr_FR": "French (France)",
    "dk_DK": "Danish (legacy code)",
    "fr_QC": "French (Quebec)",
}

# 与 `_OVERRIDE[code]["deprecated"]` 同键（目前只有 fr_QC 一条）。
OVERRIDE_DEPRECATED_EN: dict[str, str] = {
    "fr_QC": "Deprecated, use fr_CA instead",
}
