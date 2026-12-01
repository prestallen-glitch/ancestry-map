# Privacy Policy — DRAFT FOR ATTORNEY REVIEW

> **DRAFT — NOT LEGAL ADVICE — NOT YET PUBLISHED.** Written from the code as audited on Dec 1, 2026 (`scripts/serve_map.py`, `geocode_places.py`, `familysearch_oauth.py`, `web/index.html`, `web/app.js`). Have a Utah attorney review before publishing. Replace every `[PLACEHOLDER]`. Items marked **[ATTORNEY]** need a legal decision; **[ENG]** means the product should change or be verified before this text is true.

**Ancestry Map** ("the Service") is operated by **[COMPANY_LLC_NAME]**, a Utah limited liability company ("we", "us"), at **https://[CUSTOM_DOMAIN]**.
**Effective date:** [EFFECTIVE_DATE] · **Contact:** [CONTACT_EMAIL] · **Mailing address:** [BUSINESS_ADDRESS]

## 1. Summary
- There are **no user accounts**. You can use the Service by uploading a GEDCOM (.ged) family-tree file.
- Your file and the map made from it are kept **only temporarily**, for your browser session, and are deleted when you sign out/clear your data, when your session expires (**4 hours of inactivity**), or when our server restarts. We do not keep them in a database or backups, sell them, or use them for advertising or AI training.
- To place ancestors on the map we send **place names only** (no personal names, dates, or IDs) to public geocoding services.
- We do not use advertising or analytics cookies or trackers.
- FamilySearch sign-in is **planned** (not yet enabled); §6 describes how it will work.

## 2. Information we handle

| Information | How it reaches us | Purpose |
|---|---|---|
| **GEDCOM file you upload** (up to **10 MB**) — names, dates, places, relationships, possibly notes about people, including **living people** | You upload it | Build your map |
| **Choices you make** — starting person, number of generations (2–8) | You select them | Build your map |
| **Session cookie** `ancestry_session` | Set by our server | Keep your map and upload tied to your browser |
| **Technical request data** — IP address, browser type, time, requested path | Automatic (our server and our hosting provider **Render** and its network provider **Cloudflare**) | Operate, secure, and troubleshoot the Service |
| **Messages you send us** | You email [CONTACT_EMAIL] | Support |
| **FamilySearch data** (once sign-in launches) | From FamilySearch with your permission | Build your map (§6) |

We do **not** ask for or collect your name, email, payment details, or password to use the Service. **[ATTORNEY/ENG: update if paid tiers or accounts are added.]**

## 3. How your uploaded tree is processed and stored (current behavior)
1. The server reads your file, keeps only your **starting person and their direct ancestors** for the map (generation limit you choose; hard cap **120 people** per map), and discards other relatives from the map.
2. **Temporary file:** the original uploaded text is written to a private temporary file (owner-only permissions) in a per-session temporary folder on the server's local disk so you can pick a different starting person without re-uploading. This disk is **ephemeral** (cleared on restart, redeploy, or idle spin-down on our host).
3. **In memory:** the generated map (people, dates, places, coordinates) is held in the server's memory, keyed to your session cookie. Other visitors cannot access it.
4. Intermediate working files created during map generation are deleted when generation finishes.
5. **Deletion triggers:** (a) you click **Sign out / clear** (deletes the map and uploaded file); (b) **4 hours without activity** — the timer resets each time your browser talks to the server, and expired sessions are swept every ~5 minutes; (c) capacity eviction of the oldest idle sessions; (d) server restart/redeploy/spin-down.
6. Responses are sent with `Cache-Control: no-store`. You can also download your map as a standalone HTML file — that copy is yours; we do not retain it.
7. We do not manually read uploaded files; we do not use them to train machine-learning or AI models.

**[ENG]** The upload screen currently says "Stays private to your session — deleted when you leave." Deletion happens on sign-out, idle expiry, or restart — not instantly when you close the tab. Change the UI text or add a leave-time purge so this policy and the UI match.
**[ENG]** Confirm the sign-out/clear button is visible to users who only uploaded a GEDCOM (not signed in to FamilySearch).

