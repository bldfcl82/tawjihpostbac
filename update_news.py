#!/usr/bin/env python3
"""
Met à jour automatiquement news.json pour tawjihpostbac.ma
via des flux RSS publics + l'API Gemini (Google AI Studio).
Aucune dépendance externe requise (bibliothèque standard Python 3 uniquement).
"""

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

# 1. Sources RSS surveillées (portails marocains + flux Google Actualités ciblés Maroc)
RSS_SOURCES = [
    "https://www.tawjihnet.net/actualites/feed/",
    "https://www.tawjihnet.net/actualites-/feed/",
    "https://news.google.com/rss/search?q="
    + urllib.parse.quote("site:enssup.gov.ma OR site:maroc.campusfrance.org OR site:9rayti.com concours bac maroc")
    + "&hl=fr&gl=MA&ceid=MA:fr",
    "https://news.google.com/rss/search?q="
    + urllib.parse.quote("مباريات ما بعد الباكالوريا المغرب OR توجيه نت")
    + "&hl=ar&gl=MA&ceid=MA:ar",
]

NEWS_FILE = "news.json"
MAX_ITEMS = 12
GEMINI_MODEL = "gemini-2.5-flash"
USER_AGENT = "TawjihPostBacBot/1.0 (+https://tawjihpostbac.ma)"


def http_get(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def strip_html(text: str) -> str:
    clean = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", clean).strip()


def extract_og_image(article_url: str) -> str:
    """Récupère l'image principale (og:image) d'un article si disponible."""
    try:
        html = http_get(article_url, timeout=10)
        m = re.search(
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\'](https?://[^"\']+)["\']',
            html,
            re.IGNORECASE,
        ) or re.search(
            r'<meta[^>]+content=["\'](https?://[^"\']+)["\'][^>]+property=["\']og:image["\']',
            html,
            re.IGNORECASE,
        )
        return m.group(1) if m else ""
    except Exception:
        return ""


def fetch_rss_items(feed_url: str, limit: int = 6) -> list[dict]:
    items = []
    try:
        xml_text = http_get(feed_url)
        root = ET.fromstring(xml_text)
    except Exception as err:
        print(f"[WARN] Flux inaccessible ({feed_url}): {err}")
        return items

    for node in root.findall(".//item")[:limit]:
        title = (node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        desc = strip_html(node.findtext("description") or "")[:600]
        pub = (node.findtext("pubDate") or "").strip()

        img = ""
        enc = node.find("enclosure")
        if enc is not None and "image" in (enc.attrib.get("type") or ""):
            img = enc.attrib.get("url", "")
        if not img:
            m_img = re.search(r'<img[^>]+src=["\'](https?://[^"\']+)["\']', node.findtext("description") or "")
            if m_img:
                img = m_img.group(1)
        if not img and link and "news.google.com" not in link:
            img = extract_og_image(link)

        if title and link:
            items.append({
                "raw_title": title,
                "url": link,
                "raw_desc": desc,
                "raw_date": pub,
                "image": img,
            })
    return items


def analyze_with_gemini(item: dict, api_key: str) -> dict | None:
    """Filtre, résume et traduit l'actualité en FR et AR via Gemini."""
    prompt = f"""Tu es l'éditeur du site marocain d'orientation TawjihPostBac (tawjihpostbac.ma).
Analyse cette actualité brute :
- Titre : {item['raw_title']}
- Description : {item['raw_desc']}
- Date brute : {item['raw_date']}

Réponds uniquement en JSON valide avec ces clés exactes :
- "relevant": boolean (true UNIQUEMENT si cela concerne l'orientation, les concours, inscriptions, bourses, seuils ou examens post-bac 2026/2027 au Maroc ou pour bacheliers marocains)
- "date": string au format YYYY-MM-DD (utilise la date brute ou "{datetime.now(timezone.utc).strftime('%Y-%m-%d')}")
- "title_fr": string (titre court et clair en français, max 80 caractères)
- "title_ar": string (titre court et clair en arabe, max 80 caractères)
- "summary_fr": string (résumé fidèle en 1 phrase en français, sans inventer de dates ni de chiffres absents du texte, max 150 caractères)
- "summary_ar": string (même résumé fidèle en arabe, max 150 caractères)"""

    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={api_key}"
    )
    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
    }).encode("utf-8")

    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
        if not parsed.get("relevant"):
            return None
        return {
            "date": parsed.get("date") or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "title_fr": parsed["title_fr"],
            "title_ar": parsed["title_ar"],
            "summary_fr": parsed["summary_fr"],
            "summary_ar": parsed["summary_ar"],
            "url": item["url"],
            "image": item.get("image", ""),
        }
    except Exception as err:
        print(f"[WARN] Erreur Gemini pour {item['url']}: {err}")
        return None


def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("GEMINI_API_KEY manquante dans les variables d'environnement.")

    existing = []
    if os.path.isfile(NEWS_FILE):
        with open(NEWS_FILE, "r", encoding="utf-8") as f:
            existing = json.load(f)

    seen_urls = {x.get("url") for x in existing if x.get("url")}
    added = []

    for feed in RSS_SOURCES:
        for raw in fetch_rss_items(feed):
            if raw["url"] in seen_urls:
                continue
            processed = analyze_with_gemini(raw, api_key)
            if processed:
                added.append(processed)
                seen_urls.add(raw["url"])

    if not added:
        print("Aucune nouvelle actualité pertinente.")
        return

    merged = (added + existing)[:MAX_ITEMS]
    with open(NEWS_FILE, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
    print(f"Ajouté {len(added)} nouvelle(s) actualité(s) dans {NEWS_FILE}.")


if __name__ == "__main__":
    main()