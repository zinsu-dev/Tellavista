"""Provider adapters: turn a provider's API or feed into `NormalizedGig` objects.

    fetch_gigs()        -> raw items (one HTTP call or a few pages, server-side)
    normalize_gig(raw)  -> NormalizedGig, or None to skip it (not a gig, not open
                           to Nigerian students, no safe application link...)
    get_status(ids)     -> {source_gig_id: OPEN | CLOSED | UNKNOWN} for gigs missing
                           from this fetch. Only providers with a status endpoint
                           answer anything but UNKNOWN.

Adding a source = subclass `ProviderAdapter`, set `key`, add it to `ADAPTERS`, then
create a provider in ops with that adapter. A provider whose terms do not permit
redistribution is never added: there is deliberately no HTML scraper.

Credentials: `GigProvider.credentials_env` names an environment variable; the key
is read at sync time and never stored in the database or sent to a client.

Every request is http(s) only, does not follow redirects, is size-capped and is
refused when the host resolves to a private, loopback or link-local address, so
a provider row cannot be used to reach internal services.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse

import httpx

from app.models.gigs import GigProvider
from app.services.gigs import core

logger = logging.getLogger(__name__)

USER_AGENT = "NelavistaGigSync/2.0 (+https://nelavista.com)"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
HTTP_TIMEOUT = 20.0


class ProviderError(Exception):
    """A fetch failed (network, HTTP status, bad payload). The sync records it and
    keeps every existing gig as it was."""


@dataclass
class NormalizedGig:
    source_gig_id: str
    title: str
    organization: str
    application_url: str
    source_url: str | None = None
    description: str | None = None
    summary: str | None = None
    requirements: str | None = None
    eligibility: str | None = None
    category: str = "other"
    skills: list[str] = field(default_factory=list)
    pay_min: int | None = None
    pay_max: int | None = None
    currency: str | None = None
    pay_type: str = "not_stated"
    pay_text: str | None = None
    work_type: str | None = None
    location_type: str = "remote"
    location: str | None = None
    posted_at: datetime | None = None
    deadline: date | None = None
    status: str = "OPEN"  # what the source says now: OPEN | CLOSED | UNKNOWN
    organization_logo_url: str | None = None
    external_reference: str | None = None
    raw: Any = None

    def as_fields(self) -> dict[str, Any]:
        data = asdict(self)
        for key in ("raw", "status", "source_gig_id"):
            data.pop(key, None)
        return data


# ---------------------------------------------------------------- network safety


def is_public_host(url: str) -> bool:
    """True when `url` is http(s) and every address its host resolves to is public."""
    if not core.safe_external_url(url):
        return False
    host = urlparse(url).hostname or ""
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError, OSError):
        return False
    if not infos:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified):
            return False
    return True


# ---------------------------------------------------------------- parsing helpers


def parse_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, int | float):
        try:
            return datetime.fromtimestamp(value / 1000 if value > 10**11 else value, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    dt: datetime | None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        dt = None
        try:
            dt = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            dt = None
        if dt is None:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
                try:
                    dt = datetime.strptime(text[:19], fmt)
                    break
                except ValueError:
                    continue
    if dt is None:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def parse_date(value: Any) -> date | None:
    dt = parse_datetime(value)
    return dt.date() if dt else None


def parse_amount(value: Any) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return int(value) if value > 0 else None
    text = str(value).lower().replace(",", "").strip()
    m = re.search(r"(\d+(?:\.\d+)?)\s*([km])?", text)
    if not m:
        return None
    n = float(m.group(1)) * {"k": 1000, "m": 1_000_000}.get(m.group(2) or "", 1)
    return int(n) if 0 < n < 2_000_000_000 else None


PERIOD_MAP = {
    "hour": "hourly", "hourly": "hourly", "hr": "hourly", "day": "daily", "daily": "daily", "week": "weekly",
    "weekly": "weekly", "month": "monthly", "monthly": "monthly", "year": "yearly", "yearly": "yearly",
    "annual": "yearly", "annually": "yearly", "project": "fixed", "fixed": "fixed", "task": "per_task",
}

WORK_TYPE_MAP = {
    "contract": "contract", "contractor": "contract", "freelance": "freelance", "freelancer": "freelance",
    "part-time": "part_time", "part_time": "part_time", "part time": "part_time", "full-time": "full_time",
    "full_time": "full_time", "full time": "full_time", "internship": "internship", "intern": "internship",
    "temporary": "project", "temp": "project", "project": "project", "gig": "project", "one-off": "project",
}


def as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list | tuple):
        return [str(v) for v in value if v not in (None, "")]
    return [s.strip() for s in str(value).split(",") if s.strip()]


def dig(obj: Any, path: str | None) -> Any:
    """dig({'a': {'b': [1]}}, 'a.b') -> [1]. Missing keys -> None."""
    if not path:
        return obj
    for part in str(path).split("."):
        if isinstance(obj, dict):
            obj = obj.get(part)
        elif isinstance(obj, list) and part.isdigit() and int(part) < len(obj):
            obj = obj[int(part)]
        else:
            return None
    return obj


def trim_raw(raw: Any, max_len: int = 4000) -> dict[str, Any] | None:
    """Keep a bounded copy of the provider's item for debugging, as JSON-safe data."""
    try:
        text = json.dumps(raw, default=str)
    except (TypeError, ValueError):
        return None
    if len(text) <= max_len:
        return {"item": json.loads(text)}
    return {"truncated": text[:max_len]}


