"""Charge data/processed/ dans PostgreSQL (schéma db/schema.sql).

Usage :
    pip install pandas "psycopg[binary]"
    export DATABASE_URL=postgresql://user:mdp@localhost:5432/retardscope
    python scripts/load_postgres.py            # (re)crée le schéma puis charge
    python scripts/load_postgres.py --check    # + compare v_dataset_mensuel au CSV

⚠️ Le schéma « retardscope » est supprimé puis recréé : ne pas lancer sur une base
qui contient des utilisateurs ou des prédictions à conserver.
"""
import io
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg

ROOT = Path(__file__).resolve().parents[1]
PROC = ROOT / "data" / "processed"
SCHEMA_SQL = ROOT / "db" / "schema.sql"

METEO = ["precip_mm", "jours_pluie_forte", "neige_cm", "jours_neige", "tmin_min", "jours_gel",
         "tmax_max", "jours_canicule", "rafale_max_kmh", "jours_rafale_70"]
HIST_SUFFIX = ("_lag1", "_lag12", "_moy3_prec", "_moy12_prec", "_hist_prec")
HIST_EXTRA = ["reseau_taux_retard_mois_prec", "axe_taux_retard_mois_prec", "nb_mois_historique"]
BOOL_REG = ["duree_aberrante", "mois_tres_perturbe", "anomalie_donnees", "exclure_modele"]


def copy_df(cur, table, df):
    """COPY rapide d'un DataFrame (NaN -> NULL)."""
    buf = io.StringIO()
    df.to_csv(buf, index=False, header=False, na_rep="\\N")
    buf.seek(0)
    cols = ", ".join(df.columns)
    with cur.copy(f"COPY {table} ({cols}) FROM STDIN WITH (FORMAT csv, NULL '\\N')") as cp:
        cp.write(buf.read())
    print(f"  {table:<26} {len(df):>6} lignes")


def to_bool(s):
    return s.map({True: True, False: False, "True": True, "False": False, 1: True, 0: False}).astype("boolean")


def month(s):
    return pd.to_datetime(s + "-01").dt.date


