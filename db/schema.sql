-- =============================================================================
-- RetardScope TGV : schéma PostgreSQL (v1)
-- Cible : PostgreSQL 14+ (testé sur 16).
-- Documentation : docs/schema_bdd.md
--
-- Ordre des blocs :
--   1. Référentiels      : gare, liaison, mois
--   2. Faits mensuels    : regularite_mensuelle, meteo_gare_mois, historique_liaison_mois
--   3. Temps réel        : passage_train (collecte Navitia, 1 train x 1 gare)
--   4. ML                : modele_ml, prediction
--   5. Application       : utilisateur, favori
--   6. Vues              : v_meteo_liaison, v_dataset_mensuel (reconstruit tgv_mensuel.csv)
--
-- Le script est idempotent sur une base vide : il supprime puis recrée le schéma
-- « retardscope ». NE PAS lancer sur une base de production contenant des données.
-- =============================================================================

DROP SCHEMA IF EXISTS retardscope CASCADE;
CREATE SCHEMA retardscope;
SET search_path TO retardscope, public;

-- -----------------------------------------------------------------------------
-- 1. RÉFÉRENTIELS
-- -----------------------------------------------------------------------------

-- Gares : les 59 gares AQST (data/processed/gares.csv) + les gares vues par la
-- collecte temps réel qui ne sont pas dans l'AQST (Massy, CDG 2, Austerlitz…).
-- L'UIC n'est PAS unique : PARIS VAUGIRARD et PARIS MONTPARNASSE partagent 87391102,
-- et les gares étrangères n'en ont pas. D'où une clé technique.
CREATE TABLE gare (
    id              SERIAL PRIMARY KEY,
    code_aqst       TEXT UNIQUE,                 -- « PARIS LYON », NULL si gare hors AQST
    nom_sncf        TEXT,                        -- « Paris Gare de Lyon »
    uic             CHAR(8),                     -- code UIC 8 chiffres, NULL à l'étranger
    latitude        DOUBLE PRECISION NOT NULL CHECK (latitude BETWEEN -90 AND 90),
    longitude       DOUBLE PRECISION NOT NULL CHECK (longitude BETWEEN -180 AND 180),
    pays            CHAR(2) NOT NULL DEFAULT 'FR', -- ISO 3166-1 alpha-2
    est_paris       BOOLEAN NOT NULL DEFAULT FALSE,
    axe_paris       TEXT CHECK (axe_paris IN ('Sud-Est', 'Atlantique', 'Nord', 'Est')),
    CHECK (code_aqst IS NOT NULL OR uic IS NOT NULL),
    CHECK (uic ~ '^[0-9]{8}$')
);
CREATE INDEX gare_uic_idx ON gare (uic);

-- Liaison orientée A -> B pour un service donné.
-- Depuis juillet 2025, une même paire peut exister en National ET en International
-- (16 cas) : le service fait donc partie de la clé.
CREATE TABLE liaison (
    id                  SERIAL PRIMARY KEY,
    service             TEXT NOT NULL CHECK (service IN ('National', 'International')),
    gare_depart_id      INTEGER NOT NULL REFERENCES gare (id),
    gare_arrivee_id     INTEGER NOT NULL REFERENCES gare (id),
    axe                 TEXT NOT NULL CHECK (axe IN ('Sud-Est', 'Atlantique', 'Nord', 'Est', 'Province-Province')),
    international       BOOLEAN NOT NULL,        -- vers / depuis l'étranger (≠ service, cf. doc)
    distance_km         DOUBLE PRECISION CHECK (distance_km >= 0), -- vol d'oiseau
    depuis_paris        BOOLEAN NOT NULL DEFAULT FALSE,
    vers_paris          BOOLEAN NOT NULL DEFAULT FALSE,
    UNIQUE (service, gare_depart_id, gare_arrivee_id),
    CHECK (gare_depart_id <> gare_arrivee_id)
);
CREATE INDEX liaison_depart_idx  ON liaison (gare_depart_id);
CREATE INDEX liaison_arrivee_idx ON liaison (gare_arrivee_id);

