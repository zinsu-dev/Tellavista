"""Gig rules: taxonomy, sanitising, availability, the feed, student state and ops edits.

Routes stay thin; everything a client sees comes from here. Provider text is
always reduced to plain text before it is stored (`html_to_text`), and every link
goes through `safe_external_url`, so a provider can never inject markup or a
`javascript:` link into a Nelavista screen.
"""
from __future__ import annotations

import hashlib
import html as html_lib
import logging
import re
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse, urlunparse

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.core.time import as_utc, utcnow
from app.models.gigs import (
    ORIGIN_EXTERNAL,
    ORIGIN_MANUAL,
    ORIGIN_PARTNER,
    SOURCE_CLOSED,
    SOURCE_OPEN,
    SOURCE_UNKNOWN,
    Gig,
    GigApplication,
    GigEvent,
    GigProvider,
    GigSave,
)
from app.models.identity import User

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- taxonomy

CATEGORIES: tuple[tuple[str, str], ...] = (
    ("software", "Software"),
    ("web_development", "Web Development"),
    ("design", "Design"),
    ("data", "Data"),
    ("content", "Content"),
    ("marketing", "Marketing"),
    ("social_media", "Social Media"),
    ("customer_support", "Customer Support"),
    ("bpo", "BPO"),
    ("virtual_assistant", "Virtual Assistant"),
    ("research", "Research"),
    ("other", "Other"),
)
CATEGORY_KEYS: tuple[str, ...] = tuple(key for key, _ in CATEGORIES)
CATEGORY_LABELS: dict[str, str] = dict(CATEGORIES)

# Checked in order; the first hit wins. Maps a provider's own category/title onto ours.
CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("virtual_assistant", ("virtual assistant", "executive assistant", "personal assistant",
                           "admin assistant", "administrative")),
    ("bpo", ("bpo", "call center", "call centre", "outsourc", "back office", "data entry")),
    ("customer_support", ("customer support", "customer service", "customer success", "support specialist",
                          "help desk", "helpdesk", "technical support", "chat support")),
    ("social_media", ("social media", "community manager", "tiktok", "instagram", "influencer")),
    ("web_development", ("web develop", "frontend", "front-end", "front end", "wordpress", "shopify",
                         "webflow", "full stack", "full-stack", "fullstack", "react", "javascript", "php")),
    ("software", ("software", "developer", "engineer", "devops", "backend", "back-end", "mobile", "android",
                  "ios", "python", "qa ", "quality assurance", "programming", "dev ")),
    ("data", ("data", "analyst", "analytics", "machine learning", "statistic", "excel", "spreadsheet",
              "bi ", "sql")),
    ("design", ("design", "ui/ux", "ux", "graphic", "illustrat", "figma", "video edit", "motion",
                "animation", "photoshop", "creative")),
    ("content", ("writ", "copy", "content", "editor", "editing", "translat", "transcri", "proofread",
                 "blog", "journalis")),
    ("marketing", ("marketing", "seo", "growth", "sales", "advertis", "ppc", "brand", "email market",
                   "business develop", "lead gen")),
    ("research", ("research", "survey", "user testing", "annotat", "evaluator", "rater")),
)

PAY_TYPES: tuple[str, ...] = (
    "fixed", "hourly", "daily", "weekly", "monthly", "yearly", "per_task", "not_stated",
)
PAY_SUFFIX = {"hourly": "/hr", "daily": "/day", "weekly": "/week", "monthly": "/month",
              "yearly": "/year", "per_task": "/task"}
WORK_TYPES: tuple[str, ...] = ("project", "freelance", "contract", "part_time", "full_time", "internship")
LOCATION_TYPES: tuple[str, ...] = ("remote", "hybrid", "onsite")
LOCATION_LABELS = {"remote": "Remote", "hybrid": "Hybrid", "onsite": "On-site"}
CURRENCY_SYMBOLS = {"NGN": "₦", "USD": "$", "EUR": "€", "GBP": "£", "GHS": "GH₵", "KES": "KSh ",
                    "ZAR": "R", "CAD": "CA$", "AUD": "A$"}

