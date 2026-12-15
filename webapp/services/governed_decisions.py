"""
governed_decisions.py — Biblioteca PURA del registro de decisiones de gobierno `governed-decision/v1` (v4.B, incremento B1).

Plano SEPARADO (ver `_handoffs/ADR_GOVERNED_DECISION_V1.md` y `V4B_DECISIONS_TABLE.md`): decisiones humanas de gobierno
arquitectónico (en v1 solo `CONTRACT_RATIFICATION`: "el contrato de esta CDS/API está gobernado"), distinto de la autorización
de migraciones (`migration-approval/v1`, Ed25519), de la evidencia técnica (`canonical-evidence/v4`) y de la política de
Judgment (`judgment-rules/vN`). Este módulo NO integra con Judgment (D8) ni toca evidencia/Assessments.

B1 = SOLO lógica: validar esquema/eventos, serializar canónicamente, calcular el digest contractual (D7) y derivar el estado
(tres dimensiones independientes, precisión 2). **Sin I/O**: no lee archivos/red/Spaces, no usa reloj ni azar; el almacén
(B2), el CLI/servicio con auth real (B3) y la UI (B4) van en incrementos posteriores con su propio GO. El `event_id`, el
`decided_at` y el `now` se reciben por parámetro para que todo sea determinista.

Autoridad (D1): la ratificación/revocación la ejecuta el APP_OWNER autenticado server-side (B3); este módulo NO autentica,
solo da forma/validación. Append-only (D5): revocar es un evento nuevo; nunca edita/borra el `RATIFIED` original.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

SCHEMA = "governed-decision/v1"

# D3 — contrato extensible. v1 soporta CONTRACT_RATIFICATION (CDS/API, v4.B) y REVIEW_RESOLUTION (resolución gobernada de
# revisiones metodológicas, Iteración II). Cualquier otro kind se rechaza explícitamente (fail-closed).
KIND_CONTRACT_RATIFICATION = "CONTRACT_RATIFICATION"
KIND_REVIEW_RESOLUTION = "REVIEW_RESOLUTION"
# Vínculo institucional producto del Catálogo ↔ paquete instalable de VanHaus (Installation, incremento 1). Plano propio dentro del MISMO
# almacén: identidad `{client, technical_id = JSON canónico {"klass": "INSTALLATION_BINDING", "model": <AM terminal>}}` y `package_ref` con el
# `supply_id` EXACTO que lista VanHaus. No es evidencia ni ratificación de contrato: el Juicio y el inventario de contratos lo ignoran.
KIND_INSTALLATION_BINDING = "INSTALLATION_BINDING"
# Autorización de TRANSFERENCIA de las definiciones de un alcance ratificado al servicio de instalación (decisión explícita del dueño, distinta de
# ratificar el vínculo: ratificar NO autoriza enviar). Conserva el paquete exacto autorizado (supply_id = huella del documento) por modelo.
KIND_INSTALLATION_TRANSFER = "INSTALLATION_TRANSFER"
KIND_INSTALLATION_SOURCE_SPACE = "INSTALLATION_SOURCE_SPACE"
SUPPORTED_KINDS = frozenset({KIND_CONTRACT_RATIFICATION, KIND_REVIEW_RESOLUTION, KIND_INSTALLATION_BINDING, KIND_INSTALLATION_TRANSFER,
                             KIND_INSTALLATION_SOURCE_SPACE})
SOURCE_SPACE_BASES = frozenset({"PUBLICATION_LEDGER", "LINEAGE_CAPTURE", "OWNER_CONFIRMED"})
SOURCE_SPACE_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")

EVENT_RATIFIED = "RATIFIED"
EVENT_REVOKED = "REVOKED"
SUPPORTED_EVENTS = frozenset({EVENT_RATIFIED, EVENT_REVOKED})

DIGEST_ALGO = "sha256"
# D7 — el digest contractual cubre SOLO estas dos subsecciones de `canonical_evidence` (ver ADR §3.3). (Digest a nivel PERFIL;
# conservado por compatibilidad. B3 ratifica a nivel CDS: usar `cds_contract_digest` / `CDS_DIGEST_FIELDS`.)
CONTRACT_DIGEST_FIELDS = ("published_contract", "source_contract_classes.leaves")
# D4/B3 — identidad y digest PER-CDS: un único registro de `source_contract_classes.leaves` (hoja REMOTE_IMPORTED). El digest
# acredita la EVIDENCIA OBSERVADA de identidad+clasificación de la CDS, NO su contenido funcional completo ni aprobación corporativa previa.
CDS_DIGEST_FIELDS = ("source_contract_classes.leaves[cds]",)
LEAF_KIND_REMOTE_IMPORTED = "REMOTE_IMPORTED"

# ─────────────────────────── REVIEW_RESOLUTION (Iteración II) ───────────────────────────
# Resolución gobernada de revisiones metodológicas. La HUELLA material por revisión vive en el sidecar `review-evidence/v1`
# (hermano del perfil) y/o en `canonical_evidence` publicado; el `evidence_ref` de una resolución solo acredita su DIGEST.
# No toca CDS ni `canonical-evidence/v5`. La identidad de revisión viaja en `subject.technical_id` (JSON canónico, por familia).
REVIEW_DIGEST_FIELDS = ("review-evidence/v1",)

KLASS_MODEL_REVIEW = "MODEL_REVIEW"
KLASS_CONTEXTUAL_OPPORTUNITY = "CONTEXTUAL_OPPORTUNITY"
SUPPORTED_KLASSES = frozenset({KLASS_MODEL_REVIEW, KLASS_CONTEXTUAL_OPPORTUNITY})

DISP_VALIDATED_DESIGN = "VALIDATED_DESIGN"
DISP_NOT_APPLICABLE = "NOT_APPLICABLE"
DISP_CORRECTION_REQUIRED = "CORRECTION_REQUIRED"
DISP_DEFERRED = "DEFERRED"
DISP_ACCEPTED = "ACCEPTED"
DISP_DISCARDED = "DISCARDED"
# Catálogo de disposiciones VÁLIDAS por familia (fail-closed): una disposición fuera de su familia se rechaza.
DISPOSITIONS_BY_KLASS = {
    KLASS_MODEL_REVIEW: frozenset({DISP_VALIDATED_DESIGN, DISP_NOT_APPLICABLE, DISP_CORRECTION_REQUIRED, DISP_DEFERRED}),
    KLASS_CONTEXTUAL_OPPORTUNITY: frozenset({DISP_ACCEPTED, DISP_DISCARDED, DISP_DEFERRED}),
}
# Estado de GESTIÓN derivado de la disposición (plano independiente; NO colapsa con evidencia/vigencia/presencia).
# CORRECTION_REQUIRED y DEFERRED permanecen PENDIENTES: registran una resolución sin cerrar la revisión.
MGMT_OPEN, MGMT_RESOLVED_SETTLED, MGMT_RESOLVED_PENDING_ACTION, MGMT_CONTESTED = "OPEN", "RESOLVED_SETTLED", "RESOLVED_PENDING_ACTION", "CONTESTED"
_SETTLED_DISPOSITIONS = frozenset({DISP_VALIDATED_DESIGN, DISP_NOT_APPLICABLE, DISP_ACCEPTED, DISP_DISCARDED})
_PENDING_DISPOSITIONS = frozenset({DISP_CORRECTION_REQUIRED, DISP_DEFERRED})


def management_state_of(disposition: str) -> str:
    """Estado de gestión de UNA disposición vigente (sin bifurcación): SETTLED vs PENDING_ACTION. Fail-closed si desconocida."""
    if disposition in _SETTLED_DISPOSITIONS:
        return MGMT_RESOLVED_SETTLED
    if disposition in _PENDING_DISPOSITIONS:
        return MGMT_RESOLVED_PENDING_ACTION
    raise ValidationError(f"disposición desconocida: {disposition!r}")


REVIEW_DEFAULT_MONTHS = 12
REVIEW_MAX_MONTHS = 24

# Dimensiones del estado derivado (precisión 2): coexisten, no se colapsan.
DECISION_NONE, DECISION_RATIFIED, DECISION_REVOKED = "NONE", "RATIFIED", "REVOKED"
DECISION_RATIFIED_SCOPED = "RATIFIED_SCOPED"   # SOLO presentación (``summary_status``): fuente sin ratificación histórica y con ≥1 aceptación acotada vigente
EVIDENCE_MATCH, EVIDENCE_STALE, EVIDENCE_UNKNOWN, EVIDENCE_NA = "MATCH", "STALE", "UNKNOWN", "NA"
REVIEW_CURRENT, REVIEW_DUE, REVIEW_NA = "CURRENT", "DUE", "NA"
# `principal`: etiqueta única SOLO para presentación, derivada sin perder las dimensiones.
# Prioridad: REVOKED > EVIDENCE_STALE > EVIDENCE_UNKNOWN > REVIEW_DUE > RATIFIED > NONE.
# EVIDENCE_UNKNOWN = ratificación vigente con evidencia NO verificable (no hay digest actual); NO es revocación ni vencimiento.
PRINCIPAL_NONE, PRINCIPAL_RATIFIED, PRINCIPAL_REVIEW_DUE = "NONE", "RATIFIED", "REVIEW_DUE"
PRINCIPAL_EVIDENCE_UNKNOWN, PRINCIPAL_EVIDENCE_STALE, PRINCIPAL_REVOKED = "EVIDENCE_UNKNOWN", "EVIDENCE_STALE", "REVOKED"

_WILDCARDS = ("*", "%", "?")


class GovernedDecisionError(ValueError):
    """Base de los errores de este plano (siempre ValueError: fail-closed)."""


class UnsupportedKind(GovernedDecisionError):
    """`kind` no implementado en v1 (D3)."""


class SchemaError(GovernedDecisionError):
    """El objeto no es un `governed-decision/v1` (o pertenece a otro plano)."""


class ValidationError(GovernedDecisionError):
    """Evento con forma inválida."""


# ─────────────────────────── serialización canónica + digest (D7) ───────────────────────────

def canonical_json(obj: Any) -> str:
    """JSON determinista: claves ordenadas, separadores estables, UTF-8 literal. Única forma de serializar para digerir/comparar."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _stable_key(rec: Any, *fields: str) -> tuple:
    """Clave de orden canónico por campos de identidad ESTABLES; fallback determinista (bucket 1 + json) si no es dict/faltan."""
    if isinstance(rec, dict):
        return (0,) + tuple(str(rec.get(f) or "") for f in fields)
    return (1, canonical_json(rec))