# ---------------------------------------------------------------- base adapter


class ProviderAdapter:
    key = ""
    label = ""
    description = ""
    # The feed lists every gig the provider has open, so a gig missing from a
    # complete, non-empty fetch has closed. False for feeds of recent items only.
    absence_means_closed = False
    # Terms-driven floor on how often Nelavista may poll this provider.
    min_interval_minutes = 60
    syncable = True

    def __init__(self, provider: GigProvider, http: Any = None) -> None:
        self.provider = provider
        self.config: dict[str, Any] = dict(provider.config or {}) if provider else {}
        self.http = http

    # -- the three adapter operations
    def fetch_gigs(self) -> list[Any]:
        raise NotImplementedError

    def normalize_gig(self, raw: Any) -> NormalizedGig | None:
        raise NotImplementedError

    def get_status(self, source_gig_ids: list[str]) -> dict[str, str]:
        return {sid: "UNKNOWN" for sid in source_gig_ids}

    # -- shared helpers
    def credential(self) -> str | None:
        env = (self.provider.credentials_env or "").strip() if self.provider else ""
        return os.environ.get(env) if env else None

    def _client(self) -> Any:
        if self.http is None:
            self.http = httpx.Client(timeout=HTTP_TIMEOUT, follow_redirects=False)
        return self.http

    def request(self, url: str | None, params: dict[str, Any] | None = None,
                accept: str = "application/json") -> bytes:
        if not url or not is_public_host(url):
            raise ProviderError(
                f"Not called: the URL is not http(s), or its host is private or unresolvable: {url!r}"
            )
        headers = {"User-Agent": USER_AGENT, "Accept": accept}
        params = dict(params or {})
        key = self.credential()
        method = self.provider.auth_method if self.provider else "none"
        if method != "none" and not key:
            raise ProviderError(
                f"Missing credential: set the {self.provider.credentials_env or '?'} environment variable."
            )
        if method == "bearer":
            headers["Authorization"] = f"Bearer {key}"
        elif method == "api_key_header":
            headers[self.provider.auth_param or "X-API-Key"] = key or ""
        elif method == "query_param":
            params[self.provider.auth_param or "api_key"] = key
        try:
            resp = self._client().get(url, params=params, headers=headers, timeout=HTTP_TIMEOUT)
        except httpx.HTTPError as exc:
            raise ProviderError(f"Network error: {exc.__class__.__name__}") from exc
        if resp.status_code == 429:
            raise ProviderError(
                f"Rate limited by the provider (429). Retry-After: {resp.headers.get('Retry-After', '?')}"
            )
        if 300 <= resp.status_code < 400:
            raise ProviderError(f"Provider redirected (HTTP {resp.status_code}); update the URL.")
        if resp.status_code >= 400:
            raise ProviderError(f"Provider returned HTTP {resp.status_code}")
        body = resp.content
        if len(body) > MAX_RESPONSE_BYTES:
            raise ProviderError("Provider response is too large.")
        return body

    def request_json(self, url: str | None, params: dict[str, Any] | None = None) -> Any:
        body = self.request(url, params)
        try:
            return json.loads(body)
        except ValueError as exc:
            raise ProviderError("Provider response is not valid JSON.") from exc

    def nigeria_filter_skips(self, location: str | None, location_type: str) -> bool:
        """Skip gigs a Nigerian student plainly cannot take (e.g. 'USA only') unless
        the provider config turns this off. Unknown eligibility is kept."""
        if self.config.get("nigeria_eligible_only", True) is False:
            return False
        return core.open_to_nigeria(location, location_type) is False


