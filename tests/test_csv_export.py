import codecs
import csv
import io
import json
from pathlib import Path

import httpx
import pytest

from dropship_desk import config
from dropship_desk.ebay import csv_export
from dropship_desk.upload_items import parse_upload_text


def aspect(name, required=False):
    return {"localizedAspectName": name, "aspectConstraint": {"aspectRequired": required}}


def test_header_matches_real_de_template_and_substitutes_category_aspects():
    fixture = Path(__file__).parent / "fixtures" / "ebay_csv_template_header.txt"
    expected = fixture.read_text(encoding="utf-8").strip().split(";")
    definitions = [
        aspect(col.split(":", 1)[1], col.startswith("*"))
        for col in expected if col.startswith(("*C:", "C:"))
    ]
    assert csv_export.category_header(definitions) == expected
    other = csv_export.category_header([aspect("Breite", True), aspect("Farbe")])
    assert other == expected[:11] + ["*C:Breite", "C:Farbe"] + expected[expected.index("PicURL"):]


def test_csv_bytes_preserve_description_bom_and_crlf():
    header = csv_export.category_header([])
    description = '<p title="Maße">Grün; blau</p>\r\n<p>Größe M</p>'
    result = csv_export.csv_bytes(header, [{header[0]: "Add", "*Description": description}])
    assert result.startswith(codecs.BOM_UTF8)
    assert result.endswith(b"\r\n")
    assert b"\n" not in result.replace(b"\r\n", b"")
    preamble, columns, row = list(csv.reader(io.StringIO(result.decode("utf-8-sig"), newline=""), delimiter=";"))
    assert preamble == ["Info", "Version=1.0.0", "Template=fx_category_template_EBAY_DE"]
    assert columns == header
    assert len(row) == len(columns)
    assert dict(zip(columns, row))["*Description"] == description


