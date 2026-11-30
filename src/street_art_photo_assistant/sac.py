"""Optional Street Art Cities public-data adapter."""

from __future__ import annotations

import base64
import csv
import hashlib
import json
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlencode, urljoin, urlparse

import requests
from PIL import Image

from . import __version__
from .clustering import haversine_m
from .matching import image_similarity
from .models import PhotoCluster

BASE_URL = "https://streetartcities.com"
MARKERS_URL = BASE_URL + "/data/cities/{city}/markers.json"
OAUTH_AUTHORIZE_URL = BASE_URL + "/api/oauth/authorize"
OAUTH_TOKEN_URL = BASE_URL + "/api/oauth/token"
COLLECTIONS_URL = BASE_URL + "/api/collections"
MARKERS_SEARCH_URL = BASE_URL + "/api/markers/search"
ARTISTS_URL = BASE_URL + "/api/artists"
MEDIA_UPLOAD_URL = BASE_URL + "/api/media/upload"
EDITS_URL = BASE_URL + "/api/edits"
EDITS_MINE_URL = EDITS_URL + "/mine"
CITY_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
# Bump when _normalize_marker's output shape changes, so an incremental
# refresh discards an older cached snapshot instead of permanently keeping
# markers that are missing newer fields (e.g. artist_name).
MARKER_SCHEMA_VERSION = 2
# Safety bound on how many images of one marker visual matching will ever
# download and compare when "compare all marker images" is enabled.
MAX_COMPARISON_IMAGES_PER_MARKER = 6
USER_AGENT = (
    f"StreetArtPhotoAssistant/{__version__} "
    "(local desktop application; public SAC adapter)"
)


class SACAuthorizationError(RuntimeError):
    """The Street Art Cities API rejected the current OAuth token."""


def _authorization_error(
    response: requests.Response | None,
    operation: str,
) -> SACAuthorizationError:
    detail = ""
    if response is not None:
        try:
            payload = response.json()
        except (requests.RequestException, ValueError):
            payload = None
        if isinstance(payload, dict):
            detail = str(payload.get("error") or "").strip()
    suffix = f": {detail}" if detail else ""
    return SACAuthorizationError(
        f"Street Art Cities rejected authorization for {operation}{suffix}"
    )


PROFILE_LIMITS = {"quick": 4, "balanced": 8, "thorough": 16}
ProgressCallback = Callable[[str, int, int, str], None]


def create_pkce_pair() -> tuple[str, str]:
    """Create one RFC 7636 verifier and S256 challenge."""

    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def oauth_authorization_url(
    *,
    client_id: str,
    redirect_uri: str,
    scope: str,
    state: str,
    code_challenge: str,
) -> str:
    """Build the SAC public-client authorization URL."""

    if not all((client_id, redirect_uri, scope, state, code_challenge)):
        raise ValueError("Complete OAuth authorization parameters are required")
    return OAUTH_AUTHORIZE_URL + "?" + urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    })


