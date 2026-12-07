"""Evolución REST nativo / Object Store (M01, M03, M04): contrato editorial mínimo.

Protege las decisiones aprobadas sin congelar la redacción completa:
  · una sola explicación principal por concepto, con referencias cruzadas que resuelven a secciones reales;
  · la excepción de capa 1 es acotada (no autoriza apartarse de la convención en general);
  · SQL-first y la guía de capas siguen intactos;
  · REST nativo no invalida Generic HTTP/API Tasks ni Integration Suite.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from webapp.services.content_service import load_module

REPO = Path(__file__).resolve().parents[1]
PACK = REPO / "content_packs" / "datasphere_core"
M01, M03, M04 = "01_Arquitectura_y_Conectividad", "03_Integracion_y_Estrategia_de_Datos", "04_Modelado_y_Desarrollo"
LINK_RE = re.compile(r"\]\((?:/modules/(?P<mod>[0-9A-Za-z_]+)\?pack=\{\{pack\}\})?#(?P<slug>[a-z0-9-]+)\)")


def _src(stem: str) -> str:
    return (PACK / "content" / f"{stem}.md").read_text(encoding="utf-8")


def _section(stem: str, slug: str):
    return next(s for s in load_module(stem).sections if s.slug == slug)


def test_internal_links_of_the_modified_modules_resolve_to_real_sections():
    slugs = {stem: {s.slug for s in load_module(stem).sections} for stem in (M01, M03, M04)}
    for stem in (M01, M03, M04):
        for m in LINK_RE.finditer(_src(stem)):
            target = m.group("mod") or stem
            if target in slugs:
                assert m.group("slug") in slugs[target], f"{stem}: enlace roto a {target}#{m.group('slug')}"


def test_every_support_link_of_the_modified_modules_is_parsed_by_the_renderer():
    # Una etiqueta con caracteres fuera de SUPPORT_ITEM_RE (p. ej. paréntesis) se descarta en silencio al renderizar.
    from webapp.services.content_service import SUPPORT_ITEM_RE
    for stem in (M01, M03, M04):
        for body in re.findall(r"\{\{support:(.*?)\}\}", _src(stem)):
            assert len(SUPPORT_ITEM_RE.findall(body)) == body.count('="'), f"{stem}: etiqueta de soporte no reconocida en {body[:80]}"


def test_m03_connection_types_is_the_single_home_of_the_rest_mechanism_choice():
    sec = _section(M03, "tipos-de-conexion").markdown
    for mechanism in ("Custom Connection Type (REST) + Replication Flow", "Generic HTTP + API Tasks", "Integration Suite"):
        assert mechanism in sec
    assert "Orquestar no es ingerir" in sec and "no hay preferencia absoluta" in sec
    assert "#integracion-legacy-vs-moderna" in sec                       # reutiliza el criterio nativo existente, no lo redefine
    assert sum(_src(stem).count("Orquestar no es ingerir") for stem in (M01, M03, M04)) == 1
    guardrail = load_module(M03).guardrails[0]
    assert "sin invalidar Generic HTTP/API Tasks o Integration Suite" in guardrail


def test_m01_coexistence_is_the_single_home_of_object_store_operation():
    sec = _section(M01, "coexistencia-de-paradigmas").markdown
    assert "inbound buffer" in sec and "Transferido no es disponible" in sec and "KBA 3573719" in sec
    assert sum(_src(stem).count("Transferido no es disponible") for stem in (M01, M03, M04)) == 1
    assert "#coexistencia-de-paradigmas" in _section(M03, "modelo-de-integracion-hibrido").markdown


def test_m04_layer1_exception_is_bounded_and_layers_and_sql_first_stay_intact():
    src = _src(M04)
    assert "1TT_SAP_T151T" not in src and "`1TR_SAP_T151T`" in src
    sec = _section(M04, "convencion-de-nombres").markdown
    assert "Excepción tecnológica: destino autogenerado" in sec
    assert "No es una autorización general" in sec and "vistas de paso" in sec
    assert "Regla Danwor: la ingesta (`1`) mantiene el dato crudo" in sec
    assert "SQL estándar es la modalidad preferente del marco Danwor" in src
    assert "| **(2) Armonizacion** |" in src and "| **(1) Ingesta** |" in src


def test_naming_tree_keeps_ingestion_rule_and_adds_a_bounded_exception():
    tree = yaml.safe_load((PACK / "trees" / "04_convencion_de_nombres.yaml").read_text(encoding="utf-8"))
    principles = {p["id"]: p["rule"] for p in tree["principles"]}
    assert "1TR" in principles["ingestion_default"] and "layer_boundary" in principles
    rule = principles["generated_target_exception"]
    assert "No es una autorizacion general" in rule and "vistas de paso" in rule
    assert tree["leaves"]["leaf_l1_single"]["name_pattern"] == "1TR_<Origen>_<NombreTecnicoOrigen>"


def test_m04_flows_distinguishes_first_run_delta_and_stop_run_without_promising_changes():
    sec = _section(M04, "flujos-de-datos").markdown
    assert "Primera ejecución y delta" in sec and "${lastRunTime}" in sec
    assert "no prueba que haya cambios" in sec
    assert "Recuperarse de una falla no es detener y volver a ejecutar" in sec
