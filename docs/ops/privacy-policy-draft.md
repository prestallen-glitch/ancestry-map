# Privacy Policy — DRAFT FOR ATTORNEY REVIEW

> **DRAFT — NOT LEGAL ADVICE — NOT YET PUBLISHED.** Written from the code as audited on Dec 1, 2026 (`scripts/serve_map.py`, `geocode_places.py`, `familysearch_oauth.py`, `web/index.html`, `web/app.js`) and updated Dec 1, 2026 for **Lineage Compass** branding and the $19 one-time digital poster export. Have a Utah attorney review before publishing. Replace every `[PLACEHOLDER]`. Items marked **[ATTORNEY]** need a legal decision; **[ENG]** means the product should change or be verified before this text is true.

**Lineage Compass** ("the Service") is operated by **Lineage Compass, LLC**, a Utah limited liability company ("we", "us", "our"), at **https://lineagecompass.com**.
**Effective date:** [EFFECTIVE_DATE] · **Contact:** [CONTACT_EMAIL] · **Mailing address:** [MAILING_ADDRESS]

## 1. Summary
- There are **no user accounts**. You can use the Service by uploading a GEDCOM (.ged) family-tree file.
- Your file and the map made from it are kept **only temporarily**, for your browser session, and are deleted when you sign out/clear your data, when your session expires (**4 hours of inactivity**), or when our server restarts. We do not keep them in a database or backups, sell them, or use them for advertising or AI training.
- To place ancestors on the map we send **place names only** (no personal names, dates, or IDs) to geocoding services (see §5.1).
- If you buy a **high-resolution digital poster export** ($19 USD one-time, plus applicable tax), payment is handled by a third-party payment processor. We never see or store full payment card numbers. Purchase records (such as your receipt email and transaction ID) are kept separately from your temporary tree session and are **not** deleted when the 4-hour session ends (see §6).
- We do not use advertising or analytics cookies or trackers.
- FamilySearch sign-in is **planned** (not yet enabled); §7 describes how it will work.

## 2. Information we handle

| Information | How it reaches us | Purpose |
|---|---|---|
| **GEDCOM file you upload** (up to **10 MB**) — names, dates, places, relationships, possibly notes about people, including **living people** | You upload it | Build your map and, if you choose, a poster preview/export |
| **Choices you make** — starting person, number of generations (2–8), poster layout choices | You select them | Build your map and poster |
| **Session cookie** `ancestry_session` **[ENG: rename at launch if the cookie name changes]** | Set by our server | Keep your map and upload tied to your browser |
| **Technical request data** — IP address, browser type, time, requested path | Automatic (our server and our hosting provider **Render** and its network provider **Cloudflare**) | Operate, secure, and troubleshoot the Service |
| **Purchase / payment metadata** (only if you buy a digital poster) — receipt/delivery email, transaction ID, purchase timestamp, amount, tax collected, and billing country/ZIP (and similar billing-region data the processor provides). We do **not** receive or store full payment card numbers. | You complete checkout with our payment processor; the processor shares limited metadata with us | Fulfill the purchase, send a receipt, prevent fraud, provide support, and meet tax/accounting obligations (see §6) |
| **Messages you send us** | You email [CONTACT_EMAIL] | Support, including purchase/refund requests |
| **FamilySearch data** (once sign-in launches) | From FamilySearch with your permission | Build your map (§7) |

Free use of the Service does **not** require your name, email, or payment details. If you purchase a digital poster, we (and the payment processor) will receive the purchase metadata above so we can deliver the file, send a receipt, and keep required records.

