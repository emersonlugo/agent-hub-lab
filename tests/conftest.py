from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parent.parent
CATALOG = RAIZ / "catalog"
SPEC_CURADA = CATALOG / "catalogo" / "openapi.curated.yaml"


@pytest.fixture
def spec_curada() -> dict:
    return copy.deepcopy(yaml.safe_load(SPEC_CURADA.read_text(encoding="utf-8")))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