def _canonicalize_published_contract(pc: Any) -> Any:
    """Canonicaliza SOLO las listas de `published_contract` que son CONJUNTOS por clave estable (precisión 4):
      - `associations.associations`  → conjunto por (field, target)      [no semántico]
      - `fields.fields`              → conjunto por technical_name        [no semántico]
    NO reordena listas de orden semántico/ya ordenadas (`measure_type_composition.signatures` y `foreign_key_fields` ya
    vienen ordenadas por la derivación; el resto son dicts). Devuelve copia superficial canonicalizada; None/forma inesperada
    pasa tal cual. El resto (claves de dict) lo ordena `canonical_json`."""
    if not isinstance(pc, dict):
        return pc
    out = dict(pc)
    assoc = pc.get("associations")
    if isinstance(assoc, dict) and isinstance(assoc.get("associations"), list):
        a2 = dict(assoc)
        a2["associations"] = sorted(assoc["associations"], key=lambda r: _stable_key(r, "field", "target"))
        out["associations"] = a2
    flds = pc.get("fields")
    if isinstance(flds, dict) and isinstance(flds.get("fields"), list):
        f2 = dict(flds)
        f2["fields"] = sorted(flds["fields"], key=lambda r: _stable_key(r, "technical_name"))
        out["fields"] = f2
    return out


def extract_contract_evidence(canonical_evidence: dict | None) -> dict:
    """Subárbol contractual EXACTO que se ratifica (ADR §3.3). INCLUYE `published_contract` (o None explícito si la raíz no es
    un Analytical Model) y `source_contract_classes.leaves`. EXCLUYE `definition`, `by_class`, `published_field_lineage`,
    `leaf_materialization` (v4) y todo el resto del perfil. Puro: no muta la entrada. Canonicaliza los conjuntos por clave
    estable (hojas por `leaf`; asociaciones por (field,target); campos por technical_name) para que el digest sea invariante
    al ORDEN de enumeración (no a cambios de contenido)."""
    ce = canonical_evidence or {}
    published = _canonicalize_published_contract(ce.get("published_contract", None))   # None legítimo → null explícito
    scc = ce.get("source_contract_classes") or {}
    leaves = list(scc.get("leaves") or ())
    leaves_sorted = sorted(leaves, key=lambda r: _stable_key(r, "leaf"))
    return {"published_contract": published, "source_contract_classes_leaves": leaves_sorted}


def contract_evidence_digest(canonical_evidence: dict | None) -> str:
    """Digest hex sha256 del subárbol contractual canónico. INVARIANTE a la migración v3→v4 (solo agrega `leaf_materialization`)."""
    subtree = extract_contract_evidence(canonical_evidence)
    return hashlib.sha256(canonical_json(subtree).encode("utf-8")).hexdigest()


def evidence_ref(canonical_evidence: dict | None) -> dict:
    """`evidence_ref` (nivel PERFIL) para un evento RATIFIED: algoritmo, campos cubiertos y digest. NO incluye el perfil. (B3 usa `cds_evidence_ref`.)"""
    return {"algo": DIGEST_ALGO, "fields": list(CONTRACT_DIGEST_FIELDS), "digest": contract_evidence_digest(canonical_evidence)}


# ─────────────────────────── identidad + evidencia PER-CDS (D4/B3) ───────────────────────────

