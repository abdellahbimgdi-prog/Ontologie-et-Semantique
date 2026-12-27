#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_platform.py — Lance toute la chaîne en une commande :
    1. installe les dépendances manquantes
    2. scrape esihub.net si esihub_data/reports.json n'existe pas encore
    3. construit le graphe RDF, lance le raisonneur et démarre la plateforme Flask
    4. ouvre le navigateur sur la plateforme

Usage (depuis n'importe quel dossier) :
    python run_platform.py                 # scrape si besoin (métadonnées), puis plateforme
    python run_platform.py --pdf           # scrape avec téléchargement des PDF (encadrants détectés)
    python run_platform.py --rescrape      # refait le scraping même si les données existent
    python run_platform.py --demo          # plateforme avec données fictives, sans scraping
    python run_platform.py --port 5001 --no-browser
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import socket
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEPS = {"flask": "flask", "rdflib": "rdflib", "owlrl": "owlrl", "requests": "requests",
        "bs4": "beautifulsoup4", "lxml": "lxml", "pypdf": "pypdf"}


def ensure_deps() -> None:
    missing = [pip for mod, pip in DEPS.items() if importlib.util.find_spec(mod) is None]
    if missing:
        print(f"[1/3] Installation des dépendances manquantes : {', '.join(missing)}")
        try:
            subprocess.check_call([sys.executable, "-m", "pip", "install", *missing])
        except subprocess.CalledProcessError:
            subprocess.check_call([sys.executable, "-m", "pip", "install", "--break-system-packages", *missing])
    else:
        print("[1/3] Dépendances présentes.")


def run_scraper(pdf: bool, pages: int) -> bool:
    cmd = [sys.executable, str(HERE / "scrape_esihub.py"), "--out", "esihub_data", "--pages", str(pages)]
    if pdf:
        cmd.append("--pdf")
    print("[2/3] Scraping de https://esihub.net/reports/ (quelques minutes selon la connexion)…")
    try:
        return subprocess.call(cmd) == 0
    except KeyboardInterrupt:
        return False


def free_port(start: int) -> int:
    for p in range(start, start + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:  # rien n'écoute : le port est libre
                return p
    raise SystemExit(f"Aucun port libre entre {start} et {start + 19}. Utilisez --port.")


def main() -> None:
    ap = argparse.ArgumentParser(description="Plateforme des mémoires et PFE de l'ESI")
    ap.add_argument("--pdf", action="store_true", help="télécharger les PDF pendant le scraping")
    ap.add_argument("--pages", type=int, default=5, help="nombre de pages de liste à scraper")
    ap.add_argument("--rescrape", action="store_true", help="refaire le scraping")
    ap.add_argument("--demo", action="store_true", help="données fictives, sans scraping")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--no-browser", action="store_true", help="ne pas ouvrir le navigateur")
    args = ap.parse_args()

    os.chdir(HERE)  # les chemins relatifs (esihub_data/, texte/) sont toujours résolus depuis ici
    ensure_deps()

    reports = HERE / "esihub_data" / "reports.json"
    if args.demo:
        os.environ.pop("REPORTS_JSON", None)
        print("[2/3] Mode démo : données fictives.")
    else:
        if args.rescrape or not reports.exists():
            ok = run_scraper(args.pdf, args.pages)
            if not ok or not reports.exists():
                print("\n! Le scraping a échoué (connexion ? site inaccessible ?).")
                print("  La plateforme démarre avec des données fictives. Relancez plus tard, ou copiez un")
                print(f"  reports.json existant dans : {reports}\n")
        else:
            print(f"[2/3] Données existantes utilisées : {reports} (--rescrape pour les refaire)")
        if reports.exists():
            os.environ["REPORTS_JSON"] = str(reports)

    print("[3/3] Construction du graphe RDF et du catalogue…")
    sys.path.insert(0, str(HERE / "flask_app"))
    import app as platform  # noqa: E402  (construit le graphe au chargement)

    port = free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    print(f"\n{'=' * 60}\n  Plateforme prête : {url}\n  Arrêt : Ctrl+C\n{'=' * 60}\n")
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    platform.app.run(host="127.0.0.1", port=port, debug=False)


if __name__ == "__main__":
    main()
