#!/usr/bin/env python3
"""Shared helpers: atomic JSON/text writes with backup, whole-word matching, dates, URL normalization."""

import datetime
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_LANG_STOPWORDS = {
    "DE": ("und", "der", "die", "das", "wir", "sie", "ein", "eine", "mit", "für", "bei", "ihre", "deine", "erfahrung", "kenntnisse"),
    "FR": ("et", "les", "des", "une", "pour", "nous", "vous", "dans", "avec", "votre", "expérience", "poste"),
    "ES": ("y", "los", "las", "una", "para", "con", "nuestro", "experiencia", "puesto", "empresa", "somos"),
    "PT": ("e", "os", "uma", "para", "com", "nosso", "experiência", "vaga", "empresa", "somos", "você", "equipa", "equipe"),
    "NL": ("en", "het", "een", "voor", "wij", "jij", "ervaring", "bij", "met", "onze"),
    "IT": ("e", "gli", "una", "per", "con", "nostro", "esperienza", "azienda", "siamo", "lavoro"),
    "EN": ("and", "the", "with", "for", "our", "you", "your", "experience", "team", "will", "are"),
}


def guess_language(title: str, description: str = "") -> str:
    """Cheap stopword-based language guess ('EN', 'DE', 'FR', 'ES', 'PT', 'NL', 'IT'); defaults to 'EN'."""
    title_l = (title or "").lower()
    if re.search(r"\(m\s*/\s*[wf]\s*/\s*[dx]\)|\(w\s*/\s*m\s*/\s*d\)|\(f\s*/\s*h\)|\(h\s*/\s*f\)", title_l):
        return "DE" if re.search(r"[mw]\s*/\s*[wm]\s*/\s*[dx]", title_l) else "FR"
    words = re.findall(r"[^\W\d_]+", f"{title_l} {(description or '')[:1500].lower()}")
    if len(words) < 12:
        return "EN"
    counts = {lang: 0 for lang in _LANG_STOPWORDS}
    for w in words:
        for lang, sw in _LANG_STOPWORDS.items():
            if w in sw:
                counts[lang] += 1
    best = max(counts, key=lambda k: counts[k])
    if best == "EN" or counts[best] < 4 or counts[best] <= counts["EN"] * 1.3:
        return "EN"
    return best


def atomic_write_text(path, text: str, backup: bool = False) -> None:
    """Writes text via temp file + os.replace so a crash never leaves a half-written file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup and path.exists():
        try:
            (path.with_name(path.name + ".bak")).write_bytes(path.read_bytes())
        except OSError:
            pass
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path, data: Any, backup: bool = False, **dump_kwargs) -> None:
    dump_kwargs.setdefault("indent", 2)
    dump_kwargs.setdefault("ensure_ascii", False)
    atomic_write_text(path, json.dumps(data, **dump_kwargs), backup=backup)


def load_json_safe(path, default: Any = None, use_backup: bool = True) -> Any:
    """Reads JSON (UTF-8, BOM tolerant). On a corrupt file falls back to `<file>.bak`, then to `default`."""
    path = Path(path)
    candidates = [path] + ([path.with_name(path.name + ".bak")] if use_backup else [])
    for p in candidates:
        if not p.exists():
            continue
        try:
            return json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as e:
            print(f"[Data] Could not read {p.name}: {type(e).__name__}")
    return default


def word_in(term: str, text: str) -> bool:
    """True if `term` appears in `text` as a whole word/phrase (case-insensitive, accent-aware)."""
    term = (term or "").strip().lower()
    if not term:
        return False
    return re.search(r"(?<![\w])" + re.escape(term) + r"(?![\w])", (text or "").lower()) is not None


def any_word_in(terms: Iterable[str], text: str) -> bool:
    return any(word_in(t, text) for t in terms)


_SHORT_ROLE_TOKENS = {"ai", "ia", "qa", "ml", "bi", "ux", "ui", "pm", "po", "it"}


def role_tokens(role: str) -> list:
    """Significant words of a role name; keeps short discriminating tokens such as 'AI' or 'QA'."""
    return [w for w in re.findall(r"[\w\+\#&]+", (role or "").lower()) if len(w) > 2 or w in _SHORT_ROLE_TOKENS]


def role_matches(role: str, text: str) -> bool:
    """Whole-phrase match, or every significant word of a multi-word role present in `text`."""
    role = (role or "").strip().lower()
    if not role:
        return False
    if word_in(role, text):
        return True
    words = role_tokens(role)
    return len(words) >= 2 and all(word_in(w, text) for w in words)


def dedup_company_title(jobs: list) -> list:
    """Drops repeated postings with the same company and title (different URLs); keeps the first of each.
    Postings without a company are never merged. Sort `jobs` best-first before calling."""
    seen = set()
    out = []
    for j in jobs:
        company = re.sub(r"\W+", "", (j.get("company") or "").lower())
        title = re.sub(r"\W+", "", (j.get("title") or "").lower())
        if company and title:
            key = (company, title)
            if key in seen:
                continue
            seen.add(key)
        out.append(j)
    return out


JUNK_LOCATION_RE = re.compile(r"^\s*(ver\s+(oferta|empleo)|view\s+(job|offer)|apply|solicitar|inscribirme)\b", re.IGNORECASE)


def is_junk_location(location: str) -> bool:
    """Call-to-action text scraped from alert emails in place of a real location."""
    return bool(JUNK_LOCATION_RE.match(location or ""))


def ticjob_company(card) -> str:
    """Employer name from a Ticjob result card (the first /empresa/ link only wraps the logo)."""
    name = card.select_one(".job-card-label-header h3")
    if name and name.get_text(strip=True):
        return name.get_text(strip=True)
    for a in card.select('a[href*="/esp/empresa/"]'):
        if a.get_text(strip=True):
            return a.get_text(strip=True)
        img = a.select_one("img[alt]")
        if img and img.get("alt", "").strip():
            return img["alt"].strip()
    return ""


def age_days(iso: Optional[str]) -> Optional[int]:
    """Days since an ISO date/datetime string (None when unparseable). 0 means today."""
    if not iso:
        return None
    try:
        d = datetime.datetime.fromisoformat(str(iso).strip().replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=datetime.timezone.utc)
        return (datetime.datetime.now(datetime.timezone.utc) - d.astimezone(datetime.timezone.utc)).days
    except (ValueError, TypeError):
        return None


_TRACKING_PARAMS = {"trk", "trackingid", "refid", "gh_src", "source", "src", "ref", "lever-source", "lever-origin",
                    "gclid", "fbclid", "mc_cid", "mc_eid", "currentjobid", "position", "pagenum", "eboost"}


def normalize_url(url: str) -> str:
    """Canonical form for deduplication: lowercase host, no fragment, no tracking params, no trailing slash."""
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return (url or "").strip()
    query = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(sorted(query)), ""))
