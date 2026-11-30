"""Generate category-specific eBay.de Seller Hub files for manual upload."""

from __future__ import annotations

import csv
import io
from typing import Any

# New listing action specified by the operator. The category template supplies
# no Create-Drafts action, so a request for a draft must never fall back to Add.
CSV_ACTION = "Add"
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
        name = definition["localizedAspectName"].strip()
        if not name:
            raise ValueError("Taxonomy returned an unnamed aspect")
        required = definition["aspectConstraint"]["aspectRequired"]
        if not isinstance(required, bool):
            raise ValueError(f"Taxonomy required flag unavailable for {name}")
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