# ---------------------------------------------------------------- Jobicy


class JobicyAdapter(ProviderAdapter):
    """Jobicy's public remote-jobs API (jobicy.com/api/jobs). Its fair-use terms
    allow showing listings elsewhere if Jobicy is credited and the canonical Jobicy
    job URL is kept; poll at most hourly. The feed covers recent jobs only, so a
    job missing from it is not necessarily closed: /status answers that."""

    key = "jobicy"
    label = "Jobicy remote jobs API"
    description = "Public JSON API. Credit Jobicy, keep the Jobicy job URL, poll at most hourly."
    absence_means_closed = False
    min_interval_minutes = 60
    DEFAULT_URL = "https://jobicy.com/api/jobs"
    # Gigs, not salaried jobs: by default only contract/freelance/part-time/
    # temporary/internship listings come in.
    DEFAULT_JOB_TYPES = ("contract", "freelance", "part-time", "part_time", "temporary", "internship")

    def _base(self) -> str:
        return (self.provider.api_base_url or self.DEFAULT_URL).rstrip("/")

    def fetch_gigs(self) -> list[Any]:
        params: dict[str, Any] = {"count": int(self.config.get("count", 100))}
        for k in ("industry", "geo", "tag"):
            if self.config.get(k):
                params[k] = self.config[k]
        items: list[Any] = []
        pages = max(1, min(int(self.config.get("max_pages", 1)), 5))
        for _ in range(pages):
            data = self.request_json(self._base(), params)
            jobs = data.get("jobs") if isinstance(data, dict) else None
            if not isinstance(jobs, list):
                raise ProviderError('Unexpected Jobicy response: no "jobs" list.')
            items.extend(jobs)
            nxt = data.get("nextCursor")
            if not (data.get("hasMore") and nxt):
                break
            params[self.config.get("cursor_param", "cursor")] = nxt
        return items

    def normalize_gig(self, raw: Any) -> NormalizedGig | None:
        if not isinstance(raw, dict):
            return None
        sid = raw.get("id")
        url = core.safe_external_url(raw.get("url"))
        title = core.clean_line(raw.get("jobTitle") or raw.get("title"), 200)
        org = core.clean_line(raw.get("companyName") or raw.get("company"), 150)
        if not sid or not url or not title or not org:
            return None
        job_types = [t.lower().strip() for t in as_list(raw.get("jobType"))]
        allowed = [t.lower() for t in self.config.get("job_types", self.DEFAULT_JOB_TYPES)]
        if allowed and job_types and not any(t in allowed for t in job_types):
            return None
        work_type = next((WORK_TYPE_MAP[t] for t in job_types if t in WORK_TYPE_MAP), None)
        location = core.clean_line(", ".join(as_list(raw.get("jobGeo"))), 200)
        if self.nigeria_filter_skips(location, "remote"):
            return None
        industries = [core.clean_line(i, 60) or "" for i in as_list(raw.get("jobIndustry"))]
        excerpt = core.html_to_text(raw.get("jobExcerpt"), 600)
        description = core.html_to_text(raw.get("jobDescription"))
        period = PERIOD_MAP.get(str(raw.get("salaryPeriod") or "").lower().strip())
        pay_min, pay_max = parse_amount(raw.get("salaryMin")), parse_amount(raw.get("salaryMax"))
        has_pay = bool(pay_min or pay_max)
        currency = str(raw.get("salaryCurrency") or "").upper()[:10] if has_pay else ""
        return NormalizedGig(
            source_gig_id=str(sid)[:120], title=title, organization=org,
            application_url=url, source_url=url,
            description=description, summary=core.summarize(excerpt or description),
            category=core.infer_category(" ".join(industries), title),
            skills=core.extract_skills(title, " ".join(industries), excerpt or ""),
            pay_min=pay_min, pay_max=pay_max,
            currency=currency if re.fullmatch(r"[A-Z]{3}", currency) else None,
            pay_type=(period or "yearly") if has_pay else "not_stated",
            work_type=work_type, location_type="remote", location=location,
            eligibility=(f"Open to candidates in: {location}" if location else None),
            posted_at=parse_datetime(raw.get("pubDate")),
            status="OPEN",  # it is in Jobicy's active feed right now
            organization_logo_url=core.safe_external_url(raw.get("companyLogo")),
            raw=raw,
        )

    def get_status(self, source_gig_ids: list[str]) -> dict[str, str]:
        out = {sid: "UNKNOWN" for sid in source_gig_ids}
        ids = list(source_gig_ids)
        url = self.config.get("status_url") or (self._base() + "/status")
        for i in range(0, len(ids), 100):
            batch = ids[i:i + 100]
            try:
                data = self.request_json(url, {"ids": ",".join(batch)})
            except ProviderError as exc:
                logger.warning("Jobicy status check failed: %s", exc)
                continue
            for sid, st in _iter_status_pairs(data):
                if sid in out:
                    out[sid] = {"active": "OPEN", "open": "OPEN", "closed": "CLOSED",
                                "expired": "CLOSED"}.get(st, "UNKNOWN")
        return out


