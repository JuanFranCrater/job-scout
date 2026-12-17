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
    "DE": ("und", "der", "die", "das", "wir", "sie", "ein", "eine", "mit", "für", "bei", "ihre", "deine", "erfahrung", "kenntnisse", "suchen", "aufgaben"),
    "FR": ("et", "les", "des", "une", "pour", "nous", "vous", "dans", "avec", "votre", "expérience", "poste", "notre", "recherchons"),
    "ES": ("y", "de", "la", "el", "los", "las", "una", "un", "para", "con", "por", "del", "al", "que", "se", "como", "más", "sobre", "tu", "tus", "nuestro", "nuestra", "nuestros", "experiencia", "puesto", "empresa", "somos", "buscamos", "ofrecemos", "equipo", "trabajo"),
    "PT": ("os", "uma", "para", "com", "nosso", "nossa", "experiência", "vaga", "empresa", "somos", "você", "equipa", "equipe", "trabalho", "também", "mais"),
    "NL": ("het", "een", "voor", "wij", "jij", "ervaring", "bij", "met", "onze", "van", "ook", "werken", "functie", "zoeken"),
    "IT": ("gli", "una", "per", "con", "nostro", "esperienza", "azienda", "siamo", "lavoro", "anche", "della", "cerchiamo"),
    "EN": ("and", "the", "with", "for", "our", "you", "your", "experience", "team", "will", "are", "from", "this", "that"),
}

_ES_TITLE_HINTS = re.compile(
    r"\b(?:desarrollador(?:/?a)?|ingenier[oa](?:/?a)?|programador(?:/?a)?|consultor(?:/?a)?|"
    r"t[eé]cnic[oa](?:/?a)?|analista|arquitect[oa]|vendedor(?:/?a)?|dependient[ea]|camarer[oa]|"
    r"ayudante|auxiliar|docente|maestr[oa]|profesor(?:/?a)?|psic[oó]log[oa]|veterinari[oa]|"
    r"emplead[oa]|teletrabajo|media\s+jornada|jornada\s+parcial|tiempo\s+parcial)\b",
    re.IGNORECASE,
)


def guess_language(title: str, description: str = "") -> str:
    """Cheap stopword-based language guess ('EN', 'DE', 'FR', 'ES', 'PT', 'NL', 'IT'); defaults to 'EN'."""
    title_l = (title or "").lower()
    words = re.findall(r"[^\W\d_]+", f"{title_l} {(description or '')[:1500].lower()}")
    if len(words) < 12:
        if re.search(r"\(m\s*/\s*w\s*/\s*d\)|\(w\s*/\s*m\s*/\s*d\)", title_l):
            return "DE"
        if re.search(r"\(f\s*/\s*h\)|\(h\s*/\s*f\)", title_l):
            return "FR"
        if _ES_TITLE_HINTS.search(title_l):
            return "ES"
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
_GENERIC_HEAD_NOUNS = {
    "engineer", "developer", "manager", "lead", "architect", "analyst",
    "specialist", "consultant", "designer", "ingeniero", "ingeniera",
    "desarrollador", "desarrolladora", "programador", "programadora",
}
_SAFE_INTERVENING_WORDS = {
    "senior", "sr", "staff", "principal", "lead", "junior", "jr", "mid",
    "associate", "ii", "iii", "iv", "software", "full", "stack", "fullstack",
    "web", "technical", "tech", "ai", "ia", "cloud", "platform", "core",
    "de", "en", "y", "and",
}


def role_tokens(role: str) -> list:
    """Significant words of a role name; keeps short discriminating tokens such as 'AI' or 'QA'."""
    return [w for w in re.findall(r"[\w\+\#&]+", (role or "").lower()) if len(w) > 2 or w in _SHORT_ROLE_TOKENS]