## 3. How your uploaded tree is processed and stored (current behavior)
1. The server reads your file, keeps only your **starting person and their direct ancestors** for the map (generation limit you choose; hard cap **120 people** per map), and discards other relatives from the map.
2. **Temporary file:** the original uploaded text is written to a private temporary file (owner-only permissions) in a per-session temporary folder on the server's local disk so you can pick a different starting person without re-uploading. This disk is **ephemeral** (cleared on restart, redeploy, or idle spin-down on our host).
3. **In memory:** the generated map (people, dates, places, coordinates) is held in the server's memory, keyed to your session cookie. Other visitors cannot access it.
4. Intermediate working files created during map generation are deleted when generation finishes.
5. **Deletion triggers:** (a) you click **Sign out / clear** (deletes the map and uploaded file); (b) **4 hours without activity** — the timer resets each time your browser talks to the server, and expired sessions are swept every ~5 minutes; (c) capacity eviction of the oldest idle sessions; (d) server restart/redeploy/spin-down.
6. Responses are sent with `Cache-Control: no-store`. You can also download your map as a standalone HTML file — that copy is yours; we do not retain it. A purchased high-resolution poster is generated from the **active session** and delivered for you to save; we do not permanently store the poster file or the underlying tree (see §6).
7. We do not manually read uploaded files; we do not use them to train machine-learning or AI models.

**[ENG]** The upload screen currently says "Stays private to your session — deleted when you leave." Deletion happens on sign-out, idle expiry, or restart — not instantly when you close the tab. Change the UI text or add a leave-time purge so this policy and the UI match.
**[ENG]** Confirm the sign-out/clear button is visible to users who only uploaded a GEDCOM (not signed in to FamilySearch).

## 4. Cookies and similar technologies
- **One cookie set by us, strictly necessary:** `ancestry_session` — random 256-bit identifier; `HttpOnly` (not readable by scripts), `SameSite=Lax`, `Secure` over HTTPS; lifetime **4 hours**, renewed with activity. It contains no personal data. **[ENG: update the cookie name here if it is renamed at launch.]**
- **No advertising, analytics, or tracking cookies; no local storage** is used by the app code.
- If you start a purchase, checkout takes place on pages operated by **[PAYMENT_PROCESSOR — e.g., Paddle or Stripe]**, which may set its own cookies (for example, to complete payment, prevent fraud, or remember checkout state) under that processor's policy. Those cookies are not set by Lineage Compass for advertising.
- Because your browser loads resources directly from third parties (§5), those parties see your IP address and browser details.

## 5. Third-party services

### 5.1 Geocoding (done by our server — your browser is not involved)
To find coordinates, our server sends **place strings from your file** (for example "Springfield, Illinois, USA") — and nothing else from your tree — to one or more geocoding providers.

**Current providers (as of the Dec 1, 2026 code audit):**
- **OpenStreetMap Nominatim** (`nominatim.openstreetmap.org`, operated by the OpenStreetMap Foundation). Request contains the place text, language preference, and an application User-Agent. It sees our server's IP, not yours. Policy: https://operations.osmfoundation.org/policies/nominatim/ · Privacy: OSMF privacy policy.
- **Open-Meteo Geocoding API** (`geocoding-api.open-meteo.com`, OpenMeteo GmbH, Switzerland), used only as a **fallback** when Nominatim refuses a request; it receives only the **first part of the place name** (e.g., the town). It is used solely for place→coordinates lookup, not weather. Terms/privacy: https://open-meteo.com/en/terms. **Open-Meteo's free tier is non-commercial only and will be removed or replaced before we charge for posters.**