def cds_identity(leaf_record: dict) -> dict:
    """Identidad técnica observada v1 de una CDS/API fuente = (remote_connection, remote_entity), desde un registro de
    `source_contract_classes.leaves` con `leaf_kind == REMOTE_IMPORTED` y EXACTAMENTE una `remote_entity`. Fail-closed si no.
    NO usa `leaf` como identidad. `remote_connection=None` solo si la entidad es inequívoca (lo valida la resolución B3, no acá)."""
    if not isinstance(leaf_record, dict):
        raise ValidationError("leaf_record debe ser objeto")
    if leaf_record.get("leaf_kind") != LEAF_KIND_REMOTE_IMPORTED:
        raise ValidationError(f"sujeto no ratificable: leaf_kind {leaf_record.get('leaf_kind')!r} != {LEAF_KIND_REMOTE_IMPORTED} (D4: solo CDS/API externa)")
    ents = [e for e in (leaf_record.get("remote_entities") or []) if isinstance(e, str) and e.strip()]
    if len(ents) != 1:
        raise ValidationError(f"identidad ambigua: la hoja tiene {len(ents)} remote_entities (se exige exactamente 1)")
    conn = leaf_record.get("remote_connection")
    if conn is not None and (not isinstance(conn, str) or not conn.strip() or any(w in conn for w in _WILDCARDS)):
        raise ValidationError("remote_connection inválida")
    ent = ents[0]
    if any(w in ent for w in _WILDCARDS):
        raise ValidationError("remote_entity con comodín")
    return {"remote_connection": conn if conn else None, "remote_entity": ent}


def cds_technical_id(identity: dict) -> str:
    """`technical_id` exacto y estable de la CDS = JSON canónico de la identidad {remote_connection, remote_entity}. Sin comodines/heurística."""
    return canonical_json({"remote_connection": identity.get("remote_connection"), "remote_entity": identity.get("remote_entity")})


def extract_cds_contract_evidence(leaf_record: dict) -> dict:
    """Slice canónico per-CDS para el digest D7: SOLO lo que define el contrato OBSERVADO — identidad + `leaf_kind` +
    `contract_class` + `classification_bases` (conjunto ordenado). EXCLUYE contexto del consumidor (`leaf`, `source_systems`,
    `boundary_classes`, `definition`, linaje). Fail-closed vía `cds_identity`."""
    identity = cds_identity(leaf_record)
    contract_class = leaf_record.get("contract_class")
    if not isinstance(contract_class, str) or not contract_class.strip():
        raise ValidationError("contract_class ausente/ inválida en la hoja")
    bases = leaf_record.get("classification_bases")
    if bases is None:
        b = leaf_record.get("classification_basis")
        bases = [b] if b else []
    bases_sorted = sorted({str(x) for x in bases if x is not None})
    return {"identity": identity, "leaf_kind": LEAF_KIND_REMOTE_IMPORTED, "contract_class": contract_class, "classification_bases": bases_sorted}


def cds_contract_digest(leaf_record: dict) -> str:
    """Digest hex sha256 del slice per-CDS. Acredita la evidencia OBSERVADA de identidad+clasificación, no el contenido funcional ni aprobación previa."""
    return hashlib.sha256(canonical_json(extract_cds_contract_evidence(leaf_record)).encode("utf-8")).hexdigest()


def cds_evidence_ref(leaf_record: dict) -> dict:
    """`evidence_ref` per-CDS para un evento RATIFIED (B3)."""
    return {"algo": DIGEST_ALGO, "fields": list(CDS_DIGEST_FIELDS), "digest": cds_contract_digest(leaf_record)}


# ─────────────────────────── utilidades de tiempo (deterministas) ───────────────────────────

def parse_utc(value: Any) -> datetime:
    """ISO-8601 → datetime UTC aware. Acepta sufijo 'Z'. Falla cerrado ante formato inválido."""
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("timestamp vacío o no-str")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValidationError(f"timestamp ISO-8601 inválido: {value!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _add_months(dt: datetime, months: int) -> datetime:
    """Suma `months` meses con recorte de día (p. ej. 31-ene +1m → 28/29-feb). Determinista."""
    month_index = dt.month - 1 + months
    year = dt.year + month_index // 12
    month = month_index % 12 + 1
    # recorte de día al último válido del mes destino
    for day in range(dt.day, 0, -1):
        try:
            return dt.replace(year=year, month=month, day=day)
        except ValueError:
            continue
    raise ValidationError("fecha inválida al sumar meses")  # inalcanzable (day llega a 1)


def default_review_by(decided_at: Any) -> str:
    """`review_by` por defecto = +12 meses (ISO UTC)."""
    return _add_months(parse_utc(decided_at), REVIEW_DEFAULT_MONTHS).isoformat()


def max_review_by(decided_at: Any) -> datetime:
    """Tope de `review_by` = +24 meses."""
    return _add_months(parse_utc(decided_at), REVIEW_MAX_MONTHS)


# ─────────────────────────── validación de forma (fail-closed) ───────────────────────────

def _require_exact_text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} debe ser str")
    v = value.strip()
    if not v:
        raise ValidationError(f"{field} vacío")
    if any(w in v for w in _WILDCARDS):
        raise ValidationError(f"{field} no admite comodines ({v!r}) — alcance exacto (D4)")
    return v


def _validate_subject(subject: Any) -> None:
    """D4 — alcance exacto: CLIENT + identidad técnica de la CDS/API; sin comodines ni listas abiertas."""
    if not isinstance(subject, dict):
        raise ValidationError("subject debe ser objeto {client, technical_id}")
    extra = set(subject) - {"client", "technical_id"}
    if extra:
        raise ValidationError(f"subject con claves no permitidas: {sorted(extra)}")
    _require_exact_text(subject.get("client"), "subject.client")
    _require_exact_text(subject.get("technical_id"), "subject.technical_id")


def _validate_applies_to(value: Any) -> None:
    """`applies_to` (opcional, solo CONTRACT_RATIFICATION/RATIFIED): ALCANCE DE CONSUMO explícito = lista NO vacía de modelos terminales del MISMO cliente,
    exactos (sin comodines), sin duplicados y en orden canónico. Que cada modelo EXISTA y CONSUMA la identidad ratificada lo acredita el backend contra
    los Assessments gobernados (`governed_decisions_ops.ratify`); aquí solo forma. Ausente ⇒ ratificación histórica, semántica sin cambios."""
    if not isinstance(value, list) or not value:
        raise ValidationError("applies_to debe ser una lista NO vacía de modelos terminales")
    for v in value:
        _require_exact_text(v, "applies_to[]")
    if len(set(value)) != len(value):
        raise ValidationError("applies_to no admite duplicados")
    if value != sorted(value):
        raise ValidationError("applies_to debe estar en orden canónico (ordenado)")


def _validate_evidence_ref(ref: Any) -> None:
    if not isinstance(ref, dict):
        raise ValidationError("evidence_ref debe ser objeto")
    if ref.get("algo") != DIGEST_ALGO:
        raise ValidationError(f"evidence_ref.algo debe ser {DIGEST_ALGO!r}")
    digest = ref.get("digest")
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValidationError("evidence_ref.digest debe ser sha256 hex (64)")
    fields = list(ref.get("fields") or ())
    if fields not in (list(CONTRACT_DIGEST_FIELDS), list(CDS_DIGEST_FIELDS)):
        raise ValidationError("evidence_ref.fields debe ser los campos contractuales de perfil (D7) o per-CDS (D4/B3)")


