# Globe Roots

*Find out where you came from.*  ·  <https://ancestry-map.onrender.com>  ·  [CONTACT_EMAIL]

**Globe Roots** (repo and Render service: `ancestry-map`) is an interactive Leaflet map of where your ancestors were **born**: one birthplace pin per ancestor, subtle curved lines from each child to their parents (one **Show lines** switch), a **"You (birthplace)" star** for the starting person, and a single **timeline slider** that runs backward in time (drag or Play to watch the family unfold from you back to the earliest ancestor). Anyone can download it, connect **their own FamilySearch account** (OAuth 2.0 + PKCE), enter **any FamilySearch person ID** their account can see, and generate the map.

- **Live demo / hosted site:** <https://ancestry-map.onrender.com>. It opens on an **upload-first landing page**: drop a `.ged` file and get a map, no account or install needed.
- **Printable poster ($19):** a free watermarked preview of a frame-worthy 18×24 or 24×36 in poster, with full-resolution SVG / 300 DPI PNG / vector PDF downloads once unlocked (see *Printable posters*).
- Pure **Python 3.9+ standard library**: no pip installs, no Node, no database. Poster PNG/PDF export uses `rsvg-convert` (`librsvg2-bin`, installed by the Dockerfile).
- Runs on your own computer at `http://127.0.0.1:8000`, or as a multi-user **hosted website** (Docker, Render, Fly.io; see *Deploy as a Hosted Website*). Your FamilySearch password is typed only on FamilySearch.org; the app only ever holds a short-lived access token.

---

## Quick start (anyone who downloads it)

