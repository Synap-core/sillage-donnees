"""SourceRef builders and French reference labels (CPV divisions, legal forms, headcount bands)."""

from __future__ import annotations

from . import models
from .manifest import load_sources
from .snapshot import Manifest

DECP_URL = "https://www.data.gouv.fr/datasets/608c055b35eb4e6ee20eb325/"

PUBLISHER_SHORT = {
    "decp": "data.gouv.fr",
    "de-minimis": "data.economie.gouv.fr",
    "ademe": "ADEME",
    "jaune-assos": "data.economie.gouv.fr",
    "agora": "HATVP",
    "an-amendements": "Assemblée nationale",
    "an-scrutins": "Assemblée nationale",
    "plf-destination": "data.economie.gouv.fr",
    "budget-vert": "data.economie.gouv.fr",
    "smb": "data.economie.gouv.fr",
    "recherche-entreprises": "Annuaire des entreprises",
    "eu-tam": "Commission européenne",
    "eu-fts": "Commission européenne",
}


def source_ref(source: str, manifest: Manifest | None, label: str | None = None,
               url: str | None = None, date: str | None = None) -> models.SourceRef:
    s = load_sources()[source]
    return models.SourceRef(
        source=source,
        label=label or s.name,
        publisher=PUBLISHER_SHORT[source],
        date=date or (manifest.lastUpdated if manifest and manifest.lastUpdated else manifest.fetchedAt[:10]),
        licence=s.licence,
        url=url or s.url,
    )


CPV_DIVISIONS = {
    "03": "Produits agricoles, de l'élevage, de la pêche et de la sylviculture",
    "09": "Produits pétroliers, combustibles, électricité et autres sources d'énergie",
    "14": "Produits de l'exploitation des mines et des carrières",
    "15": "Produits alimentaires et boissons",
    "16": "Machines agricoles",
    "18": "Vêtements, articles chaussants et accessoires",
    "19": "Cuir, textiles, plastique et caoutchouc",
    "22": "Imprimés et produits connexes",
    "24": "Produits chimiques",
    "30": "Machines de bureau et matériel informatique",
    "31": "Machines et matériel électriques",
    "32": "Équipements de radio, télévision et télécommunications",
    "33": "Matériel médical, pharmaceutique et d'hygiène",
    "34": "Équipements de transport",
    "35": "Équipements de sécurité, de lutte contre l'incendie, de police et de défense",
    "37": "Instruments de musique, articles de sport, jeux et jouets",
    "38": "Équipements de laboratoire, d'optique et de précision",
    "39": "Meubles, aménagements, électroménager et produits de nettoyage",
    "41": "Eau collectée et purifiée",
    "42": "Machines industrielles",
    "43": "Machines pour l'exploitation minière et le génie civil",
    "44": "Structures et matériaux de construction",
    "45": "Travaux de construction",
    "48": "Logiciels et systèmes d'information",
    "50": "Services de réparation et d'entretien",
    "51": "Services d'installation",
    "55": "Services d'hôtellerie et de restauration",
    "60": "Services de transport",
    "63": "Services d'appui aux transports et agences de voyage",
    "64": "Services des postes et télécommunications",
    "65": "Services publics (eau, gaz, électricité)",
    "66": "Services financiers et d'assurance",
    "70": "Services immobiliers",
    "71": "Services d'architecture, d'ingénierie et d'inspection",
    "72": "Services informatiques",
    "73": "Services de recherche et développement",
    "75": "Services de l'administration publique et de la défense",
    "76": "Services liés à l'industrie pétrolière et gazière",
    "77": "Services agricoles, sylvicoles et horticoles",
    "79": "Services aux entreprises (juridique, conseil, communication, recrutement…)",
    "80": "Services d'enseignement et de formation",
    "85": "Services de santé et services sociaux",
    "90": "Services d'assainissement, de nettoyage et environnementaux",
    "92": "Services récréatifs, culturels et sportifs",
    "98": "Autres services collectifs et personnels",
}

# INSEE catégories juridiques, niveau II (two first digits)
LEGAL_FORMS = {
    "21": "Indivision", "22": "Société créée de fait", "23": "Société en participation",
    "27": "Paroisse hors zone concordataire", "29": "Groupement de droit privé non doté de la personnalité morale",
    "31": "Personne morale de droit étranger, immatriculée au RCS",
    "32": "Personne morale de droit étranger, non immatriculée au RCS",
    "41": "Établissement public ou régie à caractère industriel ou commercial",
    "51": "Société coopérative commerciale particulière", "52": "Société en nom collectif",
    "53": "Société en commandite", "54": "Société à responsabilité limitée (SARL)",
    "55": "Société anonyme à conseil d'administration", "56": "Société anonyme à directoire",
    "57": "Société par actions simplifiée (SAS)", "58": "Société européenne",
    "61": "Caisse d'épargne et de prévoyance", "62": "Groupement d'intérêt économique (GIE)",
    "63": "Société coopérative agricole", "64": "Société non commerciale d'assurances",
    "65": "Société civile", "69": "Autre personne morale de droit privé inscrite au RCS",
    "71": "Administration de l'État", "72": "Collectivité territoriale",
    "73": "Établissement public administratif", "74": "Autre personne morale de droit public administratif",
    "81": "Organisme gérant un régime de protection sociale", "82": "Organisme mutualiste",
    "83": "Comité social économique", "84": "Organisme professionnel", "85": "Organisme de retraite à adhésion non obligatoire",
    "91": "Syndicat de propriétaires", "92": "Association loi 1901 ou assimilé", "93": "Fondation",
    "99": "Autre personne morale de droit privé",
}