def _validate_review_evidence_ref(ref: Any) -> None:
    """`evidence_ref` de una resolución de revisión: mismo algo/digest, pero `fields` == REVIEW_DIGEST_FIELDS (huella por revisión)."""
    if not isinstance(ref, dict):
        raise ValidationError("evidence_ref debe ser objeto")
    if ref.get("algo") != DIGEST_ALGO:
        raise ValidationError(f"evidence_ref.algo debe ser {DIGEST_ALGO!r}")
    digest = ref.get("digest")
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValidationError("evidence_ref.digest debe ser sha256 hex (64)")
    if list(ref.get("fields") or ()) != list(REVIEW_DIGEST_FIELDS):
        raise ValidationError(f"evidence_ref.fields de una resolución debe ser {list(REVIEW_DIGEST_FIELDS)}")


def assert_is_governed_decision(obj: Any) -> None:
    """Rechaza objetos de OTRO plano (invariante 1). En particular una `migration-approval/v1` nunca es una decisión de gobierno."""
    if not isinstance(obj, dict):
        raise SchemaError("no es un objeto")
    if obj.get("schema") != SCHEMA:
        raise SchemaError(f"schema {obj.get('schema')!r} no es {SCHEMA!r} (plano equivocado)")
    if "plan_digest" in obj or "approval" in obj:
        raise SchemaError("el objeto parece una autorización de migración, no una decisión de gobierno")


def validate_event(event: Any) -> None:
    """Valida un evento `RATIFIED`/`REVOKED` completo. Lanza (fail-closed) ante cualquier inconsistencia; no devuelve nada."""
    assert_is_governed_decision(event)
    kind = event.get("kind")
    if kind not in SUPPORTED_KINDS:
        raise UnsupportedKind(f"kind {kind!r} no implementado en v1 (D3)")
    etype = event.get("event")
    if etype not in SUPPORTED_EVENTS:
        raise ValidationError(f"event {etype!r} no soportado")
    _require_exact_text(event.get("event_id"), "event_id")
    _validate_subject(event.get("subject"))
    _require_exact_text(event.get("actor"), "actor")               # identidad autenticada (la valida el backend en B3)
    decided_at = event.get("decided_at")
    parse_utc(decided_at)                                          # formato
    if not isinstance(event.get("rationale"), str) or not event["rationale"].strip():
        raise ValidationError("rationale obligatorio (D5 para revocación; también en ratificación)")
    if "request_id" in event and event.get("request_id") is not None:
        _require_exact_text(event.get("request_id"), "request_id")  # idempotencia A: token opaco, exacto, sin comodines (opcional por compat B1/B2)

    if kind == KIND_REVIEW_RESOLUTION:
        _validate_review_specifics(event, etype, decided_at)        # Iteración II — plano separado; NO altera CONTRACT_RATIFICATION
    elif kind == KIND_INSTALLATION_BINDING:
        _validate_installation_binding_specifics(event, etype)
    elif kind == KIND_INSTALLATION_SOURCE_SPACE:
        _validate_installation_source_space_specifics(event, etype)
    elif kind == KIND_INSTALLATION_TRANSFER:
        _validate_installation_transfer_specifics(event, etype)      # Installation — plano separado; NO altera los demás kinds
    else:
        _validate_contract_specifics(event, etype, decided_at)      # v4.B — comportamiento CDS EXACTO (sin cambios)


def _validate_contract_specifics(event: dict, etype: str, decided_at: Any) -> None:
    """Validación específica de CONTRACT_RATIFICATION (CDS/API). Idéntica al comportamiento v4.B."""
    if etype == EVENT_RATIFIED:
        _validate_evidence_ref(event.get("evidence_ref"))
        review_by = event.get("review_by")
        rb = parse_utc(review_by)
        da = parse_utc(decided_at)
        if rb < da:
            raise ValidationError("review_by anterior a decided_at")
        if rb > max_review_by(decided_at):
            raise ValidationError(f"review_by excede el máximo (+{REVIEW_MAX_MONTHS} meses)")
        if "applies_to" in event:
            _validate_applies_to(event.get("applies_to"))           # v7: alcance de consumo (aditivo; los eventos históricos no lo traen)
    elif etype == EVENT_REVOKED:
        _require_exact_text(event.get("revokes_event_id"), "revokes_event_id")
        if "evidence_ref" in event or "review_by" in event or "applies_to" in event:
            raise ValidationError("un REVOKED no lleva evidence_ref, review_by ni applies_to")


def _validate_review_specifics(event: dict, etype: str, decided_at: Any) -> None:
    """Validación específica de REVIEW_RESOLUTION (Iteración II): identidad con klass + disposición por familia (en RATIFIED) +
    tokens de concurrencia (base_event_id) / reconciliación (supersedes_event_ids). Fail-closed.

    La identidad (technical_id) es JSON canónico y SIEMPRE declara una klass soportada (vale para RATIFIED y REVOKED). El campo
    `klass`/`disposition` solo existe en RATIFIED (una revocación no lleva semántica de disposición)."""
    try:
        ident = json.loads(event["subject"]["technical_id"])
    except (ValueError, TypeError, KeyError) as exc:
        raise ValidationError("technical_id de una revisión debe ser JSON canónico de la identidad") from exc
    if not isinstance(ident, dict) or ident.get("klass") not in SUPPORTED_KLASSES:
        raise ValidationError("identidad de revisión sin klass soportada en technical_id")
    if event.get("base_event_id") is not None:
        _require_exact_text(event.get("base_event_id"), "base_event_id")       # concurrencia optimista: cabeza vista
    sup = event.get("supersedes_event_ids")
    if sup is not None:
        if not isinstance(sup, list) or not sup:
            raise ValidationError("supersedes_event_ids debe ser lista no vacía")
        for s in sup:
            _require_exact_text(s, "supersedes_event_ids[]")                     # reconciliación: todas las decisiones en conflicto

    if etype == EVENT_RATIFIED:
        klass = event.get("klass")
        if klass not in SUPPORTED_KLASSES:
            raise ValidationError(f"klass {klass!r} no soportada (se exige {sorted(SUPPORTED_KLASSES)})")
        if klass != ident.get("klass"):
            raise ValidationError("klass del evento no coincide con la identidad (technical_id)")
        disp = event.get("disposition")
        if not isinstance(disp, str) or disp not in DISPOSITIONS_BY_KLASS[klass]:
            raise ValidationError(f"disposition {disp!r} inválida para klass {klass} (válidas: {sorted(DISPOSITIONS_BY_KLASS[klass])})")
        _validate_review_evidence_ref(event.get("evidence_ref"))
        rb = parse_utc(event.get("review_by"))
        da = parse_utc(decided_at)
        if rb < da:
            raise ValidationError("review_by anterior a decided_at")
        if rb > max_review_by(decided_at):
            raise ValidationError(f"review_by excede el máximo (+{REVIEW_MAX_MONTHS} meses)")
    elif etype == EVENT_REVOKED:
        _require_exact_text(event.get("revokes_event_id"), "revokes_event_id")
        if any(k in event for k in ("evidence_ref", "review_by", "disposition", "klass")):
            raise ValidationError("un REVOKED de revisión no lleva evidence_ref/review_by/disposition/klass")


