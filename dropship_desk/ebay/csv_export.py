"""Generate category-specific eBay.de Seller Hub files for manual upload.

Works without eBay API access. Everything comes from local files in DATA_DIR:
  ebay_templates/*.csv                Seller Hub category templates (one per category)
  ebay_templates/seller.json          seller values keyed by CSV column name
  ebay_templates/footer.json          optional description footer, verified sentences only
  products/<ASIN>/ebay_production.json  stored category (or the operator override file)
  products/<ASIN>/hosted_images.json    list of public https picture URLs

After every live upload, download the result file from Seller Hub and record it with
`--results <file>`. A recorded ASIN is never exported again.
"""

from __future__ import annotations

import argparse
import csv
import html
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

from dropship_desk import claim_check, config
from dropship_desk.db import get_candidate_by_asin
from dropship_desk.ebay import aspects as aspects_mod
from dropship_desk.ebay import listing
from dropship_desk.upload_items import (
    UploadRow, normalize_asin, parse_upload_text, published_listing_state, read_upload_file,
    resolve_upload_file,
)

# "Add" publishes on upload. A draft uses eBay's separate draft template and
# must never fall back to Add.
CSV_ACTION = "Add"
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


# Seller Hub "Neue Entwürfe erstellen" template for eBay.de, Version=0.0.2,
# downloaded 2026-12-05. Drafts have no item specifics and no business policies.
DRAFT_ACTION_COLUMN = ACTION_COLUMN.removeprefix("*")
DRAFT_HEADER = [
    DRAFT_ACTION_COLUMN, "Custom label (SKU)", "Category ID", "Title", "UPC", "Price",
    "Quantity", "Item photo URL", "Condition ID", "Description", "Format",
]
DRAFT_PREAMBLE = ("#INFO", "Version=0.0.2", "Template= eBay-draft-listings-template_DE",
                  *[""] * 7)
DRAFT_OPTIONAL = ("UPC",)


def csv_bytes(header: list[str], rows: list[dict[str, str]],
              preamble: tuple[str, ...] = PREAMBLE) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter=";", lineterminator="\r\n")
    writer.writerow(preamble)
    writer.writerow(header)
    for row in rows:
        writer.writerow([row.get(column, "") for column in header])
    return stream.getvalue().encode("utf-8-sig")


SELLER_COLUMNS = (
    "*Location", "*DispatchTimeMax", "*ReturnsAcceptedOption",
    "ShippingProfileName", "ReturnProfileName", "PaymentProfileName",
)
POLICY_COLUMNS = SELLER_COLUMNS[3:]
# Without a template the category's own columns are unknown.
BASE_HEADER = [*PREFIX, *SUFFIX]


# eBay rejects an item specific longer than this (upload error 21919308).
ASPECT_MAX = 65


def _fit_aspect(value: str) -> str:
    """Keep the leading '/'-separated parts that fit; never cut inside a part."""
    kept: list[str] = []
    for part in value.split("/"):
        if len("/".join([*kept, part])) > ASPECT_MAX:
            break
        kept.append(part)
    return "/".join(kept).strip()


def _read_json(path: Path, kind: type):
    """Return an empty value for an absent file; refuse unreadable content."""
    if not path.is_file():
        return kind()
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, kind):
        raise ValueError(f"{path.name} must contain a JSON {kind.__name__}")
    return value


def template_dir() -> Path:
    return config.DATA_DIR / "ebay_templates"


def load_templates(folder: Path) -> dict[str, list[str]]:
    """Map category ID to the column header of each downloaded Seller Hub template."""
    templates: dict[str, list[str]] = {}
    for path in sorted(folder.glob("*.csv")):
        text = path.read_text(encoding="utf-8-sig")
        category = re.search(r"For categoryId:\s*([0-9]+)", text)
        rows = csv.reader(io.StringIO(text, newline=""), delimiter=";")
        header = next((row for row in rows if row and row[0].startswith("*Action(")), None)
        if not category or not header:
            raise ValueError(f"{path.name} is not a readable eBay category template")
        if header[0] != ACTION_COLUMN:
            raise ValueError(f"{path.name} uses an unsupported action column: {header[0]}")
        while header and not header[-1]:
            header.pop()
        if templates.get(category.group(1), header) != header:
            raise ValueError(f"Two different templates for category {category.group(1)}")
        templates[category.group(1)] = header
    return templates


def _seller_fields() -> tuple[dict[str, str], list[str]]:
    try:
        saved = _read_json(template_dir() / "seller.json", dict)
    except (OSError, ValueError) as exc:
        return {}, [f"Unreadable seller values: {exc}"]
    return {column: str(saved[column]).strip() for column in SELLER_COLUMNS
            if saved.get(column) is not None}, []


