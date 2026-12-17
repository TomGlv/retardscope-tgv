# Schéma de la base PostgreSQL — RetardScope TGV

Tâche 2.3 du planning (S1). Fichiers associés :

- [`db/schema.sql`](../db/schema.sql) : création du schéma `retardscope` (tables, contraintes, index, vues).
- [`scripts/load_postgres.py`](../scripts/load_postgres.py) : charge `data/processed/` dans la base et vérifie le résultat.

```bash
pip install pandas "psycopg[binary]"
createdb retardscope
export DATABASE_URL=postgresql://user:mdp@localhost:5432/retardscope
python scripts/load_postgres.py --check
```

Testé sur PostgreSQL 16 : 59 gares, 146 liaisons, 105 mois, 12 907 lignes de régularité, 6 036 lignes de météo.
La vue `v_dataset_mensuel` redonne exactement `tgv_mensuel.csv` (12 907 lignes, 134 colonnes, aucune différence).

## Vue d'ensemble

```mermaid
erDiagram
    GARE ||--o{ LIAISON : "départ"
    GARE ||--o{ LIAISON : "arrivée"
    GARE ||--o{ METEO_GARE_MOIS : ""
    GARE ||--o{ PASSAGE_TRAIN : ""
    MOIS ||--o{ METEO_GARE_MOIS : ""
    MOIS ||--o{ REGULARITE_MENSUELLE : ""
    MOIS ||--o{ HISTORIQUE_LIAISON_MOIS : ""
    MOIS ||--o{ PREDICTION : ""
    LIAISON ||--o{ REGULARITE_MENSUELLE : ""
    LIAISON ||--o{ HISTORIQUE_LIAISON_MOIS : ""
    LIAISON ||--o{ PREDICTION : ""
    LIAISON ||--o{ FAVORI : ""
    MODELE_ML ||--o{ PREDICTION : ""
    UTILISATEUR ||--o{ FAVORI : ""

    GARE { int id PK; text code_aqst UK; text nom_sncf; char uic; float latitude; float longitude; char pays; bool est_paris; text axe_paris }
    LIAISON { int id PK; text service; int gare_depart_id FK; int gare_arrivee_id FK; text axe; bool international; float distance_km }
    MOIS { date mois PK; smallint annee; smallint numero_mois; text saison; smallint nb_feries; smallint jours_vacances_zone_a; float part_vacances_zones }
    REGULARITE_MENSUELLE { int liaison_id PK; date mois PK; int nb_train_prevu; float taux_retard_arrivee; float retard_moyen_tous_trains_arrivee; text cause_principale; bool mois_tres_perturbe; bool exclure_modele }
    METEO_GARE_MOIS { int gare_id PK; date mois PK; text source; float precip_mm; float neige_cm; float tmin_min; float rafale_max_kmh }
    HISTORIQUE_LIAISON_MOIS { int liaison_id PK; date mois PK; float taux_retard_arrivee_lag1; float taux_retard_arrivee_lag12; int nb_mois_historique }
    PASSAGE_TRAIN { bigint id PK; date date_circulation; text numero_train; char gare_uic; int gare_id FK; text mode_commercial; timestamptz heure_prevue; float retard_min; bool est_ouigo }
    MODELE_ML { int id PK; text nom; text version; text cible; text algorithme; jsonb metriques; bool actif }
    PREDICTION { bigint id PK; int modele_id FK; int liaison_id FK; date mois FK; float valeur; text classe; jsonb explication }
    UTILISATEUR { int id PK; text email UK; text mot_de_passe; text role; bool est_actif }
    FAVORI { int utilisateur_id PK; int liaison_id PK; bool alerte_active; float seuil_alerte }
```

## Les tables

| Groupe | Table | Grain | Clé | Alimentée par |
|---|---|---|---|---|
| Référentiels | `gare` | 1 gare | `id` (+ `code_aqst` unique) | `gares.csv` |
| | `liaison` | 1 liaison orientée par service | `id` (+ `service, depart, arrivee` unique) | `tgv_mensuel.csv` |
| | `mois` | 1 mois calendaire | `mois` (1er du mois) | `calendrier.csv` |
| Faits mensuels | `regularite_mensuelle` | liaison × mois | `liaison_id, mois` | `tgv_mensuel.csv` |
| | `meteo_gare_mois` | gare × mois | `gare_id, mois` | `tgv_mensuel.csv` (météo départ et arrivée) |
| | `historique_liaison_mois` | liaison × mois | `liaison_id, mois` | `tgv_mensuel.csv` (lags) |
| Temps réel | `passage_train` | train × gare × jour | `id` (+ `date, numero, gare_uic` unique) | `collect_trains.py` |
| ML | `modele_ml` | 1 version de modèle | `id` (+ `nom, version` unique) | pipeline d'entraînement |
| | `prediction` | modèle × liaison × mois | `id` (+ `modele, liaison, mois` unique) | pipeline / endpoint de prédiction |
| Application | `utilisateur` | 1 compte | `id` (+ `lower(email)` unique) | API (inscription) |
| | `favori` | utilisateur × liaison | `utilisateur_id, liaison_id` | API |

