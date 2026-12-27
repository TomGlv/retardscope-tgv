-- Collecte train par train (source : Train Nomade, d'après le temps réel SNCF Voyageurs).
-- Schéma séparé de « retardscope » exprès : load_postgres.py supprime puis recrée
-- « retardscope », et la collecte ne doit pas disparaître avec lui.
CREATE SCHEMA IF NOT EXISTS collecte;

CREATE TABLE IF NOT EXISTS collecte.arret_train (
    date_service        DATE     NOT NULL,
    train               TEXT     NOT NULL,
    ordre               SMALLINT NOT NULL,      -- 1 = gare d'origine
    categorie           TEXT     NOT NULL,      -- highSpeedRail = TGV (inOui et Ouigo non distingués)
    origine_uic         TEXT,
    origine             TEXT,
    destination_uic     TEXT,
    destination         TEXT,
    gare_uic            TEXT,
    gare                TEXT,
    arrivee_prevue      TIMESTAMPTZ,            -- NULL à la gare d’origine
    depart_prevu        TIMESTAMPTZ,            -- NULL au terminus
    retard_arrivee_s    INTEGER,                -- dernier retard connu ; négatif = avance ; NULL = inconnu
    retard_depart_s     INTEGER,
    train_supprime      BOOLEAN,
    arret_supprime      BOOLEAN,
    suivi_temps_reel    BOOLEAN,
    passage_constate    BOOLEAN,                -- faux = simple prévision, à filtrer pour l'entraînement
    voie                TEXT
);
CREATE INDEX IF NOT EXISTS arret_train_date_idx ON collecte.arret_train (date_service, train);
CREATE INDEX IF NOT EXISTS arret_train_gare_idx ON collecte.arret_train (gare_uic, date_service);

CREATE TABLE IF NOT EXISTS collecte.jour_importe (
    date_service  DATE PRIMARY KEY,
    nb_lignes     INTEGER NOT NULL,
    importe_le    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Une ligne par train : retard au terminus, prête pour l'analyse et le ML.
CREATE OR REPLACE VIEW collecte.v_retard_terminus AS
SELECT DISTINCT ON (date_service, train, origine_uic, destination_uic)
       date_service, train, origine, destination, arrivee_prevue,
       round(retard_arrivee_s / 60.0, 1) AS retard_min,
       retard_arrivee_s >= 300  AS retard_sup5,
       retard_arrivee_s >= 900  AS retard_sup15,
       train_supprime, arret_supprime, passage_constate
FROM collecte.arret_train
ORDER BY date_service, train, origine_uic, destination_uic, ordre DESC;
