import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "api"))

from routers.utils_parsing import build_importi_fornitori, pdf_rules2

# Layout of a Tigullio contract (pypdf text): a price closes a group of blocks,
# sometimes glued to the page marker.
CONTRATTO = """ARTICOLI
QUANTITÀ ARTICOLO PREZZO
2 Infisso
● Fornitore ( FINSTRAL )
●Materiale Infissi ( PVC )
Page 1/31 Infisso
● Fornitore ( FINSTRAL )
€ 1.000,50
3 Avvolgibile
● Fornitore ( EVER )
€ 0,00
1 Servizi accessori
● Fornitore ( ALTRO )
Page 2/3€ 99,50
SPECIFICHE
IMPONIBILE
€ 1.100,00
"""


def test_prezzi_per_gruppo():
    blocchi = pdf_rules2(CONTRATTO)["fornitori"]
    assert [(b["Fornitore"], b["Quantita"], b["importo"]) for b in blocchi] == [
        ("FINSTRAL", 2, 1000.5),
        ("FINSTRAL", 1, 0.0),
        ("EVER", 3, 0.0),
        ("ALTRO", 1, 99.5),
    ]


def test_check_imponibile():
    blocchi = pdf_rules2(CONTRATTO)["fornitori"]
    for b, fid in zip(blocchi, [1, 1, 2, 3]):
        b["fornitore_id"] = fid

    ok = build_importi_fornitori(blocchi, "1100.00")
    assert ok["ok"] and ok["importi"] == {1: 1000.5, 2: 0.0, 3: 99.5}

    ko = build_importi_fornitori(blocchi, "1200.00")
    assert not ko["ok"] and ko["importi"] is None
