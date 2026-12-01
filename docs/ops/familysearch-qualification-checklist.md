# FamilySearch Qualification Checklist — Ancestry Map

> Verified against FamilySearch developer docs on **Dec 1, 2026** (links below). Rules change; FamilySearch posts changes in its Change Log. Nothing here has been submitted.
> Live app: https://ancestry-map.onrender.com · Repo: `/workspace/ancestry-map` (audited read-only: `README.md`, `scripts/serve_map.py`, `scripts/familysearch_oauth.py`, `scripts/geocode_places.py`, `web/app.js`, `web/index.html`).

## 1. Bottom line

Ancestry Map cannot get a **production** FamilySearch App Key today. Beta access is automatic for a key, but **Production requires the Compatible Solution review**, and only a **legal, registered business or non-profit** is eligible for verification and Solutions Gallery listing. Personal and academic requests are denied. Live status: `GET /api/auth/status` shows `configured:false`, `signInAvailable:false` (no App Key set; GEDCOM upload works without one).

**Top blockers (in order):**
1. **No legal entity** → form LLC first (`llc-and-domain-plan.md`).
2. **"Read-only, no meaningful value for FamilySearch"** is on FamilySearch's likely-reject list. Ancestry Map is read-only visualization. It fits the likely-approve item "data analysis and graphical representations not available from FamilySearch", but needs a stated give-back/growth story (see §4).
3. **Business/marketing review**: roadmap, projected new users, landing page for FamilySearch traffic (video tutorial, help/support/contact, summary of API features), support presence. None exist yet.
4. **Hosting/availability + cache/session rules**: Render **Free** plan spins down after 15 min idle and is documented as "not for production"; FamilySearch lists "frequent downtime" as non-compliance. Server keeps maps up to 4h idle; FamilySearch wants sessions expired after the user is gone.
5. **Documented security policy** (management-approved) and the signed agreements (Compatible Product Affiliate Agreement, Security Assessment, Production App Key Request and Use Agreement).

## 2. Process (official)

| Step | What | Source |
|---|---|---|
| 1 | Submit the **Third-Party Service Provider Application Form** (linked from the "Get started" button on developers.familysearch.org). Form header states API access is only for organizations with software-development experience and application-marketing history. Keys are emailed after approval. | developers.familysearch.org |
| 2 | Build/test on **Beta** (an old snapshot of production data). Beta access does not imply approval. | /main/docs/getting-started, /main/docs/app-approval-considerations |
| 3 | In **My App**, click **Apply for Compatibility** (read first). Sign & return: Compatible Product Affiliate Agreement, Security Assessment, Production App Key Request and Use Agreement. | /main/docs/compatibility-review-process |
| 4 | Product review (screenshots, recorded demo, or working beta URL; usually demo/interview), per **read operation type** (each reviewed independently). | same |
| 5 | Production key issued; list in Solutions Gallery. **Write** compatibility is a separate later application (extended product + technical + security review); changes to write behavior must be re-verified before release. | same |

Exact form fields are not publicly viewable; the brief in §5 is a content draft to paste from.

## 3. Requirement-by-requirement gap analysis

Legend: ✅ done · 🟡 partial · ❌ gap · 🧭 decision.

### 3a. Authentication / security (Checklist: "Authentication Compatibility")
| Requirement | Ancestry Map today (from code) | Status | Action / owner |
|---|---|---|---|
| OAuth 2 authorization-code flow directly via FamilySearch login page; PKCE for native | `familysearch_oauth.py`: `response_type=code`, `code_challenge_method=S256`, random single-use `state` (10-min TTL), loopback + hosted redirect, token exchange server-side | ✅ | — |
| Each user gets own access token | Per-visitor `SessionStore`; token per cookie session | ✅ | — |
| Token protected; any cookie enabling token use must be Secure | Token never sent to browser. Cookie `ancestry_session`: 256-bit random, `HttpOnly; SameSite=Lax; Secure` (on https), `Max-Age=4h` sliding | ✅ | Verify `Secure` present on prod (Render sets `X-Forwarded-Proto`) — Eng smoke test |
| TLS end to end | Render/Cloudflare TLS; app calls `https://api.familysearch.org` | ✅ | — |
| No permanent storage of API session ID | Hosted: memory only (`SessionStore(persist=False)`), 24h max token age. **Local mode** writes `~/.ancestry-map/session.json` (0600) | 🟡 | Submit **hosted** mode only; make local default memory-only or exclude from review |
| Refresh tokens | Not used | ✅ | (Only for approved service accounts) |
| Documented security policy, reviewed periodically, approved by management | None | ❌ | Ops: 1–2 page policy once LLC exists |
| Sign-out | `/api/auth/logout` clears token, map, uploaded GEDCOM (hosted) | ✅ | Add visible Sign out in hosted UI even without FS sign-in (confirm) |
| Scope | `scope=openid` default | 🧭 | Confirm with Developer Support which scopes production keys need |