1. Install Python 3.9 or newer (<https://www.python.org/downloads/>).
2. Unzip the project and start it:
   - **macOS / Linux:** double-click or run `./start.sh`
   - **Windows:** double-click `start.bat`
   - or run `python3 scripts/serve_map.py --open`
3. Your browser opens the map (an example family is shown until you build your own).
4. In the **Starting person** panel → **FamilySearch Account**:
   - Open **App Key Setup**, paste a FamilySearch **App Key**, choose **Beta** or **Production**, then click **Save** (see "Get a FamilySearch App Key" below).
   - Click **Connect FamilySearch Account**, sign in on FamilySearch.org and accept.
5. Back on the map you'll see *Signed in as …*. Click **Use my ID** (your own tree person) or type any person ID (e.g. `KWZX-DPL`, or several comma-separated), choose how many ancestor generations (default: 5, to 3rd great-grandparents) and click **Build Map**.

The access token is kept in memory and in `~/.ancestry-map/session.json` (0600, removed on **Sign out**). Use `--no-session-file` to keep it in memory only. FamilySearch tokens expire after inactivity, at most 24 hours; then just connect again.

## Get a FamilySearch App Key

What FamilySearch's developer docs said when this was written (Dec 2026, developers.familysearch.org):

1. **Create a developer account** and sign in at <https://developers.familysearch.org/> (FamilySearch also has a Third-Party Service Provider application form; keys are emailed after approval).
2. Under **My App**, create a new app (type: *Web* or *Desktop/Native*). It gets an **App Key**: that is the OAuth `client_id`.
3. **Register the redirect URI** `http://127.0.0.1:8000/api/auth/callback` for the key. Redirect URIs must be pre-registered, or the authorization page returns an error. Registration for Beta/Production goes through **Developer Support**. FamilySearch recommends `127.0.0.1` over `localhost` for loopback redirects. If you run on another port, register `http://127.0.0.1:<port>/api/auth/callback` (or set `FAMILYSEARCH_REDIRECT_URI`).
4. **Beta vs Production**
   - **Beta**: a new key is enabled for Beta automatically. Beta is an *old snapshot* of production data (`identbeta.familysearch.org` / `apibeta.familysearch.org`), so it's good for testing the flow. Your real, current tree may be missing or out of date there.
   - **Production** (your real, current tree): FamilySearch requires its **Compatible Solution / compatibility review**. You apply for *read* compatibility under My App, sign the Compatible Product Affiliate Agreement, Security Assessment and Production App Key Request and Use Agreement, then pass product, technical and security review. FamilySearch says only a legal, registered business or non-profit is eligible for verification and Solutions-gallery listing. Ask Developer Support about personal / non-commercial use.
5. In the app: **App Key Setup** → paste the key → pick Beta/Production → **Save** (stored in `config.json`, 0600, git-ignored), or set env vars:

```bash
export FAMILYSEARCH_CLIENT_ID=your-app-key
export FAMILYSEARCH_ENV=beta            # or production
export FAMILYSEARCH_REDIRECT_URI=http://127.0.0.1:8000/api/auth/callback   # optional
```

## Architecture

```
 your browser ──► http://127.0.0.1:8000  (scripts/serve_map.py, stdlib HTTP server, loopback only)
     │                 ├─ web/ (Leaflet map UI)
     │                 ├─ /api/auth/*  OAuth 2.0 Authorization Code + PKCE (scripts/familysearch_oauth.py)
     │                 └─ /api/build → scripts/build_ancestry_map.py
     │                                   ├─ FamilySearch Platform API (Bearer token)
     │                                   │    /platform/users/current, /platform/tree/ancestry (≤8 gens/request, stitched)
     │                                   ├─ geocode_places.py (OpenStreetMap Nominatim + data/geocode_cache.json)
     │                                   └─ web/data/ancestry_map_data.json + ancestry_map_standalone.html
     └─ FamilySearch.org sign-in page ◄─► ident(beta).familysearch.org  (redirect back to /api/auth/callback)
```

**Why a local web app with OAuth 2.0 + PKCE?** It's the simplest setup that still lets anyone use their own account:
- **Nothing to host and no shared secrets.** The app is a "native/loopback" OAuth client. PKCE (`S256`) replaces a client secret, which FamilySearch requires for native apps. The loopback redirect (`http://127.0.0.1:<port>/…`) is one of FamilySearch's documented native-app redirect methods.
- **Each user sees exactly what their account can see.** Every API call carries *that user's* Bearer token, so FamilySearch enforces privacy (e.g. your own living relatives show up for you only). Person caches are separate per user: `data/cache_<sha256(env:userId)[:16]>.json`, never seeded or shared.
- **Zero install friction.** Python stdlib + a browser is all it needs, and the same code works on macOS, Windows and Linux.
- **Security details.** The server binds to 127.0.0.1. POSTs must be `application/json` and same-origin (CSRF guard). The Host header is checked (DNS-rebinding guard). `state` is random and single-use with a 10-minute TTL. OAuth codes are redacted from logs. Tokens are never sent to the browser or written under `web/`.

**Upgrade paths**
- **One-file desktop app:** `pyinstaller --onefile --add-data "web:web" --add-data "data/sample_*:data" scripts/serve_map.py`. You get a double-clickable executable per OS (same loopback OAuth flow). Code-signing/notarization is recommended for macOS/Windows.
- **Hosted web app (no download):** done. See **Deploy as a Hosted Website** below (`HOSTED_MODE=true`).
- Electron/Tauri wrappers are possible but add a lot of weight for little gain over the two options above.

## Deploy as a Hosted Website

The same `scripts/serve_map.py` runs as a multi-user website when `HOSTED_MODE=true`. Visitors need nothing installed:

- **Upload a GEDCOM, no account needed.** The landing page is a big **drag-and-drop zone** for a `.ged` file (up to 10 MB; also click to browse). It works on day one, even before you have a FamilySearch App Key.
  - A built-in **tabbed "How to get a .ged file" guide** covers **FamilySearch (via RootsMagic 12 Essentials)**, **Ancestry** and **MyHeritage** (steps checked against each company's help page, Dec 2026; see [Getting a GEDCOM file](#getting-a-gedcom-file)).
  - Ancestry's export arrives as a **`.zip`**: upload the `.zip` directly (the first `.ged` or `.rmtree` inside is used; the unzipped size must stay under 2× the upload limit) or the unzipped `.ged`.
  - **RootsMagic `.rmtree` files upload natively** (RootsMagic 8–12 SQLite databases): after RootsMagic downloads your FamilySearch tree, drop the `.rmtree` straight in, with no GEDCOM export step. See [RootsMagic .rmtree import](#rootsmagic-rmtree-import).
  - **Show my birthplace** (on by default) keeps a living starting person on the map as an anonymous **★ You (birthplace)** pin. See [Privacy: living people](#privacy-living-people).
  - A **searchable starting-person picker** lets you type a name or surname to find anyone in the file (up to 5,000 candidates).
  - An **ancestor-generations selector** (2–7, **default 5 = to 3rd great-grandparents**) sets how far back to map.
  - Progress messages show each stage, including `Mapping places (i / n)…`.
  - **Download this map (HTML)** saves a self-contained standalone copy, and **Map another file** starts over.
  - **Privacy:** Your file is processed, then deleted immediately; we never keep a copy. A `.ged`/`.zip` is parsed in memory; a `.rmtree` (SQLite) is written to a private `0600` temp folder only while it's read and deleted in a `finally` on every path. The records read from it (so you can pick another starting person without re-uploading) and the map live only in that session's memory, cleared after **4 hours of inactivity**, when you click **Clear my data** or sign out, on a new upload, or when the server restarts. While a map builds, the geocoder works from a private temp folder that is deleted when the build ends (or is killed after 30 minutes). They're never shared with other visitors. Only public place-name → coordinate lookups are shared and cached.
  - **Living people are excluded by default** (see *Privacy: living people* below). You can still pick a living starting person (for example yourself) to trace their deceased ancestors; the living person's own birthplace is never plotted. The map shows a subtle note such as "🔒 3 living people excluded for privacy".
  - **Place Health · N**: a read-only audit of the places behind the map (see *Place Health* below).
  - **Privacy Policy** (`/privacy`) and **Terms of Service** (`/terms`) are linked in the panel and the timeline footer. They're rendered from the drafts in `docs/ops/` and still contain `[PLACEHOLDER]` fields for attorney review.
- **Connect FamilySearch → Map My Tree** (optional): one click maps the signed-in person's own tree, or type any person ID. The **sign-in UI is hidden automatically while `FAMILYSEARCH_CLIENT_ID` is not configured** (the landing page is upload-only), and **appears by itself once the variable is set** (no code change; just redeploy/restart).
- **Show sample map** returns to the demo family.
- Hidden in hosted mode: App Key Setup, and the developer browser fallback.

**How visitors are kept apart.** Each browser gets a random 256-bit `ancestry_session` cookie (`HttpOnly; SameSite=Lax`, plus `Secure` on https). The server keeps that visitor's OAuth state, access token, build progress, uploaded file and generated map **in memory**, keyed by the cookie. Visitors never share or overwrite each other's maps, so nobody sees someone else's living relatives. Idle sessions expire after `SESSION_TTL_HOURS` (default 4) and their temp files are deleted. **Sign out** also clears that visitor's map and upload. FamilySearch builds run in a throwaway temp directory (no person caches are kept on the server). The only shared file is `data/geocode_cache.json`, which holds public place names → coordinates and no personal records.

### Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `HOSTED_MODE` | `false` | `true` turns on per-visitor sessions and the hosted UI. |
| `PORT` | `8000` | Listen port (Render/Fly/Railway set this for you). |
| `HOST` | `0.0.0.0` hosted, `127.0.0.1` local | Bind address. |
| `PUBLIC_BASE_URL` | none | Your site's URL, e.g. `https://ancestry-map.onrender.com` (no trailing slash). Sets the OAuth redirect URI `<PUBLIC_BASE_URL>/api/auth/callback`, forces `Secure` cookies when it's https, and pins the allowed Host header. If unset, the redirect URI comes from `X-Forwarded-Proto` + `Host`. |
| `ALLOWED_HOSTS` | none | Extra comma-separated Host values (e.g. the `*.onrender.com` name when `PUBLIC_BASE_URL` is a custom domain). |
| `FAMILYSEARCH_CLIENT_ID` | none | Your App Key. Leave empty until it's approved; GEDCOM upload works without it. |
| `FAMILYSEARCH_ENV` | `beta` | `production` (real, current tree; needs FamilySearch's compatibility review), `beta` or `integration`. |
| `SESSION_TTL_HOURS` | `4` | Idle session lifetime. |
| `MAX_SESSIONS` | `2000` | Cap on concurrent sessions (least-recently-used are evicted). |
| `MAX_CONCURRENT_JOBS` | `2` | Builds/geocoding jobs running at once; others wait in line. |
| `ANCESTRY_MAP_MAX_PEOPLE` | `120` | Max people per map (whole generations are dropped to fit). |
| `MAX_UPLOAD_MB` | `10` | GEDCOM size limit. |
| `ANCESTRY_MAP_MAX_GEOCODE_QUERIES` | `150` | Live geocoding lookups per map (cached places don't count). |
| `NOMINATIM_URL`, `NOMINATIM_USER_AGENT` | OSM public server | Geocoder endpoint and the User-Agent that identifies your site. |
| `GEOCODE_PROVIDER` | `nominatim` | Primary geocoder: `nominatim`, `locationiq`, `mapbox`, `geoapify` or `open-meteo`. |
| `GEOCODE_FALLBACK_PROVIDER` | `open-meteo` | Used after the primary fails twice in a row; `none` disables it. |
| `LOCATIONIQ_API_KEY`, `MAPBOX_ACCESS_TOKEN`, `GEOAPIFY_API_KEY` | none | API key for the commercial provider you pick (set as secrets, never in git). |
| `GEOCODE_CONTACT_EMAIL` | none | Contact added to the default User-Agent when `NOMINATIM_USER_AGENT` isn't set. |
| `GEOCODE_FALLBACK_URL` | Open-Meteo geocoding API | Override the Open-Meteo endpoint. |
| `ANCESTRY_MAP_GEOCODE_FALLBACK` | on | Set to `0` to disable the fallback geocoder. |
| `GEOAPIFY_TILE_KEY` | none | Optional **browser-visible** Geoapify key for the interactive map tiles. When set, Leaflet loads `https://maps.geoapify.com/v1/tile/<style>/{z}/{x}/{y}.png` (and `@2x` on retina screens) with the required "Powered by Geoapify \| © OpenStreetMap contributors" attribution. Unset = the current OpenStreetMap tiles, unchanged. Use a separate key restricted to your domain in the Geoapify dashboard; `GEOAPIFY_API_KEY` (geocoding) is never sent to browsers. |
| `GEOAPIFY_TILE_STYLE` | `osm-bright-smooth` | Geoapify map style, e.g. `positron`, `dark-matter`, `osm-carto`. |
| `POSTER_CHECKOUT_PROVIDER` | auto | `stripe`, `paddle` or `none`. Auto picks Stripe/Paddle when their keys are set, else "Checkout coming soon". |
| `STRIPE_SECRET_KEY`, `STRIPE_PRICE_ID` | none | Stripe Checkout (one-time $19 price). The payment is verified server-side on return before anything unlocks. |
| `PADDLE_API_KEY`, `PADDLE_PRICE_ID`, `PADDLE_CLIENT_TOKEN`, `PADDLE_ENV` | none | Paddle configuration (stub: shows "coming soon" until the Paddle flow is wired). |
| `POSTER_PREVIEW_UNLOCK_CODE` | none | Enables `POST /api/poster/unlock` with this code (testing/press before checkout is live). Local mode always allows a test unlock. |
| `DEFAULT_SAMPLE_JSON_GZ_B64` | none | Optional: a gzip-compressed, base64-encoded map JSON that replaces the built-in "Example Family" as the default map every visitor sees (and what **Try sample map** / **Clear my data** return to). Unset, empty or unreadable = the built-in Example Family from `data/sample_ancestry.ged`. See "Swapping the default example map" below. |
| `EVENT_STATS_KEY` | none | Password for the funnel stats page `/stats` (HTTP Basic auth, any user name) and `GET /api/event-stats`. Unset = both return 404. |
| `META_PIXEL_ID` | none | Meta Pixel ID (digits only). When set, the Pixel base code is injected into `/` and funnel events fire as Pixel events with shared event IDs. Unset = no `connect.facebook.net` request at all. |
| `META_CAPI_ACCESS_TOKEN` | none | Meta Conversions API token. Server-side forwarding runs only when **both** this and `META_PIXEL_ID` are set. Optional: `META_TEST_EVENT_CODE`, `META_GRAPH_VERSION` (default `v21.0`). |
| `GOATCOUNTER_CODE` / `PLAUSIBLE_DOMAIN` | none | Optional cookie-free page analytics (GoatCounter site code, or the Plausible site domain). Off by default. |
| `POSTER_TOKEN_SECRET` | random per start | HMAC key for short-lived poster download tokens. |
| `POSTER_PNG_DPI`, `POSTER_PNG_MAX_PIXELS` | `300`, `40000000` | PNG export resolution and the pixel cap that keeps rendering under Render's 512 MB (18×24 → 300 DPI, 24×36 → 210 DPI). |

In hosted mode, `POST /api/auth/config` returns **403**, and the browser fallback is disabled. `GET /api/health` → `{"ok": true, "mode": "hosted"}` is for load-balancer health checks.

### Render (easiest)

1. Put this folder in a GitHub repository (`.gitignore` already leaves out personal data):
   ```bash
   git init && git add . && git commit -m "Globe Roots"
   git remote add origin https://github.com/<you>/ancestry-map.git && git push -u origin main
   ```
2. On <https://dashboard.render.com>: **New + → Blueprint**, then pick the repo. Render reads `render.yaml` (Docker, health check `/api/health`, `HOSTED_MODE=true`).
3. When asked for env values, enter `PUBLIC_BASE_URL` = the URL Render shows (e.g. `https://ancestry-map.onrender.com`). Leave `FAMILYSEARCH_CLIENT_ID` empty for now, and optionally set `NOMINATIM_USER_AGENT` (default `GlobeRoots/1.0 (+https://ancestry-map.onrender.com; [CONTACT_EMAIL])`).
4. Deploy. Open the URL: the sample map loads, and **GEDCOM upload works immediately**.
5. Later, when FamilySearch approves your App Key: register `https://<your-domain>/api/auth/callback` as the key's redirect URI (through FamilySearch Developer Support), set `FAMILYSEARCH_CLIENT_ID` (and `FAMILYSEARCH_ENV=production`) in Render → Environment, and save. Render redeploys, and **Connect FamilySearch** appears.

**Live deployment:** <https://ancestry-map.onrender.com> (Render web service `ancestry-map`, Docker, free plan; health check `/api/health`).

#### Auto-deploy on push (important)

`render.yaml`/the service say `autoDeploy: yes` (on commit), but Render only receives push events through the **Render GitHub App webhook**. A service created from a public repo URL (as the API/MCP does) can be left without that connection, in which case **pushes to `main` silently do nothing**. Check <https://github.com/prestallen-glitch/ancestry-map/settings/hooks>: a Render webhook should be listed.

- **Fix A (cleanest):** Render Dashboard → *Account Settings* → *GitHub* → connect/install the Render GitHub App with access to this repo; then open the service → *Settings* → *Build & Deploy* → *Repository* and re-select the repo. A webhook appears, and every push deploys.
- **Fix B (no GitHub App needed):** copy the service's **Deploy Hook** URL (Render service → *Settings* → *Deploy Hook*), then store it as a repo secret, never in git:
  ```bash
  gh secret set RENDER_DEPLOY_HOOK_URL -R prestallen-glitch/ancestry-map   # paste the URL when prompted
  ```
  and add the workflow in `docs/render-deploy-workflow.yml` as `.github/workflows/render-deploy.yml` (pushing a workflow file needs a token with the `workflow` scope: `gh auth refresh -s workflow`). It does nothing until the secret exists.
- Until one of those is done, deploy manually: Render dashboard → *Manual Deploy → Deploy latest commit*.

Keep **one instance**: sessions live in memory. A restart or redeploy signs visitors out and clears their maps (by design, nothing personal is persisted). The free plan sleeps when idle, which has the same effect.

### Docker (any VPS or container host)

```bash
docker build -t ancestry-map .
docker run -d --name ancestry-map -p 8000:8000 \
  -e PUBLIC_BASE_URL=https://ancestry.example.com \
  -e FAMILYSEARCH_CLIENT_ID=your-app-key -e FAMILYSEARCH_ENV=production \
  ancestry-map
```
Put it behind an HTTPS reverse proxy (Caddy, nginx, Traefik) that forwards `Host` and `X-Forwarded-Proto`. The image is `python:3.12-slim`, runs as a non-root user, has no pip dependencies and includes a `HEALTHCHECK`. `.dockerignore` keeps personal files out (your FamilySearch extract, person caches, `config.json`, the built map/standalone HTML, `release/`, `build-notes/`, logs).

### Fly.io

```bash
fly launch --copy-config --no-deploy          # uses fly.toml; pick a unique app name
fly secrets set PUBLIC_BASE_URL=https://<app>.fly.dev FAMILYSEARCH_CLIENT_ID=your-app-key
fly deploy
```
`fly.toml` keeps one machine running (`auto_stop_machines = "off"`), because stopping it would clear the in-memory sessions.

**Railway / others:** deploy the Dockerfile, set `HOSTED_MODE=true`, `PUBLIC_BASE_URL` and (optionally) `FAMILYSEARCH_CLIENT_ID`, and use `/api/health` as the health check.

### Notes before going public

- **FamilySearch Production access** goes through FamilySearch's compatibility review, and FamilySearch says only legal, registered businesses or non-profits are eligible. Beta keys work right away, but Beta is an old data snapshot. FamilySearch also requires secure cookies for hosted token handling, which this app does.
- **Geocoding:** the public OSM Nominatim server allows at most 1 request/second, forbids heavy use, and **blocks some cloud hosts' IPs (Render's get HTTP 629)**, so the app automatically falls back to the free Open-Meteo geocoder (see *Geocoding notes*). All processes share one throttle, cached places are reused, and each map is capped at `ANCESTRY_MAP_MAX_GEOCODE_QUERIES`. For heavier traffic, point `NOMINATIM_URL` at your own or a commercial Nominatim-compatible service.
- **Free-plan sleep:** Render's free web service sleeps when idle (first request after a nap takes ~30–60 s) and, like any restart or redeploy, clears in-memory sessions and maps.
- **Before charging money:** Open-Meteo's free API is non-commercial only, and the public Nominatim server is for light use. Switch with env vars only (no code change), for example `GEOCODE_PROVIDER=locationiq` + `LOCATIONIQ_API_KEY`, and `GEOCODE_FALLBACK_PROVIDER=none` (or another paid provider). Mapbox results are requested with `permanent=true` because the app caches them.
- **User-Agent:** Nominatim requires an application-identifying User-Agent (stock library agents are refused) and asks for contact details. The default is `GlobeRoots/1.0 (+https://ancestry-map.onrender.com; [CONTACT_EMAIL])`; `NOMINATIM_USER_AGENT` overrides it and `GEOCODE_CONTACT_EMAIL` swaps only the contact. Make sure the contact mailbox actually receives mail. (The live Render service currently still sets its own `NOMINATIM_USER_AGENT`, which wins over the default.)
- Run all three test suites before deploying changes: `python3 scripts/test_oauth_and_gedcomx.py`, `python3 scripts/test_hosted_mode.py` and `python3 scripts/test_privacy_and_place_health.py` (counts in *Tests*).

## Building from the command line

```bash
python3 scripts/build_ancestry_map.py --ids KWZX-DPL                       # auto source
python3 scripts/build_ancestry_map.py --ids KWZX-DPL --source oauth --generations 6
python3 scripts/build_ancestry_map.py --ids KWZX-DPL,KWZX-DP5,KWZW-543,KWZW-547 --generations 4 --standalone
```

| Flag | Meaning |
| --- | --- |
| `--ids` | One or more comma-separated FamilySearch person IDs (`XXXX-XXX`). |
| `--generations N` | Total generations **including the starting person(s)**: Gen 0 … Gen N-1 (default 6 = Gen 0..5, i.e. five ancestor generations; max 10; >8 is stitched from several API calls). |
| `--source auto\|oauth\|browser` | `oauth` = your connected account (token from the running app's saved session). `browser` = developer fallback that reads through a locally signed-in Chromium with remote debugging. `auto` = oauth if signed in, otherwise browser if one is available. |
| `--refresh` | Ignore cached person records and re-fetch. |
| `--output PATH` | Map JSON (default `web/data/ancestry_map_data.json`). |
| `--standalone` | Also rewrite `ancestry_map_standalone.html` (works from `file://`). |
| `--scheme auto\|starting\|grandparents` | Generation labels (`auto` uses Grandparents… labels only for the exact four-grandparent ID set). |
| `--no-root-birthplace` | Don't plot a living starting person's birthplace (the "You (birthplace)" star is on by default). Also on `parse_gedcom.py`. |

**Generation labels.** `starting`: Starting person, Parents, Grandparents, Great-grandparents, 2x Great-grandparents… `grandparents`: Grandparents, Great-Grandparents, 2x…, 3x Great-Grandparents.

## API (scripts/serve_map.py)

| Endpoint | Purpose |
| --- | --- |
| `GET /api/status` | Build state `idle/running/done/error`, progress lines, loaded dataset. |
| `POST /api/build` | `{"ids": ["KWZX-DPL"], "generations": 4, "refresh": false, "source": "auto", "includeRootBirthplace": true}` → 202. Returns 401 `authRequired` if signed out with no browser fallback, 409 if busy. |
| `GET /api/auth/status` | `{configured, env, authenticated, user: {displayName, personId}, browserFallbackAvailable, redirectUri}` |
| `POST /api/auth/config` | `{"client_id": "...", "env": "beta"\|"production"}` → `config.json` (0600). |
| `GET /api/auth/login` | Starts OAuth (PKCE S256 + state) and redirects to FamilySearch. |
| `GET /api/auth/callback` | Validates state, exchanges code + verifier, reads `/platform/users/current`, stores the session. |
| `POST /api/auth/logout` | Clears the session (memory + `session.json`); `{"forgetData": true}` also deletes that user's cache. |
| `GET /api/health` | `{"ok": true, "mode": "local"\|"hosted"}` |
| `GET /api/map-data` | The current visitor's map JSON (local: `web/data/ancestry_map_data.json`). |
| `GET /api/map-standalone` | The current map as one self-contained HTML download. |
| `POST /api/upload-gedcom` | Raw `.ged`, `.rmtree` or `.zip` body (`Content-Type: application/octet-stream` or `application/zip` + `X-Filename`; the format is detected from the bytes, optional `?generations=6&rootBirthplace=1`; the default is 6) or JSON `{filename, content, maxGenerations, includeRootBirthplace}`. Max 10 MB; returns candidate starting people and geocodes in the background. |
| `GET /api/gedcom`, `POST /api/gedcom/root` | The uploaded file's candidates (+ `rootBirthplace`); re-map from `{"rootId": "@I12@", "generations": 6, "includeRootBirthplace": true}` (omit `generations` to keep the visitor's last choice; 6 if none). |
| `POST /api/sample` | Hosted mode: show the sample map again. |
| `GET /api/config` | Public client config: `{brand, hostedMode, tileConfig, poster}`. `GET /api/auth/status` also includes `tileConfig`. |
| `GET /api/poster/status` | `$19` price, sizes (with PNG DPI/pixels), themes, `checkout {provider: unconfigured\|stripe\|paddle, live}`, `entitled`, `unlock {code, local}`, `defaultTitle`. |
| `POST /api/poster/preview` | `{size: "18x24"\|"24x36", theme: "heirloom"\|"midnight"\|"ivory"\|"botanical-sage", title, subtitle}` → free watermarked SVG of the current session's map. |
| `POST /api/poster/checkout` | Starts Stripe Checkout (`{url}`) or returns `{status: "coming_soon"}` when checkout isn't configured. |
| `POST /api/poster/unlock` | `{code}`: test unlock with `POSTER_PREVIEW_UNLOCK_CODE` (any/no code in local mode); rate-limited. Returns a 15-minute signed download token. |
| `POST /api/poster/export` | `{format: svg\|png\|pdf, size, theme, title, subtitle}` → the unwatermarked file as an attachment, or **402 Payment Required** without an entitlement for this session + map. |
| `GET /api/poster/checkout/return` | Provider redirect target: verifies the payment server-side, then redirects to `/?poster=unlocked`. |
| `POST /api/session/clear` | Hosted mode: "Clear my data" (deletes this visitor's upload, map and sign-in). |
| `GET /privacy`, `GET /terms` | Privacy Policy / Terms of Service rendered from `docs/ops/*.md` (internal `[ENG]` notes stripped). |

Flags: `--port 8000`, `--host 127.0.0.1`, `--open`, `--no-session-file`.

## Launch funnel, analytics and ad measurement (ops)

- **Landing flow** (`web/landing.js`, `web/landing-land.js`): first visit to `/` shows an animated globe with glowing arcs (generic historic ports and US cities, never real family data; static frame with `prefers-reduced-motion`), the headline "Every family should know where they came from.", one optional **Yes** / skip question, then the Example Family map plays and a **Now see yours** button opens the upload. `?skip=1`, a returning tab, a poster/auth redirect, or a visitor's own uploaded map go straight to the map. `scripts/build_landing_globe.py` regenerates the land outline from the bundled Natural Earth file.
- **Mobile hand-off**: phones get "Email me a link to finish on my computer" (a `mailto:` link the visitor sends from their own mail app, with `utm_source=mobile_handoff`), **Copy link**, and **Share…** where the browser supports it. Nothing is sent by our server. Server-sent email would need a provider (simplest free option: Resend or Brevo free tier) and is not set up.
- **Events** (`scripts/lc_events.py`, `POST /api/event`): `landing_view`, `yes_tap`, `sample_played`, `upload_started`, `upload_completed`, `poster_preview`, `poster_19_click`, `purchase`, `handoff_email_click`. Each carries only the event name, a random per-tab session id (sessionStorage), an event id, the page path, the referrer **host**, UTM tags + `fbclid` (first touch per tab), a server-derived device bucket (mobile/tablet/desktop), and for uploads a coarse ancestor-count bucket. Unknown events or fields are rejected; the endpoint sets no cookie and is rate limited with a salted in-memory hash. No IP addresses are logged anywhere by our server (access-log lines no longer include the client address).
- **Where the numbers live**: each event is one `{"type":"lc_event",...}` JSON line on stdout (search the Render logs for `lc_event`), plus in-memory daily totals at `/stats` (password = `EVENT_STATS_KEY`) that reset on every deploy/restart because the service has no persistent disk. For durable history without paying: export the Render log lines, or add Render's free Postgres (note: Render's free Postgres instances expire after 30 days) or a free external store later.
- **Meta Pixel / Conversions API**: inactive until `META_PIXEL_ID` (Pixel) and `META_CAPI_ACCESS_TOKEN` (CAPI) are set. CAPI sends event name, event id (dedupes with the Pixel), time, `action_source=website`, the page URL with only UTM params kept, and the visitor's IP + user-agent (required by Meta; forwarded in flight, never stored). No email/phone/name, hashed or not.
- **Checkout**: the $19 button shows "Checkout opens soon" (and still logs `poster_19_click`) until `STRIPE_SECRET_KEY` + `STRIPE_PRICE_ID` (or Paddle, once its flow is finished) are set; `purchase` fires after the server-verified return.
- **Sign-ups**: any future free analytics or email-provider sign-up (GoatCounter, Plausible trial, Resend/Brevo) must use Atlas's address `qpbr5arz@mail.grokbot.com`, with the owner's approval. Nothing has been signed up for.

## Tests

```bash
python3 scripts/test_oauth_and_gedcomx.py         # OAuth/PKCE, GEDCOM X parsing, living root exclusion, local builds (63 checks)
python3 scripts/test_hosted_mode.py               # multi-visitor isolation, GEDCOM upload, /privacy + /terms, living filter, Place Health, .rmtree upload (163 checks)
python3 scripts/test_privacy_and_place_health.py  # living heuristic, Place Health rules, geocoder providers + fallback, partial maps, .rmtree parser, legal Markdown (108 checks)
python3 scripts/test_poster_and_brand.py          # Globe Roots brand, poster SVG/PNG/PDF, 402 gating + unlock, Stripe mock, Geoapify tiles (189 checks)
python3 scripts/test_launch_funnel.py             # landing flow, anonymous events + /stats, Meta Pixel/CAPI gating (mocked), UTM capture, hand-off, no $39, privacy text
python3 scripts/test_brand_config.py              # brand name comes only from scripts/brand.py (placeholders, JS mirror, no hardcoded name)
```
Starts a mock FamilySearch identity + Platform API server and a real `serve_map.py` (temporary data dir; your caches and loaded map aren't touched). It checks PKCE S256 (RFC 7636 test vector), state/CSRF handling, the login → callback → status flow, GEDCOM X ancestry parsing (birth/death/burial, Ahnentafel + relationship parent links, 10-generation stitching), `POST /api/build` map output, per-user cache isolation, token expiry, logout cleanup and that tokens never leak to logs or files.

## Sharing / packaging

```bash
python3 scripts/package_release.py     # → release/ancestry-map-YYYYMMDD.zip
```
This leaves out everything in `.gitignore`: `config.json`, sessions, per-user caches, your extracted family data, the built map/standalone file, logs and `build-notes/`.

## Developer fallback: local browser mode

On a machine where a Chromium is already signed in to FamilySearch with remote debugging on (like the original build box), `--source browser` (or `auto` when nobody is connected) reads person pages through that browser via the Chrome DevTools Protocol (`scripts/familysearch_live.py`, `scripts/cdp_client.py`). It never reads cookies or passwords, and it uses the shared cache `data/person_cache.json`. Note that it calls FamilySearch website endpoints that aren't part of the documented Platform API, which FamilySearch doesn't support for distributed apps. Keep it for personal use; the OAuth path is the one to share.

## More: map features, GEDCOM import, geocoding

This project is designed to run locally. Your genealogy data never leaves the machine unless you choose to geocode uncached place names with OpenStreetMap Nominatim.

## Example data

`serve_map.py` builds the example map on first start if no map exists yet. To rebuild it by hand:

```bash
python3 scripts/parse_gedcom.py
python3 scripts/geocode_places.py --no-network
python3 scripts/serve_map.py --open
```

`--no-network` builds the map from pre-seeded coordinates in `data/sample_geocode_cache.json` so the example family can be previewed without contacting Nominatim.

The example dataset is a **fictional** four-generation family that migrates from Europe to the U.S. East Coast, then the Midwest, then Utah. A gold banner on the map reminds you it is sample data.

## Use a FamilySearch JSON extract

If ancestors were saved to `data/familysearch_extracted.json` (generation 0 = grandparents):

```bash
python3 scripts/import_familysearch_json.py
python3 scripts/geocode_places.py
```

This writes `data/parsed_tree.json` with `isExampleSource: false` and a `grandparents` generation scheme, then geocodes places into `web/data/ancestry_map_data.json`.

## Use your FamilySearch tree

1. Export a GEDCOM (start with 4 ancestor generations and 0 descendants for a fast first map). See [Getting a GEDCOM file](#getting-a-gedcom-file) for FamilySearch (via RootsMagic 12 Essentials), Ancestry and MyHeritage.
2. Copy the `.ged` file into `data/`, for example `data/my_family.ged`.
3. Parse and geocode:

```bash
python3 scripts/parse_gedcom.py --input data/my_family.ged --root-id @I1@ --max-generations 8
python3 scripts/geocode_places.py
```

If you omit `--input`, the parser uses the first non-sample `.ged` file in `data/`, or falls back to `data/sample_ancestry.ged`.

`--root-id` can be a GEDCOM individual xref (`@I1@`, `I1`) or a FamilySearch person id stored as `_FSFTID`. If omitted, the parser picks a likely starting person (usually someone in the youngest generation).

`--max-generations` limits how far backward from that person to walk (0 = starting person only, 2 = through grandparents, 8 = through 6th great-grandparents).

4. Re-serve the `web/` folder and refresh the browser. The example-data banner disappears when the source file is not `sample_ancestry.ged`.

### RootsMagic .rmtree import

`scripts/parse_rmtree.py` reads a RootsMagic 8–12 database directly with Python's built-in `sqlite3`. It produces the same tree as `parse_gedcom.py`, so the living filter, ★ birthplace, Place Health and posters all work the same.

```bash
python3 scripts/parse_rmtree.py --input "My Family.rmtree" --max-generations 5 --output data/parsed_tree.json
python3 scripts/geocode_places.py
```

- **Safety**:
  - Checks the SQLite header (`SQLite format 3\0`) and enforces a size cap.
  - Opens the file read-only (`?mode=ro&immutable=1`, `PRAGMA query_only`, `trusted_schema=OFF`) and reads only plain tables.
  - Registers RootsMagic's `RMNOCASE` collation.
  - Damaged, non-SQLite or non-RootsMagic files get a friendly error.
  - In hosted mode, the upload is kept as a private `0600` file in the visitor's temp folder. It's deleted after 4 h idle, on Clear my data or sign-out, or at restart.
- **Tables read**:
  - `PersonTable`: sex, and the **Living** box. A ticked box is trusted; unticked falls back to the date rules.
  - `NameTable`: the primary name.
  - `EventTable` + `FactTypeTable` + `PlaceTable`: birth, death and burial/cremation, matched by GEDCOM tag. Any death, burial or cremation fact counts as death evidence.
  - `FamilyTable` + `ChildTable`: parents. Birth relationships win over adopted or step ones.
  - `FamilySearchTable`: FamilySearch IDs, used for "Fix on FamilySearch ↗" links.
- **Dates**: RootsMagic's encoded dates become GEDCOM-style text and a year. Examples:
  - `D.+18450312..+00000000..` → `12 MAR 1845`
  - `.A` → `ABT`
  - `DB` → `BEF`
  - `DA` → `AFT`
  - `DR…` → `BET … AND …` (year = midpoint)
  - `T…` = free text
- **Coordinates**: `PlaceTable` Latitude/Longitude (degrees × 10⁷) seed the geocoder when present.
- **People and starting person**:
  - People get RootsMagic-style ids `@I<PersonID>@`. `--root-id` also accepts a FamilySearch ID.
  - The default starting person is RootsMagic's root person if one is set. Otherwise it's person #1, which in a FamilySearch download is the "Me" you downloaded from.

### Geocoding notes

`scripts/geocode_places.py` looks up unique place names with the [OpenStreetMap Nominatim](https://operations.osmfoundation.org/policies/nominatim/) search API (English names via `accept-language=en`), at no more than one request per second, and caches results in `data/geocode_cache.json`. Already-cached places are not re-queried.

- **Free fallback:** after two consecutive errors from the primary geocoder (for example the HTTP 629 block on Render) it switches to the free [Open-Meteo geocoding API](https://open-meteo.com/en/docs/geocoding-api). Override with `GEOCODE_FALLBACK_URL`, or disable with `ANCESTRY_MAP_GEOCODE_FALLBACK=0` / `GEOCODE_FALLBACK_PROVIDER=none`.
- **Swappable providers:** geocoding goes through a small adapter interface (`GeocodeProvider` with `NominatimProvider`, `OpenMeteoProvider`, `LocationIQProvider`, `MapboxProvider`, `GeoapifyProvider`), chosen with `GEOCODE_PROVIDER` / `GEOCODE_FALLBACK_PROVIDER`. A provider with a missing API key is reported in the logs and skipped, so maps keep working. Errors never echo API keys.
- **Shared cache:** the cache file is merged atomically under file locks, so concurrent builds share and never clobber each other's results.
- **Partial results finish cleanly:** if some places can't be located (or the per-map query cap is reached) the build still succeeds (exit code 0). The unlocated places are recorded in `meta.ungeocodedPlaces`, and the UI says, e.g., "Map ready; 3 places couldn't be located".

- Use `--no-network` to build only from the cache (and `data/sample_geocode_cache.json`).
- Place names that fail an exact lookup are retried with leading sub-localities dropped (cemetery, township, and so on).
- Please keep the default User-Agent if you query Nominatim, and do not bulk-geocode huge files in a tight loop.

### Uploaded trees: generations, instant rebuild, mobile

- **Depth, in plain English.** Gen 0 is you, Gen 1 parents, Gen 2 grandparents, Gen 3 great-grandparents, Gen 4 2nd great-, Gen 5 **3rd great-grandparents**. The UI counts *ancestor generations above you* and the API's `generations` parameter counts levels *including you*, so it is one more: the default `generations=6` is shown as **"5 ancestor gens (to 3rd great-grandparents)"**. Dropdown (identical for uploads and FamilySearch builds): `2 ancestor gens (to grandparents)` · `3 … (to great-grandparents)` · `4 … (to 2nd great-grandparents)` · **`5 ancestor gens (to 3rd great-grandparents)` (default)** · `6 … (to 4th great-grandparents)` · `7 … (to 5th great-grandparents)` (API values 3–8). The 120-person cap still applies and drops whole generations; the pill says when it did. The RootsMagic/FamilySearch download guide still recommends a 4-generation download because it is fastest. Living relatives are excluded, so a shallow view of a young person can hold only ~10 plottable ancestors; 5 ancestor gens holds many more.
- A pill on the map reads e.g. "58 ancestors · 5 ancestor gens (to 3rd great-grandparents) · 77 places · 4 living excluded".
- There is no Update Map button: changing **Generations**, picking another starting person, or toggling **Show my birthplace** rebuilds the map straight away, with a spinner in the panel, a toast on the map, and the controls locked until it finishes.
- The control panel starts collapsed (a floating "☰ Controls" pill, or "Upload your tree" on a first hosted visit) and collapses again after every load so it never covers the map; the map refits its bounds.
- The file picker has no extension filter on Android Chrome, which greys out `.rmtree` / unknown extensions; the type is validated on the server from the file's bytes.

## Speed

- **First map in seconds.** Geocoding runs at Nominatim's 1 request/second policy limit (a cold 94-place tree takes ~2 minutes), so hosted uploads publish a *partial* map every ~6 seconds (nearest generations first) and the page shows it immediately, with "still locating places n/N" until it finishes. Results are cached, so re-rooting or changing generations afterwards takes ~0.3 s.
- The app shell (`/`, `app.js`, `styles.css`, `tiles.js`) is served gzip-compressed with an `ETag` and `Cache-Control: no-cache`, so repeat visits cost a 304 and a deploy is never served stale; map JSON is gzipped but never cached. The Google Fonts stylesheet loads without blocking first paint.
- On Render's free plan the service sleeps after ~15 minutes without traffic and the first request after that waits for it to wake (platform behaviour, not app code). A paid instance or an uptime ping keeps it warm.

## Getting a GEDCOM file

These are the steps the app's guide shows. They were checked against each official help page in December 2026.

**FamilySearch, via RootsMagic 12 Essentials (free)**. Source: [rootsmagic.com/familysearch/download-tree](https://www.rootsmagic.com/familysearch/download-tree).
1. Download RootsMagic Essentials (Windows or Mac) and open it.
2. Click **File** (or **Home**) → **Create a New RootsMagic file** → **Download from an Online Tree** → **FamilySearch**.
3. Name the file, click **Create File**, and sign in to FamilySearch in the browser window that opens.
4. Choose **Me** or **The FamilySearch person with this ID**. We strongly recommend starting with **4 generations of ancestors** and **0 descendants** for a fast first map (downloads in about a minute). Then click **Import**.
5. Once the download finishes, drop the **`.rmtree`** file RootsMagic saved straight into Globe Roots (no export step). Or click **File** → **Export Data** → **GEDCOM File** and upload the `.ged` instead.

Note: RootsMagic also downloads every ancestor's siblings, so 6+ generations can pull 700–1,000+ people and take 10+ minutes. Globe Roots automatically filters down to your direct ancestors once you upload.

**Ancestry**. Source: [Ancestry Support: Uploading and Downloading Trees](https://help.ancestry.com/hc/en-us/articles/53933352542867-Uploading-and-Downloading-Trees). Only the tree's owner can export.
1. Click the **Trees** tab and select your tree.
2. In the left toolbar, click **More** (three dots) → **Tree Settings**.
3. Under **Manage your tree**, click **Export tree**, then **Export** ("Generating a GEDCOM file").
4. Click **Download Your GEDCOM File**. It downloads as a **`.zip`**, which Globe Roots accepts as is.

**MyHeritage**. Source: [MyHeritage Help article 12851866](https://www.myheritage.com/help/en/articles/12851866-how-do-i-download-export-a-gedcom-file-of-my-family-tree-from-my-family-site).
1. Log in to your family site on MyHeritage.com in a web browser.
2. Hover over **Family tree** → **Manage Trees**.
3. Click **Export to GEDCOM** next to the tree, choose whether to include photos, then click **Begin the export**.
4. Download the `.ged` from the link in the email MyHeritage sends.

### Privacy: living people

Living people are left out of every map, marker, line, Place Health list and standalone HTML download by default (in hosted mode, local mode and command-line builds; `--include-living` turns this off for private local use). The rules are conservative, so anyone with death evidence stays on the map:

1. An explicit flag wins: FamilySearch's `living` field, or a GEDCOM `_LIVING` tag.
2. Any `DEAT`, `BURI` or `CREM` tag (even an empty `1 DEAT Y`), or a death or burial year, means deceased.
3. A privatized name ("Living", "Private") with no death means living.
4. A known birth year within the last 110 years means living (FamilySearch's convention); older means deceased.
5. With no birth year, it's estimated from parents, children and spouses (±25 years per generation). An estimate within 110 years means living.
6. With nothing at all to go on, the starting person counts as living and everyone else is kept.

**Your own birthplace ("You (birthplace)")**. When there is exactly one starting person, they're living, and they have a birth place, the map keeps them only as an anonymous anchor. It's drawn as a gold **★** labelled **You (birthplace)**. The anchor is named "You" and keeps only the birth place and year: no name, full date, FamilySearch ID, death, spouse or children. It's on by default in private session maps (hosted uploads), local builds and the CLI. To turn it off, use the **Show my birthplace** checkbox, `includeRootBirthplace: false` / `?rootBirthplace=0`, or `--no-root-birthplace`. The sample map never has an anchor. Every *other* living person is still removed. If a parent is living, the anchor's line skips them and goes straight to that parent's nearest deceased ancestors (`bridged: true` edges), so the living parent's place is never revealed. The anchor isn't counted as an ancestor (map stats, Place Health, poster count), and the poster draws it as a star with a legend entry. Anchored maps report `meta.rootAnchor: true`, and `livingExcludedCount` then counts only the other living people.

The map JSON reports `meta.livingExcludedCount` and `meta.rootIsLiving`. The picker still lists living people (marked "living, not plotted") so you can start from yourself and see your deceased ancestors. GEDCOM `_FSFTID` (FamilySearch ID) tags are preserved.

### Printable posters ($19)

**Create Printable Poster ($19)** (shown whenever a map is loaded, including the sample) opens Poster Studio: a live, watermarked preview on the left and controls on the right (family title, subtitle, 18×24 / 24×36 in portrait, and four themes: **Heirloom Parchment**, **Midnight Navy**, **Gallery Ivory**, **Botanical Sage**).

- **Renderer** (`scripts/poster_renderer.py`) draws the poster as SVG straight from the session's map JSON, which already has living people removed. It filters them again defensively and never writes tree data to disk: export conversions run in a private temporary folder that is deleted at once.
  - Auto-framed Mercator view with smart padding, a graticule, and land, lakes, borders and state lines from **Natural Earth (public domain)** in `data/natural_earth_land.geojson` (see `data/NATURAL_EARTH_LICENSE.txt`). Coastlines get engraved water lines. **No third-party raster tiles**, so there's no print-rights question.
  - Migration arcs colored by generation (delicate quadratic curves: lift ≈ 7.5% of the chord, capped at 15 pt, so transatlantic hops stay low; fine lines with a soft halo and tiny direction chevrons, always beneath the pins), birth (●) pins (plus burial (◆) pins only if a map contains them), and up to 20 or 28 collision-free place callouts (busiest hubs first, steered clear of arc lines). Framing adapts to the tree: a minimum ~6° window for single-state trees, ~10–14% padding for regional/continental trees, ~8–12% for transatlantic/worldwide ones.
  - Header: compass-rose emblem, family title (default "The *Surname* Family" or "Our Family Lineage"), subtitle and date span. Below the map: a register of places when there's room, a summary line, a generation legend and a small Globe Roots maker mark.
- **Exports** via `rsvg-convert`:
  - **SVG** with text converted to outlines, so it's font-independent at any size.
  - **PNG**: 18×24 at 300 DPI (5400×7200) and 24×36 at 210 DPI (5040×7560). PNG size is capped at 40 MP to fit Render's 512 MB.
  - **Print-ready vector PDF** with the fonts embedded.
  - Measured on the box: 18×24 PNG at 300 DPI in 2.6 s with a 205 MB peak; 24×36 at 300 DPI would peak at 358 MB, hence the cap (at 210 DPI: 2.7 s, 203 MB); PDF 0.4 s / 45 MB; SVG 0.3 s / 45 MB.
  - Only one conversion runs at a time.
  - Fonts: Cormorant Garamond + Outfit (OFL), bundled in `assets/fonts/`.
- **Entitlements** (`scripts/poster_entitlement.py`): `PosterEntitlementStore` keeps in-memory unlocks keyed to the visitor's `ancestry_session` **and** a fingerprint of the map. They expire with the session, and a different map needs its own unlock. HMAC-signed 15-minute download tokens are bound to the same session and map.
  - `CheckoutProvider` implementations:
    - `UnconfiguredCheckoutProvider`: "Checkout is opening soon".
    - `StripeCheckoutProvider`: a Checkout Session with `mode=payment`; on return the server checks `payment_status=paid` and the session reference before unlocking.
    - `PaddleCheckoutProvider`: config stub only.
- CLI: `python3 scripts/poster_renderer.py data/example_map.json poster.pdf --size 24x36 --theme midnight` (`--watermark`, `--dpi`, `--raw-svg`).

### Place Health (read-only)

Each map includes a `placeHealth` block (`counts: {total, missing, unstandardized, ambiguous}` and `issues: [{personId, fsId, name, lifespan, eventType, rawPlace, category, hint, editUrl, ...}]`). It audits every mapped, deceased ancestor's birth, death and burial places:

- **Missing:** no birthplace, or no death or burial place.
- **Unstandardized:** one level only ("Provo"), no country after a US state, abbreviations (`UT`, `USA`, `Co.`, `Twp`), uncertain wording ("of …", "near …", "prob.", "?"), or a FamilySearch place without a standardized value (`place.normalized`).
- **Unlocated:** the geocoder couldn't find it, or only matched a much broader area.

The **Place Health · N** pill opens a drawer with All / Unstandardized / Missing / Unlocated tabs. Clicking an ancestor flies to their pin. People with a FamilySearch ID (from sign-in or GEDCOM `_FSFTID`) get **Fix on FamilySearch ↗** (`https://www.familysearch.org/tree/person/details/<ID>`); others get a hint to fix the place in their genealogy software. Nothing is ever written anywhere. This is Phase 1 of `docs/familysearch-giveback-spec.md`.

## What the map shows

- **Birthplace pins only** — one ringed dot per mapped ancestor, coloured by generation. Death and burial places stay in each person record (Place Health and living-person detection use them) but are never plotted.
- **One curved line per parent link** — a subtle, semi-transparent solid arc from a child's birthplace to each parent's birthplace (a parent with no birthplace, or a living parent who is kept private, is skipped: the line runs to the nearest ancestor above who has one). The arcs are quadratic Béziers sampled in Web Mercator space (22 segments, lift ≈ 8.5% of the length, always bowing north), coloured by generation. A single **Show lines** switch (on by default) hides or shows them.
- A generation legend and a **Fit visible ancestors** button.
- **★ You (birthplace)**: the starting person's birthplace, when it's enabled (see Privacy). It is always visible.

### Family-line metadata (no UI)

Every person, marker and line is still tagged with `side` (`paternal` / `maternal` / `both` for pedigree collapse / `root`), a primary `branchId` and all their `branchIds` (the map JSON has a `branches` summary; posters use it for colours). The interactive Filter lines UI was removed to keep the template minimal; the full version (dual-handle timeline, All/Paternal/Maternal filter) is preserved at git tag `archive/pre-simplify-v1`.

### Timeline

The timeline is **one slider that runs backward in time**: the **latest year is on the left** (today: only your ★ birthplace) and the **earliest birth year is on the right** (every ancestor). It **starts at the right end**, so the full ancestry is visible as soon as the map loads.

- The readout shows the span as `2026 → 1865` (latest → the year you have reached); the hint under it says "Full timeline", "Just you" or "Drag or press Play".
- At cutoff year `T` a birthplace shows when its year is **≥ T** (the ★ always shows); a curved line shows once **both** ends are visible. Undated places show only at the full timeline.
- **Play** from the right end first rewinds to the left, then sweeps rightward, unfolding ancestors generation by generation (or continues from where the slider is); **Reset** returns to the full timeline. A speed control (0.5×–4×) sits next to them.
- Keyboard: Space plays or pauses; Right/Left arrows move the slider (right = further back in time; Shift+arrow: 10 years). The slider is a native range input, so it works with touch and screen readers.

### Frozen read-only share links (`/view/<token>`)

A "frozen view" is one complete, standalone, read-only map page (no upload, controls, poster or place-health UI; `noindex`) stored in a host environment variable and served at an unguessable URL. Build one with `render_standalone(map_data, read_only=True)` (`scripts/build_ancestry_map.py`), then `gzip` + `base64` the HTML.

| Variable | Meaning |
| --- | --- |
| `FROZEN_VIEW_<SLOT>_TOKEN` | URL token, e.g. `python3 -c "import secrets;print(secrets.token_urlsafe(16))"`. `<SLOT>` is any letters/digits/underscore label. |
| `FROZEN_VIEW_<SLOT>_HTML_GZ_B64` | The gzip+base64 HTML. If your host caps value size, split it into `..._HTML_GZ_B64_1`, `_2`, ... (concatenated in numeric order). |

`GET`/`HEAD /view/<token>` returns the page (`Content-Type: text/html; charset=utf-8`, `X-Robots-Tag: noindex, nofollow, noarchive`, `Cache-Control: private, max-age=300`, gzip when accepted). Any other token is a plain 404 that never reveals slot names. Tokens are compared in constant time and redacted from the access log. Because the HTML is frozen, later redesigns of `web/` never change an existing link. **To revoke a link, delete its `FROZEN_VIEW_<SLOT>_TOKEN` (or the HTML variable) and let the service restart.** Never commit tokens, generated HTML, or personal trees; the variables live only in the host's settings.

### Swapping the default example map (`DEFAULT_SAMPLE_JSON_GZ_B64`)

By default every hosted visitor sees the fictional **"Example Family"** built from `data/sample_ancestry.ged`. A site operator can show a different default map **without touching git** by setting one environment variable on the host:

```bash
# build a map JSON any way you like (e.g. download /api/map-data after uploading a tree), then:
python3 -c "import gzip,base64,sys; print(base64.b64encode(gzip.compress(open(sys.argv[1],'rb').read(), 9)).decode())" map.json
```

Put that text in `DEFAULT_SAMPLE_JSON_GZ_B64` (a typical 58-ancestor map is ≈ 13 KB). The server decodes it once (8 MB unpacked cap), marks it as example data, and uses it for the first load, `POST /api/sample` (**Try sample map**) and **Clear my data**. **Delete the variable (or leave it empty) and the built-in Example Family is back, with zero code changes**; a value that is not valid base64 + gzip + map JSON is ignored the same way. Keep personal data out of the public repo: the variable lives only in the host's settings.

## Project layout

```
ancestry-map/
  start.sh / start.bat           # double-click launchers (python3 scripts/serve_map.py --open)
  scripts/
    serve_map.py                 # local web app: UI + /api/build + /api/auth/* (OAuth 2.0 + PKCE)
    familysearch_oauth.py        # OAuth/PKCE, sessions, Platform API, GEDCOM X ancestry parser
    build_ancestry_map.py        # IDs -> people (oauth | browser) -> geocode -> map JSON / standalone HTML
    geocode_places.py            # places -> coordinates (Nominatim + caches) -> web/data/ancestry_map_data.json
    brand.py                     # Globe Roots name, tagline, domain, compass-rose SVG mark + favicon
    poster_renderer.py           # printable poster SVG (Natural Earth basemap) -> SVG/PNG/PDF via rsvg-convert
    poster_entitlement.py        # session-scoped poster unlocks + Stripe/Paddle/unconfigured checkout
    build_natural_earth.py       # rebuilds data/natural_earth_land.geojson from Natural Earth layers
    place_health.py, md_render.py
    familysearch_live.py, cdp_client.py   # developer fallback: local signed-in browser
    parse_gedcom.py, parse_rmtree.py (RootsMagic .rmtree), import_familysearch_json.py
    test_oauth_and_gedcomx.py    # mock FamilySearch end-to-end tests
    package_release.py           # clean shareable zip
  web/  index.html, styles.css, app.js, tiles.js (Leaflet tile choice), data/ancestry_map_data.json
  assets/fonts/  OFL fonts used for poster export (+ fonts.conf)
  data/ sample_ancestry.ged, sample_geocode_cache.json, geocode_cache.json, cache_<user>.json (private)
```

## Parser details

`parse_gedcom.py` reads UTF-8 GEDCOM (including a leading BOM), merges `CONC`/`CONT` continuations, and extracts:

- Individuals: `NAME` (plus `GIVN`/`SURN`), `SEX`, `BIRT` / `DEAT` / `BURI` dates and `PLAC`, `_FSFTID`
- Families: `HUSB`, `WIFE`, `CHIL`

Date years are best-effort integers from strings such as `14 MAR 1885`, `ABT 1842`, `BEF 1910`, `BET 1820 AND 1825`, `1890`, and ISO `1885-03-14`. Ranges use the midpoint.

Output (`data/parsed_tree.json`) includes `people`, `life_edges` (burial/death → birth, kept in the parsed tree but not plotted) and `lineage_edges` (parent links). `geocode_places.py` turns them into the map JSON: birthplace markers only, and one `lineage` edge per child/parent pair running birthplace → birthplace. Only the starting person and their direct ancestors are included.

## Local server caveats

- Use `python3 scripts/serve_map.py` (it serves `web/` and the APIs). `ancestry_map_standalone.html` also works from `file://` for viewing.
- If port 8000 is taken: `python3 scripts/serve_map.py --port 8080`, and register `http://127.0.0.1:8080/api/auth/callback` for your App Key.
- After replacing the GEDCOM and re-running the pipeline, do a hard refresh in the browser so it does not keep a cached JSON file.
- Map tiles come from OpenStreetMap (Esri street tiles when opened as a `file://` page) and require a network connection in the browser, even when geocoding was done offline.
- Place spellings in a GEDCOM are often incomplete or historical; a few points may land on the wrong locality or remain ungeocoded. Check `data/geocode_cache.json` and the `ungeocodedPlaces` list in `web/data/ancestry_map_data.json` if something looks off.

## Brand name: one place to change it

The displayed product name lives in **`scripts/brand.py`** as `BRAND_NAME` (currently "Globe Roots").
Everything derived from it is computed there:

| Constant | Derived from `BRAND_NAME` | Used for |
|---|---|---|
| `BRAND_UPPER` | upper-case | poster maker mark, "· PREVIEW" watermark |
| `BRAND_SLUG` | lower-case, hyphenated | download file names (`…-map.html`, `…-poster-…`) |
| `BRAND_CAMEL` | words joined | User-Agent product token, `Server:` header |
| `LEGAL_ENTITY` | separate constant | legal entity in the legal pages, currently "Launchpad 2Seven LLC, dba Globe Roots" |
| `DOMAIN` | separate constant | public address, currently the Render URL `ancestry-map.onrender.com` (no custom domain bought yet); printed on the poster footer and in the legal pages |
| `SUPPORT_EMAIL` | separate constant | contact address, currently the `[CONTACT_EMAIL]` placeholder until a support mailbox exists |

Static files and the legal Markdown sources never spell the name out. They use placeholders that the server
(and the standalone / frozen-view renderer) fills in from `brand.py`:

- `{{BRAND}}`, `{{BRAND_UPPER}}`, `{{BRAND_SLUG}}`, `{{BRAND_CAMEL}}`, `{{LEGAL_ENTITY}}`, `{{LEGAL_ENTITY_UPPER}}`,
  `{{SITE_URL}}`, `{{DOMAIN}}`, `{{SUPPORT_EMAIL}}` (a `mailto:` link to a bracketed placeholder is rendered as plain text)
- `<!-- @brand-js -->` in `web/index.html` becomes `window.__BRAND__ = {name, upper, slug, camel, tagline, domain, supportEmail}`,
  which the page scripts use for the hand-off email subject/body and the poster download fallback name.

**To rename the product:** change `BRAND_NAME` in `scripts/brand.py`, update the expected names in the tests
(`scripts/test_poster_and_brand.py`, `scripts/test_hosted_mode.py`) and the prose in this README, run the suites,
then deploy. The domain (`DOMAIN`), `SUPPORT_EMAIL` and `LEGAL_ENTITY` are separate constants and stay as they are unless you change them too.
`scripts/test_brand_config.py` fails if a hardcoded product name reappears outside `brand.py`, the tests and docs.

## Ad-clip capture (local only)

`scripts/capture_ad_clip.py` records the Example Family timeline playback (only the built-in example data, never an
uploaded tree) with Playwright, in 1080×1080 and 1080×1920, as MP4 (H.264 via ffmpeg; WebM if ffmpeg is missing).
It opens `/?capture=1&skip=1`: the landing globe is skipped and the page hides all menus, buttons, overlays, the
brand title/logo and the footer copyright that names the brand. The map-tile and geocoder attribution stays visible
(license requirement). Before pressing Play it rewinds the timeline to "just you" and zooms so the basemap fills the
frame; the blank page-load lead-in is trimmed. Output goes to `build-notes/ad-clips/` (gitignored).
