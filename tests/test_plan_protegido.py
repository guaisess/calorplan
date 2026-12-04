# Versión: 2026.12.3
"""Protección del plan: una configuración sin habitaciones declaradas no puede sustituirlo."""
from __future__ import annotations

import pytest

from calorplan_core.models import ConfigError, Plan


@pytest.mark.parametrize("datos", [{}, {"room": []}, {"version": 1, "global": {}}, {"rooms": None}, {"rooms": {}}],
                         ids=["vacio", "errata", "solo_global", "rooms_null", "rooms_objeto"])
def test_sin_lista_de_habitaciones_se_rechaza(datos):
    with pytest.raises(ConfigError, match="rooms"):
        Plan.from_dict(datos)


def test_lista_vacia_explicita_y_primer_arranque_siguen_valiendo():
    assert Plan.from_dict({"rooms": []}).rooms == []
    assert Plan.from_dict(None).rooms == []
