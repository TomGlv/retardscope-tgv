"""Assemble le dataset final RetardScope TGV (grain : liaison x mois).

Entrées  : data/raw/*  (voir fetch_sources.py)
Sorties  : data/processed/
    tgv_mensuel.csv       dataset complet (1 ligne = 1 liaison orientée x 1 mois)
    tgv_mensuel.parquet   idem (si pyarrow dispo)
    gares.csv             dimension gares (coords, pays, axe)
    liaisons.csv          dimension liaisons (distance, axe, stats globales)
    calendrier.csv        dimension mois (fériés, vacances, confinements)

Usage : python scripts/build_dataset.py
"""
import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
from stations import MANUAL, PARIS_AXE, SNCF_NAME  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RAW, OUT = ROOT / "data" / "raw", ROOT / "data" / "processed"
TZ = "Europe/Paris"

CAUSES = ["externe", "infra", "gestion_trafic", "materiel_roulant", "gestion_gare",
          "prise_en_charge_voyageurs"]

# Périodes de confinement national (restrictions fortes sur les déplacements)
CONFINEMENTS = [("2020-03-17", "2020-05-10"), ("2020-10-30", "2020-12-14"),
                ("2021-04-03", "2021-05-02")]


# ---------------------------------------------------------------- gares
def build_gares():
    g = pd.read_csv(RAW / "gares.csv", sep=";").drop_duplicates("nom").set_index("nom")
    rows = []
    for aqst, nom in SNCF_NAME.items():
        lat, lon = map(float, g.loc[nom, "position_geographique"].split(","))
        rows.append(dict(gare=aqst, nom_sncf=nom, uic=str(g.loc[nom, "codes_uic"]).split(";")[0],
                         lat=lat, lon=lon, pays="FR"))
    for aqst, (lat, lon, pays) in MANUAL.items():
        rows.append(dict(gare=aqst, nom_sncf=None, uic=None, lat=lat, lon=lon, pays=pays))
    gares = pd.DataFrame(rows)
    gares["est_paris"] = gares.gare.str.startswith("PARIS")
    return gares


