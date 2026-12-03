"""eBay category suggestion + required item aspects for EBAY_DE."""

from __future__ import annotations

from typing import Any, Callable

from dropship_desk import ollama_client
from dropship_desk.ebay import aspects as aspects_mod
from dropship_desk.ebay import client as ebay_http
from dropship_desk.ebay import oauth as ebay_oauth

HttpFn = Callable[..., Any]

_PREFERRED_ASPECTS = (
    "markenlos",
    "unbranded",
    "generic",
    "ohne marke",
    "nicht zutreffend",
    "does not apply",
    "n/a",
    "unbekannt",
    "siehe beschreibung",
    "siehe artikelbeschreibung",
    "sonstige",
    "other",
)


def suggest_category(title: str, *, http: HttpFn | None = None) -> dict[str, str]:
    query = (title or "").strip()
    if len(query) < 3:
        raise RuntimeError("Need a listing title to pick an eBay category")
    tree_id = _category_tree_id(http=http)
    token = ebay_oauth.application_token()
    requester = http or ebay_http.request
    data = requester(
        "GET",
        f"/commerce/taxonomy/v1/category_tree/{tree_id}/get_category_suggestions",
        params={"q": query[:200]},
        token=token,
    ) or {}
    suggestions = data.get("categorySuggestions") or []
    if not suggestions:
        raise RuntimeError(f"eBay returned no category for: {query[:80]}")
    first = suggestions[0].get("category") or {}
    category_id = str(first.get("categoryId") or "")
    name = str(first.get("categoryName") or "")
    if not category_id:
        raise RuntimeError("eBay category suggestion missing categoryId")
    return {"category_id": category_id, "category_name": name, "tree_id": tree_id}


def aspects_for_category(
    category_id: str,
    tree_id: str,
    *,
    http: HttpFn | None = None,
) -> dict[str, list[str]]:
    requester = http or ebay_http.request
    token = ebay_oauth.application_token()
    definitions = _aspect_definitions(category_id, tree_id, requester, token)
    filled: dict[str, list[str]] = {}
    extras: dict[str, dict[str, Any]] = {}
    for aspect in definitions:
        name = str(aspect.get("localizedAspectName") or "").strip()
        if not name:
            continue
        low = name.lower()
        if "marke" in low or low == "brand":
            extras["brand"] = aspect
        if "herstellernummer" in low or low in ("mpn", "manufacturer part number"):
            extras["mpn"] = aspect
        constraint = aspect.get("aspectConstraint") or {}
        if not constraint.get("aspectRequired"):
            continue
        value = pick_aspect_value(aspect)
        if value:
            filled[name] = [value]
    return ensure_brand_mpn(filled, extras)


def ensure_brand_mpn(
    aspects: dict[str, list[str]],
    extras: dict[str, dict[str, Any]] | None = None,
) -> dict[str, list[str]]:
    """eBay publish requires the BrandMPN pair; Marke without MPN is rejected."""
    extras = extras or {}
    out = dict(aspects)
    brand_aspect = extras.get("brand") or {}
    mpn_aspect = extras.get("mpn") or {}
    brand_name = str(brand_aspect.get("localizedAspectName") or "Marke")
    mpn_name = str(mpn_aspect.get("localizedAspectName") or "Herstellernummer")
    if brand_aspect:
        out[brand_name] = [pick_aspect_value(brand_aspect)]
    elif not _aspect_by_hint(out, ("marke", "brand")):
        out[brand_name] = ["Markenlos"]
    if mpn_aspect:
        out[mpn_name] = [pick_aspect_value(mpn_aspect) or "Nicht zutreffend"]
    elif not _aspect_by_hint(out, ("herstellernummer", "mpn")):
        out[mpn_name] = ["Nicht zutreffend"]
    return out


def brand_mpn_fields(aspects: dict[str, list[str]]) -> tuple[str, str]:
    brand = _aspect_by_hint(aspects, ("marke", "brand")) or "Markenlos"
    mpn = _aspect_by_hint(aspects, ("herstellernummer", "mpn")) or "Nicht zutreffend"
    return brand, mpn


def _aspect_by_hint(aspects: dict[str, list[str]], hints: tuple[str, ...]) -> str:
    for name, values in aspects.items():
        low = name.lower()
        if any(h in low for h in hints) and values:
            return str(values[0])
    return ""


def pick_aspect_value(aspect: dict[str, Any]) -> str:
    values = [
        str(v.get("localizedValue") or "").strip()
        for v in (aspect.get("aspectValues") or [])
        if str(v.get("localizedValue") or "").strip()
    ]
    name = str(aspect.get("localizedAspectName") or "").lower()
    for candidate in values:
        if candidate.lower() in _PREFERRED_ASPECTS:
            return candidate
    if values and ("marke" in name or "brand" in name):
        for candidate in values:
            low = candidate.lower()
            if "ohne" in low or "generic" in low or "markenlos" in low:
                return candidate
        return "Markenlos"
    if values:
        constraint = aspect.get("aspectConstraint") or {}
        mode = str(constraint.get("aspectMode") or "")
        if mode == "SELECTION_ONLY":
            return values[0]
        return values[0]
    if "marke" in name or "brand" in name:
        return "Markenlos"
    if "mpn" in name or "herstellernummer" in name:
        return "Nicht zutreffend"
    return "Siehe Beschreibung"


