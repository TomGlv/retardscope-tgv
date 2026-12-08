"""Télécharge toutes les sources brutes dans data/raw/ (idempotent : saute ce qui existe déjà).

- regularite_tgv.csv : SNCF open data, régularité mensuelle TGV par liaison (AQST)
- gares.csv          : SNCF open data, gares de voyageurs (coordonnées, UIC)
- vacances.csv       : Éducation nationale, calendrier scolaire (zones A/B/C)
- feries.json        : api.gouv.fr, jours fériés métropole
- meteo/<gare>.json  : Open-Meteo archive, météo journalière par gare

Usage : python scripts/fetch_sources.py [--force]
"""
import json
import sys
import time
from pathlib import Path

import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).parent))
from stations import MANUAL, SNCF_NAME  # noqa: E402

RAW = Path(__file__).resolve().parent.parent / "data" / "raw"
FORCE = "--force" in sys.argv
UA = {"User-Agent": "retardscope-tgv/1.0 (student project)"}

SOURCES = {
    "regularite_tgv.csv": "https://ressources.data.sncf.com/api/explore/v2.1/catalog/datasets/"
                          "regularite-mensuelle-tgv-aqst/exports/csv?delimiter=%3B",
    "gares.csv": "https://ressources.data.sncf.com/api/explore/v2.1/catalog/datasets/"
                 "gares-de-voyageurs/exports/csv?delimiter=%3B",
    "vacances.csv": "https://data.education.gouv.fr/api/explore/v2.1/catalog/datasets/"
                    "fr-en-calendrier-scolaire/exports/csv?delimiter=%3B",
    "feries.json": "https://calendrier.api.gouv.fr/jours-feries/metropole.json",
}

METEO_START, METEO_END = "2018-01-01", None  # None -> fin du dataset régularité
DAILY = "temperature_2m_min,temperature_2m_max,precipitation_sum,snowfall_sum,wind_gusts_10m_max"


def download(name, url):
    out = RAW / name
    if out.exists() and not FORCE:
        print(f"[skip] {name}")
        return
    r = requests.get(url, headers=UA, timeout=120)
    r.raise_for_status()
    out.write_bytes(r.content)
    print(f"[ok]   {name} ({len(r.content) / 1e6:.1f} Mo)")


def station_coords():
    """nom AQST -> (lat, lon)."""
    g = pd.read_csv(RAW / "gares.csv", sep=";")
    g = g.drop_duplicates("nom").set_index("nom")
    coords = {}
    for aqst, nom in SNCF_NAME.items():
        lat, lon = map(float, g.loc[nom, "position_geographique"].split(","))
        coords[aqst] = (lat, lon)
    for aqst, (lat, lon, _) in MANUAL.items():
        coords[aqst] = (lat, lon)
    return coords


def fetch_meteo():
    d = RAW / "meteo"
    d.mkdir(exist_ok=True)
    end = METEO_END
    if end is None:
        reg = pd.read_csv(RAW / "regularite_tgv.csv", sep=";", usecols=["date"])
        end = (pd.Period(reg.date.max(), "M").end_time).strftime("%Y-%m-%d")
    for gare, (lat, lon) in station_coords().items():
        out = d / f"{gare.replace(' ', '_').replace('(', '').replace(')', '')}.json"
        if out.exists() and not FORCE:
            continue
        params = dict(latitude=lat, longitude=lon, start_date=METEO_START, end_date=end,
                      daily=DAILY, timezone="Europe/Paris")
        for attempt in range(30):
            r = requests.get("https://archive-api.open-meteo.com/v1/archive",
                             params=params, headers=UA, timeout=120)
            if r.status_code == 429:  # quota minute ou horaire dépassé
                wait = 300 if "Hourly" in r.text else 60
                print(f"  429 sur {gare} ({'horaire' if wait == 300 else 'minute'}), pause {wait}s", flush=True)
                time.sleep(wait)
                continue
            r.raise_for_status()
            break
        else:
            raise RuntimeError(f"Open-Meteo refuse {gare}")
        js = r.json()
        js["gare_aqst"] = gare
        out.write_text(json.dumps(js), encoding="utf-8")
        print(f"[ok]   meteo {gare}", flush=True)
        time.sleep(8)  # reste sous le quota minute gratuit


if __name__ == "__main__":
    RAW.mkdir(parents=True, exist_ok=True)
    for name, url in SOURCES.items():
        download(name, url)
    fetch_meteo()
    print("Sources prêtes.")
