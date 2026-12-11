import pytest

from dropship_desk import claim_check
from dropship_desk.claim_check import ClaimCheckError, check_draft, source_facts

CANDIDATE = {"title": "Große Bürste aus Nylon", "offer": {
    "bullets": ["sehr biegsam", "sehr biegsam", "Länge 42 cm"],
    "specs": {"Amazon Bestseller-Rang": "Nr. 5", "Material": "Nylon", "ASIN": "B000000001"}}}


def judge(facts, claim):
    """A model that says yes to everything, quoting honestly only for known words."""
    quotes = {"Biegsam": "sehr biegsam", "Nylon": "Material: Nylon", "Bürste aus Nylon": "Bürste aus Nylon",
              "42 cm lang": "Länge 42 cm", "50 cm lang": "Länge 42 cm", "Tötet Keime": "tötet alle Keime"}
    return {"supported": True, "quote": quotes.get(claim, "")}


def test_facts_leave_out_shop_noise_and_repeats():
    facts = source_facts(CANDIDATE)
    assert facts.count("sehr biegsam") == 1
    assert "Bestseller" not in facts and "B000000001" not in facts


def test_a_yes_without_a_real_quote_or_with_a_foreign_number_is_dropped():
    draft = {"title": "Bürste aus Nylon", "intro_html": "<p>Biegsam.</p>",
             "advantages": ["Tötet Keime", "Spülmaschinenfest"], "functions": ["42 cm lang", "50 cm lang"],
             "scope_of_delivery": ["1x Nylon (Karaffe nicht enthalten)"], "description_html": "<p>alt</p>"}
    # "Biegsam." is the sentence as written, with its full stop.
    out, dropped = check_draft(draft, CANDIDATE, lambda f, c: judge(f, c.rstrip(".")))
    assert out["intro_html"] == "<p>Biegsam.</p>"
    assert out["advantages"] == [] and out["functions"] == ["42 cm lang"]
    assert out["scope_of_delivery"] == ["1x Nylon (Karaffe nicht enthalten)"]
    assert dropped == ["Tötet Keime", "Spülmaschinenfest", "50 cm lang"]
    assert out["description_html"] == ""


def test_unsupported_title_empty_result_and_free_html_stop_the_item():
    with pytest.raises(ClaimCheckError, match="Title"):
        check_draft({"title": "Tötet Keime", "intro_html": "<p>Nylon</p>"}, CANDIDATE, judge)
    with pytest.raises(ClaimCheckError, match="No description statement"):
        check_draft({"title": "Bürste aus Nylon", "intro_html": "<p>Spülmaschinenfest</p>"}, CANDIDATE, judge)
    with pytest.raises(ClaimCheckError, match="Free-HTML"):
        check_draft({"description_html": "<p>Nylon</p><p>Tötet Keime.</p>"}, CANDIDATE, judge)


def test_unreachable_model_is_an_error_not_a_pass(monkeypatch):
    monkeypatch.setattr(claim_check.config, "OLLAMA_BASE_URL", "http://127.0.0.1:9")
    with pytest.raises(ClaimCheckError, match="unavailable"):
        check_draft({"title": "Bürste aus Nylon"}, CANDIDATE)


def test_advertising_words_need_to_be_amazons_own():
    yes = lambda facts, claim: {"supported": True, "quote": "Material: Nylon"}
    assert not claim_check.is_supported("Material: Nylon", "Hochwertiges Nylon", yes)
    assert claim_check.is_supported("Material: Nylon\nhochwertig", "Hochwertiges Nylon", yes)