EMPLOYEES = {
    "NN": "Non employeuse", "00": "0 salarié", "01": "1 ou 2 salariés", "02": "3 à 5 salariés",
    "03": "6 à 9 salariés", "11": "10 à 19 salariés", "12": "20 à 49 salariés", "21": "50 à 99 salariés",
    "22": "100 à 199 salariés", "31": "200 à 249 salariés", "32": "250 à 499 salariés",
    "41": "500 à 999 salariés", "42": "1 000 à 1 999 salariés", "51": "2 000 à 4 999 salariés",
    "52": "5 000 à 9 999 salariés", "53": "10 000 salariés et plus",
}

# INSEE départements (code officiel géographique 2024): the 101 départements, then the overseas collectivities DECP
# geocodes buyers to (975, 977, 978, 986, 987, 988). Charts name a buyer's département with it.
DEPARTEMENTS = {
    "01": "Ain", "02": "Aisne", "03": "Allier", "04": "Alpes-de-Haute-Provence", "05": "Hautes-Alpes",
    "06": "Alpes-Maritimes", "07": "Ardèche", "08": "Ardennes", "09": "Ariège", "10": "Aube", "11": "Aude",
    "12": "Aveyron", "13": "Bouches-du-Rhône", "14": "Calvados", "15": "Cantal", "16": "Charente",
    "17": "Charente-Maritime", "18": "Cher", "19": "Corrèze", "2A": "Corse-du-Sud", "2B": "Haute-Corse",
    "21": "Côte-d'Or", "22": "Côtes-d'Armor", "23": "Creuse", "24": "Dordogne", "25": "Doubs", "26": "Drôme",
    "27": "Eure", "28": "Eure-et-Loir", "29": "Finistère", "30": "Gard", "31": "Haute-Garonne", "32": "Gers",
    "33": "Gironde", "34": "Hérault", "35": "Ille-et-Vilaine", "36": "Indre", "37": "Indre-et-Loire", "38": "Isère",
    "39": "Jura", "40": "Landes", "41": "Loir-et-Cher", "42": "Loire", "43": "Haute-Loire", "44": "Loire-Atlantique",
    "45": "Loiret", "46": "Lot", "47": "Lot-et-Garonne", "48": "Lozère", "49": "Maine-et-Loire", "50": "Manche",
    "51": "Marne", "52": "Haute-Marne", "53": "Mayenne", "54": "Meurthe-et-Moselle", "55": "Meuse", "56": "Morbihan",
    "57": "Moselle", "58": "Nièvre", "59": "Nord", "60": "Oise", "61": "Orne", "62": "Pas-de-Calais",
    "63": "Puy-de-Dôme", "64": "Pyrénées-Atlantiques", "65": "Hautes-Pyrénées", "66": "Pyrénées-Orientales",
    "67": "Bas-Rhin", "68": "Haut-Rhin", "69": "Rhône", "70": "Haute-Saône", "71": "Saône-et-Loire", "72": "Sarthe",
    "73": "Savoie", "74": "Haute-Savoie", "75": "Paris", "76": "Seine-Maritime", "77": "Seine-et-Marne",
    "78": "Yvelines", "79": "Deux-Sèvres", "80": "Somme", "81": "Tarn", "82": "Tarn-et-Garonne", "83": "Var",
    "84": "Vaucluse", "85": "Vendée", "86": "Vienne", "87": "Haute-Vienne", "88": "Vosges", "89": "Yonne",
    "90": "Territoire de Belfort", "91": "Essonne", "92": "Hauts-de-Seine", "93": "Seine-Saint-Denis",
    "94": "Val-de-Marne", "95": "Val-d'Oise",
    "971": "Guadeloupe", "972": "Martinique", "973": "Guyane", "974": "La Réunion", "976": "Mayotte",
    "975": "Saint-Pierre-et-Miquelon", "977": "Saint-Barthélemy", "978": "Saint-Martin",
    "986": "Wallis-et-Futuna", "987": "Polynésie française", "988": "Nouvelle-Calédonie",
}