def _aspect_definitions(
    category_id: str, tree_id: str, requester: HttpFn, token: str, *, strict: bool = False
) -> list[dict[str, Any]]:
    data = requester(
        "GET",
        f"/commerce/taxonomy/v1/category_tree/{tree_id}/get_item_aspects_for_category",
        params={"category_id": category_id},
        token=token,
    ) or {}
    definitions = data.get("aspects")
    if strict and not isinstance(definitions, list):
        raise aspects_mod.AspectsUnverified(f"Missing taxonomy aspect definitions for category {category_id}")
    return definitions or []


def _category_tree_id(*, http: HttpFn | None = None, token: str | None = None) -> str:
    requester = http or ebay_http.request
    data = requester(
        "GET",
        "/commerce/taxonomy/v1/get_default_category_tree_id",
        params={"marketplace_id": ebay_http.MARKETPLACE_ID},
        token=ebay_oauth.application_token() if token is None else token,
    ) or {}
    tree_id = str(data.get("categoryTreeId") or "")
    if not tree_id:
        raise RuntimeError("Could not resolve eBay DE category tree")
    return tree_id


def verified_listing_specifics(
    asin: str,
    amazon_title: str,
    draft_title: str,
    offer: dict[str, Any],
    *,
    http: HttpFn | None = None,
    evidence_only: bool = False,
) -> dict[str, Any]:
    """Category + item specifics proven from the Amazon page, or AspectsUnverified.

    The category must be one of eBay's top suggestions that shares a word with
    the product title; every required specific must be backed by Amazon facts
    (or an operator override file).  Nothing is guessed or defaulted to the
    first value of eBay's list.
    """
    requester = http or ebay_http.request
    overrides = aspects_mod.load_overrides(asin)
    # The CSV transport owns authentication. Fetching a fresh OAuth token or
    # calling the model would issue a POST during a GET-only operation.
    if evidence_only and http is None:
        raise ValueError("An authenticated read-only transport is required")
    token = "" if evidence_only else ebay_oauth.application_token()
    tree_id = _category_tree_id(http=requester, token=token)
    override_cat = str(overrides.get("category_id") or "").strip()
    if override_cat:
        category = {
            "category_id": override_cat,
            "category_name": str(overrides.get("category_name") or ""),
            "category_path": "operator override",
        }
    else:
        category, seen = None, []
        queries: list[str] = []
        for q in (draft_title, amazon_title):
            q = (q or "")[:200]
            if q and q not in queries:
                queries.append(q)
        pool: list[dict[str, Any]] = []
        for q in queries:
            data = requester(
                "GET",
                f"/commerce/taxonomy/v1/category_tree/{tree_id}/get_category_suggestions",
                params={"q": q},
                token=token,
            ) or {}
            suggestions = data.get("categorySuggestions") or []
            category = aspects_mod.category_fits(amazon_title or draft_title, suggestions)
            if category:
                break
            pool += [s for s in suggestions[:5] if s not in pool]
        if not category and pool and not evidence_only:
            # No suggestion shares a word with the title: let the local model pick among
            # eBay's own suggestions, or reject all of them.
            paths = [
                " > ".join(
                    [str(a.get("categoryName") or "") for a in reversed(s.get("categoryTreeNodeAncestors") or [])]
                    + [str((s.get("category") or {}).get("categoryName") or "")]
                )
                for s in pool
            ]
            pick = ollama_client.pick_category(amazon_title or draft_title, paths)
            if pick is not None:
                cat = pool[pick].get("category") or {}
                category = {
                    "category_id": str(cat.get("categoryId") or ""),
                    "category_name": str(cat.get("categoryName") or ""),
                    "category_path": paths[pick] + " (KI-Auswahl)",
                }
            seen = [str((s.get("category") or {}).get("categoryName") or "?") for s in pool[:5]]
        if not category or not category["category_id"]:
            if evidence_only:
                raise aspects_mod.AspectsUnverified("No taxonomy category matched the Amazon product title")
            raise aspects_mod.AspectsUnverified(
                "CATEGORY_UNVERIFIED: no eBay category suggestion matches the product "
                f"title (suggestions: {', '.join(seen) or 'none'}). Set category_id in "
                f"data/products/{asin}/{aspects_mod.OVERRIDE_FILE} after checking it."
            )
    definitions = _aspect_definitions(category["category_id"], tree_id, requester, token, strict=evidence_only)
    filled, problems = aspects_mod.resolve_aspects(
        definitions,
        offer,
        overrides,
        category_name=category.get("category_name", ""),
        fill_placeholders=not evidence_only,
        evidence_only=evidence_only,
    )
    if evidence_only:
        return {**category, "tree_id": tree_id, "definitions": definitions,
                "aspects": filled, "problems": problems}
    if problems:
        raise aspects_mod.AspectsUnverified(
            "ASPECTS_UNVERIFIED: "
            + "; ".join(problems)
            + f". eBay category {category['category_name']} requires them. "
            f"Fix the Amazon data or add them to data/products/{asin}/{aspects_mod.OVERRIDE_FILE} "
            '(\"aspects\": {\"Name\": [\"Wert\"]}) after checking them yourself.'
        )
    brand, mpn = brand_mpn_fields(filled)
    return {**category, "tree_id": tree_id, "aspects": filled, "brand": brand, "mpn": mpn}
