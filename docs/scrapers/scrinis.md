# Scrin.is (Bêta)

| | |
|---|---|
| **ID** | `SCRINIS` |
| **File** | [`scrinis.py`](../../scrinis.py) |
| **Types** | Book, Comic, Manga |
| **Method** | Official API |
| **Status** | Beta |
| **Covers (declared)** | Yes |
| **Covers (audit)** | N/A |
| **Quality audit** | — / — |
| **Auth** | Required — `SCRINIS_API_KEY` |
| **Rate limit** | `0.7` s |
| **Direct ID / URL** | Yes |
| **Region / languages** | FR — fr, en |
| **Site** | https://scrin.is |
| **Version** | `0.3.0` |

## Summary

Scrin.is — manga / comics / books catalog via its REST API: series match and volume index matched to the owned edition (beta).

## Quality / when to pick

_Not audited yet._

Gaps: `—` — global overview: [`docs/QUALITY.md`](../QUALITY.md).

## Install (MetaKavita)

**Requires MetaKavita 1.7.0 or newer.** On an older version this scraper fails to load and its provider disappears from every search.

1. Download [`scrinis.py`](https://raw.githubusercontent.com/raukorim-bot/community-scraper-metakavita/main/scrinis.py) into `data/scrapers/`.
2. Verify SHA-256: `ab6bc6c075fd745af89640469aa8bb5a2f45b6b5c841d8c698f0ec0965d6ce14`.
3. Restart MetaKavita.
4. Enable the provider in Config for the matching types (Book, Comic, Manga).

### Setup

Free API key created on scrin.is (account with a verified e-mail address), then set as SCRINIS_API_KEY (oc_read_… token). Store scraper (not core), beta.

## Proxy domains (covers)

`scrin.is`, `www.scrin.is`

## Warnings

- API key required: create a free key on scrin.is from an account with a verified e-mail address. It can search and read, never ingest.
- Free key quotas: 90 requests/min, 800 calls/day, 3,000/month. One series costs about 3 to 5 calls (results are cached in memory for 10 min). An HTTP 429 pauses the scraper until Retry-After (up to the 1st of next month for the monthly quota) and says which quota ran out.
- Adult covers (nsfw) are never offered automatically, and an adult series gets no automatic cover at all (series or volumes): pick one by hand if you want it.
- Volume index matches the library's edition (owned ISBN, then language / print / volume count / year). Without any hint it falls back to the site's primary edition.
- A rejected key (HTTP 401) pauses the scraper for 5 min, and a key that does not start with oc_ is never sent: Scrin.is bills an unknown token to the caller's anonymous quota (15/min, 100/day), which turns a wrong key into HTTP 429.

## Store

Catalog entry: [`store/catalog.json`](../../store/catalog.json) → id `SCRINIS`.
