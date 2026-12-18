# Changelog — community-scraper-metakavita

## [Unreleased] Scrin.is 0.3.0

* `SCRINIS` — series URLs with a slug (`https://scrin.is/fr/series/1042-berserk`)
  now resolve to `1042`: the API only accepts a bare `public_n` or a UUID, and
  answered 404 to `1042-berserk`. Every typed ref is normalized the same way (a
  ref that is none of these sends no request), and an owned ISBN anchors its
  edition whatever the ref's format (compared with the loaded card's `hub_id` /
  `public_n`).
* Age rating follows the real Scrin.is bands: `nsfw` → `x18`; `18_plus` /
  `16_plus` → `mature`; `14_plus` → `suggestive`; `all` (`all_ages`), `8_plus`,
  `10_plus`, `12_plus` → `safe`; an unknown band sets nothing.
* Adult covers are never offered automatically: a cover marked `nsfw` is
  skipped, and an adult series gets no series or volume cover at all. Manual
  cover search leaves out list items marked `nsfw`.
* Exact match by AniList, then MyAnimeList id (`/source/{provider}/{id}`) after
  the ISBN and before the title search, score 1.0, only when the card's type
  fits the library (a light novel is not taken for a Manga library).
* Fewer calls: a class-level in-memory cache (10 min, 128 entries, per API key)
  serves series cards, searches, ISBN and id lookups, so `fetch` then
  `fetch_volume_index` on the same series repeat neither search nor card. The
  edition group is requested with `edition_lang`. `rate_limit` 0.5 s → 0.7 s
  (≈ 86/min, under the 90/min ceiling of a free key).
* HTTP 429: the scraper pauses until `Retry-After` (60 s when absent), sends
  nothing meanwhile, logs once whether it is a short pause, the daily quota or
  the monthly quota (with the resume date), and reports `PROVIDER_ERROR_QUOTA`.
* `fetch_volume_index` accepts `wanted_numbers` (only those volumes are
  returned) and `should_cancel` (checked before every uncached request).
  Language hints are taken only from real two-letter codes (`fr`, `fr-FR`).
* `User-Agent: MetaKavita-Scrinis/<version>`; sessions are closed in `fetch`
  and `fetch_covers`. Store warnings updated: free key from a verified
  account, quotas (800/day, 3,000/month, about 3 to 5 calls per series).
  Requires MetaKavita ≥ 1.7.0.

## [Unreleased] Scrin.is 0.2.1

* `SCRINIS` — a wrong key no longer ends in HTTP 429. Scrin.is bills an unknown
  token to the caller's *anonymous* quota (15/min, 100/day, 300/month per
  address), so a `SCRINIS_API_KEY` that was not a token (the account name had
  been pasted) answered 401, then 429 for the whole address. A key that does not
  start with `oc_` is now never sent, and a 401 pauses the scraper for 5 min
  (a different key retries at once). The log says which of the two happened.

## [Unreleased] Scrin.is 0.2.0 (beta, Store — not core)

