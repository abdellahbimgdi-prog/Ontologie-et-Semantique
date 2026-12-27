#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scrape_esihub.py — Collecte des rapports de stage / PFE publiés sur https://esihub.net/reports/

Données préparatoires pour un projet Web sémantique (RDF / OWL / SPARQL).

Étapes :
  1. Parcourt la liste paginée  /reports/  puis  /reports/page/2/ ... /reports/page/N/
  2. Ouvre la fiche de chaque rapport et extrait les métadonnées
     (titre, ingénieur, organisation, langue, promotion, année, tags, résumé, lien PDF)
  3. (option) Télécharge les PDF (hébergés sur Google Drive) et en extrait le texte
  4. Exporte : reports.csv, reports.json, reports_tags.csv (relation rapport-tag)
     et (option) reports.ttl (RDF/Turtle prêt pour Protégé / rdflib / Jena)

Installation :
    pip install requests beautifulsoup4 lxml pypdf rdflib

Exemples :
    python scrape_esihub.py                         # métadonnées seulement (5 pages)
    python scrape_esihub.py --pdf                   # + téléchargement des PDF + texte
    python scrape_esihub.py --pdf --rdf             # + export RDF Turtle
    python scrape_esihub.py --pages 5 --delay 1.5 --out data_esi
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlparse, unquote

import requests
from bs4 import BeautifulSoup

BASE = "https://esihub.net"
LIST_URL = BASE + "/reports/"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; ESI-student-project/1.0; usage pédagogique)",
    "Accept-Language": "fr,en;q=0.8",
}

# URL d'une fiche : /reports/<slug>-<hash 32 hex>/
RE_DETAIL = re.compile(r"^/reports/(?!page/)[^/]+-[0-9a-f]{32}/?$", re.I)
RE_DRIVE = re.compile(r"drive\.google\.com/file/d/([\w-]+)")

# Étiquettes affichées sur la fiche (français / anglais) -> clé interne
LABELS = {
    "ingénieur": "auteur", "ingenieur": "auteur", "engineer": "auteur", "auteur": "auteur",
    "organisation": "organisation", "organization": "organisation", "organisme": "organisation",
    "langue": "langue", "language": "langue",
    "promotion": "promotion", "promo": "promotion",
    "année": "annee_cycle", "annee": "annee_cycle", "year": "annee_cycle",
    "tags": "tags_txt",
    "résumé": "resume", "resume": "resume", "abstract": "resume",
}
STOP_LABELS = {"report", "rapport"}  # début de la section PDF


# --------------------------------------------------------------------------- #
# Réseau
# --------------------------------------------------------------------------- #
def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def get(session: requests.Session, url: str, retries: int = 3, **kw) -> requests.Response:
    """GET avec nouvelles tentatives (back-off exponentiel)."""
    last: Optional[Exception] = None
    for i in range(retries):
        try:
            r = session.get(url, timeout=30, **kw)
            if r.status_code == 200:
                return r
            last = RuntimeError(f"HTTP {r.status_code}")
        except requests.RequestException as e:
            last = e
        time.sleep(2 ** i)
    raise RuntimeError(f"Échec GET {url}: {last}")


# --------------------------------------------------------------------------- #
# Utilitaires
# --------------------------------------------------------------------------- #
def clean(txt: str) -> str:
    return re.sub(r"\s+", " ", txt or "").strip()


def slugify(txt: str, maxlen: int = 60) -> str:
    txt = unicodedata.normalize("NFKD", txt).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-zA-Z0-9]+", "-", txt).strip("-").lower()[:maxlen] or "rapport"


def safe_filename(title: str, maxlen: int = 120) -> str:
    """Nom de fichier lisible basé sur le titre (accents conservés, caractères interdits retirés)."""
    t = unicodedata.normalize("NFC", title)
    t = re.sub(r"[^\w\s.-]", " ", t, flags=re.UNICODE).replace("_", " ")
    t = re.sub(r"\s+", " ", t).strip(" .-")
    return t[:maxlen].rstrip(" .-") or "rapport"


def report_id(url: str) -> str:
    """Identifiant = hash de 32 hex à la fin de l'URL."""
    m = re.search(r"([0-9a-f]{32})/?$", url, re.I)
    return m.group(1).lower() if m else hashlib.md5(url.encode()).hexdigest()