def role_matches(role: str, text: str) -> bool:
    """Whole-phrase match, or every significant word of a multi-word role present in `text`.
    For short 2-word generic titles like 'Product Engineer', rejects unrelated intervening
    specialties (e.g. 'Product Security Engineer' or 'Product Applications Engineer')."""
    role = (role or "").strip().lower()
    if not role:
        return False
    if word_in(role, text):
        return True
    words = role_tokens(role)
    if len(words) < 2 or not all(word_in(w, text) for w in words):
        return False
    if len(words) == 2 and words[1] in _GENERIC_HEAD_NOUNS:
        # Allow only safe modifiers between the 2 words (in either order)
        text_tokens = re.findall(r"[\w\+\#&]+", (text or "").lower())
        pos0 = [i for i, t in enumerate(text_tokens) if t == words[0]]
        pos1 = [i for i, t in enumerate(text_tokens) if t == words[1]]
        for i in pos0:
            for j in pos1:
                lo, hi = (i, j) if i < j else (j, i)
                between = text_tokens[lo + 1 : hi]
                if len(between) <= 2 and all(b in _SAFE_INTERVENING_WORDS for b in between):
                    return True
        return False
    return True


_SENIORITY_DEDUP_TOKENS = {
    "junior", "jr", "mid", "medior", "senior", "sr", "staff", "principal", "lead", "head", "director", "ii", "iii", "iv",
}
_COMPANY_DEDUP_NOISE_RE = re.compile(
    r"\b(?:s\.?l\.?u?\.?|s\.?a\.?|inc\.?|llc|ltd|gmbh|b\.?v\.?|sas|group|espa[ñn]a|spain|iberia|latam|usa|uk)\b",
    re.IGNORECASE,
)


def _dedup_company_norm(company: str) -> str:
    base = (company or "").split("/")[0]
    cleaned = _COMPANY_DEDUP_NOISE_RE.sub(" ", base)
    return re.sub(r"\W+", "", cleaned.lower())


_TITLE_DEDUP_NOISE = {
    "100", "remoto", "remote", "teletrabajo", "hybrid", "hibrido", "hibrida",
    "presencial", "onsite",
    "en", "de", "del", "la", "el", "las", "los", "con", "para", "and", "for",
    "the", "with", "powered", "development", "sector", "proyectos", "proyecto",
}
_TITLE_DEDUP_SYNONYMS = {
    "ia": "ai",
    "generativa": "genai",
    "desarrollador": "developer",
    "desarrolladora": "developer",
    "ingeniero": "engineer",
    "ingeniera": "engineer",
    "arquitecto": "architect",
    "arquitecta": "architect",
}


def _title_dedup_tokens(title: str) -> set:
    import unicodedata
    norm = "".join(ch for ch in unicodedata.normalize("NFKD", (title or "").lower()) if not unicodedata.combining(ch))
    out = set()
    for t in re.findall(r"[a-z0-9]+", norm):
        if len(t) < 2:
            continue
        t = _TITLE_DEDUP_SYNONYMS.get(t, t)
        if t in _TITLE_DEDUP_NOISE:
            continue
        out.add(t)
    return out


def dedup_company_title(jobs: list) -> list:
    """Drops repeated postings with the same company and identical or near-identical title
    (different URLs/sources); keeps the first of each. Postings without a company are never merged.
    Sort `jobs` best-first before calling."""
    seen_exact = set()
    seen_by_company: dict = {}
    out = []
    for j in jobs:
        company = _dedup_company_norm(j.get("company") or "")
        title = re.sub(r"\W+", "", (j.get("title") or "").lower())
        if company and title:
            key = (company, title)
            if key in seen_exact:
                continue
            toks = _title_dedup_tokens(j.get("title") or "")
            sen = toks & _SENIORITY_DEDUP_TOKENS
            is_fuzzy_dup = False
            for prev_toks, prev_sen in seen_by_company.get(company, []):
                if sen != prev_sen:
                    continue
                if len(toks) >= 3 and len(prev_toks) >= 3:
                    inter = len(toks & prev_toks)
                    union = len(toks | prev_toks)
                    ratio = inter / union
                    if ratio >= 0.72 or ((toks.issubset(prev_toks) or prev_toks.issubset(toks)) and ratio >= 0.65):
                        is_fuzzy_dup = True
                        break
            if is_fuzzy_dup:
                continue
            seen_exact.add(key)
            seen_by_company.setdefault(company, []).append((toks, sen))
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


