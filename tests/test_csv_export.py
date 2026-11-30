import codecs
import csv
import io
from pathlib import Path

from dropship_desk.ebay import csv_export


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
