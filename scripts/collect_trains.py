"""Collecteur train par train (TGV INOUI, OUIGO, Intercités…) via l'API SNCF (Navitia).

À lancer toutes les 15 min (cron / Planificateur de tâches). Chaque passage interroge les
ARRIVÉES temps réel des grandes gares TGV et upsert dans data/live/trains.db :
    1 ligne = 1 train (numéro, date) x 1 gare d'arrivée, avec heure prévue, heure réelle,
    retard en minutes, mode commercial (OUIGO / TGV INOUI…), cause de perturbation éventuelle.

Token gratuit : https://numerique.sncf.com/startup/api/  -> mettre SNCF_API_TOKEN dans .env
Quota indicatif : ~5000 requêtes/jour -> 30 gares x 96 passages/jour = 2880 req/jour.

Usage :
    python scripts/collect_trains.py            # un passage de collecte
    python scripts/collect_trains.py --export   # exporte data/processed/tgv_trains.csv
"""
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "live" / "trains.db"
API = "https://api.sncf.com/v1/coverage/sncf"

MODES = {"TGV INOUI", "OUIGO", "OUIGO Train Classique", "Intercités", "Intercités de nuit",
         "TGV Lyria", "Eurostar", "Frecciarossa", "TGV"}

# grandes gares TGV (UIC) : terminus parisiens + principales gares de province
GARES_UIC = {
    "Paris Gare de Lyon": "87686006", "Paris Montparnasse": "87391003", "Paris Gare du Nord": "87271007",
    "Paris Est": "87113001", "Paris Austerlitz": "87547000", "Marne-la-Vallée Chessy": "87111849",
    "Aéroport CDG 2 TGV": "87271494", "Massy TGV": "87393702",
    "Lyon Part Dieu": "87723197", "Marseille Saint-Charles": "87751008", "Bordeaux Saint-Jean": "87581009",
    "Lille Europe": "87223263", "Lille Flandres": "87286005", "Nantes": "87481002", "Rennes": "87471003",
    "Strasbourg": "87212027", "Montpellier Saint-Roch": "87773002", "Montpellier Sud de France": "87688887",
    "Toulouse Matabiau": "87611004", "Nice": "87756056", "Avignon TGV": "87318964",
    "Aix-en-Provence TGV": "87319012", "Valence TGV": "87763029", "Grenoble": "87747006",
    "Dijon": "87713040", "Metz": "87192039", "Nancy": "87141002", "Tours": "87571000",
    "Saint-Pierre-des-Corps": "87571240", "Le Mans": "87396002", "Brest": "87474007",
    "Perpignan": "87784009", "Toulon": "87755009",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS passages (
    date_circulation TEXT, numero_train TEXT, gare_uic TEXT, gare_nom TEXT,
    mode_commercial TEXT, reseau TEXT, origine TEXT, direction TEXT,
    heure_prevue TEXT, heure_reelle TEXT, retard_min REAL, data_freshness TEXT,
    perturbe INTEGER, effet TEXT, cause TEXT, message TEXT,
    premiere_vue TEXT, derniere_maj TEXT,
    PRIMARY KEY (date_circulation, numero_train, gare_uic)
);
"""


def load_token():
    tok = os.environ.get("SNCF_API_TOKEN")
    env = ROOT / ".env"
    if not tok and env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("SNCF_API_TOKEN="):
                tok = line.split("=", 1)[1].strip().strip('"')
    if not tok:
        sys.exit("SNCF_API_TOKEN manquant (variable d'env ou .env)")
    return tok


def nav_dt(s):
    return datetime.strptime(s, "%Y%m%dT%H%M%S") if s else None


def fetch_arrivals(session, uic):
    url = f"{API}/stop_areas/stop_area:SNCF:{uic}/arrivals"
    params = {"count": 200, "data_freshness": "realtime", "duration": 3 * 3600,
              "from_datetime": (datetime.now() - pd.Timedelta(hours=2)).strftime("%Y%m%dT%H%M%S")}
    r = session.get(url, params=params, timeout=30)
    if r.status_code == 429:
        time.sleep(5)
        r = session.get(url, params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def parse(js, gare_nom, uic, now):
    disr = {d["id"]: d for d in js.get("disruptions", [])}
    rows = []
    for a in js.get("arrivals", []):
        di = a.get("display_informations", {})
        mode = di.get("commercial_mode", "")
        if mode not in MODES:
            continue
        sdt = a.get("stop_date_time", {})
        prev = nav_dt(sdt.get("base_arrival_date_time"))
        reel = nav_dt(sdt.get("arrival_date_time"))
        if not prev:
            continue
        d_ids = [lk["id"] for lk in di.get("links", []) + a.get("links", []) if lk.get("type") == "disruption"]
        d = disr.get(d_ids[0]) if d_ids else None
        msg = d["messages"][0]["text"] if d and d.get("messages") else None
        rows.append(dict(
            date_circulation=prev.strftime("%Y-%m-%d"), numero_train=di.get("headsign") or di.get("trip_short_name"),
            gare_uic=uic, gare_nom=gare_nom, mode_commercial=mode, reseau=di.get("network"),
            origine=None, direction=di.get("direction"),
            heure_prevue=prev.isoformat(), heure_reelle=reel.isoformat() if reel else None,
            retard_min=round((reel - prev).total_seconds() / 60, 1) if reel else None,
            data_freshness=sdt.get("data_freshness"), perturbe=int(bool(d)),
            effet=(d or {}).get("severity", {}).get("effect"), cause=(d or {}).get("cause"), message=msg,
            premiere_vue=now, derniere_maj=now,
        ))
    return rows


UPSERT = """
INSERT INTO passages VALUES (:date_circulation,:numero_train,:gare_uic,:gare_nom,:mode_commercial,:reseau,
  :origine,:direction,:heure_prevue,:heure_reelle,:retard_min,:data_freshness,:perturbe,:effet,:cause,:message,
  :premiere_vue,:derniere_maj)
ON CONFLICT(date_circulation, numero_train, gare_uic) DO UPDATE SET
  heure_reelle=excluded.heure_reelle, retard_min=excluded.retard_min, data_freshness=excluded.data_freshness,
  perturbe=MAX(passages.perturbe, excluded.perturbe), effet=COALESCE(excluded.effet, passages.effet),
  cause=COALESCE(excluded.cause, passages.cause), message=COALESCE(excluded.message, passages.message),
  derniere_maj=excluded.derniere_maj
"""


def collect():
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    s = requests.Session()
    s.auth = (load_token(), "")
    now = datetime.now().isoformat(timespec="seconds")
    total, errors = 0, 0
    for nom, uic in GARES_UIC.items():
        try:
            rows = parse(fetch_arrivals(s, uic), nom, uic, now)
            con.executemany(UPSERT, rows)
            total += len(rows)
        except Exception as e:  # une gare en erreur ne bloque pas les autres
            errors += 1
            print(f"[err] {nom}: {e}")
        time.sleep(0.3)
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
    print(f"{now} : {total} passages lus, {errors} erreurs, {n} lignes en base")


def export():
    con = sqlite3.connect(DB)
    df = pd.read_sql("SELECT * FROM passages", con, parse_dates=["heure_prevue", "heure_reelle"])
    # on ne garde que les passages terminés (heure prévue passée de 30 min)
    df = df[df.heure_prevue < pd.Timestamp.now() - pd.Timedelta(minutes=30)].copy()
    df["retard_min"] = df.retard_min.fillna(0).clip(lower=0)
    df["retard_sup5"] = (df.retard_min >= 5).astype(int)
    df["retard_sup15"] = (df.retard_min >= 15).astype(int)
    df["heure"] = df.heure_prevue.dt.hour
    df["jour_semaine"] = df.heure_prevue.dt.dayofweek
    df["weekend"] = (df.jour_semaine >= 5).astype(int)
    df["mois"] = df.heure_prevue.dt.month
    df["est_ouigo"] = df.mode_commercial.str.startswith("OUIGO").astype(int)
    out = ROOT / "data" / "processed" / "tgv_trains.csv"
    df.to_csv(out, index=False, encoding="utf-8")
    print(f"{len(df)} passages exportés -> {out}")


if __name__ == "__main__":
    export() if "--export" in sys.argv else collect()
