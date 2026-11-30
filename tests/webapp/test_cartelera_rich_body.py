"""Cartelera Virtual — cuerpo con formato básico (`body_rich`) de los contenidos generales: validación por lista blanca, `body` derivado en el
servidor (una sola fuente de verdad), render seguro, retrocompatibilidad con el texto plano histórico, borradores, copia y lienzo."""
from __future__ import annotations

import pytest

from tests.webapp.test_busqueda_solicitud_i1 import CCHH_EMAIL, OPS_A, env, remote  # noqa: F401
from tests.webapp.test_cartelera_access import editions  # noqa: F401
from tests.webapp.test_operations_busquedas_i2 import operations_users, session_client  # noqa: F401
from webapp.services import cartelera_repository as repo, cartelera_rich as rich, cartelera_service as svc

RICH = [
    {"t": "p", "align": "center", "runs": [{"x": "Hola ", "b": True}, {"x": "equipo", "i": True, "u": True}]},
    {"t": "ul", "items": [{"runs": [{"x": "Uno"}]}, {"align": "right", "runs": [{"x": "Dos", "b": True}]}]},
    {"t": "ol", "items": [{"runs": [{"x": "Primero"}]}, {"runs": [{"x": "Segundo"}]}]},
]


def _save(cur, items, rev=None):
    rev = rev or repo.get("editions", cur)["revision"]
    saved = svc.save_content(cur, rev, title="P", subtitle="", sections=[{"key": "comunicados", "items": items}], actor="t")
    return saved, next(s for s in saved["sections"] if s["key"] == "comunicados")["items"]


def test_clean_keeps_only_authorized_blocks_marks_and_alignments():
    raw = [
        {"t": "p", "align": "left", "style": "color:red", "runs": [{"x": "a", "b": True, "color": "red", "font": "Comic"}, {"x": "b", "b": True},
                                                                 {"x": "c", "i": "yes"}, "basura", {"x": ""}]},
        {"t": "h1", "runs": [{"x": "título"}]},
        {"t": "img", "src": "x"},
        {"t": "ul", "items": [{"runs": []}, {"align": "javascript:x", "runs": [{"x": "ítem"}]}]},
        {"t": "p", "runs": []},
    ]
    assert rich.clean(raw) == [{"t": "p", "runs": [{"x": "ab", "b": True}, {"x": "c"}]}, {"t": "ul", "items": [{"runs": [{"x": "ítem"}]}]}]
    assert rich.clean("<p>x</p>") is None and rich.clean(None) is None


def test_structure_limits_reject_on_save_and_clip_on_drafts():
    many = [{"t": "p", "runs": [{"x": "x"}]}] * (rich.MAX_BLOCKS + 1)
    with pytest.raises(rich.RichLimitError):
        rich.clean(many)
    assert len(rich.clean(many, strict=False)) == rich.MAX_BLOCKS
    frag = [{"t": "p", "runs": [{"x": str(i), "b": i % 2 == 0} for i in range(rich.MAX_RUNS_PER_LINE + 5)]}]
    with pytest.raises(rich.RichLimitError):
        rich.clean(frag)


def test_render_uses_fixed_tags_and_classes_and_always_escapes_text():
    html = str(rich.render([{"t": "p", "align": "center", "runs": [{"x": "<script>alert(1)</script>", "b": True}]},
                            {"t": "ul", "items": [{"runs": [{"x": "a\nb", "u": True}]}]},
                            {"t": "p", "align": "x\" onclick=\"y", "runs": [{"x": "z"}]}]))
    assert html == ('<p class="rt-center"><strong>&lt;script&gt;alert(1)&lt;/script&gt;</strong></p>'
                    '<ul><li><u>a\nb</u></li></ul><p>z</p>')


def test_plain_is_derived_from_the_rich_content_and_counts_only_text():
    assert rich.plain(RICH) == "Hola equipo\n• Uno\n• Dos\n1. Primero\n2. Segundo"
    assert rich.text_length(RICH) == len("Hola equipo\nUno\nDos\nPrimero\nSegundo")
    assert not rich.is_plain(RICH) and rich.is_plain([{"t": "p", "runs": [{"x": "a"}]}, {"t": "p", "runs": []}])


def test_saving_rich_body_derives_body_on_the_server_ignoring_the_client_copy(editions):
    cur, _, _ = editions
    _, items = _save(cur, [{"title": "A", "body": "lo que diga el cliente", "body_rich": RICH}])
    assert items[0]["body"] == rich.plain(RICH)
    assert items[0]["body_rich"] == rich.clean(RICH)


def test_unformatted_content_is_stored_as_plain_body_exactly_like_historical_articles(editions):
    cur, _, _ = editions
    blocks = [{"t": "p", "runs": [{"x": "Línea 1"}]}, {"t": "p", "runs": []}, {"t": "p", "runs": [{"x": "Línea 3"}]}]
    _, items = _save(cur, [{"title": "A", "body_rich": blocks}])
    assert items[0]["body"] == "Línea 1\n\nLínea 3" and "body_rich" not in items[0]
    _, items = _save(cur, [{"title": "B", "body": "Histórico\nsin formato"}])         # sin body_rich: como siempre
    assert items[0]["body"] == "Histórico\nsin formato" and "body_rich" not in items[0]


