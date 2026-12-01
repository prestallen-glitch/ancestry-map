#!/usr/bin/env python3
"""Place Health: a read-only audit of the places behind a map (Phase 1 of
docs/familysearch-giveback-spec.md).

For every mapped (deceased) ancestor it checks the birth, death and burial places and
classifies problems as:

  missing         no place recorded for an event every ancestor has (birth; death/burial)
  unstandardized  a place string that is incomplete or non-standard ("Provo", "Co.",
                  "Twp", bare "UT"/"USA", "of ...", "prob.", "near ...") or, for
                  FamilySearch data, a place without a FamilySearch standard (place.normalized)
  ambiguous       the geocoder could not locate it, or only matched a much broader area

Nothing is written anywhere: the result is a `placeHealth` block in the map JSON with
counts and a per-issue list. People with a FamilySearch ID get a deep link to their
FamilySearch person page ("Fix on FamilySearch").
"""

from __future__ import annotations

import re
from typing import Any

FS_ID_RE = re.compile(r"^[A-Z0-9]{4}-[A-Z0-9]{3,4}$")
FS_PERSON_URL = "https://www.familysearch.org/tree/person/details/{fs_id}"

US_STATE_ABBR = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS",
    "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY",
    "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV",
    "WI", "WY", "DC",
}
COUNTRY_ABBR = {"USA", "US", "U.S.", "U.S.A.", "UK", "U.K.", "GB"}
# Abbreviations that usually mean the text was typed by hand rather than standardized.
ABBREV_RE = re.compile(r"(?i)(?:^|[\s,])(co|twp|cnty|par|prov|terr|cem)\.(?=$|[\s,])|\b(twp|cnty)\b")
UNCERTAIN_RE = re.compile(r"(?i)^\s*(of|near|nr\.?|prob\.?|probably|possibly|poss\.?|abt\.?|about|maybe|likely|res\.?|residence)\b|\?")
# One-part strings that are fine on their own (a country is a complete standard place).
STANDALONE_OK = {
    "england", "scotland", "wales", "ireland", "united states", "united kingdom", "canada", "mexico",
    "sweden", "norway", "denmark", "germany", "france", "netherlands", "switzerland", "italy", "spain",
    "finland", "iceland", "australia", "new zealand", "belgium", "austria", "poland", "russia",
}

US_STATE_NAMES = {
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware",
    "florida", "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky",
    "louisiana", "maine", "maryland", "massachusetts", "michigan", "minnesota", "mississippi",
    "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey", "new mexico",
    "new york", "north carolina", "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania",
    "rhode island", "south carolina", "south dakota", "tennessee", "texas", "utah", "vermont",
    "virginia", "washington", "west virginia", "wisconsin", "wyoming", "utah territory",
    "dakota territory", "idaho territory", "arizona territory", "washington territory",
}

HINTS = {
    "missing": {
        "birth": "No birthplace recorded.",
        "death": "No death or burial place recorded.",
        "burial": "A burial is recorded but without a place.",
    },
    "unstandardized": "This place isn't written as a full standard place (town, county, state/province, country).",
    "unstandardized_fs": "FamilySearch has no standardized place for this event (place text was never matched to the FamilySearch place list).",
    "ambiguous": "We couldn't find this place on the map. It may be misspelled, historical, or too vague.",
    "approximate": "Only a broad area matched ({matched}), so the pin is approximate.",
}
FIX_FS = "Open the person on FamilySearch, edit the event, and pick the suggested standard place."
FIX_OTHER = "Update this place in your genealogy software or online tree, then export a new .ged file."


def _parts(place: str) -> list[str]:
    return [p.strip() for p in place.split(",") if p.strip()]


def fs_person_url(fs_id: str | None) -> str | None:
    fs_id = (fs_id or "").strip().upper()
    return FS_PERSON_URL.format(fs_id=fs_id) if FS_ID_RE.match(fs_id) else None


def unstandardized_reason(place: str) -> str | None:
    """Why a free-text place looks non-standard, or None if it looks fine."""
    parts = _parts(place)
    if not parts:
        return None
    if UNCERTAIN_RE.search(place):
        return "Contains an uncertain or descriptive word (of / near / prob. / ?)."
    if ABBREV_RE.search(place):
        return "Uses an abbreviation (Co., Twp, Cnty…). Spell out the county or township."
    for part in parts:
        token = part.strip().rstrip(".").upper()
        if part.strip().upper() in COUNTRY_ABBR or token in {"USA", "US", "UK"}:
            return "Uses an abbreviated country (USA / UK). Use the full country name."
        if token in US_STATE_ABBR and part.strip().isupper() and len(part.strip()) == 2:
            return "Uses a two-letter state abbreviation. Spell out the state."
    if len(parts) == 1 and parts[0].lower() not in STANDALONE_OK:
        return "Only one level given. Add county, state/province and country."
    if parts[-1].lower() in US_STATE_NAMES:
        return "No country given. Add \"United States\" at the end."
    return None


