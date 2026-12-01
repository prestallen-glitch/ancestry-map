# Spec: "Place Cleanup" — a FamilySearch give-back feature

**Status:** Phase 1 (read-only Place Health audit + "Fix on FamilySearch" deep links) **implemented** in `scripts/place_health.py` + the map UI; Phase 2 (write-back) not started · **Owner:** Preston · **Last updated:** 2026-12-01
**One line:** While Ancestry Map draws a signed-in user's tree, it also shows which ancestors' birth/death/burial places are missing or not standardized, suggests the exact FamilySearch Place Authority match for each, and — only when the user clicks **Save to FamilySearch** on that one item — writes the standardized place back to the Family Tree.

Everything below about FamilySearch's API comes from developers.familysearch.org (links in [Sources](#sources)). Items I could not confirm from the docs are marked **(verify in Beta)**.

---

## 1. Why this matters (and what it does *not* do)

Ancestry Map today is **read-only visualization**. FamilySearch's compatibility program is built around apps that read *and* improve the tree, and map apps depend on one thing above all: good place data. A pin can only be as right as the place text behind it. Place Cleanup turns the map's biggest weakness (messy place strings we have to guess at with a geocoder) into a contribution back to the tree.

Where it helps with Solution Provider qualification:

| Checklist item (Family Tree Checklist) | How Place Cleanup serves it |
| --- | --- |
| **Authentication Compatible** (OAuth 2, secure cookies, no permanent storage of API session IDs, encrypted traffic) | Already met by the hosted design (HttpOnly + Secure cookies, in-memory tokens, https only). |
| **Read Compatible → "Read Places"** and **"Read Person"** (each read type is reviewed independently) | Phase 1 is exactly this: Places search + person facts, with cache purged at end of session. |
| **Tree Write → "Event information is standardized using normalized values from FamilySearch"** | Phase 2 writes only Place Authority–standardized values. |
| **Tree Write → "Modify a Person"** | Phase 2 modifies a person's fact. |
| **Linking Compatible** (message before redirecting, for write apps) | Every "Open on FamilySearch" link shows a short notice first. |