### 3b. Read compatibility
| Requirement | Today | Status | Action |
|---|---|---|---|
| Demonstrate proper implementation of each read type used. Ancestry Map uses **Read User** (`/platform/users/current`) and **Read Person** (pedigree via `/platform/tree/ancestry`, ≤8 gens/request, stitched) | Implemented, mock-tested (`test_oauth_and_gedcomx.py`, `test_hosted_mode.py`) | 🟡 | Eng: confirm both endpoints are in the **documented** API reference. **Undocumented APIs → key disabled and no listing.** |
| Cache handling: don't store in local memory; purge cache on back button and at end of user session | Responses sent with `Cache-Control: no-store`. Server holds FS-derived map in memory until sign-out or **4h idle TTL** (`SESSION_TTL_HOURS`); per-build temp dirs deleted after build | 🟡 | Eng: shorter TTL for FS-sourced sessions (e.g. 15–30 min), purge on `pagehide`/explicit end, ask Support whether TTL purge satisfies "session ends" |
| Living/ordinance data visible only to the authenticated user (self, spouses, children); deceased (or born 110+ yrs ago) can be shared | Per-session isolation ✅; records carry a `living` flag (`gedcomx_person_record`) but living ancestors (e.g. user's living parents) are not filtered | 🟡 | Eng: decide to omit/redact `living` persons other than the user (and spouse/children if ever shown). No LDS/ordinance data is read ✅ |
| Web apps and living-person storage | FamilySearch docs conflict: review-process page says solutions may save but not publicly share living data; the older benefits page says **web apps cannot store living-person data** | 🧭 | Ask Developer Support; safest = never persist beyond session, omit living |
| Don't use FamilySearch content with AI (input/training) | Not done | ✅ | Keep it that way; state in privacy policy |
| Data quality: provide a way to report inaccuracies/abuse to FamilySearch | None | ❌ | Eng: footer/help link to FamilySearch's reporting path |
| OWASP-style web security | Host/Origin checks, JSON/custom-header CSRF guard, `nosniff`, `X-Frame-Options: DENY`, upload cap 10 MB, per-session caps | ✅ | Add CSP + self-host fonts/Leaflet (currently Google Fonts + unpkg) |
| Do not frame FamilySearch pages | Not framed | ✅ | — |

### 3c. Branding / attribution
| Requirement | Status | Action |
|---|---|---|
| "FamilySearch Compatible" logo **required** in the app and on product/landing pages once verified; must link to the Gallery permalink; print needs asterisk + disclosure | ❌ (not yet eligible) | After approval only. Do **not** use FamilySearch logos before then. Follow the Solution Program Brand Guide. |
| Tree icons only for programmatic functions (API calls/auth); not as favicon or logo substitute | n/a | Eng: don't use them decoratively |
| Don't make third-party features look like FamilySearch features; linking to FS pages only per "Linking to FamilySearch Pages" (Campaign ID, trademark guidelines) | 🟡 | Add "Not affiliated with FamilySearch" until approved; request a CID when adding deep links |
| OpenStreetMap attribution on map | ✅ (Leaflet attribution control) | Keep visible |

### 3d. Organization, marketing, support (Gallery qualification)
| Requirement | Status | Owner |
|---|---|---|
| Legal registered business/non-profit; on-going entity with business purpose, product plan/roadmap, projected users | ❌ | Preston/Ops |
| Website with landing page for FamilySearch traffic: **video tutorial**, help/support/contact/feedback links, **summary of features that use the FamilySearch API** | ❌ | Ops + Eng |
| Public privacy policy + terms (drafts in this folder) linked in app footer | ❌ (none linked in `index.html`) | Ops (attorney review) + Eng |
| English-language product | ✅ | — |
| Responsive support (non-compliance clock is 5–7 days to fix issues) | ❌ | Ops: support inbox [CONTACT_EMAIL] |
| Production-grade hosting, low downtime | ❌ (`render.yaml` `plan: free`) | Preston: paid instance (Render pricing page lists 0.5 CPU/512 MB at $7/mo) |
| AI Utilization Disclosure Addendum if any part of the Solution was created with generative AI | 🧭 | Preston: disclose AI-assisted development; ask Support if code authoring counts |
| Production redirect URI registered for the **final** domain (changes go through Developer Support) | ❌ | Pick domain first, then register `https://[CUSTOM_DOMAIN]/api/auth/callback` |

## 4. Give-back / growth angle (to strengthen "not read-only fluff")
FamilySearch says ideal apps grow Family Tree data and bring new users. These are **ideas, not FamilySearch requirements** — validate with Developer Support:
1. **Place-quality report**: list ungeocoded/ambiguous birth/burial places per map so users can fix them in their tree (data FamilySearch doesn't show visually).
2. **Funnel in**: GEDCOM users get a "connect/create a FamilySearch account" path; deep-links back to each person in FamilySearch (with CID).
3. **Visual analysis unavailable on FamilySearch**: timeline migration playback, shareable/downloadable map.
4. **Later (write compat)**: save map snapshot as a Memory, or place standardization suggestions — each triggers extended review.
Do not build write features before read approval.

## 5. Pre-filled application brief (copy into the form; edit `[PLACEHOLDER]`s)

**Organization:** [COMPANY_LLC_NAME], a Utah limited liability company (Utah entity no. [UTAH_ENTITY_NUMBER], EIN on file, formed [FORMATION_DATE]). Principal office: [BUSINESS_ADDRESS]. Website: https://[CUSTOM_DOMAIN]. Contact: [CONTACT_NAME], [CONTACT_EMAIL], [PHONE]. Software-development experience: [PRESTON_BIO_1_PARAGRAPH — projects, years, employer if appropriate].

**Product:** Ancestry Map — an interactive web map of a user's ancestors' birth and burial places with life paths, parent lines, and a present-to-past timeline slider. Web app (Python, no third-party libraries) hosted at https://[CUSTOM_DOMAIN] (currently https://ancestry-map.onrender.com). Free tier: upload a GEDCOM (≤10 MB), no sign-in. FamilySearch tier: user signs in with FamilySearch and maps their own tree.

**FamilySearch API use (read only, initial):** OAuth 2.0 authorization code + PKCE (S256) via ident.familysearch.org; Read User (`/platform/users/current`); Read Person/pedigree (`/platform/tree/ancestry`, up to [MAX_GENERATIONS] generations, capped at 120 people per map). No write, no memories, no ordinance data, no historical-record search, no undocumented APIs, no AI use of FamilySearch content. Requested environments: Beta now, Production after review. Redirect URIs: `https://[CUSTOM_DOMAIN]/api/auth/callback` (production) and `https://ancestry-map.onrender.com/api/auth/callback` (beta testing).

**Data handling:** Access token held server-side in memory only, never sent to the browser, cleared on sign-out/expiry (max 24h). Browser cookie is a random session ID (HttpOnly, SameSite=Lax, Secure). FamilySearch-derived data is kept in memory for the session only, per-user isolated, sent with `Cache-Control: no-store`, never shared publicly; living persons shown only to the signed-in user [CONFIRM living-person policy]. Only public place-name strings (no names/dates/IDs) are sent to third-party geocoders.

**Value to FamilySearch & users:** visual analysis of migration across generations not available in FamilySearch; lowers barrier for new family-history users via no-account GEDCOM entry; funnels users to FamilySearch [FILL_IN give-back features from §4]. Projected new users: [PROJECTED_USERS_12MO]; marketing plan: [RootsTech 2027, genealogy communities, content — see launch plan].

**Business model:** [FREE_ONLY | FREE + OPTIONAL SUPPORTER/PRO TIER at $X] — [PRICING_PLAN].

**Support:** [SUPPORT_URL], [CONTACT_EMAIL], target response [RESPONSE_TIME]. Landing page for FamilySearch traffic: https://[CUSTOM_DOMAIN]/familysearch [TO BUILD: video tutorial URL [VIDEO_URL], help/contact, feature summary].

**Roadmap:** [Q1–Q4 roadmap bullets]. **AI disclosure:** [DESCRIBE — AI-assisted software development; no AI processes FamilySearch content].

## 6. Recommended order
1. Decide name/domain + form LLC (Ops, ~1 week) → 2. Upgrade Render plan + custom domain + fix Eng items (TTL, living filter, CSP, self-host assets, legal links, support/report links) → 3. Build landing page + video → 4. Submit provider application → 5. Beta test → 6. Apply for Read Compatibility → 7. Gallery listing & RootsTech.

## Sources
- https://developers.familysearch.org/ (overview, application form entry point, "No charge for API access")
- https://developers.familysearch.org/main/docs/getting-started
- https://developers.familysearch.org/main/docs/app-approval-considerations
- https://developers.familysearch.org/main/docs/compatibility-review-process (process, alignment guidelines, data security, AI, logo/disclosure, non-compliance)
- https://developers.familysearch.org/main/docs/compatibility-checklist (authentication & read checklists)
- https://developers.familysearch.org/main/docs/authentication
- https://developers.familysearch.org/main/docs/logos-and-artwork
- https://developers.familysearch.org/main/docs/contributing-to-the-familysearch-family-tree (living-person sharing)
- https://www.familysearch.org/innovate/api-compatibility-benefits (Gallery qualifications, landing page, web-app living-person note)
- https://render.com/docs/free · https://render.com/pricing