def _iter_status_pairs(data: Any) -> Iterator[tuple[str, str]]:
    """Tolerant reader for a status response: {"jobs": [{"id":1,"status":"closed"}]},
    {"results": {...}}, {"statuses": {"1": "active"}} or a bare mapping."""
    container = data
    if isinstance(data, dict):
        for key in ("jobs", "results", "statuses", "data"):
            if key in data:
                container = data[key]
                break
    if isinstance(container, list):
        for row in container:
            if isinstance(row, dict) and row.get("id") is not None:
                yield str(row["id"]), str(row.get("status") or "").lower()
    elif isinstance(container, dict):
        for k, v in container.items():
            if isinstance(v, dict):
                v = v.get("status")
            if isinstance(v, str):
                yield str(k), v.lower()


# ---------------------------------------------------------------- generic JSON feed


class JsonFeedAdapter(ProviderAdapter):
    """Any provider or partner that offers a JSON API, configured without code.

    config example:
      {"items_path": "data.gigs", "absence_means_closed": true,
       "fields": {"source_gig_id": "id", "title": "title", "organization": "company.name",
                  "description": "description", "category": "category", "skills": "skills",
                  "pay_min": "budget.min", "pay_max": "budget.max", "currency": "budget.currency",
                  "pay_type": "budget.type", "pay_text": "budget.text", "work_type": "type",
                  "location": "location", "remote": "is_remote", "application_url": "apply_url",
                  "source_url": "url", "posted_at": "created_at", "deadline": "deadline",
                  "status": "status"},
       "status_map": {"open": "OPEN", "active": "OPEN", "closed": "CLOSED", "filled": "CLOSED"},
       "defaults": {"organization": "Acme", "category": "design", "currency": "NGN"}}
    """

    key = "json_feed"
    label = "Generic JSON API / feed"
    description = "Field-mapped JSON. For official provider APIs and direct partner feeds."
    min_interval_minutes = 30

    @property
    def absence_means_closed(self) -> bool:  # type: ignore[override]
        return bool(self.config.get("absence_means_closed", False))

    def fetch_gigs(self) -> list[Any]:
        data = self.request_json(self.provider.api_base_url, self.config.get("params") or {})
        items = dig(data, self.config.get("items_path")) if self.config.get("items_path") else data
        if not isinstance(items, list):
            raise ProviderError("items_path does not point at a list in the response.")
        return items

    def _get(self, raw: dict[str, Any], name: str) -> Any:
        path = (self.config.get("fields") or {}).get(name)
        value = dig(raw, path) if path else None
        if value in (None, ""):
            value = (self.config.get("defaults") or {}).get(name)
        return value

    def normalize_gig(self, raw: Any) -> NormalizedGig | None:
        if not isinstance(raw, dict):
            return None
        sid = self._get(raw, "source_gig_id")
        title = core.clean_line(self._get(raw, "title"), 200)
        org = core.clean_line(self._get(raw, "organization"), 150)
        app_url = core.safe_external_url(self._get(raw, "application_url"))
        src_url = core.safe_external_url(self._get(raw, "source_url")) or app_url
        if not sid or not title or not org or not app_url:
            return None
        raw_status = str(self._get(raw, "status") or "").lower().strip()
        status_map = {str(k).lower(): v for k, v in (self.config.get("status_map") or {}).items()}
        status = status_map.get(raw_status, "OPEN" if not raw_status else "UNKNOWN")
        remote_flag = self._get(raw, "remote")
        location = core.clean_line(self._get(raw, "location"), 200)
        if isinstance(remote_flag, bool):
            location_type = "remote" if remote_flag else "onsite"
        else:
            lt = str(self._get(raw, "location_type") or "").lower()
            location_type = lt if lt in core.LOCATION_TYPES else (
                "remote" if not location or "remote" in location.lower() else "onsite"
            )
        if self.nigeria_filter_skips(location, location_type):
            return None
        description = core.html_to_text(self._get(raw, "description"))
        category = str(self._get(raw, "category") or "").strip().lower().replace(" ", "_")
        if category not in core.CATEGORY_KEYS:
            category = core.infer_category(category, title)
        skills = core.clean_skills(as_list(self._get(raw, "skills"))) or core.extract_skills(
            title, description or ""
        )
        pay_min, pay_max = parse_amount(self._get(raw, "pay_min")), parse_amount(self._get(raw, "pay_max"))
        pay_type = PERIOD_MAP.get(str(self._get(raw, "pay_type") or "").lower())
        work_raw = str(self._get(raw, "work_type") or "").lower().strip()
        currency = str(self._get(raw, "currency") or "").upper()[:10]
        return NormalizedGig(
            source_gig_id=str(sid)[:120], title=title, organization=org,
            application_url=app_url, source_url=src_url, description=description,
            summary=core.summarize(core.html_to_text(self._get(raw, "summary"), 600) or description),
            requirements=core.html_to_text(self._get(raw, "requirements")),
            eligibility=core.html_to_text(self._get(raw, "eligibility"), 2000),
            category=category, skills=skills, pay_min=pay_min, pay_max=pay_max,
            currency=currency if re.fullmatch(r"[A-Z]{3}", currency) else None,
            pay_type=pay_type or ("fixed" if (pay_min or pay_max) else "not_stated"),
            pay_text=core.clean_line(self._get(raw, "pay_text"), 120),
            work_type=WORK_TYPE_MAP.get(work_raw), location_type=location_type, location=location,
            posted_at=parse_datetime(self._get(raw, "posted_at")),
            deadline=parse_date(self._get(raw, "deadline")),
            status=status, organization_logo_url=core.safe_external_url(self._get(raw, "logo_url")),
            external_reference=core.clean_line(self._get(raw, "external_reference"), 200),
            raw=raw,
        )


