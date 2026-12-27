#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_kb.py — Construit la base de connaissances RDF à partir de reports.json (issu de scrape_esihub.py)

  1. charge l'ontologie (esi_pfe_ontology.ttl)
  2. crée les individus : rapports, ingénieurs, organisations, mots-clés, promotions
  3. relie chaque mot-clé à un domaine (dictionnaire de règles ci-dessous)
  4. (option) détecte les encadrants dans le texte des PDF
  5. (option) lance le raisonneur OWL-RL  -> inférences (domaines parents, RapportIA, inverses...)
  6. (option) exécute les requêtes SPARQL d'un fichier .sparql

Installation :  pip install rdflib owlrl

Exemples :
    python build_kb.py --json esihub_data/reports.json
    python build_kb.py --json esihub_data/reports.json --encadrants --reason --queries queries.sparql
"""
from __future__ import annotations

import argparse
import json
import re
import unicodedata
from pathlib import Path

from rdflib import Graph, Literal, Namespace, RDF, RDFS, XSD

PFE = Namespace("http://esi.ma/ontologie/pfe#")
DATA = Namespace("http://esi.ma/donnees/pfe#")

# --------------------------------------------------------------------------- #
# Règles de classification : mot-clé (regex, insensible à la casse) -> domaine
# L'ordre n'importe pas : un mot-clé peut indiquer plusieurs domaines.
# --------------------------------------------------------------------------- #
DOMAIN_RULES: dict[str, str] = {
    "Dom_DL":          r"deep learning|neural|\bcnn\b|\blstm\b|transformer|pytorch|tensorflow|\bbert\b|\bgan\b",
    "Dom_ML":          r"machine learning|\bml\b|classification|regression|clustering|xgboost|random forest|scikit|forecast|prédiction|prediction",
    "Dom_NLP":         r"\bnlp\b|natural language|text mining|sentiment|\bllm\b|chatbot|\brag\b|\blda\b|langage naturel",
    "Dom_Vision":      r"computer vision|\bimage|\byolo|opencv|object detection|vision par ordinateur",
    "Dom_IA":          r"\bai\b|\bia\b|artificial intelligence|intelligence artificielle|generative|générative",
    "Dom_DataScience": r"data science|data analy|data mining|statistic|analytics|big data|spark|hadoop|data engineering",
    "Dom_BI":          r"business intelligence|\bbi\b|power bi|\betl\b|data warehouse|dashboard|tableau|talend|olap",
    "Dom_Web":         r"\bweb\b|angular|\breact|\bvue|django|\bspring\b|laravel|\bnode|front-?end|back-?end|saas|\bapi\b|restful|\brest\b",
    "Dom_Mobile":      r"mobile|android|\bios\b|flutter",
    "Dom_DevOps":      r"devops|ci/cd|docker|kubernetes|jenkins|ansible|terraform|gitlab",
    "Dom_Cloud":       r"cloud|\baws\b|azure|\bgcp\b|google cloud|firebase",
    "Dom_Securite":    r"securit|sécurit|cyber|pentest|\bsiem\b|vulnerab",
    "Dom_GenieLogiciel": r"agile|scrum|\buml\b|software engineering|requirements|génie logiciel|quality|qualité",
}
RULES_RE = {d: re.compile(p, re.I) for d, p in DOMAIN_RULES.items()}
# Organisation = établissement d'enseignement si son nom contient l'un de ces mots, sinon entreprise
RE_EDU = re.compile(r"universit|université|facult|faculté|\bécole\b|\becole\b|school|institut|college|collège", re.I)


# --------------------------------------------------------------------------- #
def slug(txt: str) -> str:
    txt = unicodedata.normalize("NFKD", txt).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-zA-Z0-9]+", "-", txt).strip("-").lower() or "x"


def domains_for(text: str) -> list[str]:
    return [d for d, rx in RULES_RE.items() if rx.search(text)]


# --------------------------------------------------------------------------- #
# Détection (best effort) des encadrants dans le texte d'un PDF
# --------------------------------------------------------------------------- #
NAME = r"(?:(?:Pr|Dr|Prof|Mme|Mlle|Mr|M)\.?[ \t]+)?[A-ZÀ-Ý][\w'’\-]+(?:[ \t]+[A-ZÀ-Ý][\w'’\-]+){1,3}"  # une seule ligne
RE_ENC = re.compile(
    r"(?P<label>(?i:encadr[ée]e?s?\s+par|encadrant(?:e)?(?:\s+(?:p[ée]dagogique|acad[ée]mique|externe|professionnel(?:le)?|"
    r"en\s+entreprise))?|tuteur(?:\s+(?:p[ée]dagogique|acad[ée]mique|externe|en\s+entreprise))?|"
    r"supervis(?:ed\s+by|or)))\s*[:\-–]?\s*(?P<nom>" + NAME + r")"
)


def find_supervisors(text: str, limit: int = 6000) -> list[tuple[str, str]]:
    """Retourne [(nom, 'externe'|'pedagogique')] trouvés dans le début du document."""
    out, seen = [], set()
    for m in RE_ENC.finditer(text[:limit]):
        nom = re.sub(r"\s+", " ", m.group("nom")).strip()
        nom = re.sub(r"^(?:Pr|Dr|Prof|Mme|Mlle|Mr|M)\.?\s+", "", nom)
        if len(nom.split()) < 2 or nom.lower() in seen:
            continue
        seen.add(nom.lower())
        label = m.group("label").lower()
        kind = "externe" if re.search(r"extern|professionnel|entreprise", label) else "pedagogique"
        out.append((nom, kind))
    return out


# --------------------------------------------------------------------------- #
def build(records: list[dict], onto: Path, use_supervisors: bool) -> Graph:
    g = Graph()
    g.parse(onto, format="turtle")
    g.bind("pfe", PFE)
    g.bind("d", DATA)
    nb_enc = 0

    for r in records:
        rep = DATA["rapport_" + r["id"]]
        g.add((rep, RDF.type, PFE.RapportPFE))
        g.add((rep, PFE.titre, Literal(r["titre"], lang=None)))
        g.add((rep, RDFS.label, Literal(r["titre"])))
        if r.get("resume"):
            g.add((rep, PFE.resume, Literal(r["resume"])))
        if r.get("langue"):
            g.add((rep, PFE.langue, Literal(r["langue"])))
        if str(r.get("annee_cycle", "")).isdigit():
            g.add((rep, PFE.anneeCycle, Literal(int(r["annee_cycle"]), datatype=XSD.integer)))
        if r.get("url"):
            g.add((rep, PFE.urlFiche, Literal(r["url"], datatype=XSD.anyURI)))
        if r.get("pdf_url"):
            g.add((rep, PFE.urlPDF, Literal(r["pdf_url"], datatype=XSD.anyURI)))
        if str(r.get("pdf_nb_pages", "")).isdigit():
            g.add((rep, PFE.nbPages, Literal(int(r["pdf_nb_pages"]), datatype=XSD.integer)))

        # Auteur
        if r.get("auteur"):
            a = DATA["ing_" + slug(r["auteur"])]
            g.add((a, RDF.type, PFE.Ingenieur))
            g.add((a, PFE.nomComplet, Literal(r["auteur"])))
            g.add((rep, PFE.redigePar, a))

        # Organisation (peut contenir plusieurs entités séparées par des virgules)
        for org in [o.strip() for o in (r.get("organisation") or "").split(",") if o.strip()]:
            o = DATA["org_" + slug(org)]
            g.add((o, RDF.type, PFE.EtablissementEnseignement if RE_EDU.search(org) else PFE.Entreprise))
            g.add((o, RDFS.label, Literal(org)))
            g.add((rep, PFE.realiseChez, o))

        # Promotion
        if re.fullmatch(r"\d{4}", str(r.get("promotion", ""))):
            p = DATA["promo_" + r["promotion"]]
            g.add((p, RDF.type, PFE.Promotion))
            g.add((p, PFE.anneePromotion, Literal(r["promotion"], datatype=XSD.gYear)))
            g.add((rep, PFE.appartientAPromotion, p))

        # Mots-clés -> domaines (la chaîne de propriétés OWL propage ensuite au rapport)
        for tag in r.get("tags", []):
            mc = DATA["mc_" + slug(tag)]
            g.add((mc, RDF.type, PFE.MotCle))
            g.add((mc, RDFS.label, Literal(tag)))
            g.add((rep, PFE.aPourMotCle, mc))
            for d in domains_for(tag):
                g.add((mc, PFE.indiqueDomaine, PFE[d]))

        # Repli : aucun domaine via les mots-clés -> on regarde titre + résumé
        has_dom = any(domains_for(t) for t in r.get("tags", []))
        if not has_dom:
            for d in domains_for(f"{r['titre']} {r.get('resume', '')}"):
                g.add((rep, PFE.appartientAuDomaine, PFE[d]))

        # Encadrants (texte du PDF)
        if use_supervisors and r.get("texte_fichier") and Path(r["texte_fichier"]).exists():
            text = Path(r["texte_fichier"]).read_text(encoding="utf-8", errors="ignore")
            for nom, kind in find_supervisors(text):
                e = DATA["enc_" + slug(nom)]
                cls = PFE.EncadrantExterne if kind == "externe" else PFE.EncadrantPedagogique
                prop = PFE.encadreExternePar if kind == "externe" else PFE.encadrePedagogiquePar
                g.add((e, RDF.type, cls))
                g.add((e, PFE.nomComplet, Literal(nom)))
                g.add((rep, prop, e))
                nb_enc += 1
    print(f"→ {len(records)} rapports, {len(g)} triplets, {nb_enc} liens d'encadrement détectés")
    return g


def platform_data(g: Graph, records: list[dict]) -> dict:
    """Calcule les données de la plateforme web. À appeler AVANT le raisonnement :
    les chemins SPARQL (sousDomaineDe*, chaîne mot-clé -> domaine) reproduisent les inférences."""
    from collections import defaultdict

    P = "PREFIX pfe: <http://esi.ma/ontologie/pfe#> PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> "
    short = lambda u: str(u).split("#")[-1]  # noqa: E731

    domains = [
        {"id": short(d), "label": str(lbl), "parent": short(par) if par else None}
        for d, lbl, par in g.query(P + "SELECT ?d ?l ?p WHERE { ?d a pfe:Domaine ; rdfs:label ?l . OPTIONAL { ?d pfe:sousDomaineDe ?p } }")
    ]
    doms = defaultdict(set)   # rapport -> domaines (avec parents)
    direct = defaultdict(set)  # rapport -> domaines directs
    for r, d in g.query(P + """SELECT DISTINCT ?r ?d WHERE {
        { ?r pfe:appartientAuDomaine ?x } UNION { ?r pfe:aPourMotCle/pfe:indiqueDomaine ?x }
        ?x pfe:sousDomaineDe* ?d }"""):
        doms[short(r)].add(short(d))
    for r, d in g.query(P + """SELECT DISTINCT ?r ?d WHERE {
        { ?r pfe:appartientAuDomaine ?d } UNION { ?r pfe:aPourMotCle/pfe:indiqueDomaine ?d } }"""):
        direct[short(r)].add(short(d))
    encs = defaultdict(list)
    for r, n, c in g.query(P + """SELECT ?r ?n ?c WHERE { ?r pfe:encadrePedagogiquePar|pfe:encadreExternePar ?e .
        ?e pfe:nomComplet ?n ; a ?c . FILTER(?c IN (pfe:EncadrantPedagogique, pfe:EncadrantExterne)) }"""):
        encs[short(r)].append({"nom": str(n), "type": "externe" if short(c) == "EncadrantExterne" else "pédagogique"})
    orgs = defaultdict(list)
    for r, lbl, c in g.query(P + """SELECT ?r ?l ?c WHERE { ?r pfe:realiseChez ?o . ?o rdfs:label ?l ; a ?c .
        FILTER(?c IN (pfe:Entreprise, pfe:EtablissementEnseignement)) }"""):
        orgs[short(r)].append({"nom": str(lbl), "type": "établissement" if short(c) == "EtablissementEnseignement" else "entreprise"})

    reports = []
    for r in records:
        k = "rapport_" + r["id"]
        reports.append({
            "id": r["id"], "titre": r["titre"], "auteur": r.get("auteur", ""),
            "organisations": orgs.get(k, []), "langue": r.get("langue", ""),
            "promotion": r.get("promotion", ""), "annee_cycle": r.get("annee_cycle", ""),
            "tags": r.get("tags", []), "resume": r.get("resume", ""),
            "url": r.get("url", ""), "pdf_url": r.get("pdf_url", ""),
            "nb_pages": r.get("pdf_nb_pages") or None,
            "domaines": sorted(doms.get(k, [])), "domaines_directs": sorted(direct.get(k, [])),
            "encadrants": encs.get(k, []),
        })
    return {"domains": domains, "reports": reports}


def export_platform_json(g: Graph, records: list[dict], out: Path) -> None:
    """Écrit platform_data.json (lu par la page statique)."""
    data = platform_data(g, records)
    (out / "platform_data.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"→ platform_data.json : {len(data['reports'])} rapports, {len(data['domains'])} domaines")


def reason(g: Graph) -> Graph:
    try:
        import owlrl
    except ImportError:
        raise SystemExit("owlrl manquant : pip install owlrl")
    before = len(g)
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics, axiomatic_triples=False, datatype_axioms=False).expand(g)
    print(f"→ raisonnement OWL-RL : {before} -> {len(g)} triplets (+{len(g) - before} inférés)")
    return g


def run_queries(g: Graph, path: Path, limit_rows: int = 15) -> None:
    blocks = re.split(r"^# =+ ", path.read_text(encoding="utf-8"), flags=re.M)[1:]
    for b in blocks:
        title, _, q = b.partition("\n")
        print(f"\n=== {title.strip()} ===")
        try:
            res = g.query(q)
        except Exception as e:  # noqa: BLE001
            print("   erreur :", e)
            continue
        if res.type == "ASK":
            print("   ->", res.askAnswer)
        elif res.type == "CONSTRUCT":
            print(f"   -> {len(res.graph)} triplets construits")
        else:
            for i, row in enumerate(res):
                if i >= limit_rows:
                    print("   ...")
                    break
                print("  ", " | ".join("" if v is None else str(v) for v in row))


def main() -> None:
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default="esihub_data/reports.json")
    ap.add_argument("--onto", default=str(here / "esi_pfe_ontology.ttl"))
    ap.add_argument("--out", default="kb")
    ap.add_argument("--encadrants", action="store_true", help="détecter les encadrants dans les PDF")
    ap.add_argument("--reason", action="store_true", help="raisonneur OWL-RL")
    ap.add_argument("--queries", help="fichier .sparql à exécuter")
    args = ap.parse_args()

    records = json.loads(Path(args.json).read_text(encoding="utf-8"))
    out = Path(args.out)
    out.mkdir(exist_ok=True)

    g = build(records, Path(args.onto), args.encadrants)
    g.serialize(out / "pfe_kb.ttl", format="turtle")
    g.serialize(out / "pfe_kb.rdf", format="xml")  # RDF/XML : s'ouvre directement dans Protégé
    export_platform_json(g, records, out)  # données de la plateforme web

    if args.reason:
        g = reason(g)
        g.serialize(out / "pfe_kb_inferred.ttl", format="turtle")
    if args.queries:
        run_queries(g, Path(args.queries))
    print(f"Fichiers écrits dans {out.resolve()}")


if __name__ == "__main__":
    main()
