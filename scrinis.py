"""Scrin.is — catalogue manga / BD / livres via l'API REST publique (bêta).

Scrin.is expose `/api/v1`. Ce scraper exige une clé (`needs_api_key`) : une clé
gratuite se crée sur https://scrin.is depuis un compte à l'adresse e-mail
vérifiée, puis se saisit dans Config sous `SCRINIS_API_KEY` (jeton `oc_read_…`).
Elle ne donne que la consultation, jamais l'ingestion.

Quotas d'une clé gratuite : 90 requêtes/min, 800 appels/jour, 3 000/mois. Une
série coûte environ 3 à 5 appels (résolution, fiche, groupe d'édition) ; un
cache en mémoire de 10 min évite de les refaire entre la fiche et l'index des
tomes. Un HTTP 429 met le scraper en pause jusqu'à l'échéance de `Retry-After`
(au plus tard le 1er du mois suivant pour le quota mensuel), sans dormir.

Les jaquettes marquées adultes (`nsfw`), et toutes celles d'une série adulte,
ne sont jamais proposées automatiquement.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from curl_cffi import requests

from config_manager import get_max_genres, get_max_tags, load_config
from scrapers.base import BaseScraper
from scrapers.utils import (
    PROVIDER_ERROR_AUTH,
    PROVIDER_ERROR_QUOTA,
    attach_match_score,
    clean_title,
    get_match_accept_threshold,
    note_provider_error,
    response_is_ok,
    score_candidate,
)

_SITE = "https://scrin.is"
_API = f"{_SITE}/api/v1"

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
# `https://scrin.is/fr/series/1042-berserk` : préfixe de langue optionnel, puis `{public_n}-{slug}`.
_SERIES_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?scrin\.is/(?:[a-z]{2}(?:-[a-z]{2})?/)?series/([^/?#\s]+)",
    re.IGNORECASE,
)
# L'API n'accepte que l'UUID ou le `public_n` nu : `1042-berserk` y répond 404.
_PUBLIC_N_RE = re.compile(r"(\d+)(?:-\S*)?")
_DIGITS_RE = re.compile(r"\d+")

# Bandes d'âge de Scrin.is → vocabulaire MetaKavita (`AGE_RATING_MAP`). `nsfw` prime : x18.
_AGE_BANDS = {
    "18_plus": "mature",
    "16_plus": "mature",
    "14_plus": "suggestive",
    "12_plus": "safe",
    "10_plus": "safe",
    "8_plus": "safe",
    "all": "safe",
    "all_ages": "safe",  # ancien nom de `all`
}

# Identifiants externes essayés avant la recherche par titre : clé MetaKavita → fournisseur `/source/…`.
_EXTERNAL_IDS = (("anilist_id", "anilist"), ("mal_id", "mal"))

_STATUS_MAP = {
    "releasing": "RELEASING",
    "ongoing": "RELEASING",
    "ended": "FINISHED",
    "completed": "FINISHED",
    "finished": "FINISHED",
    "hiatus": "HIATUS",
    "cancelled": "CANCELLED",
    "canceled": "CANCELLED",
}

# Types Scrin.is demandés selon la bibliothèque Kavita (CSV accepté par l'API).
_TYPE_FILTER = {
    "Manga": "manga",
    "Comic": "comic",
    "Book": "book,ln",
}

_FORMAT_MAP = {"manga": "manga", "comic": "comic", "book": "book", "ln": "book"}
_KNOWN_TYPES = {t for csv in _TYPE_FILTER.values() for t in csv.split(",")}


def _type_fits(media_type: Any, library_type: str) -> bool:
    """Faux seulement quand Scrin.is range la fiche dans le type d'une AUTRE bibliothèque Kavita."""
    kind = str(media_type or "").strip().lower()
    allowed = _TYPE_FILTER.get(library_type)
    if not kind or not allowed or kind not in _KNOWN_TYPES:
        return True
    return kind in allowed.split(",")

_STORY_ROLES = {"author", "writer", "story", "original_creator"}
_ART_ROLES = {"artist", "illustrator", "penciler", "inker", "colorist"}


def _clean(value: Any) -> str:
    return str(value).strip() if isinstance(value, (str, int, float)) and str(value).strip() else ""


def _cancelled(should_cancel: Optional[Callable[[], bool]]) -> bool:
    """`should_cancel()` de MetaKavita ; un rappel qui lève ne doit pas faire tomber l'index."""
    if not callable(should_cancel):
        return False
    try:
        return bool(should_cancel())
    except Exception:
        return False


def _close(session) -> None:
    try:
        session.close()
    except Exception:
        pass


# ------------------------------------------------------------------ éditions
#
# Une série Scrin.is a plusieurs éditions (`editions[]` = groupes
# `(edition, medium, lang)` : standard / deluxe / intégrale / poche, papier /
# ebook, fr / en…). L'index des tomes ne doit en lire qu'UNE : celle que la
# bibliothèque Kavita possède. Indices, du plus sûr au plus faible :
#   1. un ISBN de la bibliothèque → `/volumes/lookup` rend le tome, donc son
#      groupe d'édition exact ;
#   2. la langue, le support (papier), le nombre de tomes possédés ;
#   3. l'année de parution du tome 1, ou un ISBN présent dans un groupe, quand
#      les groupes restent à égalité ;
#   4. à défaut, l'édition principale du site.
# Les indices viennent de `existing_metadata` ; une clé absente est ignorée.

