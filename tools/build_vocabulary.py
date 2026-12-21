#!/usr/bin/env python3
"""Refresh config/vocabulary.yml from the public sitemaps of Thermor and competitors.

Only NEW product names are added (prompt: false, correct: true, review: true); existing
entries, their variants and your manual edits are never touched. Review the new entries,
then in the app click "Importer les nouveaux termes" (or POST /api/vocabulary/import).

    pip install requests pyyaml
    python tools/build_vocabulary.py --dry-run     # show what would be added
    python tools/build_vocabulary.py               # update config/vocabulary.yml

Polite by design: a handful of sitemap files per site, a pause between requests,
and robots.txt crawl-delay respected.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
import unicodedata
from datetime import date
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests
import yaml

UA = "Mozilla/5.0 (compatible; vocabulary-builder/1.0)"
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FILE = ROOT / "config" / "vocabulary.yml"

# Words that describe a variant, not a product family name
STOP = set("""electrique electriques chauffage central mixte chrome inox vertical horizontal modele blanc aluminium
sans avec regulation symetrique asymetrique gauche droite premium ihd elico pvd air ailettes double simple plinthe
finition anodise lcd ir prog timerprog irs gf if nf f ecodesign pivot miroir pack xs voile unite interieure exterieure
murale murales console gainable cassette basse moyenne pression compact wifi net r32 r290 fs wh s2 m s eau chaude
digital connect connecte connectee pilotage intelligent noir et a.i a.i.""".split())

SITES = {
    "Thermor": {
        "base": "https://www.thermor.fr",
        "sitemaps": ["/sitemap/sitemap_thermor_fr_product_1.xml", "/sitemap/sitemap_thermor_fr_product_2.xml"],
        "match": r"/produits/(?!services|accessoires)[^/]+/[^/]+/([^/?]+)/",
    },
    "Atlantic": {
        "base": "https://www.atlantic.fr",
        "sitemaps": ["/sitemap-atlantic-1.xml", "/sitemap-atlantic-2.xml"],
        "match": r"atlantic\.fr/(?:Chauffer|Climatiser|Ventiler|La-marque/Nos-anciens-produits)[^?]*/([A-Z][A-Za-z0-9.]+(?:-[A-Za-z0-9.]+)*)$",
    },
    "Noirot": {
        "base": "https://www.noirot.fr",
        "sitemaps": ["/sitemap.xml"],
        "match": r"/produit/(?:[^/]+/)*([^/?]+)$",
    },
    "Acova": {
        "base": "https://www.acova.fr",
        "sitemaps": ["/sitemap.xml"],
        "match": r"acova\.fr/(?:radiateurs[^/]*/[^/]+/)?([a-z0-9-]+)-\d{5}$",
    },
    "Ariston": {
        "base": "https://www.ariston.com",
        "sitemaps": ["/fr-fr/sitemap-pages-fr-fr-product.xml"],
        "match": r"/fr-fr/produits/[^/]+/[^/]+/([^/?]+)$",
    },
    "Daikin": {
        "base": "https://www.daikin.fr",
        "sitemaps": ["/sitemap.xml"],
        "match": r"/(?:products|produits)/[^?]*?/?(daikin-[a-z0-9-]+|[a-z]+-[a-z]+)\.html$",
    },
}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in s if not unicodedata.combining(c)))


def fetch(session: requests.Session, url: str, delay: float) -> str:
    time.sleep(delay)
    r = session.get(url, timeout=30)
    r.raise_for_status()
    return r.text


def locs(xml: str) -> list[str]:
    return [m.strip() for m in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", xml)]


def crawl_delay(session: requests.Session, base: str) -> float:
    try:
        txt = session.get(base + "/robots.txt", timeout=15).text
        m = re.search(r"(?im)^crawl-delay:\s*(\d+)", txt)
        return float(m.group(1)) if m else 2.0
    except requests.RequestException:
        return 2.0


def family(slug: str) -> str | None:
    words = re.split(r"[-_]", unquote(slug).lower())
    out = []
    for w in words:
        if w in STOP or re.fullmatch(r"\d+(kw|w|l)?", w):
            if out and re.fullmatch(r"\d", w):  # keep generation numbers: "aeromax 6"
                out.append(w)
                continue
            break
        out.append(w)
    name = " ".join(out).strip()
    if len(norm(name)) < 3:
        return None
    return " ".join(p.capitalize() if not p.isdigit() else p for p in name.split())


def scrape(brand: str, cfg: dict) -> set[str]:
    s = requests.Session()
    s.headers["User-Agent"] = UA
    delay = min(crawl_delay(s, cfg["base"]), 10.0)
    names: set[str] = set()
    for path in cfg["sitemaps"]:
        try:
            xml = fetch(s, cfg["base"] + path, delay)
        except requests.RequestException as e:
            print(f"  ! {brand}: {path}: {e}", file=sys.stderr)
            continue
        urls = locs(xml)
        if "<sitemapindex" in xml:  # one level of index
            sub = []
            for u in urls[:8]:
                try:
                    sub += locs(fetch(s, u, delay))
                except requests.RequestException:
                    pass
            urls = sub
        for u in urls:
            m = re.search(cfg["match"], u)
            if m and (n := family(m.group(1))):
                names.add(n)
    return names


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", type=Path, default=DEFAULT_FILE)
    ap.add_argument("--sites", nargs="*", default=list(SITES), help=f"subset of {list(SITES)}")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    doc = yaml.safe_load(args.file.read_text(encoding="utf-8")) if args.file.exists() else {"terms": []}
    known = {norm(t["term"]) for t in doc["terms"]}
    known |= {norm(v) for t in doc["terms"] for v in t.get("variants", [])}

    added = []
    for brand in args.sites:
        cfg = SITES[brand]
        print(f"- {brand} ({cfg['base']})")
        found = scrape(brand, cfg)
        new = sorted(n for n in found if norm(n) not in known)
        print(f"  {len(found)} names found, {len(new)} new")
        for n in new:
            known.add(norm(n))
            added.append({"term": n, "kind": "produit", "brand": brand, "prompt": False, "correct": True,
                          "review": True, "source": f"{cfg['base']} (sitemap, {date.today():%d/%m/%Y})"})

    for t in added:
        print(f"  + {t['brand']}: {t['term']}")
    if args.dry_run or not added:
        print(f"{len(added)} new terms" + (" (dry run, nothing written)" if args.dry_run else ""))
        return
    doc["terms"].extend(added)
    args.file.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=200), encoding="utf-8")
    print(f"{len(added)} new terms written to {args.file}. Review them (review: true), then import in the app.")


if __name__ == "__main__":
    main()