# Inline styles only: ebay_safe_description removes <style> blocks and classes.
ACCENT = "#0f6e56"
WRAP = ("max-width:720px;margin:0 auto;padding:16px;font-family:Arial,Helvetica,sans-serif;"
        "color:#1a1a1a;line-height:1.5;background:#ffffff;border:1px solid #e5e7eb")
H1 = f"font-size:22px;margin:0 0 14px;padding-bottom:8px;border-bottom:3px solid {ACCENT}"
H2 = f"font-size:16px;margin:20px 0 8px;color:{ACCENT}"
BAR = f"margin:0;padding:10px 14px;font-size:15px;background:{ACCENT};color:#ffffff"


def _footer() -> str:
    """Boxes below the product text, from the operator's own verified sentences.

    ebay_templates/footer.json is a list of [title, [line, ...]]. Without the file
    there is no footer; the shop's stock texts are unverified and are never used.
    """
    boxes = []
    for title, lines in _read_json(template_dir() / "footer.json", list):
        items = "".join(f'<li style="margin:5px 0">{html.escape(str(x))}</li>' for x in lines)
        boxes.append(f'<div style="margin-top:12px;border:1px solid #dddddd"><h3 style="{BAR}">'
                     f'{html.escape(str(title))}</h3><ul style="margin:10px 0;padding:0 14px 0 32px;'
                     f'font-size:14px">{items}</ul></div>')
    return "".join(boxes)


def _description(draft: dict) -> str:
    listed = any(draft.get(key) for key in ("advantages", "functions"))
    if not draft.get("intro_html") and (draft.get("description_html") or not listed):
        return str(draft.get("description_html") or "")
    parts = [f'<h1 style="{H1}">{html.escape(str(draft.get("title") or ""))}</h1>',
             str(draft.get("intro_html") or "")]
    for title, key in (("Vorteile", "advantages"), ("Funktionen &amp; Details", "functions"),
                       ("Lieferumfang", "scope_of_delivery")):
        value = draft.get(key) or []
        lines = [value] if isinstance(value, str) else value
        items = "".join(f'<li style="margin:4px 0">{html.escape(str(x))}</li>'
                        for x in lines if str(x).strip())
        if items:
            parts.append(f'<h2 style="{H2}">{title}</h2><ul style="margin:0 0 8px;'
                         f'padding-left:20px">{items}</ul>')
    return f'<div style="{WRAP}">{"".join(parts)}{_footer()}</div>'


def _draft_fields(asin: str, candidate: dict, draft: dict) -> dict[str, str]:
    fields = {
        ACTION_COLUMN: CSV_ACTION, "CustomLabel": listing.sku_for_asin(asin),
        "*ConditionID": CSV_CONDITION_NEW, "*Quantity": CSV_QUANTITY,
        "*Format": "FixedPrice", "*Duration": "GTC", "VAT%": f"{listing.VAT_PERCENTAGE:g}",
        "*Title": str(draft.get("title") or "").strip(),
        "*Description": listing.ebay_safe_description(_description(draft)),
    }
    try:
        price = listing.canonical_price(candidate.get("ebay_price"))
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        price = 0
    if math.isfinite(price) and price > 0:
        fields["*StartPrice"] = f"{price:.2f}"
    return fields


def _picture_field(asin: str) -> str:
    urls = _read_json(config.DATA_DIR / "products" / asin / "hosted_images.json", list)
    for url in urls:
        # Amazon's own picture URLs must never reach a listing.
        if not isinstance(url, str) or not url.startswith("https://") or "amazon" in url.casefold() or "|" in url:
            raise ValueError(f"Unusable hosted picture URL: {url}")
    return "|".join(urls[:24])


def _stored_category(asin: str, overrides: dict) -> tuple[str, str]:
    saved = _read_json(config.DATA_DIR / "products" / asin / "ebay_production.json", dict)
    source = overrides if overrides.get("category_id") else saved
    category = str(source.get("category_id") or "").strip()
    return category, str(source.get("category_name") or "")


