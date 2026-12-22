#!/usr/bin/env python3
"""
Met à jour automatiquement news.json pour tawjihpostbac.ma (100% GRATUIT).
- Collecte les vraies actualités récentes (RSS avec pubDate <= 30 jours).
- Rejette les pages guides génériques (sans date) et les doublons.
- 1 SEUL appel batch à Gemini (gemini-3.5-flash-lite) sans google_search.
- Aucune dépendance externe (bibliothèque standard Python 3 uniquement).
"""

import email.utils
import json
import os
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

NEWS_FILE = "news.json"
MAX_ITEMS = 12
MAX_AGE_DAYS = 30
GEMINI_MODEL = "gemini-3.5-flash-lite"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# Domaines dont les images contiennent souvent un badge/logo tiers : on les ignore
BLOCKED_IMAGE_DOMAINS = ("tawjihnet.net",)

# Forcer IPv4 pour éviter "[Errno 101] Network is unreachable" sur GitHub Actions
_orig_getaddrinfo = socket.getaddrinfo
def _ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    return _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
socket.getaddrinfo = _ipv4_getaddrinfo


def http_get(url: str, timeout: int = 15) -> tuple[str, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "fr-FR,fr;q=0.9,ar;q=0.8,en;q=0.5",
        },
    )
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.read().decode("utf-8", errors="replace"), (resp.geturl() or url)


def strip_html(text: str) -> str:
    clean = re.sub(r"<script[\s\S]*?</script>", " ", text or "", flags=re.IGNORECASE)
    clean = re.sub(r"<style[\s\S]*?</style>", " ", clean, flags=re.IGNORECASE)
    clean = re.sub(r"<[^>]+>", " ", clean)
    clean = clean.replace("&nbsp;", " ").replace("&amp;", "&").replace("&#039;", "'").replace("&quot;", '"')
    return re.sub(r"\s+", " ", clean).strip()


def is_clean_image(url: str) -> bool:
    if not url:
        return False
    low = url.lower().strip()
    if not (low.startswith("https://") or low.startswith("http://")):
        return False
    if any(dom in low for dom in BLOCKED_IMAGE_DOMAINS):
        return False
    if any(skip in low for skip in ("favicon", "sprite", "1x1", "blank.")):
        return False
    return True


