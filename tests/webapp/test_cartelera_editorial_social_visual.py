"""Cartelera Virtual — mejoras de Capital Humano, por responsabilidad: editor editorial (tamaño de imágenes, distribución de proyectos,
«Nota principal»), Comunidad (reacciones sobre comentarios, eliminados coherentes) y accesos visuales globales."""
from __future__ import annotations

import io
import re

import pytest
from PIL import Image

from tests.webapp.test_busqueda_solicitud_i1 import CCHH_EMAIL, OPS_A, env, remote  # noqa: F401
from tests.webapp.test_cartelera_access import ORIGIN, editions  # noqa: F401
from tests.webapp.test_operations_busquedas_i2 import operations_users, session_client  # noqa: F401
from webapp.services import cartelera_media as media, cartelera_repository as repo, cartelera_service as svc, cartelera_social as social


def _image(w=1600, h=800) -> str:
    buf = io.BytesIO(); Image.new("RGB", (w, h), (30, 90, 160)).save(buf, format="PNG")
    return media.ingest(buf.getvalue(), scope="comunidad", actor="t", owner="t")["id"]


def _save(cur, key, items, **sec):
    rev = repo.get("editions", cur)["revision"]
    saved = svc.save_content(cur, rev, title="P", subtitle="", actor="t", sections=[{"key": key, "items": items, **sec}])
    return saved, next(s for s in saved["sections"] if s["key"] == key)


# ── A. editor editorial ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_image_scale_is_validated_and_only_stored_below_100(editions):
    cur, _, _ = editions
    img = _image()
    _, sec = _save(cur, "comunicados", [{"title": "A", "image": img, "image_scale": 60}, {"title": "B", "image": img, "image_scale": 100},
                                         {"title": "C", "image": img, "image_scale": 7}, {"title": "D", "image_scale": 50},
                                         {"title": "E", "image": img, "image_scale": 62}])
    assert [i.get("image_scale") for i in sec["items"]] == [60, None, None, None, 60]     # 7 inválido → 100; sin imagen no hay escala; de a 5
    assert svc.image_figure(sec["items"][0]) == {"scale": 60, "style": "--s:0.60;--ar:2.0000;--nw:1600"}
    assert svc.image_figure(sec["items"][1]) == {"scale": 100, "style": ""}            # histórica / 100 %: presentación de siempre
    assert media.display_dims(_image(4000, 1000)) == (1920, 480)                        # dimensiones de la representación que se muestra


def test_scaled_image_renders_the_same_on_canvas_preview_and_portal(editions):
    cur, _, _ = editions
    img = _image()
    _save(cur, "comunicados", [{"title": "Escalada", "image": img, "image_scale": 45}, {"title": "Normal", "image": img}])
    c = session_client(CCHH_EMAIL)
    fig = '<figure class="item-fig is-scaled" style="--s:0.45;--ar:2.0000;--nw:1600">'
    assert fig in c.get(f"/cartelera/novedades/{cur}").text
    assert fig in c.get(f"/cchh/cartelera/ediciones/{cur}/vista-previa?pagina=novedades").text
    canvas = c.get(f"/cchh/cartelera/ediciones/{cur}/lienzo?pagina=novedades").text
    assert '<figure class="item-fig ct-img is-scaled" data-ct-img style="--s:0.45;--ar:2.0000;--nw:1600">' in canvas
    assert 'data-image-scale="45"' in canvas and 'data-ct-scale aria-label="Tamaño de la imagen"' in canvas and 'value="45"' in canvas
    assert canvas.count('<figure class="item-fig ct-img" data-ct-img>') == 1             # la otra: presentación de siempre
    css = open("webapp/static/cartelera_portal.css", encoding="utf-8").read()
    assert ".item-fig.is-scaled{width:min(calc(var(--s) * 100%),calc(var(--s) * var(--nw) * 1px),calc(var(--s) * 520px * var(--ar)))" in css


@pytest.mark.parametrize("n,rows", [(1, [1]), (2, [2]), (3, [3]), (4, [2, 2]), (5, [3, 2]), (6, [3, 3]), (7, [3, 2, 2]), (8, [3, 3, 2]), (9, [3, 3, 3]), (10, [3, 3, 2, 2])])
def test_balanced_layout_makes_even_rows_of_up_to_three_that_fill_the_width(n, rows):
    spans = svc.balanced_spans(n)
    assert spans == [6 // k for k in rows for _ in range(k)]
    js = open("webapp/static/cartelera_canvas.js", encoding="utf-8").read()
    assert "function balancedSpans(n)" in js and "Math.ceil(n / 3)" in js               # mismo cálculo en vivo en el lienzo


def test_project_layout_persists_copies_drafts_and_renders(editions):
    cur, _, _ = editions
    projects = [{"project_id": str(i), "project_name": f"P{i}"} for i in range(1, 6)]
    saved, sec = _save(cur, "proyectos", projects, layout="balanced")
    assert sec["layout"] == "balanced"
    _, auto = _save(cur, "proyectos", projects, layout="raro")
    assert "layout" not in auto                                                          # automática = sin campo (ediciones históricas)
    _save(cur, "proyectos", projects, layout="balanced")
    html = session_client(CCHH_EMAIL).get(f"/cartelera/novedades/{cur}").text
    grid = html[html.index('<div class="proj-grid lay-balanced">'):]
    assert re.findall(r'class="item proj span-(\d)"', grid)[:5] == ["2", "2", "2", "3", "3"]   # 5 → 3 + 2
    canvas = session_client(CCHH_EMAIL).get(f"/cchh/cartelera/ediciones/{cur}/lienzo?pagina=novedades&modo=ordenar").text
    assert 'data-layout="balanced"' in canvas and '<option value="balanced" selected>Equilibrada</option>' in canvas
    assert next(s for s in svc.copy_edition(cur, "2031-05", actor="t")["sections"] if s["key"] == "proyectos")["layout"] == "balanced"
    draft = svc.draft_edition(cur, title="P", subtitle="", sections=[{"key": "proyectos", "layout": "2", "items": projects}])
    assert next(s for s in draft["sections"] if s["key"] == "proyectos")["layout"] == "2"


def test_comunicados_is_shown_as_nota_principal_keeping_its_key(editions):
    cur, _, _ = editions
    _save(cur, "comunicados", [{"title": "Aviso"}])
    html = session_client(CCHH_EMAIL).get(f"/cartelera/novedades/{cur}").text
    assert '<h2>Nota principal</h2>' in html and 'id="sec-comunicados"' in html and ">Comunicados<" not in html
    assert svc.SECTION_BY_KEY["comunicados"]["title"] == "Nota principal"
