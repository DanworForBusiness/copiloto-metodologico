"""Cartelera Virtual — portada del correo por edición: confirmación al publicar/programar, correo SOLO-imagen embebida con destinatarios
gobernados por `NOTIFICATIONS_HC_CARTELERA_RECIPIENTS` (sin Cc/Bcc ni otras fuentes) y sin duplicados ante refresco, reintento o programador.
Graph está SIMULADO: nunca hay envíos reales."""
from __future__ import annotations

import base64
import io
from datetime import timedelta

import pytest
from PIL import Image

import config
from tests.webapp.test_busqueda_solicitud_i1 import CCHH_EMAIL, OPS_A, env, remote  # noqa: F401
from tests.webapp.test_cartelera_access import ORIGIN
from tests.webapp.test_notifications import graph  # noqa: F401 — Graph y token simulados, envío en línea
from tests.webapp.test_operations_busquedas_i2 import operations_users, session_client  # noqa: F401
from webapp.services import cartelera_media as media, cartelera_repository as repo, cartelera_service as svc, notifications

TO = "cchh.uno@example.com; cchh.dos@example.com, owner@example.com"
SUBJECT = "Danwor | Novedades de Cartelera Virtual"


@pytest.fixture
def mail(graph, monkeypatch):  # noqa: F811
    monkeypatch.setattr(media.bd_source, "ENABLED", False)                    # el original queda en el Hub (sin SharePoint en el test)
    monkeypatch.setattr(config, "NOTIFICATIONS_HC_CARTELERA_RECIPIENTS", TO, raising=False)
    for other in ("NOTIFICATIONS_HC_RECIPIENTS", "NOTIFICATIONS_OPERATIONS_RECIPIENTS", "NOTIFICATIONS_ARQ_RECIPIENTS",
                  "NOTIFICATIONS_CARTELERA_RECIPIENTS"):                       # otras fuentes (incluida la histórica) con datos: no deben sumar a nadie
        monkeypatch.setattr(config, other, "todos@example.com", raising=False)
    return graph


def _cover(w=1200, h=1600, scope="novedades") -> str:
    buf = io.BytesIO(); Image.new("RGB", (w, h), (200, 40, 40)).save(buf, format="PNG")
    return media.ingest(buf.getvalue(), scope=scope, actor="t", owner="" if scope == "novedades" else "t")["id"]


def _draft(month="2031-03", title="Edición de marzo") -> dict:
    return repo.save("editions", month, {"title": title, "subtitle": "Resumen que NO va al correo", "sections": [], "history": [],
                                         "state": "draft"}, expected_revision=None)


def _only_call(graph):  # noqa: F811
    assert len(graph.calls) == 1
    return graph.calls[0]["body"]["message"]


def test_publishing_or_scheduling_requires_a_confirmed_mail_cover(mail):
    ed = _draft()
    with pytest.raises(svc.CarteleraValidationError, match="portada del correo"):
        svc.publish_now(ed["id"], ed["revision"], "t")
    when = svc.to_local_input((svc.now_utc() + timedelta(days=2)).isoformat())
    with pytest.raises(svc.CarteleraValidationError, match="portada del correo"):
        svc.schedule(ed["id"], ed["revision"], when, "t")
    community = _cover(scope="comunidad")                                        # solo imágenes editoriales de Novedades (la carga de Gestión)
    with pytest.raises(svc.CarteleraValidationError):
        svc.publish_now(ed["id"], ed["revision"], "t", mail_cover=community)
    assert mail.calls == [] and repo.get("editions", ed["id"])["state"] == "draft"


def test_publish_sends_one_image_only_mail_to_the_governed_recipients(mail):
    ed, cover = _draft(), _cover()
    saved = svc.publish_now(ed["id"], ed["revision"], "t", mail_cover=cover)
    assert saved["mail_cover"] == cover
    msg = _only_call(mail)
    assert msg["subject"] == SUBJECT
    assert [r["emailAddress"]["address"] for r in msg["toRecipients"]] == ["cchh.uno@example.com", "cchh.dos@example.com", "owner@example.com"]
    assert "ccRecipients" not in msg and "bccRecipients" not in msg and "replyTo" not in msg
    html = msg["body"]["content"]
    assert 'src="cid:cartelera-portada"' in html and html.count("<img") == 1 and html.count("<a ") == 1
    assert f'href="{svc.institutional_url(ed["id"])}"' in html                  # toda la imagen abre la edición
    assert 'width="960" height="1280"' in html and '<td align="left"' in html    # proporción original (1200×1600 → 960×1280), sin recortes
    assert 'alt="Novedades de Cartelera Virtual de ' in html                     # alternativa accesible si se bloquean imágenes
    for absent in ("Edición de marzo", "Resumen que NO va al correo", "Ver la Cartelera", "Danwor Hub", "<button"):
        assert absent not in html                                                # sin título, resumen, botón, cabecera ni pie
    [att] = msg["attachments"]
    assert att["isInline"] is True and att["contentId"] == "cartelera-portada" and att["contentType"] == "image/jpeg"
    with Image.open(io.BytesIO(base64.b64decode(att["contentBytes"]))) as img:
        assert img.format == "JPEG" and img.size == (1200, 1600)                 # embebida, legible por clientes de escritorio (no WebP)


