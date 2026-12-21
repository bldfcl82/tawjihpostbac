#!/usr/bin/env python3
"""
Met à jour automatiquement news.json pour tawjihpostbac.ma
via l'API Gemini avec Google Search Grounding (aucun blocage IP GitHub Actions / HTTP 503).
Aucune dépendance externe requise (bibliothèque standard Python 3 uniquement).
"""

import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

NEWS_FILE = "news.json"
MAX_ITEMS = 12
GEMINI_MODEL = "gemini-3.5-flash-lite"
USER_AGENT = "Mozilla/5.0 (compatible; TawjihPostBacBot/2.0; +https://tawjihpostbac.ma)"

# Domaines dont les images contiennent un logo/badge tiers : on les ignore pour afficher le visuel Tawjih Post-Bac
BLOCKED_IMAGE_DOMAINS = ("tawjihnet.net",)

# Force IPv4 pour éviter "[Errno 101] Network is unreachable" sur GitHub Actions
_orig_getaddrinfo = socket.getaddrinfo
def _ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    return _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
socket.getaddrinfo = _ipv4_getaddrinfo


def is_clean_image(url: str) -> bool:
    if not url:
        return False
    low = url.lower().strip()
    if not (low.startswith("https://") or low.startswith("http://")):
        return False
    if any(dom in low for dom in BLOCKED_IMAGE_DOMAINS):
        return False
    if any(skip in low for skip in ("favicon", "sprite", "1x1", "blank.", "google.com/images")):
        return False
    return True


def extract_og_image(article_url: str) -> str:
    """Essaie de récupérer l'image officielle (og:image / twitter:image) d'un article hors domaines bloqués."""
    if not article_url or any(dom in article_url.lower() for dom in BLOCKED_IMAGE_DOMAINS):
        return ""
    try:
        req = urllib.request.Request(article_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=10) as resp:
            final_url = resp.geturl() or article_url
            if any(dom in final_url.lower() for dom in BLOCKED_IMAGE_DOMAINS):
                return ""
            html = resp.read().decode("utf-8", errors="replace")
        patterns = (
            r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image(?::secure_url)?["\']',
            r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image["\']',
        )
        for pat in patterns:
            m = re.search(pat, html, re.IGNORECASE)
            if m:
                candidate = urllib.parse.urljoin(final_url, m.group(1).strip())
                if is_clean_image(candidate):
                    return candidate
    except Exception:
        pass
    return ""


def parse_json_array(text: str) -> list[dict]:
    """Extrait proprement un tableau JSON depuis la réponse texte de Gemini."""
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


def fetch_news_via_gemini_search(api_key: str, existing_titles: list[str]) -> list[dict]:
    """Utilise Gemini + Google Search Grounding pour récupérer les dernières actualités marocaines d'orientation."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    already = "\n".join(f"- {t}" for t in existing_titles[:10]) or "- (aucune)"

    prompt = f"""Nous sommes le {today}. Tu es le rédacteur en chef de TawjihPostBac (tawjihpostbac.ma), portail marocain d'orientation post-bac.

Utilise la recherche Google pour trouver les **3 à 5 actualités les plus récentes et confirmées** (des 30 derniers jours) concernant :
- **mabourse.enssup.gov.ma** (bourses d'études à l'étranger : Hongrie, Chine, Sénégal, Québec, etc., résultats et délais)
- **Minhaty** (résultats, rendez-vous carte Minhaty 2026)
- **tawjihnet.net** (actualités orientation bac et étudiants Maroc : concours, seuils, bourses)
- **Campus France Maroc**, **Parcoursup 2027**, **UM6P**, **enssup.gov.ma**, **9rayti.com**

Actualités DÉJÀ présentes sur le site (ne PAS les répéter) :
{already}

Réponds UNIQUEMENT par un tableau JSON valide (sans texte avant ni après, sans ```json) contenant jusqu'à 5 objets avec ces clés exactes :
- "date": string au format "YYYY-MM-DD"
- "title_fr": string (titre court en français, max 80 caractères)
- "title_ar": string (titre court en arabe, max 80 caractères)
- "summary_fr": string (1 phrase factuelle en français, sans inventer de date, max 160 caractères)
- "summary_ar": string (même phrase factuelle en arabe, max 160 caractères)
- "url": string (URL officielle réelle de la source, commençant par https://)

Si aucune nouvelle actualité pertinente n'est trouvée, renvoie []."""

    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={api_key}"
    )
    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.1},
    }).encode("utf-8")

    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    raw_text = "\n".join(p.get("text", "") for p in parts if "text" in p)
    print(f"[INFO] Réponse Gemini reçue ({len(raw_text)} caractères).")
    items = parse_json_array(raw_text)

    results = []
    for it in items:
        if not isinstance(it, dict):
            continue
        url = (it.get("url") or "").strip()
        title_fr = (it.get("title_fr") or "").strip()
        title_ar = (it.get("title_ar") or "").strip()
        if not (url.startswith("https://") and (title_fr or title_ar)):
            continue
        img = extract_og_image(url)
        results.append({
            "date": (it.get("date") or today).strip()[:10],
            "title_fr": title_fr,
            "title_ar": title_ar,
            "summary_fr": (it.get("summary_fr") or "").strip(),
            "summary_ar": (it.get("summary_ar") or "").strip(),
            "url": url,
            "image": img,
        })
    return results


def normalize_key(s: str) -> str:
    return re.sub(r"\W+", "", (s or "").lower())


def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("GEMINI_API_KEY manquante dans les variables d'environnement.")

    existing = []
    if os.path.isfile(NEWS_FILE):
        with open(NEWS_FILE, "r", encoding="utf-8") as f:
            existing = json.load(f)

    seen_urls = {x.get("url", "").rstrip("/").lower() for x in existing if x.get("url")}
    seen_titles = {normalize_key(x.get("title_fr", "")) for x in existing if x.get("title_fr")}
    existing_titles = [x.get("title_fr") or x.get("title_ar") or "" for x in existing]

    try:
        candidates = fetch_news_via_gemini_search(api_key, existing_titles)
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")[:400]
        print(f"[ERROR] HTTP {err.code} depuis Gemini API: {body}")
        raise SystemExit(1)
    except Exception as err:
        print(f"[ERROR] Échec Gemini Search: {err}")
        raise SystemExit(1)

    added = []
    for item in candidates:
        u = item["url"].rstrip("/").lower()
        t = normalize_key(item["title_fr"])
        if u in seen_urls or (t and t in seen_titles):
            continue
        added.append(item)
        seen_urls.add(u)
        if t:
            seen_titles.add(t)

    if not added:
        print("Aucune nouvelle actualité pertinente trouvée.")
        return

    merged = (added + existing)[:MAX_ITEMS]
    merged.sort(key=lambda x: x.get("date", ""), reverse=True)
    with open(NEWS_FILE, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
    print(f"Ajouté {len(added)} nouvelle(s) actualité(s) dans {NEWS_FILE}.")


if __name__ == "__main__":
    main()
