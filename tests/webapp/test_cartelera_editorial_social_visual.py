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


# ── B. Comunidad ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _users():
    return ({"sub": OPS_A, "email": OPS_A, "name": "Ops A"}, {"sub": CCHH_EMAIL, "email": CCHH_EMAIL, "name": "CCHH"})


def _conversation():
    a, b = _users()
    post = social.save_post(a, {"category": "reconocimientos", "title": "Conversación"})
    target = f"post:{post['id']}"
    root = social.add_comment(a, target, "Comentario raíz")
    reply = social.add_comment(b, target, "Respuesta de otra persona", parent_id=root["id"])
    return a, b, target, root, reply


def test_comments_and_replies_take_reactions_with_the_same_engine(editions):
    a, b, target, root, reply = _conversation()
    assert social.react(b, f"comment:{root['id']}", "celebrate") == "celebrate"
    assert social.react(a, f"comment:{reply['id']}", "like") == "like"
    assert social.react(b, f"comment:{root['id']}", "celebrate") is None                 # misma reacción: se retira (contrato de siempre)
    assert social.react(b, f"comment:{root['id']}", "thanks") == "thanks"
    with pytest.raises(social.SocialError):
        social.react(b, f"comment:{root['id']}", "risa")                                 # mismo catálogo cerrado
    snap = social.snapshot([target], b, False)[target]
    thread = snap["comments"][0]
    assert thread["rx"]["mine"] == "thanks" and thread["replies"][0]["rx"]["counts"]["like"] == 1
    assert snap["total"] == 0                                                            # las del comentario no suman a la publicación
    with pytest.raises(social.SocialNotFound):
        social.react(b, "comment:noexiste", "like")


def test_comment_reaction_bar_reuses_the_shared_picker(editions, monkeypatch):
    from webapp.routers import cartelera as router
    monkeypatch.setattr(router, "PORTAL_LAUNCHED", True)
    a, b, target, root, reply = _conversation()
    c = session_client(CCHH_EMAIL)
    assert c.post("/cartelera/social/reaccion", headers=ORIGIN, json={"target": f"comment:{root['id']}", "r": "support"}).json()["mine"] == "support"
    html = c.get(f"/cartelera/social/bloque?target={target}").text
    rx = html[html.index(f'data-rx-target="comment:{root["id"]}"'):]
    assert 'data-r="support" aria-pressed="true"' in rx and rx[:rx.index("</span>\n  </span>")].count('class="ct-rx-opt') == 6
    assert f'data-rx-target="comment:{reply["id"]}"' in html and 'data-sx-composer' in html


def test_deleting_a_commented_comment_keeps_the_replies_behind_a_placeholder(editions):
    a, b, target, root, reply = _conversation()
    social.react(b, f"comment:{root['id']}", "like")
    social.delete_comment(a, root["id"])
    kept = repo.get("comments", root["id"])
    assert kept["status"] == "deleted" and kept["body"] == "" and repo.get("comments", reply["id"])     # respuesta genuina conservada
    assert repo.get("reactions", f"comment-{root['id']}") is None
    thread = social.snapshot([target], b, False)[target]["comments"][0]
    assert thread["gone"] == "Comentario eliminado" and thread["html"] == "" and thread["rx"] is None and len(thread["replies"]) == 1
    html = session_client(CCHH_EMAIL).get(f"/cartelera/social/bloque?target={target}").text
    assert "Comentario eliminado" in html and "Comentario raíz" not in html and f'data-rx-target="comment:{root["id"]}"' not in html
    with pytest.raises(social.SocialError):
        social.add_comment(b, target, "otra", parent_id=root["id"])                      # sin nuevas interacciones sobre el marcador
    with pytest.raises(social.SocialNotFound):
        social.react(b, f"comment:{root['id']}", "like")
    social.delete_comment(b, reply["id"])                                                # última respuesta: el marcador también se va
    assert repo.get("comments", root["id"]) is None and social.snapshot([target], b, False)[target]["comments"] == []