def test_refresh_retry_and_scheduler_never_duplicate_the_mail(mail):
    ed, cover = _draft(), _cover()
    svc.publish_now(ed["id"], ed["revision"], "t", mail_cover=cover)
    edition = repo.get("editions", ed["id"])
    assert svc.notify_published(edition) == "duplicate"                         # reintento / refresco
    assert svc.run_due() == 0                                                    # el programador ve el aviso registrado
    assert len(mail.calls) == 1


def test_a_scheduled_edition_is_published_by_the_scheduler_with_its_cover_once(mail):
    ed, cover = _draft("2031-04"), _cover(1520, 544)
    when = svc.to_local_input((svc.now_utc() + timedelta(days=1)).isoformat())
    saved = svc.schedule(ed["id"], ed["revision"], when, "t", mail_cover=cover)
    assert saved["state"] == "scheduled" and saved["mail_cover"] == cover and mail.calls == []
    repo.save("editions", ed["id"], {"publish_at": (svc.now_utc() - timedelta(minutes=1)).isoformat()}, expected_revision=saved["revision"])
    assert svc.run_due() == 1 and repo.get("editions", ed["id"])["state"] == "published"
    assert svc.run_due() == 0
    msg = _only_call(mail)
    assert 'width="960" height="344"' in msg["body"]["content"]                 # banner 1520×544 en su proporción


def test_missing_cover_at_send_time_fails_without_sending_a_mail_without_image(mail, monkeypatch):
    ed, cover = _draft(), _cover()
    monkeypatch.setattr(media, "email_image", lambda mid: None)
    svc.publish_now(ed["id"], ed["revision"], "t", mail_cover=cover)
    assert mail.calls == []
    key = f"{ed['id']}:{repo.get('editions', ed['id'])['published_at']}"
    assert notifications.delivery_status("human_capital.cartelera.published", key)["state"] == "failed"


def test_an_edition_published_before_mail_covers_existed_sends_nothing(mail):
    ed = _draft()
    edition = repo.save("editions", ed["id"], {"state": "published", "published_at": svc.now_utc().isoformat()}, expected_revision=ed["revision"])
    assert svc.notify_published(edition) == "no_cover" and mail.calls == []


def test_state_route_confirms_the_cover_and_the_mail_preview_is_human_capital_only(mail):
    ed, cover = _draft(), _cover()
    cchh = session_client(CCHH_EMAIL)
    r = cchh.post(f"/cchh/cartelera/ediciones/{ed['id']}/estado", headers=ORIGIN, follow_redirects=False,
                  data={"action": "publish", "revision": ed["revision"]})
    assert r.status_code in (302, 303) and repo.get("editions", ed["id"])["state"] == "draft"     # sin portada: no publica
    preview = cchh.get(f"/cchh/cartelera/ediciones/{ed['id']}/correo?portada={cover}")
    assert preview.status_code == 200 and f'src="/cartelera/media/{cover}/display"' in preview.text and "cid:" not in preview.text
    assert session_client(OPS_A).get(f"/cchh/cartelera/ediciones/{ed['id']}/correo?portada={cover}").status_code == 403
    assert mail.calls == []                                                      # la vista previa nunca envía
    r = cchh.post(f"/cchh/cartelera/ediciones/{ed['id']}/estado", headers=ORIGIN, follow_redirects=False,
                  data={"action": "publish", "revision": ed["revision"], "mail_cover": cover})
    assert r.status_code in (302, 303) and repo.get("editions", ed["id"])["mail_cover"] == cover
    assert len(mail.calls) == 1


def test_the_editor_offers_the_mail_cover_step_with_the_confirmed_cover(mail):
    ed, cover = _draft(), _cover()
    repo.save("editions", ed["id"], {"mail_cover": cover}, expected_revision=ed["revision"])
    page = session_client(CCHH_EMAIL).get(f"/cchh/cartelera/ediciones/{ed['id']}").text
    assert 'x-ref="mailDlg"' in page and 'name="mail_cover"' in page and f'"mail_cover": "{cover}"' in page
    assert "envío real en validación" not in page


def test_the_latest_effective_publication_is_the_current_edition_whatever_its_month(mail):
    old = repo.save("editions", "2031-01", {"title": "Vieja", "state": "published", "sections": [], "history": [],
                                            "published_at": (svc.now_utc() - timedelta(days=5)).isoformat()}, expected_revision=None)
    assert svc.current_edition()["id"] == old["id"]
    ed, cover = _draft("2031-06"), _cover()                                        # mes distinto (futuro) publicado después
    svc.publish_now(ed["id"], ed["revision"], "t", mail_cover=cover)
    assert svc.current_edition()["id"] == "2031-06"                                # la nueva reemplaza; la anterior pasa al histórico