def test_text_limit_is_the_same_with_or_without_format(editions):
    cur, _, _ = editions
    ok = [{"t": "ul", "items": [{"runs": [{"x": "x" * 1000, "b": True}]} for _ in range(3)]}, {"t": "p", "runs": [{"x": "y" * 997}]}]
    assert rich.text_length(ok) == svc.MAX_TEXT
    _save(cur, [{"title": "A", "body_rich": ok}])                                  # 4000 de texto: válido aunque el plano lleve viñetas
    with pytest.raises(svc.CarteleraValidationError):
        _save(cur, [{"title": "A", "body_rich": ok + [{"t": "p", "runs": [{"x": "z"}]}]}])
    with pytest.raises(svc.CarteleraValidationError):
        _save(cur, [{"title": "A", "body_rich": [{"t": "p", "runs": [{"x": "x"}]}] * (rich.MAX_BLOCKS + 1)}])


def test_projects_keep_plain_text_even_if_a_rich_body_is_sent(editions):
    cur, _, _ = editions
    rev = repo.get("editions", cur)["revision"]
    saved = svc.save_content(cur, rev, title="P", subtitle="", actor="t", sections=[{"key": "proyectos", "items": [
        {"project_id": "1", "project_name": "Proy", "body": "Solución", "body_rich": RICH}]}])
    item = next(s for s in saved["sections"] if s["key"] == "proyectos")["items"][0]
    assert item["body"] == "Solución" and "body_rich" not in item


def test_portal_renders_rich_and_historical_bodies_and_featured_uses_plain_text(editions):
    cur, _, _ = editions
    _save(cur, [{"title": "", "body_rich": [{"t": "p", "runs": [{"x": "<b>Destacado</b> ", "b": True}, {"x": "fin"}]}]},
                {"title": "Viejo", "body": "Texto <i>plano</i>\nsegunda línea"}])
    client = session_client(CCHH_EMAIL)
    novedades = client.get(f"/cartelera/novedades/{cur}").text
    assert '<div class="item-rt"><p><strong>&lt;b&gt;Destacado&lt;/b&gt; </strong>fin</p></div>' in novedades
    assert "<p>Texto &lt;i&gt;plano&lt;/i&gt;\nsegunda línea</p>" in novedades       # histórico: idéntico a hoy
    inicio = client.get(f"/cartelera?edicion={cur}").text
    assert "&lt;b&gt;Destacado&lt;/b&gt; fin" in inicio                               # Destacado: texto plano derivado, sin etiquetas


def test_drafts_and_copies_carry_the_rich_body(editions):
    cur, _, _ = editions
    draft = svc.draft_edition(cur, title="P", subtitle="", sections=[{"key": "comunicados", "items": [
        {"title": "A", "body_rich": RICH + [{"t": "p", "runs": [{"x": "x"}]}] * (rich.MAX_BLOCKS + 5)},
        {"title": "B", "body": "plano de un borrador viejo"}]}])
    items = next(s for s in draft["sections"] if s["key"] == "comunicados")["items"]
    assert len(items[0]["body_rich"]) == rich.MAX_BLOCKS and items[0]["body"].startswith("Hola equipo")   # recortado, nunca rechazado
    assert items[1]["body"] == "plano de un borrador viejo" and "body_rich" not in items[1]
    _save(cur, [{"title": "A", "body_rich": RICH}])
    copy = svc.copy_edition(cur, "2031-04", actor="t")
    assert next(s for s in copy["sections"] if s["key"] == "comunicados")["items"][0]["body_rich"] == rich.clean(RICH)


def test_canvas_opens_rich_and_historical_bodies_as_formatted_editable_text(editions):
    cur, _, _ = editions
    _save(cur, [{"title": "A", "body_rich": RICH}, {"title": "B", "body": "uno\n\ntres"}])
    html = session_client(CCHH_EMAIL).get(f"/cchh/cartelera/ediciones/{cur}/lienzo").text
    assert 'contenteditable="true" spellcheck="true" data-ct-f="body" data-ct-rich data-multi' in html
    assert '<p class="rt-center"><strong>Hola </strong><em><u>equipo</u></em></p><ul><li>Uno</li>' in html
    assert "<p>uno</p><p><br></p><p>tres</p>" in html                                # histórico → párrafos, mismo texto plano
    assert 'data-ct-rtbar' in html and 'data-rt-cmd="bold"' in html and "cartelera_rich.js" in html
    portal = session_client(CCHH_EMAIL).get(f"/cartelera/novedades/{cur}").text
    assert "data-ct-rtbar" not in portal and "cartelera_rich.js" not in portal       # el portal de consumo no carga nada del editor


def test_format_icons_live_in_the_transversal_icon_source():
    from webapp.templating import templates  # noqa: PLC0415
    icons = templates.get_template("partials/dw_icons.html").module.DW_ICONS
    for name in ("bold", "italic", "underline", "align-left", "align-center", "align-right", "align-justify", "list-ul", "list-ol", "clear"):
        assert icons["fmt-" + name]
