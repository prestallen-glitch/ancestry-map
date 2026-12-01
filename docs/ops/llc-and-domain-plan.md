# Utah LLC + Domain + Launch Plan — Ancestry Map

> Fees verified **Dec 1, 2026**. Nothing has been filed, bought, or changed (no Render settings touched). Not legal/tax advice — confirm with a Utah attorney/CPA. Placeholders in `[BRACKETS]`.
> **Why now:** FamilySearch only reviews a **legal registered business/non-profit** for Production keys and Gallery listing (see `familysearch-qualification-checklist.md`).

## Part A — Utah LLC

### A1. Verified state fees (Utah Division of Corporations & Commercial Code)
Source: official fee schedule "Updated Fee Schedule July 1, 2025" (FY2026) — https://commerce.utah.gov/wp-content/uploads/2023/04/currentfees.pdf. *I found no newer (FY2027) schedule; re-check at filing time.* All fees are **non-refundable**.

| Item | Fee |
|---|---|
| **LLC Certificate of Organization** (domestic formation) | **$59** |
| **Annual report / renewal** (includes $5 State single-sign-on surcharge) | **$18** per year |
| Late renewal fee | $10 (reinstatement of an expired LLC: $54 + $18 for each missed year + $10 delinquency) |
| Expedited processing | $75 per filing (optional) |
| Name reservation | $22 (optional) |
| Assumed name (DBA) registration / renewal | $22 / $18 (only if trading under a different name) |
| Amendment / change (e.g., change registered agent on an LLC record) | $17 |
| Certificate of existence (short / long) | $12 / $20 (banks or FamilySearch may ask) |
| Utah state trademark (optional) | $50 initial, $50 renewal |

Other facts: file online with a **UtahID** at Business Registration (Formations → Domestic Formations → Domestic LLC) — https://commerce.utah.gov/corporations/business-entities/domestic-limited-liability-company/. Division phone (801) 530-4849, corpucc@utah.gov. Renewal is due the last day of the anniversary month and can be filed early (per third-party summary https://www.llcutah.org/llc-filing-fee/ — confirm in the portal).

### A2. Step-by-step
1. **Pick the legal name** (can differ from the product name). Check Name Availability at the Division (free search) — nothing is final until approved. Optionally reserve for $22.
2. **Choose a registered agent** (required; must have a **Utah street address**, not just a P.O. box; can be you, another individual/entity, or a commercial agent). Details below.
3. **Prepare the Certificate of Organization** content (official form shows: LLC name; principal office street address; registered agent name + Utah address; organizer signature; optional members/managers, duration, purpose). Form: https://commerce.utah.gov/wp-content/uploads/2023/04/llcdomestic-1.pdf.
   **Privacy note:** all registration info is a **public record** (GRAMA 63G-2-201); the Division suggests using the business address instead of a home address. Consider a [VIRTUAL_OFFICE/COMMERCIAL_ADDRESS] if you don't want your home public.
4. **File online** → pay **$59** (+$75 if you want expedited). Save the stamped certificate and entity number.
5. **Operating agreement** (not filed with the state; keep in records): members/ownership, management, capital, profit split, [IP assignment of Ancestry Map code/brand from Preston personally to the LLC — important for FamilySearch and any future sale], dissolution. Templates are fine for a single-member LLC; attorney review recommended because you'll also have IP assignment. **[ATTORNEY]**
6. **EIN — free from the IRS**, online, issued immediately: https://www.irs.gov/businesses/small-businesses-self-employed/apply-for-an-employer-identification-number-ein-online. Form the LLC first. You need the responsible party's SSN/ITIN; complete in one session (15-min inactivity timeout); one EIN per responsible party per day; print the confirmation. **Never pay a third party for an EIN.**
7. **Business bank account** (separate from personal): bring certificate of organization, EIN confirmation, operating agreement, ID. Monthly fees vary by bank — [GET_QUOTES; many offer $0 tiers]. Use it for the domain, hosting, and any revenue.
8. **Local/other registrations**: city/county business license [VERIFY with your city]; Utah State Tax Commission account if collecting sales tax on any paid tier [CPA — confirm taxability of digital subscriptions]. Default federal tax: single-member LLC is "disregarded" unless you elect otherwise [CPA].
9. **FinCEN BOI report: not required for U.S.-formed LLCs.** FinCEN's final rule effective **Aug 14, 2026** permanently excludes domestic entities (https://www.federalregister.gov/documents/2026/08/14/2026-16576/beneficial-ownership-information-reporting-requirement-revision; https://www.fincen.gov/boi). Re-check if rules change.
10. **Calendar the annual report**: $18 each year by the last day of the anniversary month (late +$10). Update the registered agent via amendment if it changes.
11. Assign IP, then set the **LLC as owner** of: domain, Render workspace/billing, GitHub org/repo, FamilySearch developer account, support email.