@pytest.fixture
def batch(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    def no_network(*args, **kwargs):
        pytest.fail("unexpected real network or picture upload")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    from dropship_desk.ebay import pictures
    monkeypatch.setattr(pictures, "upload_local_images", no_network)
    account = {"merchant_location_key": "warehouse", "fulfillment_policy_id": "12",
               "return_policy_id": "13", "payment_policy_id": "14"}
    (tmp_path / "ebay_account_production.json").write_text(json.dumps(account))
    items = {}
    for asin, name in [("B000000001", "Taschen"), ("B000000002", "Taschen"),
                       ("B000000003", "Leuchten")]:
        items[asin] = {
            "ebay_price": 24.995, "offer": {"title": name, "specs": {"Marke": "Test", "Farbe": "Rot"}},
            "listing_draft": {"title": name, "description_html": "<p>Rot</p>"},
        }
    monkeypatch.setattr(csv_export, "get_candidate_by_asin", lambda asin, *, read_only: items.get(asin))
    responses = {
        "fulfillment_policy/12": {"name": "Versand DE", "handlingTime": {"unit": "DAY", "value": 0}},
        "return_policy/13": {"name": "Rückgabe DE", "returnsAccepted": False},
        "payment_policy/14": {"name": "Zahlung DE"},
        "location/warehouse": {"location": {"address": {"city": "Hamburg", "country": "DE"}}},
        "get_default_category_tree_id": {"categoryTreeId": "77"},
    }
    calls = []
    def http(method, path, *, params=None, **kwargs):
        assert method == "GET"
        calls.append(path)
        for tail, response in responses.items():
            if path.endswith("/" + tail):
                return response
        if path.endswith("/get_category_suggestions"):
            name = params["q"]
            return {"categorySuggestions": [{"category": {
                "categoryId": "123" if name == "Taschen" else "456", "categoryName": name,
            }}]}
        if path.endswith("/get_item_aspects_for_category"):
            return {"aspects": [aspect("Marke", True), aspect("Farbe"), aspect("Unbekannt")]
                    if params["category_id"] == "123" else [aspect("Farbe", True)]}
        if "/inventory_item/DD-" in path:
            return {"product": {"imageUrls": ["https://i.ebayimg.com/images/g/example.jpg"]}}
        pytest.fail(f"unexpected GET {path}")
    return items, responses, http, calls


def read_category(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        next(f)
        return list(csv.DictReader(f, delimiter=";"))


def test_groups_verified_rows_and_reports_every_input(batch):
    items, _, http, calls = batch
    rows = parse_upload_text("https://www.amazon.de/dp/B000000001\n" + "\n".join(items) + "\ninvalid")
    result = csv_export.export_rows(rows, http=http)
    files = {Path(path).name: read_category(path) for path in result["files"]}
    assert set(files) == {"category-123.csv", "category-456.csv"}
    assert len(files["category-123.csv"]) == 2
    row = files["category-123.csv"][0]
    assert row[csv_export.ACTION_COLUMN] == "Add"
    assert (row["*StartPrice"], row["*Quantity"], row["*ConditionID"]) == ("25.00", "1", "1000")
    assert (row["*Format"], row["*Duration"], row["*Location"]) == ("FixedPrice", "GTC", "Hamburg")
    assert (row["*DispatchTimeMax"], row["*ReturnsAcceptedOption"]) == ("0", "ReturnsNotAccepted")
    assert [row[k] for k in ("ShippingProfileName", "ReturnProfileName", "PaymentProfileName")] == [
        "Versand DE", "Rückgabe DE", "Zahlung DE",
    ]
    assert (row["*C:Marke"], row["C:Farbe"], row["C:Unbekannt"]) == ("Test", "Rot", "")
    assert "C:Unbekannt" not in files["category-456.csv"][0]
    report = json.loads(Path(result["report"]).read_text(encoding="utf-8"))
    assert len(report["items"]) == 5
    assert report["items"][0]["category"] == "123"
    assert "C:Unbekannt" in report["items"][0]["unmapped"]
    assert "duplicate" in report["items"][1]["skipped_reason"]
    assert report["items"][-1]["skipped_reason"] == "no_asin"
    assert calls.count("/sell/account/v1/payment_policy/14") == 1


def test_missing_required_fields_never_emit_a_row(batch):
    items, responses, http, _ = batch
    asin = "B000000001"
    items[asin]["offer"]["specs"].pop("Marke")
    items[asin]["listing_draft"]["description_html"] = ""
    responses["inventory_item/DD-" + asin] = {"product": {"imageUrls": ["https://m.media-amazon.com/x.jpg"]}}
    responses["location/warehouse"] = {}
    responses["return_policy/13"] = {}
    result = csv_export.export_rows(parse_upload_text(asin + "\nB000000003"), http=http)
    assert result["files"] == []
    report = json.loads(Path(result["report"]).read_text(encoding="utf-8"))
    first, second = report["items"]
    assert first["category"] == "123"
    assert {"*C:Marke", "*Description", "PicURL", "*Location", "ReturnProfileName",
            "*ReturnsAcceptedOption"} == set(first["missing"])
    assert first["skipped_reason"] and second["skipped_reason"]
    assert "*Title" in first["filled"] and "*Description" not in first["filled"]
    assert not list(Path(result["report"]).parent.glob("*.csv"))


def test_draft_cannot_fall_back_to_add(batch):
    _, _, http, calls = batch
    with pytest.raises(ValueError, match="Create-Drafts"):
        csv_export.export_rows(parse_upload_text("B000000001"), draft=True, http=http)
    assert calls == []


def test_unreadable_draft_does_not_drop_good_sibling(batch, tmp_path):
    items, _, http, _ = batch
    asin = "B000000001"
    items[asin].pop("listing_draft")
    artifact = tmp_path / "products" / asin / "listing_draft.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("{invalid", encoding="utf-8")
    result = csv_export.export_rows(parse_upload_text(asin + "\nB000000003"), http=http)
    assert (result["written"], result["skipped"]) == (1, 1)
    assert Path(result["files"][0]).name == "category-456.csv"


def test_legacy_example_location_is_not_evidence(batch):
    _, responses, http, _ = batch
    responses["location/warehouse"] = {"location": {"address": {
        "country": "DE", "city": "Berlin", "addressLine1": "Invalidenstrasse 1"}}}
    result = csv_export.export_rows(parse_upload_text("B000000001"), http=http)
    check = json.loads(Path(result["report"]).read_text(encoding="utf-8"))["items"][0]
    assert check["missing"] == ["*Location"]
    assert "legacy" in check["skipped_reason"]
    assert not result["files"]


def test_production_transport_only_dispatches_authenticated_gets(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(csv_export.oauth, "cached_application_token", lambda env: "")
    token_file = tmp_path / "ebay_oauth_production.json"
    token_file.write_text(json.dumps({"access_token": "unit-test", "env": "production"}))
    requests = []

    def send(client, request, **kwargs):
        requests.append(request)
        assert request.method == "GET"
        assert request.url.host == "api.ebay.com"
        assert request.headers["authorization"] == "Bearer unit-test"
        return httpx.Response(200, json={"name": "Test"})

    monkeypatch.setattr(httpx.Client, "send", send)
    path = "/sell/account/v1/payment_policy/14"
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        with pytest.raises(ValueError):
            csv_export.production_get(method, path)
    assert csv_export.production_get("GET", path) == {"name": "Test"}
    token_file.write_text(json.dumps({"access_token": "wrong-target", "env": "sandbox"}))
    with pytest.raises(RuntimeError, match="production access token"):
        csv_export.production_get("GET", path)
    assert len(requests) == 1


def test_csv_endpoint_reads_default_and_selected_list_with_writes_disabled(batch, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from dropship_desk import api

    _, _, http, _ = batch
    monkeypatch.setattr(csv_export, "production_get", http)
    monkeypatch.setenv("UPLOAD_ITEMS_FILE", str(tmp_path / "upload_items.txt"))
    (tmp_path / "upload_items.txt").write_text("B000000001")
    (tmp_path / "selected.txt").write_text("https://www.amazon.de/dp/B000000003")
    client = TestClient(api.create_app())
    path = "/api/upload-items/csv-export"
    for payload, filename in [({}, "category-123.csv"), ({"file": "selected.txt"}, "category-456.csv")]:
        response = client.post(path, json=payload)
        assert response.status_code == 200, response.text
        result = response.json()
        assert (result["written"], result["skipped"]) == (1, 0)
        assert Path(result["files"][0]).name == filename
        assert Path(result["report"]).is_file()
    assert client.post(path, json={"file": "../bad.txt"}).status_code == 400
    (tmp_path / "upload_items.txt").unlink()
    assert client.post(path, json={}).status_code == 404


def test_cli_accepts_asin_link_and_refuses_unsupported_draft(batch, monkeypatch, capsys):
    _, _, http, _ = batch
    monkeypatch.setattr(csv_export, "production_get", http)
    assert csv_export.main(["https://www.amazon.de/dp/B000000001"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert Path(result["files"][0]).is_file()
    with pytest.raises(SystemExit) as exit_info:
        csv_export.main(["--draft", "B000000001"])
    assert exit_info.value.code == 2
    assert "Create-Drafts" in capsys.readouterr().err


def test_color_of_one_component_cannot_fill_another(batch):
    items, responses, http, _ = batch
    asin = "B000000001"
    items[asin]["offer"]["specs"] = {"Außenfarbe": "Rot", "Futterfarbe": None}
    items[asin]["offer"]["bullets"] = ["Grifffarbe: Blau"]
    colors = [{"localizedValue": "Rot"}, {"localizedValue": "Blau"}]
    responses["get_item_aspects_for_category"] = {"aspects": [
        {**aspect(name, required), "aspectValues": colors} for name, required in
        [("Außenfarbe", True), ("Futterfarbe", True), ("Grifffarbe", False)]
    ]}
    result = csv_export.export_rows(parse_upload_text(asin), http=http)
    assert result["written"] == 0
    check = json.loads(Path(result["report"]).read_text(encoding="utf-8"))["items"][0]
    assert check["missing"] == ["*C:Futterfarbe"]
    assert {"*C:Außenfarbe", "C:Grifffarbe"} <= set(check["filled"])


def test_unnamed_optional_aspect_is_omitted_and_reported(batch):
    _, responses, http, _ = batch
    responses["get_item_aspects_for_category"] = {"aspects": [aspect("Marke", True), aspect("")]}
    result = csv_export.export_rows(parse_upload_text("B000000001"), http=http)
    assert result["written"] == 1
    row = read_category(result["files"][0])[0]
    assert "C:" not in row and row["*C:Marke"] == "Test"
    check = json.loads(Path(result["report"]).read_text(encoding="utf-8"))["items"][0]
    assert any("unnamed" in detail for detail in check["unmapped"])


def test_unreadable_account_cache_yields_a_check_report(batch, tmp_path):
    _, _, http, _ = batch
    (tmp_path / "ebay_account_production.json").write_text("[]")
    result = csv_export.export_rows(parse_upload_text("B000000001"), http=http)
    assert result["files"] == []
    check = json.loads(Path(result["report"]).read_text(encoding="utf-8"))["items"][0]
    assert "ShippingProfileName" in check["missing"]
    assert check["category"] == "123"
