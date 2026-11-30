"""Generate category-specific eBay.de Seller Hub files for manual upload."""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import re
import sqlite3
import tempfile
from datetime import datetime, timezone
from decimal import InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from dropship_desk import config
from dropship_desk.db import get_candidate_by_asin
from dropship_desk.ebay import account_setup, listing, oauth, pictures, taxonomy
from dropship_desk.upload_items import (
    UploadRow, normalize_asin, parse_upload_text, read_upload_file, resolve_upload_file,
)

# New listing action specified by the operator. The category template supplies
# no Create-Drafts action, so a request for a draft must never fall back to Add.
CSV_ACTION = "Add"
DRAFT_UNVERIFIED = "Create-Drafts action is unspecified in the supplied eBay.de category template"
CSV_CONDITION_NEW = "1000"
CSV_QUANTITY = "1"  # Operator rule, docs/sprint3-field-sources.md.
ACTION_COLUMN = "*Action(SiteID=Germany|Country=DE|Currency=EUR|Version=1193|CC=UTF-8)"
PREAMBLE = ("Info", "Version=1.0.0", "Template=fx_category_template_EBAY_DE")
PREFIX = [
    ACTION_COLUMN, "CustomLabel", "*Category", "StoreCategory", "*Title", "Subtitle",
    "Relationship", "RelationshipDetails", "ScheduleTime", "*ConditionID", "VAT%",
]
# Fixed columns from the November 2026 German category template, in file order.
SUFFIX = [
    "PicURL", "GalleryType", "VideoID", "*Description", "*Format", "*Duration",
    "*StartPrice", "BuyItNowPrice", "BestOfferEnabled", "BestOfferAutoAcceptPrice",
    "MinimumBestOfferPrice", "*Quantity", "ImmediatePayRequired", "*Location",
    "ShippingType", "ShippingService-1:Option", "ShippingService-1:Cost",
    "ShippingService-2:Option", "ShippingService-2:Cost", "*DispatchTimeMax",
    "PromotionalShippingDiscount", "ShippingDiscountProfileID", "DomesticRateTable",
    "*ReturnsAcceptedOption", "ReturnsWithinOption", "RefundOption",
    "ShippingCostPaidByOption", "AdditionalDetails", "ShippingProfileName",
    "ReturnProfileName", "PaymentProfileName", "ProductCompliancePolicyID",
    "Regional ProductCompliancePolicies", "Product Safety Pictograms",
    "Product Safety Statements", "Product Safety Component", "Regulatory Document Ids",
    "Manufacturer Name", "Manufacturer AddressLine1", "Manufacturer AddressLine2",
    "Manufacturer City", "Manufacturer Country", "Manufacturer PostalCode",
    "Manufacturer StateOrProvince", "Manufacturer Phone", "Manufacturer Email",
    "Manufacturer ContactURL", "Responsible Person 1", "Responsible Person 1 Type",
    "Responsible Person 1 AddressLine1", "Responsible Person 1 AddressLine2",
    "Responsible Person 1 City", "Responsible Person 1 Country",
    "Responsible Person 1 PostalCode", "Responsible Person 1 StateOrProvince",
    "Responsible Person 1 Phone", "Responsible Person 1 Email",
    "Responsible Person 1 ContactURL",
]


def category_header(definitions: list[dict[str, Any]]) -> list[str]:
    columns = []
    for definition in definitions:
        name = str(definition.get("localizedAspectName") or "").strip()
        required = (definition.get("aspectConstraint") or {}).get("aspectRequired")
        if not isinstance(required, bool):
            raise ValueError(f"Taxonomy required flag unavailable for {name or 'unnamed aspect'}")
        if not name:
            if required:
                raise ValueError("Taxonomy returned an unnamed required aspect")
            continue
        columns.append(("*C:" if required else "C:") + name)
    return [*PREFIX, *columns, *SUFFIX]


