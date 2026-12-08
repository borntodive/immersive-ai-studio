"""Speech text normalisation: digits and lone letters spoken in the narration language."""
from __future__ import annotations

import pytest

from immersive_studio.core.speech_text import italian_number, normalize_for_speech


@pytest.mark.parametrize("n,words", [
    (0, "zero"), (21, "ventuno"), (23, "ventitré"), (28, "ventotto"), (108, "centotto"), (180, "centottanta"),
    (1000, "mille"), (2023, "duemila ventitré"), (21000, "ventunomila"),
    (60268, "sessantamila duecentosessantotto"), (136775, "centotrentaseimila settecentosettantacinque"),
    (1_000_000, "un milione"), (2_500_000, "due milioni cinquecentomila"),
])
def test_italian_numbers(n, words):
    assert italian_number(n) == words


def test_normalize_italian_narration():
    assert normalize_for_speech("misura circa 60268 chilometri.", "it") == \
        "misura circa sessantamila duecentosessantotto chilometri."
    assert normalize_for_speech("separa l'anello A dall'anello B.", "it") == "separa l'anello a dall'anello bi."
    assert normalize_for_speech("fino a 136.775 km, -180 °C, 9,5 metri", "it") == \
        "fino a centotrentaseimila settecentosettantacinque chilometri, meno centottanta gradi, " \
        "nove virgola cinque metri"
    assert normalize_for_speech("Saturn is 60268 km wide", "en") == "Saturn is 60268 km wide"  # other langs untouched
