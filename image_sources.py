#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Free, real-image sources shared by the long and short pipelines.

Why this exists
---------------
NASA's library only covers space/earth subjects, and Pollinations now answers
GitHub-hosted runners with HTTP 402, so non-space episodes used to fall back to
generic starfields. Wikimedia Commons has real photos/diagrams for every field
the channel covers (physics, history, biology, consciousness), needs no API key,
and returns the license + author metadata we must credit on YouTube.

The Commons API host is blocked on some networks, so every lookup goes through
the Wikipedia API instead (namespace 6 = File), which proxies the same files.

Public API
----------
wiki_image(query, dest)            -> credit dict or None
append_credits(description, list)  -> description with a credits block
"""
from __future__ import annotations

import io
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image, ImageOps

UA = "AhsinAkhlaqBot/1.0 (https://github.com/NO-NAME7861/ahsin-ikhlaq)"
API = "https://en.wikipedia.org/w/api.php"

_BAD_WORDS = re.compile(
    r"logo|icon|map\b|diagram|chart|scheme|symbol|flag|coat of arms|"
    r"screenshot|poster|cover|scan of|title page",
    re.I,
)

# Hard block: anything sexual or nude. A Dec 2026 episode pulled a Wikimedia
# Commons art photo (nude "Geekography" Ethereum portrait) and got the channel
# a Community Guidelines strike + 1-week upload freeze. Never again: if the
# file title, description or categories mentions any of these, skip the file.
_UNSAFE = re.compile(
    r"\b(?:nude|nudes|nudity|nudist\w*|naked|erotic\w*|porn\w*|sex|sexual\w*|"
    r"sexy|sensual\w*|sensuality|provocative|lingerie|bikini\w*|swimwear|"
    r"swimsuit\w*|topless|bottomless|underwear|panties|fetish\w*|bdsm|"
    r"bondage|pin[- ]?ups?|playboy|glamour|boudoir|burlesque|escort\w*|"
    r"prostitut\w*|cheesecake|strip(?:per|ping|tease)s?|breasts?|nipples?|"
    r"buttocks|genitals?|penis|vagina|vulva|orgasm\w*|nsfw|r-?rated|"
    r"x-?rated|adult\s+(?:model|film|video|actress|star|content)|"
    r"geekography|nude portrayals)\b",
    re.I,
)


def _clean_html(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value or "")
    text = (text.replace("&amp;", "&").replace("&quot;", '"')
                .replace("&#039;", "'").replace("&nbsp;", " "))
    return re.sub(r"\s+", " ", text).strip()


def _clean_artist(value: str) -> str:
    text = _clean_html(value)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"\S+@\S+", "", text)
    text = re.sub(r"\s+", " ", text).strip(" ,;")
    if len(text) > 70:
        text = text[:67].rsplit(" ", 1)[0].rstrip(" ,;") + "…"
    return text


def _api(params: dict, timeout: int = 30):
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _download(url: str, dest: Path, timeout: int = 60) -> bool:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    if len(raw) < 12_000:
        raise RuntimeError("image too small")
    img = Image.open(io.BytesIO(raw))
    img.load()
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGB")
    elif img.mode != "RGB":
        img = img.convert("RGB")
    # save as JPEG even though the caller uses a .png name: ffmpeg and Pillow
    # both sniff the bytes, and JPEG keeps the work dir small.
    img.save(dest, "JPEG", quality=92, optimize=True)
    return True


def wiki_image(query: str, dest, width: int = 1600):
    """Search Commons via the Wikipedia API and download the best real image.

    Returns {"title", "artist", "license", "url"} for attribution, or None.
    """
    query = (query or "").strip()
    if not query:
        return None
    try:
        data = _api({
            "action": "query",
            "generator": "search",
            "gsrsearch": f"filetype:bitmap {query}",
            "gsrnamespace": "6",
            "gsrlimit": "12",
            "prop": "imageinfo",
            "iiprop": "url|mime|size|extmetadata",
            "iiurlwidth": str(width),
            "format": "json",
        })
    except Exception:
        return None

    pages = (data.get("query") or {}).get("pages") or {}
    words = [w.lower() for w in re.findall(r"[A-Za-z]{3,}", query)][:5]
    ranked = []
    for page in pages.values():
        info = (page.get("imageinfo") or [{}])[0]
        mime = info.get("mime") or ""
        if mime not in ("image/jpeg", "image/png"):
            continue
        w = int(info.get("width") or 0)
        h = int(info.get("height") or 0)
        if w < 900 or h < 500:
            continue
        title = (page.get("title") or "").replace("File:", "").strip()
        url = info.get("thumburl") or info.get("url")
        if not title or not url:
            continue
        low = title.lower()
        meta = info.get("extmetadata") or {}
        desc = _clean_html((meta.get("ImageDescription") or {}).get("value", ""))
        cats = _clean_html((meta.get("Categories") or {}).get("value", ""))
        if _UNSAFE.search(" ".join((title, desc, cats))):
            continue
        score = 3 * sum(1 for wd in words if wd in low)
        score += 2 if mime == "image/jpeg" else 0
        score += 1 if w >= 1200 else 0
        score += 1 if 1.15 <= w / max(1, h) <= 2.1 else 0
        if _BAD_WORDS.search(low):
            score -= 3
        ranked.append((score, url, title, meta))

    ranked.sort(key=lambda item: -item[0])
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    for _, url, title, meta in ranked[:3]:
        try:
            _download(url, dest)
            artist = _clean_artist((meta.get("Artist") or {}).get("value", ""))
            license_name = _clean_html((meta.get("LicenseShortName") or {}).get("value", ""))[:40]
            return {
                "title": title,
                "artist": artist or "Wikimedia Commons contributor",
                "license": license_name or "see file page",
                "url": "https://commons.wikimedia.org/wiki/File:" +
                       urllib.parse.quote(title.replace(" ", "_"), safe="(),-_'"),
            }
        except Exception:
            continue
    return None


def append_credits(description: str, credits, limit: int = 4900) -> str:
    """Append a compact attribution block, deduped and capped to YouTube's limit."""
    base = (description or "").rstrip()
    seen, lines = set(), []
    for credit in credits or []:
        if not credit:
            continue
        title = credit.get("title") or ""
        if not title or title in seen:
            continue
        seen.add(title)
        lines.append(f"• {title} — {credit.get('artist') or 'Wikimedia Commons'} "
                     f"({credit.get('license') or 'see file page'}) {credit.get('url') or ''}".rstrip())
    if not lines:
        return base

    header = "\n\nImage credits (Wikimedia Commons):\n"
    room = limit - len(base) - len(header)
    if room <= 40:
        return base
    kept = []
    for line in lines:
        if len(line) + 1 > room:
            break
        kept.append(line)
        room -= len(line) + 1
    if not kept:
        return base
    return base + header + "\n".join(kept)
