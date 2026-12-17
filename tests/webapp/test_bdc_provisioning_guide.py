"""Guía de aprovisionamiento BDC: acceso en el Roadmap, en la Biblioteca y en el Asistente."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from core.content_metadata import split_front_matter
from webapp.services.assistant_routing import AssistantRoutingService
from webapp.services.content_service import list_appendices, list_modules, load_module

PACK = "datasphere_core"
URL = "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/cQoDEExbxj4DS6ebAR2C1f-tEgUDtmkxztN-UuurOKMH2lYVNg"
TITLE = "Guia de aprovisionamiento BDC"
ROOT = Path(__file__).resolve().parents[2] / "content_packs" / PACK
LIBRARY = ROOT / "content" / "apendices" / "A04_Biblioteca_de_Referencias.md"
STEMS = [m.stem for m in (*list_modules(PACK), *list_appendices(PACK))]


def _route(stem: str, question: str):
    return AssistantRoutingService().route(load_module(stem, PACK), question, PACK)


def _urls(route) -> list[str]:
    if route is None:
        return []
    items = route.result.items if route.result else ()
    return [a.url for a in (*route.actions, *route.references)] + [i.url for i in items]


def test_roadmap_phase_one_links_the_guide_safely():
    html = (ROOT / "assets" / "danwor-roadmap-implementacion.html").read_text(encoding="utf-8")
    phase_one = html.split("FASE 1 ")[1].split("FASE 2 ")[0]
    link = next(a for a in re.findall(r"<a\b.*?</a>", phase_one, re.S) if URL in a)
    assert 'class="phase-link"' in link and "Ver guía de aprovisionamiento" in link
    assert 'target="_blank"' in link and 'rel="noopener noreferrer"' in link
    assert html.count(URL) == 1
    assert "Ver guía Cloud Connector" in phase_one


def test_library_lists_the_guide_first():
    source = LIBRARY.read_text(encoding="utf-8")
    first = split_front_matter(source)[0]["intent_assets"][0]
    assert (first["description"], first["asset"]) == (TITLE, URL)
    how_to = source.split("Colección {dw-gold}How-To")[1]
    assert next(line for line in how_to.splitlines() if line.startswith("- ")) == f"- {TITLE} | [Link]({URL})"


@pytest.mark.parametrize("stem", STEMS)
@pytest.mark.parametrize("question", [
    "¿Cómo aprovisionar BDC?",
    "¿Cómo instalar SAP Business Data Cloud?",
    "¿Cómo aprovisiono SAP Business Data Cloud?",
    "pasos para desplegar BDC",
])
def test_provisioning_questions_lead_with_the_guide_from_any_module(stem, question):
    route = _route(stem, question)
    assert route is not None
    assert route.message.startswith("Encontré un recurso curado") and TITLE in route.message
    assert next(a for a in route.references if a.url == URL).external
    # El modelo no leyó la guía: "Explicame vos" lleva esa restricción.
    assert "NO leíste su contenido" in route.explain_prompt and URL in route.explain_prompt


@pytest.mark.parametrize("stem", ["01_Arquitectura_y_Conectividad", "A02_Modernizacion_BW_Greenfield", "A04_Biblioteca_de_Referencias"])
@pytest.mark.parametrize("question", [
    "¿Qué es BDC?", "qué es SAP Business Data Cloud", "como prepararse para BDC",
    "que es un data product en BDC", "como migrar SAC a BDC", "como instalar DP Agent", "instalar BW Bridge",
])
def test_other_questions_are_not_diverted_to_the_guide(stem, question):
    assert URL not in _urls(_route(stem, question))
