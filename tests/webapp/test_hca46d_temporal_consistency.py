"""HCA-4/6D — guardas de consistencia de navegación y temporal (C1–C5). Sin VanHaus, red ni datos reales: ledgers y procedencias sintéticas en tmp.

C1: calcular rutas (``cache_dir``) NO pasa por la compuerta de publicación; la lectura real del pool (``pool_root``) sigue protegida.
C2: «Abrir Catálogo» = deep link existente ``/catalog/flow?flow=<entry_id>`` solo con un único tile publicado y éxito.
C4: la fecha visible es la ACTIVACIÓN CONFIRMADA del ledger; KEPT / fallida / rollback / sin ledger / alterada ⇒ no se mueve ni se inventa.
C3/C5: el tile lleva la fecha en el (i) inferior derecho (primitiva ``activity-kpi__info`` + ``chart-tooltip``); el detalle, en su línea de metadatos.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.catalog import publication_ledger as L
from webapp.services import assessment_presenter as AP
from webapp.services import assessment_service as asvc
from webapp.services import catalog_governance as gov
from webapp.services import datasphere_publication_service as dps
from core import publication_gate as gate
from webapp.routers.datasphere_publication import result_url_for

REPO = Path(__file__).resolve().parents[2]
ACTIVATED = "2026-12-02T11:09:00+00:00"


def _ledger(root: Path, client_dir: str, active: dict) -> None:
    p = L.ledger_path(root, client_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"schema": L.LEDGER_SCHEMA, "history": [], "active": active}), encoding="utf-8")


# ─────────────────────────── C1 ───────────────────────────
def test_path_computation_is_not_gated_but_pool_reads_are(tmp_path, monkeypatch):
    cat = tmp_path / "catalog"
    cat.mkdir()
    monkeypatch.setattr(asvc, "catalog_dir", lambda: cat)
    monkeypatch.setattr(gate, "DEFAULT_WAIT_S", 0.2)
    started, release = threading.Event(), threading.Event()

    def owner():
        gate.begin("op-46d", "Sint", cat)
        started.set()
        release.wait(5)
        gate.end("op-46d", cat)
    t = threading.Thread(target=owner)
    t.start()
    try:
        started.wait(5)
        t0 = time.perf_counter()
        asvc.cache_dir()                                                   # ruta: sin espera ni 503 durante ACTIVATING
        assert time.perf_counter() - t0 < 0.15
        with pytest.raises(gate.PublicationInProgress):
            asvc.pool_root()                                               # lectura real: protegida
    finally:
        release.set()
        t.join(5)


# ─────────────────────────── C2 ───────────────────────────
@pytest.mark.parametrize("state,entries,expected", [
    ("SUCCESS", ["abc123"], "/catalog/flow?flow=abc123&pack=datasphere_core"),
    ("SUCCESS", ["a1", "b2"], "/modules/04?pack=datasphere_core&tab=catalogo"),
    ("SUCCESS", [], "/modules/04?pack=datasphere_core&tab=catalogo"),
    ("PARTIAL", ["abc123"], None),
    ("FAILED", ["abc123"], None),
])
def test_open_catalog_uses_the_existing_deep_link_only_for_one_published_tile(state, entries, expected):
    assert result_url_for(SimpleNamespace(state=state, published_entries=entries), "04", "datasphere_core") == expected


# ─────────────────────────── C4: fecha de la publicación ───────────────────────────
@pytest.mark.parametrize("status,op,expected", [
    ("COMPLETED", "op-1", ACTIVATED),
    ("COMMITTED_CLEANUP_DEFERRED", "op-1", ACTIVATED),
    ("COMMITTED_UNCONFIRMED", "op-1", None),                              # parcial NO confirmada
    ("ROLLED_BACK", "op-1", None),
    ("FAILED_NO_CHANGE", "op-1", None),
    ("COMPLETED", "otra-op", None),                                       # el ledger activo es de otra operación
])
def test_only_a_confirmed_activation_moves_the_visible_date(tmp_path, status, op, expected):
    _ledger(tmp_path, "Cliente_Sint", {"operation_id": "op-1", "activated_at": ACTIVATED, "files": {}})
    assert dps.confirmed_activation_at(tmp_path, op, status) == expected


def test_unreadable_ledger_never_invents_a_date(tmp_path):
    p = L.ledger_path(tmp_path, "Cliente_Sint")
    p.parent.mkdir(parents=True)
    p.write_text("{no-json", encoding="utf-8")
    assert dps.confirmed_activation_at(tmp_path, "op-1", "COMPLETED") is None


def test_provenance_keeps_meanings_and_never_moves_without_confirmation(tmp_path, monkeypatch):
    monkeypatch.setattr(gov, "catalog_root", lambda: tmp_path)
    e = SimpleNamespace(entry_id="a" * 16, cliente="Cliente Sint", dominio="General")
    gov.record_publication([e], "ana@x.com", "op-1", confirmed_at=ACTIVATED)
    rec = gov.provenance(e.entry_id)
    assert rec["last_confirmed_at"] == ACTIVATED and rec["confirmed_operation_id"] == "op-1" and rec["last_published_at"] != ACTIVATED
    assert gov.published_label(rec) == "02/12/2026 08:09"                 # formateador institucional, hora de Argentina
    gov.record_publication([e], "bea@x.com", "op-2")                      # parcial sin confirmación: registra quién, NO mueve la fecha
    rec2 = gov.provenance(e.entry_id)
    assert rec2["last_confirmed_at"] == ACTIVATED and rec2["confirmed_operation_id"] == "op-1" and rec2["last_publisher"] == "bea@x.com"
    assert gov.published_label(rec2) == "02/12/2026 08:09"


def test_historical_records_keep_their_effective_date_and_new_unconfirmed_tiles_have_none(tmp_path, monkeypatch):
    monkeypatch.setattr(gov, "catalog_root", lambda: tmp_path)
    legacy = {"last_publisher": "ana@x.com", "last_published_at": "2026-11-25T15:56:50+00:00"}
    assert gov.published_label(legacy) == "25/11/2026 12:56"             # registro previo al campo: su fecha efectiva de siempre
    e = SimpleNamespace(entry_id="b" * 16, cliente="Cliente Sint", dominio="General")
    gov.record_publication([e], "ana@x.com", "op-9")
    assert gov.provenance(e.entry_id)["last_confirmed_at"] is None and gov.published_label(gov.provenance(e.entry_id)) == ""


# ─────────────────────────── C4: fecha del Assessment ───────────────────────────
@pytest.fixture()
def governed(tmp_path, monkeypatch):
    cat, gdir = tmp_path / "catalog", tmp_path / "governed"
    env = gdir / "Cliente_Sint" / "AM_SINT.json"
    env.parent.mkdir(parents=True)
    env.write_text('{"sobre": 1}', encoding="utf-8")
    monkeypatch.setattr(asvc, "catalog_dir", lambda: cat)
    monkeypatch.setattr(asvc, "governed_dir", lambda: gdir)
    monkeypatch.setattr(asvc, "governed_path", lambda client, am: gdir / "Cliente_Sint" / f"{am}.json")
    key = "governed-assessments/Cliente_Sint/AM_SINT.json"
    return cat, env, key


@pytest.mark.parametrize("bucket", ["regenerated", "rebased"])
def test_assessment_shows_the_activation_only_if_this_envelope_was_written_by_it(governed, bucket):
    cat, env, key = governed
    _ledger(cat, "Cliente_Sint", {"operation_id": "op-1", "activated_at": ACTIVATED, "files": {key: L.sha256_file(env)},
                                   "assessment": {bucket: ["AM_SINT"], "kept": []}})
    assert asvc.confirmed_activation_at("Cliente_Sint", "Cliente Sint", "AM_SINT") == ACTIVATED


@pytest.mark.parametrize("mutate", ["kept", "altered", "absent_ledger", "other_model"])
def test_kept_altered_or_independent_envelopes_keep_their_own_date(governed, mutate):
    cat, env, key = governed
    summary = {"regenerated": ["AM_OTRO"] if mutate == "other_model" else (["AM_SINT"] if mutate != "kept" else []),
               "kept": ["AM_SINT"] if mutate == "kept" else []}
    if mutate != "absent_ledger":
        _ledger(cat, "Cliente_Sint", {"operation_id": "op-1", "activated_at": ACTIVATED, "files": {key: L.sha256_file(env)}, "assessment": summary})
    if mutate == "altered":
        env.write_text('{"sobre": 2}', encoding="utf-8")                  # regenerado por fuera del ledger: no es la versión activada
    assert asvc.confirmed_activation_at("Cliente_Sint", "Cliente Sint", "AM_SINT") is None


def test_report_date_label_updated_vs_generated():
    up = AP._date_view("2026-12-02T11:06:39+00:00", ACTIVATED)
    assert up["date_kind"] == "updated" and up["date_label"] == "02/12/2026 08:09" and up["generated_label"] == "02/12/2026 08:06"
    gen = AP._date_view("2026-12-02T11:06:39+00:00", None)
    assert gen["date_kind"] == "generated" and gen["date_label"] == "02/12/2026 08:06"
    assert AP._date_view(None, None)["date_kind"] is None                # sin dato, sin fecha


def test_report_template_labels_updated_and_keeps_generated_as_secondary():
    tpl = (REPO / "webapp" / "templates" / "partials" / "catalog_assessment_report.html").read_text(encoding="utf-8")
    assert 'data-asr-date="updated"' in tpl and "Actualizado {{ v.date_label }}" in tpl and 'title="Generado {{ v.generated_label }}"' in tpl
    assert 'data-asr-date="generated"' in tpl


# ─────────────────────────── C3 / C5 ───────────────────────────
def test_tile_date_lives_in_the_bottom_right_info_icon_reusing_the_kpi_primitive():
    tpl = (REPO / "webapp" / "templates" / "partials" / "catalog_flows.html").read_text(encoding="utf-8")
    assert 'class="activity-kpi__info catalog-card__info"' in tpl and '<span class="chart-tooltip" aria-hidden="true"><p>Actualizado: {{ pub }}</p></span>' in tpl
    assert 'title="Última publicación exitosa">Actualizado' not in tpl    # ya no compite con los metadatos del tile
    css = (REPO / "webapp" / "static" / "tools.css").read_text(encoding="utf-8")
    assert ".catalog-card .catalog-card__info { position: absolute; right: 8px; bottom: 8px; }" in css


def test_detail_metadata_line_shows_updated_with_the_same_reference():
    tpl = (REPO / "webapp" / "templates" / "partials" / "catalog_flow_content.html").read_text(encoding="utf-8")
    assert "{% if updated_label %}<span class=\"catalog-meta-item\" data-catalog-updated>Actualizado {{ updated_label }}</span>{% endif %}" in tpl
    main = (REPO / "webapp" / "main.py").read_text(encoding="utf-8")
    assert '"updated_label": catalog_governance.published_label(catalog_governance.provenance(entry.entry_id))' in main


def test_navigation_reads_refuse_instantly_during_activation_and_change_nothing_otherwise(tmp_path, monkeypatch):
    cat = tmp_path / "catalog"
    cat.mkdir()
    monkeypatch.setattr(asvc, "catalog_dir", lambda: cat)
    monkeypatch.setattr(gate, "DEFAULT_WAIT_S", 2.0)
    with asvc.navigation_reads():
        asvc.pool_root()                                                   # compuerta abierta: lectura normal
    started, release = threading.Event(), threading.Event()

    def owner():
        gate.begin("op-nav", "Sint", cat)
        started.set()
        release.wait(5)
        gate.end("op-nav", cat)
    t = threading.Thread(target=owner)
    t.start()
    try:
        started.wait(5)
        t0 = time.perf_counter()
        with asvc.navigation_reads(), pytest.raises(gate.PublicationInProgress):
            asvc.pool_root()                                               # se niega al instante: la guarda se conserva, sin esperar 2 s
        assert time.perf_counter() - t0 < 0.5
        assert asvc._NAVIGATION_READS.get() is False                       # el modo no se filtra fuera del bloque
    finally:
        release.set()
        t.join(5)


def test_detail_metadata_indicators_share_the_hero_meta_separator():
    tpl = (REPO / "webapp" / "templates" / "partials" / "catalog_flow_content.html").read_text(encoding="utf-8")
    for piece in ('<span class="catalog-meta-item">{{ g.freshness }}</span>', '<span class="catalog-meta-item">Cobertura',
                  '<span class="catalog-meta-item">{{ ah.reason }}</span>', '<span class="catalog-meta-item">{{ n_art }} artefactos</span>',
                  '<span class="catalog-meta-item" data-catalog-updated>Actualizado {{ updated_label }}</span>'):
        assert piece in tpl, piece
    css = (REPO / "webapp" / "static" / "tools.css").read_text(encoding="utf-8")
    rule = css[css.index(".catalog-verdict-line > span.catalog-meta-item::before"):][:160]
    assert 'content: "\\00b7" !important;' in rule and "\x00" not in css      # MISMO separador que .hero-meta (app.css)