**Planned commercial-safe provider at launch:** **[GEOCODER_AND_TILE_PROVIDER — planned: Geoapify (geoapify.com)]**. Geoapify states that its Free plan may be used for commercial websites and apps, including in production, within plan limits and with required attribution (https://www.geoapify.com/pricing/). Confirm print/static-map terms in writing before using Geoapify imagery in paid posters, and replace this paragraph with the live provider's name, endpoints, and privacy policy when the swap is complete. **[ENG / PLACEHOLDER]**

- **Shared place cache:** successful lookups (place text → coordinates) are stored in a server-side cache file that is **shared across all visitors and not linked to any person or session**, to reduce repeat requests. **If a place field in your file contains personal text (such as a street address of a living person), that text could be sent to these services and stored in the cache.** Remove such details before uploading. **[ENG]** Consider stripping house numbers/street-level text, or caching only city-level strings, before launch. **[ENG]** Cache file `data/geocode_cache.json` is currently tracked in the source repository.
- We cap lookups per map (default 150) and respect provider rate limits (Nominatim: one request per second, while it remains in use). Place names that cannot be found are reported to you and omitted from the map.

### 5.2 Map tiles, fonts, and scripts (loaded by your browser)
| Provider | What your browser requests | They can see |
|---|---|---|
| **OpenStreetMap tile servers** (`tile.openstreetmap.org`) **[ENG: replace with the commercial-safe tile provider, planned: Geoapify, before charging]** | Map image tiles for the area you view | IP address, browser, **map tile coordinates (approximate area you are viewing)**, and the `Referer` (our site's origin) |
| **Google Fonts** (`fonts.googleapis.com`, `fonts.gstatic.com`) | Typefaces | IP address, browser |
| **unpkg.com** CDN | Leaflet mapping library (integrity-checked) | IP address, browser |

**[ENG]** Self-host fonts and Leaflet before launch to remove the Google/unpkg disclosures; update §5.2 accordingly. When a map is opened as a local file, street tiles come from Esri (`arcgisonline.com`) instead — applies to downloaded standalone files, not the website. Paid poster files should not embed third-party basemap tiles until print rights are confirmed in writing (see `monetization-plan.md` §3.5).

### 5.3 Hosting
The Service runs on **Render** (render.com); traffic passes through **Cloudflare**. They process request data (e.g., IP addresses) and logs under their own policies. Our server logs request lines (client address, method, path, time); one-time OAuth codes are redacted from our logs. Log retention: [LOG_RETENTION_PERIOD — confirm Render's setting]. Uploaded file contents are never written to logs.

### 5.4 Payment processing
Digital poster purchases are processed by **[PAYMENT_PROCESSOR — e.g., Paddle or Stripe]** (see §6). Card data is submitted to the processor, not to us.

## 6. Payments & Digital Purchases
Lineage Compass offers an optional **$19 USD one-time** high-resolution digital poster export (plus any applicable sales tax or VAT collected at checkout). A free watermarked preview is available first so you can review spelling, layout, and locations before paying. Purchases are governed by our Terms of Service (Digital Poster Purchases, License & Refunds).

**Who processes payment.** Payments are processed by a third-party payment processor, **[PAYMENT_PROCESSOR — e.g., Paddle or Stripe]**. Lineage Compass **never sees or stores full payment card numbers**, CVV codes, or equivalent payment-account secrets. If the processor acts as **Merchant of Record** (for example, Paddle), that company is the seller of record for tax purposes and may issue the tax invoice / receipt under its own buyer terms; we still receive the fulfillment metadata below. If we use a processor where **we** are the seller of record (for example, Stripe Checkout), we are the merchant and the processor handles the card transaction on our behalf.

**What purchase metadata is retained (separate from your GEDCOM session).**

| Data | Typically retained by | Why we/they keep it |
|---|---|---|
| Receipt / delivery **email address** you enter at checkout | Payment processor and Lineage Compass | Send the receipt, contact you about delivery or refunds, and provide support |
| **Transaction ID** / order ID and payment status | Payment processor and Lineage Compass | Confirm the purchase, fulfill the download, prevent fraud and duplicate charges, and handle disputes |
| **Purchase timestamp**, item purchased, amount paid, currency, and any discount | Payment processor and Lineage Compass | Receipts, support, and accounting |
| **Tax / billing country and ZIP/postal code** (and similar region data the processor provides; not a full card number) | Payment processor and, as shared with us, Lineage Compass | Calculate/collect/remit tax where required, fraud prevention, and tax/accounting compliance |
| Full payment card number and security code | **Payment processor only** — not received or stored by Lineage Compass | To process the payment |

This purchase metadata is **not** stored in your temporary uploaded-tree session and is **not** deleted when that session expires after **4 hours of inactivity**, when you sign out/clear, or when the server restarts. Your GEDCOM file, in-memory map, and generated poster file remain session-scoped and temporary, as described in §3. **Download and save your poster immediately**; we do not keep a permanent copy of the file or of the tree used to generate it.

**How long we keep purchase records:** [PURCHASE_RECORD_RETENTION — typically as long as needed for receipts, fraud prevention, support, and tax/accounting compliance (often up to 7 years for tax records in the U.S.); ATTORNEY/CPA confirm]. The payment processor retains records under its own policy: [PAYMENT_PROCESSOR_PRIVACY_POLICY_URL].

**Your choices.** Providing an email at checkout is required to complete a purchase and receive a receipt. To request access, correction, or deletion of purchase records we hold (subject to legal retention duties), email [CONTACT_EMAIL]. Requests that would prevent us from meeting tax, accounting, or fraud-prevention obligations may be limited **[ATTORNEY]**.

## 7. FamilySearch sign-in (planned — publish only when live)
- **How it works:** you are redirected to FamilySearch to sign in; we never see your FamilySearch password. We use **OAuth 2.0 authorization code with PKCE**; FamilySearch returns a one-time code and we exchange it server-side for an access token.
- **Scopes/permissions:** currently requests `openid` [VERIFY final production scopes with FamilySearch]. Access is **read-only**: we call FamilySearch to read your profile (`users/current`) and your ancestors (`tree/ancestry`) for the starting person(s) you enter. We do not write to your tree.
- **Token handling:** the access token is held **in server memory only**, tied to your session; it is **never sent to your browser, never written to disk or logs**, passed only to the map-building process and to FamilySearch, and cleared when you sign out, when your session expires, or after at most 24 hours (FamilySearch token lifetime). We do not use refresh tokens.
- **FamilySearch data we receive:** names, sex, birth/death/burial dates and places, relationships, living flag, and person IDs for people your account can see. Kept in memory for your session only, shown only to you, **not shared publicly or with other users**, not used to train or prompt AI systems, and not combined with other data. No temple-ordinance data is requested. Paid poster exports of FamilySearch-derived maps will be enabled only after FamilySearch terms are confirmed in writing. **[ENG/ATTORNEY]**
- **Living people:** FamilySearch rules limit display of living-person information to the authenticated user. **[ENG/ATTORNEY: finalize — e.g., "We do not display living people other than you."]**
- **Revoking access:** you can end the session by signing out; to revoke the app's authorization in FamilySearch, [VERIFY steps in FamilySearch account settings].
- We are not affiliated with FamilySearch International [until/unless approved as a FamilySearch Compatible solution]. Your use of FamilySearch is governed by FamilySearch's terms and privacy notice.

## 8. Living people and sensitive information
GEDCOM files often include living relatives, health notes, or other sensitive details. **You are responsible for having the right to upload what you upload** (Terms §4). We recommend removing or privatizing living people and notes before uploading (most genealogy programs have a "privatize living" export option). The map uses names, dates, and places of the starting person and direct ancestors only; notes, media, and other relatives are not used. The Service is not intended for sensitive personal data you do not need on a map. If you download or print a poster, you are responsible for what that file contains and with whom you share it.

## 9. How we use and share information
We use information only to provide, secure, and improve the Service, to fulfill purchases, and to meet legal, tax, and accounting obligations. We **do not sell or share personal information for advertising**. We disclose information only to the service providers above (processing on our behalf or as described in §5 and §6), to comply with law/legal process, to protect rights and safety, or in a business transfer [ATTORNEY]. No profiling or automated decisions with legal effect are made.

## 10. Retention
| Data | Retention |
|---|---|
| Uploaded GEDCOM temp file, generated map, FamilySearch token & data, generated poster file | Until sign-out/clear, 4h idle expiry, eviction, or restart — whichever first. No backups of tree data. |
| Session cookie | 4 hours (sliding) |
| Shared place cache (place text → coordinates, no user link) | Until the host's ephemeral disk is reset; [ENG: define purge policy] |
| Purchase / payment metadata (email, transaction ID, timestamp, amount, tax/billing region) | [PURCHASE_RECORD_RETENTION] — kept independently of the 4-hour session |
| Server/host/network logs | [LOG_RETENTION_PERIOD] |
| Emails to us | [SUPPORT_EMAIL_RETENTION] |

## 11. Security
HTTPS everywhere; random session IDs; HttpOnly/SameSite/Secure cookie; same-origin request checks; per-visitor isolation; upload size limit; owner-only temp files; one-time OAuth state; card payments handled by a PCI-compliant payment processor so that full card numbers never touch our servers. No system is perfectly secure. Report concerns to [CONTACT_EMAIL].

## 12. Your choices and rights
- **Delete your session data now:** click Sign out / clear, or just close the tab and let it expire after 4 hours. This does not automatically erase purchase records needed for receipts, tax, or fraud prevention (§6, §10).
- **Access/correction/deletion requests:** we hold no account profile. Session-bound tree data is not indexed by name, so we generally cannot look up an uploaded file from a name or email. For purchase-record requests, contact [CONTACT_EMAIL] with your receipt email and transaction ID.
- **Utah:** the Utah Consumer Privacy Act applies only to businesses with ≥$25 million annual revenue meeting data-volume tests (https://commerce.utah.gov/dcp/ucpa/); we do not currently meet it **[ATTORNEY: confirm]**. **[ATTORNEY: add CCPA/CPRA, GDPR/UK GDPR, Canada text if serving those users, or state they are out of scope.]**
- **Third parties:** to exercise rights with OpenStreetMap, Open-Meteo, [GEOCODER_AND_TILE_PROVIDER — planned: Geoapify], Google, Render, Cloudflare, or [PAYMENT_PROCESSOR], contact them.

## 13. Children
Not directed to children under 13 and we do not knowingly collect their information. We do not knowingly sell digital posters to children. **[ATTORNEY: confirm age wording, including if the Terms use 18 for purchases.]**

## 14. International users
Servers are in the United States [VERIFY Render region]. If you purchase a poster from outside the United States, your payment and billing data are processed as described in §6, which may involve transfers to the United States and/or the payment processor's jurisdictions. **[ATTORNEY]**

## 15. Changes
We will post updates here and change the effective date; material changes will be highlighted in the app [CHANGE_NOTICE_METHOD].

## 16. Contact
Lineage Compass, LLC · [MAILING_ADDRESS] · [CONTACT_EMAIL] · https://lineagecompass.com

---
### Attorney/Engineering open items (delete before publishing)
1. UI text "deleted when you leave" vs actual deletion triggers (§3).
2. Finalize **[PAYMENT_PROCESSOR]** (launch recommendation in `launch-action-sheet.md`: **Paddle** as Merchant of Record; do not start on Lemon Squeezy — it is winding down). Insert the live processor's legal name and privacy-policy URL in §5.4 and §6 before publishing.
3. Swap geocoding and map tiles to the commercial-safe provider (**planned: Geoapify**) and remove Open-Meteo (free tier is non-commercial) and public OSM Nominatim/tiles before charging. Confirm Geoapify print/static-map terms in writing. Then replace the §5.1 / §5.2 placeholders with live endpoints and policies. (Sources in `llc-and-domain-plan.md` and `monetization-plan.md`.)
4. Whether a bare-minimum cookie notice banner is needed (our strictly necessary cookie, plus third-party checkout cookies).
5. Shared geocode cache & place-string sanitization (§5.1).
6. Render logs retention; Render region; purchase-record retention period.
7. FamilySearch scopes, living-person policy, FamilySearch-mandated disclosures, and written confirmation before paid exports of FamilySearch-derived maps.
8. Confirm `NOMINATIM_USER_AGENT` (or the successor provider's identifying header) is set in Render with a real contact.
9. **[ATTORNEY]** International (especially EU/UK) privacy and digital-purchase disclosures if selling to those buyers; alignment with the Terms refund / withdrawal language.