def _item_evidence(asin: str):
    """Saved evaluation, base fields and the reasons that block any file for this ASIN."""
    candidate = get_candidate_by_asin(asin, read_only=True) or {}
    draft = candidate.get("listing_draft") or _read_json(
        config.DATA_DIR / "products" / asin / "listing_draft.json", dict)
    offer = candidate.get("offer") or {}
    fields = _draft_fields(asin, candidate, draft)
    issues = []
    live = published_listing_state(asin, "production")
    if live:
        issues.append(f"Already live on eBay: item {live.get('listing_id') or 'unknown'}")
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
        fields["PicURL"] = _picture_field(asin)
    except (OSError, ValueError) as exc:
        issues.append(f"PicURL: {exc}")
    overrides = aspects_mod.load_overrides(asin)
    dropped: list[str] = []
    if not issues:
        # Last gate before a file: only statements backed by the Amazon facts go out.
        try:
            checked, dropped = claim_check.check_draft(draft, candidate)
            fields["*Description"] = listing.ebay_safe_description(_description(checked))
        except claim_check.ClaimCheckError as exc:
            issues.append(str(exc))
    return offer, fields, issues, overrides, dropped


def _report(row, fields, header, missing, unmapped, issues, dropped):
    reasons = list(issues)
    if missing:
        reasons.append("Missing required fields: " + ", ".join(missing))
    return {
        "line": row.line_no, "asin": row.asin, "category": fields.get("*Category") or fields.get("Category ID"),
        "filled": [col for col in header if fields.get(col)], "missing": missing,
        "unmapped": unmapped, "skipped_reason": "; ".join(dict.fromkeys(reasons)),
        "claims_dropped": dropped,
    }


def _check_draft_item(row):
    _, fields, issues, overrides, dropped = _item_evidence(row.asin)
    category, _ = _stored_category(row.asin, overrides)
    if not category:
        issues.append("Category unknown: no stored category for this ASIN")
    values = {
        DRAFT_ACTION_COLUMN: "Draft", "Custom label (SKU)": fields["CustomLabel"],
        "Category ID": category, "Title": fields["*Title"], "Price": fields.get("*StartPrice", ""),
        "Quantity": CSV_QUANTITY, "Item photo URL": fields.get("PicURL", ""),
        "Condition ID": "NEW", "Description": fields["*Description"], "Format": "FixedPrice",
    }
    missing = [col for col in DRAFT_HEADER if not values.get(col) and col not in DRAFT_OPTIONAL]
    return DRAFT_HEADER, values, _report(row, values, DRAFT_HEADER, missing, [], issues, dropped)


def _check_item(row, seller, seller_issues, templates):
    offer, fields, issues, overrides, dropped = _item_evidence(row.asin)
    fields = {**seller, **fields}
    issues = [*seller_issues, *issues]
    category, category_name = _stored_category(row.asin, overrides)
    header = BASE_HEADER
    if not category:
        issues.append("Category unknown: no stored category for this ASIN")
    else:
        fields["*Category"] = category
        if category not in templates:
            issues.append(f"No template for category {category} {category_name}".rstrip())
        else:
            header = templates[category]
            definitions = [
                {"localizedAspectName": col.split(":", 1)[1],
                 "aspectConstraint": {"aspectRequired": col.startswith("*")}}
                for col in header if col.startswith(("*C:", "C:"))
            ]
            values, _ = aspects_mod.resolve_aspects(
                definitions, offer, overrides, category_name=category_name, evidence_only=True)
            for col in header:
                if col.startswith(("*C:", "C:")):
                    found = map(_fit_aspect, values.get(col.split(":", 1)[1], []))
                    fields[col] = "|".join(v for v in found if v)
    missing = [col for col in header if not fields.get(col)
               and (col.startswith("*") or col == "PicURL" or col in POLICY_COLUMNS)]
    unmapped = [col for col in header if col.startswith("C:") and not fields.get(col)]
    return header, fields, _report(row, fields, header, missing, unmapped, issues, dropped)