* `SCRINIS` — new Store scraper (**not core**, `status: beta`) for
  [Scrin.is](https://scrin.is) through its REST API (`/api/v1`). `scopes =
  {series, volume}`: series match (title search, direct lookup by number / UUID /
  series URL, priority ISBN lookup through `/volumes/lookup`), covers, and a
  volume index for **the edition the library owns**: Scrin.is groups a series'
  volumes into editions (standard / deluxe / omnibus, print / ebook, fr / en).
  An owned ISBN anchors the exact group through `/volumes/lookup`; otherwise
  language, print medium and the owned volume count rank the groups, and a tie
  is split by the year of volume 1 or an owned ISBN. Homonym volumes of the same
  rank resolve by owned ISBN, then year, then oldest. A multi-edition series
  card carries no ISBN rather than one from the wrong edition.
  `needs_api_key`: the key goes in Config under `SCRINIS_API_KEY`, sent as a
  Bearer token; a `read` key only searches and reads, it cannot ingest.
  Requires MetaKavita ≥ 1.7.0.

## [Unreleased] ComicVine 1.2.1

* `COMICVINE` — on a long-running title (Batman, Avengers, Superman), an exact
  run year now outranks a neighbour within ±1 that merely has more issues
  ([#40](https://github.com/raukorim-bot/MetaKavita/issues/40)). Same ranking on
  the issue fallback. Core copy, requires MetaKavita ≥ 1.7.0.

## [Unreleased] Manga-News 1.3.0

* `MANGANEWS` — volume index no longer drops a bandeau whose `/manga/…/vol-`
  slug differs from the series page (`Demon-Slayer` on `Rodeurs-de-la-nuit-les`,
  `Frieren` on `Frieren-:`). Series without `#serieVolumes` follow
  `/serie/editions/` (Hellsing). Kavita English titles that the VF catalog
  only knows in French get a second search (`Delicious in Dungeon` →
  *Gloutons et Dragons*). Live battery: 33/33 series, 33/33 volume indexes
  (Blacksad correctly misses). Pace unchanged (6 s, ceiling 40).

## [Unreleased] Fandom volume index

* `FANDOM` — Magasin scraper (`scopes = {series, volume}`) that lists a series'
  volumes from that series' own **English** Fandom wiki (localized `/fr/` paths
  are rewritten; MetaKavita translates afterwards). Resolution is anchored:
  Magic Input / weblink URL, then a slug built from the title (`One Piece` →
  `onepiece.fandom.com`), then DuckDuckGo HTML (`site:fandom.com`) as a last
  resort. No search engine is added to the MetaKavita stack. The hub API on
  `community.fandom.com` is Cloudflare-blocked; `{wiki}.fandom.com/api.php` is
  not. **One `action=parse`** of the list page returns every volume (HTML tables
  plus `{{Volume}}` / `{{volinfo}}`) — titles, dates, ISBN, covers, chapter
  lists. Synopses come from `pageprops.fandomdescription` in batches of 50, not
  one page per volume. Wikis without a list page fall back to `Volume N` articles
  (allpages + revisions), including `{{Volume box}}` / `{{Volume Infobox}}`.
  DuckDuckGo HTML often serves a challenge (202); lite is tried next, and
  results are scored against the page title. Title slugs also try a last-word
  guess (`A Couple of Cuckoos` → `cuckoo`) so a blocked DDG does not empty the
  index. Pace is randomized 4–8 s per request. Requires MetaKavita ≥ 1.7.0.
  Keep it behind the commercial catalogs. 1.4.0 hardens the manga path:
  `{{Tankobon}}` / `{{Volumes}}` / `{{Infobox:Volume}}` on the list page, curated
  EN→wiki slugs (JoJo, Komi, Kaguya-sama, Apothecary Diaries), `Manga Volume N`
  pages, and filters that drop Blu-ray / Episode Nagi / light-novel articles.
  1.4.1: series `fetch()` uses the same live-wiki resolution as the volume
  index (no more match on a dead slug titled `jojosbizarreadventure`).

## [Unreleased] The 21 core copies, refreshed for MetaKavita 1.7.0

### Why now

The per-request throttle fix below shipped for the 19 community scrapers only. The core copies
were held back on purpose: they call `self._http_get` and import `response_is_ok`, neither of
which exists in 1.6.x, so publishing them then would have removed 21 providers from every
install that had not updated yet. MetaKavita 1.7.0 ships those helpers, so the copies can be
published — behind the floor that says so.

### What the copies bring

* The pace is applied to **every** outgoing request, not once per `fetch()` — the burst that got
  an IP banned on bedetheque.com. Four of the refreshed copies target French HTML sites
  (Babelio, Decitre, Planète BD, SensCritique), which is where it matters most.
* A revoked key, an exhausted quota and an empty result are told apart (`provider_error_scope`),
  instead of all three reading as *no match*.
* HTML pages are read with their declared encoding, so accented titles stop arriving mangled.
* ComicVine's scoring no longer lets a collection outrank an exact title.
* `BEDETHEQUE`, `COMICVINE`, `MANGADEX`, `MANGANEWS` and `PLANETEBD` gained `fetch_volume_index`: they can
  list a series' albums in one pass, which is what MetaKavita's per-volume enrichment reads.
  Manga-News lists French manga volumes (title, summary, ISBN, date), one page per volume.