### A3. Registered agent options
| Option | Cost | Notes |
|---|---|---|
| **Yourself / a Utah-resident individual** | $0 | Needs a Utah street address open during business hours; your address becomes public record. |
| **Commercial registered agent** | **Typically ~$90–$250/yr (third-party market estimate, not official)** — [GET_QUOTES] | Privacy + reliability; the agent (not you) pays the state's $52 commercial-agent registration. https://commerce.utah.gov/corporations/business-entities/commercial-registered-agent/ |
| Switching agent later | $17 amendment fee on your LLC record (see fee schedule) | |

### A4. Realistic startup budget (year 1)
| Line | **Minimum** | **Comfortable** |
|---|---|---|
| Utah Certificate of Organization | $59 | $59 |
| Expedite | — | $75 |
| Registered agent | $0 (self) | ~$125 (estimate; range above) |
| EIN | $0 | $0 |
| Domain(s) (.com at Cloudflare Registrar $11.17/yr; see Part B) | $11.17 | ~$22.34 (.com + one defensive/alt) |
| Render compute (Hobby workspace $0 + paid instance: $7/mo 0.5 CPU/512 MB, or $25/mo 1 CPU/2 GB) | $84 ($7×12) | $300 ($25×12) |
| Attorney review of privacy/terms/operating agreement | — (DIY risk) | [ATTORNEY_QUOTE — not estimated] |
| Business bank | [bank fee, often $0] | [bank fee] |
| **Total ex-attorney** | **≈ $154** | **≈ $581** |
| **Recurring from year 2** (annual report $18 + domain + hosting [+ RA]) | ≈ $113/yr | ≈ $480/yr |
Render figures are from https://render.com/pricing; the Free plan ($0) spins down after 15 min idle, loses in-memory sessions, and Render states it is not for production (https://render.com/docs/free).

---

## Part B — Domain, branding, Render custom domain

### B1. Costs (do not buy yet)
| Registrar | .com cost | Source / note |
|---|---|---|
| **Cloudflare Registrar** | **$11.17/yr** register & renew (at-cost; no markup; WHOIS privacy included; must use Cloudflare DNS) | Third-party trackers, Nov–Dec 2026; confirm in the registrar search before buying |
| Namecheap | $15.98 first year; ~$20.18/yr renewal incl. ICANN fee | corg.com comparison (Nov 2026) |
| GoDaddy | ~$23.19/yr renewal | same |
Other TLDs at Cloudflare (third-party table, Sep 2026): `.app` ≈ $14.20, `.dev` ≈ $12.20, `.co` ≈ $30, `.io` ≈ $32 reg / $50 renew — prefer `.com`/`.app`.

### B2. Name/domain directions (availability NOT verified — check registrar + USPTO search before choosing)
Avoid "FamilySearch" in the name (FamilySearch trademark guidelines). Be cautious with "Ancestry…" (a registered brand of Ancestry.com — expect trademark scrutiny) — **[ATTORNEY: trademark search]**.
1. **RootsAtlas** (rootsatlas.com / .app) — "atlas" signals maps; warm genealogy cue.
2. **KinTrail** (kintrail.com / kintrail.app) — short, migration-path imagery.
3. **Forebear Map** (forebearmap.com) — clear, descriptive, memorable.
4. **Wherefrom** (wherefrom.app / wherefrom.com) — "where we're from"; consumer-friendly.
5. **Lineage Lines** (lineagelines.com) — evokes life paths + parent lines in the product.
6. **Homeward Roots** (homewardroots.com) — emotional, heritage-travel angle.
7. **TimelineRoots** (timelineroots.com) — highlights the unique present→past slider.
8. **PathsOfOurAncestors** (pathsofourancestors.com) — long but self-explanatory SEO name.
Suggest picking by: short, easy to spell aloud (RootsTech talks), `.com` obtainable, no confusing trademarks, works as `app.` subdomain.

