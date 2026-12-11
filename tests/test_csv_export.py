import codecs
import csv
import io
import json
from pathlib import Path

import httpx
import pytest

from dropship_desk import claim_check, config
from dropship_desk.ebay import csv_export
from dropship_desk.upload_items import parse_upload_text

FIXTURE = Path(__file__).parent / "fixtures" / "ebay_csv_template_header.txt"
SELLER = {"*Location": "Hamburg", "*DispatchTimeMax": 0, "*ReturnsAcceptedOption": "ReturnsNotAccepted",
          "ShippingProfileName": "Versand DE", "ReturnProfileName": "Rückgabe DE",
          "PaymentProfileName": "Zahlung DE"}


def template(folder, category, columns, name=None):
    header = [*csv_export.PREFIX, *columns, *csv_export.SUFFIX]
    path = folder / (name or f"{category}.csv")
    path.write_text("Info;Version=1.0.0;Template=fx_category_template_EBAY_DE\n" + ";".join(header)
                    + f"\n;;\nInfo;>>> For categoryId:  {category}\n", encoding="utf-8-sig")
    return header


def test_real_de_template_header_is_covered_by_the_fixed_columns(tmp_path):
    expected = FIXTURE.read_text(encoding="utf-8").strip().split(";")
    columns = [col for col in expected if col.startswith(("*C:", "C:"))]
    assert template(tmp_path, "169291", columns) == expected
    assert csv_export.load_templates(tmp_path) == {"169291": expected}


def test_conflicting_or_unreadable_templates_are_refused(tmp_path):
    template(tmp_path, "1", ["C:Farbe"])
    template(tmp_path, "1", ["C:Marke"], name="other.csv")
    with pytest.raises(ValueError, match="Two different"):
        csv_export.load_templates(tmp_path)
    (tmp_path / "other.csv").write_text("Info;nothing", encoding="utf-8")
    with pytest.raises(ValueError, match="not a readable"):
        csv_export.load_templates(tmp_path)


def test_csv_bytes_preserve_description_bom_and_crlf():
    header = csv_export.BASE_HEADER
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
        pytest.fail("the export must not use the network")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    monkeypatch.setattr(claim_check, "ask_judge", lambda facts, claim: {"supported": True, "quote": facts})
    folder = tmp_path / "ebay_templates"
    folder.mkdir()
    template(folder, "123", ["*C:Marke", "C:Farbe", "C:Unbekannt"])
    template(folder, "456", ["*C:Farbe"])
    (folder / "seller.json").write_text(json.dumps(SELLER), encoding="utf-8")
    items = {}
    for asin, category in [("B000000001", "123"), ("B000000002", "123"), ("B000000003", "456")]:
        items[asin] = {
            "ebay_price": 24.995, "offer": {"title": "Taschen", "specs": {"Marke": "Test", "Farbe": "Rot"}},
            "listing_draft": {"title": "Taschen", "description_html": "<p>Rot</p>"},
        }
        product = tmp_path / "products" / asin
        product.mkdir(parents=True)
        (product / "ebay_production.json").write_text(json.dumps({"category_id": category}))
        (product / "hosted_images.json").write_text(json.dumps(["https://img.example/1.jpg", "https://img.example/2.jpg"]))
    monkeypatch.setattr(csv_export, "get_candidate_by_asin", lambda asin, *, read_only: items.get(asin))
    return items, tmp_path