### The floor

`store/meta.json` declares `"requires_app": "1.7.0"` on the 21 core entries; the build copies it
into `store/catalog.json` and opens each doc page with the prerequisite. Below that version,
MetaKavita skips the entry during the core sync (keeping the working copy) and answers **409** on
a manual install. Equality installs — the floor reads *from this version onwards*.

Versions move from `1.0.0` to `1.1.0`, and to `1.2.0` for the five that also gained the volume
index. Without that bump the corrected copies would sit in the catalog and reach nobody: the
image refuses an entry whose version is not ahead of the file already installed.

### Changed

* The 21 `is_core` `.py` files — regenerated from the MetaKavita 1.7.0 image by
  `scripts/sync_core_from_metakavita.py`, `store/catalog.json`, `store/meta.json` and the 21 doc
  pages rebuilt from them.
* `scripts/sync_core_from_metakavita.py` — a resync now carries `requires_app` over. Its table
  of entries does not know about floors, so the next run would have republished the copies
  without theirs, and only users on the older image would have noticed.
* `tests/test_requires_app_floor.py` — offline guard: a copy that calls a 1.7.0 helper must
  declare the floor, the catalog floor must come from `meta.json`, no core entry may go without,
  and a resync must preserve it.
* `WIKIDATA` gets `"requires_app": "1.6.1"`. It imports `scrapers.wikidata_map`, which appeared
  in that release, and its doc page had said so in prose since day one — where nothing could
  act on it. Same requirement, now enforced by the Store.
* `README.md` — the install steps say to check the doc page for a floor, since copying a file by
  hand is the one path the Store cannot guard.

## [Unreleased] `BDGEST` retired — one scraper per host

`BDGEST` is **retired**, replaced by `BEDETHEQUE` (shipped as MetaKavita core).

### Why

Its own search (`bdgest.com/search`) has been dead for a while; the scraper queried
**bedetheque.com** end to end — the same site as `BEDETHEQUE`, which handles it better:
CSRF token, ban `403` told apart from a missing-page `404`, ISO-8859-1 decoding, album index.

The decisive reason is not the duplication but the throttling. `throttle_provider()` is keyed
on the **scraper id**, so `BDGEST` and `BEDETHEQUE` kept two independent clocks for a single
host: a user who enabled both hit bedetheque.com at the sum of the two rates. That is the same
traffic pattern as the burst bug fixed below, reached by a different route — and bedetheque.com
banned an IP over it. Per-scraper throttling is deliberate and stays; the fix is to ship one
scraper per host.

### Retired, not deleted

The entry stays in `store/catalog.json` with `retired: true` / `lifecycle: "retired"` /
`status: "retired"` / a `retired` tag — the four signals `services/scraper_store.is_entry_retired`
accepts. MetaKavita then refuses the install (HTTP 403) and badges the provider **Out of service**
for users who already have `data/scrapers/bdgest.py`. Deleting the entry would only downgrade that
to a generic *Removed from store* badge with no reason attached, so the file would sit there
unexplained. `bdgest.py` therefore stays in the repo too: `verify_catalog_sha.py` reads the `.py`
of every catalog entry, and the entry has to outlive the scraper.

The file keeps its `1.1.0` throttle fix but no one will receive it — a retired entry cannot be
installed or updated. The remedy for an installed copy is removal, not an update.

### Changed

* `store/meta.json`, `store/quality.json`, `store/catalog.json` — `BDGEST` marked retired, with
  the reason and the replacement (`retirement.reason.fr` / `.en`).
* `scripts/build_store_catalog.py` — reads the retirement block from `meta.json`, emits the four
  signals plus the `retired` tag, and generates a doc page that carries a *do not install* banner
  and removal steps instead of install steps.
* `tests/test_bdgest_retired.py` — offline guard: the entry must exist **and** be retired, in
  `meta.json` and in `catalog.json`, and must not come back as installable.
* `tests/run_quality.py`, `tests/run_live_smoke.py` — `BDGEST` cases dropped, so a maintainer run
  no longer hits bedetheque.com twice.