_ISBN_KEYS = ("isbn", "isbns", "volume_isbns", "isbn_13")
_LANG_KEYS = ("language", "lang", "library_language")
_COUNT_KEYS = ("volume_count", "volumes_count", "total_volumes", "local_volumes", "owned_volumes")

#: Écart de score en dessous duquel deux éditions restent départageables par un indice
#: fin (année, ISBN) : large avec un tel indice — un bonus d'année pèse plus que
#: l'a priori « standard / principale » —, étroit sans.
_EDITION_TIE = 10.0
_EDITION_TIE_WITH_HINT = 20.0


def _isbn_digits(value: Any) -> str:
    digits = re.sub(r"[^0-9Xx]", "", str(value or ""))
    return digits.upper() if len(digits) in (10, 13) else ""


def library_hints(existing_metadata: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Ce que MetaKavita sait de l'édition possédée : ISBN, langue, année, nombre de tomes."""
    meta = existing_metadata if isinstance(existing_metadata, dict) else {}
    isbns: List[str] = []
    for key in _ISBN_KEYS:
        raw = meta.get(key)
        for item in raw if isinstance(raw, (list, tuple, set)) else [raw]:
            digits = _isbn_digits(item)
            if digits and digits not in isbns:
                isbns.append(digits)
    lang = ""
    for key in _LANG_KEYS:
        # « fr », « FR-fr », « fr_FR » → fr ; « French » ou « Español » ne sont pas des codes : ignorés
        # (leurs deux premières lettres donneraient « es » par hasard, « ge » pour German).
        code = _clean(meta.get(key)).lower().replace("_", "-").split("-", 1)[0]
        lang = code if len(code) == 2 and code.isascii() and code.isalpha() else ""
        if lang:
            break
    count = None
    for key in _COUNT_KEYS:
        try:
            count = int(meta.get(key))
        except (TypeError, ValueError):
            continue
        if count > 0:
            break
        count = None
    year = meta.get("year")
    return {
        "isbns": isbns,
        "lang": lang,
        "count": count,
        "year": year if isinstance(year, int) else None,
    }


def edition_score(edition: dict, hints: Dict[str, Any]) -> float:
    """Vraisemblance qu'un groupe d'édition soit celui de la bibliothèque (sans réseau)."""
    score = 0.0
    lang = _clean(edition.get("lang")).lower()
    if hints.get("lang"):
        score += 40.0 if lang == hints["lang"] else 0.0
    elif lang == "fr":
        score += 5.0  # catalogue francophone : la VF est la plus probable sans autre indice
    medium = _clean(edition.get("medium")).lower()
    score += 20.0 if medium == "print" else -10.0 if medium == "audiobook" else 0.0
    if _clean(edition.get("edition")).lower() == "standard":
        score += 8.0
    have, owned = edition.get("volume_count"), hints.get("count")
    if isinstance(have, int) and have > 0 and owned:
        # Une collection peut être partielle (posséder 3 tomes sur 10 est normal) ;
        # posséder PLUS de tomes que l'édition n'en compte, non.
        score += -25.0 if owned > have else 10.0 * owned / have
    if edition.get("is_primary"):
        score += 6.0
    return score


def edition_key(edition: dict) -> tuple:
    return tuple(_clean(edition.get(k)).lower() for k in ("edition", "medium", "lang"))


def rank_editions(editions: List[dict], hints: Dict[str, Any]) -> List[tuple]:
    """`[(score, groupe)]` du meilleur au moins bon ; égalité départagée par l'ordre du site."""
    scored = [(edition_score(e, hints), i, e) for i, e in enumerate(editions)]
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [(sc, e) for sc, _, e in scored]


class ScrinisScraper(BaseScraper):
    id = "SCRINIS"
    display_name = "Scrin.is (Bêta)"
    supported_types = {"Manga", "Comic", "Book"}
    scopes = {"series", "volume"}
    # 0,7 s entre deux requêtes ≈ 86/min, sous le plafond de 90/min d'une clé gratuite (0,5 s en donnait 120).
    rate_limit = 0.7
    proxy_domains = ["scrin.is", "www.scrin.is"]
    has_direct_id_support = True
    requires_proxy = False
    needs_api_key = True
    uses_unified_scoring = True
    version = "0.3.0"

    #: `{clé: instant de levée}` : une clé refusée n'est pas renvoyée avant 5 min. Scrin.is compte un
    #: jeton inconnu sur le quota ANONYME de l'adresse (15/min, 100/jour) : sans ce frein, une clé fausse
    #: transformait chaque recherche en 401, puis en 429 pour toute l'adresse.
    _denied_keys: Dict[str, float] = {}
    _DENIED_FOR_S = 300.0

    #: `{clé: instant de levée}` après un HTTP 429 : aucune requête avant l'échéance de `Retry-After`.
    _paused: Dict[str, float] = {}
    _PAUSE_DEFAULT_S = 60.0
    #: Au-delà, la pause n'est plus celle du plafond par minute mais un quota du jour ou du mois.
    _PAUSE_SHORT_MAX_S = 600.0
    _PAUSE_DAILY_MAX_S = 26 * 3600.0

    #: Réponses GET déjà lues (fiches série, recherches, ISBN, identifiants externes), par clé d'API :
    #: `fetch` puis `fetch_volume_index` sur la même série ne refont ni recherche ni fiche.
    _cache: Dict[tuple, Tuple[float, Any]] = {}
    _cache_lock = threading.Lock()
    _CACHE_TTL_S = 600.0
    _CACHE_MAX = 128

    translations = {
        "fr": {
            "display_name": "Scrin.is (Bêta)",
            "err_missing_key": "❌ Clé API Scrin.is manquante. Créez une clé gratuite sur scrin.is et saisissez-la dans SCRINIS_API_KEY (paramètres).",
            "err_auth": "🔑 [Scrin.is] Clé refusée (HTTP 401) — vérifiez SCRINIS_API_KEY dans les paramètres. Scrin.is n'est plus interrogé pendant 5 min.",
            "err_malformed_key": "🔑 [Scrin.is] SCRINIS_API_KEY n'est pas un jeton Scrin.is (il commence par oc_read_ ou oc_admin_) : aucune requête envoyée. Copiez le jeton affiché à la création de la clé, pas le nom du compte.",
            "skip_denied": "⏸️ [Scrin.is] Clé refusée il y a moins de 5 min : requête ignorée (changez SCRINIS_API_KEY pour réessayer).",
            "pause_short": "⏳ [Scrin.is] Trop de requêtes (HTTP 429) : Scrin.is n'est plus interrogé pendant {0}.",
            "pause_daily": "⏳ [Scrin.is] Quota du jour de la clé atteint (HTTP 429) : Scrin.is n'est plus interrogé avant {0}.",
            "pause_monthly": "⏳ [Scrin.is] Quota du mois de la clé atteint (HTTP 429) : reprise le {0}.",
            "skip_paused": "⏸️ [Scrin.is] En pause après un HTTP 429 : requête ignorée.",
            "direct_id": "🎯 [Scrin.is] Requête par identifiant : '{0}'",
            "bad_ref": "⚠️ [Scrin.is] '{0}' n'est ni un numéro, ni un UUID, ni une adresse de série Scrin.is.",
            "search_isbn": "🔎 [Scrin.is] Recherche prioritaire via ISBN Kavita : '{0}'",
            "search_external": "🎯 [Scrin.is] Recherche par identifiant {0} : '{1}'",
            "wrong_type": "⚠️ [Scrin.is] Identifiant {0} '{1}' : fiche de type '{2}', écartée pour une bibliothèque {3}.",
            "search_title": "🔍 [Scrin.is] Recherche pour '{0}'...",
            "no_match": "⚠️ [Scrin.is] Aucun résultat pertinent pour '{0}' (Score max: {1}%)",
            "matched": "🎯 [Scrin.is] Match validé : '{0}' (Score: {1}%)",
            "err": "❌ [Scrin.is] Erreur : {0}",
            "covers_err": "❌ [Covers] Erreur Scrin.is : {0}",
            "volume_index_err": "[Scrin.is] Index des tomes : {0}",
        },
        "en": {
            "display_name": "Scrin.is (Beta)",
            "err_missing_key": "❌ Scrin.is API key missing. Create a free key on scrin.is and set SCRINIS_API_KEY in settings.",
            "err_auth": "🔑 [Scrin.is] Key rejected (HTTP 401) — check SCRINIS_API_KEY in settings. Scrin.is will not be queried for 5 min.",
            "err_malformed_key": "🔑 [Scrin.is] SCRINIS_API_KEY is not a Scrin.is token (it starts with oc_read_ or oc_admin_): no request sent. Copy the token shown when the key was created, not the account name.",
            "skip_denied": "⏸️ [Scrin.is] Key rejected less than 5 min ago: request skipped (change SCRINIS_API_KEY to retry).",
            "pause_short": "⏳ [Scrin.is] Too many requests (HTTP 429): Scrin.is will not be queried for {0}.",
            "pause_daily": "⏳ [Scrin.is] The key's daily quota is used up (HTTP 429): Scrin.is will not be queried before {0}.",
            "pause_monthly": "⏳ [Scrin.is] The key's monthly quota is used up (HTTP 429): resuming on {0}.",
            "skip_paused": "⏸️ [Scrin.is] Paused after an HTTP 429: request skipped.",
            "direct_id": "🎯 [Scrin.is] Request by identifier: '{0}'",
            "bad_ref": "⚠️ [Scrin.is] '{0}' is neither a number, a UUID nor a Scrin.is series URL.",
            "search_isbn": "🔎 [Scrin.is] Priority search via Kavita ISBN: '{0}'",
            "search_external": "🎯 [Scrin.is] Lookup by {0} id: '{1}'",
            "wrong_type": "⚠️ [Scrin.is] {0} id '{1}': card of type '{2}', rejected for a {3} library.",
            "search_title": "🔍 [Scrin.is] Searching for '{0}'...",
            "no_match": "⚠️ [Scrin.is] No relevant result for '{0}' (Max score: {1}%)",
            "matched": "🎯 [Scrin.is] Match validated: '{0}' (Score: {1}%)",
            "err": "❌ [Scrin.is] Error: {0}",
            "covers_err": "❌ [Covers] Scrin.is error: {0}",
            "volume_index_err": "[Scrin.is] Volume index: {0}",
        },
    }

    # ------------------------------------------------------------------ ids

    @staticmethod
    def _ref_from_token(token: str) -> Optional[str]:
        """`1042`, `1042-berserk` → `1042` ; un UUID tel quel ; autre chose → None."""
        token = (token or "").strip()
        if _UUID_RE.match(token):
            return token
        match = _PUBLIC_N_RE.fullmatch(token)
        return match.group(1) if match else None

    def extract_id_from_url(self, url: str) -> Optional[str]:
        if not url or not isinstance(url, str):
            return None
        match = _SERIES_URL_RE.match(url.strip())
        return self._ref_from_token(match.group(1)) if match else None

    def normalize_ref(self, value: Any) -> Optional[str]:
        """L'identifiant que `/series/{id}` accepte, tiré d'une adresse, d'un numéro ou d'un UUID saisi."""
        text = str(value or "").strip()
        if not text:
            return None
        if _SERIES_URL_RE.match(text):
            return self.extract_id_from_url(text)
        return self._ref_from_token(text)

    # ------------------------------------------------------------------ key

    def _api_key(self, quiet: bool = False) -> Optional[str]:
        """La clé à envoyer, ou None (et le journal dit pourquoi) quand l'envoyer est inutile ou nocif."""
        key = (load_config().get("SCRINIS_API_KEY") or "").strip()
        if key.lower().startswith("bearer "):
            key = key[7:].strip()
        if not key:
            if not quiet:
                logging.error(self.t("err_missing_key"))
            return None
        # Les jetons Scrin.is sont `oc_<rôle>_…`. Autre chose (le nom du compte, une clé d'un autre
        # service) serait refusé, et compté contre le quota anonyme de l'adresse.
        if not key.startswith("oc_"):
            if not quiet:
                logging.error(self.t("err_malformed_key"))
            return None
        until = self._denied_keys.get(key, 0.0)
        if until > time.time():
            if not quiet:
                logging.warning(self.t("skip_denied"))
            return None
        self._denied_keys.pop(key, None)
        if self._is_paused(key):
            # Le message a été donné une fois, au 429 ; l'appelant apprend seulement pourquoi rien ne vient.
            note_provider_error(self.id, PROVIDER_ERROR_QUOTA, "paused after HTTP 429")
            logging.debug(self.t("skip_paused"))
            return None
        return key

    # ---------------------------------------------------------------- pause

    def _is_paused(self, key: str) -> bool:
        until = self._paused.get(key, 0.0)
        if until > time.time():
            return True
        self._paused.pop(key, None)
        return False

    @staticmethod
    def _header(res, name: str) -> str:
        """En-tête lu sans dépendre de la casse ; chaîne vide si absent ou illisible."""
        try:
            headers = res.headers or {}
            value = headers.get(name)
            if value is None:
                lower = name.lower()
                value = next((v for k, v in headers.items() if str(k).lower() == lower), None)
        except Exception:
            return ""
        return str(value).strip() if isinstance(value, (str, int, float)) else ""

    @classmethod
    def _retry_after_s(cls, res) -> Optional[float]:
        """Secondes à attendre selon `Retry-After` (secondes, ou date HTTP), None si inexploitable."""
        raw = cls._header(res, "Retry-After")
        if not raw:
            return None
        try:
            seconds = float(raw)
        except ValueError:
            try:
                seconds = parsedate_to_datetime(raw).timestamp() - time.time()
            except (TypeError, ValueError, IndexError, OverflowError):
                return None
        return seconds if seconds > 0 else None

    def _pause(self, key: str, res) -> None:
        """Après un 429 : plus aucune requête avec cette clé avant l'échéance, et un seul message."""
        now = time.time()
        wait = self._retry_after_s(res) or self._PAUSE_DEFAULT_S
        until = now + wait
        already = self._paused.get(key, 0.0) > now
        self._paused[key] = max(until, self._paused.get(key, 0.0))
        note_provider_error(self.id, PROVIDER_ERROR_QUOTA, f"HTTP 429 Retry-After={int(wait)}")
        if already:
            return  # une autre requête en vol a déjà prévenu
        monthly = self._header(res, "X-RateLimit-Monthly-Remaining") == "0" or wait > self._PAUSE_DAILY_MAX_S
        if monthly:
            logging.warning(self.t("pause_monthly").format(time.strftime("%Y-%m-%d", time.localtime(until))))
        elif wait > self._PAUSE_SHORT_MAX_S:
            logging.warning(self.t("pause_daily").format(time.strftime("%H:%M", time.localtime(until))))
        else:
            span = f"{int(wait + 0.5)} s" if wait < 120 else f"{int(wait / 60 + 0.5)} min"
            logging.warning(self.t("pause_short").format(span))

    # ---------------------------------------------------------------- cache

    @classmethod
    def _cache_get(cls, key: tuple) -> Tuple[bool, Any]:
        with cls._cache_lock:
            hit = cls._cache.get(key)
            if not hit:
                return False, None
            if hit[0] <= time.time():
                cls._cache.pop(key, None)
                return False, None
            return True, hit[1]

    @classmethod
    def _cache_put(cls, key: tuple, value: Any) -> None:
        with cls._cache_lock:
            cls._cache.pop(key, None)
            cls._cache[key] = (time.time() + cls._CACHE_TTL_S, value)
            while len(cls._cache) > cls._CACHE_MAX:
                cls._cache.pop(next(iter(cls._cache)))

    @staticmethod
    def _cache_key(token: str, path: str, params: Optional[dict]) -> tuple:
        return (token, path, tuple(sorted((str(k), str(v)) for k, v in (params or {}).items())))

    # ----------------------------------------------------------------- HTTP

    @staticmethod
    def _token_of(headers: Dict[str, str]) -> str:
        return str(headers.get("Authorization", "")).removeprefix("Bearer ").strip()

    @classmethod
    def _headers(cls, api_key: str) -> Dict[str, str]:
        key = api_key.strip()
        if key.lower().startswith("bearer "):
            key = key[7:].strip()
        return {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "User-Agent": f"MetaKavita-Scrinis/{cls.version}",
        }

    def _get_json(
        self,
        session,
        headers: Dict[str, str],
        path: str,
        params: Optional[dict] = None,
        cancel: Optional[Callable[[], bool]] = None,
    ) -> Optional[Any]:
        """GET JSON, servi par le cache quand il le peut. None : absent (404), refus, pause ou annulation."""
        token = self._token_of(headers)
        cache_key = self._cache_key(token, path, params)
        cached, value = self._cache_get(cache_key)
        if cached:
            return value
        if self._denied_keys.get(token, 0.0) > time.time() or self._is_paused(token):
            return None
        if cancel is not None and _cancelled(cancel):
            return None
        res = self._http_get(
            session, f"{_API}{path}", params=params, headers=headers, timeout=20
        )
        status = getattr(res, "status_code", None)
        if status == 401:
            note_provider_error(self.id, PROVIDER_ERROR_AUTH, "HTTP 401")
            self._denied_keys[token] = time.time() + self._DENIED_FOR_S
            logging.error(self.t("err_auth"))
            return None
        if status == 429:
            self._pause(token, res)
            return None
        # 404 : l'identifiant ou le code-barres n'existe pas, ce n'est pas une panne. Mémorisé aussi.
        if status == 404:
            self._cache_put(cache_key, None)
            return None
        if not response_is_ok(self, res, context=path):
            return None
        try:
            body = res.json()
        except Exception:
            return None
        self._cache_put(cache_key, body)
        # Une fiche lue par son UUID sert aussi l'appel par numéro, et inversement.
        if path.startswith("/series/") and not params and isinstance(body, dict):
            for alias in (body.get("hub_id"), body.get("public_n")):
                alias_path = f"/series/{alias}" if alias not in (None, "") else ""
                if alias_path and alias_path != path:
                    self._cache_put(self._cache_key(token, alias_path, None), body)
        return body

    # ------------------------------------------------------------ résolution

    def _by_external_id(
        self, session, headers, meta: Dict[str, Any], library_type: str, cancel=None
    ) -> Optional[str]:
        """`hub_id` d'une fiche trouvée par identifiant AniList puis MyAnimeList, du bon type."""
        for meta_key, provider in _EXTERNAL_IDS:
            value = _clean(meta.get(meta_key))
            if not _DIGITS_RE.fullmatch(value):
                continue
            logging.info(self.t("search_external").format(provider, value))
            hit = self._get_json(session, headers, f"/source/{provider}/{value}", cancel=cancel)
            if not isinstance(hit, dict):
                continue
            hub = hit.get("series_id") if hit.get("type") == "volume" else hit.get("hub_id")
            if not hub:
                continue
            if not _type_fits(hit.get("media_type"), library_type):
                logging.info(
                    self.t("wrong_type").format(provider, value, hit.get("media_type"), library_type)
                )
                continue
            return str(hub)
        return None

    def _resolve(
        self, session, headers, query: str, library_type: str, existing_metadata, cancel=None
    ) -> Tuple[Optional[str], float, str]:
        """`(hub_id, score, titre nettoyé)` : ISBN, puis identifiant externe (score 1.0), puis titre."""
        meta = existing_metadata if isinstance(existing_metadata, dict) else {}
        for isbn in library_hints(meta)["isbns"][:3]:
            logging.info(self.t("search_isbn").format(isbn))
            hit = self._get_json(session, headers, "/volumes/lookup", {"isbn": isbn}, cancel=cancel)
            parent = hit.get("parent_series") if isinstance(hit, dict) else None
            if isinstance(parent, dict) and parent.get("hub_id"):
                return str(parent["hub_id"]), 1.0, ""
        hub = self._by_external_id(session, headers, meta, library_type, cancel=cancel)
        if hub:
            return hub, 1.0, ""
        clean = clean_title(query, library_type=library_type) or (query or "").strip()
        if not clean:
            return None, -1.0, clean
        logging.info(self.t("search_title").format(clean))
        best_id, best_score = None, -1.0
        for item in self._search(session, headers, clean, library_type, cancel=cancel):
            light = self._light_candidate(item)
            if not light:
                continue
            score = score_candidate(light, clean, meta)
            if score > best_score:
                best_id, best_score = item["hub_id"], score
        return (str(best_id) if best_id else None), best_score, clean

    # ---------------------------------------------------------------- fetch

    def fetch(
        self,
        query: str,
        library_type: str = "Manga",
        is_id: bool = False,
        existing_metadata: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        api_key = self._api_key()
        if not api_key:
            return None

        headers = self._headers(api_key)
        session = requests.Session()

        try:
            if is_id:
                ref = self.normalize_ref(query)
                if not ref:
                    logging.warning(self.t("bad_ref").format(query))
                    return None
                logging.info(self.t("direct_id").format(ref))
                detail = self._get_json(session, headers, f"/series/{ref}")
                candidate = self._build_candidate(detail) if isinstance(detail, dict) else None
                return attach_match_score(candidate, 1.0) if candidate else None

            hub, score, clean = self._resolve(
                session, headers, query, library_type, existing_metadata
            )
            if not hub or score < get_match_accept_threshold():
                logging.info(self.t("no_match").format(clean or query, int(max(score, 0) * 100)))
                return None

            detail = self._get_json(session, headers, f"/series/{hub}")
            candidate = self._build_candidate(detail) if isinstance(detail, dict) else None
            if not candidate:
                return None
            logging.info(self.t("matched").format(candidate["title"], int(score * 100)))
            return attach_match_score(candidate, score)

        except Exception as e:  # noqa: BLE001 — un scraper ne doit jamais faire tomber l'enrichissement
            logging.error(self.t("err").format(e))
            return None
        finally:
            _close(session)

    def _search(
        self, session, headers: Dict[str, str], query: str, library_type: str, limit: int = 10, cancel=None
    ) -> List[dict]:
        params: Dict[str, Any] = {"q": query, "limit": limit}
        type_filter = _TYPE_FILTER.get(library_type)
        if type_filter:
            params["type"] = type_filter
        body = self._get_json(session, headers, "/series", params, cancel=cancel)
        items = body.get("items") if isinstance(body, dict) else None
        return [i for i in (items or []) if isinstance(i, dict) and i.get("hub_id")]

    # ------------------------------------------------------------ candidates

    @staticmethod
    def _cover_url(path: Any) -> Optional[str]:
        url = _clean(path)
        if not url:
            return None
        if url.startswith("/"):
            return f"{_SITE}{url}"
        return url if url.startswith("https://scrin.is/") else None

    @staticmethod
    def _is_adult(data: Any) -> bool:
        age = data.get("age_rating") if isinstance(data, dict) else None
        return isinstance(age, dict) and age.get("nsfw") is True

    @staticmethod
    def _age_rating(data: dict) -> Optional[str]:
        """`nsfw` → x18 ; sinon la bande d'âge (`_AGE_BANDS`) ; bande inconnue ou absente → None."""
        age = data.get("age_rating")
        if not isinstance(age, dict):
            return None
        if age.get("nsfw") is True:
            return "x18"
        return _AGE_BANDS.get(_clean(age.get("band")).lower())

    @classmethod
    def _safe_cover(cls, covers: Any) -> Optional[str]:
        """Première jaquette servie par Scrin.is qui n'est pas marquée adulte."""
        for cover in covers or []:
            if isinstance(cover, dict) and cover.get("nsfw") is not True:
                url = cls._cover_url(cover.get("cdn_url") or cover.get("url"))
                if url:
                    return url
        return None

    def _light_candidate(self, item: dict) -> Optional[dict]:
        """Candidat minimal bâti sur un élément de liste, juste assez pour le scorer."""
        title = _clean(item.get("title")) or _clean(item.get("title_localized"))
        if not title:
            return None
        alts = [t for t in (title, _clean(item.get("title_localized"))) if t]
        light: Dict[str, Any] = {
            "title": title,
            "alternative_titles": list(dict.fromkeys(alts)),
            "year": item.get("started_year"),
            "publisher": item.get("publisher"),
            "staff": [],
        }
        return light

    def _build_candidate(self, data: dict) -> Optional[dict]:
        if not isinstance(data, dict):
            return None

        titles = data.get("titles") or {}
        primary = _clean(titles.get("primary")) or _clean(titles.get("localized_primary"))
        alt_titles: List[str] = []
        for entry in titles.get("all") or []:
            text = _clean(entry.get("title")) if isinstance(entry, dict) else ""
            if text and text not in alt_titles:
                alt_titles.append(text)
        if primary and primary not in alt_titles:
            alt_titles.insert(0, primary)
        if not primary and alt_titles:
            primary = alt_titles[0]
        if not primary:
            return None

        taxonomy = data.get("taxonomy") or {}

        def _labels(key: str) -> List[str]:
            out = []
            for term in taxonomy.get(key) or []:
                label = _clean(term.get("label")) if isinstance(term, dict) else ""
                if label and label not in out:
                    out.append(label)
            return out

        genres = _labels("genres")
        tags = _labels("tags")

        staff = []
        seen = set()
        for credit in data.get("credits") or []:
            if not isinstance(credit, dict):
                continue
            name = _clean(credit.get("name"))
            role = _clean(credit.get("role")).lower()
            kind = "Story" if role in _STORY_ROLES else "Art" if role in _ART_ROLES else None
            if name and kind and (kind, name) not in seen:
                seen.add((kind, name))
                staff.append({"role": kind, "node": {"name": {"full": name}}})

        summary = ""
        for pick in [data.get("summary")] + list(data.get("summaries") or []):
            if isinstance(pick, dict) and _clean(pick.get("text")):
                summary = _clean(pick.get("text"))
                break

        # Série adulte : aucune jaquette automatique, l'utilisateur choisit lui-même (`fetch_covers`).
        cover_url = None if self._is_adult(data) else self._safe_cover(data.get("covers"))

        dates = data.get("dates") or {}
        year = dates.get("started_year")
        year = year if isinstance(year, int) else None

        publication = data.get("publication") or {}
        ids = data.get("ids") or {}
        public_n = data.get("public_n")

        candidate: Dict[str, Any] = {
            "title": primary,
            "alternative_titles": alt_titles,
            "summary": summary,
            "cover_url": cover_url,
            "genres": genres[: get_max_genres()],
            "tags": tags[: get_max_tags()],
            "year": year,
            "status": _STATUS_MAP.get(_clean(data.get("status")).lower()),
            "staff": staff,
            "characters": [
                {"name": c["name"], "role": c.get("role")}
                for c in data.get("characters") or []
                if isinstance(c, dict) and _clean(c.get("name"))
            ],
            "publisher": _clean(publication.get("publisher")) or None,
            "format": "webtoon"
            if _clean(data.get("format")).lower() == "webtoon"
            else _FORMAT_MAP.get(_clean(data.get("type")).lower()),
            "url": f"{_SITE}/series/{public_n}" if public_n else None,
            "anilist_id": _clean(ids.get("anilist")) or None,
            "mal_id": _clean(ids.get("mal") or ids.get("myanimelist")) or None,
            "scrinis_id": str(public_n) if public_n else None,
        }

        age_rating = self._age_rating(data)
        if age_rating:
            candidate["age_rating"] = age_rating

        # Plusieurs éditions : le premier tome listé peut être celui d'une intégrale
        # ou d'un ebook. Mieux vaut aucun ISBN qu'un ISBN d'une autre édition.
        if len(data.get("editions") or []) <= 1:
            isbn = self._first_isbn(data.get("volumes"))
            if isbn:
                candidate["isbn"] = isbn
        return candidate

    @staticmethod
    def _first_isbn(volumes: Any) -> Optional[str]:
        for vol in volumes or []:
            if isinstance(vol, dict) and vol.get("isbn_13"):
                digits = re.sub(r"\D", "", str(vol["isbn_13"]))
                if digits:
                    return digits
        return None

    # -------------------------------------------------------------- volumes

    @staticmethod
    def _volume_number(n: Any) -> Optional[str]:
        try:
            value = float(n)
        except (TypeError, ValueError):
            return None
        return str(int(value)) if value == int(value) else str(value)

    def _volume_payload(self, vol: dict, series_ref: str, adult: bool = False) -> Dict[str, str]:
        summary = ""
        for pick in [vol.get("summary")] + list(vol.get("summaries") or []):
            if isinstance(pick, dict) and _clean(pick.get("text")):
                summary = _clean(pick.get("text"))
                break
        # Série adulte : aucune jaquette de tome non plus (revue humaine côté utilisateur).
        cover = "" if adult else (self._safe_cover(vol.get("covers")) or "")
        isbn = _isbn_digits(vol.get("isbn_13"))
        payload = {
            "provider_ref": f"{_SITE}/volumes/{vol['public_n']}" if vol.get("public_n") else series_ref,
            "title": _clean(vol.get("title")),
            "summary": summary,
            "release_date": _clean(vol.get("released_on")),
            "isbn": isbn if len(isbn) == 13 else "",
            "cover_url": cover,
        }
        return {k: v for k, v in payload.items() if v}

    def _resolve_series_id(
        self, session, headers, query, library_type, series_id, existing_metadata, cancel=None
    ) -> Optional[str]:
        if series_id:
            ref = self.normalize_ref(series_id)
            if not ref:
                logging.warning(self.t("bad_ref").format(series_id))
            return ref
        hub, score, _ = self._resolve(
            session, headers, query, library_type, existing_metadata, cancel=cancel
        )
        return hub if hub and score >= get_match_accept_threshold() else None

    def _edition_detail(
        self, session, headers, ref: str, edition: dict, cache: dict, cancel=None
    ) -> Optional[dict]:
        """Fiche série restreinte à un groupe d'édition (une requête, mémorisée)."""
        key = edition_key(edition)
        if key not in cache:
            # `edition_lang` restreint aussi la langue : un groupe `standard`/`print` mêle sinon fr et en.
            params = {
                api: edition[k]
                for api, k in (("edition", "edition"), ("medium", "medium"), ("edition_lang", "lang"))
                if edition.get(k)
            }
            body = self._get_json(session, headers, f"/series/{ref}", params, cancel=cancel)
            cache[key] = body if isinstance(body, dict) else None
        return cache[key]

    @staticmethod
    def _group_volumes(detail: Optional[dict], lang: str) -> List[dict]:
        """Tomes du groupe : `edition`/`medium` filtrent côté site, pas la langue."""
        out = []
        for vol in (detail or {}).get("volumes") or []:
            if not isinstance(vol, dict) or vol.get("kind", "volume") != "volume":
                continue
            if lang and _clean(vol.get("lang")).lower() not in ("", lang):
                continue
            out.append(vol)
        return out

    @staticmethod
    def _first_year(volumes: List[dict]) -> Optional[int]:
        years = []
        for vol in volumes:
            try:
                years.append(int(str(vol.get("released_on") or "")[:4]))
            except ValueError:
                continue
        return min(years) if years else None

    def _anchor_edition(
        self, session, headers, detail: dict, editions: List[dict], hints, cancel=None
    ) -> Optional[dict]:
        """Le groupe d'un ISBN de la bibliothèque, quand Scrin.is connaît ce tome."""
        # Comparé aux identifiants de la fiche chargée, pas au ref saisi (URL, UUID ou numéro).
        own = {_clean(detail.get("hub_id")).lower(), _clean(detail.get("public_n")).lower()} - {""}
        for isbn in hints["isbns"][:3]:
            hit = self._get_json(session, headers, "/volumes/lookup", {"isbn": isbn}, cancel=cancel)
            volume = hit.get("volume") if isinstance(hit, dict) else None
            parent = hit.get("parent_series") if isinstance(hit, dict) else None
            if not isinstance(volume, dict):
                continue
            theirs = (
                {_clean(parent.get("hub_id")).lower(), _clean(parent.get("public_n")).lower()} - {""}
                if isinstance(parent, dict)
                else set()
            )
            if not own or not theirs or not (own & theirs):
                continue  # ISBN d'une autre série (ou série inconnue) : aucun indice sur celle-ci
            want = tuple(_clean(volume.get(k)).lower() for k in ("edition", "medium", "lang"))
            for edition in editions:
                if edition_key(edition) == want:
                    return edition
        return None

    def choose_edition(
        self, session, headers, ref: str, detail: dict, hints: Dict[str, Any], cache: dict, cancel=None
    ) -> Optional[dict]:
        """Le groupe d'édition à indexer, ou None quand la série n'en a pas d'inventaire."""
        editions = [e for e in detail.get("editions") or [] if isinstance(e, dict)]
        if len(editions) <= 1:
            return editions[0] if editions else None
        anchor = self._anchor_edition(session, headers, detail, editions, hints, cancel=cancel)
        if anchor:
            return anchor
        ranked = rank_editions(editions, hints)
        fine = bool(hints["year"] or hints["isbns"])
        window = _EDITION_TIE_WITH_HINT if fine else _EDITION_TIE
        close = [(sc, e) for sc, e in ranked if ranked[0][0] - sc < window][:3]
        if len(close) > 1 and fine:
            best, best_total = close[0][1], float("-inf")
            for prior, edition in close:
                vols = self._group_volumes(
                    self._edition_detail(session, headers, ref, edition, cache, cancel=cancel),
                    _clean(edition.get("lang")).lower(),
                )
                bonus = 0.0
                if any(_isbn_digits(v.get("isbn_13")) in hints["isbns"] for v in vols if v.get("isbn_13")):
                    bonus += 100.0
                first = self._first_year(vols)
                if hints["year"] and first is not None and abs(first - hints["year"]) <= 1:
                    bonus += 25.0
                if prior + bonus > best_total:
                    best, best_total = edition, prior + bonus
            return best
        return ranked[0][1]

    @staticmethod
    def _pick_variant(candidates: List[dict], hints: Dict[str, Any]) -> dict:
        """Entre homonymes d'un même rang : l'ISBN possédé, puis l'année, puis le plus ancien."""
        def rank(vol: dict):
            isbn_hit = _isbn_digits(vol.get("isbn_13")) in hints["isbns"] if vol.get("isbn_13") else False
            try:
                year_hit = abs(int(str(vol.get("released_on"))[:4]) - hints["year"]) <= 1 if hints["year"] else False
            except ValueError:
                year_hit = False
            return (not isbn_hit, not year_hit, vol.get("variant") or 0)

        return sorted(candidates, key=rank)[0]

    def fetch_volume_index(
        self,
        query: str,
        library_type: str = "Manga",
        series_id: Optional[str] = None,
        existing_metadata: Optional[Dict[str, Any]] = None,
        wanted_numbers: Optional[Any] = None,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> Optional[Dict[str, Any]]:
        """`{numéro: payload}` pour l'édition que la bibliothèque possède (voir plus haut).

        Une requête pour la fiche, une pour l'édition retenue ; au plus trois de
        plus quand des groupes sont indiscernables et qu'un indice les départage.
        `wanted_numbers` (numéros normalisés par MetaKavita) restreint l'index rendu ;
        `should_cancel` est consulté avant chaque requête qui n'est pas en cache.
        """
        api_key = self._api_key()
        if not api_key:
            return None
        headers = self._headers(api_key)
        session = requests.Session()
        cancel = should_cancel if callable(should_cancel) else None
        try:
            ref = self._resolve_series_id(
                session, headers, query, library_type, series_id, existing_metadata, cancel=cancel
            )
            if not ref:
                return None
            detail = self._get_json(session, headers, f"/series/{ref}", cancel=cancel)
            if not isinstance(detail, dict):
                return None
            adult = self._is_adult(detail)
            hints = library_hints(existing_metadata)
            cache: dict = {}
            edition = self.choose_edition(session, headers, ref, detail, hints, cache, cancel=cancel)
            lang = _clean((edition or {}).get("lang")).lower()
            if edition and len(detail.get("editions") or []) > 1:
                restricted = self._edition_detail(session, headers, ref, edition, cache, cancel=cancel)
                if restricted is None and _cancelled(cancel):
                    return None  # annulé avant le groupe : la fiche entière mêlerait toutes les éditions
                detail = restricted or detail
            series_ref = f"{_SITE}/series/{detail.get('public_n') or ref}"
            wanted = None
            if wanted_numbers is not None:
                wanted = {self._volume_number(n) for n in wanted_numbers} - {None}
            by_number: Dict[str, List[dict]] = {}
            for vol in self._group_volumes(detail, lang):
                number = self._volume_number(vol.get("n"))
                if number is None or (wanted is not None and number not in wanted):
                    continue
                by_number.setdefault(number, []).append(vol)
            index: Dict[str, Any] = {}
            for number, candidates in by_number.items():
                payload = self._volume_payload(self._pick_variant(candidates, hints), series_ref, adult)
                if payload:
                    index[number] = payload
            return index or None
        except Exception as e:  # noqa: BLE001
            logging.error(self.t("volume_index_err").format(e))
            return None
        finally:
            _close(session)

    # --------------------------------------------------------------- covers

    def fetch_covers(self, query: str, library_type: str = "Manga") -> List[Dict[str, str]]:
        """Choix manuel des jaquettes : l'utilisateur voit ce qu'il prend, mais rien d'adulte d'office."""
        api_key = self._api_key(quiet=True)
        if not api_key:
            return []
        covers: List[Dict[str, str]] = []
        session = requests.Session()
        try:
            clean = clean_title(query, library_type=library_type)
            for item in self._search(session, self._headers(api_key), clean, library_type, limit=5):
                if item.get("nsfw") is True or self._is_adult(item):
                    continue
                url = self._cover_url(item.get("cover_url"))
                if url:
                    covers.append(
                        {
                            "provider": "Scrin.is",
                            "title": _clean(item.get("title")) or "Inconnu",
                            "url": url,
                        }
                    )
        except Exception as e:  # noqa: BLE001
            logging.error(self.t("covers_err").format(e))
        finally:
            _close(session)
        return covers[:5]