## 4. Cookies and similar technologies
- **One cookie, strictly necessary:** `ancestry_session` — random 256-bit identifier; `HttpOnly` (not readable by scripts), `SameSite=Lax`, `Secure` over HTTPS; lifetime **4 hours**, renewed with activity. It contains no personal data.
- **No advertising, analytics, or tracking cookies; no local storage** is used by the app code.
- Because your browser loads resources directly from third parties (§5), those parties see your IP address and browser details.

## 5. Third-party services

### 5.1 Geocoding (done by our server — your browser is not involved)
To find coordinates, our server sends **place strings from your file** (for example "Springfield, Illinois, USA") — and nothing else from your tree — to:
- **OpenStreetMap Nominatim** (`nominatim.openstreetmap.org`, operated by the OpenStreetMap Foundation). Request contains the place text, language preference, and an application User-Agent. It sees our server's IP, not yours. Policy: https://operations.osmfoundation.org/policies/nominatim/ · Privacy: OSMF privacy policy.
- **Open-Meteo Geocoding API** (`geocoding-api.open-meteo.com`, OpenMeteo GmbH, Switzerland), used only as a **fallback** when Nominatim refuses a request; it receives only the **first part of the place name** (e.g., the town). It is used solely for place→coordinates lookup, not weather. Terms/privacy: https://open-meteo.com/en/terms.
- **Shared place cache:** successful lookups (place text → coordinates) are stored in a server-side cache file that is **shared across all visitors and not linked to any person or session**, to reduce repeat requests. **If a place field in your file contains personal text (such as a street address of a living person), that text could be sent to these services and stored in the cache.** Remove such details before uploading. **[ENG]** Consider stripping house numbers/street-level text, or caching only city-level strings, before launch. **[ENG]** Cache file `data/geocode_cache.json` is currently tracked in the source repository.
- We cap lookups per map (default 150) and respect Nominatim's one-request-per-second limit. Place names that cannot be found are reported to you and omitted from the map.

