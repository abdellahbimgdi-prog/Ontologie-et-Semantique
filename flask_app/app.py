#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
app.py — Plateforme Flask des mémoires et PFE de l'ESI.

Au démarrage (et à chaque « Recharger les données ») l'application :
  1. lit reports.json (produit par scrape_esihub.py),
  2. construit le graphe RDF avec l'ontologie (build_kb.py),
  3. calcule le catalogue (domaines, encadrants, organisations),
  4. applique le raisonneur OWL-RL pour la page SPARQL « avec inférences ».

Lancement (depuis le dossier qui contient esihub_data/) :
    pip install -r pfe_project/flask_app/requirements.txt
    python pfe_project/flask_app/app.py

Variables d'environnement :
    REPORTS_JSON   chemin de reports.json (sinon esihub_data/reports.json, sinon données de démo)
    REASON=0       désactive le raisonneur (démarrage plus rapide)
    ALLOW_SERVICE=1  autorise les requêtes fédérées SERVICE dans la page SPARQL
"""
from __future__ import annotations

import itertools
import json
import os
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, url_for
from rdflib import Graph

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import build_kb as kb  # noqa: E402

ONTO = HERE.parent / "esi_pfe_ontology.ttl"
QUERIES_FILE = HERE.parent / "queries.sparql"
PER_PAGE = 20
MAX_ROWS = 500

app = Flask(__name__, root_path=str(HERE))  # templates/ et static/ trouvés quel que soit le dossier de lancement
app.secret_key = os.getenv("SECRET_KEY", "dev-local-only")


def norm(s: str) -> str:
    return unicodedata.normalize("NFD", str(s or "")).encode("ascii", "ignore").decode().lower()


# --------------------------------------------------------------------------- #
# Magasin de données (graphe RDF + catalogue)
# --------------------------------------------------------------------------- #
class Store:
    def __init__(self) -> None:
        self.load()

    @staticmethod
    def find_json() -> Path | None:
        env = os.getenv("REPORTS_JSON")
        cands = [Path(env)] if env else [
            Path("esihub_data/reports.json"),
            HERE.parent / "esihub_data" / "reports.json",
            HERE / "esihub_data" / "reports.json",
        ]
        return next((p for p in cands if p.exists()), None)

    def load(self) -> None:
        path = self.find_json()
        self.demo = path is None
        self.source = str(path) if path else "sample_reports.json"
        records = json.loads(Path(path or HERE / "sample_reports.json").read_text(encoding="utf-8"))
        base = kb.build(records, ONTO, use_supervisors=True)
        data = kb.platform_data(base, records)

        inf = Graph()
        inf += base
        if os.getenv("REASON", "1") != "0":
            kb.reason(inf)

        for r in data["reports"]:
            r["_s"] = norm(" ".join([r["titre"], r["resume"], r["auteur"], " ".join(r["tags"]),
                                     " ".join(o["nom"] for o in r["organisations"])]))
        self.base, self.inf, self.data = base, inf, data
        self.by_id = {r["id"]: r for r in data["reports"]}
        self.bydom = {d["id"]: d for d in data["domains"]}
        self.kids: dict[str, list[str]] = {}
        for d in data["domains"]:
            if d["parent"]:
                self.kids.setdefault(d["parent"], []).append(d["id"])
        self.presets = self.load_presets()

    @staticmethod
    def load_presets() -> list[tuple[str, str]]:
        if not QUERIES_FILE.exists():
            return []
        blocks = re.split(r"^# =+ ", QUERIES_FILE.read_text(encoding="utf-8"), flags=re.M)[1:]
        out = []
        for b in blocks:
            title, _, q = b.partition("\n")
            out.append((title.strip(), q.strip()))
        return out

    def label(self, dom_id: str) -> str:
        return self.bydom.get(dom_id, {}).get("label", dom_id)


store = Store()


@app.context_processor
def inject():
    return {"store": store, "dlabel": store.label}


@app.template_global()
def qs(**kw):
    """URL de la page courante avec les paramètres modifiés (None = retirer)."""
    args = request.args.to_dict(flat=False)
    for k, v in kw.items():
        if v is None:
            args.pop(k, None)
        else:
            args[k] = v if isinstance(v, list) else [v]
    return url_for(request.endpoint, **args)


# --------------------------------------------------------------------------- #
# Catalogue
# --------------------------------------------------------------------------- #
def filtered(args) -> list[dict]:
    terms = norm(args.get("q", "")).split()
    doms = args.getlist("dom")
    promo, lang, org = args.get("promo", ""), args.get("lang", ""), args.get("org", "")
    enc, pdf = bool(args.get("enc")), bool(args.get("pdf"))
    out = []
    for r in store.data["reports"]:
        if not all(t in r["_s"] for t in terms):
            continue
        if doms and not any(d in r["domaines"] for d in doms):
            continue
        if promo and r["promotion"] != promo or lang and r["langue"] != lang:
            continue
        if org and not any(o["nom"] == org for o in r["organisations"]):
            continue
        if enc and not r["encadrants"] or pdf and not r["pdf_url"]:
            continue
        out.append(r)
    sort = args.get("sort", "titre")
    keys = {
        "titre": lambda r: norm(r["titre"]),
        "auteur": lambda r: norm(r["auteur"]),
        "org": lambda r: norm(r["organisations"][0]["nom"]) if r["organisations"] else "~",
    }
    if sort == "promo":
        out.sort(key=lambda r: (-int(r["promotion"] or 0) if str(r["promotion"]).isdigit() else 0, norm(r["titre"])))
    else:
        out.sort(key=keys.get(sort, keys["titre"]))
    return out


def tiles() -> list[tuple[str, str]]:
    R = store.data["reports"]
    orgs = {o["nom"] for r in R for o in r["organisations"]}
    enc = sum(1 for r in R if r["encadrants"])
    roots = sum(1 for d in store.data["domains"] if not d["parent"])
    return [
        (str(len(R)), "rapports"), (str(len(orgs)), "organisations"),
        (str(len(store.data["domains"])), f"domaines ({roots} principaux)"),
        (str(len({r["promotion"] for r in R if r["promotion"]})), "promotions"),
        (f"{round(100 * enc / len(R)) if R else 0} %", "avec encadrant identifié"),
    ]


@app.route("/")
def catalogue():
    L = filtered(request.args)
    page = max(1, request.args.get("page", 1, type=int))
    pages = max(1, -(-len(L) // PER_PAGE))
    page = min(page, pages)
    R = store.data["reports"]
    domtree = []

    def walk(d, depth):
        domtree.append({"id": d["id"], "label": d["label"], "depth": depth,
                        "n": sum(1 for r in R if d["id"] in r["domaines"])})
        for k in store.kids.get(d["id"], []):
            walk(store.bydom[k], depth + 1)

    for d in store.data["domains"]:
        if not d["parent"]:
            walk(d, 0)
    return render_template(
        "catalogue.html", reports=L[(page - 1) * PER_PAGE: page * PER_PAGE], total=len(L), page=page, pages=pages,
        tiles=tiles(), domtree=domtree, sel_doms=request.args.getlist("dom"),
        promos=sorted({r["promotion"] for r in R if r["promotion"]}, reverse=True),
        langs=sorted({r["langue"] for r in R if r["langue"]}),
        orgs=sorted({o["nom"] for r in R for o in r["organisations"]}, key=norm),
        a=request.args,
    )


@app.route("/rapport/<rid>")
def rapport(rid):
    r = store.by_id.get(rid) or abort(404)
    uri = kb.DATA["rapport_" + rid]
    nm = store.base.namespace_manager
    triples = sorted(((p.n3(nm), o.n3(nm)) for p, o in store.base.predicate_objects(uri)))
    return render_template("rapport.html", r=r, triples=triples, tiles=tiles())


# --------------------------------------------------------------------------- #
# Domaines, statistiques, relations
# --------------------------------------------------------------------------- #
@app.route("/domaines")
def domaines():
    R = store.data["reports"]
    mx = max([1] + [sum(1 for r in R if d["id"] in r["domaines"]) for d in store.data["domains"]])

    def node(d):
        return {"id": d["id"], "label": d["label"],
                "total": sum(1 for r in R if d["id"] in r["domaines"]),
                "own": sum(1 for r in R if d["id"] in r["domaines_directs"]),
                "children": [node(store.bydom[k]) for k in store.kids.get(d["id"], [])]}

    return render_template("domaines.html", tree=[node(d) for d in store.data["domains"] if not d["parent"]],
                           mx=mx, tiles=tiles())


def rows_from(counter, key=None, limit=None, sort_label=False):
    items = list(counter.items())
    items.sort(key=(lambda t: norm(t[0])) if sort_label else (lambda t: (-t[1], norm(t[0]))))
    if limit:
        items = items[:limit]
    mx = max([1] + [v for _, v in items])
    return [{"label": k, "value": v, "pct": round(100 * v / mx, 1), "filter": key} for k, v in items]


@app.route("/statistiques")
def statistiques():
    R = store.data["reports"]
    dom = Counter({store.label(d["id"]): sum(1 for r in R if d["id"] in r["domaines"]) for d in store.data["domains"]})
    dom = Counter({k: v for k, v in dom.items() if v})
    dom_rows = rows_from(dom, "dom")
    for row in dom_rows:  # la valeur du filtre est l'id du domaine, pas son libellé
        row["fval"] = next(d["id"] for d in store.data["domains"] if d["label"] == row["label"])
    blocks = [
        {"title": "Rapports par domaine", "sub": "Domaine et sous-domaines, trié par effectif", "rows": dom_rows},
        {"title": "Organisations d'accueil", "sub": "10 premières",
         "rows": rows_from(Counter(o["nom"] for r in R for o in r["organisations"]), "org", 10)},
        {"title": "Rapports par promotion", "sub": "Ordre chronologique",
         "rows": rows_from(Counter(r["promotion"] for r in R if r["promotion"]), "promo", sort_label=True)},
        {"title": "Mots-clés les plus fréquents", "sub": "12 premiers",
         "rows": rows_from(Counter(t for r in R for t in r["tags"]), None, 12)},
        {"title": "Langue des rapports", "sub": "",
         "rows": rows_from(Counter(r["langue"] for r in R if r["langue"]), "lang")},
    ]
    encs = Counter(e["nom"] for r in R for e in r["encadrants"])
    if encs:
        blocks.append({"title": "Encadrants les plus sollicités", "sub": "10 premiers, d'après le texte des PDF",
                       "rows": rows_from(encs, None, 10)})
    return render_template("statistiques.html", blocks=blocks, table=bool(request.args.get("tableau")), tiles=tiles())


@app.route("/relations")
def relations():
    R = store.data["reports"]
    oc = Counter(o["nom"] for r in R for o in r["organisations"]).most_common(10)
    doms = [{"id": d["id"], "label": d["label"], "n": sum(1 for r in R if d["id"] in r["domaines"])}
            for d in store.data["domains"] if not d["parent"]]
    doms = sorted((d for d in doms if d["n"]), key=lambda d: -d["n"])
    edges = []
    for i, (o, _) in enumerate(oc):
        for j, d in enumerate(doms):
            n = sum(1 for r in R if any(x["nom"] == o for x in r["organisations"]) and d["id"] in r["domaines"])
            if n:
                edges.append({"i": i, "j": j, "n": n, "o": o, "d": d["label"]})
    graph = {"orgs": [{"label": o, "n": n} for o, n in oc], "doms": doms, "edges": edges}
    return render_template("relations.html", graph=graph, tiles=tiles())


# --------------------------------------------------------------------------- #
# SPARQL en direct
# --------------------------------------------------------------------------- #
def run_sparql(text: str, use_inf: bool) -> dict:
    if re.search(r"\bSERVICE\b", text, re.I) and os.getenv("ALLOW_SERVICE") != "1":
        raise ValueError("Les requêtes SERVICE (fédérées) sont désactivées. Lancez l'application avec ALLOW_SERVICE=1 pour les autoriser.")
    g = store.inf if use_inf else store.base
    res = g.query(text)
    if res.type == "ASK":
        return {"kind": "ask", "value": bool(res.askAnswer)}
    if res.type == "CONSTRUCT":
        return {"kind": "construct", "n": len(res.graph), "ttl": res.graph.serialize(format="turtle")}
    cols = [str(v) for v in res.vars]
    rows = [["" if c is None else str(c) for c in row] for row in itertools.islice(res, MAX_ROWS + 1)]
    truncated = len(rows) > MAX_ROWS
    return {"kind": "select", "cols": cols, "rows": rows[:MAX_ROWS], "truncated": truncated}


@app.route("/sparql", methods=["GET", "POST"])
def sparql():
    text = request.values.get("q", "").strip()
    use_inf = request.values.get("graph", "inf") == "inf"
    if not text and store.presets:
        text = store.presets[0][1]
    result = error = None
    if request.method == "POST" and text:
        try:
            result = run_sparql(text, use_inf)
        except Exception as e:  # noqa: BLE001  (erreur de syntaxe ou d'exécution : on l'affiche)
            error = str(e)
    return render_template("sparql.html", q=text, use_inf=use_inf, result=result, error=error,
                           presets=store.presets, n_base=len(store.base), n_inf=len(store.inf), tiles=tiles())


# --------------------------------------------------------------------------- #
# API et rechargement
# --------------------------------------------------------------------------- #
@app.route("/api/reports")
def api_reports():
    return jsonify([{k: v for k, v in r.items() if k != "_s"} for r in filtered(request.args)])


@app.route("/api/domains")
def api_domains():
    return jsonify(store.data["domains"])


@app.route("/refresh", methods=["POST"])
def refresh():
    global store
    try:
        store = Store()
        flash(f"Données rechargées : {len(store.data['reports'])} rapports.")
    except Exception as e:  # noqa: BLE001
        flash(f"Échec du rechargement : {e}")
    return redirect(request.referrer or url_for("catalogue"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")), debug=False)
