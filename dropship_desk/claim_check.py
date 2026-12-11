"""Drop listing statements that the saved Amazon facts do not support.

The local model has to quote the passage that supports a statement. The code then
verifies that the quote really is in the facts and that every number of the
statement is too, so a plain "yes" from the model is never enough.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable

import httpx

from dropship_desk import config
from dropship_desk.ollama_client import CLAIM_WORDS

# Shop data and page noise are not product facts ("Bestseller-Rang" would support "Bestseller").
_SKIP_SPECS = ("asin", "kundenbewertung", "bestseller", "angebot von amazon", "software-updates")


# Advertising words the model lets through; allowed only if Amazon uses them.
_PUFFERY = ("hochwertig", "professionell", "perfekt", "ideal", "optimal", "mühelos", "kratz",
            "spülmaschine", "kristallklar", "universal")


class ClaimCheckError(ValueError):
    """The check could not run; nothing may be treated as checked."""


def source_facts(candidate: dict) -> str:
    offer = candidate.get("offer") or {}
    lines = [str(candidate.get("title") or offer.get("title") or "")]
    lines += [str(b) for b in dict.fromkeys(offer.get("bullets") or [])]
    lines += [f"{k}: {v}" for k, v in (offer.get("specs") or {}).items()
              if not any(skip in str(k).casefold() for skip in _SKIP_SPECS)]
    if offer.get("variation_label"):
        lines.append(f"Variante: {offer['variation_label']}")
    return "\n".join(line for line in lines if line.strip())


def ask_judge(facts: str, claim: str) -> dict:
    prompt = (
        "Prüfe streng, ob die FAKTEN die AUSSAGE belegen. Andere Wortwahl ist erlaubt, aber jede "
        "Eigenschaft der Aussage muss in den Fakten stehen. Plausibel reicht nicht.\n"
        f"FAKTEN:\n{facts}\n\nAUSSAGE: {claim}\n\n"
        'Antworte nur mit JSON: {"quote": "wörtlich kopierte Stelle aus den Fakten oder leer", '
        '"supported": true oder false}'
    )
    try:
        response = httpx.post(f"{config.OLLAMA_BASE_URL}/api/generate", timeout=180.0, json={
            "model": config.OLLAMA_MODEL, "prompt": prompt, "stream": False, "format": "json",
            "options": {"temperature": 0.0, "num_predict": 400},
        })
        response.raise_for_status()
        answer = json.loads(response.json()["response"])
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise ClaimCheckError(f"Claim check unavailable: {exc}") from exc
    return answer if isinstance(answer, dict) else {}


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-zäöüß0-9]+", str(text).casefold()))


def _numbers(text: str) -> set[str]:
    return {n.replace(",", ".") for n in re.findall(r"\d+(?:[.,]\d+)?", str(text))}


def is_supported(facts: str, claim: str, judge: Callable[[str, str], dict]) -> bool:
    # A single piece and "x is not included" only narrow the offer.
    core = re.sub(r"\([^()]*nicht (?:enthalten|im Lieferumfang)[^()]*\)", "", claim, flags=re.I)
    core = re.sub(r"^\s*1\s*x\s+", "", core).strip()
    if not core:
        return True
    if _numbers(core) - _numbers(facts):
        return False
    low, known = core.casefold(), facts.casefold()
    if any(word in low and word not in known for word in (*CLAIM_WORDS, *_PUFFERY)):
        return False
    answer = judge(facts, core)
    quote = _words(answer.get("quote") or "")
    return answer.get("supported") is True and len(quote) >= 4 and quote in _words(facts)


def _sentences(markup: str) -> list[str]:
    text = html.unescape(re.sub(r"<[^>]+>", " ", str(markup or "")))
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", " ".join(text.split())) if s.strip()]


def check_draft(draft: dict, candidate: dict,
                judge: Callable[[str, str], dict] | None = None) -> tuple[dict, list[str]]:
    """Return a copy of the draft without unsupported statements, and what was dropped.

    The title cannot be shortened safely, so an unsupported title raises. A draft
    that only has free HTML must be supported in every sentence.
    """
    judge = judge or ask_judge
    facts = source_facts(candidate)
    dropped: list[str] = []

    def keep(lines: list) -> list[str]:
        kept = []
        for line in (str(x).strip() for x in lines):
            if line:
                (kept if is_supported(facts, line, judge) else dropped).append(line)
        return kept

    title = str(draft.get("title") or "").strip()
    if title and not is_supported(facts, title, judge):
        raise ClaimCheckError(f"Title is not supported by the Amazon facts: {title}")
    out = dict(draft)
    if not out.get("intro_html") and out.get("description_html"):
        if keep(_sentences(out["description_html"])) and not dropped:
            return out, dropped
        raise ClaimCheckError("Free-HTML description is not supported by the Amazon facts; regenerate the draft")
    intro = keep(_sentences(out.get("intro_html")))
    out["intro_html"] = f"<p>{html.escape(' '.join(intro), quote=False)}</p>" if intro else ""
    for key in ("advantages", "functions", "scope_of_delivery"):
        value = out.get(key) or []
        out[key] = keep([value] if isinstance(value, str) else value)
    if dropped and not (intro or out["advantages"] or out["functions"]):
        raise ClaimCheckError("No description statement is supported by the Amazon facts")
    out["description_html"] = ""
    return out, dropped