def exchange_pkce_code(
    *,
    client_id: str,
    redirect_uri: str,
    code: str,
    code_verifier: str,
    timeout_seconds: int = 30,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Exchange one authorization code without using a client secret."""

    client = session or requests.Session()
    try:
        response = client.post(
            OAUTH_TOKEN_URL,
            json={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "code_verifier": code_verifier,
            },
            headers={"User-Agent": USER_AGENT},
            timeout=timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        raise RuntimeError(
            f"Street Art Cities token exchange failed: {exc}"
        ) from exc
    if not isinstance(payload, dict) or not str(payload.get("access_token") or ""):
        raise ValueError("Street Art Cities returned no access token")
    if str(payload.get("token_type") or "Bearer").casefold() != "bearer":
        raise ValueError("Street Art Cities returned an unsupported token type")
    return payload


def fetch_collections(
    access_token: str,
    *,
    timeout_seconds: int = 30,
    session: requests.Session | None = None,
) -> Any:
    """Make the documented first authenticated API request."""

    if not access_token:
        raise ValueError("A Street Art Cities access token is required")
    client = session or requests.Session()
    try:
        response = client.get(
            COLLECTIONS_URL,
            headers={
                "Authorization": f"Bearer {access_token}",
                "User-Agent": USER_AGENT,
            },
            timeout=timeout_seconds,
        )
        response.raise_for_status()
        return response.json()
    except requests.RequestException as exc:
        raise RuntimeError(
            f"Street Art Cities collections request failed: {exc}"
        ) from exc


def request_media_upload(
    access_token: str,
    *,
    filename: str,
    content_type: str,
    timeout_seconds: int = 30,
    session: requests.Session | None = None,
) -> dict[str, str]:
    """Request one short-lived upload URL for an approved image."""

    if not access_token:
        raise ValueError("A Street Art Cities access token is required")
    if Path(filename).name != filename or not filename:
        raise ValueError("Image filename must be a plain filename")
    if content_type not in {"image/jpeg", "image/png"}:
        raise ValueError("Street Art Cities accepts JPEG or PNG images")
    client = session or requests.Session()
    try:
        response = client.get(
            MEDIA_UPLOAD_URL,
            params={"filename": filename, "contentType": content_type},
            headers={
                "Authorization": "Bearer " + access_token,
                "User-Agent": USER_AGENT,
            },
            timeout=timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        if getattr(getattr(exc, "response", None), "status_code", None) == 401:
            raise _authorization_error(
                getattr(exc, "response", None),
                "the media upload",
            ) from exc
        raise RuntimeError(
            f"Street Art Cities upload-link request failed: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise ValueError("Street Art Cities returned an invalid upload link")
    result = {
        key: str(payload.get(key) or "")
        for key in ("key", "url", "publicUrl")
    }
    if (
        not all(result.values())
        or not result["url"].startswith("https://")
        or not result["publicUrl"].startswith(
            "https://streetartcities.com/media/"
        )
    ):
        raise ValueError("Street Art Cities returned an invalid upload link")
    return result


def upload_media_file(
    path: Path,
    upload_url: str,
    *,
    content_type: str,
    maximum_bytes: int = 25_000_000,
    timeout_seconds: int = 120,
    session: requests.Session | None = None,
) -> None:
    """Upload one unchanged local image to a SAC presigned URL."""

    if not path.is_file():
        raise ValueError(f"Image does not exist: {path}")
    if path.stat().st_size > maximum_bytes:
        raise ValueError("Street Art Cities images must be at most 25 MB")
    parsed = urlparse(upload_url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("Street Art Cities returned an invalid upload URL")
    if content_type not in {"image/jpeg", "image/png"}:
        raise ValueError("Street Art Cities accepts JPEG or PNG images")
    client = session or requests.Session()
    try:
        with path.open("rb") as stream:
            response = client.put(
                upload_url,
                data=stream,
                headers={"Content-Type": content_type},
                timeout=timeout_seconds,
            )
            response.raise_for_status()
    except requests.RequestException as exc:
        raise RuntimeError(
            f"Street Art Cities image upload failed: {exc}"
        ) from exc


def submit_marker_creation(
    access_token: str,
    actions: dict[str, Any],
    *,
    edit_comment: str = "",
    timeout_seconds: int = 30,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Submit one new-marker suggestion to the official Edits API."""

    if not access_token:
        raise ValueError("A Street Art Cities access token is required")
    if not actions:
        raise ValueError("Marker creation actions are required")
    body: dict[str, Any] = {
        "entityType": "marker",
        "actions": actions,
    }
    if edit_comment.strip():
        body["editComment"] = edit_comment.strip()
    client = session or requests.Session()
    try:
        response = client.post(
            EDITS_URL,
            json=body,
            headers={
                "Authorization": "Bearer " + access_token,
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
            },
            timeout=timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        if getattr(getattr(exc, "response", None), "status_code", None) == 401:
            raise _authorization_error(
                getattr(exc, "response", None),
                "the marker proposal",
            ) from exc
        raise RuntimeError(
            f"Street Art Cities marker proposal failed: {exc}"
        ) from exc
    edit = payload.get("edit") if isinstance(payload, dict) else None
    if (
        not isinstance(edit, dict)
        or not str(edit.get("id") or "")
        or not str(edit.get("reviewUrl") or "").startswith(
            "https://streetartcities.com/community/review-queue/"
        )
    ):
        raise ValueError("Street Art Cities returned an invalid edit receipt")
    return edit


def _incremental_cursor(path: Path) -> tuple[str, list[dict[str, Any]]] | None:
    """Return the cursor and cached markers usable for an incremental sync."""

    if not path.is_file():
        return None
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(cached, dict):
        return None
    if cached.get("source") != "oauth-markers-api":
        return None
    if cached.get("marker_schema_version") != MARKER_SCHEMA_VERSION:
        return None
    markers = cached.get("markers")
    cursor = str(cached.get("synced_at") or "").strip()
    if not cursor or not isinstance(markers, list):
        return None
    return cursor, [marker for marker in markers if isinstance(marker, dict)]


def _merge_markers(
    previous: list[dict[str, Any]], changed: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Apply changed markers onto the previous snapshot, keeping order."""

    merged: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for marker in previous:
        marker_id = str(marker.get("marker_id") or "")
        if not marker_id or marker_id in merged:
            continue
        merged[marker_id] = marker
        order.append(marker_id)
    for marker in changed:
        marker_id = str(marker.get("marker_id") or "")
        if not marker_id:
            continue
        if marker_id not in merged:
            order.append(marker_id)
        merged[marker_id] = marker
    return [merged[marker_id] for marker_id in order]


def fetch_my_edits(
    access_token: str,
    *,
    edit_ids: Iterable[str] = (),
    timeout_seconds: int = 30,
    session: requests.Session | None = None,
) -> list[dict[str, Any]]:
    """Return edits submitted by the connected user, optionally by ID."""

    if not access_token:
        raise ValueError("A Street Art Cities access token is required")
    identifiers = list(dict.fromkeys(
        str(identifier).strip()
        for identifier in edit_ids
        if str(identifier).strip()
    ))
    batches = [
        identifiers[index:index + 100]
        for index in range(0, len(identifiers), 100)
    ] or [[]]
    client = session or requests.Session()
    edits: list[dict[str, Any]] = []
    for batch in batches:
        try:
            response = client.get(
                EDITS_MINE_URL,
                params={"ids": ",".join(batch)} if batch else None,
                headers={
                    "Authorization": "Bearer " + access_token,
                    "User-Agent": USER_AGENT,
                },
                timeout=timeout_seconds,
            )
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            if getattr(getattr(exc, "response", None), "status_code", None) == 401:
                raise _authorization_error(
                    getattr(exc, "response", None),
                    "submitted edit status",
                ) from exc
            raise RuntimeError(
                f"Street Art Cities submitted-edits request failed: {exc}"
            ) from exc
        batch_edits = payload.get("edits") if isinstance(payload, dict) else None
        if not isinstance(batch_edits, list) or any(
            not isinstance(edit, dict) for edit in batch_edits
        ):
            raise ValueError(
                "Street Art Cities returned invalid submitted edits"
            )
        edits.extend(batch_edits)
    return edits


def refresh_city_api(
    city: str,
    cache_directory: Path,
    *,
    access_token: str,
    timeout_seconds: int = 30,
    session: requests.Session | None = None,
    throttle: RequestThrottle | None = None,
    incremental: bool = False,
) -> dict[str, Any]:
    """Refresh one city through the authenticated paginated Markers API."""

    city = city.strip().lower()
    if not CITY_RE.fullmatch(city):
        raise ValueError("City must be a lowercase slug")
    if not access_token:
        raise ValueError("A Street Art Cities access token is required")
    client = session or requests.Session()
    cache_path = cache_directory / f"{city}.json"
    previous: list[dict[str, Any]] = []
    updated_since: str | None = None
    if incremental:
        resumable = _incremental_cursor(cache_path)
        if resumable is not None:
            updated_since, previous = resumable
    started_at = datetime.now(timezone.utc).isoformat()
    markers: list[dict[str, Any]] = []
    page = 1
    total: int | None = None
    while total is None or len(markers) < total:
        if throttle is not None:
            throttle.wait()
        params: dict[str, Any] = {
            "city": city,
            "type": "artwork",
            "status": "all",
            "sort": "oldest",
            "page": page,
            "perPage": 100,
        }
        if updated_since:
            params["updatedSince"] = updated_since
        try:
            response = client.get(
                MARKERS_SEARCH_URL,
                params=params,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "User-Agent": USER_AGENT,
                },
                timeout=timeout_seconds,
            )
            response.raise_for_status()
            raw = response.json()
        except requests.RequestException as exc:
            raise RuntimeError(
                f"Street Art Cities marker search failed: {exc}"
            ) from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
            raise ValueError(
                "Street Art Cities marker search returned no items list"
            )
        try:
            response_total = int(raw["total"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(
                "Street Art Cities marker search returned no valid total"
            ) from exc
        if total is None:
            total = response_total
        elif total != response_total:
            raise ValueError(
                "Street Art Cities marker total changed during pagination"
            )
        items = [
            _normalize_marker(item)
            for item in raw["items"]
            if isinstance(item, dict)
            and item.get("type") == "artwork"
            and item.get("id")
        ]
        markers.extend(items)
        if not raw["items"]:
            if len(markers) < total:
                raise ValueError(
                    "Street Art Cities marker pagination ended early"
                )
            break
        page += 1
    changed = len(markers)
    if updated_since:
        markers = _merge_markers(previous, markers)
    payload = {
        "version": 1,
        "marker_schema_version": MARKER_SCHEMA_VERSION,
        "city": city,
        "source": "oauth-markers-api",
        "refreshed_at": datetime.now(timezone.utc).isoformat(),
        "synced_at": started_at,
        "incremental": bool(updated_since),
        "changed_since_last_sync": changed if updated_since else None,
        "markers": markers,
    }
    _atomic_json(cache_path, payload)
    return payload


def _normalize_artist(item: dict[str, Any]) -> dict[str, Any]:
    alternatives = [
        str(title).strip()
        for title in (item.get("alternativeTitles") or [])
        if str(title).strip()
    ]
    return {
        "slug": str(item.get("id") or ""),
        "name": str(item.get("title") or ""),
        "alternative_names": alternatives,
        "country": item.get("country"),
        "artworks_count": item.get("artworksCount"),
        "url": urljoin(BASE_URL, str(item.get("href") or "")),
        "updated_at": item.get("updatedAt"),
    }


def parse_artist_profile(page: str, slug: str) -> dict[str, str]:
    """Read only the requested artist's structured profile, not footer links."""
    chunks = []
    for script in re.findall(r"<script\b[^>]*>(.*?)</script\s*>", page, re.S | re.I):
        match = re.fullmatch(r"\s*self\.__next_f\.push\((.*)\)\s*;?\s*", script, re.S)
        if match:
            payload = json.loads(match.group(1))
            if isinstance(payload, list) and len(payload) > 1 and isinstance(payload[1], str):
                chunks.append(payload[1])
    data = "".join(chunks)
    for match in re.finditer(r'"artist"\s*:\s*(\{)', data):
        artist, _ = json.JSONDecoder().raw_decode(data[match.start(1):])
        if artist.get("id") != slug or artist.get("type") != "Artist":
            continue
        handle = ""
        for link in artist.get("socialLinks") or []:
            if link.get("type") != "instagram":
                continue
            url = urlparse(link.get("url") or "")
            candidate = url.path.strip("/")
            if (url.scheme == "https"
                    and url.netloc.lower() in {"instagram.com", "www.instagram.com"}
                    and re.fullmatch(r"[A-Za-z0-9._]{1,30}", candidate)
                    and candidate.lower() not in {"p", "reel", "reels", "stories", "explore"}):
                handle = candidate
                break
        return {"slug": slug, "name": artist.get("title") or "", "instagram": handle}
    raise ValueError("SAC page has no matching artist profile")


def fetch_artist_profile(
    slug: str, *, session: requests.Session | None = None,
) -> dict[str, str]:
    """Fetch bounded public profile data without authentication or redirects."""
    if not CITY_RE.fullmatch(slug):
        raise ValueError("A valid SAC artist slug is required")
    client = session or requests.Session()
    try:
        with client.get(
            f"{BASE_URL}/artists/{slug}",
            headers={"User-Agent": USER_AGENT},
            timeout=10, stream=True, allow_redirects=False,
        ) as response:
            response.raise_for_status()
            if response.status_code != 200:
                raise RuntimeError("SAC artist profile did not return HTTP 200")
            content = bytearray()
            for chunk in response.iter_content(65536):
                content.extend(chunk)
                if len(content) > 4 * 1024 * 1024:
                    raise RuntimeError("SAC artist profile exceeds the size limit")
        return parse_artist_profile(content.decode("utf-8"), slug)
    except (requests.RequestException, ValueError) as exc:
        raise RuntimeError(f"SAC artist profile lookup failed: {exc}") from exc


def refresh_city_artists(
    city: str,
    cache_directory: Path,
    *,
    access_token: str,
    timeout_seconds: int = 30,
    session: requests.Session | None = None,
    throttle: RequestThrottle | None = None,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Refresh one city's artist catalogue through the Artists API."""

    city = city.strip().lower()
    if not CITY_RE.fullmatch(city):
        raise ValueError("City must be a lowercase slug")
    if not access_token:
        raise ValueError("A Street Art Cities access token is required")
    client = session or requests.Session()
    artists: list[dict[str, Any]] = []
    seen: set[str] = set()
    page = 1
    total: int | None = None
    while total is None or len(artists) < total:
        if throttle is not None:
            throttle.wait()
        try:
            response = client.get(
                ARTISTS_URL,
                params={
                    "city": city,
                    "sort": "oldest",
                    "page": page,
                    "perPage": 100,
                },
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "User-Agent": USER_AGENT,
                },
                timeout=timeout_seconds,
            )
            response.raise_for_status()
            raw = response.json()
        except requests.RequestException as exc:
            raise RuntimeError(
                f"Street Art Cities artist search failed: {exc}"
            ) from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
            raise ValueError(
                "Street Art Cities artist search returned no items list"
            )
        try:
            response_total = int(raw["total"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(
                "Street Art Cities artist search returned no valid total"
            ) from exc
        if total is None:
            total = response_total
        elif total != response_total:
            raise ValueError(
                "Street Art Cities artist total changed during pagination"
            )
        for item in raw["items"]:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            artist = _normalize_artist(item)
            if artist["slug"] in seen:
                continue
            seen.add(artist["slug"])
            artists.append(artist)
        if progress is not None:
            progress(
                "artists",
                len(artists),
                total,
                f"Read {len(artists)} of {total} Street Art Cities artists",
            )
        if not raw["items"]:
            if len(artists) < total:
                raise ValueError(
                    "Street Art Cities artist pagination ended early"
                )
            break
        page += 1
    payload = {
        "version": 1,
        "city": city,
        "source": "oauth-artists-api",
        "refreshed_at": datetime.now(timezone.utc).isoformat(),
        "artists": artists,
    }
    _atomic_json(cache_directory / f"{city}.artists.json", payload)
    return payload


@dataclass
class RequestThrottle:
    """Enforce a minimum interval between provider requests."""

    interval_seconds: float
    _last_request: float | None = field(default=None, init=False)

    def wait(self) -> None:
        if self.interval_seconds < 0:
            raise ValueError("Request interval cannot be negative")
        now = time.monotonic()
        if self._last_request is not None:
            remaining = self.interval_seconds - (now - self._last_request)
            if remaining > 0:
                time.sleep(remaining)
                now = time.monotonic()
        self._last_request = now


def _atomic_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(payload, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    os.replace(temporary, path)


def _normalize_marker(item: dict[str, Any]) -> dict[str, Any]:
    location = item.get("location") or {}
    images = item.get("images") or []
    image_urls = []
    for image in images:
        if not isinstance(image, dict):
            continue
        url = image.get("url") or (image.get("sizes") or {}).get("large")
        if url and url not in image_urls:
            image_urls.append(str(url))
    if not image_urls and item.get("thumbnail"):
        image_urls.append(str(item["thumbnail"]))
    artists = item.get("artists") or []
    first_artist = artists[0] if artists and isinstance(artists[0], dict) else {}
    artist_slug = str(first_artist.get("slug") or first_artist.get("id") or "")
    artist_name = str(first_artist.get("title") or "")
    latitude = item.get("lat")
    if latitude is None:
        latitude = location.get("lat")
    longitude = item.get("lng")
    if longitude is None:
        longitude = location.get("lng")
    address = item.get("address") or location.get("address")
    href = str(item.get("href") or "")
    return {
        "marker_id": str(item.get("id") or ""),
        "url": urljoin(BASE_URL, href),
        "title": item.get("title"),
        "artist": item.get("artistsString"),
        "artist_slug": artist_slug,
        "artist_name": artist_name,
        "latitude": latitude,
        "longitude": longitude,
        "address": address,
        "image_url": image_urls[0] if image_urls else None,
        "image_urls": image_urls,
        "status": item.get("status"),
    }


def refresh_city(
    city: str,
    cache_directory: Path,
    *,
    timeout_seconds: int = 90,
    session: requests.Session | None = None,
    throttle: RequestThrottle | None = None,
) -> dict[str, Any]:
    """Refresh one complete city marker cache with a single bounded request."""

    city = city.strip().lower()
    if not CITY_RE.fullmatch(city):
        raise ValueError("City must be a lowercase slug")
    client = session or requests.Session()
    if throttle is not None:
        throttle.wait()
    response = client.get(
        MARKERS_URL.format(city=city),
        headers={"User-Agent": USER_AGENT},
        timeout=timeout_seconds,
    )
    response.raise_for_status()
    raw = response.json()
    items = raw.get("items") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ValueError("Street Art Cities marker response has no items list")
    markers = [
        _normalize_marker(item)
        for item in items
        if isinstance(item, dict)
        and item.get("type") == "artwork"
        and item.get("id")
    ]
    payload = {
        "version": 1,
        "marker_schema_version": MARKER_SCHEMA_VERSION,
        "city": city,
        "source": "public-city-endpoint",
        "refreshed_at": datetime.now(timezone.utc).isoformat(),
        "markers": markers,
    }
    _atomic_json(cache_directory / f"{city}.json", payload)
    return payload


def cached_cities(cache_directory: Path) -> list[str]:
    """List valid locally cached city slugs."""

    if not cache_directory.is_dir():
        return []
    return sorted(
        path.stem
        for path in cache_directory.glob("*.json")
        if CITY_RE.fullmatch(path.stem)
    )


def load_artist_mapping(
    path: Path,
    overlays: Iterable[Path] = (),
) -> dict[str, str]:
    """Load a primary artist mapping followed by optional local overlays."""

    mapping: dict[str, str] = {}
    for index, source in enumerate((path, *overlays)):
        if not source.is_file():
            if index == 0:
                raise ValueError(f"Artist mapping does not exist: {source}")
            continue
        with source.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream, delimiter=";"):
                tag = str(row.get("tag") or "").strip()
                slug = str(row.get("streetartcities_slug") or "").strip()
                if tag and slug:
                    mapping.setdefault(tag.casefold(), slug)
    return mapping


def nearby_candidates(
    cluster: PhotoCluster,
    markers: Iterable[dict[str, Any]],
    *,
    radius_m: float,
    artist_slug: str = "",
    artist_tag: str = "",
) -> list[dict[str, Any]]:
    """Return nearby marker evidence without downloading images."""

    if cluster.latitude is None or cluster.longitude is None:
        return []
    candidates = []
    for marker in markers:
        latitude = marker.get("latitude")
        longitude = marker.get("longitude")
        if latitude is None or longitude is None:
            continue
        distance = haversine_m(
            cluster.latitude,
            cluster.longitude,
            float(latitude),
            float(longitude),
        )
        if distance <= radius_m:
            artist_names = {
                name.strip().casefold()
                for name in str(marker.get("artist") or "").split(",")
                if name.strip()
            }
            candidates.append({
                **marker,
                "distance_m": round(distance, 1),
                "tag_match": bool(
                    (
                        artist_slug
                        and marker.get("artist_slug") == artist_slug
                    )
                    or (
                        artist_tag
                        and artist_tag.casefold() in artist_names
                    )
                ),
            })
    return sorted(
        candidates,
        key=lambda marker: (
            not marker["tag_match"],
            marker["distance_m"],
            marker["marker_id"],
        ),
    )


def _reference_path(
    cache_directory: Path, marker_id: str, image_index: int = 0
) -> Path:
    safe_id = re.sub(r"[^A-Za-z0-9_-]+", "-", marker_id).strip("-")
    if not safe_id:
        raise ValueError("Marker has no cache-safe identifier")
    # Index 0 keeps the historical "<marker_id>.jpg" filename so existing
    # single-image caches stay valid without a forced re-download.
    suffix = f"-{image_index}" if image_index else ""
    return cache_directory / f"{safe_id}{suffix}.jpg"


def _marker_image_urls(marker: dict[str, Any]) -> list[str]:
    urls = marker.get("image_urls")
    if urls:
        return [str(url) for url in urls]
    single = marker.get("image_url")
    return [str(single)] if single else []


def cache_reference_image(
    marker: dict[str, Any],
    cache_directory: Path,
    *,
    timeout_seconds: int = 30,
    maximum_bytes: int = 20_000_000,
    session: requests.Session | None = None,
    throttle: RequestThrottle | None = None,
    image_index: int = 0,
) -> Path | None:
    """Cache one public marker image with scheme, type, and size limits."""

    urls = _marker_image_urls(marker)
    if image_index >= len(urls):
        return None
    image_url = urls[image_index]
    parsed = urlparse(image_url)
    if parsed.scheme != "https" or not parsed.netloc:
        return None
    path = _reference_path(
        cache_directory, str(marker["marker_id"]), image_index
    )
    if path.is_file() and path.stat().st_size:
        return path
    client = session or requests.Session()
    if throttle is not None:
        throttle.wait()
    response = client.get(
        image_url,
        headers={"User-Agent": USER_AGENT},
        timeout=timeout_seconds,
        stream=True,
    )
    response.raise_for_status()
    content_type = response.headers.get("Content-Type", "").casefold()
    if not content_type.startswith("image/"):
        raise ValueError("Street Art Cities reference response is not an image")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    size = 0
    try:
        with temporary.open("wb") as stream:
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                size += len(chunk)
                if size > maximum_bytes:
                    raise ValueError("Street Art Cities reference image is too large")
                stream.write(chunk)
        with Image.open(temporary) as image:
            image.verify()
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def cache_reference_images(
    marker: dict[str, Any],
    cache_directory: Path,
    *,
    maximum_images: int | None = None,
    timeout_seconds: int = 30,
    maximum_bytes: int = 20_000_000,
    session: requests.Session | None = None,
    throttle: RequestThrottle | None = None,
) -> list[Path]:
    """Cache every available marker image, skipping any single failure."""

    urls = _marker_image_urls(marker)
    if maximum_images is not None:
        urls = urls[:maximum_images]
    references = []
    for image_index in range(len(urls)):
        try:
            reference = cache_reference_image(
                marker,
                cache_directory,
                timeout_seconds=timeout_seconds,
                maximum_bytes=maximum_bytes,
                session=session,
                throttle=throttle,
                image_index=image_index,
            )
        except (requests.RequestException, OSError, ValueError):
            continue
        if reference is not None:
            references.append(reference)
    return references


def cache_city_images(
    markers: Iterable[dict[str, Any]],
    cache_directory: Path,
    *,
    session: requests.Session | None = None,
    throttle: RequestThrottle | None = None,
    progress: ProgressCallback | None = None,
) -> dict[str, int]:
    """Cache every available city marker image without failing the city run."""

    downloadable = [
        marker for marker in markers if marker.get("image_url")
    ]
    cached = 0
    failed = 0
    for index, marker in enumerate(downloadable, start=1):
        if progress is not None:
            progress(
                "sac-city-images",
                index,
                len(downloadable),
                f"Caching SAC city picture {index} of {len(downloadable)}",
            )
        try:
            reference = cache_reference_image(
                marker,
                cache_directory,
                session=session,
                throttle=throttle,
            )
            marker["cached_image"] = str(reference) if reference else None
            if reference:
                cached += 1
        except (requests.RequestException, OSError, ValueError) as exc:
            marker["cached_image"] = None
            marker["visual_error"] = str(exc)
            failed += 1
    return {
        "available": len(downloadable),
        "cached": cached,
        "failed": failed,
    }


def compare_clusters(
    clusters: Iterable[PhotoCluster],
    city_payload: dict[str, Any],
    *,
    artist_mapping_path: Path,
    artist_mapping_overlays: Iterable[Path] = (),
    reference_cache: Path,
    candidate_radius_m: float,
    visual_enabled: bool,
    profile: str,
    compare_all_marker_images: bool = False,
    session: requests.Session | None = None,
    throttle: RequestThrottle | None = None,
    progress: ProgressCallback | None = None,
) -> dict[str, dict[str, Any]]:
    """Produce bounded nearby SAC evidence for each local cluster."""

    if profile not in PROFILE_LIMITS:
        raise ValueError("Unknown visual matching profile")
    mapping = load_artist_mapping(
        artist_mapping_path,
        artist_mapping_overlays,
    )
    markers = city_payload["markers"]
    cluster_list = list(clusters)
    prepared = []
    for index, cluster in enumerate(cluster_list, start=1):
        slug = mapping.get(cluster.tag.casefold(), "")
        candidates = nearby_candidates(
            cluster,
            markers,
            radius_m=candidate_radius_m,
            artist_slug=slug,
            artist_tag=cluster.tag,
        )[:PROFILE_LIMITS[profile]]
        prepared.append((cluster, slug, candidates))
        if progress is not None:
            progress(
                "sac-matching",
                index,
                len(cluster_list),
                f"Gathered nearby SAC candidates for cluster {index}",
            )
    image_total = (
        sum(
            len(candidates)
            for cluster, _slug, candidates in prepared
            if cluster.photos
        )
        if visual_enabled else 0
    )
    image_current = 0
    results = {}
    for cluster, slug, candidates in prepared:
        if visual_enabled and cluster.photos:
            for candidate in candidates:
                image_current += 1
                if progress is not None:
                    progress(
                        "sac-images",
                        image_current,
                        image_total,
                        (
                            f"Checking SAC reference image {image_current} "
                            f"of {image_total}"
                        ),
                    )
                best_reference = None
                best_similarity = None
                try:
                    if compare_all_marker_images:
                        references = cache_reference_images(
                            candidate,
                            reference_cache,
                            maximum_images=MAX_COMPARISON_IMAGES_PER_MARKER,
                            session=session,
                            throttle=throttle,
                        )
                    else:
                        cached = candidate.get("cached_image")
                        single = (
                            Path(str(cached))
                            if cached and Path(str(cached)).is_file()
                            else cache_reference_image(
                                candidate,
                                reference_cache,
                                session=session,
                                throttle=throttle,
                            )
                        )
                        references = [single] if single else []
                    for reference in references:
                        try:
                            similarity = image_similarity(
                                cluster.photos[0].path, reference
                            )
                        except (OSError, ValueError) as exc:
                            candidate["visual_error"] = str(exc)
                            continue
                        if similarity is not None and (
                            best_similarity is None
                            or similarity > best_similarity
                        ):
                            best_similarity = similarity
                            best_reference = reference
                except (requests.RequestException, OSError, ValueError) as exc:
                    candidate["visual_error"] = str(exc)
                candidate["cached_image"] = (
                    str(best_reference) if best_reference else None
                )
                candidate["visual_similarity"] = best_similarity
        best = candidates[0] if candidates else None
        verified = [
            candidate
            for candidate in candidates
            if candidate.get("visual_similarity") is not None
            and candidate["visual_similarity"] >= 0.08
        ]
        if verified:
            status = "likely-present"
            recommendation = "Review the matching Street Art Cities marker"
        elif best and best["tag_match"]:
            status = "review"
            recommendation = "Review nearby same-artist marker"
        elif best:
            status = "review"
            recommendation = "Review nearby marker"
        else:
            status = "likely-new"
            recommendation = "No nearby Street Art Cities marker found"
        results[cluster.id] = {
            "city": city_payload["city"],
            "marker_source": city_payload.get(
                "source", "public-city-endpoint"
            ),
            "status": status,
            "recommendation": recommendation,
            "artist_slug": slug or None,
            "candidates": candidates,
        }
    return results
