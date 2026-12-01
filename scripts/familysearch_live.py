#!/usr/bin/env python3
"""Fetch FamilySearch person records live through the signed-in browser.

Uses the page's own same-origin Family Tree endpoints (the ones the
familysearch.org web app calls for the person page):

    /service/tree/tree-data/v8/person/<ID>/card                  names, birth/death/burial/christening
    /service/tree/tree-data/r9/family-members/person/<ID>        parents (preferred family)

The requests run inside a tab of the already signed-in Chromium via the
DevTools Protocol (see cdp_client.py), so the browser attaches its own login.
Nothing secret is read or stored.

Record schema matches data/familysearch_extracted.json:
    id, name, sex, birth_date, birth_place, christening_date, christening_place,
    death_date, death_place, burial_date, burial_place,
    father_id, father_name, mother_id, mother_name
plus  geo  (FamilySearch's own coordinates per place text, used only as a
geocoding fallback) and  fetchedAt.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cdp_client import CDPError, FamilySearchBrowser  # noqa: E402

CARD = "/service/tree/tree-data/v8/person/{id}/card"
FAMILY = "/service/tree/tree-data/r9/family-members/person/{id}"
CHRISTENING_RE = re.compile(r"christen|baptis|baptiz", re.IGNORECASE)


class FamilySearchError(RuntimeError):
    pass


def _event(conclusion: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return {date, place, geo} from a card event conclusion."""
    if not conclusion:
        return None
    details = conclusion.get("details") or {}
    date = details.get("date") or {}
    place = details.get("place") or {}
    date_text = date.get("normalizedText") or date.get("originalText") or date.get("localizedText")
    place_text = place.get("originalText") or place.get("normalizedText") or place.get("localizedText")
    geo = None
    gc = place.get("geoCode") or {}
    if gc.get("latitude") is not None and gc.get("longitude") is not None and place_text:
        geo = [float(gc["latitude"]), float(gc["longitude"])]
    if not date_text and not place_text:
        return None
    return {"date": date_text, "place": place_text, "geo": geo}


def _christening(card: dict[str, Any]) -> dict[str, Any] | None:
    ev = _event(card.get("christening"))
    if ev:
        return ev
    for conclusion in card.get("otherConclusions") or []:
        details = conclusion.get("details") or {}
        label = " ".join(str(x) for x in (conclusion.get("type"), details.get("type"), details.get("title")) if x)
        if CHRISTENING_RE.search(label):
            ev = _event(conclusion)
            if ev:
                return ev
    return None


NON_BIOLOGICAL_RE = re.compile(r"adopt|step|foster|guardian|sealing|godparent", re.IGNORECASE)


def _family_is_non_biological(family: dict[str, Any], person_id: str) -> bool:
    """True when FamilySearch flags this parent family as adoptive/step/guardian for the person."""
    for entry in family.get("children") or []:
        if (entry.get("child") or {}).get("id") != person_id:
            continue
        for lineage in entry.get("lineageConclusions") or []:
            details = lineage.get("details") or {}
            if NON_BIOLOGICAL_RE.search(details.get("title") or ""):
                return True
    return False


def _parents(
    family: dict[str, Any] | None, person_id: str = ""
) -> tuple[tuple[str | None, str | None], tuple[str | None, str | None]]:
    """Return ((father_id, father_name), (mother_id, mother_name)).

    Uses FamilySearch's preferred parent family, unless that family is flagged
    adoptive / step / guardian / foster for this person and another (biological)
    family exists - then the biological family wins (e.g. Grace Curtis, raised by
    an aunt and uncle).
    """
    empty = (None, None)
    if not family:
        return empty, empty
    families = family.get("parents") or []
    if not families:
        return empty, empty
    ordered = sorted(families, key=lambda f: 0 if f.get("preferred") else 1)
    good = [f for f in ordered if not _family_is_non_biological(f, person_id)]
    chosen = (good or ordered)[0]
    father = mother = None
    unknown: list[dict[str, Any]] = []
    for key in ("parent1", "parent2"):
        parent = chosen.get(key)
        if not parent or not parent.get("id"):
            continue
        gender = (parent.get("gender") or "").upper()
        if gender == "MALE" and father is None:
            father = parent
        elif gender == "FEMALE" and mother is None:
            mother = parent
        else:
            unknown.append(parent)
    for parent in unknown:
        if father is None:
            father = parent
        elif mother is None:
            mother = parent
    as_pair = lambda p: (p["id"], p.get("name")) if p else (None, None)  # noqa: E731
    return as_pair(father), as_pair(mother)