# --------------------------------------------------------------------------- #
# Liste paginée
# --------------------------------------------------------------------------- #
def page_url(n: int) -> str:
    return LIST_URL if n == 1 else f"{LIST_URL}page/{n}/"


def parse_listing(html: str) -> list[dict]:
    """Retourne [{url, texte_carte, tags}] pour une page de liste."""
    soup = BeautifulSoup(html, "lxml")
    found: dict[str, dict] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        path = urlparse(urljoin(BASE, href)).path
        if not RE_DETAIL.match(unquote(path)):
            continue
        url = urljoin(BASE, href)
        item = found.setdefault(url, {"url": url, "texte_carte": "", "tags": []})
        t = clean(a.get_text(" "))
        if len(t) > len(item["texte_carte"]):  # le lien-titre contient le texte, la vignette est vide
            item["texte_carte"] = t
            # tags : liens /tags/ dans le même conteneur (carte)
            card = a
            while card.parent is not None and card.parent.name not in ("body", "html"):
                urls = {urljoin(BASE, x["href"]) for x in card.parent.find_all("a", href=True)
                        if RE_DETAIL.match(unquote(urlparse(urljoin(BASE, x["href"])).path))}
                if len(urls) > 1:  # le parent contient plusieurs cartes : on s'arrête
                    break
                card = card.parent
            item["tags"] = [clean(x.get_text()) for x in card.select('a[href*="/tags/"]')]
    return list(found.values())


def detect_last_page(html: str, default: int) -> int:
    nums = [int(m) for m in re.findall(r"/reports/page/(\d+)/", html)]
    return max(nums) if nums else default


