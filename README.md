# RetardScope TGV — dataset

Prédire les retards des TGV (inOui, Ouigo, internationaux) en France.
Projet PFE B3 IA & Data 2026-2027.

## Deux datasets

| Fichier | Grain | Période | Statut |
|---|---|---|---|
| `data/processed/tgv_mensuel.csv` | 1 liaison orientée × 1 mois | 2018-01 → 2026-09 | **prêt** |
| `data/processed/tgv_trains.csv` | 1 train × 1 gare d'arrivée | à partir du lancement de la collecte | **collecte à lancer** |

Le dataset mensuel est l'historique officiel (SNCF / AQST), enrichi avec la météo, le calendrier et l'historique de chaque liaison.
⚠️ Il **ne distingue pas inOui et Ouigo** (la SNCF agrège tous les TGV d'une liaison).
La distinction inOui / Ouigo et le retard **par train** viennent de la collecte temps réel (`collect_trains.py`).

## Reproduire

```bash
pip install pandas requests pyarrow
python scripts/fetch_sources.py     # télécharge data/raw/ (~15 min, à cause du quota météo)
python scripts/build_dataset.py     # construit data/processed/
```

### Collecte train par train (à lancer dès maintenant)
1. Demander un token gratuit : https://numerique.sncf.com/startup/api/
2. Créer `.env` à la racine : `SNCF_API_TOKEN=xxxxxxxx`
3. Tester : `python scripts/collect_trains.py`
4. Planifier toutes les 15 min (Windows, PowerShell) :
   ```powershell
   schtasks /Create /SC MINUTE /MO 15 /TN RetardScopeCollect /TR "python C:\Users\tomga\retardscope-tgv\scripts\collect_trains.py"
   ```
   Le PC doit rester allumé. Pour une collecte continue, mieux vaut un petit VPS ou un Raspberry Pi avec un cron `*/15 * * * *`.
5. Exporter : `python scripts/collect_trains.py --export` → `data/processed/tgv_trains.csv`

## Sources

| Source | Lien | Usage |
|---|---|---|
| Régularité mensuelle TGV par liaison (AQST) | ressources.data.sncf.com, `regularite-mensuelle-tgv-aqst` | cibles et causes |
| Gares de voyageurs | ressources.data.sncf.com, `gares-de-voyageurs` | coordonnées, codes UIC |
| Calendrier scolaire | data.education.gouv.fr, `fr-en-calendrier-scolaire` | vacances zones A/B/C |
| Jours fériés | calendrier.api.gouv.fr | fériés, ponts |
| Météo historique | archive-api.open-meteo.com | météo journalière par gare, agrégée au mois |
| Temps réel par train | api.sncf.com (Navitia) | retards inOui / Ouigo par train |

## Dictionnaire — `tgv_mensuel.csv`

**Clé unique** : `date` + `service` + `gare_depart` + `gare_arrivee`.
`service` = National / International. Depuis juillet 2025, certaines liaisons existent sous les deux.

### Identité de la liaison
| Colonne | Description |
|---|---|
| `date`, `annee`, `mois`, `trimestre`, `saison` | mois concerné |
| `liaison`, `liaison_non_orientee` | « A -> B » / « A <-> B » |
| `axe` | Sud-Est, Atlantique, Nord, Est (selon la gare parisienne) ou Province-Province |
| `international`, `pays_depart`, `pays_arrivee` | liaison vers l'étranger |
| `lat_*`, `lon_*`, `distance_km` | coordonnées et distance à vol d'oiseau |
| `duree_moyenne`, `vitesse_moy_kmh` | durée de trajet (min). Mise à NaN si aberrante (`duree_aberrante` = 1) |
| `depuis_paris`, `vers_paris` | booléens |

### Volumes et cibles (ce qu'on prédit)
| Colonne | Description |
|---|---|
| `nb_train_prevu`, `nb_annulation`, `nb_train_circule` | volumes |
| `taux_retard_arrivee` | part des trains arrivés en retard (seuil AQST : 5 min). **Cible principale (régression)** |
| `taux_retard_sup15`, `_sup30`, `_sup60` | part des trains avec plus de 15, 30 ou 60 min de retard |
| `taux_retard_depart`, `taux_annulation`, `taux_ponctualite` | autres taux |
| `retard_moyen_arrivee` | retard moyen des trains en retard (min) |
| `retard_moyen_tous_trains_arrivee` | retard moyen sur tous les trains (min). **Cible de régression** |
| `mois_tres_perturbe` | 1 si plus de 20 % des trains ont plus de 15 min de retard. **Cible de classification** |
| `prct_cause_*` | répartition des causes de retard (%) : externe, infra, gestion_trafic, materiel_roulant, gestion_gare, prise_en_charge_voyageurs |
| `cause_principale` | cause majoritaire. **Cible multi-classe** |

### Calendrier (connu à l'avance → feature)
`nb_jours`, `nb_jours_weekend`, `nb_vendredis`, `nb_feries`, `nb_ponts`, `jours_vacances_zone_a/b/c`, `jours_vacances_au_moins_une_zone`, `part_vacances_zones`, `jours_confinement`, `mois_sin`, `mois_cos`

### Météo (`meteo_depart_*`, `meteo_arrivee_*`, `meteo_liaison_*` = pire des deux)
`precip_mm`, `jours_pluie_forte` (≥ 10 mm), `neige_cm`, `jours_neige`, `tmin_min`, `jours_gel`, `tmax_max`, `jours_canicule` (≥ 33 °C), `rafale_max_kmh`, `jours_rafale_70`.
Ce sont des valeurs observées. En production, on les remplace par les prévisions ou par la climatologie.

### Historique de la liaison (calculé sans fuite : uniquement les mois précédents)
Pour `taux_retard_arrivee`, `taux_retard_sup15`, `taux_annulation` et `retard_moyen_tous_trains_arrivee` :
`*_lag1` (mois précédent), `*_lag12` (même mois l'an passé), `*_moy3_prec`, `*_moy12_prec`, `*_hist_prec` (moyenne de tout l'historique).
Plus `reseau_taux_retard_mois_prec`, `axe_taux_retard_mois_prec` et `nb_mois_historique`.

### ⚠️ Colonnes post-hoc (NE PAS utiliser comme features)
`posthoc_*` est extrait du commentaire SNCF rédigé après le mois : grève, météo, accident de personne, signalisation/caténaire, matériel, sécurité, travaux, animal/obstacle, incendie, nombre d'incidents cités.
Ces colonnes servent à l'analyse exploratoire et à l'explication, jamais à l'entraînement (ce serait de la fuite de données).
`commentaire` contient le texte brut.

### Qualité
| Colonne | Description |
|---|---|
| `anomalie_donnees` | incohérence dans la source (plus de trains en retard que de trains circulés, ou plus de 15 min > plus de 5 min…). Taux plafonnés à 1 |
| `exclure_modele` | 1 si moins de 10 trains circulés ou si anomalie. **À filtrer avant l'entraînement** |
| `split` | `test` = les 12 derniers mois, `train` = le reste (split temporel, jamais aléatoire) |

## Dimensions
- `gares.csv` : 59 gares (nom AQST, nom SNCF, UIC, coordonnées, pays, axe)
- `liaisons.csv` : statistiques globales par liaison
- `calendrier.csv` : variables calendaires par mois

## Dictionnaire — `tgv_trains.csv` (collecte)
`date_circulation`, `numero_train`, `gare_nom`, `gare_uic`, `mode_commercial` (TGV INOUI / OUIGO / Intercités…), `direction`, `heure_prevue`, `heure_reelle`, `retard_min`, `retard_sup5`, `retard_sup15`, `perturbe`, `effet`, `cause`, `message`, `heure`, `jour_semaine`, `weekend`, `mois`, `est_ouigo`.

## Licences des données
- Retards train par train (`data/trains/`) : « Retards des trains : Train Nomade, d'après le temps réel SNCF Voyageurs », https://trainnomade.fr/donnees/retards-trains/, licence ODbL 1.0. Données filtrées (TGV uniquement), redistribuées sous ODbL.
- SNCF Open Data (régularité TGV, gares) : licence ODbL. Source : SNCF Voyageurs / AQST.
- Calendrier scolaire et jours fériés : Licence Ouverte Etalab.
- Météo : Open-Meteo (CC BY 4.0), données ERA5 / Copernicus.
Le dataset dérivé `data/processed/` est redistribué sous ODbL.