def extract_meta_image(html: str, base_url: str) -> str:
    patterns = (
        r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image(?::secure_url)?["\']',
        r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image["\']',
    )
    for pat in patterns:
        m = re.search(pat, html, re.IGNORECASE)
        if m:
            candidate = urllib.parse.urljoin(base_url, m.group(1).strip())
            if is_clean_image(candidate):
                return candidate
    return ""


def parse_pubdate(raw_date: str) -> datetime | None:
    if not raw_date:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(raw_date.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def fetch_rss(feed_url: str, source_name: str, limit: int = 8) -> list[dict]:
    items = []
    try:
        xml_text, _ = http_get(feed_url, timeout=12)
        root = ET.fromstring(xml_text)
    except Exception as err:
        print(f"[WARN] {source_name} RSS inaccessible : {err}")
        return items

    cutoff = datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)
    blocked = any(d in feed_url.lower() for d in BLOCKED_IMAGE_DOMAINS)

    for node in root.findall(".//item")[:limit]:
        title = strip_html(node.findtext("title") or "")
        link = (node.findtext("link") or "").strip()
        desc = strip_html(node.findtext("description") or "")[:450]
        pub_raw = (node.findtext("pubDate") or "").strip()
        pub_dt = parse_pubdate(pub_raw)

        if pub_dt and pub_dt < cutoff:
            continue

        iso_date = pub_dt.strftime("%Y-%m-%d") if pub_dt else ""
        img = ""
        if not blocked:
            enc = node.find("enclosure")
            if enc is not None and "image" in (enc.attrib.get("type") or ""):
                img = enc.attrib.get("url", "")
            if not img:
                m = re.search(r'<img[^>]+src=["\'](https?://[^"\']+)["\']', node.findtext("description") or "")
                if m:
                    img = m.group(1)
            if not is_clean_image(img):
                img = ""
        if title and link.startswith("http"):
            items.append({
                "source": source_name,
                "title": title,
                "desc": desc,
                "url": link,
                "date": iso_date,
                "image": img,
            })
    print(f"[INFO] {source_name} (RSS <= {MAX_AGE_DAYS}j) : {len(items)} article(s) récent(s).")
    return items


def collect_candidates(seen_urls: set[str]) -> list[dict]:
    raw = []
    raw += fetch_rss("https://www.tawjihnet.net/actualites/feed/", "Tawjihnet FR", limit=10)
    raw += fetch_rss("https://www.tawjihnet.net/actualites-/feed/", "Tawjihnet AR", limit=10)

    unique = []
    local_seen = set(seen_urls)
    for item in raw:
        key = item["url"].rstrip("/").lower()
        if key in local_seen:
            continue
        local_seen.add(key)
        unique.append(item)
    return unique[:15]


def parse_json_array(text: str) -> list[dict]:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        m = re.search(r"\[[\s\S]*\]", text)
        if m:
            try:
                data = json.loads(m.group(0))
                return data if isinstance(data, list) else []
            except json.JSONDecodeError:
                pass
    return []


def batch_analyze_with_gemini(candidates: list[dict], existing_titles: list[str], api_key: str) -> list[dict]:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    slim = [
        {"i": idx, "source": c["source"], "date": c["date"], "title": c["title"], "desc": c["desc"][:280]}
        for idx, c in enumerate(candidates)
    ]
    already = "\n".join(f"- {t}" for t in existing_titles[:12]) or "- (aucune)"

    prompt = f"""Nous sommes le {today}. Tu es le rédacteur en chef de TawjihPostBac (tawjihpostbac.ma), portail marocain d'orientation post-bac.

Actualités DÉJÀ publiées sur le site (ne JAMAIS répéter le même sujet / concours / bourse) :
{already}

Nouveaux articles bruts datés :
{json.dumps(slim, ensure_ascii=False)}

RÈGLES STRICTES :
1. Garde UNIQUEMENT de VRAIES nouvelles annonces récentes (concours ouverts, résultats, listes d'attente, bourses MaBourse/Minhaty/étranger, prolongations de délai).
2. REJETTE tout guide général, page de présentation, ou sujet déjà publié ci-dessus (y compris si le titre est différent).
3. Maximum 4 nouveaux articles. S'il n'y a rien de vraiment nouveau, renvoie [].

Réponds UNIQUEMENT par un tableau JSON valide (sans ```json) avec ces clés exactes :
- "i": integer (index d'origine)
- "date": string "YYYY-MM-DD" (garde la vraie date de l'article)
- "title_fr": string (titre court et précis en français, max 80 caractères)
- "title_ar": string (titre court et précis en arabe, max 80 caractères)
- "summary_fr": string (1 phrase factuelle en français sans inventer de date, max 150 caractères)
- "summary_ar": string (même phrase en arabe, max 150 caractères)"""

    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={api_key}"
    )
    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.1},
    }).encode("utf-8")

    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    raw_text = "\n".join(p.get("text", "") for p in parts if "text" in p)
    selected = parse_json_array(raw_text)

    results = []
    for s in selected:
        if not isinstance(s, dict) or not isinstance(s.get("i"), int):
            continue
        idx = s["i"]
        if idx < 0 or idx >= len(candidates):
            continue
        src = candidates[idx]
        img = src.get("image", "")
        if not img and not any(d in src["url"].lower() for d in BLOCKED_IMAGE_DOMAINS):
            try:
                html, final_url = http_get(src["url"], timeout=8)
                img = extract_meta_image(html, final_url)
            except Exception:
                pass
        results.append({
            "date": (s.get("date") or src["date"] or today).strip()[:10],
            "title_fr": (s.get("title_fr") or src["title"]).strip(),
            "title_ar": (s.get("title_ar") or src["title"]).strip(),
            "summary_fr": (s.get("summary_fr") or "").strip(),
            "summary_ar": (s.get("summary_ar") or "").strip(),
            "url": src["url"],
            "image": img,
        })
    return results


def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("GEMINI_API_KEY manquante dans les variables d'environnement.")

    existing = []
    if os.path.isfile(NEWS_FILE):
        with open(NEWS_FILE, "r", encoding="utf-8") as f:
            existing = json.load(f)

    seen_urls = {x.get("url", "").rstrip("/").lower() for x in existing if x.get("url")}
    existing_titles = [x.get("title_fr") or x.get("title_ar") or "" for x in existing]
    candidates = collect_candidates(seen_urls)
    print(f"[INFO] Total nouveaux candidats datés : {len(candidates)}")

    if not candidates:
        print("Aucune nouvelle actualité récente trouvée.")
        return

    try:
        added = batch_analyze_with_gemini(candidates, existing_titles, api_key)
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")[:400]
        print(f"[ERROR] HTTP {err.code} depuis Gemini API: {body}")
        raise SystemExit(1)
    except Exception as err:
        print(f"[ERROR] Erreur Gemini: {err}")
        raise SystemExit(1)

    if not added:
        print("Aucune nouvelle actualité pertinente retenue.")
        return

    merged = (added + existing)[:MAX_ITEMS]
    merged.sort(key=lambda x: x.get("date", ""), reverse=True)
    with open(NEWS_FILE, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
    print(f"Ajouté {len(added)} nouvelle(s) actualité(s) dans {NEWS_FILE}.")


if __name__ == "__main__":
    main()