def _lifespan(person: dict[str, Any]) -> str:
    def year(key: str) -> Any:
        ev = person.get(key)
        return ev.get("year") if ev else None
    b = year("birth")
    d = year("death") or year("burial")
    if b is None and d is None:
        return ""
    return f"{b if b is not None else '?'}–{d if d is not None else '?'}"


SITE_WORDS = ("cemetery", "cemetary", "graveyard", "churchyard", "church", "memorial", "burial", "park", "hospital")


def _approximate(place: str, hit: dict[str, Any] | None) -> str | None:
    """The matched candidate dropped the locality (e.g. only 'Utah, United States' matched)."""
    if not hit or hit.get("source") in {"manual", "familysearch"}:
        return None
    p, r = _parts(place), _parts(hit.get("resolved_query") or "")
    if len(p) < 2 or not r or len(r) >= len(p):
        return None
    locality = next((x for x in p if not any(w in x.lower() for w in SITE_WORDS)), p[0])
    if locality.lower() in ", ".join(r).lower():
        return None
    return ", ".join(r)


def audit(
    people: list[dict[str, Any]],
    lookup: dict[str, dict[str, Any] | None],
    normalize=lambda s: s,
    mapped_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Build the placeHealth block. `people` are the mapped (already living-filtered) people."""
    issues: list[dict[str, Any]] = []
    mapped_ids = mapped_ids or set()

    for person in people:
        if person.get("living"):
            continue  # never audit (or reveal) living people
        fs_id = (person.get("fsftid") or "").strip().upper() or None
        edit_url = fs_person_url(fs_id)
        base = {
            "personId": person.get("id"),
            "fsId": fs_id if edit_url else None,
            "name": person.get("name") or "Unknown",
            "lifespan": _lifespan(person),
            "generation": person.get("generation"),
            "mapped": person.get("id") in mapped_ids,
            "editUrl": edit_url,
            "fixHint": FIX_FS if edit_url else FIX_OTHER,
        }

        def add(event_type: str, raw: str | None, category: str, hint: str) -> None:
            issues.append({**base, "eventType": event_type, "rawPlace": raw, "category": category, "hint": hint})

        birth, death, burial = person.get("birth"), person.get("death"), person.get("burial")
        if not (birth and birth.get("place")):
            add("birth", None, "missing", HINTS["missing"]["birth"])
        if not (death and death.get("place")) and not (burial and burial.get("place")):
            add("burial" if burial and not death else "death", None, "missing", HINTS["missing"]["death"])
        elif burial and not burial.get("place") and death and death.get("place"):
            add("burial", None, "missing", HINTS["missing"]["burial"])

        for event_type, ev in (("birth", birth), ("death", death), ("burial", burial)):
            if not ev or not ev.get("place"):
                continue
            raw = ev["place"]
            key = normalize(raw)
            hit = lookup.get(key) if key else None
            if ev.get("lat") is None:
                reason = unstandardized_reason(raw)
                add(event_type, raw, "ambiguous", HINTS["ambiguous"] + (" " + reason if reason else ""))
                continue
            matched = _approximate(raw, hit)
            if matched:
                add(event_type, raw, "ambiguous", HINTS["approximate"].format(matched=matched))
                continue
            if ev.get("standardized") is False:
                add(event_type, raw, "unstandardized", HINTS["unstandardized_fs"])
                continue
            reason = unstandardized_reason(raw)
            if reason:
                add(event_type, raw, "unstandardized", HINTS["unstandardized"] + " " + reason)

    order = {"missing": 0, "unstandardized": 1, "ambiguous": 2}
    issues.sort(key=lambda i: (order[i["category"]], i.get("generation") if i.get("generation") is not None else 99, i["name"]))
    counts = {
        "total": len(issues),
        "missing": sum(1 for i in issues if i["category"] == "missing"),
        "unstandardized": sum(1 for i in issues if i["category"] == "unstandardized"),
        "ambiguous": sum(1 for i in issues if i["category"] == "ambiguous"),
    }
    return {
        "version": 1,
        "counts": counts,
        "peopleAudited": sum(1 for p in people if not p.get("living")),
        "peopleWithIssues": len({i["personId"] for i in issues}),
        "issues": issues,
    }