def teamtailor_locations(item) -> str:
    """Extracts clean 'City, Country' labels from Teamtailor RSS <tt:location> nodes
    (which wrap <tt:city>, <tt:country>, <tt:name> child elements instead of direct text)."""
    places = []
    seen = set()
    for el in item.iter():
        if not el.tag.endswith("location"):
            continue
        children = {c.tag.split("}")[-1].lower(): (c.text or "").strip() for c in el}
        city = children.get("city", "")
        country = children.get("country", "")
        name = children.get("name", "")
        if city or country:
            label = ", ".join(p for p in (city, country) if p)
        elif name:
            label = name
        else:
            label = (el.text or "").strip()
        if label and label.lower() not in seen:
            seen.add(label.lower())
            places.append(label)
    return "; ".join(places)


def age_days(iso: Optional[str]) -> Optional[int]:
    """Days since an ISO date/datetime string (None when unparseable). 0 means today."""
    if not iso:
        return None
    try:
        cleaned = str(iso).strip()
        if cleaned.endswith(" UTC"):
            cleaned = cleaned[:-4] + "+00:00"
        d = datetime.datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=datetime.timezone.utc)
        return (datetime.datetime.now(datetime.timezone.utc) - d.astimezone(datetime.timezone.utc)).days
    except (ValueError, TypeError):
        return None


def parse_workday_posted_on(text: Optional[str]) -> tuple:
    """Parses Workday relative strings ('Posted Today', 'Posted Yesterday', 'Posted 5 Days Ago',
    'Posted 30+ Days Ago') into (age_days, YYYY-MM-DD)."""
    raw = (text or "").strip().lower()
    today = datetime.date.today()
    if not raw:
        return None, ""
    if "today" in raw:
        return 0, today.isoformat()
    if "yesterday" in raw:
        return 1, (today - datetime.timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\s*\+?\s*days?\s+ago", raw)
    if m:
        days = int(m.group(1))
        if "+" in m.group(0):
            days += 1
        return days, (today - datetime.timedelta(days=days)).isoformat()
    return None, ""


def parse_workday_spec(entry) -> Optional[dict]:
    """Normalizes a Workday board entry ('tenant|wdX|site|DisplayName' or dict) into a spec dict."""
    if isinstance(entry, dict):
        tenant = (entry.get("tenant") or "").strip()
        wd = (entry.get("wd") or "").strip()
        site = (entry.get("site") or "").strip()
        name = (entry.get("name") or tenant).strip()
    elif isinstance(entry, str):
        parts = [p.strip() for p in entry.split("|")]
        if len(parts) < 3:
            return None
        tenant, wd, site = parts[0], parts[1], parts[2]
        name = parts[3] if len(parts) >= 4 and parts[3] else tenant.replace("-", " ").title()
    else:
        return None
    if not (tenant and wd and site):
        return None
    return {"tenant": tenant, "wd": wd, "site": site, "name": name}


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


def fix_mojibake(text: str) -> str:
    """Repairs UTF-8-decoded-as-Latin-1/cp1252 mojibake (e.g. 'â\\x80\\x99', 'â€™', 'Â\\xa0') seen in feeds like RemoteOK."""
    if not text or not any(tok in text for tok in ("â\x80", "â€", "Ã", "Â\xa0", "Â ", "\nÂ\n")):
        return text
    for enc in ("latin-1", "cp1252"):
        try:
            return text.encode(enc).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    # Fallback when text mixes mojibake with already-valid Unicode or stripped NBSPs (lone '\nÂ\n')
    repls = (
        ("â\x80\x99", "'"), ("â\x80\x98", "'"), ("â\x80\x9c", '"'), ("â\x80\x9d", '"'),
        ("â\x80\x94", "—"), ("â\x80\x93", "–"), ("â\x80\xa2", "•"),
        ("â€™", "'"), ("â€˜", "'"), ("â€œ", '"'), ("â€\x9d", '"'),
        ("â€”", "—"), ("â€“", "–"), ("â€¢", "•"), ("Â\xa0", " "),
    )
    out = text
    for bad, good in repls:
        out = out.replace(bad, good)
    return re.sub(r"(?:^|\n)Â[ \t]*(?=\n|$)", "\n", out)
