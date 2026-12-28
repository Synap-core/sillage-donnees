"""Quality rules, as DuckDB macros (the single source of truth for flags).

aberrant  : impossible value — >= 1e9 €, <= 0 €, all-9 placeholder (99 999 € and up),
            or classified 'aberrant' by the DECP consolidation (montant_anomalie, see sources.yaml)
ceiling   : framework agreement (accord-cadre, declared by its nature, its technique or its title), 
            the amount is a maximum or an estimate, not money awarded; also every row of
            a contract with several titulaires, and every row of an agreement published as several contracts that
            carry one amount (set in warehouse.load_decp)
declared  : everything else, as published (a NULL amount stays declared, value unknown)

Totals always sum `quality = 'declared'` only; ceiling and aberrant sums are kept aside.
Order matters: an accord-cadre at 99 999 999 999 € is aberrant, not ceiling.
"""

from __future__ import annotations

import duckdb

ABERRANT_MIN = 1e9
DATE_MIN = "1990-01-01"  # no DECP contract can predate the open-data obligation by decades

# reason codes, French labels for /methode
REASONS = {
    "superieur-1-md": "montant supérieur ou égal à 1 milliard d'euros",
    "negatif-ou-nul": "montant négatif ou nul",
    "motif-9": "montant composé uniquement de 9 (valeur de remplissage, 99 999 € et plus)",
    "anomalie-consolidation": "classé « aberrant » par la consolidation DECP (montant sans commune mesure avec les marchés comparables ou la population de l'acheteur)",
    "accord-cadre": "accord-cadre : le montant publié est un plafond",
    "plusieurs-titulaires": "marché à plusieurs titulaires : le montant publié est un maximum partagé entre eux, pas une somme reçue par chacun",
    "montant-partage": "même montant publié sous plusieurs marchés de même objet et de même acheteur, la même année, pour au moins quatre titulaires : c'est le maximum de l'accord, repris pour chaque titulaire ou chaque lot, pas une somme reçue par chacun",
    "montant-d-un-accord-cadre": "même montant, même objet et même acheteur qu'un accord-cadre déjà publié : c'est le maximum de l'accord, repris pour un autre titulaire, pas une somme reçue",
    "montant-absent": "montant non renseigné",
    "fourchette": "montant publié par fourchette (avantage fiscal) : affiché, jamais additionné",
}

# A title that announces an accord-cadre, unless it is an order or an application of one (marché subséquent, marché
# rattaché, passé en application de...). Measured on the DECP window: 3 609 rows start with it, 2 366 mention it later.
AC_OBJET = r"accords?[ -]cadres?"
AC_OBJET_ORDER = (r"subs[ée]quent|rattach|fond[ée]s? sur|en application|dans le cadre d|en ex[ée]cution|issu|"
                  r"sur la base d|au titre d|sp[ée]cifique|\bms\b|reconduction|avenant|s.inscri")

# Contracts kept in the totals but shown with a flag (see DOUBTS).
DOUBT_AMOUNT_MIN = 1e8   # a display threshold: nothing is excluded or hidden because of it

DOUBTS = {
    "atypique-consolidation": "montant jugé atypique par la consolidation DECP (sans commune mesure avec les marchés "
                             "comparables), à vérifier",
    "meme-montant-plusieurs-titulaires": "même montant publié pour plusieurs titulaires sous plusieurs marchés de même objet : "
                                    "marché conjoint, lots égaux ou maximum partagé, non tranché, à vérifier",
    "meme-montant-sans-titulaire": "même montant publié sous plusieurs identifiants sans titulaire, le même jour : "
                                   "copies possibles du même marché, non tranché, à vérifier",
    "concession": "concession ou délégation de service public : montant estimé sur toute la durée du contrat "
                  "(chiffre d'affaires du délégataire), pas un paiement de l'acheteur",
    "montant-eleve": "montant élevé, à vérifier",
}