def test_moderation_removal_never_exposes_the_text_and_keeps_the_conversation(editions):
    a, b, target, root, reply = _conversation()
    lone = social.add_comment(b, target, "Sin respuestas")
    mod = {"sub": "mod", "email": "mod", "name": "Mod"}
    import webapp.services.cartelera_social as s_mod
    orig = s_mod.is_moderator
    s_mod.is_moderator = lambda u: (u or {}).get("sub") == "mod" or orig(u)
    try:
        social.remove_comment(mod, root["id"], "fuera de tema")
        social.remove_comment(mod, lone["id"])
    finally:
        s_mod.is_moderator = orig
    snap = social.snapshot([target], b, True)[target]                                    # ni siquiera con moderación en el portal
    assert [t["gone"] for t in snap["comments"]] == ["Comentario retirado por la moderación"]
    assert snap["comments"][0]["html"] == "" and snap["comments"][0]["replies"][0]["id"] == reply["id"] and snap["ncomments"] == 1


def test_deleting_a_comment_without_replies_still_removes_it(editions):
    a, b = _users()
    post = social.save_post(a, {"category": "reconocimientos", "title": "Simple"})
    c = social.add_comment(a, f"post:{post['id']}", "Solo")
    social.delete_comment(a, c["id"])
    assert repo.get("comments", c["id"]) is None


# ── C. accesos visuales ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_visual_links_are_global_validated_and_do_not_touch_quick_links(editions):
    cur, _, _ = editions
    svc.save_links(None, [{"title": "Política", "group": "Políticas", "url": "https://www.danwor.com/"}], "t")
    img = _image(1250, 1250)
    with pytest.raises(svc.CarteleraValidationError):
        svc.save_visual_links(svc.site_revision(), [{"image": img, "url": "http://inseguro", "alt": "x"}], "t")
    with pytest.raises(svc.CarteleraValidationError):
        svc.save_visual_links(svc.site_revision(), [{"image": img, "url": "https://ok", "alt": ""}], "t")
    with pytest.raises(svc.CarteleraValidationError):
        svc.save_visual_links(svc.site_revision(), [{"image": "noexiste", "url": "https://ok", "alt": "x"}], "t")
    svc.save_visual_links(svc.site_revision(), [{"image": img, "url": "https://horas.example/login", "alt": "Carga de horas"}], "t")
    assert svc.site_links()[0]["title"] == "Política" and svc.site_visual_links()[0]["alt"] == "Carga de horas"
    svc.save_links(svc.site_revision(), [{"title": "Otra", "group": "", "url": "https://www.danwor.com/"}], "t")
    assert len(svc.site_visual_links()) == 1                                             # guardar accesos directos no los borra
    html = session_client(CCHH_EMAIL).get(f"/cartelera/novedades/{cur}").text
    assert (f'<a class="vlink" href="https://horas.example/login" target="_blank" rel="noopener"><img src="/cartelera/media/{img}/display" '
            'alt="Carga de horas" loading="lazy"></a>') in html


def test_visual_link_images_are_visible_to_any_portal_reader_once_launched(editions, monkeypatch):
    from webapp.routers import cartelera as router
    monkeypatch.setattr(router, "PORTAL_LAUNCHED", True)
    monkeypatch.setattr(media.bd_source, "ENABLED", False)                                  # el original queda en el Hub (sin SharePoint en el test)
    buf = io.BytesIO(); Image.new("RGB", (1520, 544), (30, 30, 30)).save(buf, format="PNG")
    img = media.ingest(buf.getvalue(), scope="novedades", actor="t", owner="cchh")["id"]   # MISMO destino que usa Gestión al subir un acceso visual
    ops = session_client(OPS_A)                                                              # colaborador sin Capital Humano
    assert ops.get(f"/cartelera/media/{img}/display").status_code == 404                     # sin referencia visible, no se sirve
    svc.save_visual_links(svc.site_revision(), [{"image": img, "url": "https://horas.example/", "alt": "Horas"}], "t")
    r = ops.get(f"/cartelera/media/{img}/display")
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    cur, _, _ = editions                                                                     # SIN accesos directos de texto: la sección igual se publica con los flyers
    assert not svc.site_links()
    page = ops.get(f"/cartelera/novedades/{cur}").text
    assert 'id="sec-beneficios"' in page and f"/cartelera/media/{img}/display" in page
    svc.save_visual_links(svc.site_revision(), [], "t")
    assert ops.get(f"/cartelera/media/{img}/display").status_code == 404                     # al quitarlo deja de servirse