def main(check=False):
    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("DATABASE_URL manquant (ex. postgresql://user:mdp@localhost:5432/retardscope)")

    df = pd.read_csv(PROC / "tgv_mensuel.csv", encoding="utf-8-sig", low_memory=False)
    gares = pd.read_csv(PROC / "gares.csv", encoding="utf-8-sig", dtype={"uic": "string"})
    cal = pd.read_csv(PROC / "calendrier.csv", encoding="utf-8-sig")

    with psycopg.connect(url) as con, con.cursor() as cur:
        cur.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
        cur.execute("SET search_path TO retardscope, public")
        print("schéma créé, chargement :")

        # --- gare
        g = pd.DataFrame({
            "code_aqst": gares.gare, "nom_sncf": gares.nom_sncf, "uic": gares.uic,
            "latitude": gares.lat, "longitude": gares.lon, "pays": gares.pays,
            "est_paris": to_bool(gares.est_paris), "axe_paris": gares.axe_paris,
        })
        copy_df(cur, "gare", g)
        cur.execute("SELECT code_aqst, id FROM gare")
        gid = dict(cur.fetchall())

        # --- mois
        m = cal.rename(columns={"mois": "numero_mois"}).assign(mois=lambda x: month(x.date)).drop(columns="date")
        copy_df(cur, "mois", m[["mois"] + [c for c in m.columns if c != "mois"]])

        # --- liaison
        lcols = ["service", "gare_depart", "gare_arrivee", "axe", "international", "distance_km",
                 "depuis_paris", "vers_paris"]
        li = df[lcols].drop_duplicates(["service", "gare_depart", "gare_arrivee"]).copy()
        li["gare_depart_id"] = li.pop("gare_depart").map(gid)
        li["gare_arrivee_id"] = li.pop("gare_arrivee").map(gid)
        for c in ("international", "depuis_paris", "vers_paris"):
            li[c] = to_bool(li[c])
        copy_df(cur, "liaison", li)
        cur.execute("""SELECT l.service, d.code_aqst, a.code_aqst, l.id FROM liaison l
                       JOIN gare d ON d.id = l.gare_depart_id JOIN gare a ON a.id = l.gare_arrivee_id""")
        lid = {(s, d, a): i for s, d, a, i in cur.fetchall()}

        df = df.copy()
        df["liaison_id"] = [lid[k] for k in zip(df.service, df.gare_depart, df.gare_arrivee)]
        df["mois_date"] = month(df.date)

        # --- regularite_mensuelle
        cur.execute("""SELECT column_name FROM information_schema.columns
                       WHERE table_schema = 'retardscope' AND table_name = 'regularite_mensuelle'
                       ORDER BY ordinal_position""")
        rcols = [c for (c,) in cur.fetchall() if c not in ("liaison_id", "mois")]
        r = df[["liaison_id", "mois_date"] + rcols].rename(columns={"mois_date": "mois"}).copy()
        for c in BOOL_REG + [c for c in rcols if c.startswith("posthoc_") and c != "posthoc_nb_incidents_cites"]:
            r[c] = to_bool(r[c])
        copy_df(cur, "regularite_mensuelle", r)

        # --- meteo_gare_mois (dé-normalisée dans le CSV : on la reconstruit par gare)
        parts = []
        for side in ("depart", "arrivee"):
            p = df[[f"gare_{side}", "mois_date"] + [f"meteo_{side}_{c}" for c in METEO]]
            parts.append(p.set_axis(["gare", "mois"] + METEO, axis=1))
        met = pd.concat(parts).drop_duplicates(["gare", "mois"])
        met.insert(0, "gare_id", met.pop("gare").map(gid))
        for c in METEO:
            if c.startswith("jours_"):
                met[c] = met[c].astype("Int64")
        copy_df(cur, "meteo_gare_mois", met)

        # --- historique_liaison_mois
        hcols = [c for c in df.columns if c.endswith(HIST_SUFFIX)] + HIST_EXTRA
        h = df[["liaison_id", "mois_date"] + hcols].rename(columns={"mois_date": "mois"})
        copy_df(cur, "historique_liaison_mois", h)

        con.commit()

        if check:
            verify(cur, df)


def verify(cur, csv):
    """Vérifie que v_dataset_mensuel redonne exactement tgv_mensuel.csv."""
    cur.execute("SELECT * FROM v_dataset_mensuel")
    v = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
    key = ["date", "service", "gare_depart", "gare_arrivee"]
    csv = csv.drop(columns=["liaison_id", "mois_date"])
    missing = sorted(set(csv.columns) - set(v.columns))
    a = csv.sort_values(key).reset_index(drop=True)
    b = v.sort_values(key).reset_index(drop=True)[[c for c in csv.columns if c in v.columns]]
    bad = []
    for c in b.columns:
        x, y = a[c], b[c]
        if pd.api.types.is_numeric_dtype(x) and not pd.api.types.is_bool_dtype(x):
            tol = 1e-4 if c.startswith(("lat_", "lon_")) else 1e-6  # le CSV arrondit les coordonnées à 4 décimales
            ok = np.allclose(x.astype(float), pd.to_numeric(y).astype(float), equal_nan=True, rtol=0, atol=tol)
        else:
            ok = (x.astype(str).replace({"nan": None, "<NA>": None, "None": None})
                  .equals(y.astype(str).replace({"nan": None, "<NA>": None, "None": None})))
        if not ok:
            bad.append(c)
    print(f"vérification : {len(v)} lignes en vue / {len(csv)} dans le CSV, "
          f"{len(b.columns)} colonnes comparées, différences : {bad or 'aucune'}, "
          f"colonnes du CSV absentes de la vue : {missing or 'aucune'}")
    if len(v) != len(csv) or bad:
        sys.exit(1)


if __name__ == "__main__":
    main(check="--check" in sys.argv)