EVENT_VIEWED = "gig_viewed"
EVENT_SAVED = "gig_saved"
EVENT_UNSAVED = "gig_unsaved"
EVENT_APPLY_OUT = "apply_clicked"
EVENT_APPLICATION_MARKED = "application_marked"
EVENT_APPLICATION_UNMARKED = "application_unmarked"
EVENT_TYPES = frozenset({EVENT_VIEWED, EVENT_SAVED, EVENT_UNSAVED, EVENT_APPLY_OUT,
                         EVENT_APPLICATION_MARKED, EVENT_APPLICATION_UNMARKED})

CLOSING_SOON_DAYS = 3
# Manual and partner gigs have no feed re-confirming them, so ops re-verifies them
# on this cadence. Past it they show as "Availability unknown", never as open.
MANUAL_RECHECK_DAYS = 14
DEFAULT_STALE_HOURS = 72
RESERVED_SLUGS = frozenset({"mine", "new", "nelavista"})
VIEW_DEDUPE_HOURS = 24

WAT = timedelta(hours=1)  # Nigeria is UTC+1 all year


def today_wat(now: datetime | None = None) -> date:
    return ((now or utcnow()) + WAT).date()


# ---------------------------------------------------------------- text and links


class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section",
             "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "li":
            self.parts.append("\n• ")
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def html_to_text(value: Any, max_len: int = 20000) -> str | None:
    """Provider descriptions arrive as HTML. Clients get plain text only, so nothing
    from a provider is ever rendered as markup."""
    if value in (None, ""):
        return None
    text = str(value)
    if "<" in text and ">" in text:
        parser = _TextExtractor()
        try:
            parser.feed(text)
            parser.close()
            text = "".join(parser.parts)
        except Exception:  # noqa: BLE001 - a malformed document falls back to stripping
            text = re.sub(r"<[^>]+>", " ", text)
    text = html_lib.unescape(text).replace("\r", "")
    # A second pass: entity-encoded tags (`&lt;script&gt;`) become real tags after
    # unescaping and must not survive as text that a careless client renders.
    text = re.sub(r"<[^>]{0,200}>", " ", text)
    text = _CONTROL.sub("", text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:max_len] or None


def clean_line(value: Any, max_len: int) -> str | None:
    """One line of plain text (titles, names, locations)."""
    text = html_to_text(value, max_len * 2)
    if not text:
        return None
    return re.sub(r"\s+", " ", text).strip()[:max_len] or None


def summarize(text: str | None, max_len: int = 220) -> str | None:
    text = re.sub(r"\s+", " ", (text or "")).replace("•", "").strip()
    if len(text) <= max_len:
        return text or None
    cut = text[:max_len].rsplit(" ", 1)[0]
    return cut.rstrip(".,;:") + "…"


def safe_external_url(value: Any, max_len: int = 500) -> str | None:
    """An absolute http(s) link with a host, or None. Nothing else is ever stored."""
    if not value or not isinstance(value, str):
        return None
    url = value.strip()
    if not url or len(url) > max_len or _CONTROL.search(url) or any(c.isspace() for c in url):
        return None
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return None
    if parsed.username or parsed.password:
        return None
    return url