# --------------------------------------------------------------------------- #
# Fiche de détail
# --------------------------------------------------------------------------- #
def parse_detail(html: str, url: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    rec = {
        "id": report_id(url), "url": url, "titre": "", "auteur": "", "organisation": "",
        "langue": "", "promotion": "", "annee_cycle": "", "tags": [], "resume": "",
        "pdf_drive_id": "", "pdf_url": "",
    }

    h1 = soup.find("h1")
    if h1:
        rec["titre"] = clean(h1.get_text())
    elif soup.title:
        rec["titre"] = clean(soup.title.get_text().split("|")[0])

    # Lien PDF (Google Drive) : cherche dans tout le HTML (a, iframe, texte brut)
    m = RE_DRIVE.search(html)
    if m:
        rec["pdf_drive_id"] = m.group(1)
        rec["pdf_url"] = f"https://drive.google.com/file/d/{m.group(1)}/view"

    rec["tags"] = list(dict.fromkeys(clean(a.get_text()) for a in soup.select('a[href*="/tags/"]') if clean(a.get_text())))

    # Métadonnées « Étiquette / valeur » : on travaille sur le texte ligne par ligne
    for tag in soup(["script", "style", "nav", "footer", "iframe"]):
        tag.decompose()
    lines = [clean(l) for l in soup.get_text("\n").split("\n")]
    lines = [l for l in lines if l]

    i = 0
    while i < len(lines):
        raw = lines[i]
        low = raw.lower().rstrip(" :")
        # forme « Label: valeur » sur une seule ligne
        if ":" in raw:
            k, v = raw.split(":", 1)
            key = LABELS.get(k.strip().lower())
            if key and v.strip():
                rec.setdefault(key, "")
                if not rec.get(key):
                    rec[key] = v.strip()
                i += 1
                continue
        key = LABELS.get(low)
        if key and i + 1 < len(lines):
            # forme « Label » puis valeur(s) sur la ou les lignes suivantes
            vals = []
            j = i + 1
            while j < len(lines) and lines[j].lower().rstrip(" :") not in LABELS and lines[j].lower() not in STOP_LABELS:
                vals.append(lines[j])
                j += 1
                if key != "resume":  # valeur courte = 1 ligne
                    break
            if key != "tags_txt" and not rec.get(key):
                rec[key] = " ".join(vals)
            i = j
            continue
        i += 1

    if not rec["titre"] and lines:
        rec["titre"] = lines[0]
    return rec


# --------------------------------------------------------------------------- #
# PDF (Google Drive)
# --------------------------------------------------------------------------- #
def download_drive_pdf(session: requests.Session, file_id: str, dest: Path) -> bool:
    """Télécharge un fichier Drive public ; gère la page de confirmation antivirus."""
    if dest.exists() and dest.stat().st_size > 1000:
        return True
    url = "https://drive.usercontent.google.com/download"
    params = {"id": file_id, "export": "download", "confirm": "t", "uuid": str(uuid.uuid4())}
    try:
        r = get(session, url, params=params, stream=True)
        first = next(r.iter_content(chunk_size=8192), b"")
        if not first.startswith(b"%PDF"):
            # repli : ancienne URL uc?export=download
            r = get(session, "https://drive.google.com/uc", params={"export": "download", "id": file_id}, stream=True)
            first = next(r.iter_content(chunk_size=8192), b"")
            if not first.startswith(b"%PDF"):
                return False
        with open(dest, "wb") as f:
            f.write(first)
            for chunk in r.iter_content(chunk_size=1 << 16):
                f.write(chunk)
        return True
    except Exception as e:  # noqa: BLE001
        print(f"   ! PDF {file_id}: {e}", file=sys.stderr)
        return False


def extract_pdf_text(pdf: Path, max_pages: int = 400) -> tuple[str, int]:
    try:
        from pypdf import PdfReader
    except ImportError:
        print("pypdf manquant : pip install pypdf", file=sys.stderr)
        return "", 0
    try:
        reader = PdfReader(str(pdf))
        n = len(reader.pages)
        parts = []
        for p in reader.pages[:max_pages]:
            parts.append(p.extract_text() or "")
        return "\n\n".join(parts), n
    except Exception as e:  # noqa: BLE001
        print(f"   ! lecture PDF {pdf.name}: {e}", file=sys.stderr)
        return "", 0


# --------------------------------------------------------------------------- #
# Exports
# --------------------------------------------------------------------------- #
CSV_FIELDS = ["id", "titre", "auteur", "organisation", "langue", "promotion", "annee_cycle",
              "tags", "resume", "url", "pdf_url", "pdf_fichier", "pdf_nb_pages", "texte_fichier"]


def export_csv_json(records: list[dict], out: Path) -> None:
    with open(out / "reports.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in records:
            w.writerow({**r, "tags": "; ".join(r["tags"])})
    with open(out / "reports.json", "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
    with open(out / "reports_tags.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["id_rapport", "tag"])
        for r in records:
            for t in r["tags"]:
                w.writerow([r["id"], t])


def export_rdf(records: list[dict], out: Path) -> None:
    """Graphe RDF simple : Rapport, Ingenieur, Organisation, Tag (vocabulaire local `esi:`)."""
    try:
        from rdflib import Graph, Literal, Namespace, RDF, RDFS, XSD
    except ImportError:
        print("rdflib manquant : pip install rdflib (export RDF ignoré)", file=sys.stderr)
        return
    ESI = Namespace("http://example.org/esi#")
    DC = Namespace("http://purl.org/dc/terms/")
    g = Graph()
    g.bind("esi", ESI)
    g.bind("dcterms", DC)
    for cls in ("Rapport", "Ingenieur", "Organisation", "Tag"):
        g.add((ESI[cls], RDF.type, RDFS.Class))
    for r in records:
        rep = ESI["rapport_" + r["id"]]
        g.add((rep, RDF.type, ESI.Rapport))
        g.add((rep, DC.title, Literal(r["titre"])))
        if r["resume"]:
            g.add((rep, DC.abstract, Literal(r["resume"])))
        if r["langue"]:
            g.add((rep, DC.language, Literal(r["langue"])))
        if re.fullmatch(r"\d{4}", r["promotion"] or ""):
            g.add((rep, ESI.promotion, Literal(int(r["promotion"]), datatype=XSD.gYear)))
        if r["annee_cycle"]:
            g.add((rep, ESI.anneeCycle, Literal(r["annee_cycle"])))
        g.add((rep, ESI.url, Literal(r["url"], datatype=XSD.anyURI)))
        if r["pdf_url"]:
            g.add((rep, ESI.pdf, Literal(r["pdf_url"], datatype=XSD.anyURI)))
        if r["auteur"]:
            a = ESI["ing_" + slugify(r["auteur"])]
            g.add((a, RDF.type, ESI.Ingenieur))
            g.add((a, RDFS.label, Literal(r["auteur"])))
            g.add((rep, ESI.redigePar, a))
        if r["organisation"]:
            o = ESI["org_" + slugify(r["organisation"])]
            g.add((o, RDF.type, ESI.Organisation))
            g.add((o, RDFS.label, Literal(r["organisation"])))
            g.add((rep, ESI.realiseChez, o))
        for t in r["tags"]:
            tg = ESI["tag_" + slugify(t)]
            g.add((tg, RDF.type, ESI.Tag))
            g.add((tg, RDFS.label, Literal(t)))
            g.add((rep, ESI.aPourTag, tg))
    g.serialize(destination=str(out / "reports.ttl"), format="turtle")


# --------------------------------------------------------------------------- #
# Programme principal
# --------------------------------------------------------------------------- #
def main() -> None:
    ap = argparse.ArgumentParser(description="Scraper des rapports ESIHub")
    ap.add_argument("--pages", type=int, default=5, help="nombre de pages de liste (défaut 5)")
    ap.add_argument("--out", default="esihub_data", help="dossier de sortie")
    ap.add_argument("--delay", type=float, default=1.0, help="pause entre requêtes (s)")
    ap.add_argument("--pdf", action="store_true", help="télécharger les PDF et extraire le texte")
    ap.add_argument("--rdf", action="store_true", help="exporter aussi reports.ttl")
    args = ap.parse_args()

    out = Path(args.out)
    (out / "html").mkdir(parents=True, exist_ok=True)
    (out / "pdf").mkdir(exist_ok=True)
    (out / "texte").mkdir(exist_ok=True)
    s = make_session()

    # 1) Liste
    items: dict[str, dict] = {}
    last = args.pages
    n = 1
    while n <= last:
        url = page_url(n)
        print(f"[liste] page {n}/{last} -> {url}")
        html = get(s, url).text
        if n == 1:
            last = min(args.pages, detect_last_page(html, args.pages))
        for it in parse_listing(html):
            items.setdefault(it["url"], it)
        n += 1
        time.sleep(args.delay)
    print(f"→ {len(items)} rapports trouvés")

    # 2) Fiches
    records = []
    used_names: set[str] = set()
    for k, (url, it) in enumerate(items.items(), 1):
        rid = report_id(url)
        cache = out / "html" / f"{rid}.html"
        if cache.exists():
            html = cache.read_text(encoding="utf-8")
        else:
            html = get(s, url).text
            cache.write_text(html, encoding="utf-8")
            time.sleep(args.delay)
        rec = parse_detail(html, url)
        if not rec["tags"]:
            rec["tags"] = it["tags"]
        rec.update({"pdf_fichier": "", "pdf_nb_pages": "", "texte_fichier": ""})
        print(f"[fiche {k}/{len(items)}] {rec['titre'][:70]}")

        # 3) PDF
        if args.pdf and rec["pdf_drive_id"]:
            base = safe_filename(rec["titre"])
            if base.lower() in used_names:  # deux rapports au titre identique : on ajoute l'id court
                base = f"{base} - {rid[:8]}"
            used_names.add(base.lower())
            pdf_path = out / "pdf" / f"{base}.pdf"
            if download_drive_pdf(s, rec["pdf_drive_id"], pdf_path):
                rec["pdf_fichier"] = str(pdf_path)
                text, pages = extract_pdf_text(pdf_path)
                rec["pdf_nb_pages"] = pages
                if text.strip():
                    txt_path = out / "texte" / (pdf_path.stem + ".txt")
                    txt_path.write_text(text, encoding="utf-8")
                    rec["texte_fichier"] = str(txt_path)
            else:
                print("   ! PDF non téléchargeable (fichier privé ou quota Drive)", file=sys.stderr)
            time.sleep(args.delay)
        records.append(rec)

    # 4) Exports
    export_csv_json(records, out)
    if args.rdf:
        export_rdf(records, out)
    print(f"Terminé. Fichiers dans : {out.resolve()}")


if __name__ == "__main__":
    main()