def csv_bytes(header: list[str], rows: list[dict[str, str]]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter=";", lineterminator="\r\n")
    writer.writerow(PREAMBLE)
    writer.writerow(header)
    for row in rows:
        writer.writerow([row.get(column, "") for column in header])
    return stream.getvalue().encode("utf-8-sig")


def production_get(method: str, path: str, *, params=None, token=None) -> dict:
    """Read eBay.de with existing credentials, independent of live write gates."""
    if method != "GET" or not path.startswith(("/commerce/taxonomy/v1/", "/sell/account/v1/",
                                                "/sell/inventory/v1/")):
        raise ValueError("CSV export only supports eBay Taxonomy, Account and Inventory GETs")
    bearer = oauth.cached_application_token("production") if path.startswith("/commerce/") else ""
    if not bearer:
        record = oauth.load_tokens_for("production")
        if record.get("env") != "production" or not record.get("access_token"):
            raise RuntimeError("No production access token available for read-only eBay lookups")
        bearer = record["access_token"]
    headers = {"Authorization": f"Bearer {bearer}", "Accept": "application/json",
               "Accept-Language": "de-DE", "Content-Language": "de-DE"}
    response = httpx.get(config.ebay_api_base("production") + path, params=params,
                         headers=headers, timeout=15, follow_redirects=False)
    if response.status_code == 401:
        raise RuntimeError("eBay GET returned HTTP 401. Renew the production access token in Settings.")
    if response.status_code != 200:
        raise RuntimeError(f"eBay GET {path} returned HTTP {response.status_code}")
    return response.json()


POLICIES = {
    "fulfillment": "ShippingProfileName",
    "return": "ReturnProfileName",
    "payment": "PaymentProfileName",
}


def _account_fields(http) -> tuple[dict[str, str], list[str]]:
    fields, issues = {}, []
    try:
        account = account_setup.load_account_cache("production")
    except (OSError, ValueError):
        account = {}
    if not isinstance(account, dict):
        account = {}
        issues.append("Unreadable production account configuration")

    def lookup(path):
        try:
            result = http("GET", path)
            if not isinstance(result, dict):
                raise ValueError("Unreadable eBay account or location response")
            return result
        except (httpx.HTTPError, RuntimeError, ValueError) as exc:
            issues.append(str(exc))
            return {}

    for kind, column in POLICIES.items():
        policy_id = str(account.get(f"{kind}_policy_id") or "")
        if not policy_id:
            continue
        policy = lookup(f"/sell/account/v1/{kind}_policy/{quote(policy_id, safe='')}")
        if policy.get("marketplaceId", "EBAY_DE") != "EBAY_DE":
            issues.append(f"{column} belongs to another marketplace")
            continue
        fields[column] = str(policy.get("name") or "").strip()
        if kind == "fulfillment":
            handling = policy.get("handlingTime") or {}
            days = handling.get("value")
            if handling.get("unit") == "DAY" and type(days) is int and days >= 0:
                fields["*DispatchTimeMax"] = str(days)
        if kind == "return" and isinstance(policy.get("returnsAccepted"), bool):
            fields["*ReturnsAcceptedOption"] = "ReturnsAccepted" if policy["returnsAccepted"] else "ReturnsNotAccepted"
    key = account.get("merchant_location_key")
    if key:
        location = lookup(f"/sell/inventory/v1/location/{quote(str(key), safe='')}")
        address = (location.get("location") or {}).get("address") or {}
        # Old setup could create an invented Berlin address. It is not seller
        # evidence even when the Inventory API echoes it (Sprint 3 field sources).
        city = str(address.get("city") or "").strip()
        street = str(address.get("addressLine1") or "").strip()
        legacy = city.casefold() == "berlin" and street.casefold() == "invalidenstrasse 1"
        if legacy:
            issues.append("The configured location is the legacy example address")
        elif address.get("country") == "DE":
            fields["*Location"] = city
    return fields, list(dict.fromkeys(issues))