def test_visual_links_are_managed_from_the_quick_links_tab_with_human_capital_only(editions):
    img = _image(1250, 1250)
    c = session_client(CCHH_EMAIL)
    r = c.post("/cchh/cartelera/accesos/visuales", headers=ORIGIN, follow_redirects=False,
               data={"revision": "", "image": [img, img], "url": ["https://a.example/", "https://b.example/"], "alt": ["A", "B"]})
    assert r.status_code in (302, 303) and [v["alt"] for v in svc.site_visual_links()] == ["A", "B"]
    page = c.get("/cchh/cartelera/accesos").text
    assert "Accesos visuales" in page and 'data-vl-move="0" data-dir="1"' in page and f"/cartelera/media/{img}/thumb" in page
    assert session_client(OPS_A).post("/cchh/cartelera/accesos/visuales", headers=ORIGIN, follow_redirects=False,
                                      data={"revision": str(svc.site_revision()), "image": [], "url": [], "alt": []}).status_code in (302, 303, 403)
    assert [v["alt"] for v in svc.site_visual_links()] == ["A", "B"]                      # sin Capital Humano no se modifica


# ── B.2 saludos de cumpleaños en Comunidad (proyección, una sola conversación) ──────────────────────────────────────────────────
@pytest.fixture
def ana_greeting(editions, monkeypatch):
    from webapp.services import cartelera_birthdays_source as bd_source
    monkeypatch.setattr(bd_source, "ENABLED", False)
    today = svc.date.today()
    b = svc.save_birthday(None, None, first_name="Ana", last_name="Ejemplo", day=today.day, month=today.month, authorized=True, actor="t")
    year = svc.next_birthday(b).year
    g = svc.save_greeting(b["id"], year, None, {"title": "¡Feliz cumpleaños, Ana!", "body": "Que lo disfrutes mucho."}, "t")
    g = svc.greeting_state(b["id"], year, g["revision"], "publish", "", "t")
    return b, year, g


def test_published_greetings_are_projected_in_the_community_wall_with_counts_filters_and_search(ana_greeting):
    b, year, g = ana_greeting
    a, _ = _users()
    social.save_post(a, {"category": "reconocimientos", "title": "Otra"})
    posts, counts = social.wall(a, False)
    proj = next(p for p in posts if p.get("kind") == "greeting")
    assert proj["target"] == f"greeting:{g['id']}" and proj["category"] == "celebraciones" and proj["official"] and proj["url"] == f"/cartelera/saludos/{g['id']}"
    assert counts["celebraciones"] == 1 and counts["all"] == 2
    assert [p["id"] for p in social.wall(a, False, cat="celebraciones")[0]] == [g["id"]]
    assert g["id"] in [p["id"] for p in social.wall(a, False, kind="oficial")[0]]
    assert g["id"] not in [p["id"] for p in social.wall(a, False, kind="colab")[0]]
    assert [p["id"] for p in social.wall(a, False, q="disfrutes")[0]] == [g["id"]]
    assert g["id"] not in [p["id"] for p in social.wall_posts()]                         # no es una publicación (moderación de posts intacta)
    svc.greeting_state(b["id"], year, repo.get("greetings", g["id"])["revision"], "withdraw", "", "t")
    assert all(p.get("kind") != "greeting" for p in social.wall(a, False)[0])           # retirado: deja de verse, como en su página


def test_the_greeting_card_shares_the_same_conversation_without_management_actions(ana_greeting, monkeypatch):
    from webapp.routers import cartelera as router
    monkeypatch.setattr(router, "PORTAL_LAUNCHED", True)
    b, year, g = ana_greeting
    target = f"greeting:{g['id']}"
    c = session_client(CCHH_EMAIL)
    sent = c.post("/cartelera/social/comentarios", headers=ORIGIN, json={"target": target, "body": "¡Feliz cumple, Ana!"}).json()
    assert c.post("/cartelera/social/reaccion", headers=ORIGIN, json={"target": f"comment:{sent['id']}", "r": "celebrate"}).json()["mine"] == "celebrate"
    wall = c.get("/cartelera/comunidad?cat=celebraciones").text
    card = wall[wall.index(f'id="saludo-{g["id"]}"'):]
    card = card[:card.index("</article>")]
    assert f'data-social="{target}"' in card and "¡Feliz cumple, Ana!" in card and f'data-rx-target="comment:{sent["id"]}"' in card
    assert f'href="/cartelera/saludos/{g["id"]}"' in card and "Capital Humano" in card and ">Oficial<" in card
    assert 'data-sx="editpost"' not in card and 'data-sx="delpost"' not in card and 'data-kind="post"' not in card
    page = c.get(f"/cartelera/saludos/{g['id']}").text
    assert "¡Feliz cumple, Ana!" in page and f'data-rx-target="comment:{sent["id"]}"' in page   # la MISMA conversación en su página