### 5.2 Map tiles, fonts, and scripts (loaded by your browser)
| Provider | What your browser requests | They can see |
|---|---|---|
| **OpenStreetMap tile servers** (`tile.openstreetmap.org`) | Map image tiles for the area you view | IP address, browser, **map tile coordinates (approximate area you are viewing)**, and the `Referer` (our site's origin) |
| **Google Fonts** (`fonts.googleapis.com`, `fonts.gstatic.com`) | Typefaces | IP address, browser |
| **unpkg.com** CDN | Leaflet mapping library (integrity-checked) | IP address, browser |

**[ENG]** Self-host fonts and Leaflet before launch to remove the Google/unpkg disclosures; update §5.2 accordingly. When a map is opened as a local file, street tiles come from Esri (`arcgisonline.com`) instead — applies to downloaded standalone files, not the website.

### 5.3 Hosting
The Service runs on **Render** (render.com); traffic passes through **Cloudflare**. They process request data (e.g., IP addresses) and logs under their own policies. Our server logs request lines (client address, method, path, time); one-time OAuth codes are redacted from our logs. Log retention: [LOG_RETENTION_PERIOD — confirm Render's setting]. Uploaded file contents are never written to logs.

## 6. FamilySearch sign-in (planned — publish only when live)
- **How it works:** you are redirected to FamilySearch to sign in; we never see your FamilySearch password. We use **OAuth 2.0 authorization code with PKCE**; FamilySearch returns a one-time code and we exchange it server-side for an access token.
- **Scopes/permissions:** currently requests `openid` [VERIFY final production scopes with FamilySearch]. Access is **read-only**: we call FamilySearch to read your profile (`users/current`) and your ancestors (`tree/ancestry`) for the starting person(s) you enter. We do not write to your tree.
- **Token handling:** the access token is held **in server memory only**, tied to your session; it is **never sent to your browser, never written to disk or logs**, passed only to the map-building process and to FamilySearch, and cleared when you sign out, when your session expires, or after at most 24 hours (FamilySearch token lifetime). We do not use refresh tokens.
- **FamilySearch data we receive:** names, sex, birth/death/burial dates and places, relationships, living flag, and person IDs for people your account can see. Kept in memory for your session only, shown only to you, **not shared publicly or with other users**, not used to train or prompt AI systems, and not combined with other data. No temple-ordinance data is requested.
- **Living people:** FamilySearch rules limit display of living-person information to the authenticated user. **[ENG/ATTORNEY: finalize — e.g., "We do not display living people other than you."]**
- **Revoking access:** you can end the session by signing out; to revoke the app's authorization in FamilySearch, [VERIFY steps in FamilySearch account settings].
- We are not affiliated with FamilySearch International [until/unless approved as a FamilySearch Compatible solution]. Your use of FamilySearch is governed by FamilySearch's terms and privacy notice.

## 7. Living people and sensitive information
GEDCOM files often include living relatives, health notes, or other sensitive details. **You are responsible for having the right to upload what you upload** (Terms §4). We recommend removing or privatizing living people and notes before uploading (most genealogy programs have a "privatize living" export option). The map uses names, dates, and places of the starting person and direct ancestors only; notes, media, and other relatives are not used. The Service is not intended for sensitive personal data you do not need on a map.

## 8. How we use and share information
We use information only to provide, secure, and improve the Service. We **do not sell or share personal information for advertising**. We disclose information only to the service providers above (processing on our behalf or as described in §5), to comply with law/legal process, to protect rights and safety, or in a business transfer [ATTORNEY]. No profiling or automated decisions with legal effect are made.

## 9. Retention
| Data | Retention |
|---|---|
| Uploaded GEDCOM temp file, generated map, FamilySearch token & data | Until sign-out/clear, 4h idle expiry, eviction, or restart — whichever first. No backups. |
| Session cookie | 4 hours (sliding) |
| Shared place cache (place text → coordinates, no user link) | Until the host's ephemeral disk is reset; [ENG: define purge policy] |
| Server/host/network logs | [LOG_RETENTION_PERIOD] |
| Emails to us | [SUPPORT_EMAIL_RETENTION] |

## 10. Security
HTTPS everywhere; random session IDs; HttpOnly/SameSite/Secure cookie; same-origin request checks; per-visitor isolation; upload size limit; owner-only temp files; one-time OAuth state. No system is perfectly secure. Report concerns to [CONTACT_EMAIL].

## 11. Your choices and rights
- **Delete your data now:** click Sign out / clear, or just close the tab and let it expire after 4 hours.
- **Access/correction/deletion requests:** we hold no account profile; because data is session-bound and not indexed by name, we generally cannot look up your data from a name or email. Contact [CONTACT_EMAIL] with questions.
- **Utah:** the Utah Consumer Privacy Act applies only to businesses with ≥$25 million annual revenue meeting data-volume tests (https://commerce.utah.gov/dcp/ucpa/); we do not currently meet it **[ATTORNEY: confirm]**. **[ATTORNEY: add CCPA/CPRA, GDPR/UK GDPR, Canada text if serving those users, or state they are out of scope.]**
- **Third parties:** to exercise rights with OpenStreetMap, Open-Meteo, Google, Render, or Cloudflare, contact them.

## 12. Children
Not directed to children under 13 and we do not knowingly collect their information. **[ATTORNEY: confirm age wording.]**

## 13. International users
Servers are in the United States [VERIFY Render region]. **[ATTORNEY]**

## 14. Changes
We will post updates here and change the effective date; material changes will be highlighted in the app [CHANGE_NOTICE_METHOD].

## 15. Contact
[COMPANY_LLC_NAME] · [BUSINESS_ADDRESS] · [CONTACT_EMAIL]

---
### Attorney/Engineering open items (delete before publishing)
1. UI text "deleted when you leave" vs actual deletion triggers (§3).
2. Open-Meteo's free API is **non-commercial only** (a site with subscriptions or ads counts as commercial) — a paid tier requires an Open-Meteo plan or removing the fallback. Public Nominatim also warns commercial services access may be withdrawn and asks that apps can swap providers; consider a paid/self-hosted geocoder before monetizing. (Sources in `llc-and-domain-plan.md`.)
3. Whether a bare-minimum cookie notice banner is needed (strictly necessary cookie only).
4. Shared geocode cache & place-string sanitization (§5.1).
5. Render logs retention; Render region.
6. FamilySearch scopes, living-person policy, and FamilySearch-mandated disclosures once the Compatible agreement is signed.
7. Confirm `NOMINATIM_USER_AGENT` is set in Render with a real contact (default UA has none) — OSM policy requires an identifying User-Agent.
