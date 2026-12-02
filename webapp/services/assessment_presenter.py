"""
assessment_presenter.py — vista estructurada (view-model) del assessment para Jinja.

Toma el JSON CANÓNICO del assessment (``modeling_assessment.assessment/v1``) y arma los datos que
consume ``partials/catalog_assessment_report.html`` y la cabecera del detalle del flujo (``catalog_flow_content.html``). NO emite HTML,
NO relee ni reinterpreta hechos, NO decide reglas: solo ordena el documento en secciones y traduce
ENUMS a español con la API PÚBLICA de presentación del paquete (``modeling_assessment.presentation``), la
misma fuente de vocabulario y formato que usa el Markdown, de modo que UI y exportación no puedan divergir.
Solo se importan nombres públicos del paquete (invariante R-I2b).

Prohibido aquí (y verificado por tests): renderizar Markdown, scrapear el Markdown exportado, importar símbolos
privados del paquete o duplicar lógica de negocio del assessment. El texto de cada ocurrencia sale de
``presentation.occurrence_text(..., plain=True)`` (el MISMO formateador de una línea por ocurrencia que usa la
exportación, sin delimitadores de código inline): es TEXTO PLANO que Jinja escapa (autoescape), nunca HTML
marcado como seguro.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

from tools.catalog.modeling_assessment import presentation as P

from tools.catalog.methodological_judgment import contract as C
from webapp.services import assessment_service as svc

canonical_signal_id = P.canonical_signal_id        # los consumidores normalizan ids historicos por aca (API publica de presentacion)
from webapp.services import catalog_reads
from webapp.services import asset_evaluation as AE
from webapp.services import assessment_acquisition as AQ
from webapp.services import assessment_labels as AL
from webapp.services import domain_classification_service as dcs
from webapp.services import module_reference as MR
from webapp.services.status_tone import ATTENTION, NEUTRAL, POSITIVE, status_tone

# ── etiquetas de ESTADO DE VIGENCIA (producto del Catálogo, no del motor) ──
STATE_LABELS = {
    svc.CURRENT: "Assessment vigente",
    svc.STALE: "Assessment desactualizado",
    svc.NOT_YET_ASSESSED: "Sin assessment",
    svc.NOT_APPLICABLE: "No aplica",
    svc.FAILED: "Assessment no disponible",
    svc.INCOMPATIBLE_SCHEMA: "Informe no compatible",
}
STATE_NOTES = {
    svc.STALE: "El modelo cambió desde la última evaluación.",
}
# Mensaje de STALE según su CAUSA (``AssessmentStatus.stale_reason``): una evaluación vieja por cambio de versión NO debe decir que el modelo cambió.
STALE_NOTES = {
    svc.STALE_VERSION_ONLY: "La evaluación fue generada con una versión anterior de la metodología y la evidencia.",
    svc.STALE_INPUT_CHANGED: "El modelo cambió desde la última evaluación.",
    svc.STALE_VERSION_AND_INPUT: "El modelo cambió y la evaluación fue generada con una versión anterior de la metodología.",
}
STALE_BODIES = {
    svc.STALE_VERSION_ONLY: "Se muestra el informe anterior. Regenerarlo lo vuelve a calcular con la versión vigente de la metodología y la evidencia.",
    svc.STALE_INPUT_CHANGED: "Se muestra el informe anterior. Regenerarlo calcula el assessment contra el modelo actual.",
    svc.STALE_VERSION_AND_INPUT: "Se muestra el informe anterior. Regenerarlo calcula el assessment contra el modelo actual y la versión vigente de la metodología.",
}


# P1 — por qué un cambio de entrada deja STALE a ESTE modelo (``AssessmentStatus.stale_dependency``): cambió algo que usa, o no se puede asegurar que no cambió.
STALE_DEPENDENCY_NOTES = {
    svc.DEP_AFFECTED: "Cambió algo que este modelo usa desde la última evaluación.",
    svc.DEP_UNCERTAIN: "No se puede asegurar que lo que usa este modelo siga igual: la evaluación es anterior a la verificación de dependencias.",
}
STALE_DEPENDENCY_BODIES = {
    svc.DEP_AFFECTED: "Se muestra el informe anterior. Regenerarlo calcula el assessment contra el modelo actual.",
    svc.DEP_UNCERTAIN: "Se muestra el informe anterior. Regenerarlo (o volver a publicar el modelo) lo calcula contra el estado actual y registra sus dependencias.",
}
DRIFT_NOTE = "Vigente: el catálogo del cliente cambió, pero no lo que este modelo usa."


def stale_note(status: "svc.AssessmentStatus") -> str | None:
    """Nota de STALE según su causa (sin causa conocida, la nota histórica)."""
    if status.state != svc.STALE:
        return STATE_NOTES.get(status.state)
    if status.stale_reason == svc.STALE_INPUT_CHANGED and status.stale_dependency in STALE_DEPENDENCY_NOTES:
        return STALE_DEPENDENCY_NOTES[status.stale_dependency]
    return STALE_NOTES.get(status.stale_reason) or STATE_NOTES[svc.STALE]


def stale_body(status: "svc.AssessmentStatus") -> str | None:
    if status.state != svc.STALE:
        return None
    if status.stale_reason == svc.STALE_INPUT_CHANGED and status.stale_dependency in STALE_DEPENDENCY_BODIES:
        return STALE_DEPENDENCY_BODIES[status.stale_dependency]
    return STALE_BODIES.get(status.stale_reason) or STALE_BODIES[svc.STALE_INPUT_CHANGED]
# Tono del badge de vigencia: reusa las variantes del badge del veredicto legacy (`catalog-card__verdict--*`) para no
# inventar un segundo lenguaje visual. Sin tono = badge neutro (sin assessment / no aplica).
STATE_TONES = {
    svc.CURRENT: "plena", svc.STALE: "buena", svc.FAILED: "parcial", svc.INCOMPATIBLE_SCHEMA: "parcial",
}
# Acción de la CABECERA del detalle del flujo por estado: (clave, método, rótulo). En STALE ofrece "Ver informe";
# la acción de regenerar vive dentro del informe (REPORT_ACTIONS). NOT_APPLICABLE no ofrece ninguna.
ACTIONS = {
    svc.CURRENT: ("view", "get", "Ver Assessment"),
    svc.STALE: ("view", "get", "Ver Assessment"),
    svc.NOT_YET_ASSESSED: ("generate", "post", "Generar informe"),
    svc.FAILED: ("retry", "post", "Reintentar"),
    svc.INCOMPATIBLE_SCHEMA: ("regenerate", "post", "Regenerar assessment"),
}
# Acción de generación DENTRO del informe: (clave, rótulo). CURRENT no ofrece ninguna (nada que regenerar).
REPORT_ACTIONS = {
    svc.STALE: ("regenerate", "Regenerar assessment"),
    svc.NOT_YET_ASSESSED: ("generate", "Generar informe"),
    svc.FAILED: ("retry", "Reintentar"),
    svc.INCOMPATIBLE_SCHEMA: ("regenerate", "Regenerar assessment"),
}
MAX_FOCUS_NAMES = 200
# Vertical del Hub al que pertenece el Catálogo de modelado (eyebrow del informe).
MODULE_LABEL = "Modelado & Desarrollo"
# Títulos de las secciones de primer nivel del informe (macro-dimensiones). Misma jerarquía que los `## …` del Markdown gobernado
# (Arquitectura / Modelado, Convención de nombres, Fuente / Extracción), con el rotulado de la UI.
SECTION_TITLES = {"ARCHITECTURE_MODELING": "Arquitectura & Modelado", "NAMING": "Convención de nombres", "SOURCE_EXTRACTION": "Fuente & Extracción"}
# El informe ya establece qué es el objeto: el prefijo genérico del label de la vista se omite SOLO en el título del informe.
_TITLE_PREFIX = re.compile(r"^\s*Modelo anal[ií]tico\s*[-–—:]\s*", re.I)


def _plural(n: int, singular: str, plural: str | None = None) -> str:
    return P.plural(n, singular, plural)


# ═══════════════════════════ URLs ═══════════════════════════
def assessment_url(entry: Any, pack: str, **extra: str) -> str:
    q = {"flow": entry.entry_id, "pack": pack, **extra}
    return "/catalog/flow/assessment?" + urlencode(q)


def flow_url(entry: Any, pack: str, focus: list[str] | None = None) -> str:
    """Detalle del flujo (con foco opcional en el linaje) — contrato ``/catalog/flow?flow=<id>&focus=A,B``."""
    qs = urlencode({"cliente": entry.cliente, "dominio": entry.dominio, "flow": entry.entry_id, "pack": pack})
    names = [n for n in dict.fromkeys(focus or []) if n][:MAX_FOCUS_NAMES]
    return f"/catalog/flow?{qs}" + (f"&focus={quote(','.join(names), safe=',')}" if names else "")


def parse_focus(raw: str) -> list[str]:
    """``focus=A,B`` → lista de nombres técnicos únicos y acotados (cualquier otra cosa se descarta)."""
    out: list[str] = []
    for part in (raw or "").split(","):
        name = part.strip()
        if name and len(name) <= 200 and name not in out:
            out.append(name)
        if len(out) >= MAX_FOCUS_NAMES:
            break
    return out


def _naming_conformity_tile(doc: dict | None) -> dict | None:
    """Tile «Conformidad de nombres» = cumplen / evaluados (§28), tomado del MISMO dato persistido (``canonical_evidence``) que usa Gobierno & estándares,
    para que el porcentaje sea consistente entre superficies. Solo presentación: NO recalcula conformidad. ``None`` si no hay artefactos §28 aplicables."""
    _s28 = (((doc or {}).get("canonical_evidence") or {}).get("naming_evidence") or {}).get("hygiene") or {}
    _s28 = (_s28.get("artifact_name_populations", {}) or {}).get("section_28") or {}
    appl = _s28.get("applicable")
    if not appl:
        return None
    return {"value": f"{round(100 * (_s28.get('compliant') or 0) / appl)}%", "label": "Conformidad de nombres"}


# ═══════════════════════════ cabecera del detalle del flujo ═══════════════════════════
def header_view(status: svc.AssessmentStatus, entry: Any, pack: str) -> dict:
    """Estado + métricas mínimas + acción para la cabecera del detalle. Las métricas salen de ``status.summary``,
    que lee el MISMO perfil canónico validado que el informe y los exports (sin recalcular nada)."""
    action = ACTIONS.get(status.state)
    summary = status.summary
    view: dict[str, Any] = {
        "state": status.state,
        "label": STATE_LABELS[status.state],
        "tone": STATE_TONES.get(status.state, NEUTRAL),
        "reason": status.reason if status.state in (svc.NOT_APPLICABLE, svc.FAILED, svc.INCOMPATIBLE_SCHEMA) else None,
        "url": assessment_url(entry, pack),
        "entry_id": entry.entry_id,
        "action": None,
        "coverage": None, "confidence": None, "reviews": None, "reviews_title": None,
    }
    if action:
        view["action"] = {"key": action[0], "method": action[1], "label": action[2]}
    if summary:
        view["coverage"] = P.percent_text(summary["strict"])
        view["confidence"] = P.confidence_level_text(summary["confidence"]).capitalize()
        n = summary["review_occurrences"]
        view["reviews"] = _plural(n, "caso a revisar", "casos a revisar") if n else "Sin casos a revisar"
        view["reviews_title"] = (f"{_plural(n, 'caso')} en {_plural(summary['review_groups'], 'tipo de revisión', 'tipos de revisión')}"
                                 if n else "Ningún caso a revisar")
    # Resumen COMPACTO de Adopción metodológica para el Catálogo (resultado persistido; el detalle vive en el Assessment).
    # Es el MISMO view-model que usa el informe (``judgment_view``): sin recálculo, solo presentación.
    view["adoption"] = judgment_view(status.judgment)
    # 3.er tile «Conformidad de nombres» (%), espejo de [02] del informe: MISMO dato persistido (canonical_evidence), sin recalcular conformidad.
    _ncf = _naming_conformity_tile(P.display_doc(status.profile)) if status.profile is not None else None
    if _ncf and view["adoption"] and view["adoption"].get("tiles") is not None:
        view["adoption"]["tiles"].append(_ncf)
    view["has_profile"] = status.profile is not None
    view["governance_findings"] = governance_findings(status.profile)       # None sin Assessment
    view["grade"] = tile_grade(status)          # UN activo, UN grado primario: la MISMA fuente que la tile (Adopción persistida; sin Juicio → estado neutro)
    view["terminal_am"] = status.terminal_am
    view["title_desc"], view["title_id"] = entry_title(status, entry)     # identidad del modelo (= informe)
    return view


# Línea de negocio EFECTIVA tal como se muestra en el Informe de Cliente y en la cabecera del detalle: contexto de negocio (NO adopción, cobertura, confianza ni Juicio).
# Fuente única: `dcs.effective_lob_by_entry` (manual > automática HIGH > sin clasificar, de la v2 PERSISTIDA); acá solo se traduce a texto. Una sugerencia MEDIUM jamás se
# muestra como asignación: queda «Sin clasificar». Un error real de lectura NO se disfraza de «Sin clasificar».
LOB_UNCLASSIFIED_LABEL, LOB_UNAVAILABLE_LABEL = "Sin clasificar", "Clasificación no disponible"


def lob_display(effective: dict | None) -> dict:
    """{label, source} de una entrada de ``dcs.effective_lob_by_entry``. ``source``: MANUAL | AUTOMATIC | UNCLASSIFIED | UNAVAILABLE."""
    if not effective or not effective.get("available", True) or effective.get("source") == dcs.UNAVAILABLE:
        return {"label": LOB_UNAVAILABLE_LABEL, "source": dcs.UNAVAILABLE}
    return {"label": effective.get("label") or LOB_UNCLASSIFIED_LABEL, "source": effective.get("source") or dcs.UNCLASSIFIED}


def lob_for(entry: Any, status: Any) -> dict:
    """Línea de negocio efectiva de UN activo con el estado ya leído (sin segunda lectura). Fail-soft: un error se informa como «no disponible»."""
    try:
        return lob_display(dcs.effective_lob_by_entry([entry], {entry.entry_id: status})[entry.entry_id])
    except Exception:                                   # noqa: BLE001
        svc.log.exception("línea de negocio: no se pudo resolver la clasificación efectiva de %s", getattr(entry, "entry_id", "?"))
        return lob_display(None)


def header_for(entry: Any, pack: str) -> dict | None:
    """Vista de la cabecera del flujo. Fail-soft: si el assessment falla, el detalle del Catálogo se abre igual
    (sin la línea de assessment); jamás rompe el detalle legacy. Nunca genera ni escribe la caché.
    Incluye ``line_of_business`` ({label, source}) con el MISMO estado leído, para la cabecera «Catálogo Danwor · {Línea} · {Cliente}»."""
    try:
        status = svc.status_for_entry(entry)
        view = header_view(status, entry, pack)
        view["line_of_business"] = lob_for(entry, status)
        return view
    except Exception:                                   # noqa: BLE001 — el detalle del Catálogo no debe depender del assessment
        svc.log.exception("assessment: no se pudo calcular el estado de la cabecera")
        return None


# Grado PRIMARIO de la tile del Catálogo: SOLO la Adopción metodológica persistida (nunca el veredicto del catálogo, ni como fallback).
# Adopción y vigencia son ejes separados: un Juicio persistido sobre un Assessment STALE conserva su grado y la vigencia va aparte.
_TILE_NO_JUDGMENT = {svc.NOT_YET_ASSESSED: "Sin assessment", svc.NOT_APPLICABLE: "No aplica", svc.FAILED: "Assessment no disponible",
                     svc.INCOMPATIBLE_SCHEMA: "Informe no compatible"}
_TILE_JUDGMENT_UNAVAILABLE = "Juicio no disponible"


def governance_findings(profile: dict | None) -> list[dict] | None:
    """Hallazgos de GOBIERNO del Assessment gobernado persistido (compuestos por ``asset_evaluation.governed_findings`` desde el perfil: grupos del
    área NAMING + evidencia canónica de la sección 28). ``None`` si no hay perfil (sin Assessment no hay conclusiones)."""
    if profile is None:
        return None
    doc = P.display_doc(profile)
    groups = [{"id": g["id"], "title": g["title"], "explanation": g["explanation"], "kind_text": P.finding_kind_text(g["kind"]),
               "detail": ({"kind": "label_groups", "items": [_vocab_detail(o) for o in g.get("occurrences") or []], "note": _scope_note(doc, g)} if g["id"] == "FIELD_VOCABULARY_MIX" else None)}
              for key in ("observations", "review_required", "descriptive_signals") for g in doc.get(key) or [] if g.get("area") == "NAMING"]
    s28 = (((doc.get("canonical_evidence") or {}).get("naming_evidence") or {}).get("hygiene") or {}).get("artifact_name_populations", {}).get("section_28")
    if s28:                                                      # motivos persistidos con ordinales históricos («§29: …») → sin ordinal (compatibilidad de lectura)
        s28 = {**s28, "violation_reason_histogram": [{**r, "key": MR.strip_ordinals(r.get("key"))} for r in s28.get("violation_reason_histogram") or []]}
    ref = MR.resolve_ref(MR.NAMING_CONVENTION)                   # módulo/sección por CLAVE; el número se resuelve acá, contra la estructura VIGENTE del módulo
    return AE.governed_findings(groups, s28, ref, AL.naming_view(doc))


def tile_grade(status: svc.AssessmentStatus) -> dict:
    """{tone, label, freshness}. ``tone`` sale de ``status_tone`` (vía ``judgment_view``); sin Juicio → neutro con el vocabulario de estado existente."""
    j = judgment_view(status.judgment)
    freshness = STATE_LABELS[status.state] if status.state in (svc.STALE, svc.FAILED) and j else None   # vigencia / falla de la regeneración: eje APARTE del grado
    findings = governance_findings(status.profile) or []                # SOLO del Assessment persistido (STALE: del último snapshot evaluado)
    extra = {"findings": findings, "findings_summary": AE.governance_summary(len(findings)) if findings else None}
    if j:
        return {"tone": j["tone"], "label": j["level_label"], "freshness": freshness, "has_judgment": True, **extra}
    return {"tone": NEUTRAL, "label": _TILE_NO_JUDGMENT.get(status.state, _TILE_JUDGMENT_UNAVAILABLE), "freshness": freshness, "has_judgment": False, **extra}


def tile_grades(entries: Any, statuses: dict | None = None) -> dict[str, dict]:
    """entry_id → grado de tile, en UNA lectura por lote (o reutilizando ``statuses`` ya leídos por el llamador, sin una segunda lectura). Fail-soft: si el
    estado no se puede leer, neutro «Assessment no disponible» (jamás el veredicto del catálogo)."""
    entries = list(entries)
    try:
        if statuses is None:                            # HCA-4/6D C1: con una publicación activándose NO se lee el pool ni se espera la compuerta (15 s):
            from core import publication_gate           # el listado degrada al instante al mismo neutro de siempre (la guarda de lectura real se conserva)
            publication_gate.check(svc.catalog_dir(), wait=0)
        statuses = statuses if statuses is not None else svc.statuses_for_entries(entries)
        return {e.entry_id: tile_grade(statuses[e.entry_id]) for e in entries}
    except Exception as exc:                            # noqa: BLE001 — la lista del Catálogo no debe depender del assessment
        if type(exc).__name__ == "PublicationInProgress":
            svc.log.info("assessment: grado de tiles diferido (publicación en activación)")
        else:
            svc.log.exception("assessment: no se pudo calcular el grado de las tiles")
        return {e.entry_id: {"tone": NEUTRAL, "label": "Assessment no disponible", "freshness": None, "has_judgment": False, "findings": [], "findings_summary": None} for e in entries}


# ── Clasificación de dominio (presentación de la SUGERENCIA persistida; hermana del Juicio, sin grado ni color propios) ──
_DC_HEADLINE = {"SUGGEST_RECLASSIFICATION": "La evidencia disponible sugiere una clasificación más específica.",
                "ALIGNED": "El dominio actual es consistente con la evidencia disponible.",
                "UNDETERMINED": "No hay evidencia suficiente para recomendar otro dominio."}
_DC_REASON = {"CONFLICTING_CANDIDATES": "La evidencia respalda más de un dominio existente por igual; no se recomienda ninguno.",
              "CURRENT_DOMAIN_NO_EVIDENCE": "El dominio actual no tiene respaldo ni contradicción en la evidencia disponible; no se recomienda otro dominio."}
_DC_CONFIDENCE = {"HIGH": "Alta", "MEDIUM": "Media", "LOW": "Baja"}
_DC_TYPE = {"EXISTING_DOMAIN": "Dominio existente del cliente", "NEW_DOMAIN_CANDIDATE": "Dominio nuevo, derivado del vocabulario observado"}
_DC_FAMILY = {"ROOT": "Objeto raíz", "CLOSURE": "Vocabulario repetido en el cierre", "ROOT+CLOSURE": "Objeto raíz y vocabulario repetido en el cierre"}


def domain_classification_view(dc: dict | None) -> dict | None:
    """View-model de la Clasificación de dominio. SOLO presentación: no decide ni recalcula; es una SUGERENCIA (no mueve ni modifica nada)."""
    if not dc:
        return None
    status = dc.get("classification_status")
    cur = dc.get("current_domain") or "Sin dominio"
    sug = dc.get("suggested_domain")
    conf = _DC_CONFIDENCE.get(dc.get("confidence") or "", "—")
    headline = _DC_HEADLINE.get(status, _DC_HEADLINE["UNDETERMINED"])
    if status == "UNDETERMINED" and dc.get("reason") in _DC_REASON:
        headline = _DC_REASON[dc["reason"]]
    rows = [("Dominio actual", cur)]
    if sug:
        rows.append(("Sugerencia", sug))
        rows.append(("Tipo de sugerencia", _DC_TYPE.get(dc.get("suggestion_type") or "", "")))
    rows.append(("Confianza", conf))
    summary = (f"Sugerencia: {sug} · confianza {conf.lower()}" if status == "SUGGEST_RECLASSIFICATION" and sug
               else (f"Alineado con «{cur}»" if status == "ALIGNED" else "Sin recomendación"))
    return {"status": status, "headline": headline, "summary": summary, "rows": [{"label": a, "value": b} for a, b in rows if b],
            "evidence": ([{"term": e["term"], "family": _DC_FAMILY.get(e["family"], e["family"]), "artifacts": e["artifacts"]} for e in dc.get("evidence") or []]
                         if status == "SUGGEST_RECLASSIFICATION" else []),     # ALIGNED / UNDETERMINED: presentación compacta (el sustento solo acompaña una sugerencia)
            "alternatives": list(dc.get("alternatives") or []), "suggested": bool(sug) and status == "SUGGEST_RECLASSIFICATION",
            "note": "Es una sugerencia: no mueve el modelo ni modifica el catálogo."}


# ── Clasificación de NEGOCIO v2 (línea de negocio + dominio): evoluciona la presentación de la clasificación de dominio; sin grado ni color propios ──
_BC_HEADLINE = {"CLASSIFIED": "La evidencia canónica respalda esta línea de negocio con varias familias de evidencia independientes.",
                "SUGGESTED": "La evidencia disponible sugiere esta línea de negocio, pero sin corroboración independiente suficiente: queda como sugerencia.",
                "CROSS_LINE_CONFLICT": "La evidencia respalda más de una línea de negocio por igual; no se recomienda ninguna.",
                "INSUFFICIENT_BUSINESS_EVIDENCE": "No hay evidencia suficiente para determinar la línea de negocio."}
_BC_FAMILY = {"ROOT": "Objeto raíz", "LINEAGE": "Linaje del cierre", "SOURCE": "Fuentes del origen"}
_BC_SOURCE_STATE = {"MANUAL": "Manual", "CLASSIFIED": "Clasificación automática", "SUGGESTED": "Sugerida", "UNDETERMINED": "Sin determinar"}


def business_classification_view(bc: dict | None, dc_view: dict | None, manual_lob: str | None = None) -> dict | None:
    """View-model de la Clasificación de negocio (v2) sobre la MISMA estructura que la de dominio (mismo bloque de Assessment [04]). SOLO presentación: no
    decide ni recalcula; es una SUGERENCIA salvo asignación manual. Sin v2 (sobre histórico) devuelve la vista de dominio v1 tal cual (nunca la presenta como v2)."""
    if not bc:
        return dc_view
    from tools.catalog import business_classification as BC
    eff = BC.effective_classification(bc, manual_lob)
    lob = (bc.get("line_of_business") or {}).get("label")
    dom = bc.get("domain") or {}
    conf = _DC_CONFIDENCE.get(bc.get("confidence") or "", "—")
    state_key = "MANUAL" if eff["source"] == "MANUAL" else bc.get("status")
    rows = [("Línea de negocio", BC.lob_label(manual_lob) if eff["source"] == "MANUAL" else (lob or "Sin determinar"))]
    if dom.get("label"):
        rows.append(("Dominio", f"{dom['label']} ({'actual' if dom.get('origin') == 'CURRENT' else 'sugerido'})"))
    cur = (bc.get("domain_classification") or {}).get("current_domain")
    if cur and cur != dom.get("label"):
        rows.append(("Dominio actual", cur))
    rows += [("Confianza", conf), ("Estado", _BC_SOURCE_STATE.get(state_key, "Sin determinar")),
             ("Agrupación efectiva", eff["label"] or "Sin clasificar")]
    if eff.get("automatic_alignment") == "DISAGREES":
        rows.append(("Clasificación automática", f"{lob or '—'} (difiere de la asignación manual)"))
    elif bc.get("alignment") == "DISAGREES":
        rows.append(("Dominio actual del cliente", "su vocabulario sugiere otra línea de negocio"))
    summary = (f"{rows[0][1]} · confianza {conf.lower()}" if lob or eff["source"] == "MANUAL" else "Sin determinar")
    headline = _BC_HEADLINE["CLASSIFIED" if bc.get("status") == "CLASSIFIED" else "SUGGESTED"] if lob else _BC_HEADLINE.get(bc.get("reason_code"), _BC_HEADLINE["INSUFFICIENT_BUSINESS_EVIDENCE"])
    return {"status": bc.get("status"), "headline": headline, "summary": summary, "rows": [{"label": a, "value": b} for a, b in rows if b],
            "evidence": [{"term": e["signal"], "family": _BC_FAMILY.get(e["family"], e["family"]), "artifacts": e["artifacts"]} for e in bc.get("evidence") or []],
            "alternatives": [c["label"] for c in bc.get("competing") or [] if c.get("label")], "suggested": bc.get("status") in ("SUGGESTED", "CLASSIFIED") and eff["source"] != "MANUAL",
            "note": "Es una clasificación derivada de la evidencia local: no mueve el modelo ni modifica el catálogo.", "contract_version": bc.get("contract_version")}


# BEGIN judgment-presentation (Gate 8D.2) — taxonomía AUTORIZADA del Juicio metodológico (BUENA/ADECUADA/PARCIAL/No determinable).
# ═══════════════════════════ Juicio metodológico (presentación del resultado DETERMINISTA persistido) ═══════════════════════════
# Mapeo SOLO de presentación: traduce el resultado ya decidido por el motor canónico a copy en español. NO decide nivel,
# NO recalcula, NO codifica lógica de calidad (sin puntaje/banda/madurez). El Juicio llega PERSISTIDO en ``status.judgment``.
_JDG_LEVEL_LABEL = {"BUENA": "Buena", "ADECUADA": "Adecuada", "PARCIAL": "Parcial", "PLENA": "Plena"}
# El TONO (color) del nivel sale del mapeo canónico ÚNICO del Hub (`status_tone`), el MISMO que usa el veredicto del Catálogo:
# 'Buena' es verde en todos lados (por valencia, no por rango). No hay mapa de color propio del Juicio.
# Copy conciso, orientado al usuario (sin terminología de implementación). Por nivel cuando aporta; genérico si no.
# Copy orientada al producto: conclusión INTERPRETATIVA ("qué muestra la evidencia"), constructiva y progresiva, nunca
# punitiva. Es el cierre editorial de la sección (punch del Hub), después de los contratos y la evidencia.
_JDG_LEVEL_HEADLINE = {
    "BUENA": "El modelo adopta de forma consistente los cuatro contratos metodológicos.",
    "ADECUADA": "El modelo adopta los cuatro contratos metodológicos de forma adecuada, con oportunidades puntuales de mejora.",
    "PARCIAL": "La adopción es parcial: hay señales favorables, pero quedan aspectos por resolver.",
}
_JDG_GENERIC_HEADLINE = "El modelo muestra su adopción metodológica en los cuatro contratos."
_JDG_ND_HEADLINE = "No fue posible determinar la adopción metodológica con la evidencia disponible."
# LVL-06: la evidencia es evaluable pero no hay evidencia afirmativa suficiente en alguna dimensión (≠ evidencia insuficiente). Estados/causas estables de ``not_determinable_detail``.
_JDG_ND_STATE_TEXT = {"NO_STRENGTH": "Evaluado: falta evidencia que confirme una fortaleza", "INSUFFICIENT_EVIDENCE": "Evidencia insuficiente"}
_JDG_ND_CAUSE = {
    "NO_SOURCE_CONTACT_OBSERVED": "no se observó contacto con la fuente",
    "SOURCE_CONTRACT_CLASS_UNDETERMINED": "no se pudo determinar qué tipo de contrato representa esta fuente",
    "SOURCE_CONTACT_NOT_ALL_GOVERNED": "no todo contacto con la fuente pasa por un contrato gobernado",
    "NO_HARMONIZATION_BOUNDARY_OBSERVED": "no se observó una frontera de armonización",
    "HARMONIZATION_MAPPING_NOT_OBSERVABLE": "el mapeo de la armonización no es observable",
    "HARMONIZATION_NOT_A_LEGITIMATE_REUSABLE_BOUNDARY": "la armonización no es una frontera técnica reutilizable legítima",
    "HARMONIZATION_CANDIDATE_CHARACTER_NOT_DETERMINABLE": "no se puede determinar el carácter de un candidato de armonización (sus etiquetas o su mapeo no son observables)",
    "NO_PRODUCT_NODE_OBSERVED": "no se observó un nodo de producto",
    "PRODUCT_DOES_NOT_COMPOSE_RESOLVED_CONTRACTS": "el producto no compone contratos ya resueltos",
    "PUBLISHED_LINEAGE_INCOMPLETE": "el linaje de los campos publicados está incompleto",
    "UNRESOLVED_VOCABULARY_REACHES_THE_CONSUMER": "vocabulario sin resolver llega al consumidor",
    "NO_AFFIRMATIVE_PUBLISHED_FAMILY": "el contrato publicado no acredita evidencia afirmativa propia",
    "PUBLISHED_CONTRACT_SUBSTANCE_NOT_ESTABLISHED": "el contrato publicado no acredita sustancia de consumo (medidas con identidad de negocio, sin nombres técnicos de columna)",
    "NO_AFFIRMATIVE_EVIDENCE": "sin evidencia afirmativa",
}
# T2 — EXPLICACIÓN COMPLEMENTARIA de «No determinable». El valor oficial sigue siendo «No determinable» (nunca un nivel alternativo): estos textos salen SOLO del código de
# motivo, la regla de nivel y el detalle estructurado que el Juicio ya persiste (``not_determinable_reason`` / ``level_rule`` / ``not_determinable_detail`` / ``contracts_not_evaluable`` /
# ``reasons`` / ``review_candidates``); ni inferencias del LLM ni heurísticas de presentación. Una causa distinta, un texto distinto.
ND_SUFFICIENT_NO_STRENGTH = "SUFFICIENT_EVIDENCE_NO_STRENGTH"
ND_INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
ND_PARTIAL_EVIDENCE = "PARTIALLY_INSUFFICIENT_EVIDENCE"
ND_NO_STRENGTH_UNDETAILED = "NO_AFFIRMATIVE_EVIDENCE_UNDETAILED"
ND_CONTRACT_NOT_EVALUABLE = "CONTRACT_NOT_EVALUABLE"
ND_SOURCE_CLASS_CRITICAL = "EXTERNAL_SOURCE_CLASS_UNDETERMINED"
ND_NOT_JUDGEABLE = "ASSESSMENT_NOT_JUDGEABLE"
ND_EVIDENCE_V3_REQUIRED = "CANONICAL_EVIDENCE_V3_REQUIRED"
ND_UNSPECIFIED = "UNSPECIFIED"
_JDG_ND_LABEL = {
    ND_SUFFICIENT_NO_STRENGTH: "Sin desvíos ni debilidades relevantes · fortaleza no establecida",
    ND_INSUFFICIENT_EVIDENCE: "Evidencia insuficiente",
    ND_PARTIAL_EVIDENCE: "Evidencia insuficiente en parte de los contratos",
    ND_NO_STRENGTH_UNDETAILED: "Falta evidencia afirmativa de fortaleza",
    ND_CONTRACT_NOT_EVALUABLE: "Contrato no evaluable",
    ND_SOURCE_CLASS_CRITICAL: "Clase de la fuente externa sin determinar",
    ND_NOT_JUDGEABLE: "Assessment aún no juzgable",
    ND_EVIDENCE_V3_REQUIRED: "Evidencia canónica desactualizada",
    ND_UNSPECIFIED: "No determinable",
}
_JDG_DIMENSIONS = (("SOURCE_INGESTION", "Ingesta"), ("HARMONIZATION", "Armonización"),
                   ("PROPAGATION", "Propagación"), ("PUBLISHED_CONTRACT", "Contrato publicado"))
_JDG_CLASSIFICATION = {"MATERIAL_DEVIATION": "Desvío material", "RELEVANT_WEAKNESS": "Debilidad relevante",
                       "LOCAL_WEAKNESS": "Debilidad local", "POSITIVE_EVIDENCE": "Evidencia positiva"}
_JDG_STATEMENT = {
    "har.legitimate_reusable_boundary_over_governed_contract": "Capa de armonización 1:1 legítima y reutilizable sobre un contrato gobernado",
    "har.reusable_semantic_enrichment": "Enriquecimiento semántico reutilizable que se consume en las capas siguientes",
    "pro.product_composes_resolved_contracts": "El producto compone contratos ya resueltos (no reintegra la fuente)",
    "pub.semantically_intentional_consumer_contract": "Contrato publicado intencional y autónomo para el consumidor",
    "src.governed_acquisition_explicit": "Adquisición de la fuente gobernada en todo contacto con el origen",
    "src.explicit_incremental_acquisition_observed": "Carga incremental explícita observada en la adquisición",
    "pro.product_node_reperforms_integration": "Un nodo de producto reintegra la fuente o rearma la armonización",
    "lek.unrestored_responsibility_leakage": "Una responsabilidad que debía resolverse en una capa anterior se trasladó hasta el consumidor",
    "har.technical_projection_with_downstream_semantic_consequence": "Proyección técnica que traslada vocabulario no armonizado al consumidor",
    "har.fragmented_layers_with_undeclared_roles": "La armonización quedó repartida en varias capas, sin un rol declarado para cada una",
    "lek.unrestored_raw_vocabulary_reaches_published_without_contract_centrality": "El vocabulario técnico de la fuente llega sin transformarse al contrato publicado, sin un contrato que lo centralice",
    "src.physical_boundary_bypassed_and_compensated_downstream": "La frontera física de la fuente cruda se evitó y se compensó en capas posteriores",
    "pro.branch_alignment_completed_at_product": "Alineación de ramas completada recién en el producto",
    "src.physical_reach_without_bypass_and_compensation": "Acceso a tabla física cruda (sin bypass ni compensación material)",
    "pro.source_responsibility_displaced_with_produced_consequence": "El acceso a una tabla física cruda se resuelve en vistas de modelado —con filtrado e integración antes de normalizar— y de ahí salen medidas o claves que se publican",
}
_JDG_CONTRACT_STATE_TEXT = {"positive": "Evidencia positiva", "attention": "Requiere atención", "neutral": "Sin señal específica"}
# Estado del contrato → tono canónico del Hub (valencia: positivo / atención / neutro); sin mapa de color propio.
_CONTRACT_TONE = {"positive": POSITIVE, "attention": ATTENTION, "neutral": NEUTRAL}


def _plural_es(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def nd_explanation(judgment: dict | None) -> dict | None:
    """T2: ¿POR QUÉ el Juicio no llegó a un nivel? ``None`` si hay nivel (o no hay Juicio). Complementaria: el valor oficial sigue siendo «No determinable».

    Devuelve ``{cause, label, text, dimensions: [{dimension, state_text, cause_text}], reason_code, level_rule}``. Causas (cada una con su propio texto):
      · SUFFICIENT_EVIDENCE_NO_STRENGTH — LVL-06 y TODAS las dimensiones sin fortaleza se evaluaron (``NO_STRENGTH``): no hay desvíos ni debilidades relevantes; falta evidencia AFIRMATIVA de fortaleza.
      · INSUFFICIENT_EVIDENCE / PARTIALLY_INSUFFICIENT_EVIDENCE — LVL-06 con dimensiones ``INSUFFICIENT_EVIDENCE`` (todas / solo algunas): falta evidencia para poder afirmar.
      · NO_AFFIRMATIVE_EVIDENCE_UNDETAILED — LVL-06 de un Juicio persistido SIN detalle: no se puede decir si la evidencia alcanzaba; no se afirma nada que el Juicio no registró.
      · CONTRACT_NOT_EVALUABLE (LVL-01) · EXTERNAL_SOURCE_CLASS_UNDETERMINED (LVL-05) · ASSESSMENT_NOT_JUDGEABLE / CANONICAL_EVIDENCE_V3_REQUIRED (sin Juicio emitido)."""
    if not judgment or (judgment.get("status") == "DETERMINED" and judgment.get("level") is not None):
        return None
    code = judgment.get("not_determinable_reason") or ""
    rule = judgment.get("level_rule")
    detail = judgment.get("not_determinable_detail") or {}
    missing = [d for d in detail.get("missing_strength_dimensions") or [] if isinstance(d, dict)]

    def _dim(d: dict) -> dict:
        return {"dimension": _DIM_LABEL.get(d.get("dimension") or "", d.get("dimension") or ""), "state_text": _JDG_ND_STATE_TEXT.get(d.get("state") or "", ""),
                "cause_text": _JDG_ND_CAUSE.get(d.get("cause") or "", ""), "cause": d.get("cause"), "unmet_conditions": list(d.get("unmet_conditions") or [])}

    def names(ds: list[dict]) -> str:
        return ", ".join(_DIM_LABEL.get(d.get("dimension") or "", d.get("dimension") or "") for d in ds)

    dims: list[dict] = []
    if code == "INSUFFICIENT_AFFIRMATIVE_EVIDENCE" and missing:
        insuf = [d for d in missing if d.get("state") == "INSUFFICIENT_EVIDENCE"]
        nostr = [d for d in missing if d.get("state") != "INSUFFICIENT_EVIDENCE"]
        dims = [_dim(d) for d in missing]
        if not insuf:
            cause = ND_SUFFICIENT_NO_STRENGTH
            local = sum(1 for r in judgment.get("reasons") or [] if r.get("classification") == "LOCAL_WEAKNESS" and r.get("state") not in C.REMOVING_STATES)
            lead = ("Sin desvíos materiales ni debilidades relevantes" if not local else
                    f"Sin desvíos materiales ni debilidades relevantes ({local} {_plural_es(local, 'debilidad local sin efecto', 'debilidades locales sin efecto')} en el nivel)")
            text = f"{lead}; fortaleza no establecida en: {names(nostr)}. La evidencia alcanzó para evaluar; falta evidencia que confirme una fortaleza."
        elif not nostr:
            cause = ND_INSUFFICIENT_EVIDENCE
            text = f"Evidencia insuficiente para afirmar en: {names(insuf)}. Mientras falte esa evidencia no se puede determinar un nivel."
        else:
            cause = ND_PARTIAL_EVIDENCE
            text = f"Evidencia insuficiente para afirmar en: {names(insuf)}; fortaleza no establecida (evidencia suficiente) en: {names(nostr)}."
    elif code == "INSUFFICIENT_AFFIRMATIVE_EVIDENCE":
        cause = ND_NO_STRENGTH_UNDETAILED
        text = "No hay evidencia afirmativa suficiente en al menos un contrato; este Juicio no detalla en cuáles ni si la evidencia disponible alcanzaba."
    elif code == "CONTRACT_NOT_EVALUABLE":
        cause = ND_CONTRACT_NOT_EVALUABLE
        ne = [_DIM_LABEL.get(d, d) for d in judgment.get("contracts_not_evaluable") or []]
        text = (f"No se pudo evaluar {_plural_es(len(ne), 'el contrato', 'los contratos')}: {', '.join(ne)}; sin esa evaluación no hay nivel." if ne
                else "Al menos un contrato metodológico no pudo evaluarse; sin esa evaluación no hay nivel.")
    elif code == "EXTERNAL_SOURCE_CONTRACT_DECISION_CRITICAL":
        cause = ND_SOURCE_CLASS_CRITICAL
        arts = sorted({a for r in judgment.get("review_candidates") or [] if r.get("rule_id") == "SRC-REV-01" for a in r.get("affected_artifacts") or []})
        scope = (f"Hay {len(arts)} {_plural_es(len(arts), 'fuente externa', 'fuentes externas')} sin clase de contrato determinada (cruda o gobernada)" if arts
                 else "Hay fuentes externas sin clase de contrato determinada (cruda o gobernada)")
        text = (f"{scope}; el vocabulario de al menos una llega sin cambios al contrato publicado, por lo que esa clase decide cómo se lee. "
                "Mientras no se resuelva no se puede determinar un nivel.")
    elif code == "ASSESSMENT_NOT_JUDGEABLE":
        cause, text = ND_NOT_JUDGEABLE, "El Assessment todavía no está en un estado que permita juzgarlo; no se emitió un Juicio."
    elif code == "CANONICAL_EVIDENCE_V3_REQUIRED":
        cause, text = ND_EVIDENCE_V3_REQUIRED, "El Assessment no tiene la evidencia canónica v3 que el Juicio requiere; hay que regenerarlo con la versión vigente para poder juzgarlo."
    else:
        cause, text = ND_UNSPECIFIED, "El Juicio no llegó a un nivel" + (f" (motivo registrado: {code})." if code else ".")
    facts = [{"text": text, "ref": f"judgment:not_determinable_reason/{code}" if code else "judgment:level_rule"}]
    facts += [{"text": f"{d['dimension']}: {d['state_text'] or 'sin fortaleza'} — {d['cause_text']}", "ref": f"judgment:not_determinable_detail/{d.get('cause')}"} for d in dims if d.get("cause_text")]
    if code == "EXTERNAL_SOURCE_CONTRACT_DECISION_CRITICAL" and arts:
        facts.append({"text": "Fuentes externas sin clase de contrato determinada: " + ", ".join(arts) + ".", "ref": "judgment:review_candidates/SRC-REV-01"})
    hypotheses = [{"text": _WWC_HYPOTHESIS[w["change_key"]], "verified": False} for w in judgment.get("what_would_change_the_judgment") or () if w.get("change_key") in _WWC_HYPOTHESIS]
    causes = [d.get("cause") for d in dims] if dims else [code]
    actions, seen = [], set()
    for c in causes:
        a = _ND_RESOLUTION_BY_CAUSE.get(c or "")
        if a and a not in seen:
            seen.add(a)
            actions.append({"responsible": a[0], "text": a[1], "cause": c})
    for d in dims:
        a = _ND_RESOLUTION_BY_CAUSE.get(d.get("cause") or "")
        d["action_text"], d["responsible_role"] = (a[1], a[0]) if a else (None, None)
    return {"cause": cause, "label": _JDG_ND_LABEL[cause], "text": text, "dimensions": dims, "reason_code": code or None, "level_rule": rule,
            "facts": facts, "hypotheses": hypotheses, "actions": actions, "decisive_evidence": []}


# Acción de resolución por causa (presentación): (responsable, acción concreta). Nunca promete un nivel: dice qué evidencia o qué trabajo resolvería la causa.
_ND_RESOLUTION_BY_CAUSE = {
    "EXTERNAL_SOURCE_CONTRACT_DECISION_CRITICAL": ("Arquitecto / APP_OWNER", "Determinar con evidencia de curaduría si cada fuente decisiva es un contrato gobernado o una carga cruda —ratificar solo si hay un contrato gobernado documentado. Si no, resolver el vocabulario de esos campos en una frontera de armonización antes de publicarlos."),
    "SOURCE_CONTRACT_CLASS_UNDETERMINED": ("Arquitecto / APP_OWNER", "Determinar con evidencia la clase de contrato de las fuentes indicadas (cruda o gobernada)."),
    "SOURCE_CONTACT_NOT_ALL_GOVERNED": ("Arquitecto", "Evaluar un contrato gobernado (CDS / ODP) para los contactos con la fuente que no lo son."),
    "NO_SOURCE_CONTACT_OBSERVED": ("Arquitecto", "Completar la evidencia de contacto con la fuente (extracción)."),
    "NO_HARMONIZATION_BOUNDARY_OBSERVED": ("Modelador", "Declarar o introducir una frontera de armonización entre la fuente y el producto cuando el producto la necesite."),
    "HARMONIZATION_NOT_A_LEGITIMATE_REUSABLE_BOUNDARY": ("Modelador", "Convertir la armonización en una frontera reutilizable con rol declarado, sobre fuentes ya resueltas."),
    "HARMONIZATION_MAPPING_NOT_OBSERVABLE": ("Arquitecto", "Completar la evidencia de mapeo de la armonización."),
    "HARMONIZATION_CANDIDATE_CHARACTER_NOT_DETERMINABLE": ("Arquitecto", "Completar la evidencia (etiquetas / mapeo) del candidato de armonización."),
    "PRODUCT_DOES_NOT_COMPOSE_RESOLVED_CONTRACTS": ("—", "Depende de Armonización: se resuelve al resolver esa dimensión (sin acción propia)."),
    "NO_PRODUCT_NODE_OBSERVED": ("Arquitecto", "Completar la evidencia del nodo de producto."),
    "PUBLISHED_LINEAGE_INCOMPLETE": ("Arquitecto", "Completar la extracción del linaje de los campos publicados."),
    "UNRESOLVED_VOCABULARY_REACHES_THE_CONSUMER": ("Modelador", "Renombrar en una frontera de armonización los campos indicados antes de publicarlos."),
    "NO_AFFIRMATIVE_PUBLISHED_FAMILY": ("Modelador", "Enriquecer el contrato publicado (etiquetas propias, asociaciones de negocio)."),
    "PUBLISHED_CONTRACT_SUBSTANCE_NOT_ESTABLISHED": ("Modelador", "Poner nombres de negocio a las medidas y no publicar los nombres de columna de la fuente."),
    "CONTRACT_NOT_EVALUABLE": ("Arquitecto", "Completar la evidencia de los contratos no evaluables."),
}
# Hipótesis (NO verificadas) solo cuando el motor las registró en ``what_would_change_the_judgment``.
_WWC_HYPOTHESIS = {
    "RESOLVE_THE_UNDETERMINED_EXTERNAL_SOURCE_CONTRACT_CLASSIFICATION": "Si se determinara la clase de esas fuentes (cruda o gobernada), se resolvería la indeterminación; el nivel final dependería del resto de la evidencia y todavía no se calculó.",
    "ESTABLISH_EVIDENCE_FOR_UNEVALUABLE_CONTRACTS_OR_AFFIRMATIVE_STRENGTHS": "Con esta información podría completarse la evaluación, pero todavía no es posible determinar el nivel resultante.",
}
_NAMING_GATE_TEXT = {
    "PASS": "La convención de nombres gobernable no limita el nivel",
    "BLOCK": "Divergencia de nombres acreditada sobre artefactos del modelador",
    "NOT_ACCREDITED": "La responsabilidad sobre los nombres no pudo acreditarse",
}
_MATERIAL_STATE_TEXT = {"ACCREDITED": "Desvío acreditado", "NOT_OBSERVED": "No observado", "NOT_EVALUABLE_COVERAGE": "No evaluable por cobertura"}
_MATERIAL_FAILED_TEXT = {"M2": "la responsabilidad de la fuente se resuelve en una vista de una sola fuente, antes de integrarla con otras", "M3": "no se observó una vista de modelado que compense el acceso crudo",
                         "M4": "la compensación no produce medidas ni claves del contrato publicado", "M5a": "la compensación no filtra registros de la fuente",
                         "M5b": "no se integra con otras fuentes antes de normalizar", "COVERAGE": "falta evidencia de expresiones, o el linaje publicado está incompleto"}


def naming_gate_view(judgment: dict | None) -> dict | None:
    """Diagnóstico de naming del Juicio v5 (siempre visible; SOLO puede limitar un BUENA). Distingue «incumple» (BLOCK) de «no acreditado» (NOT_ACCREDITED).

    Presentación (NO toca el motor ni el scoring): conclusión en capas (A1), tooltips validados contra el contrato del motor (A2) y, por categoría, la lista de artefactos
    SOLO cuando la evidencia del motor la conserva completa (A3). Conformes/Recuperables/No recuperables son el DESGLOSE de Gobernables (``group='child'``), no poblaciones hermanas."""
    g = (judgment or {}).get("naming_gate")
    if not g:
        return None
    state = g["state"]
    limited = (judgment or {}).get("level_rule") == "LVL-09"
    pct = (lambda x: None if x is None else f"{round(100 * x)}%")
    gov, conf = int(g.get("governed") or 0), int(g.get("conforming") or 0)
    rec = int(g.get("recoverable_by_declared_role") or 0) + int(g.get("recoverable_by_type") or 0)
    nonrec = int(g.get("non_recoverable") or 0)
    excl = int(g.get("excluded_source_derived") or 0) + int(g.get("excluded_system") or 0)
    unk = int(g.get("unknown") or 0)
    ratio_txt, rmax_txt, thr_txt = pct(g.get("ratio_nr")), pct(g.get("ratio_nr_max")), pct(g.get("threshold"))
    nonrec_arts = sorted(g.get("non_recoverable_artifacts") or ())
    rec_arts = sorted(g.get("recoverable_artifacts") or ())
    unk_nonrec = sorted(g.get("unknown_non_recoverable_artifacts") or ())
    # A1 — conclusión → evidencia → cota secundaria; diferenciando BLOCK (incumplimiento acreditado) / NOT_ACCREDITED (responsabilidad no establecida) / PASS.
    if state == "BLOCK":
        headline = ("La convención de nombres impide calificar este modelo como BUENA." if limited
                    else "Se verificó que artefactos del modelador no cumplen la convención de nombres.")
        detail = (f"De los {gov} artefactos gobernables (los que nombra el modelador), {nonrec}"
                  + (f" ({ratio_txt})" if ratio_txt else "") + " no cumplen la convención y no pueden justificarse por su rol o tipo."
                  + (f" El máximo admitido para alcanzar BUENA es {thr_txt}." if thr_txt else ""))
    elif state == "NOT_ACCREDITED":
        headline = ("No se pudo determinar la responsabilidad sobre los nombres, por eso el modelo no alcanza BUENA (no se afirma un incumplimiento)." if limited
                    else "No se pudo determinar la responsabilidad sobre los nombres (no se afirma un incumplimiento).")
        detail = ("El resultado depende de artefactos cuya responsabilidad no se pudo determinar. Sin una base suficiente, no se puede afirmar cumplimiento ni incumplimiento."
                  + (f" El máximo admitido para alcanzar BUENA es {thr_txt}." if thr_txt else ""))
    else:
        headline = "La convención de nombres no impide calificar este modelo como BUENA."
        detail = (f"De los {gov} artefactos gobernables, los que no cumplen la convención y no pueden justificarse quedan por debajo del máximo admitido"
                  + (f" ({thr_txt})." if thr_txt else "."))
    # El escenario de cota superior ya NO va como línea fija bajo la tabla: se ofrece como tooltip discreto en «Identidad no establecida».
    # Solo cuando esos artefactos (responsabilidad indeterminada, no recuperables) moverían el resultado respecto del porcentaje acreditado.
    u_n = len(unk_nonrec)
    unknown_scenario = (f" Si también consideramos los {u_n} artefactos cuya responsabilidad no se pudo determinar, el incumplimiento podría llegar al {rmax_txt}."
                        if (rmax_txt and rmax_txt != ratio_txt and u_n) else "")
    full = (lambda lst, n: list(lst) if len(lst) == n else None)   # lista clickeable SOLO si está completa para esa categoría; si no, se presenta honestamente sin detalle
    counts = [
        {"key": "governed", "label": "Gobernables", "value": gov, "group": "head", "artifacts": None,
         "tip": "Artefactos cuyo nombre es responsabilidad de quien desarrolló el modelo. Son la base del cálculo: el porcentaje se mide sobre ellos. Se dividen en conformes, recuperables y no recuperables."},
        {"key": "conforming", "label": "Conformes", "value": conf, "group": "child", "artifacts": None,
         "tip": "Artefactos gobernables cuyo nombre cumple la convención (§28)."},
        {"key": "recoverable", "label": "Recuperables", "value": rec, "group": "child", "artifacts": full(rec_arts, rec),
         "tip": "Artefactos gobernables que no siguen la convención al pie de la letra, pero cuya capa o función puede verificarse por su rol o tipo declarado, sin depender del nombre."},
        {"key": "non_recoverable", "label": "No recuperables", "value": nonrec, "group": "child", "artifacts": full(nonrec_arts, nonrec),
         "tip": "Artefactos gobernables que no cumplen la convención y cuyo nombre no permite identificar de forma confiable su capa o función. Son los que limitan el nivel."},
        {"key": "excluded", "label": "Excluidos por procedencia", "value": excl, "group": "head", "artifacts": None,
         "tip": "Artefactos de origen externo o del sistema (SAP) sobre los que no corresponde exigir la convención del modelador."},
        {"key": "unknown", "label": "Identidad no establecida", "value": unk, "group": "head", "artifacts": full(unk_nonrec, unk),
         "tip": "Artefactos sin evidencia suficiente para establecer quién es responsable de su nombre. No se afirma cumplimiento ni incumplimiento: no cuentan a favor ni en contra." + unknown_scenario},
    ]
    return {"state": state, "state_text": _NAMING_GATE_TEXT.get(state, state), "limited_level": limited,
            "headline": headline, "detail": detail,
            "threshold": thr_txt, "ratio": ratio_txt, "ratio_max": rmax_txt, "counts": counts,
            "non_recoverable": nonrec_arts, "recoverable": rec_arts, "unknown_non_recoverable": unk_nonrec,
            "note": ("Limita el nivel: sin esta compuerta sería Buena." if limited else "Diagnóstico: solo puede limitar un nivel Buena.")}


def material_compensation_view(judgment: dict | None) -> dict | None:
    """Estado del detector conservador PRO-MAT-02 por frontera física cruda (tres estados). «No observado» no significa que el modelo sea metodológicamente correcto."""
    recs = (judgment or {}).get("material_compensation")
    if recs is None:
        return None
    rows = [{"leaf": r.get("leaf"), "state": r.get("state"), "state_text": _MATERIAL_STATE_TEXT.get(r.get("state"), r.get("state")),
             "detail": ("ya cubierto por PRO-MAT-01" if r.get("covered_by") else
                        _MATERIAL_FAILED_TEXT.get(r.get("failed_condition") or "", "") if r.get("state") != "ACCREDITED" else
                        "medidas/claves publicadas producidas: " + ", ".join((r.get("published_witnesses") or [])[:8])),
             "nodes": list(r.get("compensation_nodes") or ())} for r in recs]
    return {"rows": rows, "note": "Detector conservador de desvíos materiales: «No observado» no significa que el modelo sea metodológicamente correcto."}


def _jdg_statement_text(item: dict) -> str:
    return _JDG_STATEMENT.get(item.get("statement_key") or "") or _DIM_LABEL.get(item.get("dimension") or "", "Observación metodológica")


_DIM_LABEL = dict(_JDG_DIMENSIONS)


_PUB_CONDITION_TEXT = {
    "lineage_complete": "linaje publicado completo", "no_vocabulary_leak": "sin vocabulario de una fuente no gobernada que llegue sin transformar al consumidor",
    "field_level_affirmative_family": "evidencia afirmativa a nivel de campo", "measures_published": "medidas publicadas",
    "measures_business_identity": "medidas con nombre de negocio propio (distinto del técnico)", "no_source_column_names": "ningún campo publicado con el nombre de la columna fuente",
}


def nd_responsibles(profile: dict | None, judgment: dict | None) -> dict[str, str]:
    """``{causa de la dimension: texto}`` con los RESPONSABLES concretos de una dimension sin fortaleza, leidos de la MISMA evidencia y con las MISMAS funciones del motor
    (``classify_source``, ``vocabulary_exposure``): hojas de contrato indeterminado y campos publicados cuyo vocabulario llega sin resolver. Solo presentacion: no decide nada."""
    if not profile or not judgment:
        return {}
    from tools.catalog.methodological_judgment import rules as JR
    from tools.catalog.methodological_judgment.profile_access import EXTERNAL_CONTRACT_UNDETERMINED, GOVERNED_SAP_CONTRACT, ProfileEvidence
    policy = "UNDETERMINED"
    try:
        ev = ProfileEvidence(profile)
        records = ev.leaf_class_records
        und = [l for l in ev.source_contact_leaves if ev.classify_source(l, policy) == EXTERNAL_CONTRACT_UNDETERMINED]
        not_gov = [l for l in ev.source_contact_leaves if ev.classify_source(l, policy) not in (None, GOVERNED_SAP_CONTRACT)]
        exposure = JR.vocabulary_exposure(ev, not_gov)
    except Exception:                                    # noqa: BLE001 — la trazabilidad es complementaria: jamás rompe el informe
        return {}
    out: dict[str, str] = {}
    if und:
        def _leaf_text(l: str) -> str:
            r = records.get(l) or {}
            if r.get("contract_class") == "MIXED_BOUNDARY_CLASSES":
                return f"{l} (mezcla fronteras de clase distinta: {', '.join(r.get('boundary_classes') or []) or 'sin detalle'}; entidades {', '.join(r.get('remote_entities') or []) or 'sin entidad remota'})"
            return f"{l} ({r.get('contract_class')}: {', '.join(r.get('remote_entities') or []) or 'sin entidad remota'})"
        out["SOURCE_CONTRACT_CLASS_UNDETERMINED"] = "Fuentes cuya clase de contrato no está resuelta: " + "; ".join(_leaf_text(l) for l in und) + "."
    leaks = [f"{f} ← {leaf}" for leaf, fields in exposure.items() for f in fields]
    if leaks:
        out["UNRESOLVED_VOCABULARY_REACHES_THE_CONSUMER"] = "Campos publicados que heredan sin cambios el vocabulario de una fuente no gobernada: " + ", ".join(leaks) + "."
    return out


def judgment_view(judgment: dict | None) -> dict | None:
    """View-model del Juicio metodológico PERSISTIDO. Solo presentación: lee el resultado ya decidido (status/level,
    razones, fortalezas, motivo de no-determinación) y lo traduce. Devuelve ``None`` si no hay Juicio (estado sin perfil)."""
    if not judgment:
        return None
    status, level = judgment.get("status"), judgment.get("level")
    determined = status == "DETERMINED" and level is not None

    def _rows(items, with_kind=False):
        seen, out = {}, []
        for it in items or []:
            key = (it.get("dimension"), it.get("statement_key"))
            if key in seen:                                                           # misma razón repetida: se suman sus artefactos, no se duplica la fila
                seen[key]["artifacts"] = sorted({*seen[key]["artifacts"], *(str(a) for a in it.get("affected_artifacts") or [])})
                continue
            row = {"dimension": _DIM_LABEL.get(it.get("dimension") or "", it.get("dimension") or ""), "text": _jdg_statement_text(it),
                   "artifacts": sorted({str(a) for a in it.get("affected_artifacts") or []})}
            if with_kind:
                row["kind"] = _JDG_CLASSIFICATION.get(it.get("classification") or "", it.get("classification") or "")
            seen[key] = row
            out.append(row)
        return out

    strengths = _rows(judgment.get("strengths"))
    reasons = _rows(judgment.get("reasons"), with_kind=True)
    strong_dims = {s.get("dimension") for s in judgment.get("strengths") or []}
    weak_dims = {r.get("dimension") for r in judgment.get("reasons") or []}
    contracts = []
    for dim, label in _JDG_DIMENSIONS:
        state = "attention" if dim in weak_dims else ("positive" if dim in strong_dims else "neutral")
        contracts.append({"label": label, "state": state, "state_text": _JDG_CONTRACT_STATE_TEXT[state], "tone": _CONTRACT_TONE[state]})
    nd = nd_explanation(judgment)
    nd_reason = None if determined else (nd["label"] if nd else "No determinable")
    nd_detail = (judgment.get("not_determinable_detail") or {}) if not determined else {}
    nd_missing = [{"dimension": _DIM_LABEL.get(d.get("dimension") or "", d.get("dimension") or ""), "state": d.get("state"),
                   "state_text": _JDG_ND_STATE_TEXT.get(d.get("state") or "", ""), "cause_text": _JDG_ND_CAUSE.get(d.get("cause") or "", "")}
                  for d in nd_detail.get("missing_strength_dimensions") or []]
    headline = (_JDG_LEVEL_HEADLINE.get(level or "") or _JDG_GENERIC_HEADLINE) if determined else (_JDG_ND_HEADLINE + (" " + nd_reason if nd_reason else ""))
    if nd:
        headline = nd["text"]                      # T2: texto propio de la causa real (ver ``nd_explanation``); el nivel oficial sigue siendo «No determinable»
    gate = (judgment.get("naming_gate") or {}).get("state")
    if judgment.get("level_rule") == "LVL-09":
        headline = ("El modelo cumple los cuatro contratos metodológicos evaluados, pero no alcanza BUENA porque presenta incumplimientos en la convención de nombres."
                    if gate == "BLOCK" else
                    "El modelo cumple los cuatro contratos metodológicos evaluados, pero no alcanza BUENA porque no se pudo determinar la responsabilidad sobre la convención de nombres (no se afirma un incumplimiento).")
    return {
        "determined": determined,
        "level": level,
        "level_label": _JDG_LEVEL_LABEL.get(level or "", level) if determined else "No determinable",
        "tone": status_tone(level) if determined else "neutra",
        "headline": headline,
        "nd_missing": nd_missing,
        "nd": nd,
        "nd_evidence_sufficient": nd_detail.get("evidence_sufficient") if nd_missing else None,
        "nd_reason": nd_reason,
        "nd_reason_id": None if determined else judgment.get("not_determinable_reason"),
        "strengths": strengths,
        "reasons": reasons,
        # §5/§6 — las agrupaciones son SOLO presentación: dos granularidades distintas conviven sin inconsistencia.
        # CONTRATOS = 4 (una fila por dimensión metodológica); EVIDENCIAS = ítems deterministas individuales, varios por contrato.
        # Se preserva cada ítem canónico; solo se agrupan por dimensión para que una dimensión repetida no parezca un error.
        "strengths_grouped": _group_by_dimension(strengths),
        "reasons_grouped": _group_by_dimension(reasons),
        "strengths_count": len(strengths),
        "reasons_count": len(reasons),
        "tiles": [{"value": len(strengths), "label": "Evidencias favorables"}, {"value": len(reasons), "label": "Puntos de atención"}],
        "contracts": contracts,
        "ruleset_version": judgment.get("ruleset_version"),
        "schema_version": judgment.get("judgment_schema_version"),
        "naming_gate": naming_gate_view(judgment),
        "material_compensation": material_compensation_view(judgment),
    }


_DIM_ORDER = [label for _, label in _JDG_DIMENSIONS]


def _group_by_dimension(rows: list[dict]) -> list[dict]:
    """Agrupa filas de evidencia por dimensión (label), en el orden canónico de los contratos. Presentación pura: no
    descarta ni fusiona ítems; una dimensión con N ítems queda ``{dimension, count: N, items:[...]}``."""
    buckets: dict[str, list] = {}
    for r in rows:
        buckets.setdefault(r["dimension"], []).append(r)
    ordered = sorted(buckets, key=lambda d: (_DIM_ORDER.index(d) if d in _DIM_ORDER else len(_DIM_ORDER), d))
    # clave ``rows`` (no ``items``): en Jinja ``grp.items`` resolvería al método del dict, no a la lista.
    return [{"dimension": d, "count": len(buckets[d]), "rows": buckets[d]} for d in ordered]
# END judgment-presentation (Gate 8D.2)


# ═══════════════════════════ informe ═══════════════════════════
@dataclass(frozen=True)
class AdhocReport:
    """Contexto de navegación de un informe AD-HOC (sin flujo del Catálogo): a dónde vuelve y dónde se exporta. Sin linaje ni regenerar."""
    back_url: str
    json_url: str
    md_url: str


def _focus_link(entry: Any, pack: str, names: list[str]) -> str | None:
    if entry is None:                                   # informe ad-hoc: sin flujo del Catálogo → sin "Ver en linaje"
        return None
    names = [n for n in dict.fromkeys(names) if n and P.is_artifact_name(n)]
    return flow_url(entry, pack, names) if names else None


_TRUNCATED = re.compile(r"…|\(\+\d+\)")


def _value_rows(values: dict) -> list[dict]:
    """Todos los valores de una ocurrencia tal como los conserva el perfil (sin recortar). La clave se muestra tal cual: su significado no está documentado fuera del motor."""
    rows = []
    for k, v in (values or {}).items():
        if isinstance(v, list) and all(not isinstance(x, (dict, list)) for x in v):
            rows.append({"key": k, "items": [str(x) for x in v], "text": None})
        elif isinstance(v, list):
            rows.append({"key": k, "items": ["; ".join(f"{a}: {b}" for a, b in x.items()) if isinstance(x, dict) else str(x) for x in v], "text": None})
        elif isinstance(v, dict):
            rows.append({"key": k, "items": None, "text": "; ".join(f"{a}: {b}" for a, b in v.items())})
        else:
            rows.append({"key": k, "items": None, "text": P.value_text(v)})
    return rows


def _vocab_detail(o: dict) -> dict:
    """Etiqueta de negocio compartida por varios nombres técnicos: la etiqueta, TODOS los nombres con la forma de cada uno y dónde se observó la coincidencia."""
    v = o.get("values") or {}
    forms = {x.get("field"): [AL.label(f) or f for f in x.get("forms") or []] for x in v.get("forms_by_name") or [] if isinstance(x, dict)}
    return {"kind": "label_group", "label": v.get("label"),
            "names": [{"field": n, "forms": forms.get(n) or []} for n in v.get("technical_names") or []],
            "evidence": [AL.EVIDENCE_TIER_TEXT.get(t, str(t).lower().replace("_", " ")) for t in v.get("evidence_tiers") or []],
            "co_declared_in": list(v.get("co_declared_in") or []), "terminal_model_fields": list(v.get("terminal_model_fields") or []),
            "field_occurrences": v.get("field_occurrences")}


def _scope_note(doc: dict | None, g: dict) -> str | None:
    """Alcance REAL de la evidencia de un hallazgo cuando el perfil solo conserva parte del universo contado (no se completa nada: se dice qué hay)."""
    if g.get("id") != "FIELD_VOCABULARY_MIX" or not doc:
        return None
    naming = next((a for a in doc.get("areas") or [] if a.get("id") == "NAMING"), None) or {}
    total = next((h.get("value") for h in naming.get("highlights") or [] if h.get("id") == "shared_label_groups"), None)
    shown = len(g.get("occurrences") or [])
    if not isinstance(total, int) or total <= shown:
        return None
    return (f"El Assessment detectó {total} etiquetas de negocio compartidas por varios nombres técnicos, pero solo conserva el detalle (etiqueta, nombres y artefactos) de las {shown} que la regla "
            f"marca para revisión: las que aparecen juntas en un mismo artefacto o llegan al modelo analítico terminal. Para las otras {total - shown} solo existe el conteo agregado.")


def _group_view(g: dict, entry: Any, pack: str, doc: dict | None = None) -> dict:
    occurrences = []
    codes_used: set[str] = set()
    for o in g["occurrences"]:
        try:
            text = P.occurrence_text(g["id"], o, plain=True)
        except Exception:                               # noqa: BLE001 — formateo defensivo: nunca rompe el informe
            text = ", ".join(f"{k}={o['values'][k]}" for k in sorted(o.get("values") or {}))
        text, used = AL.relabel(text)                 # los códigos del motor registrados en la línea del hallazgo se leen como etiqueta (el código queda en el glosario del detalle técnico)
        codes_used.update(used)
        detail = None
        if g["id"] == "FIELD_VOCABULARY_MIX":
            detail = _vocab_detail(o)
            text = f"{len(detail['names'])} nombres técnicos comparten esta etiqueta"      # los nombres, sus formas y la evidencia van en el detalle (sin códigos del motor)
        elif _TRUNCATED.search(text):                   # el texto de una línea recortó la lista: el detalle completo queda disponible bajo demanda
            detail = {"kind": "values", "rows": _value_rows(o.get("values"))}
        occurrences.append({"id": o["occurrence_id"], "text": text, "artifacts": list(o["affected_artifacts"]), "detail": detail,
                            "lineage_url": _focus_link(entry, pack, o["affected_artifacts"])})
    state = g.get("evidence_state")
    evidence_limit = None
    if state and state["assessability"] != "ASSESSED":
        evidence_limit = (f"los insumos de la regla están {P.assessability_plural_text(state['assessability'])} "
                          f"({P.reason_text(state['reason'])}); pueden existir más ocurrencias fuera de la evidencia que pudo evaluarse.")
    return {
        "dom_id": f"asr-g-{g['id']}", "id": g["id"], "title": g["title"], "kind": g["kind"], "kind_text": P.finding_kind_text(g["kind"]),
        "area_title": P.area_title(g["area"]), "explanation": g["explanation"], "why_shown": g["why_shown"],
        "question": (g.get("context_required") or {}).get("question") if g["kind"] != "DESCRIPTIVE" else None,
        "legitimate_reasons": g.get("legitimate_reasons") or [], "interpretation_limits": g.get("interpretation_limits") or [],
        "occurrence_count": g["occurrence_count"], "occurrence_unit": g["occurrence_unit"],
        "artifacts": list(g["affected_artifacts"]), "evidence_limit": evidence_limit, "scope_note": _scope_note(doc, g),
        "lineage_url": _focus_link(entry, pack, g["affected_artifacts"]),
        "occurrences": occurrences, "codes": sorted(codes_used),
    }


def _report_title(entry: Any, am: str | None) -> tuple[str | None, str | None]:
    """(descripción, nombre técnico) del título del informe: misma lógica compartida que el heading del detalle del flujo,
    sin el prefijo genérico "Modelo analítico - ". Sin etiqueta confiable la descripción es el nombre técnico."""
    if not am:
        return None, None
    desc, name = catalog_reads.artifact_title(entry, am)
    stripped = _TITLE_PREFIX.sub("", desc).strip()
    return (stripped or desc), name


_LAYER_PREFIX = re.compile(r"^\d?(?:AM|MA)_", re.I)


def readable_model_name(technical: str) -> str:
    """Nombre técnico legible del modelo terminal, sin inventar nada: se quita SOLO el prefijo de capa (``4MA_``/``AM_``), se separa por «_» y por camelCase, y las
    palabras en MAYÚSCULAS se capitalizan (las de ≤2 letras, p. ej. «MP», se conservan). ``4MA_PEDIDOS_ENTREGAS`` → «Pedidos Entregas»."""
    core = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", _LAYER_PREFIX.sub("", technical or ""))
    words = [w if len(w) <= 2 or not w.isupper() else w.capitalize() for w in re.split(r"[_\s]+", core) if w]
    return " ".join(words) or technical


NO_TERMINAL_TITLE = "Flujo sin modelo terminal"          # fallback NEUTRO: solo cuando no hay identidad terminal verificable (el dominio legacy queda como metadato interno)


def model_title(entry: Any, am: str | None) -> tuple[str | None, str | None]:
    """(título, identificador técnico) de un modelo terminal, con prioridad única: 1) nombre de negocio (etiqueta del Catálogo, sin el prefijo genérico) y, si no
    hay, 2) nombre técnico LEGIBLE (``readable_model_name``). Es el resolver que comparten el detalle del Catálogo y el informe de Assessment; el identificador técnico
    se conserva aparte (en el informe se muestra bajo el título). No usa dominio ni agrupación legacy."""
    if not am:
        return None, None
    desc, name = _report_title(entry, am)
    return (desc if desc and desc != name else readable_model_name(am)), am


def terminal_titles(status: svc.AssessmentStatus, entry: Any, doc: dict | None, adhoc: bool = False) -> tuple[str | None, str | None]:
    """(título, identificador técnico) del MODELO TERMINAL del Assessment: el MISMO resolver para el informe y para el encabezado del Catálogo. Prioridad única: nombre de
    negocio del perfil canónico → nombre de negocio del Catálogo → nombre técnico legible; sin modelo terminal, ``NO_TERMINAL_TITLE``. Solo presentación: no lee ni modifica el
    documento canónico más allá de su etiqueta, y nunca usa dominio/agrupación legacy como título."""
    am = status.terminal_am
    canonical = _canonical_label(doc)
    if canonical and am:
        return canonical, am
    if adhoc:
        return None, am
    return model_title(entry, am) if am else (NO_TERMINAL_TITLE, None)


def entry_title(status: svc.AssessmentStatus, entry: Any) -> tuple[str | None, str | None]:
    """(título, identificador técnico) del modelo de una entrada con el estado YA leído: el MISMO resolver que el encabezado del detalle del Catálogo (``header_view``) y el informe
    (``terminal_titles``), para que un listado (p. ej. el del asistente) nombre cada entrada igual que el Catálogo. Nunca usa el dominio legado."""
    return terminal_titles(status, entry, P.display_doc(status.profile) if status.profile is not None else None)


def flow_heading(entry: Any, header: dict | None = None) -> tuple[str, str | None]:
    """(título, identificador técnico) del encabezado del detalle del flujo. Con el header del Assessment usa SU título resuelto (``terminal_titles``: idéntico al del informe);
    sin él (el Assessment no pudo calcularse) resuelve por el Catálogo con el único artefacto de consumo. Sin modelo terminal identificable → ``NO_TERMINAL_TITLE``."""
    if header and "title_desc" in header:
        return header["title_desc"] or NO_TERMINAL_TITLE, header.get("title_id")
    ams = catalog_reads.consumption_artifacts(entry)
    return model_title(entry, ams[0]) if len(ams) == 1 else (NO_TERMINAL_TITLE, None)


def report_title(entry: Any, am: str | None) -> tuple[str | None, str | None]:
    """Título (descripción, nombre técnico) de un activo: misma lógica que el informe individual (API pública para el consolidado)."""
    return _report_title(entry, am)


def percent(value: float | None, decimals: int = 1) -> str:
    """Proporción [0,1] como porcentaje (mismo formato que el informe y el Markdown); None → "n/d".
    ``decimals`` (por defecto 1 = el formato canónico) solo cambia la PRESENTACIÓN: se redondea half-up sobre el texto, nunca el valor."""
    if decimals == 1 or value is None:
        return P.percent_text(value)
    from decimal import ROUND_HALF_UP, Decimal
    q = Decimal(1).scaleb(-decimals)
    text = (Decimal(str(value)) * 100).quantize(q, rounding=ROUND_HALF_UP)
    if text >= 100 and value < 1:                       # nunca «100%» por redondeo si el valor real es menor (0.996 → «99%»)
        text = Decimal(100) - q
    return f"{text}%"


def confidence_label(level: str) -> str:
    """Nivel de confianza en español con mayúscula inicial ("Alta", "Media", "Baja"), igual que la cabecera del flujo."""
    return P.confidence_level_text(level).capitalize()


def plural(n: int, singular: str, plural_form: str | None = None) -> str:
    return P.plural(n, singular, plural_form)


ROOT_TYPE_TEXT = {"analytic-model": "Modelo analítico", "view": "Vista", "local-table": "Tabla local", "remote-table": "Tabla remota"}


def _canonical_label(doc: dict | None) -> str | None:
    """Nombre de negocio del AM terminal en el perfil canónico (``scope.terminal_analytic_model_label``); None en perfiles que no lo traen
    (p. ej. cacheados antes de este campo). Mismo tratamiento de prefijo genérico que el título del Catálogo."""
    sc = (doc or {}).get("scope") or {}
    raw = str(sc.get("root_label") or sc.get("terminal_analytic_model_label") or "").strip()    # root_label (genérico) con respaldo en el campo de AM
    return (_TITLE_PREFIX.sub("", raw).strip() or raw) or None


def _column_title(key: str) -> str:
    return {"name": "Nombre", "count": "Cantidad", **_COLUMN_TEXT}.get(key) or P.row_key_text(key).capitalize()


# Códigos del Copiloto (no de Datasphere) en tablas de hechos → texto para el lector del informe. SOLO presentación: el perfil y el Markdown conservan el código.
_COLUMN_TEXT = {"membership_basis": "Reconocida como vista por", "view_type": "Tipo de vista", "view_type_basis": "Cómo se obtuvo el tipo"}
_CELL_TEXT = {
    "membership_basis": {"FAMILY_DIRECTORY": "Carpeta de vistas del export", "STRUCTURAL_MARKER": "Marcador de vista gráfica o SQL"},
    "view_type": {"GRAPHICAL": "Gráfica", "SQL": "SQL", "UNKNOWN": "Sin clasificar"},
    "view_type_basis": {"STORED": "Informado por la exportación", "DERIVED": "Deducido de la definición"},
}


def _cell_text(key: str, value: Any) -> Any:
    return _CELL_TEXT.get(key, {}).get(value, value) if isinstance(value, str) else value


# Jerarquía de lectura de los hechos descriptivos de cada área (SOLO presentación; no se quita ni se recalcula ningún hecho):
#   `headline` = pocos hechos de síntesis (máx. 3–4) que orientan en un vistazo → tiles KPI compartidos;
#   `groups`   = evidencia de apoyo agrupada por tema → tablas compactas. Los ids son los de los hechos canónicos del JSON.
# Un hecho no listado cae en "Otros hechos" (nunca se pierde); un área sin layout usa sus 3 primeros números como titulares.
FACT_LAYOUT: dict[str, dict] = {
    "ANALYTIC_MODEL": {"headline": ["fields", "measures", "associations"],
                       "groups": [("Composición del modelo", ["derived_fields", "keys", "labelled_fields", "numeric_non_measure_attributes", "numeric_non_measure_fields"]),
                                  ("Cierre semántico", ["semantic_closure"]),
                                  ("Linaje y asociaciones", ["direct_lineage_providers", "association_targets"]),
                                  ("Vistas del cierre (nombre técnico y tipo)", ["view_artifacts"])]},
    "PROPAGATION": {"headline": ["lineage_steps_evaluated", "artifacts_with_derived_fields", "rederived_field_occurrences"], "groups": []},
    "HARMONIZATION": {"headline": ["declared_dimensions", "composition_artifacts", "cross_model_reuse_artifacts"],
                      "groups": [("Reutilización y asociaciones", ["dimensions_with_own_associations", "most_reused_across_models"])]},
    "INGESTION": {"headline": ["boundary_artifacts", "duplicated_remote_entities_in_closure"], "groups": [("Artefactos de frontera", ["boundary_artifacts"])]},
    "NAMING": {"headline": ["section_28_applicable", "section_28_compliant", "section_28_non_compliant"],
               "groups": [("Familias de incumplimiento", ["violation_families"]),
                          ("Procedencia del nombre", ["by_provenance"]),
                          ("Vocabulario de campos", ["field_occurrences", "fields_with_label", "fields_with_label_equal_to_name", "shared_label_groups", "shared_label_numbered_series"]),
                          ("Anclas del nombre en el modelo terminal", ["terminal_model_name_anchors", "terminal_model_remote_source_anchor"])]},
    "SOURCE_EXTRACTION": {"headline": ["remote_artifacts", "connections", "sources_with_filter"], "groups": [("Por estado de la fuente", ["by_source_state"])]},
}


# Ayuda OPCIONAL de los KPI del informe individual (tooltip (i) del Hub; ver `kpi_tile` en assessment_report_macros.html). El significado sale de los
# contratos canónicos del paquete (`profile.COVERAGE_MEANING`, `profile.CONFIDENCE_MEANING`, `summary.context_required`, el estado "abierto — requiere
# contexto" de las revisiones); acá solo se redacta para lectura humana. Cada KPI sin entrada se muestra exactamente como siempre. Nunca un puntaje.
KPI_HELP: dict[str, tuple[str, ...]] = {
    "coverage_strict": (
        "Qué parte de los aspectos metodológicos requeridos para este modelo pudo evaluarse por completo. Los que se evalúan solo en parte no suman, y los que no aplican quedan fuera del cálculo.",
        "Mide cuánto se pudo evaluar, no la calidad del modelo."),
    "confidence": (
        "Qué tan fiable es la evidencia que sí se evaluó (alta, media o baja); manda el componente más débil.",
        "No mide la calidad del modelo y es independiente de la cobertura y de las preguntas aún abiertas."),
    "review_required": (
        "Casos concretos detectados por el análisis que requieren criterio técnico del consultor antes de poder cerrarse. No implican defectos confirmados.",
        "Cuenta ocurrencias y no mide la calidad del modelo."),
    "context_open": (
        "Información que aún debe aportar el equipo del proyecto para completar o interpretar el análisis. Una misma pregunta puede estar relacionada con varios hallazgos.",
        "Cuenta tipos de pregunta, no ocurrencias, y no mide la calidad ni la confianza."),
}


# Ayuda (i) de los indicadores de Propagación y Armonización, por id de hecho (mismo primitivo del Hub que los KPI superiores). Redacción alineada con el
# cálculo canónico: unidades y límites exactos; sin juicio de calidad.
AREA_KPI_HELP: dict[str, tuple[str, ...]] = {
    "lineage_steps_evaluated": (
        "Relaciones proveedor→consumidor cuyo contrato pudo compararse. Cuenta pasos de linaje, no artefactos; una relación puede resultar idéntica o mostrar cambios.",),
    "artifacts_with_derived_fields": (
        "Artefactos intermedios con al menos un campo calculado mediante una expresión visible. Cada artefacto cuenta una vez, aunque derive varios campos.",
        "Sin la query visible, ese aspecto puede quedar parcialmente evaluado: un cero no garantiza ausencia."),
    "rederived_field_occurrences": (
        "Ocurrencias donde un campo derivado vuelve a calcularse, con el mismo nombre técnico, en un artefacto anterior del linaje. Un mismo campo puede generar más de "
        "una ocurrencia. El consultor determina si la repetición es intencional.",),
    "declared_dimensions": (
        "Artefactos del cierre declarados como dimensión por los metadatos del modelo. No se infieren por nombre ni por capa.",),
    "composition_artifacts": (
        "Artefactos que combinan dos o más proveedores directos de linaje. Describe su estructura y no implica por sí solo una desviación metodológica.",),
    "cross_model_reuse_artifacts": (
        "Entre las dimensiones y destinos de asociación evaluados, cuenta los artefactos que también aparecen en otros modelos analíticos del cliente. "
        "No representa todos los artefactos del cierre.",),
}


# Rótulos CORTOS de tiles cuyo texto canónico es largo (pedido del owner); el perfil y el Markdown conservan el rótulo completo y la ayuda (i) lo explica.
HEADLINE_LABEL = {"section_28_applicable": "Evaluados", "section_28_compliant": "Cumplen", "section_28_non_compliant": "Incumplen"}


def _kpi(key: str, label: str, value: Any) -> dict:
    return {"label": label, "value": value, "help": list(KPI_HELP[key])}


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _fact_into(group: dict, h: dict) -> None:
    """Coloca un hecho en su grupo de evidencia según el TIPO de valor: escalares y listas de nombres → tabla de propiedades
    (Hecho | Valor); composiciones, distribuciones y mapas → tabla propia."""
    v, label, bd = h["value"], h["label"], h.get("breakdown") or []
    if _is_number(v) and bd:
        group["tables"].append({"title": label, "columns": ["Concepto", "Cantidad"], "rows": [["Total", v]] + [[AL.cell(b["name"], generic_ok=h["id"] == "by_provenance"), b["count"]] for b in bd]})
    elif _is_number(v):
        group["properties"].append({"label": label, "value": v, "names": None})
    elif isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
        keys = sorted(dict.fromkeys(k for r in v for k in r), key=lambda k: k != "name")
        group["tables"].append({"title": label, "columns": [_column_title(k) for k in keys],
                                "rows": [[(P.percent_text(r[k]) if k == "share" and k in r else (AL.cell(r.get(k, ""), generic_ok=h["id"] == "by_provenance") if k == "name" else _cell_text(k, r.get(k, "")))) for k in keys] for r in v]})   # `share` = proporción 0–1
    elif isinstance(v, dict):
        group["tables"].append({"title": label, "columns": ["Concepto", "Valor"], "rows": [[P.row_key_text(k).capitalize(), x] for k, x in v.items()]})
    elif isinstance(v, list):
        group["properties"].append({"label": label, "value": None, "names": [str(x) for x in v]})
    else:
        group["properties"].append({"label": label, "value": None, "names": [P.value_text(v)]})


def _facts_view(area_id: str, highlights: list[dict], extras: dict | None = None) -> dict:
    """Hechos descriptivos de un área en dos niveles de lectura: ``headline`` (tiles KPI de síntesis) y ``groups`` (evidencia de apoyo). La población de vistas
    de vistas del cierre (``views_in_closure`` / ``view_type_distribution``) NO se muestra en el área: es transversal y vive en el resumen de la sección
    (``closure_views``); en el área solo queda el detalle por artefacto (``view_artifacts``)."""
    extras = extras or {}
    hidden = set(extras.get("hide") or set()) | ({"violation_families"} if extras.get("naming") else set())     # las familias se muestran en el bloque propio (con sus artefactos)
    
    highlights = [h for h in highlights if h["id"] not in hidden]                     # indicadores de federación sin artefactos remotos / sin evidencia evaluada: no se muestran
    if extras.get("breakdown") is not None:                                           # Ingesta: mismo hecho, desglose con la procedencia ya resuelta
        highlights = [({**h, "breakdown": extras["breakdown"]} if h["id"] == "boundary_artifacts" and h.get("breakdown") else h) for h in highlights]
    closure = next((h for h in highlights if h["id"] == "views_in_closure"), None) if area_id == "ANALYTIC_MODEL" else None
    structural = P.has_structural_membership(highlights)
    highlights = [{**h, "label": P.highlight_label(h)} for h in highlights
                  if not (area_id == "ANALYTIC_MODEL" and h["id"] in ("views_in_closure", "view_type_distribution"))]   # etiqueta vigente aun en perfiles anteriores
    by_id = {h["id"]: h for h in highlights}
    layout = FACT_LAYOUT.get(area_id)
    if layout is None:
        numbers = [h for h in highlights if _is_number(h["value"]) and not h.get("breakdown")]
        layout = {"headline": [h["id"] for h in numbers[:3]], "groups": [("Hechos de apoyo", [h["id"] for h in highlights])]}
    head_ids = [i for i in layout["headline"] if i in by_id and _is_number(by_id[i]["value"])]
    headline = [{"label": HEADLINE_LABEL.get(i, by_id[i]["label"]), "value": by_id[i]["value"], **({"help": list(AREA_KPI_HELP[i])} if i in AREA_KPI_HELP else
                                                                                                   {"help": [by_id[i]["label"] + "."]} if i in HEADLINE_LABEL else {})} for i in head_ids]   # rótulo corto: el (i) conserva el texto completo
    shown = {i for i in head_ids if not by_id[i].get("breakdown")}                        # con composición: tile + su tabla en el grupo
    groups = []
    for title, ids in layout["groups"]:
        g = {"title": title, "properties": [], "tables": []}
        for i in ids:
            if i in by_id and i not in shown:
                _fact_into(g, by_id[i])
                shown.add(i)
        groups.append(g)
    rest = {"title": "Otros hechos", "properties": [], "tables": []}
    for h in highlights:                                                                  # nada se pierde: lo no mapeado también se muestra
        if h["id"] not in shown:
            _fact_into(rest, h)
    if rest["properties"] or rest["tables"]:
        groups.append(rest)
    groups = [g for g in groups if g["properties"] or g["tables"]]
    if extras.get("table"):                                                           # tabla de adquisición (Fuente: primera) / de carga (Ingesta: tras la frontera)
        t = extras["table"]
        eg = {"title": t["title"], "properties": [], "tables": [t]}
        groups = [eg, *groups] if area_id == "SOURCE_EXTRACTION" else [*groups, eg]
    notes = list(extras.get("notes") or [])
    for g in groups:                                                                      # grupo de una sola tabla: el título de la tabla ES el del grupo
        if not g["properties"] and len(g["tables"]) == 1:
            g["title"] = g["tables"][0]["title"]
    closure_views = None
    if closure is not None:
        n = {b["name"]: b["count"] for b in closure.get("breakdown") or []}
        closure_views = {"total": closure["value"], "graphical": n.get("gráficas", 0), "sql": n.get("SQL", 0), "unknown": n.get("sin clasificar", 0), "structural": structural}
    return {"headline": headline, "groups": groups, "notes": notes, "closure_views": closure_views, "naming": extras.get("naming")}


def _view_overview(cv: dict) -> dict:
    """Tiles del resumen transversal de vistas del cierre (valores del hecho canónico `am.view_type_composition`, sin recalcular). "Sin clasificar" solo si > 0;
    en pools sin carpetas por tipo se agrega la salvedad breve (una vista sin marcador no es detectable)."""
    tiles = [{"label": "Total de vistas", "value": cv["total"]}]
    if cv["total"]:
        tiles += [{"label": "Vistas gráficas", "value": cv["graphical"]}, {"label": "Vistas SQL", "value": cv["sql"]}]
        if cv["unknown"]:
            tiles.append({"label": "Sin clasificar", "value": cv["unknown"]})
    return {"title": "Vistas del cierre semántico", "tiles": tiles, "caveat": P.structural_views_caveat() if cv["structural"] and cv["total"] else None}


def _area_extras(a: dict, doc: dict) -> dict | None:
    """Extras de presentación de Fuente / Extracción e Ingesta desde la evidencia canónica persistida (``assessment_acquisition``); ``None`` = presentación vigente."""
    if a["id"] == "SOURCE_EXTRACTION":
        return AQ.source_facts(doc)
    if a["id"] == "INGESTION":
        load = AQ.load_facts(doc) or {}
        bd = next((h.get("breakdown") for h in a["highlights"] if h["id"] == "boundary_artifacts" and h.get("breakdown")), None)
        breakdown = P.boundary_breakdown(doc, bd) if bd else None            # misma proyección que el Markdown (``presentation``)
        hide = AQ.ingestion_hidden(doc) if AQ._leaves(doc) is not None else set()
        return {**load, "breakdown": breakdown, "hide": hide} if (load or breakdown or hide) else None
    if a["id"] == "NAMING":
        nv = AL.naming_view(doc)
        return {"naming": nv} if nv else None
    return None


def _rule_view(r: dict, area_groups: dict[str, dict] | None = None) -> dict:
    """Fila de control. El enlace al detalle sale de la identidad canónica (``rule`` == ``id`` del grupo de hallazgos del área), nunca del
    título; si el grupo no está entre los que el informe renderiza, la fila NO ofrece enlace."""
    g = (area_groups or {}).get(r.get("rule"))
    finding = ({"dom_id": f"asr-g-{g['id']}", "count": g["occurrence_count"], "kind_text": P.finding_kind_text(g["kind"])}
               if g is not None else None)
    return {"rule": r.get("rule"), "title": r["title"], "result": r["result"], "result_text": P.rule_result_text(r["result"]),
            "reason": P.reason_text(r["reason"]) if r["reason"] else None, "population": r.get("population"),
            "finding": finding, "dom_id": f"asr-r-{r['rule']}" if r.get("rule") else None}


def _area_view(a: dict, groups_by_id: dict[str, dict], rules_by_area: dict[str, list[dict]], doc: dict | None = None) -> dict:
    rs = a["required_surfaces"]
    rules = rules_by_area.get(a["id"], [])
    split = AQ.split_rules(doc, a["id"], rules) if doc is not None else None
    area_groups = {gid: groups_by_id[gid] for gid in a["finding_groups"] if gid in groups_by_id}
    rule_ids = {r.get("rule") for r in rules}
    return {
        "id": a["id"], "dom_id": f"asr-a-{a['id']}", "title": P.area_title(a["id"]), "macro": P.macro_dimension_title(a["macro_dimension"]),
        "state": a["assessability"], "state_text": P.assessability_text(a["assessability"]),
        "reason": (f"{P.reason_text(a['reason'])} ({a['reason']['reason_code']})" if a["reason"] else None),
        "surfaces": (f"{_plural(rs['assessed'], 'evaluado')}, {_plural(rs['partially_assessed'], 'parcialmente evaluado')}, "
                     f"{_plural(rs['not_assessed'], 'no evaluado')}, {rs['not_applicable']} no aplican"),
        "facts": _facts_view(a["id"], a["highlights"], _area_extras(a, doc) if doc is not None else None), "macro_id": a["macro_dimension"],
        "findings": [{"title": groups_by_id[gid]["title"], "dom_id": f"asr-g-{gid}", "count": groups_by_id[gid]["occurrence_count"],
                      "kind_text": P.finding_kind_text(groups_by_id[gid]["kind"])} for gid in a["finding_groups"]],
        # Hallazgos del área SIN regla que los produzca (p. ej. señales descriptivas): sección residual compacta; con la tabla integrada
        # los demás ya están representados en su fila de control, así que no se repiten en una lista aparte.
        "findings_residual": [{"title": g["title"], "dom_id": f"asr-g-{gid}", "count": g["occurrence_count"], "kind_text": P.finding_kind_text(g["kind"])}
                              for gid, g in area_groups.items() if gid not in rule_ids],
        "rules": [_rule_view(r, area_groups) for r in rules],
        "rules_split": split is not None,
        "rules_open": [_rule_view(r, area_groups) for r in split[0]] if split else [],
        "rules_clean": [_rule_view(r, area_groups) for r in split[1]] if split else [],
        "limitations_not_observable": bool(a["limitations_not_observable"]),
    }


# Por qué existe una pregunta abierta (solo vocabulario visible; los enums canónicos OBSERVATION / REVIEW no cambian).
QUESTION_LINK_LABELS = {"OBSERVATION": "Observación", "REVIEW": "Caso a revisar"}
QUESTION_LINK_PROJECT = "Contexto del proyecto"
_NA = "—"                                                                              # concepto no aplicable (jamás un 0 artificial)


def _context_questions(ctx: dict, groups_by_id: dict[str, dict]) -> dict:
    """Preguntas abiertas en UNA tabla: cada fila dice a qué está vinculada (Observación / Caso a revisar / Contexto del proyecto). Es solo
    presentación del mismo bloque canónico ``summary.context_required``: ``backed + independent == open_questions``. El resumen compacto usa los
    conteos canónicos (no los recalcula la plantilla)."""
    rank = {"OBSERVATION": 0, "REVIEW": 1}
    rows: list[dict] = []
    for i, q in enumerate(ctx["questions"]):
        g = groups_by_id.get(q["id"])
        if q["occurrence_count"] is None or g is None:
            rows.append({"order": (2, i), "text": q["question"], "linked_to": QUESTION_LINK_PROJECT, "finding_title": None, "finding_dom_id": None,
                         "occurrences": _NA, "has_finding": False})
            continue
        rows.append({"order": (rank.get(q["origin"], 1), i), "text": q["question"], "linked_to": QUESTION_LINK_LABELS.get(q["origin"], "Caso a revisar"),
                     "finding_title": g["title"], "finding_dom_id": f"asr-g-{q['id']}", "occurrences": q["occurrence_count"], "has_finding": True})
    rows.sort(key=lambda r: r["order"])
    n, backed, independent = ctx["open_questions"], ctx["questions_backed_by_findings"], ctx["questions_without_findings"]
    return {"context_rows": rows, "context_open_total": n,
            "context_summary": f"{n} {'abierta' if n == 1 else 'abiertas'} · {backed} con hallazgo · {independent} contexto de proyecto",
            "context_backed_n": sum(1 for r in rows if r["has_finding"]), "context_independent_n": sum(1 for r in rows if not r["has_finding"])}


def nd_decisive_sources(profile: dict | None, judgment: dict | None) -> list[dict]:
    """LVL-05: SOLO las fuentes externas indeterminadas que DECIDEN (su vocabulario llega verbatim al publicado), con sus campos, leídas con la MISMA función del motor y las
    ratificaciones aplicadas del propio Juicio. Solo presentación: no decide nada."""
    if not profile or not judgment or judgment.get("not_determinable_reason") != "EXTERNAL_SOURCE_CONTRACT_DECISION_CRITICAL":
        return []
    from tools.catalog.methodological_judgment import rules as JR
    from tools.catalog.methodological_judgment.profile_access import ProfileEvidence
    try:
        ev = ProfileEvidence(profile)
        applied = frozenset(d.get("leaf") for d in judgment.get("dispositions_applied") or () if d.get("decision") == "GOVERNED_CONTRACT_RATIFIED" and d.get("status") == "APPLIED")
        crit = JR.decision_critical_undetermined_source(ev, "UNDETERMINED", applied)
        records = ev.leaf_class_records
    except Exception:                                    # noqa: BLE001
        return []
    return [{"leaf": l, "entity": ", ".join((records.get(l) or {}).get("remote_entities") or []) or "sin entidad remota",
             "connection": (records.get(l) or {}).get("remote_connection"), "fields": list(fields)} for l, fields in sorted(crit.items())]


def _with_nd_responsibles(view: dict | None, profile: dict | None, judgment: dict | None) -> dict | None:
    """Agrega a cada dimension sin fortaleza del detalle de No determinable sus responsables concretos (ver ``nd_responsibles``) y el texto de las condiciones incumplidas;
    en LVL-05, la evidencia decisiva (fuentes que deciden y sus campos publicados)."""
    nd = (view or {}).get("nd")
    if nd and not nd.get("dimensions"):
        dec = nd_decisive_sources(profile, judgment)
        if dec:
            nd["decisive_evidence"] = dec
            nd["facts"].append({"text": f"{len(dec)} {_plural_es(len(dec), 'fuente decide', 'fuentes deciden')} el resultado (su vocabulario llega sin cambios al contrato publicado): "
                                        + "; ".join(f"{d['leaf']} → {', '.join(d['fields'][:6])}{' …' if len(d['fields']) > 6 else ''}" for d in dec) + ".",
                                "ref": "ce:published_field_lineage"})
        return view
    if not nd or not nd.get("dimensions"):
        return view
    resp = nd_responsibles(profile, judgment)
    for d in nd["dimensions"]:
        parts = []
        if resp.get(d.get("cause") or ""):
            parts.append(resp[d["cause"]])
        if d.get("unmet_conditions"):
            parts.append("Condiciones no cumplidas: " + "; ".join(_PUB_CONDITION_TEXT.get(c, c) for c in d["unmet_conditions"]) + ".")
        d["responsible_text"] = " ".join(parts) or None
    return view


# Lectura de «Confianza» en lenguaje de consultor (presentación): reemplaza el término congelado del documento «Fiabilidad epistémica…» sin tocar el motor ni el dato gobernado.
_CONFIDENCE_READING = "Qué tan confiable es la evidencia que sí se pudo evaluar. No mide la calidad del modelo y es independiente de la cobertura y de las preguntas abiertas."


def _coverage_reading(rs: dict) -> str:
    """Explicación de cobertura en lenguaje de consultor, armada desde los conteos estructurados de ``required_surfaces`` (no del texto congelado del documento).
    Correcta para cualquier cobertura (100 % o menor, con aspectos evaluados en parte o sin evaluar). Distingue CANTIDAD evaluada de CALIDAD del modelo y excluye los no aplicables."""
    appl = int(rs.get("applicable") or 0)
    done = int(rs.get("assessed") or 0)
    part = int(rs.get("partially_assessed") or 0)
    nope = int(rs.get("not_assessed") or 0)
    na = int(rs.get("not_applicable") or 0)
    if appl == 0:
        counts = "Este modelo no tiene aspectos metodológicos aplicables para evaluar."
    elif done == appl:
        counts = f"Se evaluaron por completo los {appl} aspectos requeridos para este modelo."
    else:
        extra = []
        if part:
            extra.append(f"{part} en parte")
        if nope:
            extra.append(f"{nope} sin evaluar")
        tail = (" (" + " y ".join(extra) + ")") if extra else ""
        counts = f"De los {appl} aspectos requeridos para este modelo, {done} se evaluaron por completo{tail}."
    meaning = "La cobertura indica cuánto se pudo evaluar, no la calidad del modelo."
    excl = (f" Además, {na} {_plural_es(na, 'aspecto no aplica y queda', 'aspectos no aplican y quedan')} fuera del cálculo." if na else "")
    return f"{counts} {meaning}{excl}"


def _update_opportunity_view(opp: dict | None) -> dict | None:
    """Vista COMPACTA de la oportunidad de actualización (de ``svc.governed_update_opportunity``): nivel vigente→candidato, contratos de fuente que cambiaron,
    motivo y estado de comparabilidad/procedencia. ``None`` si no hay oportunidad. Solo PRESENTA: la acción es «Revisar actualización», nunca un reemplazo directo."""
    if not opp:
        return None
    gc, cc = opp["source_contracts"]["vigente"], opp["source_contracts"]["candidato"]
    gained = sorted(k for k in cc if cc.get(k, 0) != gc.get(k, 0))                    # clases de contrato de fuente que cambian a favor del candidato
    changed = sorted(k for k in set(cc) | set(gc) if cc.get(k, 0) != gc.get(k, 0))    # TODAS las clases cuyo conteo cambia (aparecen, crecen, bajan o desaparecen)
    vig_lvl = (opp["vigente"].get("level") or "NO DETERMINABLE")
    cand_lvl = (opp["candidato"].get("level") or "NO DETERMINABLE")

    def _badge(level: str | None) -> tuple[str, str]:                                 # (rótulo, tono) con el MISMO mapeo del Hub que el badge de Adopción
        label = _JDG_LEVEL_LABEL.get(level or "", "No determinable")
        return label, status_tone(label)

    (vig_label, vig_tone), (cand_label, cand_tone) = _badge(opp["vigente"].get("level")), _badge(opp["candidato"].get("level"))
    # UNA sola formulación (el nivel ya lo dicen los badges): el motivo solo se explicita cuando el nivel NO cambia.
    motive = "" if opp["level_changed"] else "Mismo nivel; cambió la evidencia de contrato de fuente respecto del Assessment vigente."
    # Tipo de punch: SOLO de las señales ya calculadas por el backend (``level_changed`` / ``contracts_changed``); no se duplican criterios.
    kind = "LEVEL" if opp["level_changed"] else "EVIDENCE"
    # Explicación VERIFICABLE del cambio: conteos de hojas por clase de contrato (vigente → esta evaluación). No se infieren diferencias por fuente.
    contracts_diff = [{"class": k, "text": AQ.CONTRACT_CLASS_TEXT.get(k, k), "vigente": int(gc.get(k, 0)), "candidato": int(cc.get(k, 0))} for k in changed]
    return {"kind": kind,
            "title": "Oportunidad de actualización del Assessment gobernado" if kind == "LEVEL" else "Actualización de evidencia disponible",
            "approver_cta": "Revisar y aprobar" if kind == "LEVEL" else "Revisar cambios",
            "contracts_diff": contracts_diff,
            "vigente_level": vig_lvl, "candidato_level": cand_lvl, "vigente_label": vig_label, "vigente_tone": vig_tone,
            "candidato_label": cand_label, "candidato_tone": cand_tone, "level_changed": opp["level_changed"], "contracts_changed": opp["contracts_changed"],
            "source_classes_changed": gained, "source_classes_text": [AQ.CONTRACT_CLASS_TEXT.get(k, k) for k in gained],
            "comparable": opp["comparable"], "provenance_validated": opp["provenance_validated"],
            "gov_space": opp["gov_space"], "candidate_space": opp["candidate_space"], "motive": motive}


def _date_view(generated_at: str | None, activated_at: str | None) -> dict:
    """HCA-4/6D C4: referencia temporal VISIBLE del informe con el formateador institucional (hora de Argentina). Con activación confirmada de ESTE sobre: «Actualizado <activación>» y la
    generación queda como dato secundario; si no, «Generado <generated_at>». Los timestamps internos no se modifican; sin dato, sin fecha (nunca se inventa)."""
    from webapp.services import catalog_governance as gov
    generated = gov.business_datetime_label(generated_at)
    updated = gov.business_datetime_label(activated_at)
    return {"date_kind": "updated" if updated else ("generated" if generated else None), "date_label": updated or generated, "generated_label": generated, "activated_at": activated_at}


def report_view(status: svc.AssessmentStatus, entry: Any, pack: str, adhoc: AdhocReport | None = None, space: str | None = None, activated_at: str | None = None) -> dict:
    """View-model del informe. ``status.profile`` es el JSON canónico validado; nada se deriva de otra fuente.
    ``adhoc`` (opcional) reemplaza el contexto del Catálogo (flujo/URLs/linaje) por el de un assessment ad-hoc; el contenido es el mismo.
    ``space`` (opcional) = PROCEDENCIA de la ejecución (ad hoc: el Space validado de la corrida; Catálogo: ``svc.published_space``); solo se
    muestra, nunca se compara ni modifica evidencia o Juicio."""
    doc = P.display_doc(status.profile) if status.profile is not None else None      # títulos públicos vigentes aun en perfiles persistidos anteriores
    link_entry = None if adhoc else entry
    view: dict[str, Any] = {
        "state": status.state, "state_label": STATE_LABELS[status.state], "state_tone": STATE_TONES.get(status.state, NEUTRAL), "state_note": stale_note(status), "state_body": stale_body(status), "stale_reason": status.stale_reason,
        "drift_note": DRIFT_NOTE if status.state == svc.CURRENT and status.pool_drift else None, "stale_dependency": status.stale_dependency,
        "reason": status.reason, "error_code": status.error_code,
        "client": status.client, "entry_id": status.entry_id if adhoc else entry.entry_id, "dominio": "" if adhoc else entry.dominio,
        "terminal_am": status.terminal_am, "title_desc": None, "title_id": None, "generated_at": status.generated_at,
        "action": ({"key": REPORT_ACTIONS[status.state][0], "label": REPORT_ACTIONS[status.state][1]} if status.state in REPORT_ACTIONS else None),
        "previous_profile_retained": status.previous_profile_retained,
        "report_url": None if adhoc else assessment_url(entry, pack), "flow_url": adhoc.back_url if adhoc else flow_url(entry, pack),
        "json_url": adhoc.json_url if adhoc else "/catalog/flow/assessment.json?" + urlencode({"flow": entry.entry_id}),
        "md_url": adhoc.md_url if adhoc else "/catalog/flow/assessment.md?" + urlencode({"flow": entry.entry_id}),
        "has_profile": doc is not None,
        "adhoc": adhoc is not None,
        "judgment": _with_nd_responsibles(judgment_view(status.judgment), status.profile, status.judgment),   # Juicio metodológico persistido (distinto de la vigencia del Assessment)
        # Ad hoc: el Juicio es PROVISIONAL (derivado de ESTA ejecución, sin decisiones gobernadas; ver ``assessment_service.provisional_judgment``).
        "judgment_provisional": adhoc is not None and status.judgment is not None,
        "space": (space or "").strip() or None,
        **_date_view(status.generated_at, None if adhoc else activated_at),          # ad hoc: nunca una activación (no se publica)
    }
    view["title_desc"], view["title_id"] = terminal_titles(status, entry, doc, adhoc is not None)     # canónico → Catálogo → nombre técnico legible; sin modelo terminal: neutro
    view["module_label"] = MODULE_LABEL
    # Actualización inteligente (SOLO ad hoc): ¿hay un Assessment gobernado vigente del mismo modelo con diferencia relevante? Se DETECTA y se EXPLICA; nunca se persiste el perfil ad hoc.
    # FAIL-SAFE: la detección JAMÁS rompe el informe ad hoc (sin oportunidad si no hay sobre gobernado o si su lectura falla).
    view["update_opportunity"] = None
    if adhoc is not None:
        try:
            view["update_opportunity"] = _update_opportunity_view(svc.governed_update_opportunity(status.client, status.terminal_am, status.judgment, doc, space))
        except Exception:  # noqa: BLE001
            view["update_opportunity"] = None
        if view["update_opportunity"]:                    # ¿ya hay una solicitud ABIERTA y vigente de este modelo? (deduplicación visible: «Ver solicitud»)
            try:
                from webapp.services import governed_update_requests as gur
                open_req = gur.find_open(status.client, status.terminal_am)
                # una abierta ANTERIOR a la huella no bloquea: el CTA vuelve a «Solicitar» y create() la renueva (no puede aprobarse nunca)
                view["update_opportunity"]["open_request_id"] = open_req["request_id"] if open_req and not gur.is_renewable(open_req) else None
            except Exception:  # noqa: BLE001
                view["update_opportunity"]["open_request_id"] = None
    if doc is None:
        return view
    # 3.er tile de la fila de adopción [02]: «Conformidad de nombres» (%), MISMO helper que Mirada Danwor → Adopción, para que nunca divergan.
    _ncf = _naming_conformity_tile(doc)
    if _ncf and view.get("judgment") and view["judgment"].get("tiles") is not None:
        view["judgment"]["tiles"].append(_ncf)
    scope, summary = doc["scope"], doc["summary"]
    cov, conf, ctx = summary["coverage"], summary["confidence"], summary["context_required"]
    rs = cov["required_surfaces"]
    groups_by_id = {g["id"]: g for g in (*doc["observations"], *doc["review_required"], *doc["descriptive_signals"])}
    rules_by_area: dict[str, list[dict]] = {}
    for r in doc["rule_results"]:
        rules_by_area.setdefault(r["area"], []).append(r)
    areas = [_area_view(a, groups_by_id, rules_by_area, doc) for a in doc["areas"]]
    lim = conf["main_limitation"]
    _rev_head, _rev_detail = P.review_required_text(sum(g["occurrence_count"] for g in doc["review_required"]), len(doc["review_required"]))
    view.update({
        "execution_text": P.execution_state_text(doc["assessment_state"]),
        "scope_text": (f"{_plural(scope['closure_size'], 'artefacto')} en el cierre semántico del modelo analítico terminal"
                       if scope.get("root_type") in (None, "analytic-model") else
                       f"{ROOT_TYPE_TEXT.get(scope['root_type'], 'Objeto')} · {_plural(scope['closure_size'], 'artefacto')} en el cierre semántico del objeto raíz"),
        "root_type": scope.get("root_type"),
        "schema_version": doc["schema_version"],
        "versions": [("Señales", doc["versions"]["signals"]), ("Evaluabilidad", doc["versions"]["assessability"]),
                     ("Confianza", doc["versions"]["confidence"])],
        "summary": {
            "coverage_strict": P.percent_text(cov["strict"]), "coverage_inclusive": P.percent_text(cov["inclusive"]), "coverage_reading": _coverage_reading(rs),
            "confidence": P.confidence_level_text(conf["level"]), "confidence_level": conf["level"], "confidence_meaning": _CONFIDENCE_READING,
            "confidence_limitation": lim["summary"] if lim else None,
            "context_open": P.context_open_text(ctx)[0],
            "review_open": _rev_head, "relation_text": P.summary_relation_text(),
            "context_open_n": ctx["open_questions"],
            "review_reading": _rev_detail.replace("*", ""),                                   # el Markdown usa *cursiva*; el HTML no la interpreta
            "context_reading": P.context_open_text(ctx)[1],
            **_context_questions(ctx, groups_by_id),
            "no_evidence_dimensions": [P.macro_dimension_title(m["id"]) for m in summary["macro_dimensions"] if m["state"] == "COMPLETELY_NOT_ASSESSED"],
            "observation_groups": len(doc["observations"]), "review_groups": len(doc["review_required"]),
            "observation_occurrences": sum(g["occurrence_count"] for g in doc["observations"]),
            "review_occurrences": sum(g["occurrence_count"] for g in doc["review_required"]),
        },
        "areas": areas,
        "kpis": [
            _kpi("coverage_strict", "Cobertura estricta", P.percent_text(cov["strict"])),
            _kpi("confidence", "Confianza", P.confidence_level_text(conf["level"])),
            _kpi("review_required", "Casos a revisar", sum(g["occurrence_count"] for g in doc["review_required"])),
            _kpi("context_open", "Preguntas abiertas", ctx["open_questions"]),
        ],
        "observations": [_group_view(g, link_entry, pack, doc) for g in doc["observations"]],
        "review_required": [_group_view(g, link_entry, pack, doc) for g in doc["review_required"]],
        "descriptive": [_group_view(g, link_entry, pack, doc) for g in doc["descriptive_signals"]],
        "limitations": [{"title": s["title"], "surface_id": s["surface_id"], "area": P.area_title(s["area"]),
                         "state": P.assessability_text(s["assessability"]), "reason": P.reason_text(s["reason"]) if s["reason"] else "",
                         "reason_code": s["reason"]["reason_code"] if s["reason"] else "",
                         "counts": s["counts_toward_coverage"],
                         "units": [P.unit_label(u) for u in s["affected_units"]]} for s in doc["evidence_limitations"]],
        "evidence_not_acquired": P.evidence_not_acquired(scope.get("evidence_scope")),     # solo alcance CONOCIDO y limitado; del documento, no del formulario
        "absence_not_established": [r["title"] for r in doc["rule_results"] if r["result"] == "ABSENCE_NOT_ESTABLISHED"],
        # Solo DISPLAY: 2 decimales + tono canónico del nivel; el valor exacto queda en `value` (tooltip / detalle técnico) y el JSON/MD no cambian.
        "confidence_components": [{"label": c["label"], "value": c["value"], "value_text": (f"{c['value']:.2f}" if isinstance(c["value"], (int, float)) else str(c["value"])),
                                   "level": P.confidence_level_text(c["level"]), "tone": status_tone(P.confidence_level_text(c["level"]))} for c in conf["components"]],
        "not_applicable": [{"title": s["title"], "surface_id": s["surface_id"], "area": P.area_title(s["area"]),
                            "reason": P.reason_text(s["reason"]), "reason_code": s["reason"]["reason_code"]} for s in doc["not_applicable"]],
        "deduplicated_questions": [{"id": q["id"], "covered_by": q["covered_by"]} for q in ctx["deduplicated_questions"]],
        "rule_results": [{"title": r["title"], "rule": r["rule"], "result_text": P.rule_result_text(r["result"]), "count": r["finding_count"]}
                         for r in doc["rule_results"]],
        "area_coverage": [{"title": P.area_title(a["id"]), **a["required_surfaces"]} for a in doc["areas"]],
        "technical": {"pool_signature": scope.get("pool_signature"),
                      "fact_families": len({f["fact"].split("@")[0] for f in doc["fact_index"]}), "fact_instances": len(doc["fact_index"]),
                      "versions_all": sorted(doc["versions"].items())},
    })
    for k in ("areas", "summary", "rule_results", "limitations", "observations", "review_required", "descriptive", "not_applicable"):
        view[k] = MR.walk(view[k])                                                              # rótulos persistidos con «sección 28» (histórico) → referencia VIGENTE
    groups: dict[str, dict] = {}
    for a in view["areas"]:
        groups.setdefault(a["macro_id"], {"id": a["macro_id"], "title": SECTION_TITLES.get(a["macro_id"], a["macro"]), "areas": []})["areas"].append(a)
    for g in groups.values():                                                                   # resumen transversal de la sección: composición del cierre por tipo de vista
        cv = next((a["facts"]["closure_views"] for a in g["areas"] if a["facts"].get("closure_views")), None)
        g["view_overview"] = _view_overview(cv) if cv else None
    for g in groups.values():                                                                   # estado por fila SOLO si difiere (no repetir "Evaluado" en cada disclosure)
        g["uniform_state"] = len({a["state"] for a in g["areas"]}) == 1
        g["all_assessed"] = g["uniform_state"] and g["areas"][0]["state"] == "ASSESSED"
    view["macro_groups"] = list(groups.values())
    # Narrativa del informe: cada dimensión macro del perfil se ubica en UNA sección del recorrido (mapeo de presentación, no
    # se inventa información): Arquitectura & Modelado (+ Ingesta / Fuente & Extracción) · Gobierno & estándares (+ hallazgos de
    # cumplimiento del Catálogo) · Portabilidad & preparación BDC (solo la portabilidad del Catálogo: riesgos y adaptaciones).
    by_id = {g["id"]: g for g in groups.values()}
    arch, src = by_id.get("ARCHITECTURE_MODELING"), by_id.get("SOURCE_EXTRACTION")
    if arch and src:                                                                            # la fuente es parte de cómo se construye el modelo, no de su portabilidad
        areas = [*arch["areas"], *src["areas"]]
        arch = {**arch, "areas": areas, "uniform_state": len({a["state"] for a in areas}) == 1,
                "all_assessed": all(a["state"] == "ASSESSED" for a in areas)}
    elif src and not arch:
        arch = src
    ev = (AE.asset_evaluation(link_entry, governance_findings(status.profile), assessed=True) if link_entry is not None
          else {"governance": AE.governance_view(governance_findings(status.profile)), "portability": None})
    view["evaluation"] = ev
    # Clasificación de dominio (hermana del Juicio): persistida si su firma de entradas coincide con el Catálogo actual; si no, derivada en solo lectura.
    dcl, _persisted = (dcs.resolve(status.domain_classification, link_entry, status.terminal_am) if link_entry is not None else (None, False))
    bcl, _bpersisted = (dcs.resolve_business(status.business_classification, link_entry, status.terminal_am) if link_entry is not None else (None, False))
    view["domain_classification"] = business_classification_view(bcl, domain_classification_view(dcl), dcs.manual_lob(link_entry) if link_entry is not None else None)
    view["story"] = {
        "architecture": arch,
        "governance_areas": by_id.get("NAMING"),
    }
    view["reading_guide"] = reading_guide(view, status.judgment)
    view["code_glossary"] = AL.glossary(_codes_in(view))
    return view


def _codes_in(node: Any):
    """Códigos del registro presentes en el view-model (celdas etiquetadas y familias de la convención de nombres), en orden de aparición."""
    if isinstance(node, dict):
        if "code" in node and "text" in node and len(node) == 2:
            yield node["code"]
        if node.get("code") and node.get("label") and node.get("count") is not None and "artifacts" in node:
            yield node["code"]
        if isinstance(node.get("codes"), list):
            yield from node["codes"]
        for v in node.values():
            yield from _codes_in(v)
    elif isinstance(node, (list, tuple)):
        for v in node:
            yield from _codes_in(v)


def reading_guide(view: dict, judgment: dict | None) -> dict:
    """Guía «¿Cómo leer este Assessment?»: tabla Pregunta · Ir a (enlace) · Ayuda (tooltip). SOLO enlaces a secciones que existen en ESTE informe; las aclaraciones salen de los contratos ya
    documentados del Assessment/Judgment (las mismas definiciones de ``KPI_HELP``). La afirmación sobre el nivel es específica y verificable: el Judgment declara ``level_effect`` NONE para la
    gobernanza de nombres (``qualifiers.naming_governance``) y el motor no lee los hallazgos de etiquetas compartidas; no se generaliza a otras observaciones."""
    s = view["summary"]
    naming_gov = ((judgment or {}).get("qualifiers") or {}).get("naming_governance") or {}
    level_note = None
    if naming_gov.get("level_effect") == "NONE":
        has_mix = any(g.get("id") == "FIELD_VOCABULARY_MIX" for g in view.get("review_required") or [])
        level_note = (" En este modelo, la gobernanza de nombres " + ("y las etiquetas compartidas no lo modifican" if has_mix else "no lo modifica")
                      + ": atenderlas mejora el gobierno, pero no cambia por sí solo el nivel.")
    where = []
    if view.get("judgment"):
        where.append({"question": "¿Qué nivel de adopción metodológica tiene el modelo?", "section": "Adopción metodológica", "href": "#asr-juicio",
                      "help": "Resultado determinista del Judgment sobre cuatro contratos; independiente del veredicto del catálogo."})
        if view["judgment"].get("reasons_count"):
            where.append({"question": "¿Qué es lo que efectivamente influye en ese nivel?", "section": "Puntos de atención", "href": "#asr-juicio",
                          "help": "Las razones que determinan el nivel, con los artefactos que el motor les asocia." + (level_note or "")})
    gov = (view.get("evaluation") or {}).get("governance")
    if gov and gov.get("rows"):
        where.append({"question": "¿Qué observaciones de gobierno hay?", "section": "Gobierno & estándares", "href": "#asr-gobierno-hallazgos",
                      "help": "Convención de nombres y señales asociadas. Patrones descriptivos, sin juicio: no son por sí solos una desviación demostrada."})
    where.append({"question": "¿Qué casos requieren criterio técnico?", "section": "Casos a revisar", "href": "#asr-revision", "help": KPI_HELP["review_required"][0]})
    if s.get("context_rows"):
        where.append({"question": "¿Qué información debe aportar el proyecto?", "section": "Preguntas abiertas", "href": "#asr-preguntas",
                      "help": "Información que debe aportar el proyecto para interpretar el análisis; una pregunta puede relacionarse con varios hallazgos."})
    where.append({"question": "¿Qué no pudo evaluarse?", "section": "Limitaciones de evidencia", "href": "#asr-limitaciones",
                  "help": "Evidencia que no pudo evaluarse. Limita lo que puede concluirse; no implica que el modelo esté bien o mal en esa parte."})
    return {"where": where, "level_note": level_note}