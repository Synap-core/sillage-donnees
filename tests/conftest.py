from __future__ import annotations

import datetime as dt

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sillage.config import connect

D = dt.date


def _row(id, buyer, tit, montant, *, nature="Marché", techniques=None, notified=D(2025, 3, 1),
         published=D(2026, 1, 1), mod=0, anomalie=None, source="pes_marche_2024", offers=3, tit_type="SIRET",
         dept="75", ac=None, grouping=None, procedure="Appel d'offres ouvert", cpv="72000000"):
    return {
        "uid": f"{buyer}{id}", "id": id, "nature": nature, "acheteur_id": buyer, "acheteur_nom": f"Acheteur {buyer[-1]}",
        "titulaire_id": tit, "titulaire_typeIdentifiant": tit_type, "titulaire_nom": f"Titulaire {tit}",
        "objet": f"Objet {id}", "montant": montant, "codeCPV": cpv, "procedure": procedure,
        "techniques": techniques, "offresRecues": offers, "dateNotification": notified,
        "datePublicationDonnees": published, "modification_id": mod, "donneesActuelles": True,
        "montant_anomalie": anomalie, "sourceDataset": source, "titulaire_activite_code": "62.01Z",
        "titulaire_activite_libelle": "Programmation informatique",
        "acheteur_departement_code": dept, "idAccordCadre": ac, "typeGroupementOperateurs": grouping,
    }


B1, B2, B3 = "11111111100011", "22222222200022", "33333333300033"
T1, T2, T3 = "10000000100011", "20000000200022", "30000000300033"

DECP_ROWS = [
    _row("C1", B1, T1, 50_000.0, published=D(2026, 2, 1)),
    _row("C1", B1, T1, 50_000.0, published=D(2026, 1, 1), source="decp_colmo"),  # same contract, other source
    _row("C2", B1, T1, 100_000.0, mod=0, published=D(2026, 4, 1), source="decp_colmo"),  # re-published later
    _row("C2", B1, T1, 120_000.0, mod=1, published=D(2026, 3, 1)),                # latest modification wins
    _row("C3", B1, T2, 99_999_999_999_999.0),                                       # Sept 2026 placeholder
    _row("C4", B2, T2, 1_500_000_000.0),                                            # >= 1 bn
    _row("C5", B2, T1, 2_000_000.0, nature="Accord-cadre"),                         # ceiling
    _row("C6", B2, T1, 300_000.0, techniques="Accord-cadre"),                       # ceiling (2024 schema)
    _row("C7", B2, T3, 999_999.0),                                                  # all-9 placeholder
    _row("C8", B2, T3, -10.0),                                                      # negative
    _row("C9", B3, T1, 200_000.0, offers=1),                                        # shared by two titulaires
    _row("C9", B3, T2, 200_000.0, offers=1),
    _row("C10", B3, T1, 40_000.0, notified=D(1, 1, 1)),                             # impossible date
    _row("C11", B3, T1, 70_000.0, notified=D(2023, 5, 1)),                          # before the window
    _row("C12", B3, "FR12345678901", 10_000.0, tit_type="TVA"),                     # no SIREN
    _row("C13", B3, T3, 30_000_000.0, anomalie="aberrant"),                         # consolidation says aberrant
    _row("C14", B3, T3, 20_000.0, nature="Marché subséquent"),                      # real order under an AC
]


@pytest.fixture
def decp_parquet(tmp_path):
    path = tmp_path / "decp.parquet"
    pq.write_table(pa.Table.from_pylist(DECP_ROWS), path)
    return path


@pytest.fixture
def decp_con(decp_parquet):
    from sillage import warehouse as w

    con = connect()
    stats = w.load_decp(con, decp_parquet, "2026-10-30")
    return con, stats
DECP_ROWS.append(_row("C15", B2, T1, None, nature="Accord-cadre"))  # accord-cadre without amount: still a ceiling
DECP_ROWS.append(_row("C16", B2, T1, 5_000_000_000.0))  # multi-winner and >= 1 bn: aberrant wins
DECP_ROWS.append(_row("C16", B2, T3, 5_000_000_000.0))


@pytest.fixture(autouse=True)
def _no_model_unless_asked(request, monkeypatch):
    """Tests do not download or run the sentence model: grouping then uses the words alone (embed=None), unless a test
    is marked `model` (it needs the pinned model files, see `sillage medias-modele`)."""
    if request.node.get_closest_marker("model"):
        return
    from sillage.medias import sujets

    monkeypatch.setattr(sujets, "default_embed", lambda: None)
