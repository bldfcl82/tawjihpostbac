#!/usr/bin/env python3
"""
Met à jour automatiquement news.json pour tawjihpostbac.ma (100% GRATUIT).
- Collecte directe sur les sites marocains d'orientation (MaBourse, Campus France Maroc, 9rayti, Tawjih Pro, CursusSup, Tawjihnet).
- 1 SEUL appel batch à Gemini (gemini-3.5-flash-lite) sans google_search pour filtrer, résumer et traduire FR/AR.
- Aucune dépendance externe (bibliothèque standard Python 3 uniquement).
"""

import json
import os
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

NEWS_FILE = "news.json"
MAX_ITEMS = 12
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


def fetch_rss(feed_url: str, source_name: str, limit: int = 5) -> list[dict]:
    items = []
    try:
        xml_text, _ = http_get(feed_url, timeout=12)
        root = ET.fromstring(xml_text)
    except Exception as err:
        print(f"[WARN] {source_name} RSS inaccessible : {err}")
        return items

    blocked = any(d in feed_url.lower() for d in BLOCKED_IMAGE_DOMAINS)
    for node in root.findall(".//item")[:limit]:
        title = strip_html(node.findtext("title") or "")
        link = (node.findtext("link") or "").strip()
        desc = strip_html(node.findtext("description") or "")[:400]
        pub = (node.findtext("pubDate") or "").strip()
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
            items.append({"source": source_name, "title": title, "desc": desc, "url": link, "raw_date": pub, "image": img})
    print(f"[INFO] {source_name} (RSS) : {len(items)} article(s) récupéré(s).")
    return items


def fetch_html_links(page_url: str, source_name: str, link_pattern: str, limit: int = 5) -> list[dict]:
    """Extrait des titres/liens depuis une page HTML d'actualités officielle."""
    items = []
    try:
        html, final_url = http_get(page_url, timeout=15)
    except Exception as err:
        print(f"[WARN] {source_name} HTML inaccessible : {err}")
        return items

    seen = set()
    for m in re.finditer(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>([\s\S]{10,400}?)</a>', html, re.IGNORECASE):
        href = urllib.parse.urljoin(final_url, m.group(1).strip())
        if not re.search(link_pattern, href, re.IGNORECASE):
            continue
        if href in seen:
            continue
        title = strip_html(m.group(2))
        if len(title) < 18 or len(title) > 180:
            continue
        seen.add(href)
        items.append({"source": source_name, "title": title, "desc": "", "url": href, "raw_date": "", "image": ""})
        if len(items) >= limit:
            break
    print(f"[INFO] {source_name} (HTML) : {len(items)} lien(s) récupéré(s).")
    return items


def collect_candidates(seen_urls: set[str]) -> list[dict]:
    raw = []
    # 1. MaBourse (portail officiel des bourses d'études)
    raw += fetch_html_links("https://mabourse.enssup.gov.ma/programmes", "MaBourse Programmes", r"mabourse\.enssup\.gov\.ma/(programme|bourse|avis)", limit=5)
    raw += fetch_html_links("https://mabourse.enssup.gov.ma/avis", "MaBourse Avis", r"mabourse\.enssup\.gov\.ma/(avis|programme|bourse)", limit=4)
    # 2. 9rayti.com (orientation Maroc)
    raw += fetch_rss("https://www.9rayti.com/feed", "9rayti", limit=5)
    # 3. Campus France Maroc
    raw += fetch_html_links("https://www.maroc.campusfrance.org/recherche/type/actualite", "Campus France Maroc", r"maroc\.campusfrance\.org/[a-z0-9-]+", limit=4)
    # 4. Tawjih Pro (concours et actualités Maroc)
    raw += fetch_html_links("https://tawjih.pro/fr/actualites", "Tawjih Pro FR", r"tawjih\.pro/fr/", limit=4)
    raw += fetch_html_links("https://tawjih.pro/concours/", "Tawjih Pro Concours", r"tawjih\.pro/concours/", limit=4)
    # 5. CursusSup (portail officiel + site d'actualités)
    raw += fetch_html_links("https://www.cursussup.com/", "CursusSup Actualités", r"cursussup\.com/[a-z0-9-]+", limit=4)
    raw += fetch_html_links("https://www.cursussup.gov.ma/", "CursusSup Officiel", r"cursussup\.gov\.ma/", limit=3)
    # 6. Tawjihnet (tentative optionnelle IPv4, images bloquées)
    raw += fetch_rss("https://www.tawjihnet.net/actualites/feed/", "Tawjihnet FR", limit=4)
    raw += fetch_rss("https://www.tawjihnet.net/actualites-/feed/", "Tawjihnet AR", limit=4)

    # Fallback spécial MaBourse si la page est une SPA (pas de liens HTML classiques)
    if not any("MaBourse" in x["source"] for x in raw):
        try:
            html, _ = http_get("https://mabourse.enssup.gov.ma/", timeout=12)
            txt = strip_html(html)[:1500]
            if len(txt) > 80:
                raw.append({
                    "source": "MaBourse Officiel",
                    "title": "Actualités et bourses MaBourse",
                    "desc": txt[:600],
                    "url": "https://mabourse.enssup.gov.ma/",
                    "raw_date": "",
                    "image": "",
                })
        except Exception as err:
            print(f"[WARN] MaBourse accueil inaccessible : {err}")

    unique = []
    local_seen = set(seen_urls)
    for item in raw:
        key = item["url"].rstrip("/").lower()
        if key in local_seen:
            continue
        local_seen.add(key)
        unique.append(item)
    return unique[:18]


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


def batch_analyze_with_gemini(candidates: list[dict], api_key: str) -> list[dict]:
    """1 SEUL appel Gemini (sans google_search) pour économiser 100% de la quota gratuite."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    slim = [
        {"i": idx, "source": c["source"], "title": c["title"], "desc": c["desc"][:280], "raw_date": c["raw_date"]}
        for idx, c in enumerate(candidates)
    ]

    prompt = f"""Nous sommes le {today}. Tu es le rédacteur de TawjihPostBac (tawjihpostbac.ma), portail marocain d'orientation post-bac.
Voici une liste brute d'articles récupérés aujourd'hui :
{json.dumps(slim, ensure_ascii=False)}

Sélectionne UNIQUEMENT les articles pertinents pour les bacheliers/étudiants marocains (concours, seuils, bourses MaBourse/Minhaty, inscriptions, Campus France, Parcoursup, UM6P). Maximum 5 articles.
Réponds UNIQUEMENT par un tableau JSON valide (sans ```json) avec ces clés exactes :
- "i": integer (index de l'article d'origine)
- "date": string "YYYY-MM-DD" (déduite de raw_date ou "{today}")
- "title_fr": string (titre court en français, max 80 caractères)
- "title_ar": string (titre court en arabe, max 80 caractères)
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
            "date": (s.get("date") or today).strip()[:10],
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
    candidates = collect_candidates(seen_urls)
    print(f"[INFO] Total nouveaux candidats récupérés : {len(candidates)}")

    if not candidates:
        print("Aucune nouvelle actualité trouvée sur les sources accessibles.")
        return

    try:
        added = batch_analyze_with_gemini(candidates, api_key)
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