def haversine(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * np.arcsin(np.sqrt(a))


# ---------------------------------------------------------------- calendrier
def build_calendrier(months):
    feries = pd.to_datetime(list(json.loads((RAW / "feries.json").read_text(encoding="utf-8"))))

    v = pd.read_csv(RAW / "vacances.csv", sep=";")
    v = v[v.zones.isin(["Zone A", "Zone B", "Zone C"]) & ~v.population.str.contains("Enseignant", na=False)]
    # dates UTC -> date locale : start = 1er jour de vacances, end = jour de reprise (exclu)
    v["d0"] = pd.to_datetime(v.start_date, utc=True).dt.tz_convert(TZ).dt.normalize().dt.tz_localize(None)
    v["d1"] = pd.to_datetime(v.end_date, utc=True).dt.tz_convert(TZ).dt.normalize().dt.tz_localize(None)
    v = v.drop_duplicates(["zones", "d0", "d1"])
    days_by_zone = {}
    for z, grp in v.groupby("zones"):
        s = set()
        for d0, d1 in zip(grp.d0, grp.d1):
            if d1 > d0:
                s.update(pd.date_range(d0, d1 - pd.Timedelta(days=1)))
        days_by_zone[z] = s

    conf = set()
    for a, b in CONFINEMENTS:
        conf.update(pd.date_range(a, b))

    rows = []
    for m in months:
        p = pd.Period(m, "M")
        days = pd.date_range(p.start_time, p.end_time.normalize())
        za = sum(d in days_by_zone["Zone A"] for d in days)
        zb = sum(d in days_by_zone["Zone B"] for d in days)
        zc = sum(d in days_by_zone["Zone C"] for d in days)
        any_z = sum(any(d in days_by_zone[z] for z in days_by_zone) for d in days)
        fer = [d for d in feries if d.to_period("M") == p]
        ponts = sum(d.weekday() in (1, 3) for d in fer)  # férié mardi/jeudi -> pont probable
        rows.append(dict(
            date=m, annee=p.year, mois=p.month, trimestre=p.quarter,
            nb_jours=len(days), nb_jours_weekend=sum(d.weekday() >= 5 for d in days),
            nb_vendredis=sum(d.weekday() == 4 for d in days),
            nb_feries=len(fer), nb_ponts=ponts,
            jours_vacances_zone_a=za, jours_vacances_zone_b=zb, jours_vacances_zone_c=zc,
            jours_vacances_au_moins_une_zone=any_z,
            part_vacances_zones=round((za + zb + zc) / (3 * len(days)), 4),
            jours_confinement=sum(d in conf for d in days),
            saison={12: "hiver", 1: "hiver", 2: "hiver", 3: "printemps", 4: "printemps",
                    5: "printemps", 6: "ete", 7: "ete", 8: "ete"}.get(p.month, "automne"),
            mois_sin=round(np.sin(2 * np.pi * p.month / 12), 4),
            mois_cos=round(np.cos(2 * np.pi * p.month / 12), 4),
        ))
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- météo
def build_meteo():
    frames = []
    for f in sorted((RAW / "meteo").glob("*.json")):
        js = json.loads(f.read_text(encoding="utf-8"))
        d = pd.DataFrame(js["daily"])
        d["gare"] = js["gare_aqst"]
        frames.append(d)
    if not frames:
        raise SystemExit("Pas de météo dans data/raw/meteo : lance d'abord fetch_sources.py")
    d = pd.concat(frames)
    d["date"] = pd.to_datetime(d.time).dt.to_period("M").astype(str)
    agg = d.groupby(["gare", "date"]).agg(
        precip_mm=("precipitation_sum", "sum"),
        jours_pluie_forte=("precipitation_sum", lambda s: int((s >= 10).sum())),
        neige_cm=("snowfall_sum", "sum"),
        jours_neige=("snowfall_sum", lambda s: int((s >= 1).sum())),
        tmin_min=("temperature_2m_min", "min"),
        jours_gel=("temperature_2m_min", lambda s: int((s < 0).sum())),
        tmax_max=("temperature_2m_max", "max"),
        jours_canicule=("temperature_2m_max", lambda s: int((s >= 33).sum())),
        rafale_max_kmh=("wind_gusts_10m_max", "max"),
        jours_rafale_70=("wind_gusts_10m_max", lambda s: int((s >= 70).sum())),
    ).reset_index()
    return agg.round(2)


# ---------------------------------------------------------------- commentaires (post-hoc)
KEYWORDS = {
    "greve": r"gr[eè]ve|mouvement social|mouvements sociaux|pr[eé]avis",
    "meteo": r"temp[eê]te|neige|orage|intemp[eé]rie|inondation|canicule|chaleur|vent violent|gel|verglas",
    "accident_personne": r"accident de personne|heurt d.une personne|personne heurt[eé]e|heurt de personne",
    "infra_signalisation": r"cat[eé]naire|signalisation|aiguill|poste d.aiguillage|rail|voie",
    "materiel": r"panne|incident mat[eé]riel|avarie|d[eé]faillance (?:du|de la) (?:train|rame)",
    "securite": r"colis suspect|bagage abandonn|malveillance|vol de c[aâ]bles|intrusion",
    "travaux": r"travaux|chantier",
    "animal_obstacle": r"animal|sanglier|vache|obstacle|arbre",
    "incendie": r"incendie|feu",
}


def comment_features(txt):
    t = (txt or "").lower()
    feats = {f"posthoc_{k}": int(bool(re.search(p, t))) for k, p in KEYWORDS.items()}
    feats["posthoc_nb_incidents_cites"] = len(re.findall(r"(?m)^\s*le\s+\d", t))
    return feats


# ---------------------------------------------------------------- lags
def add_lags(df, col, lags=(1, 12)):
    key = ["service", "gare_depart", "gare_arrivee"]
    base = df[key + ["date", col]].copy()
    for L in lags:
        sh = base.copy()
        sh["date"] = (pd.PeriodIndex(sh.date, freq="M") + L).astype(str)
        df = df.merge(sh.rename(columns={col: f"{col}_lag{L}"}), on=key + ["date"], how="left")
    # moyennes glissantes sur les mois précédents (mois courant exclu -> pas de fuite)
    df = df.sort_values(key + ["date"])
    g = df.groupby(key)[col]
    df[f"{col}_moy3_prec"] = g.transform(lambda s: s.shift(1).rolling(3, min_periods=1).mean())
    df[f"{col}_moy12_prec"] = g.transform(lambda s: s.shift(1).rolling(12, min_periods=3).mean())
    df[f"{col}_hist_prec"] = g.transform(lambda s: s.shift(1).expanding().mean())
    return df


# ---------------------------------------------------------------- main
def main():
    OUT.mkdir(parents=True, exist_ok=True)
    df = pd.read_csv(RAW / "regularite_tgv.csv", sep=";")
    df = df.drop(columns=["commentaire_annulation", "commentaire_retards_depart"])  # 100 % vides
    df = df.rename(columns={"commentaires_retard_arrivee": "commentaire"})

    # --- dimensions
    gares = build_gares()
    missing = (set(df.gare_depart) | set(df.gare_arrivee)) - set(gares.gare)
    assert not missing, f"gares non mappées : {missing}"
    gares["axe_paris"] = gares.gare.map(PARIS_AXE)
    G = gares.set_index("gare")

    # --- variables liaison
    df["liaison"] = df.gare_depart + " -> " + df.gare_arrivee
    df["liaison_non_orientee"] = [" <-> ".join(sorted(p)) for p in zip(df.gare_depart, df.gare_arrivee)]
    for side in ("depart", "arrivee"):
        g = df[f"gare_{side}"]
        df[f"lat_{side}"], df[f"lon_{side}"] = g.map(G.lat), g.map(G.lon)
        df[f"pays_{side}"] = g.map(G.pays)
    df["distance_km"] = haversine(df.lat_depart, df.lon_depart, df.lat_arrivee, df.lon_arrivee).round(1)
    df["duree_aberrante"] = ((df.duree_moyenne < 30) | (df.distance_km / (df.duree_moyenne.clip(lower=1) / 60) > 330)).astype(int)
    df.loc[df.duree_aberrante == 1, "duree_moyenne"] = np.nan  # 0 min, Barcelone-Paris en 35 min…
    df["vitesse_moy_kmh"] = (df.distance_km / (df.duree_moyenne / 60)).round(1)
    df["depuis_paris"] = df.gare_depart.str.startswith("PARIS")
    df["vers_paris"] = df.gare_arrivee.str.startswith("PARIS")
    df["axe"] = df.gare_depart.map(PARIS_AXE).fillna(df.gare_arrivee.map(PARIS_AXE)).fillna("Province-Province")
    df["international"] = (df.pays_depart != "FR") | (df.pays_arrivee != "FR")

    # --- cibles / taux
    df["nb_train_circule"] = df.nb_train_prevu - df.nb_annulation
    circ = df.nb_train_circule.replace(0, np.nan)
    df["taux_annulation"] = df.nb_annulation / df.nb_train_prevu.replace(0, np.nan)
    df["taux_retard_depart"] = df.nb_train_depart_retard / circ
    df["taux_retard_arrivee"] = df.nb_train_retard_arrivee / circ
    df["taux_retard_sup15"] = df.nb_train_retard_sup_15 / circ
    df["taux_retard_sup30"] = df.nb_train_retard_sup_30 / circ
    df["taux_retard_sup60"] = df.nb_train_retard_sup_60 / circ
    df["taux_ponctualite"] = 1 - df.taux_retard_arrivee
    pct = [f"prct_cause_{c}" for c in CAUSES]
    df["somme_prct_causes"] = df[pct].sum(axis=1).round(2)
    df["cause_principale"] = np.where(df.somme_prct_causes > 0,
                                      df[pct].idxmax(axis=1).str.replace("prct_cause_", ""), "aucune")
    df["mois_tres_perturbe"] = (df.taux_retard_sup15 >= 0.20).astype(int)  # cible binaire possible
    # incohérences de la source : plus de trains en retard que de trains circulés, ou >15 min > >5 min
    cnt = ["nb_train_depart_retard", "nb_train_retard_arrivee", "nb_train_retard_sup_15",
           "nb_train_retard_sup_30", "nb_train_retard_sup_60"]
    df["anomalie_donnees"] = ((df[cnt].gt(df.nb_train_circule, axis=0)).any(axis=1)
                              | (df.nb_train_retard_sup_15 > df.nb_train_retard_arrivee)
                              | (df.nb_train_retard_sup_30 > df.nb_train_retard_sup_15)
                              | (df.nb_train_retard_sup_60 > df.nb_train_retard_sup_30)).astype(int)
    for c in ["taux_retard_depart", "taux_retard_arrivee", "taux_retard_sup15", "taux_retard_sup30", "taux_retard_sup60"]:
        df[c] = df[c].clip(upper=1)
    df["taux_ponctualite"] = 1 - df.taux_retard_arrivee
    df["exclure_modele"] = ((df.nb_train_circule < 10) | (df.anomalie_donnees == 1)).astype(int)

    # --- commentaires -> indicateurs (POST-HOC : connus après coup, ne pas utiliser comme features)
    cf = pd.DataFrame([comment_features(t if isinstance(t, str) else "") for t in df.commentaire])
    df = pd.concat([df.reset_index(drop=True), cf], axis=1)
    df["posthoc_a_commentaire"] = df.commentaire.notna().astype(int)

    # --- calendrier
    cal = build_calendrier(sorted(df.date.unique()))
    df = df.merge(cal, on="date", how="left")

    # --- météo départ / arrivée / pire des deux
    met = build_meteo()
    mcols = [c for c in met.columns if c not in ("gare", "date")]
    for side in ("depart", "arrivee"):
        m = met.rename(columns={c: f"meteo_{side}_{c}" for c in mcols}).rename(columns={"gare": f"gare_{side}"})
        df = df.merge(m, on=[f"gare_{side}", "date"], how="left")
    for c in mcols:
        a, b = df[f"meteo_depart_{c}"], df[f"meteo_arrivee_{c}"]
        df[f"meteo_liaison_{c}"] = np.fmin(a, b) if c == "tmin_min" else np.fmax(a, b)

    # --- historique (lags par liaison + contexte réseau du mois précédent)
    for col in ("taux_retard_arrivee", "taux_retard_sup15", "taux_annulation", "retard_moyen_tous_trains_arrivee"):
        df = add_lags(df, col)
    net = (df.groupby("date").apply(lambda x: x.nb_train_retard_arrivee.sum() / max(x.nb_train_circule.sum(), 1),
                                    include_groups=False).rename("reseau_taux_retard").reset_index())
    net["date"] = (pd.PeriodIndex(net.date, freq="M") + 1).astype(str)
    df = df.merge(net.rename(columns={"reseau_taux_retard": "reseau_taux_retard_mois_prec"}), on="date", how="left")
    axe = (df.groupby(["axe", "date"]).apply(lambda x: x.nb_train_retard_arrivee.sum() / max(x.nb_train_circule.sum(), 1),
                                             include_groups=False).rename("axe_taux_retard_mois_prec").reset_index())
    axe["date"] = (pd.PeriodIndex(axe.date, freq="M") + 1).astype(str)
    df = df.merge(axe, on=["axe", "date"], how="left")
    df["nb_mois_historique"] = df.groupby(["service", "gare_depart", "gare_arrivee"]).cumcount()

    # --- split temporel conseillé (12 derniers mois = test)
    last = pd.Period(df.date.max(), "M")
    df["split"] = np.where(pd.PeriodIndex(df.date, freq="M") > last - 12, "test", "train")

    # --- ordre des colonnes & export
    df = df.sort_values(["date", "service", "gare_depart", "gare_arrivee"]).reset_index(drop=True)
    first = ["date", "annee", "mois", "service", "gare_depart", "gare_arrivee", "liaison", "axe",
             "international", "distance_km", "duree_moyenne", "vitesse_moy_kmh"]
    df = df[first + [c for c in df.columns if c not in first and c != "commentaire"] + ["commentaire"]]
    for c in df.select_dtypes("float").columns:
        df[c] = df[c].round(4)

    # commentaire sur une seule ligne (sinon Excel / lecteurs CSV simples cassent les lignes)
    df["commentaire"] = (df.commentaire.str.replace(r"\s*[\r\n]+\s*", " | ", regex=True)
                         .str.replace(";", ",", regex=False).str.strip(" |"))
    # CSV standard (Python, pandas, R) : virgule, point décimal, UTF-8 avec BOM
    df.to_csv(OUT / "tgv_mensuel.csv", index=False, encoding="utf-8-sig")
    # CSV pour Excel en français : point-virgule, virgule décimale
    df.to_csv(OUT / "tgv_mensuel_excel_fr.csv", index=False, sep=";", decimal=",", encoding="utf-8-sig")
    try:
        df.to_excel(OUT / "tgv_mensuel.xlsx", index=False, sheet_name="tgv_mensuel", freeze_panes=(1, 6))
    except ImportError:
        pass
    try:
        df.to_parquet(OUT / "tgv_mensuel.parquet", index=False)
    except ImportError:
        pass
    gares.to_csv(OUT / "gares.csv", index=False, encoding="utf-8-sig")
    cal.to_csv(OUT / "calendrier.csv", index=False, encoding="utf-8-sig")
    lia = df.groupby(["service", "gare_depart", "gare_arrivee"]).agg(
        axe=("axe", "first"), international=("international", "first"), distance_km=("distance_km", "first"),
        duree_moyenne=("duree_moyenne", "median"), premier_mois=("date", "min"), dernier_mois=("date", "max"),
        nb_mois=("date", "count"), trains_prevus_total=("nb_train_prevu", "sum"),
        taux_retard_arrivee_moyen=("taux_retard_arrivee", "mean"),
        taux_retard_sup15_moyen=("taux_retard_sup15", "mean")).round(4).reset_index()
    lia.to_csv(OUT / "liaisons.csv", index=False, encoding="utf-8-sig")

    print(f"tgv_mensuel : {df.shape[0]} lignes x {df.shape[1]} colonnes, {df.date.min()} -> {df.date.max()}")
    print(f"liaisons : {len(lia)} | gares : {len(gares)} | split : {df.split.value_counts().to_dict()}")
    print("NaN météo :", int(df.meteo_liaison_precip_mm.isna().sum()))


if __name__ == "__main__":
    main()