-- Mois calendaire (data/processed/calendrier.csv). Clé = 1er jour du mois.
-- Ces variables sont connues à l'avance : on peut insérer les mois futurs pour prédire.
CREATE TABLE mois (
    mois                             DATE PRIMARY KEY CHECK (EXTRACT(DAY FROM mois) = 1),
    annee                            SMALLINT NOT NULL,
    numero_mois                      SMALLINT NOT NULL CHECK (numero_mois BETWEEN 1 AND 12),
    trimestre                        SMALLINT NOT NULL CHECK (trimestre BETWEEN 1 AND 4),
    saison                           TEXT NOT NULL CHECK (saison IN ('hiver', 'printemps', 'ete', 'automne')),
    nb_jours                         SMALLINT NOT NULL,
    nb_jours_weekend                 SMALLINT NOT NULL,
    nb_vendredis                     SMALLINT NOT NULL,
    nb_feries                        SMALLINT NOT NULL,
    nb_ponts                         SMALLINT NOT NULL,
    jours_vacances_zone_a            SMALLINT NOT NULL,
    jours_vacances_zone_b            SMALLINT NOT NULL,
    jours_vacances_zone_c            SMALLINT NOT NULL,
    jours_vacances_au_moins_une_zone SMALLINT NOT NULL,
    part_vacances_zones              DOUBLE PRECISION NOT NULL,
    jours_confinement                SMALLINT NOT NULL DEFAULT 0,
    mois_sin                         DOUBLE PRECISION NOT NULL,
    mois_cos                         DOUBLE PRECISION NOT NULL,
    CHECK (annee = EXTRACT(YEAR FROM mois) AND numero_mois = EXTRACT(MONTH FROM mois))
);

-- -----------------------------------------------------------------------------
-- 2. FAITS MENSUELS (historique AQST)
-- -----------------------------------------------------------------------------

