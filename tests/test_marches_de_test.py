"""Tries published as contracts are left out; real purchases that hold the word « test » stay."""

import duckdb
import pytest

from sillage import quality

REAL_BUYER = "24330031600011"


def dropped(siret, title):
    return duckdb.execute(f"SELECT {quality.is_test_sql('b', 't')} FROM (SELECT ? AS b, ? AS t)", [siret, title]).fetchall()[0][0]


@pytest.mark.parametrize("title", ["test", "TEST 12", "test123456", "TEST - 1", "Marché de test", "MARCHE TEST KMV5", "TEST PES-SERVICE DE TELEPHONIE",
                                   "Test de marché DECP 3", "TEST NE PAS UTILISER", "NE PAS UTILISER - Lot 1 Gros-oeuvre", "TEST DOUBLE BUDGET PAR CC"])
def test_tries_are_left_out(title):
    assert dropped(REAL_BUYER, title)


@pytest.mark.parametrize("title", ["Tests rapides (TROD)", "Test d’intrusion & Audit technique", "TEST CAPILLAIRE D’EVALUATION DE LA GLYCEMIE", "TESTS INFILTROMETRIQUES",
                                   "Test national de connaissance", "Essai et contrôle", "Restauration du test-match", "Tests d’étanchéité toitures", None])
def test_real_purchases_stay(title):
    assert not dropped(REAL_BUYER, title)


def test_the_vendor_accounts_are_left_out_whatever_the_title():
    assert dropped("44090956200033", "Restaurer le puit de la commune")