Deux vues :

- `v_meteo_liaison` recalcule la météo départ, arrivée et « pire des deux » (max, ou min pour `tmin_min`) de chaque liaison.
- `v_dataset_mensuel` reconstruit le dataset d'entraînement avec les mêmes colonnes que `tgv_mensuel.csv`. Le pipeline ML peut lire la base au lieu du CSV sans changer son code de features.

## Choix de conception

**Clés techniques pour les gares.** L'UIC ne peut pas servir de clé : `PARIS VAUGIRARD` et `PARIS MONTPARNASSE` partagent `87391102`, et les 8 gares étrangères n'en ont pas. On garde le nom AQST comme identifiant métier unique (`code_aqst`), et `code_aqst` peut être NULL pour les gares que seule la collecte temps réel voit (Massy TGV, Aéroport CDG 2, Paris Austerlitz…).

**Le service fait partie de la liaison.** Depuis juillet 2025, 16 paires de gares existent à la fois en National et en International. Une liaison est donc `(service, gare_depart, gare_arrivee)`, comme la clé du README. La colonne `international` (liaison vers l'étranger) est différente de `service` : `BELLEGARDE (AIN) -> PARIS LYON` est en service International sans être internationale.

**La météo est normalisée.** Dans le CSV, la météo est copiée sur chaque ligne (départ, arrivée, liaison). En base, elle est stockée une fois par gare et par mois (6 036 lignes au lieu de 3 × 12 907). La colonne `source` (`observee` / `prevision` / `climatologie`) permet de stocker les prévisions pour les mois à prédire, comme le demande le README.

**Les cibles restent stockées.** Les taux (`taux_retard_arrivee`…) sont recalculables à partir des volumes, mais l'ETL les plafonne à 1 et gère les divisions par zéro. On les stocke tels que `build_dataset.py` les produit, pour que la base et le CSV donnent les mêmes chiffres. `nb_train_circule` n'a pas de contrainte `>= 0`, car la source contient quelques mois avec plus d'annulations que de trains prévus.

**Les features historiques sont à part.** `historique_liaison_mois` est recalculable à tout moment depuis `regularite_mensuelle`. La séparer évite de mélanger faits et features, et permet de la vider et de la recalculer sans toucher aux données sources.

**Les colonnes post-hoc sont marquées.** Les `posthoc_*` et `commentaire` sont dans `regularite_mensuelle` mais préfixées et commentées : elles ne doivent jamais entrer dans les features. `posthoc_a_commentaire` n'est pas stockée, la vue la calcule (`commentaire IS NOT NULL`).

**Prédictions versionnées.** Chaque prédiction pointe vers le modèle qui l'a produite. On peut donc comparer la baseline « mois précédent » et LightGBM sur les mêmes liaisons et mois, ce qui sert directement l'objectif SMART (MAE au moins 15 % meilleure que la baseline). Un index partiel garantit qu'un seul modèle est `actif` par cible : c'est celui que l'API sert. `explication` (JSONB) stocke les principales contributions SHAP affichées dans le front. Pour prédire un mois futur, il suffit d'insérer ce mois dans `mois` (ses variables calendaires sont connues à l'avance).

**Utilisateurs compatibles Django.** La table `utilisateur` décrit les champs attendus. Côté Django, elle sera créée par un modèle utilisateur personnalisé (`AbstractUser`, connexion par email, `AUTH_USER_MODEL`), dont le hash de mot de passe est géré par Django. `favori` porte aussi une alerte optionnelle (prévenir si la prédiction dépasse un seuil).

**Temps réel.** `passage_train` reprend la table SQLite `passages` de `collect_trains.py`, avec des types propres (`DATE`, `TIMESTAMPTZ`, `BOOLEAN`) et la même clé d'upsert `(date_circulation, numero_train, gare_uic)`. `est_ouigo` est une colonne générée. `gare_id` est résolu par l'ETL à partir de l'UIC.

## Points à régler avec l'équipe

1. **UIC différents entre la collecte et `gares.csv`.** `collect_trains.py` utilise `87391003` pour Paris Montparnasse et `87318964` pour Avignon TGV, alors que `gares.csv` donne `87391102` et `87981902`. Il faut choisir le bon code avant de relier `passage_train.gare_id` aux gares.
2. **Django ou SQL comme source de vérité.** Si l'API est en Django, les migrations Django doivent créer les tables. Proposition : écrire les modèles Django à partir de ce schéma (mêmes noms de tables via `db_table`), et garder `schema.sql` comme référence du rapport.
3. **Prédictions par train.** Le schéma prédit au niveau liaison × mois (le dataset disponible). Si le modèle temps réel voit le jour, on ajoutera une table `prediction_train` liée à `passage_train`.