# ---------------------------------------------------------------- RSS / Atom


class RssFeedAdapter(ProviderAdapter):
    """An official RSS/Atom feed a provider publishes for reuse. Feeds usually carry
    only recent items, so absence never closes a gig by default."""

    key = "rss_feed"
    label = "Official RSS / Atom feed"
    description = "For providers that publish an official feed and permit its reuse."
    min_interval_minutes = 60

    @property
    def absence_means_closed(self) -> bool:  # type: ignore[override]
        return bool(self.config.get("absence_means_closed", False))

    def fetch_gigs(self) -> list[Any]:
        body = self.request(self.provider.api_base_url, accept="application/rss+xml, application/xml")
        return parse_feed(body)

    def normalize_gig(self, raw: Any) -> NormalizedGig | None:
        link = core.safe_external_url(raw.get("link"))
        title = core.clean_line(raw.get("title"), 200)
        org = core.clean_line(raw.get("author") or self.config.get("organization") or self.provider.name, 150)
        if not link or not title or not org:
            return None
        description = core.html_to_text(raw.get("description"))
        categories = " ".join(raw.get("categories") or [])
        configured = self.config.get("category")
        location_type = self.config.get("location_type", "remote")
        return NormalizedGig(
            source_gig_id=str(raw.get("guid") or link)[:120], title=title, organization=org,
            application_url=link, source_url=link, description=description,
            summary=core.summarize(description),
            category=(
                configured if configured in core.CATEGORY_KEYS else core.infer_category(categories, title)
            ),
            skills=core.extract_skills(title, categories),
            location_type=location_type if location_type in core.LOCATION_TYPES else "remote",
            location=core.clean_line(self.config.get("location"), 200),
            posted_at=parse_datetime(raw.get("published")), status="OPEN", raw=raw,
        )