def _norm(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def infer_category(*texts: str | None) -> str:
    hay = " " + " ".join(t for t in texts if t).lower() + " "
    for key, words in CATEGORY_KEYWORDS:
        if any(w in hay for w in words):
            return key
    return "other"


# Skills worth showing on a card. Adapters pick skills only from what a listing
# actually names; nothing is guessed.
KNOWN_SKILLS: tuple[str, ...] = (
    "React", "JavaScript", "TypeScript", "Node.js", "Python", "Django", "Flask", "PHP", "Laravel",
    "WordPress", "Shopify", "Webflow", "HTML", "CSS", "Tailwind", "Vue", "Angular", "Next.js", "Java",
    "Kotlin", "Swift", "Flutter", "React Native", "Go", "Ruby", "C#", ".NET", "SQL", "PostgreSQL",
    "MongoDB", "AWS", "Docker", "Git", "Excel", "Google Sheets", "Power BI", "Tableau", "Data Entry",
    "Data Analysis", "Machine Learning", "Figma", "Photoshop", "Illustrator", "Canva", "UI/UX",
    "Graphic Design", "Video Editing", "Premiere Pro", "After Effects", "CapCut", "Copywriting",
    "Content Writing", "Blogging", "Proofreading", "Translation", "Transcription", "SEO", "Social Media",
    "Email Marketing", "Google Ads", "Facebook Ads", "Sales", "Customer Service", "Zendesk", "HubSpot",
    "Salesforce", "Virtual Assistance", "Research", "QA Testing",
)


def extract_skills(*texts: str | None, limit: int = 8) -> list[str]:
    hay = " " + " ".join(t for t in texts if t) + " "
    found: list[str] = []
    for skill in KNOWN_SKILLS:
        pattern = r"(?<![A-Za-z0-9])" + re.escape(skill) + r"(?![A-Za-z0-9])"
        if re.search(pattern, hay, flags=re.IGNORECASE) and skill not in found:
            found.append(skill)
        if len(found) >= limit:
            break
    return found


def clean_skills(values: Any, limit: int = 15) -> list[str]:
    if not values:
        return []
    if isinstance(values, str):
        values = re.split(r"[,\n]", values)
    out: list[str] = []
    for value in values:
        text = clean_line(value, 40)
        if text and text not in out:
            out.append(text)
    return out[:limit]


def canonical_url(url: str | None) -> str | None:
    """Comparable form of an application URL for duplicate detection: lower-case
    host, no www, no fragment, no tracking parameters, no trailing slash."""
    if not url:
        return None
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    if not parsed.hostname:
        return None
    host = parsed.hostname.lower()
    if host.startswith("www."):
        host = host[4:]
    query = "&".join(
        q for q in (parsed.query or "").split("&")
        if q and not q.lower().startswith(("utm_", "ref=", "source=", "u=", "fbclid", "gclid"))
    )
    return urlunparse(("https", host, (parsed.path or "").rstrip("/"), "", query, ""))


def dedupe_key_for(title: str | None, organization: str | None) -> str:
    return hashlib.sha1(f"{_norm(title)}|{_norm(organization)}".encode()).hexdigest()


def slugify(text: str | None) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug[:150].strip("-") or "gig"


def unique_slug(db: Session, base: str, exclude_id: int | None = None) -> str:
    if base in RESERVED_SLUGS:
        base = f"{base}-gig"
    slug, n = base, 2
    while True:
        stmt = select(Gig.id).where(Gig.slug == slug)
        if exclude_id:
            stmt = stmt.where(Gig.id != exclude_id)
        if db.scalar(stmt) is None:
            return slug
        slug = f"{base}-{n}"
        n += 1


# ---------------------------------------------------------------- availability


def stale_window(gig: Gig) -> timedelta:
    if gig.origin == ORIGIN_EXTERNAL:
        hours = gig.provider.stale_after_hours if gig.provider and gig.provider.stale_after_hours else None
        return timedelta(hours=hours or DEFAULT_STALE_HOURS)
    return timedelta(days=MANUAL_RECHECK_DAYS)


def is_fresh(gig: Gig, now: datetime | None = None) -> bool:
    now = now or utcnow()
    verified = as_utc(gig.last_verified_at)
    return bool(verified and now - verified <= stale_window(gig))


_STATUS_LABELS = {
    "OPEN": "Open",
    "CLOSING_SOON": "Closing soon",
    "CLOSED": "Closed",
    "EXPIRED": "Expired",
    "UNKNOWN": "Availability unknown",
}


def compute_status(gig: Gig, now: datetime | None = None) -> dict[str, Any]:
    """{key, label, days_left, accepting}. Order matters: archived / ops-closed /
    source-closed -> CLOSED; deadline passed -> EXPIRED; nobody confirmed it open
    within the freshness window -> UNKNOWN; deadline within CLOSING_SOON_DAYS ->
    CLOSING_SOON; else OPEN. An old import therefore cannot stay "open" forever."""
    now = now or utcnow()
    today = today_wat(now)
    override = gig.status_override
    if gig.is_archived or override == SOURCE_CLOSED:
        return _status("CLOSED")
    if gig.deadline and gig.deadline < today:
        return _status("EXPIRED")
    if gig.source_status == SOURCE_CLOSED and override != SOURCE_OPEN:
        return _status("CLOSED")
    if override == SOURCE_UNKNOWN:
        return _status("UNKNOWN")
    if override != SOURCE_OPEN and gig.source_status != SOURCE_OPEN:
        return _status("UNKNOWN")
    if not is_fresh(gig, now):
        return _status("UNKNOWN")
    if gig.deadline:
        days = (gig.deadline - today).days
        if days <= CLOSING_SOON_DAYS:
            label = (
                "Closes today" if days == 0
                else ("Closes tomorrow" if days == 1 else f"Closes in {days} days")
            )
            return _status("CLOSING_SOON", label=label, days_left=days)
        return _status("OPEN", days_left=days)
    return _status("OPEN")


def _status(key: str, label: str | None = None, days_left: int | None = None) -> dict[str, Any]:
    return {"key": key, "label": label or _STATUS_LABELS[key], "days_left": days_left,
            "accepting": key in ("OPEN", "CLOSING_SOON")}


def is_active(gig: Gig, now: datetime | None = None) -> bool:
    return bool(compute_status(gig, now)["accepting"])


def is_closed(gig: Gig, now: datetime | None = None) -> bool:
    return compute_status(gig, now)["key"] in ("CLOSED", "EXPIRED")


# ---------------------------------------------------------------- display


def _money(amount: int, currency: str | None) -> str:
    symbol = CURRENCY_SYMBOLS.get((currency or "").upper())
    num = f"{amount:,}"
    return f"{symbol}{num}" if symbol else f"{(currency or '').upper()} {num}".strip()


def format_pay(gig: Gig) -> str:
    """'₦100,000–₦150,000', 'From $25/hr', or the provider's own wording. Never
    invents a number: no structured pay and no wording -> 'Pay not stated'."""
    lo, hi = gig.pay_min, gig.pay_max
    suffix = PAY_SUFFIX.get(gig.pay_type, "")
    if lo or hi:
        if lo and hi and lo != hi:
            text = f"{_money(lo, gig.currency)}–{_money(hi, gig.currency)}"
        elif lo and hi:
            text = _money(lo, gig.currency)
        elif lo and gig.pay_type in ("fixed", "per_task"):
            text = _money(lo, gig.currency)
        elif lo:
            text = f"From {_money(lo, gig.currency)}"
        else:
            text = f"Up to {_money(hi or 0, gig.currency)}"
        return text + suffix
    if gig.pay_text:
        return gig.pay_text
    return "Pay not stated"


def has_pay(gig: Gig) -> bool:
    return bool(gig.pay_min or gig.pay_max or gig.pay_text)


_NIGERIA_YES = ("nigeria", "lagos", "abuja", "africa", "worldwide", "anywhere", "global", "emea")
_NIGERIA_OK = ("international", "west africa", "remote", "all countries", "any location")
_NIGERIA_HOSTILE = ("usa", "united states", "us only", "us-only", "canada", "uk only", "united kingdom",
                    "europe only", "eu only", "germany", "australia", "india", "latam", "latin america",
                    "philippines", "apac", "north america")


def open_to_nigeria(location: str | None, location_type: str = "remote") -> bool | None:
    """True / False / None (cannot tell). Remote work is useless to a Nigerian
    student if the employer hires only in the US, so adapters skip those."""
    text = (location or "").lower()
    if not text:
        return True if location_type == "remote" else None
    if any(w in text for w in _NIGERIA_YES):
        return True
    if any(w in text for w in _NIGERIA_HOSTILE):
        return False
    if any(w in text for w in _NIGERIA_OK):
        return True
    return None


def attribution(provider: GigProvider | None) -> str | None:
    if provider is None:
        return None
    return provider.attribution_text or provider.name


# ---------------------------------------------------------------- visibility


def visible_stmt() -> Select:
    """What students may ever see: published, not archived, not a duplicate, from a
    provider that is still enabled (disabling a provider hides its gigs at once)."""
    return (
        select(Gig)
        .join(GigProvider, Gig.provider_id == GigProvider.id)
        .where(
            Gig.is_published.is_(True),
            Gig.is_archived.is_(False),
            Gig.duplicate_of_id.is_(None),
            GigProvider.enabled.is_(True),
        )
    )


def can_view(gig: Gig) -> bool:
    return bool(gig.is_published and not gig.is_archived and gig.duplicate_of_id is None
                and gig.provider and gig.provider.enabled)


def visible_by_slug(db: Session, slug: str) -> Gig:
    gig = db.scalar(select(Gig).where(Gig.slug == slug))
    if gig is None or not can_view(gig):
        raise ApiError(404, "gig_not_found", "That gig does not exist or is no longer listed.")
    return gig


# ---------------------------------------------------------------- search & feed


def _haystack(gig: Gig) -> str:
    parts = [gig.title, gig.organization, gig.summary, gig.description, gig.location, gig.pay_text,
             CATEGORY_LABELS.get(gig.category, ""), LOCATION_LABELS.get(gig.location_type, ""),
             *gig.skill_list]
    return " ".join(p for p in parts if p).lower()


def matches_search(gig: Gig, q: str | None) -> bool:
    terms = [t for t in re.split(r"\s+", (q or "").lower().strip()) if t]
    if not terms:
        return True
    hay = _haystack(gig)
    return all(t in hay or (t.endswith("s") and t[:-1] in hay) for t in terms)


def _posted_key(gig: Gig) -> float:
    moment = as_utc(gig.posted_at) or as_utc(gig.created_at)
    return moment.timestamp() if moment else 0.0


def list_feed(
    db: Session,
    user: User,
    *,
    category: str | None = None,
    q: str | None = None,
    location_type: str | None = None,
    paid: bool = False,
    saved: bool = False,
    now: datetime | None = None,
) -> tuple[list[Gig], list[str]]:
    """(gigs, categories). Visible and not closed; featured first, then newest.

    `categories` are the category keys that have at least one listed gig, in
    taxonomy order, so a client never offers a filter that returns nothing.
    """
    now = now or utcnow()
    listed = [g for g in db.scalars(visible_stmt()).unique().all() if not is_closed(g, now)]
    present = {g.category for g in listed}
    categories = [key for key in CATEGORY_KEYS if key in present]

    saved_ids = saved_gig_ids(db, user.id) if saved else None
    q = (q or "").strip()[:100]
    out = []
    for gig in listed:
        if category and gig.category != category:
            continue
        if location_type and gig.location_type != location_type:
            continue
        if paid and not has_pay(gig):
            continue
        if saved_ids is not None and gig.id not in saved_ids:
            continue
        if q and not matches_search(gig, q):
            continue
        out.append(gig)
    out.sort(key=lambda g: (not g.featured, -_posted_key(g), -g.id))
    return out, categories


# ---------------------------------------------------------------- per-student state & events


def saved_gig_ids(db: Session, user_id: int) -> set[int]:
    return set(db.scalars(select(GigSave.gig_id).where(GigSave.user_id == user_id)).all())


def applied_gig_ids(db: Session, user_id: int) -> set[int]:
    return set(db.scalars(select(GigApplication.gig_id).where(GigApplication.user_id == user_id)).all())


def log_event(db: Session, gig: Gig, user: User | None, event_type: str, channel: str | None = None) -> None:
    if event_type not in EVENT_TYPES:
        raise ValueError(f"Unknown gig event: {event_type}")
    db.add(GigEvent(gig_id=gig.id, user_id=user.id if user else None, event_type=event_type,
                    channel=(channel or "")[:30] or None))


def record_view(db: Session, gig: Gig, user: User, now: datetime | None = None) -> bool:
    """One view per student per gig per day, so refreshes do not inflate demand."""
    now = now or utcnow()
    since = now - timedelta(hours=VIEW_DEDUPE_HOURS)
    recent = db.scalar(
        select(GigEvent.id).where(
            GigEvent.gig_id == gig.id,
            GigEvent.user_id == user.id,
            GigEvent.event_type == EVENT_VIEWED,
            GigEvent.created_at >= since,
        ).limit(1)
    )
    if recent is not None:
        return False
    log_event(db, gig, user, EVENT_VIEWED)
    return True


def set_saved(db: Session, gig: Gig, user: User, saved: bool) -> bool:
    existing = db.scalar(select(GigSave).where(GigSave.user_id == user.id, GigSave.gig_id == gig.id))
    if saved and existing is None:
        db.add(GigSave(user_id=user.id, gig_id=gig.id))
        log_event(db, gig, user, EVENT_SAVED)
    elif not saved and existing is not None:
        db.delete(existing)
        log_event(db, gig, user, EVENT_UNSAVED)
    db.flush()
    return saved


def set_applied(db: Session, gig: Gig, user: User, applied: bool) -> bool:
    """Self-reported: the student applied on the provider's page. Every call that
    marks it records an apply-out event; the record itself is created once."""
    existing = db.scalar(
        select(GigApplication).where(GigApplication.user_id == user.id, GigApplication.gig_id == gig.id)
    )
    if applied:
        log_event(db, gig, user, EVENT_APPLY_OUT, channel="external")
        if existing is None:
            db.add(GigApplication(user_id=user.id, gig_id=gig.id, source="self_reported"))
            log_event(db, gig, user, EVENT_APPLICATION_MARKED)
    elif existing is not None:
        db.delete(existing)
        log_event(db, gig, user, EVENT_APPLICATION_UNMARKED)
    db.flush()
    return applied


def my_gigs(db: Session, user: User) -> tuple[list[Gig], list[Gig]]:
    """(saved, applied), newest first. Closed gigs stay (it is the student's own
    history) but a gig ops unpublished, archived or hid does not."""
    saved_rows = db.execute(
        select(Gig).join(GigSave, GigSave.gig_id == Gig.id)
        .where(GigSave.user_id == user.id).order_by(GigSave.created_at.desc(), GigSave.id.desc())
    ).unique().scalars().all()
    applied_rows = db.execute(
        select(Gig).join(GigApplication, GigApplication.gig_id == Gig.id)
        .where(GigApplication.user_id == user.id)
        .order_by(GigApplication.applied_at.desc(), GigApplication.id.desc())
    ).unique().scalars().all()
    return [g for g in saved_rows if can_view(g)], [g for g in applied_rows if can_view(g)]


def gig_stats(db: Session, gig_ids: list[int]) -> dict[int, dict[str, int]]:
    """{gig_id: {views, apply_clicks, saved, applied}} for the ops list."""
    out: dict[int, dict[str, int]] = {gid: {"views": 0, "apply_clicks": 0, "saved": 0, "applied": 0}
                                      for gid in gig_ids}
    if not gig_ids:
        return out
    rows = db.execute(
        select(GigEvent.gig_id, GigEvent.event_type, func.count(GigEvent.id))
        .where(GigEvent.gig_id.in_(gig_ids), GigEvent.event_type.in_([EVENT_VIEWED, EVENT_APPLY_OUT]))
        .group_by(GigEvent.gig_id, GigEvent.event_type)
    ).all()
    for gid, etype, n in rows:
        out[gid]["views" if etype == EVENT_VIEWED else "apply_clicks"] = int(n)
    for model, key in ((GigSave, "saved"), (GigApplication, "applied")):
        for gid, n in db.execute(
            select(model.gig_id, func.count(model.id)).where(model.gig_id.in_(gig_ids)).group_by(model.gig_id)
        ).all():
            out[gid][key] = int(n)
    return out


# ---------------------------------------------------------------- ops edits

# Fields an ops edit "locks" on a synced gig so the next sync does not undo it.
LOCKABLE_FIELDS: tuple[str, ...] = (
    "title", "organization", "organization_logo_url", "summary", "description", "requirements",
    "eligibility", "category", "skills", "pay_min", "pay_max", "currency", "pay_type", "pay_text",
    "work_type", "location_type", "location", "deadline", "application_url", "source_url",
)

_TEXT_LIMITS = {"description": 20000, "requirements": 20000, "eligibility": 5000}
_LINE_LIMITS = {"title": 200, "organization": 150, "summary": 300, "pay_text": 120, "location": 200,
                "external_reference": 200}
_URL_FIELDS = ("application_url", "source_url", "organization_logo_url")


def apply_fields(db: Session, gig: Gig, data: dict[str, Any]) -> None:
    """Copy an ops write onto `gig`, sanitising and validating every field.

    Only keys present in `data` change. Raises ApiError(422) on a bad value. On a
    synced (external) gig every field whose value changes is locked against sync.
    """
    before = {f: getattr(gig, f) for f in LOCKABLE_FIELDS}
    problems: list[str] = []
    for field, limit in _LINE_LIMITS.items():
        if field in data:
            setattr(gig, field, clean_line(data[field], limit))
    for field, limit in _TEXT_LIMITS.items():
        if field in data:
            setattr(gig, field, html_to_text(data[field], limit))
    if "title" in data and not gig.title:
        problems.append("Add a title.")
    if "organization" in data and not gig.organization:
        problems.append("Add the organisation that pays.")
    if "category" in data:
        gig.category = data["category"] if data["category"] in CATEGORY_KEYS else "other"
    if "skills" in data:
        gig.skills = clean_skills(data["skills"])
    for field in ("pay_min", "pay_max"):
        if field in data:
            value = data[field]
            if value is not None and (not isinstance(value, int) or value < 0):
                problems.append(f"{field} must be a whole, non-negative amount.")
                value = None
            setattr(gig, field, value or None)
    if gig.pay_min and gig.pay_max and gig.pay_min > gig.pay_max:
        problems.append("Minimum pay is more than maximum pay.")
    if "currency" in data:
        currency = (data["currency"] or "").strip().upper()
        if currency and not re.fullmatch(r"[A-Z]{3}", currency):
            problems.append("Currency must be a three-letter code such as NGN.")
        gig.currency = currency or None
    if "pay_type" in data:
        gig.pay_type = data["pay_type"] if data["pay_type"] in PAY_TYPES else "not_stated"
    if "work_type" in data:
        gig.work_type = data["work_type"] if data["work_type"] in WORK_TYPES else None
    if "location_type" in data:
        gig.location_type = data["location_type"] if data["location_type"] in LOCATION_TYPES else "remote"
    if "deadline" in data:
        gig.deadline = data["deadline"]
    for field in _URL_FIELDS:
        if field in data:
            raw = (data[field] or "").strip() if isinstance(data[field], str) else data[field]
            clean = safe_external_url(raw)
            if raw and not clean:
                problems.append(f"{field.replace('_', ' ').capitalize()} must be a full http(s) link.")
            setattr(gig, field, clean)
    if "featured" in data:
        gig.featured = bool(data["featured"])
    if problems:
        raise ApiError(422, "gig_invalid", " ".join(problems), {"problems": problems})

    if gig.origin == ORIGIN_EXTERNAL and gig.id:
        changed = {f for f in LOCKABLE_FIELDS if getattr(gig, f) != before[f]}
        if changed:
            gig.locked_fields = sorted(gig.locked | changed)
    if data.get("unlock_fields") and gig.origin == ORIGIN_EXTERNAL:
        gig.locked_fields = []
    gig.dedupe_key = dedupe_key_for(gig.title, gig.organization)
    if not gig.slug:
        gig.slug = unique_slug(db, slugify(f"{gig.title} {gig.organization}"), exclude_id=gig.id)
    if gig.is_published and publish_problems(gig):
        gig.is_published = False


def publish_problems(gig: Gig, now: datetime | None = None) -> list[str]:
    problems = []
    if not gig.title or not gig.organization:
        problems.append("Add the title and organisation.")
    if not gig.application_url:
        problems.append("Add the official application URL.")
    if gig.origin == ORIGIN_EXTERNAL and not gig.source_url:
        problems.append("External gigs need their source listing URL (for attribution).")
    if gig.origin != ORIGIN_EXTERNAL and not (gig.source_url or gig.external_reference):
        problems.append("Record where this gig came from (source URL, or the contact/agreement reference).")
    if not gig.provider or not gig.provider.enabled:
        problems.append("Its provider is disabled.")
    if gig.duplicate_of_id:
        problems.append("It is marked as a duplicate of another gig.")
    if gig.is_archived:
        problems.append("It is archived.")
    if is_closed(gig, now):
        problems.append("It is closed or past its deadline.")
    return problems


def origin_for(provider: GigProvider) -> str:
    if provider.adapter != "manual":
        return ORIGIN_EXTERNAL
    return ORIGIN_PARTNER if provider.kind == "partner" else ORIGIN_MANUAL


def admin_action(gig: Gig, action: str, actor: User | None, value: str | None = None,
                 now: datetime | None = None) -> str:
    """Apply one ops action and return a message. Raises ApiError when refused."""
    now = now or utcnow()
    if action == "publish":
        problems = publish_problems(gig, now)
        if problems:
            raise ApiError(409, "gig_not_publishable", "Not published: " + " ".join(problems),
                           {"problems": problems})
        gig.is_published = True
        gig.published_at = gig.published_at or now
        if not is_active(gig, now):
            return 'Published. It shows as "Availability unknown" until it is verified open.'
        return "Published."
    if action == "unpublish":
        gig.is_published = False
        return "Unpublished."
    if action == "verify":
        # Ops checked the official listing and it is accepting applications.
        if not gig.application_url:
            raise ApiError(409, "gig_not_verifiable", "Add the application URL before verifying.")
        gig.source_status = SOURCE_OPEN
        if gig.status_override in (SOURCE_CLOSED, SOURCE_UNKNOWN):
            gig.status_override = None
        gig.last_verified_at = now
        gig.verified_by = actor.id if actor else None
        gig.closed_at = None
        return "Verified open just now."
    if action == "override":
        if value in (SOURCE_OPEN, SOURCE_CLOSED, SOURCE_UNKNOWN):
            gig.status_override = value
            if value == SOURCE_OPEN:
                gig.last_verified_at = now
                gig.verified_by = actor.id if actor else None
            if value == SOURCE_CLOSED:
                gig.closed_at = gig.closed_at or now
            return f"Status set to {value.title()} by ops."
        if not value:
            gig.status_override = None
            return "Status override cleared. The source decides again."
        raise ApiError(422, "gig_status_invalid", "Use OPEN, CLOSED, UNKNOWN or nothing.")
    if action == "archive":
        gig.is_archived = True
        gig.is_published = False
        gig.removed_reason = clean_line(value, 200) or gig.removed_reason
        return "Archived."
    if action == "unarchive":
        gig.is_archived = False
        return "Restored (unpublished)."
    if action == "not_duplicate":
        gig.duplicate_of_id = None
        gig.locked_fields = sorted(gig.locked | {"duplicate_of_id"})
        return "No longer treated as a duplicate."
    raise ApiError(422, "gig_action_invalid", "Unknown action.")