MACROS = f"""
CREATE OR REPLACE MACRO amount_reason(montant) AS CASE
    WHEN montant IS NULL THEN 'montant-absent'
    WHEN montant >= {ABERRANT_MIN} THEN 'superieur-1-md'
    WHEN montant <= 0 THEN 'negatif-ou-nul'
    WHEN regexp_full_match(printf('%.2f', montant), '9{{5,}}\\.(00|99)') THEN 'motif-9'
    ELSE NULL END;

CREATE OR REPLACE MACRO decp_reason(montant, nature, techniques, anomalie, objet := NULL) AS
    coalesce(
        CASE WHEN montant IS NOT NULL THEN amount_reason(montant) END,
        CASE WHEN anomalie = 'aberrant' THEN 'anomalie-consolidation' END,
        -- a marché subséquent is a real order placed under an accord-cadre: declared
        CASE WHEN regexp_matches(lower(coalesce(nature, '')), 'subs[ée]quent') THEN NULL
             WHEN regexp_matches(lower(coalesce(nature, '') || ' ' || coalesce(techniques, '')),
                                 'accord[- ]?cadre') THEN 'accord-cadre'
             -- not declared as such by nature or technique, but its title says it is one
             WHEN regexp_matches(lower(coalesce(objet, '')), '{AC_OBJET}')
                  AND NOT regexp_matches(lower(coalesce(objet, '')), '{AC_OBJET_ORDER}') THEN 'accord-cadre'
             END,
        amount_reason(montant)  -- 'montant-absent' last: an accord-cadre without amount is still a ceiling
    );

CREATE OR REPLACE MACRO reason_quality(reason) AS CASE
    WHEN reason IS NULL OR reason = 'montant-absent' THEN 'declared'
    WHEN reason IN ('accord-cadre', 'plusieurs-titulaires', 'montant-partage', 'montant-d-un-accord-cadre')
        THEN 'ceiling'
    ELSE 'aberrant' END;

CREATE OR REPLACE MACRO date_ok(d, as_of) AS d IS NOT NULL AND d >= DATE '{DATE_MIN}' AND d <= as_of;

CREATE OR REPLACE MACRO to_siren(ident) AS CASE
    WHEN regexp_full_match(regexp_replace(coalesce(ident, ''), '\\s', '', 'g'), '\\d{{14}}')
        THEN left(regexp_replace(ident, '\\s', '', 'g'), 9)
    WHEN regexp_full_match(regexp_replace(coalesce(ident, ''), '\\s', '', 'g'), '\\d{{9}}')
        THEN regexp_replace(ident, '\\s', '', 'g')
    ELSE NULL END;

-- Luhn checksum of a 9-digit SIREN (digits at odd positions from the left, 0-based, are doubled)
CREATE OR REPLACE MACRO siren_checksum(s) AS regexp_full_match(coalesce(s, ''), '\\d{{9}}') AND list_sum(list_transform(
    range(0, 9), lambda i: CASE WHEN i % 2 = 1
        THEN 2 * TRY_CAST(substr(s, i + 1, 1) AS INTEGER) - CASE WHEN 2 * TRY_CAST(substr(s, i + 1, 1) AS INTEGER) > 9 THEN 9 ELSE 0 END
        ELSE TRY_CAST(substr(s, i + 1, 1) AS INTEGER) END)) % 10 = 0;
"""


def install(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(MACROS)


# Contracts that never existed: the test accounts of the vendors of purchasing platforms, and the titles buyers give to their
# own tries. Strict on purpose: « Test de dépistage » or « Test d'intrusion » are real purchases.
TEST_BUYERS = ("440909562",   # Atexo: 582 rows in 2024-2026, « test », « TEST-EXPORT-CONTRAT-PLI-PAPIER », 487 M€ declared
               "434202180")   # Certeurope: « Test de marché DECP »
TEST_TITLE = (r"^tests?[ _-]*[0-9]*$|^test[ _-]*(export|pesm?|decp|entite|double budget|kmv|ms-ac|ne pas utiliser)\b"
              r"|^marche (de )?test\b|^test de marche decp|\bne pas utiliser\b")


def is_test_sql(siret: str, title: str) -> str:
    """SQL condition: this row is a try, not a contract."""
    buyers = ", ".join(f"'{b}'" for b in TEST_BUYERS)
    return f"(left({siret}, 9) IN ({buyers}) OR coalesce(regexp_matches(lower(strip_accents(trim({title}))), '{TEST_TITLE}'), false))"