def read_category(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        next(f)
        return list(csv.DictReader(f, delimiter=";"))


def checks(result):
    return json.loads(Path(result["report"]).read_text(encoding="utf-8"))["items"]


def test_groups_verified_rows_and_reports_every_input(batch):
    items, _ = batch
    rows = parse_upload_text("https://www.amazon.de/dp/B000000001\n" + "\n".join(items) + "\ninvalid")
    result = csv_export.export_rows(rows)
    files = {Path(path).name: read_category(path) for path in result["files"]}
    assert set(files) == {"category-123.csv", "category-456.csv"}
    assert len(files["category-123.csv"]) == 2
    row = files["category-123.csv"][0]
    assert row[csv_export.ACTION_COLUMN] == "Add"
    assert (row["*StartPrice"], row["*Quantity"], row["*ConditionID"]) == ("25.00", "1", "1000")
    assert (row["*Location"], row["*DispatchTimeMax"], row["ShippingProfileName"]) == ("Hamburg", "0", "Versand DE")
    assert row["PicURL"] == "https://img.example/1.jpg|https://img.example/2.jpg"
    assert (row["*C:Marke"], row["C:Farbe"], row["C:Unbekannt"]) == ("Test", "Rot", "")
    report = checks(result)
    assert len(report) == 5
    assert "C:Unbekannt" in report[0]["unmapped"]
    assert "duplicate" in report[1]["skipped_reason"]
    assert report[-1]["skipped_reason"] == "no_asin"


def test_missing_required_values_never_emit_a_row(batch):
    items, data = batch
    items["B000000001"]["offer"]["specs"].pop("Marke")
    items["B000000001"]["listing_draft"]["description_html"] = ""
    (data / "products" / "B000000001" / "hosted_images.json").unlink()
    (data / "ebay_templates" / "seller.json").unlink()
    result = csv_export.export_rows(parse_upload_text("B000000001"))
    assert result["files"] == []
    assert {"*C:Marke", "*Description", "PicURL", *csv_export.SELLER_COLUMNS} == set(checks(result)[0]["missing"])


def test_unknown_category_and_absent_template_are_named(batch):
    _, data = batch
    (data / "products" / "B000000001" / "ebay_production.json").unlink()
    (data / "products" / "B000000002" / "ebay_production.json").write_text('{"category_id": "999"}')
    result = csv_export.export_rows(parse_upload_text("B000000001\nB000000002\nB000000003"))
    assert (result["written"], result["skipped"]) == (1, 2)
    first, second, _ = checks(result)
    assert "Category unknown" in first["skipped_reason"]
    assert "No template for category 999" in second["skipped_reason"]


@pytest.mark.parametrize("url", ["https://m.media-amazon.com/x.jpg", "http://img.example/x.jpg", "https://a/x|y"])
def test_unusable_picture_urls_are_rejected(batch, url):
    _, data = batch
    (data / "products" / "B000000001" / "hosted_images.json").write_text(json.dumps([url]))
    result = csv_export.export_rows(parse_upload_text("B000000001"))
    assert result["files"] == [] and "PicURL" in checks(result)[0]["missing"]


def test_unreadable_draft_does_not_drop_good_sibling(batch):
    items, data = batch
    items["B000000001"].pop("listing_draft")
    (data / "products" / "B000000001" / "listing_draft.json").write_text("{invalid", encoding="utf-8")
    result = csv_export.export_rows(parse_upload_text("B000000001\nB000000003"))
    assert (result["written"], result["skipped"]) == (1, 1)


def test_color_of_one_component_cannot_fill_another(batch):
    items, data = batch
    template(data / "ebay_templates", "123", ["*C:Außenfarbe", "*C:Futterfarbe", "C:Grifffarbe"])
    items["B000000001"]["offer"].update(specs={"Außenfarbe": "Rot"}, bullets=["Grifffarbe: Blau"])
    result = csv_export.export_rows(parse_upload_text("B000000001"))
    assert checks(result)[0]["missing"] == ["*C:Futterfarbe"]


def test_draft_file_matches_ebay_template_and_never_says_add(batch):
    _, data = batch
    # Drafts must work without any category template or seller values.
    for path in (data / "ebay_templates").iterdir():
        path.unlink()
    result = csv_export.export_rows(parse_upload_text("B000000001"), draft=True)
    path = Path(result["files"][0])
    assert path.name == "draft-category-123.csv"
    preamble, header, row = list(csv.reader(
        io.StringIO(path.read_text(encoding="utf-8-sig"), newline=""), delimiter=";"))
    assert preamble[:3] == ["#INFO", "Version=0.0.2", "Template= eBay-draft-listings-template_DE"]
    assert header == [
        "Action(SiteID=Germany|Country=DE|Currency=EUR|Version=1193|CC=UTF-8)",
        "Custom label (SKU)", "Category ID", "Title", "UPC", "Price", "Quantity",
        "Item photo URL", "Condition ID", "Description", "Format",
    ]
    values = dict(zip(header, row))
    assert values[csv_export.DRAFT_ACTION_COLUMN] == "Draft"
    assert (values["Category ID"], values["Price"], values["Quantity"]) == ("123", "25.00", "1")
    assert (values["Condition ID"], values["Format"], values["UPC"]) == ("NEW", "FixedPrice", "")
    assert values["Item photo URL"] == "https://img.example/1.jpg|https://img.example/2.jpg"
    assert "Add" not in row


def test_draft_missing_values_never_emit_a_row(batch):
    _, data = batch
    (data / "products" / "B000000001" / "hosted_images.json").unlink()
    (data / "products" / "B000000002" / "ebay_production.json").unlink()
    result = csv_export.export_rows(parse_upload_text("B000000001\nB000000002"), draft=True)
    assert result["files"] == []
    first, second = checks(result)
    assert first["missing"] == ["Item photo URL"]
    assert "Category unknown" in second["skipped_reason"]


def test_draft_flag_must_be_boolean(batch):
    with pytest.raises(ValueError, match="true or false"):
        csv_export.export_rows(parse_upload_text("B000000001"), draft="false")


def test_csv_endpoint_reads_default_and_selected_list(batch, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from dropship_desk import api

    monkeypatch.setenv("UPLOAD_ITEMS_FILE", str(tmp_path / "upload_items.txt"))
    (tmp_path / "upload_items.txt").write_text("B000000001")
    (tmp_path / "selected.txt").write_text("https://www.amazon.de/dp/B000000003")
    client = TestClient(api.create_app())
    path = "/api/upload-items/csv-export"
    for payload, filename in [({}, "category-123.csv"), ({"file": "selected.txt"}, "category-456.csv")]:
        response = client.post(path, json=payload)
        assert response.status_code == 200, response.text
        assert Path(response.json()["files"][0]).name == filename
    assert client.post(path, json={"file": "../bad.txt"}).status_code == 400
    (tmp_path / "upload_items.txt").unlink()
    assert client.post(path, json={}).status_code == 404


def test_cli_accepts_asin_link_and_writes_drafts(batch, capsys):
    assert csv_export.main(["https://www.amazon.de/dp/B000000001"]) == 0
    assert Path(json.loads(capsys.readouterr().out)["files"][0]).is_file()
    assert csv_export.main(["--draft", "B000000001"]) == 0
    assert Path(json.loads(capsys.readouterr().out)["files"][0]).name == "draft-category-123.csv"


def test_description_carries_product_facts_but_no_shop_footer(batch):
    items, _ = batch
    items["B000000001"]["listing_draft"].update(
        intro_html="<p>Rote Tasche.</p>", advantages=["Faltbar"], functions=["Farbe: Rot"],
        scope_of_delivery=["1x Tasche"],
        description_html="<p>Rückgabe 30 Tage, Antwort Mo-Sa 9-18 Uhr</p>")
    result = csv_export.export_rows(parse_upload_text("B000000001"))
    text = read_category(result["files"][0])[0]["*Description"]
    assert "Rote Tasche." in text and "Faltbar" in text and "1x Tasche" in text
    for invented in ("Rückgabe", "Werktage", "Mo–Sa", "Zahlung", "Kontakt", "Fotos"):
        assert invented not in text


def test_long_aspect_keeps_whole_leading_parts_only(batch):
    items, _ = batch
    first, second = "Rot " * 6, "Blau " * 5
    items["B000000001"]["offer"]["specs"].update(Farbe=f"{first.strip()}/{second.strip()}/{'x' * 40}")
    items["B000000001"]["offer"]["specs"].update(Marke="y" * 66)
    result = csv_export.export_rows(parse_upload_text("B000000001"))
    assert checks(result)[0]["missing"] == ["*C:Marke"]
    items["B000000001"]["offer"]["specs"].update(Marke="Test")
    result = csv_export.export_rows(parse_upload_text("B000000001"))
    assert read_category(result["files"][0])[0]["C:Farbe"] == f"{first.strip()}/{second.strip()}"


def test_recorded_result_blocks_a_second_listing(batch, tmp_path, capsys):
    header = "Line Number;Action;Status;ItemID;CustomLabel"
    report = tmp_path / "result.csv"
    report.write_text("\n".join([
        header, "2;Add;Warning;801000000001;DD-B000000001", "3;Add;Failure;;DD-B000000002",
        "4;Add;Success;801000000003;foreign-sku",
    ]), encoding="utf-8-sig")
    assert csv_export.main(["--results", str(report)]) == 0
    assert json.loads(capsys.readouterr().out)["recorded"] == {"B000000001": "801000000001"}
    for draft in (False, True):
        result = csv_export.export_rows(parse_upload_text("B000000001\nB000000002"), draft=draft)
        assert (result["written"], result["skipped"]) == (1, 1)
        assert "Already live on eBay: item 801000000001" in checks(result)[0]["skipped_reason"]
    report.write_text("not;a;result", encoding="utf-8")
    with pytest.raises(SystemExit):
        csv_export.main(["--results", str(report)])


def test_description_is_styled_inline_and_footer_comes_only_from_the_file(batch):
    items, data = batch
    items["B000000001"]["listing_draft"].update(intro_html="<p>Rote Tasche.</p>", advantages=["A <b>"])
    plain = csv_export.export_rows(parse_upload_text("B000000001"))
    text = read_category(plain["files"][0])[0]["*Description"]
    assert 'style="max-width:720px' in text and "A &lt;b&gt;" in text and "R\u00fcckgabe" not in text
    (data / "ebay_templates" / "footer.json").write_text(
        json.dumps([["R\u00fcckgabe", ["14 Tage"]]]), encoding="utf-8")
    styled = csv_export.export_rows(parse_upload_text("B000000001"))
    text = read_category(styled["files"][0])[0]["*Description"]
    assert "R\u00fcckgabe</h3>" in text and "14 Tage</li>" in text and "<style" not in text


def test_revision_changes_only_the_description_of_a_recorded_item(batch, capsys):
    from dropship_desk.ebay import listing
    listing.save_listing_state("B000000001", {"status": "published", "listing_id": "801000000001"},
                               "production")
    assert csv_export.main(["--revise", "B000000001", "B000000002"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["written"] == 1 and result["skipped"][0]["asin"] == "B000000002"
    row, = read_category(result["files"][0])
    assert list(row) == [csv_export.ACTION_COLUMN, "ItemID", "*Description"]
    assert (row[csv_export.ACTION_COLUMN], row["ItemID"]) == ("Revise", "801000000001")