def export_rows(rows: list[UploadRow], *, output_root: Path | None = None,
                draft: bool = False) -> dict:
    """Check queued ASINs, then atomically expose the files and their report."""
    if not isinstance(draft, bool):
        raise ValueError("draft must be true or false")
    # Drafts need neither category templates nor seller values.
    templates = {} if draft else load_templates(template_dir())
    seller, seller_issues = ({}, []) if draft else _seller_fields()
    required = ([col for col in DRAFT_HEADER if col not in DRAFT_OPTIONAL] if draft else
                [col for col in BASE_HEADER
                 if col.startswith("*") or col == "PicURL" or col in POLICY_COLUMNS])
    groups: dict[str, list[dict[str, str]]] = {}
    headers: dict[str, list[str]] = {}
    checks = []
    for row in rows:
        if row.state != "queued" or not normalize_asin(row.asin):
            checks.append({"line": row.line_no, "asin": row.asin, "category": None,
                           "filled": [], "missing": [], "unmapped": [],
                           "skipped_reason": row.reason or "Invalid ASIN"})
            continue
        try:
            header, fields, check = (_check_draft_item(row) if draft
                                     else _check_item(row, seller, seller_issues, templates))
        except (sqlite3.DatabaseError, OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
            checks.append({"line": row.line_no, "asin": row.asin, "category": None,
                           "filled": [], "missing": required,
                           "unmapped": [], "skipped_reason": f"Unreadable listing evidence: {exc}"})
            continue
        checks.append(check)
        if check["skipped_reason"]:
            continue
        category = check["category"]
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
            filename = f"{'draft-' if draft else ''}category-{category}.csv"
            preamble = DRAFT_PREAMBLE if draft else PREAMBLE
            (staging / filename).write_bytes(csv_bytes(headers[category], values, preamble))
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


def export_revision(asins: list[str], *, output_root: Path | None = None) -> dict:
    """Write a file that replaces only the description of recorded live items."""
    header = [ACTION_COLUMN, "ItemID", "*Description"]
    rows, skipped = [], []
    for value in asins:
        asin = normalize_asin(value)
        live = published_listing_state(asin, "production") if asin else None
        if not live or not str(live.get("listing_id") or "").isdigit():
            skipped.append({"asin": value, "skipped_reason": "Not recorded as live"})
            continue
        candidate = get_candidate_by_asin(asin, read_only=True) or {}
        draft = candidate.get("listing_draft") or _read_json(
            config.DATA_DIR / "products" / asin / "listing_draft.json", dict)
        try:
            draft, _ = claim_check.check_draft(draft, candidate)
        except claim_check.ClaimCheckError as exc:
            skipped.append({"asin": asin, "skipped_reason": str(exc)})
            continue
        text = listing.ebay_safe_description(_description(draft))
        if not text:
            skipped.append({"asin": asin, "skipped_reason": "No saved description"})
            continue
        rows.append({ACTION_COLUMN: "Revise", "ItemID": str(live["listing_id"]), "*Description": text})
    files = []
    if rows:
        root = (output_root or config.DATA_DIR / "csv_export").resolve()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        (root / stamp).mkdir(parents=True)
        path = root / stamp / "revise-description.csv"
        path.write_bytes(csv_bytes(header, rows))
        files.append(str(path))
    return {"files": files, "written": len(rows), "skipped": skipped}


def record_results(path: Path) -> dict:
    """Mark every ASIN that a Seller Hub result file reports as listed."""
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252")
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=";")
    if not {"Action", "Status", "ItemID", "CustomLabel"} <= set(reader.fieldnames or []):
        raise ValueError(f"{path.name} is not an eBay upload result file")
    recorded, ignored = {}, []
    for row in reader:
        label, item_id = (row["CustomLabel"] or "").strip(), (row["ItemID"] or "").strip()
        asin = normalize_asin(label.removeprefix("DD-"))
        if (row["Action"] != "Add" or row["Status"] not in ("Success", "Warning")
                or not item_id.isdigit() or not asin or listing.sku_for_asin(asin) != label):
            ignored.append({"sku": label, "status": row["Status"]})
            continue
        state = listing.load_listing_state(asin, "production")
        state.update(status="published", listing_id=item_id, error="")
        listing.save_listing_state(asin, state, "production")
        recorded[asin] = item_id
    return {"recorded": recorded, "ignored": ignored}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("items", nargs="*", help="Amazon.de links or ASINs (default: upload_items.txt)")
    parser.add_argument("--file", help="Select another .txt list in the Desk upload folder")
    parser.add_argument("--output-dir", type=Path, help="Parent folder for timestamped exports")
    parser.add_argument("--draft", action="store_true", help="Write eBay draft files; nothing goes live on upload")
    parser.add_argument("--results", type=Path, help="Record the listed items of a Seller Hub result file")
    parser.add_argument("--revise", action="store_true",
                        help="Replace the description of the named live items")
    parser.add_argument("--host-images", action="store_true",
                        help="Publish the named items' photos to listing-images/ and push")
    args = parser.parse_args(argv)
    if args.host_images:
        from dropship_desk.ebay.image_host import host_images
        try:
            print(json.dumps({item: host_images(item) for item in args.items}, indent=2))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        return 0
    if args.revise:
        result = export_revision(args.items, output_root=args.output_dir)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["written"] and not result["skipped"] else 1
    if args.results:
        try:
            print(json.dumps(record_results(args.results), indent=2))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        return 0
    if args.items and args.file:
        parser.error("Choose ASINs or an upload list")
    try:
        rows = parse_upload_text("\n".join(args.items)) if args.items else read_upload_file(resolve_upload_file(args.file))
        result = export_rows(rows, output_root=args.output_dir, draft=args.draft)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["skipped"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