def build_record(person_id: str, card: dict[str, Any], family: dict[str, Any] | None) -> dict[str, Any]:
    gender = (card.get("gender") or "").upper()
    sex = {"MALE": "M", "FEMALE": "F"}.get(gender)
    birth = _event(card.get("birth"))
    death = _event(card.get("death"))
    burial = _event(card.get("burial"))
    chris = _christening(card)
    (father_id, father_name), (mother_id, mother_name) = _parents(family, person_id)
    geo: dict[str, list[float]] = {}
    for ev in (birth, death, burial, chris):
        if ev and ev.get("geo") and ev.get("place"):
            geo[ev["place"]] = ev["geo"]
    return {
        "id": person_id,
        "name": card.get("name"),
        "sex": sex,
        "birth_date": birth and birth["date"],
        "birth_place": birth and birth["place"],
        "christening_date": chris and chris["date"],
        "christening_place": chris and chris["place"],
        "death_date": death and death["date"],
        "death_place": death and death["place"],
        "burial_date": burial and burial["date"],
        "burial_place": burial and burial["place"],
        "father_name": father_name,
        "father_id": father_id,
        "mother_name": mother_name,
        "mother_id": mother_id,
        "geo": geo,
        "source": "live",
        "fetchedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


class LiveFetcher:
    """Context manager: opens the browser tab once, fetches batches of IDs."""

    def __init__(self, port: int | None = None, log: Callable[[str], None] = print) -> None:
        self.browser = FamilySearchBrowser(port)
        self.log = log

    def __enter__(self) -> "LiveFetcher":
        try:
            self.browser.connect()
        except CDPError as exc:
            raise FamilySearchError(str(exc)) from exc
        return self

    def __exit__(self, *exc: Any) -> None:
        self.browser.close()

    def fetch(self, ids: list[str]) -> dict[str, dict[str, Any]]:
        paths: list[str] = []
        for pid in ids:
            paths += [CARD.format(id=pid), FAMILY.format(id=pid)]
        try:
            raw = self.browser.fetch_many(paths)
        except CDPError as exc:
            raise FamilySearchError(f"Browser fetch failed: {exc}") from exc
        out: dict[str, dict[str, Any]] = {}
        for pid in ids:
            card_res = raw.get(CARD.format(id=pid)) or {}
            fam_res = raw.get(FAMILY.format(id=pid)) or {}
            status = card_res.get("status")
            if status in (401, 403):
                raise FamilySearchError(
                    f"FamilySearch refused {pid} (HTTP {status}). The browser session may be signed out "
                    "or this person is private/restricted."
                )
            if status == 404:
                raise FamilySearchError(f"FamilySearch person {pid} was not found (HTTP 404).")
            if status != 200:
                raise FamilySearchError(f"Unexpected response for {pid}: HTTP {status}")
            try:
                card = json.loads(card_res["body"])
            except (ValueError, KeyError) as exc:
                raise FamilySearchError(f"Could not parse FamilySearch card for {pid}") from exc
            family = None
            if fam_res.get("status") == 200:
                try:
                    family = json.loads(fam_res["body"])
                except ValueError:
                    family = None
            out[pid] = build_record(pid, card, family)
        return out


if __name__ == "__main__":
    ids = sys.argv[1:] or ["KWZX-DPL"]
    with LiveFetcher() as fetcher:
        print(json.dumps(fetcher.fetch(ids), indent=2, ensure_ascii=False))
