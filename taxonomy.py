#!/usr/bin/env python3
"""Field tags + seniority level classification for job postings.

Tags (a job can have several): Android, iOS, Cross-platform, AI, Backend, Full-stack,
QA, DevOps, Product, Solutions, GameDev.
Level: Junior | Mid | Senior | Unknown (from title first, then description years-of-experience).
"""

import re
from typing import Dict, List

TAG_RULES = [
    ("Android", r"android|jetpack|\bkmp\b|(?<!java or )(?<!java/)\bkotlin\b(?!\s+backend)"),
    ("iOS", r"\bios\b|\bswift\b|swiftui"),
    ("Cross-platform", r"flutter|react native|kotlin multiplatform|multiplatform|\bkmp\b|xamarin|\.net maui|ionic|cross[- ]platform|\bmobile (engineer|developer|desarrollador|tech lead|platform)|desarrollador(a)? (mobile|m[oó]vil)|ingeniero (mobile|m[oó]vil)"),
    ("AI", r"\bai\b|\bia\b|\bllm\b|genai|machine learning|\bml\b|prompt engineer|inteligencia artificial"),
    ("Backend", r"backend|back-end|back end|server[- ]side|\bapi (engineer|developer)|java developer|java engineer|kotlin backend|python (developer|engineer)|\.net (developer|engineer)|node\.?js|golang|\bgo (developer|engineer)|desarrollador(a)? java|desarrollador(a)? python"),
    ("Full-stack", r"full[- ]?stack"),
    ("QA", r"\bqa\b|automation engineer|\bsdet\b|quality assurance|test automation|automation tester|tester|calidad"),
    ("DevOps", r"devops|\bsre\b|site reliability|platform engineer|build engineer|release engineer|developer experience|\bdevex\b|ci/cd"),
    ("Product", r"product owner|product manager|product engineer|ingeniero de producto|technical product|delivery manager|project manager|scrum master"),
    ("Solutions", r"solutions? (engineer|architect|consultant)|sales engineer|technical account|forward deployed|customer engineer|support engineer|pre-?sales|implementation engineer|ingeniero de soluciones|arquitecto de soluciones"),
    ("GameDev", r"\bunity\b|\bunreal\b|\bgodot\b|game (developer|engineer|programmer)|gameplay|desarrollador(a)? de videojuegos|videojuegos"),
]
_TAG_RES = [(tag, re.compile(rx, re.IGNORECASE)) for tag, rx in TAG_RULES]

TAGS = [t for t, _ in TAG_RULES]

_JUNIOR_TITLE = re.compile(r"\b(junior|jr\.?|associate|entry[- ]level|graduate|trainee)\b", re.I)
_SENIOR_TITLE = re.compile(r"\b(senior|sr\.?|staff|principal|lead|l[ií]der|head|architect|arquitecto|manager|director)\b", re.I)
_MID_TITLE = re.compile(r"\b(mid|medior|semi[- ]?senior|ssr|intermediate|mid-level|ii)\b", re.I)
_YEARS = re.compile(r"(\d{1,2})\s*(?:\+|-\s*\d{1,2}\s*)?\s*(?:years?|a[nñ]os)", re.I)


def classify_tags(title: str, description: str = "") -> List[str]:
    """Title decides the tags; description only adds tags for keyword-strong cases (stack mentions)."""
    title = title or ""
    tags = [tag for tag, rx in _TAG_RES if rx.search(title)]
    # Pure backend Kotlin roles (e.g. "Backend Developer (Java or Kotlin)") are Backend, not Android
    tl = title.lower()
    if "Android" in tags and "android" not in tl and "mobile" not in tl and "kmp" not in tl and any(
        w in tl for w in ("backend", "back-end", "back end", "spring", "server")
    ):
        tags = [t for t in tags if t != "Android"]
        if "Backend" not in tags:
            tags.append("Backend")
    # 'Developer'/'Engineer' + Python/Java etc. without other signal -> still Backend
    if not tags and description:
        head = description[:600]
        tags = [tag for tag, rx in _TAG_RES if tag in ("Android", "iOS", "Cross-platform", "AI") and rx.search(head)][:2]
    return tags


def classify_level(title: str, description: str = "") -> str:
    title = title or ""
    if _JUNIOR_TITLE.search(title):
        return "Junior"
    if _MID_TITLE.search(title):
        return "Mid"
    if _SENIOR_TITLE.search(title):
        return "Senior"
    years = [int(m.group(1)) for m in _YEARS.finditer((description or "")[:3000]) if int(m.group(1)) <= 20]
    if years:
        y = min(years)
        return "Junior" if y <= 1 else "Mid" if y <= 4 else "Senior"
    return "Unknown"


def annotate(job: Dict) -> Dict:
    job["tags"] = classify_tags(job.get("title", ""), job.get("description", ""))
    job["level"] = classify_level(job.get("title", ""), job.get("description", ""))
    return job