def _draft_fields(asin: str, candidate: dict, draft: dict) -> dict[str, str]:
    fields = {
        ACTION_COLUMN: CSV_ACTION, "CustomLabel": listing.sku_for_asin(asin),
        "*ConditionID": CSV_CONDITION_NEW, "*Quantity": CSV_QUANTITY,
        "*Format": "FixedPrice", "*Duration": "GTC", "VAT%": f"{listing.VAT_PERCENTAGE:g}",
        "*Title": str(draft.get("title") or "").strip(),
        "*Description": listing.ebay_safe_description(draft.get("description_html") or ""),
    }
    try:
        price = listing.canonical_price(candidate.get("ebay_price"))
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        price = 0
    if math.isfinite(price) and price > 0:
        fields["*StartPrice"] = f"{price:.2f}"
    return fields


def _picture_field(asin, draft, offer, http) -> str:
    media = draft.get("media") or {}
    urls = [*(media.get("source_urls") or []), *(offer.get("image_urls") or [])]
    existing = pictures.collect_image_urls(asin, draft, existing_only=True, hosted_urls=urls)
    if not existing:
        # Staging saves only image_count locally. The existing inventory item
        # carries the actual EPS URLs previously sent for this SKU.
        item = http("GET", f"/sell/inventory/v1/inventory_item/{listing.sku_for_asin(asin)}") or {}
        urls = (item.get("product") or {}).get("imageUrls") or []
        existing = pictures.collect_image_urls(asin, draft, existing_only=True, hosted_urls=urls)
    return "|".join(existing)


def _check_item(row, seller, seller_issues, http):
    asin = row.asin
    candidate = get_candidate_by_asin(asin, read_only=True) or {}
    draft = candidate.get("listing_draft") or {}
    if not draft:
        artifact = config.DATA_DIR / "products" / asin / "listing_draft.json"
        if artifact.is_file():
            draft = json.loads(artifact.read_text(encoding="utf-8-sig"))
    offer = candidate.get("offer") or {}
    fields = {**seller, **_draft_fields(asin, candidate, draft)}
    issues = list(seller_issues)
    schema_gaps = []
    unnamed_optional = []
    header = category_header([])
    if not candidate:
        issues.append("No saved evaluation for this ASIN")
    issues.extend(candidate.get("hard_reject_reasons") or [])
    if draft.get("source_asin") and draft["source_asin"] != asin:
        issues.append("Saved listing draft belongs to another ASIN")
    variation = str(offer.get("variation_label") or "").strip()
    if variation and variation.casefold() not in fields["*Title"].casefold():
        issues.append("Saved draft title is missing the selected variation")
    if len(fields["*Title"]) > 80:
        issues.append("Draft title exceeds the 80-character eBay limit")
    try:
        fields["PicURL"] = _picture_field(asin, draft, offer, http)
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        issues.append(f"PicURL: {exc}")
    if not fields.get("PicURL"):
        issues.append("PicURL: no already-hosted eBay picture URLs verified")
    if offer.get("title") or fields["*Title"]:
        try:
            specifics = taxonomy.verified_listing_specifics(
                asin, offer.get("title") or candidate.get("title", ""), fields["*Title"],
                offer, http=http, evidence_only=True,
            )
            category = specifics["category_id"]
            if not re.fullmatch(r"[0-9]+", category):
                raise ValueError("Invalid taxonomy category ID")
            fields["*Category"] = category
            definitions = specifics["definitions"]
            unnamed_optional = [
                f"Taxonomy aspect {index} (unnamed)"
                for index, definition in enumerate(definitions, start=1)
                if not str(definition.get("localizedAspectName") or "").strip()
                and (definition.get("aspectConstraint") or {}).get("aspectRequired") is False
            ]
            try:
                header = category_header(definitions)
            except ValueError as exc:
                schema_gaps.append(str(exc))
            for col in header:
                if col.startswith(("*C:", "C:")):
                    values = specifics["aspects"].get(col.split(":", 1)[1], [])
                    fields[col] = "|".join(values)
        except (httpx.HTTPError, RuntimeError, ValueError, KeyError) as exc:
            issues.append(f"Taxonomy: {exc}")
    filled = [col for col in header if fields.get(col)]
    missing = [col for col in header if not fields.get(col)
               and (col.startswith("*") or col == "PicURL" or col in POLICIES.values())]
    missing.extend(schema_gaps)
    unmapped = [col for col in header if col.startswith("C:") and col not in filled]
    unmapped.extend(unnamed_optional)
    reasons = list(issues)
    if missing:
        reasons.append("Missing required fields: " + ", ".join(missing))
    return header, fields, {
        "line": row.line_no, "asin": asin, "category": fields.get("*Category"),
        "filled": filled, "missing": missing, "unmapped": unmapped,
        "skipped_reason": "; ".join(dict.fromkeys(reasons)),
    }