# ─────────────────────────── INSTALLATION_BINDING (Installation, incremento 1) ───────────────────────────
SUPPLY_ID_RE = re.compile(r"^sup_[0-9a-f]{16}$")             # identidad EXACTA de un suministro de VanHaus (`installation-supply/v1`)
_PACKAGE_REF_KEYS = frozenset({"supply_id", "label", "root", "space"})
# Agrupación PROPIA del Hub (alternativa al suministro): miembros = flujos del Catálogo del MISMO cliente (`entry_id`, identidad estable del Catálogo).
# Identidad derivada del contenido ⇒ la misma agrupación tiene el mismo id en cualquier vínculo; cambiar los miembros es otra agrupación (nueva ratificación).
HUB_GROUPING_ID_RE = re.compile(r"^hg_[0-9a-f]{16}$")
# FLOW = el modelo solo · SELECTION = modelos del cliente elegidos (filtro opcional por LoB vigente). DOMAIN/CUSTOM: decisiones anteriores, se conservan válidas.
HUB_GROUPING_ORIGINS = frozenset({"FLOW", "SELECTION", "DOMAIN", "CUSTOM"})
_HUB_MEMBER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,199}$")
_GROUPING_REF_KEYS = frozenset({"grouping_id", "label", "members", "origin", "snapshot", "lob_filter"})
_SNAPSHOT_KEYS = frozenset({"entry_id", "name", "model", "lob", "flow_sha256", "assessment_at"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
HUB_GROUPING_MAX_MEMBERS = 50


def hub_grouping_id(client: str, members) -> str:
    """Identidad de una agrupación del Hub: `hg_` + sha256 del JSON canónico {client, miembros ordenados}[:16]. Pura."""
    body = canonical_json({"client": client, "members": sorted(set(members))})
    return "hg_" + hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def _validate_grouping_ref(ref: dict, client: str) -> None:
    if not set(ref) <= _GROUPING_REF_KEYS or not {"grouping_id", "label", "members", "origin"} <= set(ref):
        raise ValidationError("package_ref de agrupación debe ser {grouping_id, label, members, origin}")
    members = ref.get("members")
    if (not isinstance(members, list) or not 0 < len(members) <= HUB_GROUPING_MAX_MEMBERS
            or any(not isinstance(m, str) or not _HUB_MEMBER_RE.match(m) for m in members) or members != sorted(set(members))):
        raise ValidationError("package_ref.members debe ser una lista ordenada y sin repetidos de 1 a 50 flujos del Catálogo")
    if ref.get("origin") not in HUB_GROUPING_ORIGINS:
        raise ValidationError("package_ref.origin inválido")
    if not isinstance(ref.get("label"), str) or not 0 < len(ref["label"]) <= 200:
        raise ValidationError("package_ref.label debe ser texto de 1 a 200 caracteres")
    snap = ref.get("snapshot")
    if snap is not None:
        # Selección concreta conservada al ratificar: un ítem por miembro, con nombre/LoB/huellas de ESE momento (no se recalcula después).
        if not isinstance(snap, list) or [x.get("entry_id") if isinstance(x, dict) else None for x in snap] != members:
            raise ValidationError("package_ref.snapshot debe tener un ítem por miembro, en el mismo orden")
        for x in snap:
            if not set(x) <= _SNAPSHOT_KEYS or not {"entry_id", "name", "lob"} <= set(x):
                raise ValidationError("ítem de snapshot inválido")
            for k in ("name", "model", "lob", "assessment_at"):
                if k in x and (not isinstance(x[k], str) or not 0 < len(x[k]) <= 200):
                    raise ValidationError(f"snapshot.{k} debe ser texto de 1 a 200 caracteres")
            if "flow_sha256" in x and (not isinstance(x["flow_sha256"], str) or not _SHA256_RE.match(x["flow_sha256"])):
                raise ValidationError("snapshot.flow_sha256 inválido")
    if "lob_filter" in ref and (not isinstance(ref["lob_filter"], str) or not re.fullmatch(r"[A-Z_]{1,40}", ref["lob_filter"])):
        raise ValidationError("package_ref.lob_filter inválido")
    if not isinstance(ref.get("grouping_id"), str) or not HUB_GROUPING_ID_RE.match(ref["grouping_id"]) \
            or ref["grouping_id"] != hub_grouping_id(client, members):
        raise ValidationError("package_ref.grouping_id no corresponde a {client, members}")


def is_grouping_ref(ref) -> bool:
    return isinstance(ref, dict) and "grouping_id" in ref


def installation_binding_technical_id(model: str) -> str:
    """Identidad del sujeto de un vínculo: JSON canónico con klass propia ⇒ nunca colisiona con una CDS ni con una revisión."""
    _require_exact_text(model, "model")
    return canonical_json({"klass": KIND_INSTALLATION_BINDING, "model": model})


def _validate_installation_binding_specifics(event: dict, etype: str) -> None:
    """Forma de un vínculo. RATIFIED: `package_ref` = suministro `{supply_id, label?, root?, space?}` (supply_id exacto; el resto es el rótulo
    observado al vincular, solo para mostrar) o agrupación del Hub `{grouping_id, label, members, origin}` (id derivado de {client, members}). REVOKED: `revokes_event_id`. Ambos: `base_event_id` (cabeza vista) opcional. Sin evidencia, vigencia ni alcance."""
    try:
        ident = json.loads(event["subject"]["technical_id"])
    except (ValueError, TypeError, KeyError) as exc:
        raise ValidationError("technical_id de un vínculo debe ser JSON canónico de la identidad") from exc
    if not isinstance(ident, dict) or set(ident) != {"klass", "model"} or ident.get("klass") != KIND_INSTALLATION_BINDING:
        raise ValidationError("identidad de vínculo inválida (se exige {klass: INSTALLATION_BINDING, model})")
    _require_exact_text(ident.get("model"), "technical_id.model")
    if event["subject"]["technical_id"] != canonical_json(ident):
        raise ValidationError("technical_id de un vínculo no está en forma canónica")
    if event.get("base_event_id") is not None:
        _require_exact_text(event.get("base_event_id"), "base_event_id")
    if any(k in event for k in ("evidence_ref", "review_by", "applies_to", "klass", "disposition", "supersedes_event_ids")):
        raise ValidationError("un vínculo no lleva evidence_ref/review_by/applies_to/klass/disposition/supersedes_event_ids")
    if etype == EVENT_RATIFIED:
        ref = event.get("package_ref")
        if is_grouping_ref(ref):
            _validate_grouping_ref(ref, event["subject"]["client"])
        else:
            if not isinstance(ref, dict) or not set(ref) <= _PACKAGE_REF_KEYS:
                raise ValidationError("package_ref debe ser objeto {supply_id, label?, root?, space?} o una agrupación del Hub")
            if not isinstance(ref.get("supply_id"), str) or not SUPPLY_ID_RE.match(ref["supply_id"]):
                raise ValidationError("package_ref.supply_id debe ser un identificador exacto sup_<16 hex>")
            for k in ("label", "root", "space"):
                if k in ref and (not isinstance(ref[k], str) or not 0 < len(ref[k]) <= 200):
                    raise ValidationError(f"package_ref.{k} debe ser texto de 1 a 200 caracteres")
        if "revokes_event_id" in event:
            raise ValidationError("un RATIFIED de vínculo no lleva revokes_event_id")
    elif etype == EVENT_REVOKED:
        _require_exact_text(event.get("revokes_event_id"), "revokes_event_id")
        if "package_ref" in event:
            raise ValidationError("un REVOKED de vínculo no lleva package_ref")


def installation_transfer_technical_id(model: str) -> str:
    _require_exact_text(model, "model")
    return canonical_json({"klass": KIND_INSTALLATION_TRANSFER, "model": model})


_TRANSFER_PKG_KEYS = frozenset({"entry_id", "root", "supply_id", "files", "label", "space", "space_basis"})


def _validate_installation_transfer_specifics(event: dict, etype: str) -> None:
    """Autorización de transferencia: SOLO RATIFIED (append-only). Ata el vínculo vigente (`binding_event_id` + `grouping_id`) con el paquete EXACTO
    por modelo (`packages`: supply_id = huella del documento enviado). No es una firma criptográfica: es la decisión auditada del dueño."""
    try:
        ident = json.loads(event["subject"]["technical_id"])
    except (ValueError, TypeError, KeyError) as exc:
        raise ValidationError("technical_id de una transferencia debe ser JSON canónico") from exc
    if not isinstance(ident, dict) or set(ident) != {"klass", "model"} or ident.get("klass") != KIND_INSTALLATION_TRANSFER \
            or event["subject"]["technical_id"] != canonical_json(ident):
        raise ValidationError("identidad de transferencia inválida")
    if etype != EVENT_RATIFIED:
        raise ValidationError("una transferencia solo se registra como RATIFIED")
    if any(k in event for k in ("evidence_ref", "review_by", "applies_to", "klass", "disposition", "supersedes_event_ids", "package_ref", "revokes_event_id")):
        raise ValidationError("campos no admitidos en una transferencia")
    _require_exact_text(event.get("binding_event_id"), "binding_event_id")
    if not isinstance(event.get("grouping_id"), str) or not HUB_GROUPING_ID_RE.match(event["grouping_id"]):
        raise ValidationError("grouping_id inválido")
    pkgs = event.get("packages")
    if not isinstance(pkgs, list) or not 0 < len(pkgs) <= HUB_GROUPING_MAX_MEMBERS:
        raise ValidationError("packages debe listar de 1 a 50 paquetes")
    for x in pkgs:
        if not isinstance(x, dict) or not set(x) <= _TRANSFER_PKG_KEYS or not {"entry_id", "root", "supply_id", "files"} <= set(x):
            raise ValidationError("paquete de transferencia inválido")
        if not isinstance(x["supply_id"], str) or not SUPPLY_ID_RE.match(x["supply_id"]):
            raise ValidationError("packages.supply_id inválido")
        if not isinstance(x["files"], int) or not 0 < x["files"] <= 500:
            raise ValidationError("packages.files inválido")
        if "space_basis" in x and x["space_basis"] not in SOURCE_SPACE_BASES:
            raise ValidationError("packages.space_basis inválido")
        for k in ("entry_id", "root", "label", "space"):
            if k in x and (not isinstance(x[k], str) or not 0 < len(x[k]) <= 200):
                raise ValidationError(f"packages.{k} inválido")


def installation_source_space_technical_id(model: str) -> str:
    """Identidad de la confirmación del Space de ORIGEN de un modelo (el Space SAP desde el que se publicó; nunca el destino)."""
    return canonical_json({"klass": KIND_INSTALLATION_SOURCE_SPACE, "model": model})


def _validate_installation_source_space_specifics(event: dict, etype: str) -> None:
    """Confirmación explícita del dueño del Space de origen de UN modelo, cuando no hay procedencia acreditada. SOLO RATIFIED (append-only; la
    última confirmación vale). Es una declaración atribuida, no evidencia de publicación."""
    try:
        ident = json.loads(event["subject"]["technical_id"])
    except (ValueError, TypeError, KeyError) as exc:
        raise ValidationError("technical_id de un Space de origen debe ser JSON canónico") from exc
    if not isinstance(ident, dict) or set(ident) != {"klass", "model"} or ident.get("klass") != KIND_INSTALLATION_SOURCE_SPACE \
            or event["subject"]["technical_id"] != canonical_json(ident):
        raise ValidationError("identidad de Space de origen inválida")
    if etype != EVENT_RATIFIED:
        raise ValidationError("un Space de origen solo se registra como RATIFIED")
    if any(k in event for k in ("evidence_ref", "review_by", "applies_to", "klass", "disposition", "supersedes_event_ids", "package_ref",
                                "revokes_event_id", "packages", "grouping_id", "binding_event_id")):
        raise ValidationError("campos no admitidos en un Space de origen")
    if not isinstance(event.get("source_space"), str) or not SOURCE_SPACE_RE.match(event["source_space"]):
        raise ValidationError("source_space inválido")


def build_installation_source_space(*, event_id: str, client: str, model: str, source_space: str, rationale: str, actor: str,
                                    decided_at: str) -> dict:
    event = {"schema": SCHEMA, "event_id": event_id, "event": EVENT_RATIFIED, "kind": KIND_INSTALLATION_SOURCE_SPACE,
             "subject": {"client": client, "technical_id": installation_source_space_technical_id(model)},
             "source_space": source_space, "rationale": rationale, "actor": actor, "decided_at": decided_at}
    validate_event(event)
    return event


def build_installation_transfer(*, event_id: str, client: str, model: str, binding_event_id: str, grouping_id: str, packages: list[dict],
                                rationale: str, actor: str, decided_at: str) -> dict:
    event = {"schema": SCHEMA, "event_id": event_id, "event": EVENT_RATIFIED, "kind": KIND_INSTALLATION_TRANSFER,
             "subject": {"client": client, "technical_id": installation_transfer_technical_id(model)},
             "binding_event_id": binding_event_id, "grouping_id": grouping_id, "packages": packages,
             "rationale": rationale, "actor": actor, "decided_at": decided_at}
    validate_event(event)
    return event


def build_installation_binding(*, event_id: str, client: str, model: str, package_ref: dict, rationale: str, actor: str, decided_at: str,
                               base_event_id: str | None = None, request_id: str | None = None) -> dict:
    """Arma (y valida) un vínculo RATIFIED. `event_id`/`decided_at`/`actor` los impone el backend."""
    event = {"schema": SCHEMA, "event_id": event_id, "event": EVENT_RATIFIED, "kind": KIND_INSTALLATION_BINDING,
             "subject": {"client": client, "technical_id": installation_binding_technical_id(model)},
             "package_ref": dict(package_ref) if isinstance(package_ref, dict) else package_ref,
             "rationale": rationale, "actor": actor, "decided_at": decided_at}
    if base_event_id is not None:
        event["base_event_id"] = base_event_id
    if request_id is not None:
        event["request_id"] = request_id
    validate_event(event)
    return event


def build_installation_unbinding(*, event_id: str, client: str, model: str, revokes_event_id: str, rationale: str, actor: str,
                                 decided_at: str, request_id: str | None = None) -> dict:
    """Arma (y valida) la revocación de un vínculo (append-only; nunca edita el RATIFIED). La cabeza vista es el vínculo que revoca."""
    event = {"schema": SCHEMA, "event_id": event_id, "event": EVENT_REVOKED, "kind": KIND_INSTALLATION_BINDING,
             "subject": {"client": client, "technical_id": installation_binding_technical_id(model)},
             "revokes_event_id": revokes_event_id, "base_event_id": revokes_event_id,
             "rationale": rationale, "actor": actor, "decided_at": decided_at}
    if request_id is not None:
        event["request_id"] = request_id
    validate_event(event)
    return event


# ─────────────────────────── constructores puros (sin I/O/reloj/azar) ───────────────────────────

def build_ratification(*, event_id: str, subject: dict, rationale: str, actor: str, decided_at: str,
                       canonical_evidence: dict | None = None, evidence_ref_override: dict | None = None,
                       review_by: str | None = None, traceability: dict | None = None, request_id: str | None = None,
                       applies_to: list[str] | None = None) -> dict:
    """Arma (y valida) un evento RATIFIED. `event_id`/`decided_at`/`actor` los IMPONE el backend. Evidencia: pasar
    `evidence_ref_override` ya armado (per-CDS, B3 → `cds_evidence_ref`) o `canonical_evidence` (nivel perfil, compat).
    `request_id` = token de idempotencia (A). `review_by` def +12m. `traceability` es contexto, NO amplía alcance (D4)."""
    ref = evidence_ref_override if evidence_ref_override is not None else evidence_ref(canonical_evidence)
    event = {
        "schema": SCHEMA,
        "event_id": event_id,
        "event": EVENT_RATIFIED,
        "kind": KIND_CONTRACT_RATIFICATION,
        "subject": dict(subject) if isinstance(subject, dict) else subject,   # tal cual lo da el llamador → validate_event rechaza claves extra/comodines
        "evidence_ref": ref,
        "rationale": rationale,
        "actor": actor,
        "decided_at": decided_at,
        "review_by": review_by or default_review_by(decided_at),
    }
    if traceability is not None:
        event["traceability"] = traceability
    if request_id is not None:
        event["request_id"] = request_id
    if applies_to is not None:
        event["applies_to"] = sorted(applies_to) if isinstance(applies_to, (list, tuple, set, frozenset)) else applies_to   # forma canónica; validate_event rechaza lo demás
    validate_event(event)
    return event


def build_revocation(*, event_id: str, subject: dict, revokes_event_id: str, rationale: str, actor: str,
                     decided_at: str, request_id: str | None = None) -> dict:
    """Arma (y valida) un evento REVOKED (D5): motivo obligatorio; apunta al RATIFIED que revoca; nunca edita el original. `request_id` = idempotencia (A)."""
    event = {
        "schema": SCHEMA,
        "event_id": event_id,
        "event": EVENT_REVOKED,
        "kind": KIND_CONTRACT_RATIFICATION,
        "subject": dict(subject) if isinstance(subject, dict) else subject,   # idem: validación fail-closed en validate_event
        "revokes_event_id": revokes_event_id,
        "rationale": rationale,
        "actor": actor,
        "decided_at": decided_at,
    }
    if request_id is not None:
        event["request_id"] = request_id
    validate_event(event)
    return event


# ─────────────────────────── constructores REVIEW_RESOLUTION (Iteración II) ───────────────────────────

def build_review_resolution(*, event_id: str, subject: dict, klass: str, disposition: str, digest: str, rationale: str,
                            actor: str, decided_at: str, review_by: str | None = None, base_event_id: str | None = None,
                            supersedes_event_ids: list | None = None, traceability: dict | None = None,
                            request_id: str | None = None) -> dict:
    """Arma (y valida) una resolución de revisión (RATIFIED/REVIEW_RESOLUTION). `digest` = huella material por revisión
    (sha256 hex) que calcula la capa de evidencia/ops; aquí solo se referencia. `base_event_id` = cabeza vista (concurrencia);
    `supersedes_event_ids` = decisiones que reconcilia (append-only). `event_id`/`decided_at`/`actor` los impone el backend."""
    event = {
        "schema": SCHEMA,
        "event_id": event_id,
        "event": EVENT_RATIFIED,
        "kind": KIND_REVIEW_RESOLUTION,
        "subject": dict(subject) if isinstance(subject, dict) else subject,
        "klass": klass,
        "disposition": disposition,
        "evidence_ref": {"algo": DIGEST_ALGO, "fields": list(REVIEW_DIGEST_FIELDS), "digest": digest},
        "rationale": rationale,
        "actor": actor,
        "decided_at": decided_at,
        "review_by": review_by or default_review_by(decided_at),
    }
    if base_event_id is not None:
        event["base_event_id"] = base_event_id
    if supersedes_event_ids is not None:
        event["supersedes_event_ids"] = list(supersedes_event_ids)
    if traceability is not None:
        event["traceability"] = traceability
    if request_id is not None:
        event["request_id"] = request_id
    validate_event(event)
    return event


def build_review_revocation(*, event_id: str, subject: dict, revokes_event_id: str, rationale: str, actor: str,
                            decided_at: str, base_event_id: str | None = None, request_id: str | None = None) -> dict:
    """Arma (y valida) una revocación de resolución de revisión (REVOKED/REVIEW_RESOLUTION, append-only): nunca edita el original."""
    event = {
        "schema": SCHEMA,
        "event_id": event_id,
        "event": EVENT_REVOKED,
        "kind": KIND_REVIEW_RESOLUTION,
        "subject": dict(subject) if isinstance(subject, dict) else subject,
        "revokes_event_id": revokes_event_id,
        "rationale": rationale,
        "actor": actor,
        "decided_at": decided_at,
    }
    if base_event_id is not None:
        event["base_event_id"] = base_event_id
    if request_id is not None:
        event["request_id"] = request_id
    validate_event(event)
    return event


# ─────────────────────────── estado derivado (tres dimensiones + principal) ───────────────────────────

def _sorted_events(events: list[dict]) -> list[dict]:
    """Orden determinista por (decided_at, event_id)."""
    return sorted(events, key=lambda e: (parse_utc(e.get("decided_at")), str(e.get("event_id") or "")))


UNSCOPED_LANE = None        # carril histórico: ratificaciones SIN `applies_to` (semántica v4.B exacta)


def _target(e: dict, by_id: dict) -> dict | None:
    t = by_id.get(e.get("revokes_event_id"))
    return t if t is not None and t.get("event") == EVENT_RATIFIED else None


def event_lanes(e: dict, by_id: dict) -> frozenset:
    """Carriles de vigencia a los que pertenece un evento. RATIFIED sin alcance → carril histórico (``UNSCOPED_LANE``); con alcance → un carril por
    modelo declarado. REVOKED → los carriles de la ratificación que revoca (si el objetivo no existe o no es un RATIFIED: carril histórico, como siempre)."""
    if e.get("event") == EVENT_RATIFIED:
        return frozenset(e["applies_to"]) if e.get("applies_to") else frozenset({UNSCOPED_LANE})
    t = _target(e, by_id)
    return event_lanes(t, by_id) if t is not None else frozenset({UNSCOPED_LANE})


def scoped_lanes(events: list[dict]) -> list[str]:
    """Modelos con carril propio (aparecen en algún `applies_to`)."""
    return sorted({m for e in events if e.get("event") == EVENT_RATIFIED for m in (e.get("applies_to") or ())})


_LANE_KEYS = ("decision", "evidence", "review", "principal", "effective_review_by", "ratified_event_id")


def summary_status(events: list[dict], current_contract_digest: str | None, now: datetime) -> dict:
    """Estado de PRESENTACIÓN de una fuente (inventario / ficha). NO es el estado de vigencia que consume el scoring (ese es ``derive_status`` por carril).
    · Sin ratificaciones acotadas: EXACTAMENTE ``derive_status`` (histórico), sin claves nuevas.
    · Con carriles acotados: el estado histórico + ``scoped`` {modelo: estado del carril} + ``lanes`` (HISTORICAL_AND_SCOPED | SCOPED_ONLY).
      Si NO hay decisión histórica, la fuente no se presenta como NONE: ``RATIFIED_SCOPED`` si algún carril está vigente (evidencia/revisión = la PEOR de
      los carriles vigentes; principal = STALE > UNKNOWN > REVIEW_DUE > RATIFIED_SCOPED) o ``REVOKED`` si todos fueron revocados."""
    hist = derive_status(events, current_contract_digest, now)
    lanes = scoped_lanes(events)
    if not lanes:
        return hist
    scoped = {m: derive_status(events, current_contract_digest, now, lane=m) for m in lanes}
    out = dict(hist)
    out["scoped"] = {m: {k: s.get(k) for k in _LANE_KEYS} for m, s in scoped.items()}
    out["lanes"] = "SCOPED_ONLY" if hist["decision"] == DECISION_NONE else "HISTORICAL_AND_SCOPED"
    if hist["decision"] != DECISION_NONE:
        return out
    live = [s for s in scoped.values() if s["decision"] == DECISION_RATIFIED]
    if not live:
        out.update(decision=DECISION_REVOKED, principal=PRINCIPAL_REVOKED, evidence=EVIDENCE_NA, review=REVIEW_NA)
        return out
    ev = {s["evidence"] for s in live}
    evidence = EVIDENCE_STALE if EVIDENCE_STALE in ev else (EVIDENCE_UNKNOWN if EVIDENCE_UNKNOWN in ev else EVIDENCE_MATCH)
    review = REVIEW_DUE if any(s["review"] == REVIEW_DUE for s in live) else REVIEW_CURRENT
    principal = (PRINCIPAL_EVIDENCE_STALE if evidence == EVIDENCE_STALE else PRINCIPAL_EVIDENCE_UNKNOWN if evidence == EVIDENCE_UNKNOWN
                 else PRINCIPAL_REVIEW_DUE if review == REVIEW_DUE else DECISION_RATIFIED_SCOPED)
    out.update(decision=DECISION_RATIFIED_SCOPED, evidence=evidence, review=review, principal=principal,
               effective_review_by=min(parse_utc(s["effective_review_by"]) for s in live).isoformat())
    return out


def derive_status(events: list[dict], current_contract_digest: str | None, now: datetime, lane: str | None = UNSCOPED_LANE) -> dict:
    """Estado derivado de UN subject (eventos ya filtrados por subject), calculado en lectura — NUNCA se almacena (D7).

    CARRILES (v7, `applies_to`): la vigencia se deriva POR CARRIL, nunca por subject completo. ``lane=None`` (por defecto) = carril HISTÓRICO: solo
    ratificaciones SIN alcance y las revocaciones que las apuntan — con SOLO eventos históricos el resultado es idéntico al de siempre. ``lane="<AM>"`` =
    carril del consumidor declarado: ratificaciones cuyo `applies_to` lo incluye y las revocaciones de ESAS ratificaciones; en un carril acotado una
    revocación solo surte efecto si apunta a la ratificación VIGENTE del carril (revocar una ya reemplazada no apaga la renovación). Una ratificación
    acotada NUNCA altera el carril histórico ni el de otro consumidor, y viceversa.

    Devuelve tres dimensiones que COEXISTEN + un `principal` solo para presentación:
      decision: NONE | RATIFIED | REVOKED
      evidence: MATCH | STALE | UNKNOWN | NA   (NA si no hay ratificación vigente; UNKNOWN si no se dispone del digest vigente)
      review:   CURRENT | DUE | NA             (DUE NO es caducidad: la ratificación sigue vigente)
      principal: REVOKED > EVIDENCE_STALE > REVIEW_DUE > RATIFIED > NONE
    `now` debe ser datetime aware (UTC)."""
    for e in events:
        validate_event(e)
    if now.tzinfo is None:
        raise ValidationError("now debe ser datetime aware (UTC)")

    by_id = {e.get("event_id"): e for e in events}
    ordered = [e for e in _sorted_events(events) if lane in event_lanes(e, by_id)]
    decision = DECISION_NONE
    active: dict | None = None            # última ratificación vigente (None si revocada o inexistente)
    for e in ordered:
        if e["event"] == EVENT_RATIFIED:
            decision, active = DECISION_RATIFIED, e
        elif e["event"] == EVENT_REVOKED:
            if lane is not UNSCOPED_LANE and (active is None or e.get("revokes_event_id") != active.get("event_id")):
                continue                  # carril acotado: revocar una ratificación ya reemplazada (o ya revocada) no cambia el carril
            decision, active = DECISION_REVOKED, None

    evidence = EVIDENCE_NA
    review = REVIEW_NA
    effective_review_by = None
    ratified_event_id = None
    if decision == DECISION_RATIFIED and active is not None:
        ratified_event_id = active["event_id"]
        effective_review_by = active["review_by"]
        if current_contract_digest is None:
            evidence = EVIDENCE_UNKNOWN
        elif current_contract_digest == active["evidence_ref"]["digest"]:
            evidence = EVIDENCE_MATCH
        else:
            evidence = EVIDENCE_STALE
        review = REVIEW_DUE if now > parse_utc(active["review_by"]) else REVIEW_CURRENT

    if decision == DECISION_REVOKED:
        principal = PRINCIPAL_REVOKED
    elif decision == DECISION_NONE:
        principal = PRINCIPAL_NONE
    elif evidence == EVIDENCE_STALE:
        principal = PRINCIPAL_EVIDENCE_STALE
    elif evidence == EVIDENCE_UNKNOWN:
        principal = PRINCIPAL_EVIDENCE_UNKNOWN          # ratificación vigente con evidencia no verificable (≠ revocación/vencimiento)
    elif review == REVIEW_DUE:
        principal = PRINCIPAL_REVIEW_DUE
    else:
        principal = PRINCIPAL_RATIFIED

    return {
        "decision": decision,
        "evidence": evidence,
        "review": review,
        "principal": principal,
        "effective_review_by": effective_review_by,
        "ratified_event_id": ratified_event_id,
    }