def parse_feed(content: bytes) -> list[dict[str, Any]]:
    """RSS 2.0 or Atom -> [{title, link, guid, description, published, categories, author}].

    A DOCTYPE is refused outright: no feed needs one, and refusing it closes off
    entity-expansion and external-entity tricks without a third-party parser.
    """
    import xml.etree.ElementTree as ET  # noqa: N817 - the conventional alias

    if b"<!DOCTYPE" in content[:4096].upper() or b"<!ENTITY" in content.upper():
        raise ProviderError("Feed declares a DOCTYPE or entities; refused.")
    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        raise ProviderError("Feed is not valid XML.") from exc

    def local(tag: Any) -> str:
        return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""

    def text_of(el: Any, name: str) -> str | None:
        for child in el:
            if local(child.tag) == name:
                return (child.text or "").strip()
        return None

    items: list[dict[str, Any]] = []
    for el in root.iter():
        kind = local(el.tag)
        if kind not in ("item", "entry"):
            continue
        link = text_of(el, "link")
        if kind == "entry" or not link:
            for child in el:
                if local(child.tag) == "link" and child.get("href"):
                    link = child.get("href")
                    break
        items.append({
            "title": text_of(el, "title"),
            "link": link,
            "guid": text_of(el, "guid") or text_of(el, "id"),
            "description": text_of(el, "description") or text_of(el, "summary") or text_of(el, "content"),
            "published": text_of(el, "pubDate") or text_of(el, "published") or text_of(el, "updated"),
            "categories": [(c.text or c.get("term") or "").strip() for c in el if local(c.tag) == "category"],
            "author": text_of(el, "creator") or text_of(el, "author"),
        })
    return items


class ManualAdapter(ProviderAdapter):
    """Gigs ops adds by hand (Nelavista, partners such as Naijalancers). No sync."""

    key = "manual"
    label = "Manual (added by Nelavista ops)"
    description = "No sync. Ops adds these gigs and re-verifies them every 14 days."
    syncable = False

    def fetch_gigs(self) -> list[Any]:
        return []

    def normalize_gig(self, raw: Any) -> NormalizedGig | None:
        return None


ADAPTERS: dict[str, type[ProviderAdapter]] = {
    cls.key: cls for cls in (JobicyAdapter, JsonFeedAdapter, RssFeedAdapter, ManualAdapter)
}


def get_adapter(provider: GigProvider, http: Any = None) -> ProviderAdapter:
    cls = ADAPTERS.get(provider.adapter)
    if cls is None:
        raise ProviderError(f"No adapter named {provider.adapter!r}.")
    return cls(provider, http=http)