def export_rows(rows: list[UploadRow], *, http=None, output_root: Path | None = None,
                draft: bool = False) -> dict:
    """Check queued ASINs, then atomically expose the files and their report."""
    if draft:
        raise ValueError(DRAFT_UNVERIFIED)
    requester = http or production_get
    groups: dict[str, list[dict[str, str]]] = {}
    headers: dict[str, list[str]] = {}
    checks = []
    seller = None
    for row in rows:
        if row.state != "queued" or not normalize_asin(row.asin):
            checks.append({"line": row.line_no, "asin": row.asin, "category": None,
                           "filled": [], "missing": [], "unmapped": [],
                           "skipped_reason": row.reason or "Invalid ASIN"})
            continue
        if seller is None:
            seller = _account_fields(requester)
        try:
            header, fields, check = _check_item(row, *seller, requester)
        except (sqlite3.DatabaseError, OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
            checks.append({"line": row.line_no, "asin": row.asin, "category": None,
                           "filled": [], "missing": [col for col in category_header([])
                               if col.startswith("*") or col == "PicURL" or col in POLICIES.values()],
                           "unmapped": [], "skipped_reason": f"Unreadable listing evidence: {exc}"})
            continue
        checks.append(check)
        if check["skipped_reason"]:
            continue
        category = fields["*Category"]
        if category in headers and headers[category] != header:
            check["skipped_reason"] = "Taxonomy schema changed during the export"
            continue
        headers[category] = header
        groups.setdefault(category, []).append(fields)

    root = (output_root or config.DATA_DIR / "csv_export").resolve()
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    with tempfile.TemporaryDirectory(dir=root) as temp:
        staging = Path(temp) / "files"
        staging.mkdir()
        files = []
        for category, values in groups.items():
            filename = f"category-{category}.csv"
            (staging / filename).write_bytes(csv_bytes(headers[category], values))
            files.append(filename)
        written = sum(len(group) for group in groups.values())
        report = {"written": written, "skipped": len(checks) - written, "items": checks}
        (staging / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        dest = root / stamp
        try:
            staging.rename(dest)
        except FileExistsError:
            dest = root / f"{stamp}-{Path(temp).name}"
            staging.rename(dest)
    return {"files": [str(dest / name) for name in files], "report": str(dest / "report.json"),
            "written": written, "skipped": report["skipped"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("items", nargs="*", help="Amazon.de links or ASINs (default: upload_items.txt)")
    parser.add_argument("--file", help="Select another .txt list in the Desk upload folder")
    parser.add_argument("--output-dir", type=Path, help="Parent folder for timestamped exports")
    parser.add_argument("--draft", action="store_true", help="Require a verified Create-Drafts action")
    args = parser.parse_args(argv)
    if args.draft:
        parser.error(DRAFT_UNVERIFIED)
    if args.items and args.file:
        parser.error("Choose ASINs or an upload list")
    try:
        rows = parse_upload_text("\n".join(args.items)) if args.items else read_upload_file(resolve_upload_file(args.file))
        result = export_rows(rows, output_root=args.output_dir)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["skipped"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