### B3. Render custom-domain setup (official: https://render.com/docs/custom-domains)
Prereq: service must be a web service; Hobby workspace includes **2** custom domains (extra $0.25/mo each); TLS certificates are automatic; HTTP→HTTPS redirect automatic.
1. Render Dashboard → ancestry-map service → **Settings → Custom Domains → + Add Custom Domain** → enter `[CUSTOM_DOMAIN]` (adding root auto-adds `www` with redirect, and vice versa).
2. At the DNS provider, add the records Render displays (CNAME for `www`/subdomains; root-domain record per provider). **Remove any `AAAA` records** (Render uses IPv4). If you set `CAA` records, allow `letsencrypt.org` and `pki.goog`.
3. Click **Verify** in Render (wait for DNS propagation); Render issues TLS.
4. **Update env vars *before* switching traffic** (`serve_map.py` pins the Host header when `PUBLIC_BASE_URL` is set):
   - `PUBLIC_BASE_URL=https://[CUSTOM_DOMAIN]`
   - `ALLOWED_HOSTS=ancestry-map.onrender.com` (keep old host working during transition)
   - `NOMINATIM_USER_AGENT=AncestryMap/1.0 (+https://[CUSTOM_DOMAIN]; [CONTACT_EMAIL])` (OSM policy requires an identifying UA; `render.yaml` has it as `sync: false`, so confirm it's set).
5. After FamilySearch approval path is clear: register `https://[CUSTOM_DOMAIN]/api/auth/callback` as the production redirect URI (via Developer Support). Don't use `FAMILYSEARCH_CLIENT_ID` until a key exists.
6. Optionally disable the `onrender.com` subdomain later (`renderSubdomainPolicy: disabled`) — then it returns 404; only after redirect URIs and links are updated.
7. Add `render.yaml` change (`plan: starter`-class paid compute, keep `numInstances: 1` because sessions are in memory) — **code/infra change for Eng; not done here.**

---

## Part C — Launch & monetization roadmap

### C1. Tiers
| Tier | Contents |
|---|---|
| **Free** | GEDCOM upload (≤10 MB, ≤120 people, up to 8 generations), interactive map + timeline, download standalone HTML. No account. |
| **Supporter / Pro (candidates)** | Larger trees/more people; export animated GIF/MP4 or print-quality poster; compare multiple roots/families; custom map styles; remove branding; saved maps (needs accounts + storage + new privacy terms). Keep paid features on **user-uploaded GEDCOM data** at first. |

### C2. Constraints before charging (all verified)
- **Open-Meteo free API is non-commercial only**: "websites or apps that have subscriptions or display advertisements" are commercial; **voluntary donations/tip jar are allowed**. https://open-meteo.com/en/terms → a Pro subscription needs an Open-Meteo paid plan or removal of the fallback; a donation model does not.
- **Public Nominatim**: ≤1 req/sec, must cache, identify the app, show attribution, be able to switch provider; commercial users warned access may be withdrawn. https://operations.osmfoundation.org/policies/nominatim/ → plan a paid/commercial or self-hosted geocoder before scale/monetization.
- **OSM tiles**: attribution, valid UA/Referer, no bulk/offline prefetch; services that seek donations/commercial should expect access may be withdrawn. https://operations.osmfoundation.org/policies/tiles/ → budget for a commercial tile provider at scale.
- **FamilySearch**: API access is free; solutions "should be Compatible for commercial distribution", and Gallery lists by price; the public docs reviewed show **no explicit ban on charging**, but the signed agreements are not public — **confirm monetization terms with Developer Support before pricing FamilySearch-powered features.** Living-person data may not be shared publicly; don't build resale of FamilySearch data. Write features need separate approval.
- Privacy/Terms need updating for any accounts, payments, storage, or analytics.

### C3. Phased roadmap (dates are targets)
| Phase | Target | Actions |
|---|---|---|
| 0 Foundation | Dec 2026 | Choose name; form LLC; EIN; bank; IP assignment; Render paid plan + custom domain; attorney reviews policy/terms; publish them in-app. |
| 1 Hardening | Dec 2026–Jan 2027 | Eng items from the qualification checklist (TTL, living filter, CSP, self-host assets, report/support links); landing page + **video tutorial**; support inbox. |
| 2 Soft launch (GEDCOM free) | Jan–Feb 2027 | Post for feedback; collect testimonials; track funnel (privacy-friendly analytics only if policy updated). |
| 3 FamilySearch | Jan 2027→ | Submit provider application; beta; apply for **Read** compatibility; sign agreements; Gallery listing. |
| 4 RootsTech push | **Mar 4–6, 2027** (Salt Palace, Salt Lake City — https://www.familysearch.org/en/blog/rootstech-2027-registration) | Attend (attendee ticket) or exhibit via the RootsTech Exhibitor Resource Center; demo the timeline slider. Don't count on Gallery approval by then. |
| 5 Monetize | Q2 2027 | Add supporter/pro after geocoder/tile plan and FamilySearch terms are settled. |

### C4. Launch channels
- **FamilySearch Solutions Gallery** (post-approval; strongest channel; requires landing page with tutorial video, support links, FamilySearch-feature summary, Compatible logo).
- **RootsTech 2027** (above).
- **Reddit r/Genealogy** and **Facebook genealogy groups** — read each community's self-promotion rules and get moderator/admin OK first [RULES NOT VERIFIED]; lead with a free map of a sample family and a "what's your ancestors' furthest birthplace" hook.
- **Developer/standards communities named by FamilySearch**: RootsDev and FHISO.
- Genealogy software forums/YouTubers for RootsMagic, Gramps, MyHeritage and Ancestry GEDCOM export users (the app's how-to-get-a-.ged guide targets these); local genealogy societies and Family History Centers.
- SEO pages: "map your family tree from a GEDCOM", "ancestor migration map".
Do **not** post or message anyone until Preston approves copy.

## Decisions for Preston
1. **Name + domain** (pick from §B2; run trademark check) and who is the LLC's legal name.
2. **Registered agent & address**: self (free, public address) vs commercial (~$125/yr) vs virtual office.
3. **Monetization model**: free + donations (fits Open-Meteo/OSM norms) vs paid Pro (needs paid geocoder/tiles and FamilySearch confirmation).
4. **Hosting budget**: move Render off Free to $7/mo (min) or $25/mo (comfortable) — required for credible review.
5. Disclosure/ownership items: AI-assisted-development disclosure to FamilySearch; open-source vs proprietary license; IP assignment to the LLC.