**Honest scope check.** Tree Write compatibility is a long list — Sources Write first, then delete-prevention, parent-child and spouse relationship editing, merge / not-a-match (or redirects to FamilySearch's pages), person compare, change-history/restore (or redirect), notes, notifications. **Place Cleanup alone will not earn Tree Write status.** The realistic path is:

1. **Read Compatible** (Read Places + Read Person) — achievable with Phase 1 alone, and a good first submission.
2. Ask Developer Support whether a narrowly scoped write (place standardization only) can be certified, or what the minimum Tree Write bundle would be for this app. Redirects to FamilySearch's own Change History and Possible Duplicates pages are explicitly allowed for several checklist items, which keeps the bundle smaller than it looks.

Also note FamilySearch's rule that **only a legal, registered business or non-profit** is eligible for verification and the Solutions gallery. Beta keys are enabled automatically and are enough to build and demo everything in Phase 1–2.

---

## 2. User workflow

Design principles: **lightweight, transparent, never automatic.**

1. **Sign in** with FamilySearch (already built). Map the tree as today.
2. **Place Health badge.** After the map loads, the panel shows **"Place Cleanup · N"** (N = ancestors with at least one flagged event). Nothing is changed or queued.
3. **Drawer.** Clicking the badge opens a drawer listing flagged events, grouped by reason:
   - **Not standardized** — a place string exists (`place.original`) but there is no standardized value (`place.normalized` empty / no linked place description).
   - **Missing** — a birth, christening, death or burial fact with no place at all (only shown when the person has other facts for that event, e.g. a burial date but no place).
   - **Ambiguous / can't match** — the Places interpretation search returns no result (`204`) or several near-equal scores; the user is shown candidates and a deep link instead of a single suggestion.
   Each row: person name and lifespan, event type, current raw text, and a status chip. Filters: reason, generation, event type. A "Show on map" button pans to the pin.
4. **Suggestion card (per item).** For one flagged event we call Places search and show a **side-by-side diff**:

   | Current in FamilySearch | Suggested standard place |
   | --- | --- |
   | `Moscow, Russia` | **Moscow, Moskva, Russia** · City · 55.75, 37.62 · valid 1991–present *(example)* |

   plus: the historical period the match applies to (`temporalDescription`), the jurisdiction chain ("Paris, Bear Lake, Idaho, United States"), a match-quality indicator (the API's `score`), alternate candidates (radio list), a mini-map showing old pin vs. new pin, and an optional **reason** box (pre-filled: *"Standardized place name using FamilySearch Place Authority"*, editable; the user is told they can change it).
5. **Explicit confirmation.** The only way to write is the **Save to FamilySearch** button on that card, followed by a one-sentence confirmation ("This will update the birth place for Jane Doe (KWZX-ABC) in the shared Family Tree and appear in its change history under your name."). No "apply all", no background writes, no auto-accept at any confidence. (A later "review and apply selected" mode would still require ticking each item and a final summary screen.)
6. **After save.** The pin moves immediately to the authority's coordinates, the row turns into "Saved ✓", and a link to **View on FamilySearch** (person page; change history link for undo) appears. If FamilySearch reports a conflict (the person was edited since the card was opened) the card refreshes with the new data and asks again.
7. **Phase 1 fallback (no writes):** each card offers **Open person on FamilySearch to edit** (deep link, with the pre-redirect notice). The user pastes the suggested standard name there.

Safety rails, always on: living persons are excluded entirely; one write in flight at a time; read-back verification after every write; plain-language errors.

---

## 3. Technical design and API contract

### 3.1 What we read

| Purpose | Request | Notes |
| --- | --- | --- |
| Who is signed in | `GET /platform/users/current` | Already implemented. |
| Ancestry + facts | `GET /platform/tree/ancestry?person={pid}&generations=N` (existing) | Today `gedcomx_person_record` drops fact ids and normalized place values. **Change:** also keep, per Birth/Christening/Death/Burial fact: `fact.id`, `place.original`, `place.normalized[].value`, the fact date (`original`/`formal`) and the person's `living` flag, in the session only. |
| Fresh copy + ETag (right before a write) | `GET /platform/tree/persons/{pid}` | Read the `ETag` and `Last-Modified` response headers. ETags are weak and only comparable for the same URL. |
| Standardize | `GET /platform/places/search?q=name:"<raw>" +date:+<year>` with `Accept: application/x-gedcomx-atom+json` | The "interpretation" search. `date` is **required**; if the place didn't exist then, the API answers `204 No Content`. Results include place description `id`, `latitude`/`longitude`, `display.fullName`, `jurisdiction`, `names`, `temporalDescription.formal` (e.g. `+1968/`) and a `score`. The year comes from the event's date; if the event has no usable date, use the person's other dated events, else a modern year and label the card "date unknown, modern name". |
| Candidates under a jurisdiction (ambiguous case) | `GET /platform/places/search?q=name:Paris +parentId:393946` | `parentId` narrows to children of a place. |
| Place description details | `GET /platform/places/description/{id}` | For the full jurisdiction chain/time period when needed. |

**Places needs no sign-in.** The docs say Places (and Standardized Dates) accept an *unauthenticated session* token — `POST /cis-web/oauth2/v3/token` with `grant_type=unauthenticated_session`, `client_id`, `ip_address`. That means Phase 1 suggestions, and even a better geocoder for **GEDCOM uploads without login**, work for anonymous visitors once we have an app key. Send `Accept-Language` to get names in the user's language.

Detection rules (per Birth / Christening / Death / Burial fact on a non-living person):

```
no place.original                                   -> MISSING   (only if the event has a date or other detail)
place.original but no place.normalized              -> NOT_STANDARDIZED  (query Places)
Places search returns 204 or best score < threshold -> AMBIGUOUS (show candidates + deep link)
Places result's full name == existing normalized    -> already fine; do not flag
```

### 3.2 What we write (Phase 2)

One request per confirmed item (`Content-Type: application/x-gedcomx-v1+json`):

```
POST /platform/tree/persons/{pid}
Authorization: Bearer <user's token>
If-Match: <ETag from the GET made when the card was opened/refreshed>
If-Unmodified-Since: <Last-Modified from that GET>
X-Reason: Standardized place name using FamilySearch Place Authority
```
```json
{ "persons": [ { "id": "KWZX-ABC", "facts": [ {
    "id": "<existing fact id>",
    "type": "http://gedcomx.org/Birth",
    "attribution": { "changeMessage": "Standardized place name using FamilySearch Place Authority" },
    "date": { "original": "3 Apr 1836", "formal": "+1836-04-03" },
    "place": { "original": "Moscow, Moskva, Russia",
               "normalized": [ { "lang": "en", "value": "Moscow, Moskva, Russia" } ] }
} ] } ] }
```

- **Updates vs. creates:** a conclusion with an `id` is an update; without one, a create. We always send the existing fact `id`, and we **echo the fact's existing date** so nothing else on the fact changes. Only the changed fact is sent. **(verify in Beta that omitted facts are untouched.)**
- **Linking to the authority record:** GEDCOM X place references can carry a place-description link; FamilySearch's documented examples standardize through `place.original` + `place.normalized`. **(verify in Beta whether a place-description reference is honored/required; if not, the standardized `original` text is what FamilySearch's own normalizer matches.)**
- **Attribution:** both the `X-Reason` header and `attribution.changeMessage` carry the user-editable reason, so it appears in Change History.
- **Success:** `204 No Content`. We then `GET` the person again, confirm the fact's place now equals the suggestion, and only then move the pin.
- **Preconditions & conflicts:** `412 Precondition Failed` means the person changed since our `GET` (or the ETag didn't parse). We re-fetch, re-run the diff, and ask the user again — never retry blindly. Note FamilySearch's own example shows `412` for a malformed ETag, so pass the header value back exactly as received.
- **Throttling:** FamilySearch throttles **per user** by processing time (all of a user's sessions and products share one budget). On `429` read `Retry-After` and wait; use `X-PROCESSING-TIME` on responses to pace ourselves. We cap in-flight requests at 2 reads or 1 write per user, and show "FamilySearch asked us to slow down" instead of failing.
- **Other errors:** `401` → token expired, ask the user to reconnect (existing flow); `403` → no permission, show a deep link instead; `5xx` → "FamilySearch is having trouble, nothing was changed."

### 3.3 OAuth scopes and key requirements

- The app already requests `scope=openid` with Authorization Code + PKCE. I found **no separate fine-grained "tree write" scope** in the docs: read vs. write ability follows the **app key** (Beta keys are enabled automatically; Production needs the compatibility review). **(confirm with Developer Support that no extra scope is needed for `POST /platform/tree/persons/{pid}`.)**
- Each user must authenticate individually; no shared service token. No permanent storage of FamilySearch session IDs; any cookie that grants use of a token must be Secure (already true).

### 3.4 Privacy and data-handling safeguards

- **Deceased persons only.** Any person with `living: true` (or missing death info plus a plausible living birth year) is excluded from audits, suggestions and writes. This is enforced server-side, not just hidden in the UI.
- **No persistence of FamilySearch data.** Persons, facts and suggestions live in the visitor's in-memory session and are purged at sign-out/TTL (4 h) — matching the checklist's cache rule ("don't store in local memory… purge at the end of your user session"). Only Place Authority results (public reference data, no personal links) may be cached across sessions, keyed by `(normalized name, year)`. **(confirm with Developer Support that this is allowed.)**
- **Person IDs may be stored** (the checklist allows it), but we don't need to.
- **No third-party sharing.** Place text goes to FamilySearch only; it is never sent to other geocoders in the write path.
- **Auditability for the user:** an in-session "Saved to FamilySearch" list (person, event, before → after, time) the user can copy; FamilySearch's Change History is the system of record, and the success card links to it for undo/restore.
- **AI disclosure:** none needed unless we later add AI-based matching (the checklist requires the AI Utilization Disclosure Addendum if an app uses AI).

### 3.5 Our API and code changes

| Layer | Change |
| --- | --- |
| `familysearch_oauth.py` | Keep fact ids, `place.original`, `place.normalized`, `living`; add `get_person_with_etag()`, `places_search()`, `unauthenticated_token()`, `update_person_fact()` with `If-Match` / `If-Unmodified-Since` / `X-Reason`, 429 backoff. |
| `serve_map.py` | `GET /api/placehealth` (audit of the visitor's loaded tree), `POST /api/placehealth/suggest {personId, factId}`, `POST /api/placehealth/apply {personId, factId, placeDescriptionId or text, reason}`. Apply requires: signed-in session, non-living person, same-origin JSON POST (existing CSRF guard), one in-flight write per visitor. Disabled unless `PLACE_WRITEBACK=true` and `FAMILYSEARCH_ENV` supports it. |
| `build_ancestry_map.py` | Emit a `placeHealth` block (counts + flagged events, no living persons) into the visitor's map JSON. |
| `web/` | Place Cleanup badge, drawer, diff card, confirm dialog, success/conflict states, deep-link notice. |
| Tests | Extend the mock FamilySearch server in `scripts/test_oauth_and_gedcomx.py`: `/platform/places/search` (200, 204, ambiguous), person `ETag`/`Last-Modified`, `412` path, `429` + `Retry-After`, living-person exclusion, "no write without confirmation", cross-visitor isolation. |

---

## 4. Compatibility alignment, MVP scope and phasing

| Phase | Scope | Needs | Rough effort |
| --- | --- | --- | --- |
| **0 — Prereqs** | Beta App Key; register `https://ancestry-map.onrender.com/api/auth/callback`; confirm business/non-profit eligibility path with Developer Support. | FamilySearch developer account | Calendar time (approval), not engineering. |
| **1 — Place Health audit (read-only)** | Keep fact data in session; classify events; Places interpretation search (unauthenticated token); drawer + diff card with **deep links to FamilySearch's edit page** and pre-redirect notice; Places-based coordinates as a better geocode for FamilySearch builds; mock-server tests. | Beta key | **≈ 1–1.5 weeks.** Ships value even with no write access; supports a **Read Compatible (Read Places + Read Person)** submission. |
| **2 — One-click write-back** | `POST /platform/tree/persons/{pid}` with ETag preconditions, `X-Reason` + `changeMessage`, read-back verification, conflict UX, session audit list, feature flag. Test on **Beta** with real data. | Beta key (write works there; Beta is an old snapshot, so test persons may not match today's tree) | **≈ 1.5–2 weeks** including Beta verification. |
| **3 — Compatibility submission** | Apply for Read compat (with Phase 1), then ask Developer Support what Write certification requires for a place-only write. If the full Tree Write list is required, scope the remaining items (Sources Write, relationship edits, merge/not-a-match or redirects) and decide go/no-go. | Registered business or non-profit; signed Compatible Product Affiliate Agreement, Security Assessment, Production App Key agreement | Review time is FamilySearch's; our prep ≈ 1 week for Read, **months** for the full Tree Write bundle. |

**MVP (smallest thing worth shipping):** Phase 1. It needs no write permission, adds visible value for every signed-in user, and is directly reviewable for Read Compatible.

**Success measures:** share of flagged events users resolve (deep link clicks / saves), suggestion acceptance rate, `412` conflict rate, and zero un-confirmed writes (hard invariant, covered by tests).

**Risks:** (a) Places `score` semantics and the right acceptance threshold need Beta experimentation; (b) FamilySearch may standardize automatically on save, making the diff look different from what is stored (read-back handles this); (c) Beta data is old; (d) write certification scope is uncertain; (e) per-user throttling limits large audits, so audits are lazy (only open drawer items are queried) and cached per session.

## 5. Open questions for FamilySearch Developer Support

1. Is a narrowly scoped, place-standardization-only write certifiable, or must an app complete the whole Tree Write list?
2. Does `POST /platform/tree/persons/{pid}` need anything beyond the app key (scope, special permission) on Beta and Production?
3. Preferred way to reference a place description when writing a fact (`place.description` link vs. `original` + `normalized` text)?
4. May Place Authority search results (public reference data) be cached across sessions?
5. Recommended `score` threshold for treating an interpretation match as "confident"?
6. Eligibility of a personal / hobby project for Production access (the docs say only registered businesses or non-profits can be verified and listed).

## Sources

- Places overview and sample searches: <https://developers.familysearch.org/main/docs/places>
- Search for Places (response shape, `temporalDescription`): <https://developers.familysearch.org/main/docs/search-for-places>
- Places under a jurisdiction (`parentId`): <https://developers.familysearch.org/main/docs/search-for-places-directly-under-a-jurisdiction>
- Unauthenticated sessions: <https://developers.familysearch.org/main/docs/obtain-access-token-without-authenticating>
- Update Person Conclusion (`changeMessage`): <https://developers.familysearch.org/main/docs/update-person-conclusion>
- Update Person reference (`X-Reason`): <https://developers.familysearch.org/main/reference/updateperson>
- Update Person With Preconditions (`If-Match`, `If-Unmodified-Since`, `412`): <https://developers.familysearch.org/main/docs/update-person-with-preconditions>
- ETags and caching: <https://developers.familysearch.org/main/docs/caching>
- Throttling (`429`, `Retry-After`, `X-PROCESSING-TIME`): <https://developers.familysearch.org/main/docs/throttling>
- Family Tree Checklist: <https://developers.familysearch.org/main/docs/compatibility-checklist>
- Compatibility Review Process: <https://developers.familysearch.org/main/docs/compatibility-review-process>
- Getting Started (Beta vs Production keys): <https://developers.familysearch.org/main/docs/getting-started>
