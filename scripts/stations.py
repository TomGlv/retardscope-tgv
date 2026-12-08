"""Correspondance gares AQST (dataset régularité TGV) -> gare SNCF (coordonnées + UIC).

Les gares françaises sont résolues via data/raw/gares.csv (open data SNCF "gares-de-voyageurs").
Les gares étrangères / agrégées ont des coordonnées saisies à la main.
"""

# nom AQST -> nom exact dans gares.csv
SNCF_NAME = {
    "AIX EN PROVENCE TGV": "Aix-en-Provence TGV",
    "ANGERS SAINT LAUD": "Angers Saint-Laud",
    "ANGOULEME": "Angoulême",
    "ANNECY": "Annecy",
    "ARRAS": "Arras",
    "AVIGNON TGV": "Avignon TGV",
    "BELLEGARDE (AIN)": "Bellegarde-sur-Valserine",
    "BESANCON FRANCHE COMTE TGV": "Besançon Franche-Comté TGV",
    "BORDEAUX ST JEAN": "Bordeaux Saint-Jean",
    "BREST": "Brest",
    "CHAMBERY CHALLES LES EAUX": "Chambéry - Challes-les-Eaux",
    "DIJON VILLE": "Dijon",
    "DOUAI": "Douai",
    "DUNKERQUE": "Dunkerque",
    "GRENOBLE": "Grenoble",
    "LA ROCHELLE VILLE": "La Rochelle",
    "LAVAL": "Laval",
    "LE CREUSOT MONTCEAU MONTCHANIN": "Le Creusot - Montceau-les-Mines - Montchanin TGV",
    "LE MANS": "Le Mans",
    "LILLE": "Lille Europe",            # agrégat Lille Flandres + Europe
    "LYON PART DIEU": "Lyon Part Dieu",
    "MACON LOCHE": "Mâcon Loché TGV",
    "MARNE LA VALLEE": "Marne-la-Vallée Chessy",
    "MARSEILLE ST CHARLES": "Marseille Saint-Charles",
    "METZ": "Metz",
    "MONTPELLIER": "Montpellier Saint-Roch",  # agrégat St-Roch + Sud de France
    "MULHOUSE VILLE": "Mulhouse",
    "NANCY": "Nancy",
    "NANTES": "Nantes",
    "NICE VILLE": "Nice",
    "NIMES": "Nîmes",
    "PARIS EST": "Paris Est",
    "PARIS LYON": "Paris Gare de Lyon",
    "PARIS MONTPARNASSE": "Paris Montparnasse",
    "PARIS NORD": "Paris Gare du Nord",
    "PARIS VAUGIRARD": "Paris Montparnasse",  # Vaugirard = annexe de Montparnasse
    "PERPIGNAN": "Perpignan",
    "POITIERS": "Poitiers",
    "QUIMPER": "Quimper",
    "REIMS": "Reims",
    "RENNES": "Rennes",
    "SAINT ETIENNE CHATEAUCREUX": "Saint-Étienne Châteaucreux",
    "ST MALO": "Saint-Malo",
    "ST PIERRE DES CORPS": "Saint-Pierre-des-Corps",
    "STRASBOURG": "Strasbourg",
    "TOULON": "Toulon",
    "TOULOUSE MATABIAU": "Toulouse Matabiau",
    "TOURCOING": "Tourcoing",
    "TOURS": "Tours",
    "VALENCE ALIXAN TGV": "Valence TGV Rhône-Alpes Sud",
    "VANNES": "Vannes",
}

# gares hors France / agrégats pays : (lat, lon, pays)
MANUAL = {
    "BARCELONA": (41.3790, 2.1404, "ES"),
    "MADRID": (40.4066, -3.6892, "ES"),
    "FRANCFORT": (50.1071, 8.6638, "DE"),
    "STUTTGART": (48.7840, 9.1817, "DE"),
    "GENEVE": (46.2102, 6.1424, "CH"),
    "LAUSANNE": (46.5168, 6.6291, "CH"),
    "ZURICH": (47.3779, 8.5403, "CH"),
    "ITALIE": (45.0725, 7.6650, "IT"),  # agrégat Italie -> proxy Turin Porta Susa
}

# axe LGV déduit de la gare parisienne
PARIS_AXE = {
    "PARIS LYON": "Sud-Est",
    "PARIS MONTPARNASSE": "Atlantique",
    "PARIS VAUGIRARD": "Atlantique",
    "PARIS NORD": "Nord",
    "PARIS EST": "Est",
}