-- 1 ligne = 1 liaison x 1 mois. Contient les volumes bruts de la source,
-- les cibles calculées par build_dataset.py et les colonnes post-hoc.
CREATE TABLE regularite_mensuelle (
    liaison_id                          INTEGER NOT NULL REFERENCES liaison (id),
    mois                                DATE    NOT NULL REFERENCES mois (mois),

    -- durée de trajet du mois (NULL si aberrante)
    duree_moyenne                       DOUBLE PRECISION,
    vitesse_moy_kmh                     DOUBLE PRECISION,
    duree_aberrante                     BOOLEAN NOT NULL DEFAULT FALSE,

    -- volumes (source AQST)
    nb_train_prevu                      INTEGER NOT NULL CHECK (nb_train_prevu >= 0),
    nb_annulation                       INTEGER NOT NULL CHECK (nb_annulation >= 0),
    nb_train_circule                    INTEGER NOT NULL,  -- prevu - annulation, peut être < 0 dans la source
    nb_train_depart_retard              INTEGER,
    retard_moyen_depart                 DOUBLE PRECISION,
    retard_moyen_tous_trains_depart     DOUBLE PRECISION,
    nb_train_retard_arrivee             INTEGER,
    retard_moyen_arrivee                DOUBLE PRECISION,
    retard_moyen_tous_trains_arrivee    DOUBLE PRECISION,  -- CIBLE régression
    nb_train_retard_sup_15              INTEGER,
    retard_moyen_trains_retard_sup15    DOUBLE PRECISION,
    nb_train_retard_sup_30              INTEGER,
    nb_train_retard_sup_60              INTEGER,

    -- taux dérivés (plafonnés à 1 par l'ETL)
    taux_annulation                     DOUBLE PRECISION,
    taux_retard_depart                  DOUBLE PRECISION,
    taux_retard_arrivee                 DOUBLE PRECISION,  -- CIBLE principale
    taux_retard_sup15                   DOUBLE PRECISION,
    taux_retard_sup30                   DOUBLE PRECISION,
    taux_retard_sup60                   DOUBLE PRECISION,
    taux_ponctualite                    DOUBLE PRECISION,

    -- causes (%)
    prct_cause_externe                  DOUBLE PRECISION,
    prct_cause_infra                    DOUBLE PRECISION,
    prct_cause_gestion_trafic           DOUBLE PRECISION,
    prct_cause_materiel_roulant         DOUBLE PRECISION,
    prct_cause_gestion_gare             DOUBLE PRECISION,
    prct_cause_prise_en_charge_voyageurs DOUBLE PRECISION,
    somme_prct_causes                   DOUBLE PRECISION,
    cause_principale                    TEXT CHECK (cause_principale IN (
                                            'externe', 'infra', 'gestion_trafic', 'materiel_roulant',
                                            'gestion_gare', 'prise_en_charge_voyageurs', 'aucune')),  -- CIBLE multi-classe
    mois_tres_perturbe                  BOOLEAN NOT NULL,  -- CIBLE classification

    -- qualité / split
    anomalie_donnees                    BOOLEAN NOT NULL DEFAULT FALSE,
    exclure_modele                      BOOLEAN NOT NULL DEFAULT FALSE,
    split                               TEXT CHECK (split IN ('train', 'test')),

    -- POST-HOC : jamais en feature (fuite de données)
    posthoc_greve                       BOOLEAN NOT NULL DEFAULT FALSE,
    posthoc_meteo                       BOOLEAN NOT NULL DEFAULT FALSE,
    posthoc_accident_personne           BOOLEAN NOT NULL DEFAULT FALSE,
    posthoc_infra_signalisation         BOOLEAN NOT NULL DEFAULT FALSE,
    posthoc_materiel                    BOOLEAN NOT NULL DEFAULT FALSE,
    posthoc_securite                    BOOLEAN NOT NULL DEFAULT FALSE,
    posthoc_travaux                     BOOLEAN NOT NULL DEFAULT FALSE,
    posthoc_animal_obstacle             BOOLEAN NOT NULL DEFAULT FALSE,
    posthoc_incendie                    BOOLEAN NOT NULL DEFAULT FALSE,
    posthoc_nb_incidents_cites          SMALLINT NOT NULL DEFAULT 0,
    commentaire                         TEXT,       -- texte brut SNCF ; posthoc_a_commentaire = commentaire IS NOT NULL

    PRIMARY KEY (liaison_id, mois)
);
CREATE INDEX regularite_mois_idx ON regularite_mensuelle (mois);

-- Météo agrégée au mois par gare (Open-Meteo). Normalisée : la météo « départ »,
-- « arrivée » et « liaison » du CSV se recalculent par jointure (voir v_meteo_liaison).
CREATE TABLE meteo_gare_mois (
    gare_id             INTEGER NOT NULL REFERENCES gare (id),
    mois                DATE    NOT NULL REFERENCES mois (mois),
    source              TEXT    NOT NULL DEFAULT 'observee' CHECK (source IN ('observee', 'prevision', 'climatologie')),
    precip_mm           DOUBLE PRECISION,
    jours_pluie_forte   SMALLINT,          -- >= 10 mm
    neige_cm            DOUBLE PRECISION,
    jours_neige         SMALLINT,
    tmin_min            DOUBLE PRECISION,
    jours_gel           SMALLINT,
    tmax_max            DOUBLE PRECISION,
    jours_canicule      SMALLINT,          -- >= 33 °C
    rafale_max_kmh      DOUBLE PRECISION,
    jours_rafale_70     SMALLINT,
    PRIMARY KEY (gare_id, mois)
);

-- Features historiques (lags, moyennes glissantes) calculées par l'ETL,
-- uniquement à partir des mois précédents. Table séparée car recalculable.
CREATE TABLE historique_liaison_mois (
    liaison_id                                  INTEGER NOT NULL REFERENCES liaison (id),
    mois                                        DATE    NOT NULL REFERENCES mois (mois),
    taux_retard_arrivee_lag1                    DOUBLE PRECISION,
    taux_retard_arrivee_lag12                   DOUBLE PRECISION,
    taux_retard_arrivee_moy3_prec               DOUBLE PRECISION,
    taux_retard_arrivee_moy12_prec              DOUBLE PRECISION,
    taux_retard_arrivee_hist_prec               DOUBLE PRECISION,
    taux_retard_sup15_lag1                      DOUBLE PRECISION,
    taux_retard_sup15_lag12                     DOUBLE PRECISION,
    taux_retard_sup15_moy3_prec                 DOUBLE PRECISION,
    taux_retard_sup15_moy12_prec                DOUBLE PRECISION,
    taux_retard_sup15_hist_prec                 DOUBLE PRECISION,
    taux_annulation_lag1                        DOUBLE PRECISION,
    taux_annulation_lag12                       DOUBLE PRECISION,
    taux_annulation_moy3_prec                   DOUBLE PRECISION,
    taux_annulation_moy12_prec                  DOUBLE PRECISION,
    taux_annulation_hist_prec                   DOUBLE PRECISION,
    retard_moyen_tous_trains_arrivee_lag1       DOUBLE PRECISION,
    retard_moyen_tous_trains_arrivee_lag12      DOUBLE PRECISION,
    retard_moyen_tous_trains_arrivee_moy3_prec  DOUBLE PRECISION,
    retard_moyen_tous_trains_arrivee_moy12_prec DOUBLE PRECISION,
    retard_moyen_tous_trains_arrivee_hist_prec  DOUBLE PRECISION,
    reseau_taux_retard_mois_prec                DOUBLE PRECISION,
    axe_taux_retard_mois_prec                   DOUBLE PRECISION,
    nb_mois_historique                          INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (liaison_id, mois)
);

-- -----------------------------------------------------------------------------
-- 3. TEMPS RÉEL : passages de trains (collect_trains.py, toutes les 15 min)
-- -----------------------------------------------------------------------------

-- 1 ligne = 1 train x 1 gare d'arrivée x 1 jour. Remplace la table SQLite « passages ».
-- gare_uic est gardé tel que reçu de Navitia ; gare_id est résolu par l'ETL
-- (NULL tant que la gare n'est pas dans le référentiel).
CREATE TABLE passage_train (
    id                  BIGSERIAL PRIMARY KEY,
    date_circulation    DATE        NOT NULL,
    numero_train        TEXT        NOT NULL,
    gare_uic            CHAR(8)     NOT NULL,
    gare_id             INTEGER     REFERENCES gare (id),
    mode_commercial     TEXT        NOT NULL,     -- TGV INOUI, OUIGO, Intercités…
    reseau              TEXT,
    origine             TEXT,
    direction           TEXT,
    heure_prevue        TIMESTAMPTZ NOT NULL,
    heure_reelle        TIMESTAMPTZ,
    retard_min          DOUBLE PRECISION,         -- NULL tant que pas d'heure réelle
    data_freshness      TEXT,                     -- realtime / base_schedule
    perturbe            BOOLEAN     NOT NULL DEFAULT FALSE,
    effet               TEXT,                     -- SIGNIFICANT_DELAYS, NO_SERVICE…
    cause               TEXT,
    message             TEXT,
    premiere_vue        TIMESTAMPTZ NOT NULL DEFAULT now(),
    derniere_maj        TIMESTAMPTZ NOT NULL DEFAULT now(),
    est_ouigo           BOOLEAN GENERATED ALWAYS AS (mode_commercial LIKE 'OUIGO%') STORED,
    UNIQUE (date_circulation, numero_train, gare_uic)   -- clé de l'upsert de la collecte
);
CREATE INDEX passage_train_gare_date_idx ON passage_train (gare_id, date_circulation);
CREATE INDEX passage_train_heure_idx     ON passage_train (heure_prevue);

-- -----------------------------------------------------------------------------
-- 4. ML : modèles et prédictions
-- -----------------------------------------------------------------------------

CREATE TABLE modele_ml (
    id                  SERIAL PRIMARY KEY,
    nom                 TEXT NOT NULL,            -- ex. « lgbm_taux_retard »
    version             TEXT NOT NULL,            -- ex. « 2026-12-15 » ou hash git
    cible               TEXT NOT NULL CHECK (cible IN (
                            'taux_retard_arrivee', 'retard_moyen_tous_trains_arrivee',
                            'mois_tres_perturbe', 'cause_principale')),
    algorithme          TEXT NOT NULL,            -- baseline_mois_prec, lightgbm, xgboost…
    hyperparametres     JSONB NOT NULL DEFAULT '{}'::jsonb,
    features            JSONB NOT NULL DEFAULT '[]'::jsonb,   -- liste des colonnes utilisées
    metriques           JSONB NOT NULL DEFAULT '{}'::jsonb,   -- {"mae": .., "mae_baseline": .., "gain_pct": ..}
    periode_train_fin   DATE,
    chemin_artefact     TEXT,                     -- fichier .joblib / .txt sur le serveur
    actif               BOOLEAN NOT NULL DEFAULT FALSE,
    cree_le             TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (nom, version)
);
-- Un seul modèle actif par cible (celui que l'API sert).
CREATE UNIQUE INDEX modele_ml_un_actif_par_cible ON modele_ml (cible) WHERE actif;

-- Une prédiction = un modèle x une liaison x un mois. Plusieurs modèles peuvent
-- prédire le même couple (comparaison baseline / LightGBM). La valeur réelle se lit
-- dans regularite_mensuelle une fois le mois publié par l'AQST.
CREATE TABLE prediction (
    id                  BIGSERIAL PRIMARY KEY,
    modele_id           INTEGER NOT NULL REFERENCES modele_ml (id) ON DELETE CASCADE,
    liaison_id          INTEGER NOT NULL REFERENCES liaison (id),
    mois                DATE    NOT NULL REFERENCES mois (mois),
    valeur              DOUBLE PRECISION,         -- régression : taux ou minutes ; classif binaire : probabilité
    classe              TEXT,                     -- multi-classe : cause prédite
    intervalle_bas      DOUBLE PRECISION,
    intervalle_haut     DOUBLE PRECISION,
    explication         JSONB,                    -- top contributions SHAP {"feature": valeur, ...}
    cree_le             TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (modele_id, liaison_id, mois),
    CHECK (valeur IS NOT NULL OR classe IS NOT NULL)
);
CREATE INDEX prediction_liaison_mois_idx ON prediction (liaison_id, mois);

-- -----------------------------------------------------------------------------
-- 5. APPLICATION : utilisateurs et favoris
-- -----------------------------------------------------------------------------
-- Avec Django, cette table sera gérée par un modèle utilisateur personnalisé
-- (AbstractUser, USERNAME_FIELD = email). Les colonnes ci-dessous en sont le reflet.

CREATE TABLE utilisateur (
    id                  SERIAL PRIMARY KEY,
    email               TEXT NOT NULL,
    mot_de_passe        TEXT NOT NULL,            -- hash (PBKDF2/Argon2 via Django), jamais en clair
    prenom              TEXT,
    nom                 TEXT,
    role                TEXT NOT NULL DEFAULT 'voyageur' CHECK (role IN ('voyageur', 'analyste', 'admin')),
    est_actif           BOOLEAN NOT NULL DEFAULT TRUE,
    date_inscription    TIMESTAMPTZ NOT NULL DEFAULT now(),
    derniere_connexion  TIMESTAMPTZ
);
CREATE UNIQUE INDEX utilisateur_email_unique ON utilisateur (lower(email));

CREATE TABLE favori (
    utilisateur_id      INTEGER NOT NULL REFERENCES utilisateur (id) ON DELETE CASCADE,
    liaison_id          INTEGER NOT NULL REFERENCES liaison (id) ON DELETE CASCADE,
    alerte_active       BOOLEAN NOT NULL DEFAULT FALSE,  -- prévenir si la prédiction dépasse le seuil
    seuil_alerte        DOUBLE PRECISION CHECK (seuil_alerte BETWEEN 0 AND 1),
    cree_le             TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (utilisateur_id, liaison_id)
);

-- -----------------------------------------------------------------------------
-- 6. VUES
-- -----------------------------------------------------------------------------

-- Météo départ / arrivée / « pire des deux » pour chaque liaison et mois.
CREATE VIEW v_meteo_liaison AS
SELECT l.id AS liaison_id, m.mois,
       d.precip_mm AS meteo_depart_precip_mm,          a.precip_mm AS meteo_arrivee_precip_mm,
       d.jours_pluie_forte AS meteo_depart_jours_pluie_forte, a.jours_pluie_forte AS meteo_arrivee_jours_pluie_forte,
       d.neige_cm AS meteo_depart_neige_cm,            a.neige_cm AS meteo_arrivee_neige_cm,
       d.jours_neige AS meteo_depart_jours_neige,      a.jours_neige AS meteo_arrivee_jours_neige,
       d.tmin_min AS meteo_depart_tmin_min,            a.tmin_min AS meteo_arrivee_tmin_min,
       d.jours_gel AS meteo_depart_jours_gel,          a.jours_gel AS meteo_arrivee_jours_gel,
       d.tmax_max AS meteo_depart_tmax_max,            a.tmax_max AS meteo_arrivee_tmax_max,
       d.jours_canicule AS meteo_depart_jours_canicule, a.jours_canicule AS meteo_arrivee_jours_canicule,
       d.rafale_max_kmh AS meteo_depart_rafale_max_kmh, a.rafale_max_kmh AS meteo_arrivee_rafale_max_kmh,
       d.jours_rafale_70 AS meteo_depart_jours_rafale_70, a.jours_rafale_70 AS meteo_arrivee_jours_rafale_70,
       GREATEST(d.precip_mm, a.precip_mm)                 AS meteo_liaison_precip_mm,
       GREATEST(d.jours_pluie_forte, a.jours_pluie_forte) AS meteo_liaison_jours_pluie_forte,
       GREATEST(d.neige_cm, a.neige_cm)                   AS meteo_liaison_neige_cm,
       GREATEST(d.jours_neige, a.jours_neige)             AS meteo_liaison_jours_neige,
       LEAST(d.tmin_min, a.tmin_min)                      AS meteo_liaison_tmin_min,
       GREATEST(d.jours_gel, a.jours_gel)                 AS meteo_liaison_jours_gel,
       GREATEST(d.tmax_max, a.tmax_max)                   AS meteo_liaison_tmax_max,
       GREATEST(d.jours_canicule, a.jours_canicule)       AS meteo_liaison_jours_canicule,
       GREATEST(d.rafale_max_kmh, a.rafale_max_kmh)       AS meteo_liaison_rafale_max_kmh,
       GREATEST(d.jours_rafale_70, a.jours_rafale_70)     AS meteo_liaison_jours_rafale_70
FROM liaison l
CROSS JOIN mois m
LEFT JOIN meteo_gare_mois d ON d.gare_id = l.gare_depart_id  AND d.mois = m.mois
LEFT JOIN meteo_gare_mois a ON a.gare_id = l.gare_arrivee_id AND a.mois = m.mois;

-- Reconstruit le dataset d'entraînement (même grain et mêmes colonnes que
-- data/processed/tgv_mensuel.csv) : c'est ce que lit le pipeline ML.
CREATE VIEW v_dataset_mensuel AS
SELECT to_char(r.mois, 'YYYY-MM') AS date,
       m.annee, m.numero_mois AS mois, m.trimestre, m.saison,
       l.service, gd.code_aqst AS gare_depart, ga.code_aqst AS gare_arrivee,
       gd.code_aqst || ' -> ' || ga.code_aqst AS liaison,
       LEAST(gd.code_aqst COLLATE "C", ga.code_aqst COLLATE "C") || ' <-> '
         || GREATEST(gd.code_aqst COLLATE "C", ga.code_aqst COLLATE "C") AS liaison_non_orientee,
       l.axe, l.international, l.distance_km, l.depuis_paris, l.vers_paris,
       gd.latitude AS lat_depart, gd.longitude AS lon_depart, gd.pays AS pays_depart,
       ga.latitude AS lat_arrivee, ga.longitude AS lon_arrivee, ga.pays AS pays_arrivee,
       r.duree_moyenne, r.vitesse_moy_kmh, r.duree_aberrante, r.nb_train_prevu, r.nb_annulation,
       r.nb_train_circule, r.nb_train_depart_retard, r.retard_moyen_depart,
       r.retard_moyen_tous_trains_depart, r.nb_train_retard_arrivee, r.retard_moyen_arrivee,
       r.retard_moyen_tous_trains_arrivee, r.nb_train_retard_sup_15,
       r.retard_moyen_trains_retard_sup15, r.nb_train_retard_sup_30, r.nb_train_retard_sup_60,
       r.taux_annulation, r.taux_retard_depart, r.taux_retard_arrivee, r.taux_retard_sup15,
       r.taux_retard_sup30, r.taux_retard_sup60, r.taux_ponctualite, r.prct_cause_externe,
       r.prct_cause_infra, r.prct_cause_gestion_trafic, r.prct_cause_materiel_roulant,
       r.prct_cause_gestion_gare, r.prct_cause_prise_en_charge_voyageurs, r.somme_prct_causes,
       r.cause_principale, r.mois_tres_perturbe, r.anomalie_donnees, r.exclure_modele, r.split,
       r.posthoc_greve, r.posthoc_meteo, r.posthoc_accident_personne,
       r.posthoc_infra_signalisation, r.posthoc_materiel, r.posthoc_securite, r.posthoc_travaux,
       r.posthoc_animal_obstacle, r.posthoc_incendie, r.posthoc_nb_incidents_cites, r.commentaire,
       (r.commentaire IS NOT NULL) AS posthoc_a_commentaire,
       m.nb_jours, m.nb_jours_weekend, m.nb_vendredis, m.nb_feries, m.nb_ponts,
       m.jours_vacances_zone_a, m.jours_vacances_zone_b, m.jours_vacances_zone_c,
       m.jours_vacances_au_moins_une_zone, m.part_vacances_zones, m.jours_confinement,
       m.mois_sin, m.mois_cos,
       w.meteo_depart_precip_mm, w.meteo_depart_jours_pluie_forte, w.meteo_depart_neige_cm,
       w.meteo_depart_jours_neige, w.meteo_depart_tmin_min, w.meteo_depart_jours_gel,
       w.meteo_depart_tmax_max, w.meteo_depart_jours_canicule, w.meteo_depart_rafale_max_kmh,
       w.meteo_depart_jours_rafale_70, w.meteo_arrivee_precip_mm,
       w.meteo_arrivee_jours_pluie_forte, w.meteo_arrivee_neige_cm, w.meteo_arrivee_jours_neige,
       w.meteo_arrivee_tmin_min, w.meteo_arrivee_jours_gel, w.meteo_arrivee_tmax_max,
       w.meteo_arrivee_jours_canicule, w.meteo_arrivee_rafale_max_kmh,
       w.meteo_arrivee_jours_rafale_70, w.meteo_liaison_precip_mm,
       w.meteo_liaison_jours_pluie_forte, w.meteo_liaison_neige_cm, w.meteo_liaison_jours_neige,
       w.meteo_liaison_tmin_min, w.meteo_liaison_jours_gel, w.meteo_liaison_tmax_max,
       w.meteo_liaison_jours_canicule, w.meteo_liaison_rafale_max_kmh,
       w.meteo_liaison_jours_rafale_70,
       h.taux_retard_arrivee_lag1, h.taux_retard_arrivee_lag12, h.taux_retard_arrivee_moy3_prec,
       h.taux_retard_arrivee_moy12_prec, h.taux_retard_arrivee_hist_prec, h.taux_retard_sup15_lag1,
       h.taux_retard_sup15_lag12, h.taux_retard_sup15_moy3_prec, h.taux_retard_sup15_moy12_prec,
       h.taux_retard_sup15_hist_prec, h.taux_annulation_lag1, h.taux_annulation_lag12,
       h.taux_annulation_moy3_prec, h.taux_annulation_moy12_prec, h.taux_annulation_hist_prec,
       h.retard_moyen_tous_trains_arrivee_lag1, h.retard_moyen_tous_trains_arrivee_lag12,
       h.retard_moyen_tous_trains_arrivee_moy3_prec, h.retard_moyen_tous_trains_arrivee_moy12_prec,
       h.retard_moyen_tous_trains_arrivee_hist_prec, h.reseau_taux_retard_mois_prec,
       h.axe_taux_retard_mois_prec, h.nb_mois_historique
FROM regularite_mensuelle r
JOIN liaison l  ON l.id = r.liaison_id
JOIN gare gd    ON gd.id = l.gare_depart_id
JOIN gare ga    ON ga.id = l.gare_arrivee_id
JOIN mois m     ON m.mois = r.mois
LEFT JOIN v_meteo_liaison w         ON w.liaison_id = r.liaison_id AND w.mois = r.mois
LEFT JOIN historique_liaison_mois h ON h.liaison_id = r.liaison_id AND h.mois = r.mois;
