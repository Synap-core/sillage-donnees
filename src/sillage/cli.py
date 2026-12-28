"""`uv run sillage collect <source|all>` | `build` | `aggregates` | `economie` | `pays` | `mesures` | `radar` | `biens` | `financeurs` | `medias-flux` | `medias-reperes` | `avis` | `check` | `pages` | `votes` | `aides-presse` | `communes` | `carte` | `innovation` | `arbre` | `propriete` | `possede` | `contrats` | `publish` | `publish-contrats` | `maison` | `publish-maison` | `pistes`."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .runlog import RunLog


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="sillage", description="Collecteurs Sillage")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect", help="télécharge une source (ou all ; files : les fichiers dont `build` a besoin) en instantané brut daté")
    c.add_argument("source")
    b = sub.add_parser("build", help="entrepôt DuckDB + agrégats JSON")
    b.add_argument("--offline", action="store_true", help="n'interroge pas l'API entreprises (cache seul)")
    sub.add_parser("aggregates", help="réécrit les agrégats JSON depuis l'entrepôt existant (lecture seule)")
    sub.add_parser("economie", help="flux, séries, récessions et tests de Sillage Économie (sources Eurostat seules)")
    sub.add_parser("pays", help="« le pays en quelques chiffres » : dix séries Eurostat, six zones (out/pays/pays.json)")
    sub.add_parser("mesures", help="mesures publiques et chocs datés autour de chaque récession (curated/economie-mesures.yaml → out/pod/economie-mesures.json)")
    sub.add_parser("radar", help="délibérations, élus et mandats de Bordeaux pour le Radar (out/pod/radar-*.json)")
    sub.add_parser("biens", help="locaux de Bordeaux appartenant à des organismes publics → out/pod/radar-biens.json")
    sub.add_parser("financeurs", help="valide curated/innovation-financeurs.yaml (financeurs des avancées Innovation, sourcés)")
    mf = sub.add_parser("medias-flux", help="lit les flux RSS/Atom du panel Médias (métadonnées seules) et regroupe en sujets quand assez de médias sont ouverts")
    mf.add_argument("--no-fetch", action="store_true", help="ne lit aucun flux : regroupe seulement ce qui est déjà stocké")
    sub.add_parser("medias-modele", help="télécharge le modèle de phrases épinglé (révision et hash) pour regrouper les titres")
    mm = sub.add_parser("medias-mesure", help="mesure le regroupement en sujets sur la référence lue à la main (précision, rappel)")
    mm.add_argument("--half", choices=["tune", "test", "both"], default="tune", help="tune par défaut; test = la moitié gardée, à lire une seule fois")
    mh = sub.add_parser("medias-historique", help="nombre d'articles du panel par jour, média et rubrique, ajouté à l'historique publié → out/pages/medias-historique.json")
    mh.add_argument("--retrait", action="store_true", help="une seule fois : sort de l'historique publié les médias retirés du suivi (sans effet ensuite)")
    mr = sub.add_parser("medias-reperes", help="propriété des médias, identité CPPAP et vérifications publiées → out/pod/medias-reperes.json")
    mr.add_argument("--offline", action="store_true", help="ne télécharge rien : dérive des derniers instantanés")
    av = sub.add_parser("avis", help="relie les contrats affichés à l'avis d'attribution officiel (BOAMP) → out/avis/index.json")
    av.add_argument("--slices", type=int, default=None, help="au plus N mois d'avis téléchargés pendant cette exécution (reprise possible)")
    av.add_argument("--no-fetch", action="store_true", help="ne télécharge rien : relie avec les mois déjà gardés")
    sub.add_parser("check", help="dérive de schéma + rapprochements + validation des agrégats")
    pg = sub.add_parser("pages", help="fichiers Radar et Médias du site → out/pages/radar.json, medias.json")
    pg.add_argument("--only", choices=["radar", "medias"])
    sub.add_parser("votes", help="votes des groupes de l'Assemblée, scrutin par scrutin → out/pages/votes.json + votes/ballots-NNN.json")
    sub.add_parser("aides-presse", help="aides publiques à la presse par titre et par groupe → out/pages/aides-presse.json")
    pu = sub.add_parser("publish", help="publie les fichiers vérifiés du site dans le magasin Vercel Blob")
    pu.add_argument("--only", choices=["economie", "aggregates", "radar", "medias", "medias-historique", "votes", "pays", "aides-presse", "communes", "innovation-mesures", "arbre", "carte", "propriete", "possede"], help="ne remplace que ces fichiers, garde les autres")
    pu.add_argument("--dry-run", action="store_true", help="vérifie et compare, n'écrit rien")
    pu.add_argument("--allow-shrink", action="store_true",
                    help="accepte des fichiers en moins, ou plus de 5 %% d'entreprises ou de lignes d'une source en moins")
    pu.add_argument("--retrait", action="store_true",
                    help="une seule fois : compare medias et medias-historique sans les médias retirés du suivi (sans effet ensuite)")
    pu.add_argument("--allow-older", action="store_true",
                    help="remplace des fichiers publiés plus récents que les fichiers locaux")
    sub.add_parser("fraicheur", help="veilleur : compare la date de chaque fichier publié à son délai maximum (échoue si l'un est en retard)")
    sub.add_parser("communes", help="comptes des communes → out/pages/communes.json et communes/<département>.json")
    sub.add_parser("carte", help="la carte de l'argent public (contrats, comptes des communes, dépenses du pays) → out/pages/carte.json et carte/<département>.json")
    inn = sub.add_parser("innovation", help="mesures d'avancée de l'Innovation, année par année → out/pages/innovation-mesures.json")
    inn.add_argument("--offline", action="store_true", help="ne télécharge rien : dérive du dernier instantané")
    ar = sub.add_parser("arbre", help="l'arbre d'innovation qui pousse tout seul (OpenAlex, Wikidata, CORDIS) → out/pages/arbre.json")
    ar.add_argument("--offline", action="store_true", help="ne télécharge rien : dérive du dernier instantané")
    ar.add_argument("--reuse", action="store_true", help="reprend les réponses du dernier instantané et ne demande que les manquantes")
    ar.add_argument("--no-openalex", action="store_true", help="n'appelle pas OpenAlex (budget du jour épuisé) : ce qui manque reste vide et dit « à mesurer »")
    ar.add_argument("--theme", action="append", help="ne refait que ce domaine (répétable) ; les autres restent tels que publiés")
    ar.add_argument("--previous", help="la page déjà publiée : un fichier, ou « store » pour le magasin public (SILLAGE_DATA_URL)")
    ar.add_argument("--mesure-regles", action="store_true", help="écrit dans le journal ce que chaque règle candidate ferait entrer et sortir (la page ne change pas)")
    ar.add_argument("--out", help="écrit la page ici plutôt que dans out/pages/arbre.json")
    pr = sub.add_parser("propriete", help="liens de propriété GLEIF des entreprises suivies → out/pages/propriete.json + out/maison/propriete.parquet")
    pr.add_argument("--offline", action="store_true", help="ne télécharge rien : dérive du dernier instantané")
    po = sub.add_parser("possede", help="qui possède la France ? vue d'ensemble (titres, dividendes, contrôle étranger) → out/pages/possede.json")
    po.add_argument("--offline", action="store_true", help="ne télécharge rien : dérive du dernier instantané")
    sub.add_parser("contrats", help="tous les contrats publics, sans nom de particulier → out/contrats/contrats.parquet")
    pc = sub.add_parser("publish-contrats", help="publie ce fichier et son pointeur contrats.json dans le magasin")
    pc.add_argument("--dry-run", action="store_true", help="vérifie et compare, n'écrit rien")
    pc.add_argument("--allow-shrink", action="store_true", help="accepte plus de 5 %% de contrats en moins")
    mm = sub.add_parser("maison", help="la maison des données : organisations, argent, lieux, décisions (propriete si elle existe) → out/maison/*.parquet")
    mm.add_argument("--from-store", action="store_true", help="lit le fichier des contrats et les pages dans le magasin (travail de la semaine)")
    mm.add_argument("--register", help="registre Sirene (parquet, adresse ou fichier, ou « sirene » : le dernier du catalogue) pour vérifier les bénéficiaires d'aides")
    mm.add_argument("--propriete", help="table propriete (parquet) faite par l'autre travail (défaut out/propriete/propriete.parquet, passée si absente)")
    pm = sub.add_parser("publish-maison", help="publie les tables de la maison et leur pointeur maison.json (jamais les pistes)")
    pm.add_argument("--dry-run", action="store_true", help="vérifie et compare, n'écrit rien")
    pm.add_argument("--allow-shrink", action="store_true", help="accepte plus de 5 %% de lignes en moins dans une table")
    ps = sub.add_parser("pistes", help="passe les règles de src/sillage/regles sur out/maison : n'imprime que le nombre par règle")
    ps.add_argument("--folder", help="dossier des tables (défaut out/maison)")
    ps.add_argument("--private-json", help="écrit les pistes (noms d'organisations) dans ce fichier privé : jamais dans le dépôt ni le magasin")
    args = p.parse_args(argv)

    if args.cmd == "fraicheur":
        from .fraicheur import FILE, run
        from .publish import PublishError

        try:
            rows, late = run()
        except (PublishError, OSError, ValueError) as exc:
            print(f"fraicheur : le magasin publié n'a pas pu être lu : {exc}", file=sys.stderr)
            return 1
        for r in rows:
            mark = "OK  " if r["status"] == "a-jour" else "FAIL"
            print(f"{mark} {r['group']:18} {r['lastUpdate'] or 'jamais':21} {r['message']}")
            if r["status"] != "a-jour":
                print(f"::error title=Fichier publié en retard ou absent::{r['message']}")
        print(f"écrit : {FILE}")
        print(f"{late} groupe(s) en retard : le propriétaire est prévenu par GitHub" if late else "tous les groupes sont à jour")
        return 1 if late else 0

    if args.cmd == "communes":
        from .communes import FILE, run

        results = run()
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:34} {detail}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"{failed} check(s) failed: nothing written" if failed else f"written: {FILE}")
        return 1 if failed else 0

    if args.cmd == "carte":
        from .carte import FILE, run

        results = run()
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:34} {detail}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"{failed} check(s) failed: nothing written" if failed else f"written: {FILE}")
        return 1 if failed else 0

    if args.cmd == "arbre":
        from .arbre import FILE, run

        results = run(dest=Path(args.out) if args.out else None, offline=args.offline, reuse=args.reuse or args.no_openalex, no_openalex=args.no_openalex,
                      only=args.theme, previous=args.previous, measure_rules=args.mesure_regles)
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:34} {detail}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"{failed} check(s) failed: nothing written" if failed else f"written: {FILE}")
        return 1 if failed else 0

    if args.cmd == "innovation":
        from .innovation import FILE, run

        results = run(offline=args.offline)
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:34} {detail}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"{failed} check(s) failed: nothing written" if failed else f"written: {FILE}")
        return 1 if failed else 0

    if args.cmd == "maison":
        from pathlib import Path

        from . import maison

        contrats = maison.contrats_mod.FILE
        if args.from_store:
            base = os.environ.get("SILLAGE_DATA_URL", "").rstrip("/")
            if not base:
                print("maison: SILLAGE_DATA_URL est nécessaire avec --from-store", file=sys.stderr)
                return 2
            contrats = maison.fetch_contrats(base, maison.DIR / "entree")
        register = args.register
        if register == "sirene":
            import httpx

            from .config import USER_AGENT

            with httpx.Client(timeout=60, headers={"user-agent": USER_AGENT}) as client:
                register = maison.contrats_mod.sirene_url(client)
        results = maison.run(contrats=contrats, previous=maison.live_pointer() if args.from_store else None, register=register,
                             propriete=Path(args.propriete) if args.propriete else None)
        for name, ok, detail in results:
            print(f"{'OK ' if ok else 'ÉCHEC'} {name}: {detail}")
        return 0 if all(ok for _, ok, _ in results) else 1
    if args.cmd == "publish-maison":
        from . import maison
        from .publish import PublishError

        try:
            maison.publish(dry_run=args.dry_run, allow_shrink=args.allow_shrink)
        except PublishError as exc:
            print(f"publish-maison: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.cmd == "pistes":
        from pathlib import Path

        from . import maison, pistes

        folder = Path(args.folder) if args.folder else maison.DIR
        info = json.loads((folder / "maison.json").read_text())
        leads, reports = pistes.run(folder, addresses=info.get("adresses", {}))
        for r in reports:
            print(f"{r['regle']}: {r['statut']}, {r['nombre']}" + (f" ({r['pourquoi']})" if r.get("pourquoi") else ""))
        if args.private_json:
            Path(args.private_json).write_text(json.dumps(leads, ensure_ascii=False))
        return 0
    if args.cmd in ("propriete", "possede"):
        if args.cmd == "propriete":
            from .propriete import FILE, run
        else:
            from .possede import FILE, run

        results = run(offline=args.offline)
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:34} {detail}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"{failed} check(s) failed: nothing written" if failed else f"written: {FILE}")
        return 1 if failed else 0

    if args.cmd == "contrats":
        from .contrats import FILE, run

        results = run()
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:46} {detail}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"{failed} check(s) failed: nothing kept" if failed else f"written: {FILE}")
        return 1 if failed else 0

    if args.cmd == "publish-contrats":
        from .contrats import publish as publish_contracts
        from .publish import PublishError

        try:
            publish_contracts(dry_run=args.dry_run, allow_shrink=args.allow_shrink)
        except PublishError as exc:
            print(f"publish-contrats: {exc}", file=sys.stderr)
            return 1
        return 0

    if args.cmd == "collect":
        from .collectors import collect, collectable, refresh_files
        from .manifest import load_sources

        groups = {"all": collectable, "files": refresh_files,
                  "pays": lambda: [i for i in load_sources() if i.startswith("eurostat-pays-")]}
        ids = groups[args.source]() if args.source in groups else [args.source]
        ids = [i for i in ids if load_sources()[i].fetch["kind"] != "medias-reperes"]  # `sillage medias-reperes`
        ids = [i for i in ids if load_sources()[i].fetch["kind"] not in ("innovation", "arbre", "propriete", "possede")]  # `sillage innovation|arbre|propriete|possede`
        ids = [i for i in ids if load_sources()[i].fetch["kind"] != "avis-boamp"]  # `sillage avis`
        log = RunLog(f"collect {args.source}")
        failed = []
        for sid in ids:
            print(f"collect {sid} ...", flush=True)
            try:
                m = collect(sid, log)
                if m is not None:
                    print(f"  {m.rows} rows, sha256 {m.sha256[:12]}, source date {m.lastUpdated}")
            except Exception as exc:
                print(f"  FAILED: {exc!r}", file=sys.stderr)
                failed.append(sid)
        print("run log:", log.write())
        # a collector that stops short (eu-tam, recherche-entreprises) does not raise: its run log says "error"
        return 1 if failed or log.status == "error" else 0

    if args.cmd == "build":
        from .build import build

        log = RunLog("build")
        try:
            build(log, offline=args.offline)
        finally:
            print("run log:", log.write())
        return 0 if log.status == "ok" else 1

    if args.cmd == "aggregates":
        from .build import aggregates

        log = RunLog("aggregates")
        try:
            aggregates(log)
        finally:
            print("run log:", log.write())
        return 0 if log.status == "ok" else 1

    if args.cmd == "economie":
        from .economie import FILE, run

        results = run()
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:44} {detail}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"{failed} check(s) failed: nothing written" if failed else f"written: {FILE}")
        return 1 if failed else 0

    if args.cmd == "pays":
        from .pays import FILE, run

        results = run()
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:34} {detail}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"{failed} check(s) failed: nothing written" if failed else f"written: {FILE}")
        return 1 if failed else 0

    if args.cmd == "mesures":
        from .mesures import FILE, run

        results = run()
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:34} {detail}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"{failed} check(s) failed: nothing written" if failed else f"written: {FILE}")
        return 1 if failed else 0

    if args.cmd == "radar":
        from .radar import DIR, run

        results, counts = run()
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:44} {detail}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"counts: {counts}")
        print(f"{failed} check(s) failed: nothing written" if failed else f"written: {DIR}/radar-*.json")
        return 1 if failed else 0
    if args.cmd == "biens":
        from .biens import FILE, run

        results = run()
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:44} {detail}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"{failed} check(s) failed: nothing written" if failed else f"written: {FILE}")
        return 1 if failed else 0
    if args.cmd == "financeurs":
        from .financeurs import FILE, run

        if not FILE.exists():
            print(f"fichier absent : {FILE} (il est dans le dépôt privé ; voir SILLAGE_FINANCEURS)")
            return 2
        problems, counts = run()
        for line in problems:
            print(f"FAIL {line}")
        print(f"counts: {counts}")
        print(f"{len(problems)} problem(s) in {FILE}" if problems else f"OK {FILE}")
        return 1 if problems else 0
    if args.cmd == "medias-flux":
        from .medias import flux, sujets

        log = RunLog("medias-flux")
        res = {"new": 0, "feeds": 0, "failed": []}
        if not args.no_fetch:
            res = flux.collect(log)
            print(f"{res['outlets']} open outlet(s): {res['feeds']} feed(s) read, {res['new']} new article(s), {len(res['failed'])} failed")
            if res["purged"]:
                print(f"{res['purged']} article(s) of outlets that are not open removed from the store")
            for f in res["failed"]:
                print(f"  FAILED {f['outlet']}: {f['error']}", file=sys.stderr)
            print("run log:", log.write())
        if sujets.enough():
            doc = sujets.run()
            n = len(doc["stories"])
            print(f"{doc['articlesRead']} articles in the window, {n} stories with 3+ outlets: {sujets.FILE}")
        else:
            print(f"topics not computed: fewer than {sujets.MIN_PANEL} open outlets")
        return 1 if res["failed"] and not res["feeds"] else 0
    if args.cmd == "medias-modele":
        from .medias import embed

        print(f"model {embed.MODEL['repo']}@{embed.MODEL['revision'][:8]} ({embed.MODEL['licence']}): {embed.fetch()}")
        return 0
    if args.cmd == "medias-mesure":
        from .medias import mesure

        try:
            res = mesure.evaluate(mesure.sujets_group, halves=("tune", "test") if args.half == "both" else (args.half,))
        except mesure.NoReference as e:
            print(e)
            return 2
        print(mesure.show(res))
        for h in (k for k in ("tune", "test") if k in res):
            print(f"[{h}] split topics: {res[h]['split']}  merged stories: {res[h]['merged']}")
        return 0
    if args.cmd == "medias-historique":
        from .medias.historique import FILE, run
        from .publish import PublishError

        try:
            results, warnings = run(retrait=args.retrait)
        except (PublishError, OSError, ValueError) as exc:
            print(f"medias-historique : {exc}", file=sys.stderr)
            return 1
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:30} {detail}")
        for w in warnings:
            print(f"::warning title=Historique des médias::{w}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"{failed} check(s) failed: nothing written" if failed else f"written: {FILE}")
        return 1 if failed else 0

    if args.cmd == "medias-reperes":
        from .medias.reperes import FILE, run

        results = run(offline=args.offline)
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:44} {detail}")
        failed = [n for n, ok, _ in results if not ok and not n.startswith("collect:")]
        print(f"{len(failed)} check(s) failed: nothing written" if failed else f"written: {FILE}")
        return 1 if failed else 0

    if args.cmd == "avis":
        from .avis import FILE, run

        res = run(max_slices=args.slices, fetch=not args.no_fetch)
        print(f"{res['contracts']} contracts looked at, {res['linked']} linked; {res['monthsHeld']}/{res['months']} months held "
              f"({res['notices']} notices), {res['fetched']} fetched this run" + (f", stopped: {res['stopped']}" if res["stopped"] else ""))
        print(f"written: {FILE}")
        return 0

    if args.cmd == "pages":
        from .pages import DIR, run

        results = run(only=args.only)
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:30} {detail}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"{failed} check(s) failed: the page concerned is not written" if failed else f"written: {DIR}")
        return 1 if failed else 0

    if args.cmd == "votes":
        from .votes import DIR, run

        results = run()
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:34} {detail}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"{failed} check(s) failed: nothing written" if failed else f"written: {DIR}/votes.json and {DIR}/votes/")
        return 1 if failed else 0

    if args.cmd == "aides-presse":
        from .aides_presse import FILE, run

        results = run()
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name:30} {detail}")
        failed = sum(not ok for _, ok, _ in results)
        print(f"{failed} check(s) failed: nothing written" if failed else f"written: {FILE}")
        return 1 if failed else 0

    if args.cmd == "check":
        from .check import run_checks

        return run_checks()

    if args.cmd == "publish":
        from .publish import PublishError, publish

        try:
            publish(only=args.only, dry_run=args.dry_run, allow_shrink=args.allow_shrink,
                    allow_older=args.allow_older, retrait=args.retrait)
        except PublishError as exc:
            print(f"publish: {exc}", file=sys.stderr)
            return 1
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
