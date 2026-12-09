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


def test_m03_rest_section_is_the_single_home_of_the_rest_pattern():
    slugs = [sec.slug for sec in load_module(M03).sections]
    assert slugs.index("integracion-apis-rest") == slugs.index("tipos-de-conexion") + 1
    sec = _section(M03, "integracion-apis-rest").markdown
    for mechanism in ("Generic HTTP + API Tasks", "Custom REST Connection Type + Replication Flow", "Integration Suite"):
        assert mechanism in sec
    assert "Orquestar no es ingestar" in sec and "hay preferencia absoluta" in sec
    assert "no son universalmente exclusivos ni equivalentes" in sec
    assert "#integracion-legacy-vs-moderna" in sec                       # reutiliza el criterio nativo existente, no lo redefine
    assert "#coexistencia-de-paradigmas" in sec                          # el merge se explica en M01, aquí solo se referencia
    assert "${lastRunTime}" in sec and "15 caracteres" in sec
    assert "Caso homologado: SAP Ariba" in sec and "Ariba" not in sec.splitlines()[0]   # Ariba es el caso, no el nombre
    # La particularidad REST vive en una sola sección: ni Tipos de Conexión ni M01/M04 la repiten.
    assert sum(_src(stem).count("Orquestar no es ingestar") for stem in (M01, M03, M04)) == 1
    assert "ingerir" not in _src(M03)
    for stem in (M01, M04):
        assert "${lastRunTime}" not in _src(stem) and "15 caracteres" not in _src(stem)
    tipos = _section(M03, "tipos-de-conexion").markdown
    assert "orquestar la API o ingestar y persistir sus resultados" in tipos and "#integracion-apis-rest" in tipos
    assert "Generic HTTP" not in tipos and "| Mecanismo |" not in tipos
    for slug in ("descubrimiento-de-contratos-sap", "extraccion-via-api-corporativa"):
        assert "Cuando el origen es una API" not in _section(M03, slug).markdown
        assert "Los tres planos aplican también cuando el origen es una API" not in _section(M03, slug).markdown
    guardrail = load_module(M03).guardrails[0]
    assert "sin invalidar Generic HTTP/API Tasks o Integration Suite" in guardrail and "orquestar no es ingestar" in guardrail


def test_m01_coexistence_table_explains_object_store_and_callout_only_reinforces():
    sec = _section(M01, "coexistencia-de-paradigmas").markdown
    table = sec[sec.index("| HANA Database | HDLF - Object Store |"):sec.index('<div class="paradigm-tags">')]
    for concept in ("Persistencia", "inbound buffer", "merge", "Dato disponible después del merge"):
        assert concept in table
    assert "Transferido no es disponible" in sec and "KBA 3573719" in sec
    assert sec.index("Transferido no es disponible") > sec.index("Las capas no cambian con el runtime")   # cierre, no explicación
    assert "Replication Flow" not in sec                                   # no universaliza un flujo concreto al Object Store
    assert sum(_src(stem).count("Transferido no es disponible") for stem in (M01, M03, M04)) == 1
    assert "#coexistencia-de-paradigmas" in _section(M03, "modelo-de-integracion-hibrido").markdown


def test_m01_reference_diagram_adds_ariba_and_object_store_without_losing_scenarios():
    html = (PACK / "assets" / "danwor-referencias-arquitectura.html").read_text(encoding="utf-8")
    for node in ("n-ecc", "n-bw", "n-oracle", "n-sql", "n-azure", "n-tr", "n-bwb", "n-ma", "n-vi", "n-tb", "n-dbx", "n-aws"):
        assert f'id="{node}"' in html
    for n in range(1, 6):
        assert f'id="sc-card-{n}"' in html and f"sc-badge sc-{n}" in html
    assert 'id="n-ariba"' in html and 'id="n-osbox"' in html and 'id="n-os"' in html
    assert "paths: [{ from:'n-ariba',  to:'n-os', label:'HTTPS · REST' }]" in html


def test_m04_generated_target_exception_closes_the_naming_section():
    src = _src(M04)
    assert "1TT_SAP_T151T" not in src and "`1TR_SAP_T151T`" in src
    sec = _section(M04, "convencion-de-nombres").markdown
    assert "Excepción tecnológica: destino autogenerado" not in sec      # el callout que interrumpía se retiró
    subtitle = next(line for line in sec.splitlines() if line.startswith("> El patrón de nomenclatura"))
    assert "consideraciones especiales para destinos generados automáticamente" in subtitle
    closure = sec[sec.index("### Destinos generados automáticamente"):]
    assert sec.index("### Destinos generados automáticamente") > sec.index("Frontera de consumo")
    for clause in ("obligatoria donde existe control del nombre técnico", "restricción del mecanismo está acreditada",
                   "responsabilidad arquitectónica de capa 1 no desaparece", "trazabilidad se mantiene",
                   "No se crean tablas, copias ni vistas de paso", "No es una autorización general"):
        assert clause in closure
    assert "Regla Danwor: la ingesta (`1`) mantiene el dato crudo" in sec
    assert "SQL estándar es la modalidad preferente del marco Danwor" in src
    assert "| **(2) Armonizacion** |" in src and "| **(1) Ingesta** |" in src


def test_naming_tree_keeps_ingestion_rule_and_adds_a_bounded_exception():
    tree = yaml.safe_load((PACK / "trees" / "04_convencion_de_nombres.yaml").read_text(encoding="utf-8"))
    principles = {p["id"]: p["rule"] for p in tree["principles"]}
    assert "1TR" in principles["ingestion_default"] and "layer_boundary" in principles
    rule = principles["generated_target_exception"]
    assert "No es una autorizacion general" in rule and "vistas de paso" in rule
    assert rule.startswith("La convencion es obligatoria donde existe control del nombre tecnico.")
    assert tree["leaves"]["leaf_l1_single"]["name_pattern"] == "1TR_<Origen>_<NombreTecnicoOrigen>"


def test_m04_flows_keeps_transversal_clarifications_without_rest_specifics():
    sec = _section(M04, "flujos-de-datos").markdown
    assert "Primera ejecución y delta" in sec and "no prueba que haya cambios" in sec
    assert "Recuperarse de una falla no es detener y volver a ejecutar" in sec
    assert "#integracion-apis-rest" in sec
    for rest_only in ("${lastRunTime}", "año 2000", "Con origen REST", "Placeholders dinámicos"):
        assert rest_only not in sec
