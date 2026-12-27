"""Récupère chaque jour les retards SNCF train par train et les range en base.

1. Lit la liste des jours publiés par Train Nomade.
2. Télécharge les jours manquants, garde les TGV, écrit data/trains/AAAA-MM-JJ.csv.gz.
3. Si DATABASE_URL est défini, charge dans PostgreSQL les jours qui n'y sont pas encore.

Relancer le script est sans danger : un jour déjà traité n'est jamais importé deux fois,
et un jour raté est rattrapé au passage suivant.

    pip install requests "psycopg[binary]"
    python scripts/sync_retards.py               # tous les jours manquants
    python scripts/sync_retards.py --max 3       # au plus 3 jours (pour tester)

Source à citer : « Retards des trains : Train Nomade, d'après le temps réel SNCF
Voyageurs », licence ODbL 1.0.
"""
import argparse
import csv
import gzip
import io
import os
import re
import sys
import time
from pathlib import Path

BASE = os.environ.get("RETARDS_URL", "https://api.trainnomade.fr/donnees/v1/retards")
ROOT = Path(__file__).resolve().parents[1]
DOSSIER = Path(os.environ.get("RETARDS_DIR", ROOT / "data" / "trains"))
SCHEMA = ROOT / "db" / "collecte.sql"
CATEGORIES = {"highSpeedRail"}

COLONNES = ["date", "train", "ordre", "categorie", "origine_uic", "origine", "destination_uic",
            "destination", "gare_uic", "gare", "arrivee_prevue", "depart_prevu", "retard_arrivee_s",
            "retard_depart_s", "train_supprime", "arret_supprime", "suivi_temps_reel",
            "passage_constate", "voie"]
ENTIERS = {"ordre", "retard_arrivee_s", "retard_depart_s"}
BOOLEENS = {"train_supprime", "arret_supprime", "suivi_temps_reel", "passage_constate"}
VRAI, FAUX = {"oui", "true", "1"}, {"non", "false", "0"}
JOUR = re.compile(r"\d{4}-\d{2}-\d{2}")


def telecharger(url, essais=4):
    import requests
    for i in range(essais):
        try:
            r = requests.get(url, timeout=180, headers={"User-Agent": "RetardScope-TGV (projet etudiant ECE)"})
            if r.status_code < 500 and r.status_code != 429:
                r.raise_for_status()
                return r.content
            erreur = f"HTTP {r.status_code}"
        except (requests.ConnectionError, requests.Timeout) as e:
            erreur = str(e)
        if i + 1 < essais:
            time.sleep(5 * 2 ** i)
    raise RuntimeError(f"{url} : {erreur}")


def filtrer(contenu, jour):
    """Garde les TGV et vérifie que le fichier a bien la forme attendue."""
    lecteur = csv.DictReader(io.StringIO(contenu.decode("utf-8-sig")))
    manquantes = set(COLONNES) - set(lecteur.fieldnames or [])
    if manquantes:
        raise ValueError(f"{jour} : colonnes absentes {sorted(manquantes)} (le format source a changé ?)")
    lignes = [{c: l[c] for c in COLONNES} for l in lecteur if l["categorie"] in CATEGORIES]
    if not lignes:
        raise ValueError(f"{jour} : aucun TGV dans le fichier")
    return lignes


def ecrire(lignes, chemin):
    chemin.parent.mkdir(parents=True, exist_ok=True)
    tampon = io.StringIO()
    w = csv.DictWriter(tampon, COLONNES, lineterminator="\n")
    w.writeheader()
    w.writerows(lignes)
    provisoire = chemin.with_suffix(".tmp")
    provisoire.write_bytes(gzip.compress(tampon.getvalue().encode("utf-8"), mtime=0))
    provisoire.replace(chemin)


def convertir(colonne, v):
    if v is None or v == "":
        return None
    if colonne in ENTIERS:
        return round(float(v))
    if colonne in BOOLEENS:
        b = v.strip().lower()
        if b not in VRAI | FAUX:
            raise ValueError(f"valeur inattendue pour {colonne} : {v!r}")
        return b in VRAI
    return v


def charger_base(url):
    import psycopg
    cibles = ", ".join("date_service" if c == "date" else c for c in COLONNES)
    with psycopg.connect(url, autocommit=True) as con:
        con.execute(SCHEMA.read_text(encoding="utf-8"))
        faits = {str(j) for (j,) in con.execute("SELECT date_service FROM collecte.jour_importe")}
        for f in sorted(DOSSIER.glob("*.csv.gz")):
            jour = f.name[:10]
            if jour in faits:
                continue
            with gzip.open(f, "rt", encoding="utf-8", newline="") as h:
                lignes = [[convertir(c, l[c]) for c in COLONNES] for l in csv.DictReader(h)]
            with con.transaction(), con.cursor() as cur:     # tout le jour, ou rien
                cur.execute("DELETE FROM collecte.arret_train WHERE date_service = %s", (jour,))
                with cur.copy(f"COPY collecte.arret_train ({cibles}) FROM STDIN") as cp:
                    for l in lignes:
                        cp.write_row(l)
                cur.execute("INSERT INTO collecte.jour_importe (date_service, nb_lignes) VALUES (%s, %s)",
                            (jour, len(lignes)))
            print(f"base    {jour} : {len(lignes)} arrêts")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--max", type=int, help="nombre maximum de jours à télécharger")
    a = p.parse_args()

    publies = sorted(set(JOUR.findall(telecharger(f"{BASE}/index.json").decode("utf-8"))))
    manquants = [j for j in publies if not (DOSSIER / f"{j}.csv.gz").exists()]
    print(f"{len(publies)} jours publiés, {len(manquants)} à récupérer")
    erreurs = []
    for jour in manquants[:a.max]:
        try:
            lignes = filtrer(telecharger(f"{BASE}/{jour}.csv"), jour)
            ecrire(lignes, DOSSIER / f"{jour}.csv.gz")
            print(f"fichier {jour} : {len(lignes)} arrêts TGV")
        except Exception as e:
            erreurs.append(str(e))
            print(f"ERREUR  {e}", file=sys.stderr)
        time.sleep(1)                                        # on ménage le serveur

    if os.environ.get("DATABASE_URL"):
        charger_base(os.environ["DATABASE_URL"])
    else:
        print("DATABASE_URL absent : fichiers seulement, pas de base")
    if erreurs:
        sys.exit(f"{len(erreurs)} jour(s) en erreur, nouvel essai au prochain passage")


if __name__ == "__main__":
    main()