## [Unreleased] Per-request rate limiting (IP-ban fix)

### Why

A scraper's `rate_limit` was applied **once per `fetch()`**, by the caller, before the call.
The 4–14 requests issued *inside* `fetch()` escaped it entirely and went out as a burst —
the traffic pattern that gets an IP banned on sites without an API. This actually happened
on bedetheque.com, which `bdgest.py` targets.

MetaKavita added `BaseScraper._http_get` / `_http_post`, which call `throttle_provider()`
before every request. All 19 non-core catalog scrapers now route through it.

### Compatibility

A catalog scraper can be installed on a MetaKavita image older than that helper, where
calling it would raise `AttributeError` at runtime. Each converted file therefore carries a
self-contained `_throttled_get` (`_throttled_post` where needed) that probes
`getattr(self, "_http_get", None)` and, when absent, falls back to `throttle_provider()`
directly — and to a module-local monotonic counter if even that module is missing. No path
can emit an unthrottled request.

### Scrapers bumped to `1.1.0`

`ANIMEPLANET`, `BANGUMI`, `BDGEST`, `BNE`, `BNF`, `DNB`, `GCD`, `ISBNDB`, `KB`, `LOC`,
`MANGASANCTUARY`, `NDL`, `NOVELUPDATES`, `OPENBD`, `SBN`, `TAPAS`, `TEBEOSFERA`, `WEBTOON`,
`WIKIDATA`.

`WIKIDATA` already paced every request, but on a private per-instance clock invisible to the
rest of the app; it now joins the shared one.

### Tooling / tests

* `tests/test_scrapers_are_throttled.py` — offline AST guard: no community scraper may issue
  a raw outgoing request, every HTTP helper must probe `_http_get` via `getattr`, and every
  scraper that makes requests must declare a class-level `version`.
* `tests/test_throttle_compat.py` — fake clock + fake session: proves the throttled path is
  taken once per request when the helper exists, and that the fallback paces when it does not.
* `scripts/sync_core_from_metakavita.py` — the seven `EXISTING_CORE` mirrors were only tagged
  `is_core`, never re-copied, so their catalog copy had silently drifted behind the image.
  They are now refreshed like the rest.

## [2026-08-05] Rate limits + Anime-Planet covers

### Rate limits (safe margins)

Audit of published / polite ceilings; `rate_limit` set ~5–10% under the documented cap where known. Catalog + per-scraper docs updated; core mirrors stay in sync via `is_core` sha.

| ID | New `rate_limit` | Notes |
|---|---|---|
| ANILIST | 2.25 | Degraded API cap ~30/min (−10%) until AniList restores normal |
| SHIKIMORI | 0.75 | ~90 rpm (−10%) |
| LOC | 3.4 | loc.gov JSON 20/min (−10%) |
| LOCG | 5.0 | Interactive use; robots Crawl-delay 30 is for search bots — prefer ComicVine/Metron for bulk |
| MANGANEWS | 2.5 | HTML polite |
| BDTHEQUE | 2.2 | HTML polite |
| METRON | 3.4 | 20/min (−10%) |
| MANGABAKA | 2.25 | Search 30/min (−10%) |
| ISBNDB | 1.1 | Basic plan ~1/s (−10%) |
| MANGADEX | 0.25 | ~5 req/s (−10%) |
| OPENBD | 0.4 | No hard public limit |
| MANGAUPDATES | 0.55 | Mostly free reads + DDoS cushion |
| OPENLIBRARY | 1.1 | Anonymous ~1/s |
| ANN | 1.1 | Official 1/s (−10%) |

### Bug fixes

* **Anime-Planet `1.0.1` — manual cover picker** — `fetch_covers` now prefers detail `og:image` (full JPEG) over tiny search thumbs, upgrades `-WxH.webp` CDN URLs, and sorts search hits by title relevance (`average` search + exact/prefix ranking). Catalog sha updated.

### Tooling

* `scripts/verify_core_mirror.py` — helper to check community ↔ MetaKavita core rate_limit / sha alignment.
