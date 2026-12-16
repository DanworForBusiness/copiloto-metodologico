"""REMOTE del Assessment (GOVERNED y AD_HOC): el servicio metodológico externo es el EJECUTOR de la operación; el Hub conserva identidad, autorización,
ratificaciones, persistencia y publicación.

Habilitación (CIS-01, ``vanhaus_adoption.resolve``): configuración de integración completa y válida ⇒ REMOTE para todos los clientes que el Hub gobierna;
ausente ⇒ LOCAL (``probe`` devuelve ``None``); parcial o inválida ⇒ error explícito ``CONFIG_INVALID:<motivo>`` (nunca LOCAL implícito). Sin fallback LOCAL.

Camino satisfactorio (el motor LOCAL NO corre: ni ``_engine_assess`` ni ``_structural_for`` ni ``_derive_judgment``):
 1. Gobernanza de reemplazo del Hub ANTES de transmitir (misma semántica que ``judgment_for_replacement``): transición en curso ⇒ abstención sin tráfico;
    ``ratified_contracts`` = decisiones CONSUMIDAS por el Juicio vigente (exactamente lo que LOCAL reaplicaría); Juicio previo no vigente ⇒ abstención.
 2. Request ``assessment-request/v1`` GOVERNED con ``build_request_governed`` (HCA-3.1: mismas fichas, proyección API-D07, ``governed_names`` de
    ``_governed_for``, límites del contrato) y ruleset ACTIVO del Hub. Una sola solicitud, sin reintentos (cliente HCA-1, taxonomía API-D09).
 3. Validación ANTES de persistir: operación GOVERNED/BASELINE_PARITY ``SUCCEEDED``; identidad del modelo; identidad de la evidencia (``pool_signature``
    remota == firma LOCAL de los MISMOS archivos enviados); esquema del perfil; Juicio ``SUCCEEDED`` con el ruleset pedido; sidecar ligado al perfil;
    decisiones reaplicadas (``_verify_consumed_decision`` sobre las hojas del perfil remoto + ``lost_decisions``).
 4. El llamador persiste UN sobre (misma llave: una sola versión viva) con ``execution_provenance`` (ejecutor ``VANHAUS_REMOTE``, execution_id, digest).
Fallos: ``RemoteFailure`` (técnico o de admisibilidad: NUNCA ND, NUNCA reemplaza un resultado válido). ``ReplacementAbstained``: gobernanza (sin escribir).
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

EXECUTOR_REMOTE = "VANHAUS_REMOTE"
EXECUTOR_LOCAL_FALLBACK = "LOCAL_FALLBACK"          # solo lectura de sobres HISTÓRICOS (el fallback LOCAL explícito se retiró en CIS-01)
PROVENANCE_CONTRACT = "execution-provenance/v1"
PATH_GOVERNED, PARITY_MODE = "GOVERNED", "BASELINE_PARITY"

# Códigos de fallo REMOTE (estables; nunca juicios metodológicos)
PROBE_ERROR = "PROBE_ERROR"
CONTEXT_EXCLUDED = "CONTEXT_EXCLUDED"
WRITE_LOCK_HELD = "WRITE_LOCK_HELD"
CONFIG_INVALID = "CONFIG_INVALID"
LIMIT_EXCEEDED = "LIMIT_EXCEEDED"
POOL_UNAVAILABLE = "POOL_UNAVAILABLE"
REMOTE_NOT_SUCCEEDED = "REMOTE_NOT_SUCCEEDED"
RESPONSE_INADMISSIBLE = "RESPONSE_INADMISSIBLE"
EVIDENCE_IDENTITY_MISMATCH = "EVIDENCE_IDENTITY_MISMATCH"
MODEL_IDENTITY_MISMATCH = "MODEL_IDENTITY_MISMATCH"
PROFILE_INVALID = "PROFILE_INVALID"
JUDGMENT_INADMISSIBLE = "JUDGMENT_INADMISSIBLE"
SIDECAR_BINDING_MISMATCH = "SIDECAR_BINDING_MISMATCH"

DOMAIN_OUTCOME = "DOMAIN_OUTCOME"
# Desenlaces de DOMINIO que VanHaus informa como REJECTED (app/kernel/assessment/core.py) ↔ códigos LOCAL del Hub: NO son fallos técnicos.
DOMAIN_OUTCOMES = {"UNKNOWN_TERMINAL_MODEL": "AM_NOT_TERMINAL", "CLIENT_NOT_FOUND": "POOL_UNAVAILABLE", "UNKNOWN_ROOT_OBJECT": "ROOT_NOT_IN_EVIDENCE"}

FAILURE_MESSAGE = ("El motor metodológico no ejecutó satisfactoriamente el assessment ({code}). Se conserva el resultado vigente; no se generó un resultado nuevo. "
                   "Reintentá más tarde; si persiste, avisá al equipo.")


class RemoteFailure(Exception):
    """VanHaus no ejecutó satisfactoriamente la operación (técnico o respuesta inadmisible). ``code`` estable; ``error`` = metadatos API-D09."""

    def __init__(self, code: str, *, error: dict | None = None, execution_id: str | None = None):
        super().__init__(code)
        self.code, self.error, self.execution_id = code, error, execution_id


@dataclass
class RemoteGoverned:
    state: str                                   # ASSESSED | NOT_APPLICABLE | INDETERMINATE (resultado del motor remoto)
    profile: dict
    meta: dict
    judgment: dict | None
    sidecar: dict | None
    pool_signature: str
    carried: dict
    provenance: dict
    record: dict = field(default_factory=dict)
    ratified: list = field(default_factory=list)  # ratified_contracts ENVIADOS (decisiones consumidas del Juicio vigente)
    domain_code: str | None = None               # solo DOMAIN_OUTCOME: código LOCAL equivalente (AM_NOT_TERMINAL / POOL_UNAVAILABLE / ROOT_NOT_IN_EVIDENCE)


def _probe() -> dict | None:
    """Contenedor REMOTE según el ejecutor de la operación (sin red): ``None`` = LOCAL; ``excluded`` = error explícito de configuración."""
    from webapp.services import vanhaus_adoption as adoption
    ex = adoption.resolve()
    if ex.local:
        return None
    return {"excluded": ex.error_code}                                   # None si REMOTE; CONFIG_INVALID:<motivo> si INVALID


def probe(client: str, client_dir: str, *, connection_spaces: Any = None) -> dict | None:
    """Contenedor REMOTE GOVERNED (todos los clientes gobernados; ``connection_spaces`` se transporta en la actualización gobernada)."""
    return _probe()


def _record(rec: dict) -> None:
    try:
        from webapp.services import vanhaus_telemetry as TL
        TL.write("assessment", PATH_GOVERNED, rec)
    except Exception as exc:  # noqa: BLE001
        log.warning("vanhaus_remote registro omitido: %s", type(exc).__name__)


def _transport_plan(rec: dict, transport: Any = None) -> Any:
    """Plan de transporte NEGOCIADO de la operación (CIS-01): el de la validación temprana del ámbito, o una consulta de capacidades. Un fallo es un
    fallo técnico ``CAPABILITIES:<código>`` SIN enviar la operación (sin downgrade ni reintento)."""
    from webapp.services import vanhaus_adoption as adoption
    try:
        plan = adoption.transport_plan(transport=transport)
    except adoption.PreflightError as exc:
        raise _fail(rec, exc.code, error=exc.error) from None
    rec["transport"] = plan.record()
    return plan


def _send(client: Any, body: bytes, plan: Any, rec: dict) -> Any:
    """UNA solicitud con el plan fijado (sin reintentos). Registra encoding y tamaños también si falla (rechazo local por capacidad incluido).
    Un resultado CONSUMIDO queda guardado hasta que el Hub lo persiste (``release``): si el proceso se corta en el medio, el próximo intento por la
    misma solicitud lo aplica sin volver a pedirlo."""
    from webapp.services import vanhaus_client as vh
    ledger, ref, operation = vh.GovernedLedger.for_config(), rec["client_ref"], hashlib.sha256(body).hexdigest()
    case = rec.get("case") or {}
    label = " · ".join(str(v) for v in (case.get("client_dir"), case.get("terminal_am") or case.get("root_object")) if v)
    try:
        kept = ledger.kept_result("assessment", ref, operation)
        if kept:
            doc, entry = vh._json(kept["data"]), kept["entry"]
            rec["transport"] = {**(rec.get("transport") or {}), "mode": "GOVERNED", "recovered": True, "governed_execution_id": entry.get("execution_id")}
            return vh.Response(status=200, body=doc, execution_id=doc.get("execution_id") or entry.get("execution_id"),
                               response_bytes=len(kept["data"]), rtt_s=0.0)
        resp = client.assess(body, plan=plan, client_ref=ref, label=label, keep=lambda entry, data: ledger.keep_result(entry, ref, operation, data))
    except vh.VanHausError as exc:
        rec["transport"] = {**(rec.get("transport") or {}), **(client.last_transport or {})}
        code = vh.failure_code(exc)
        if exc.code == vh.LIMIT_EXCEEDED:
            code = f"{LIMIT_EXCEEDED}:{exc.reason}"                    # mismo código que los pre-chequeos del constructor
        rec["execution_id"] = getattr(exc, "execution_id", None)
        raise _fail(rec, code, error=exc.as_record(), execution_id=rec["execution_id"]) from None
    rec["transport"] = {**(rec.get("transport") or {}), **(resp.transport or {})}
    return resp


def release(provenance: dict | None) -> None:
    """El Assessment de ESA solicitud quedó persistido en el Hub: su resultado guardado ya no hace falta. Nunca lanza."""
    p = provenance or {}
    if p.get("executor") != EXECUTOR_REMOTE or not p.get("client_ref") or not p.get("request_digest"):
        return
    from webapp.services import vanhaus_client as vh
    try:
        vh.GovernedLedger.for_config().release_results("assessment", [p["client_ref"]], operation=p["request_digest"])
    except Exception as exc:  # noqa: BLE001
        log.warning("vanhaus_remote assessment: no se pudo descartar el resultado guardado: %s", type(exc).__name__)


def _resources(body: Any) -> dict | None:
    from webapp.services import vanhaus_observability as OBS
    return OBS.resources_summary(body)


def _observe(rec: dict, capability: str, op: Any) -> None:
    """OBS-01 B2/B3: diagnóstico saneado (también en fallos y desenlaces de dominio) + bloque para el log operativo. Nunca altera el resultado."""
    try:
        from webapp.services import vanhaus_observability as OBS
        rec["diagnostic"] = OBS.diagnostic(code=rec.get("error_code"), execution_id=rec.get("execution_id"), operation=op)
        OBS.record(capability, execution_id=rec.get("execution_id"),
                   status=((op or {}).get("execution") or {}).get("status") if isinstance(op, dict) and op else "NOT_EXECUTED",
                   diag=rec["diagnostic"], resources=rec.get("resources"),
                   hub={"total_s": rec["durations_s"].get("total"), "rtt_s": rec["durations_s"].get("rtt"), "build_s": rec["durations_s"].get("build"),
                        "response_bytes": rec["sizes"].get("response_bytes"), "body_bytes": rec["sizes"].get("body_bytes")})
    except Exception as exc:  # noqa: BLE001
        log.warning("vanhaus_remote observabilidad omitida: %s", type(exc).__name__)


def _fail(rec: dict, code: str, **kw) -> RemoteFailure:
    rec.update(comparison=None, error_code=code, error=kw.get("error"))
    return RemoteFailure(code, **kw)


def execute(res: Any, am: str, previous: dict | None, *, probe_info: dict, transport: Any = None, connection_spaces: list[str] | None = None,
            allow_write_lock: bool = False) -> RemoteGoverned:
    """Ejecuta el Assessment GOVERNED de ``am`` en VanHaus y devuelve el resultado VALIDADO (sin persistir). Lanza ``ReplacementAbstained`` (gobernanza,
    sin tráfico salvo la verificación posterior de decisiones) o ``RemoteFailure``. Registra SIEMPRE una línea v2 en ``governed.jsonl``."""
    from tools.catalog.modeling_assessment import profile as ma_profile
    from tools.catalog.modeling_assessment import shadow as ma_shadow
    from webapp.services import assessment_service as asvc
    from webapp.services import judgment_decisions as jd
    from webapp.services import vanhaus_client as vh
    from webapp.services import vanhaus_request as VR

    t0 = time.perf_counter()
    rec: dict[str, Any] = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "path": PATH_GOVERNED, "executor": EXECUTOR_REMOTE,
                           "client_ref": vh.operation_ref("assessment", PATH_GOVERNED, res.client_dir, am),
                           "case": {"client_dir": res.client_dir, "terminal_am": am}, "ruleset": None, "execution_id": None, "comparison": None,
                           "error_code": None, "error": None, "signatures": {}, "diff_paths": [], "durations_s": {}, "sizes": {}}
    op: Any = None                                                       # OBS-01: operación del motor (diagnóstico de un fallo)
    try:
        if probe_info.get("excluded"):
            raise _fail(rec, probe_info["excluded"])
        # 1. gobernanza de reemplazo ANTES de transmitir (misma semántica que judgment_for_replacement)
        carried: dict = {}
        consumed: list[dict] = []
        prev_judgment = None
        if previous:
            if previous.get("judgment_candidate"):
                raise asvc.ReplacementAbstained("RULESET_ACTIVATION_IN_PROGRESS")
            if previous.get("judgment_review"):
                raise asvc.ReplacementAbstained("DECISION_PENDING_REEVALUATION")
            carried = {k: previous[k] for k in asvc._SIBLINGS_CARRIED if previous.get(k) is not None}
            prev_judgment = previous.get("judgment")
            consumed = jd.consumed(prev_judgment)
            if consumed and not asvc.judgment_is_current_version(prev_judgment):
                raise asvc.ReplacementAbstained("PREVIOUS_JUDGMENT_NOT_CURRENT")
        rec["sizes"]["ratified_contracts"] = len(consumed)
        if VR.write_lock_held() and not allow_write_lock:              # fuera de la unidad de publicación: jamás red con el writer_lock retenido
            raise _fail(rec, WRITE_LOCK_HELD)
        settings, why = vh.settings_from_config()
        if settings is None:
            raise _fail(rec, f"{CONFIG_INVALID}:{why}")
        ruleset = asvc.active_ruleset()
        rec["ruleset"] = ruleset
        pool = Path(res.pool_root)
        governed_names = asvc._governed_for(pool, res.client_dir) or None
        rec["sizes"]["governed_names"] = len(governed_names or {})
        client = vh.VanHausClient(settings, transport=transport)
        plan = _transport_plan(rec, transport)                             # CIS-01: representación y límites negociados ANTES de construir
        # 2. request GOVERNED (pieza homologada HCA-3.1) + firma LOCAL de la evidencia EXACTA enviada
        try:
            tb = time.perf_counter()
            body, sizes, files = VR.build_request_governed(pool, res.client_dir, res.domain_dir, terminal_am=am, ruleset=ruleset,
                                                           ratified=consumed, governed_names=governed_names, client_ref=rec["client_ref"],
                                                           connection_spaces=connection_spaces, **VR.limits_of(plan))
            local_sig = ma_shadow.pool_signature(pool, files)
            rec["sizes"].update(sizes)
            rec["durations_s"]["build"] = round(time.perf_counter() - tb, 3)
        except VR.RequestLimit as exc:
            raise _fail(rec, f"{LIMIT_EXCEEDED}:{exc.reason}") from None
        except Exception as exc:  # noqa: BLE001
            raise _fail(rec, f"{POOL_UNAVAILABLE}:{type(exc).__name__}") from None
        request_digest = hashlib.sha256(body).hexdigest()
        # 3. UNA solicitud (sin reintentos; taxonomía API-D09 del cliente HCA-1)
        resp = _send(client, body, plan, rec)
        del body
        eid = resp.execution_id or (resp.body.get("execution_id") if isinstance(resp.body, dict) else None)
        rec["execution_id"] = eid
        rec["durations_s"]["rtt"] = round(resp.rtt_s, 3)
        rec["sizes"]["response_bytes"] = resp.response_bytes
        rec["resources"] = _resources(resp.body)
        op = resp.body.get("operation") or {}
        # 4. admisibilidad e identidad ANTES de persistir
        ex = op.get("execution") or {}
        if op.get("path") != PATH_GOVERNED or op.get("mode") != PARITY_MODE:
            raise _fail(rec, f"{RESPONSE_INADMISSIBLE}:PATH_OR_MODE", execution_id=eid)
        if ex.get("status") == "REJECTED" and ex.get("error_code") in DOMAIN_OUTCOMES:   # desenlace de DOMINIO del motor: misma semántica que LOCAL
            rec.update(error_code=f"DOMAIN:{DOMAIN_OUTCOMES[ex['error_code']]}")
            return RemoteGoverned(state=DOMAIN_OUTCOME, profile={}, meta={}, judgment=None, sidecar=None, pool_signature=local_sig, carried=carried,
                                  provenance=_provenance(eid, resp, op, ruleset, request_digest, local_sig, consumed, rec, connection_spaces),
                                  record=rec, domain_code=DOMAIN_OUTCOMES[ex["error_code"]])
        if ex.get("status") != "SUCCEEDED":
            raise _fail(rec, f"{REMOTE_NOT_SUCCEEDED}:{ex.get('status')}:{ex.get('stage')}:{ex.get('error_code')}", execution_id=eid)
        assessed = op.get("assessment") or {}
        doc, meta = assessed.get("assessment"), assessed.get("meta") or {}
        if not isinstance(doc, dict) or not isinstance(meta, dict):
            raise _fail(rec, f"{RESPONSE_INADMISSIBLE}:ASSESSMENT", execution_id=eid)
        scope = doc.get("scope") or {}
        remote_sig = scope.get("pool_signature") or meta.get("pool_signature")
        if remote_sig != local_sig or (meta.get("pool_signature") not in (None, local_sig)):
            raise _fail(rec, EVIDENCE_IDENTITY_MISMATCH, execution_id=eid)
        state = doc.get("assessment_state")
        if state in ("NOT_APPLICABLE", "INDETERMINATE"):
            if op.get("judgment_invoked") or op.get("judgment") is not None:
                raise _fail(rec, f"{RESPONSE_INADMISSIBLE}:JUDGMENT_ON_{state}", execution_id=eid)
            judgment, sidecar = None, None
        elif state == "ASSESSED":
            if scope.get("terminal_analytic_model") != am:
                raise _fail(rec, MODEL_IDENTITY_MISMATCH, execution_id=eid)
            try:
                ma_profile.validate_assessment(doc)
            except Exception as exc:  # noqa: BLE001
                raise _fail(rec, f"{PROFILE_INVALID}:{type(exc).__name__}", execution_id=eid) from None
            jo = op.get("judgment") or {}
            judgment = jo.get("judgment")
            if (jo.get("execution") or {}).get("status") != "SUCCEEDED" or not isinstance(judgment, dict) \
                    or judgment.get("ruleset_version") != ruleset or not judgment.get("output_signature"):
                raise _fail(rec, JUDGMENT_INADMISSIBLE, execution_id=eid)
            sidecar = (op.get("structural_evidence") or {}).get("sidecar")
            if sidecar is not None and (sidecar.get("binding") or {}).get("artifact_signature") != asvc._artifact_signature(doc):
                raise _fail(rec, SIDECAR_BINDING_MISMATCH, execution_id=eid)
            if consumed:                                                # decisiones reaplicadas y verificadas contra la evidencia NUEVA (remota)
                ce = doc.get("canonical_evidence") or {}
                leaves = {str(lf.get("leaf")): lf for lf in ((ce.get("source_contract_classes") or {}).get("leaves") or ()) if isinstance(lf, dict)}
                when = datetime.now(timezone.utc)
                for item in consumed:
                    asvc._verify_consumed_decision(str(previous.get("client") or ""), item, leaves, when, am)
                if jd.lost_decisions(prev_judgment, judgment):
                    raise asvc.ReplacementAbstained("RATIFICATION_NOT_REAPPLIED")
        else:
            raise _fail(rec, f"{RESPONSE_INADMISSIBLE}:STATE", execution_id=eid)
        provenance = _provenance(eid, resp, op, ruleset, request_digest, local_sig, consumed, rec, connection_spaces)
        rec.update(error_code=None, signatures={"pool_signature": local_sig, "output_signature": (judgment or {}).get("output_signature")})
        return RemoteGoverned(state=state, profile=doc, meta=meta, judgment=judgment, sidecar=sidecar, pool_signature=local_sig, carried=carried,
                              provenance=provenance, record=rec, ratified=list(consumed))
    except asvc.ReplacementAbstained as exc:
        rec.update(error_code=f"ABSTAINED:{exc.code}")
        raise
    finally:
        rec["durations_s"]["total"] = round(time.perf_counter() - t0, 3)
        _observe(rec, "governed", op)
        _record(rec)
        log.info("vanhaus_remote case=%s code=%s exec=%s", res.client_dir, rec.get("error_code"), rec.get("execution_id"))


def _provenance(eid, resp, op, ruleset, request_digest, local_sig, consumed, rec, connection_spaces=None, path=PATH_GOVERNED) -> dict:
    from webapp.services import vanhaus_client as vh
    return {"contract": PROVENANCE_CONTRACT, "executor": EXECUTOR_REMOTE, "endpoint": vh.ASSESSMENT_ENDPOINT, "path": path, "execution_id": eid,
            "service_version": resp.body.get("service_version"), "operation_version": op.get("operation_version"), "mode": PARITY_MODE,
            "ruleset": ruleset, "request_digest": request_digest, "pool_signature": local_sig, "ratified_contracts": len(consumed),
            "connection_spaces": connection_spaces is not None, "client_ref": rec["client_ref"],
            "executed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


# Desenlaces de la modalidad GOBERNADA con mensaje propio (sin datos sensibles).
GOVERNED_MESSAGES = {
    "GOVERNED_REFUSED": ("El servicio metodológico no autorizó la ejecución ({detail}): la organización no tiene créditos disponibles o la credencial "
                         "no tiene alcance para este servicio. No se consumieron créditos y se conserva el resultado vigente. Avisá al equipo."),
    "NOT_STARTED": ("El servicio metodológico rechazó la solicitud antes de ejecutarla ({detail}). No se consumieron créditos y se conserva el "
                    "resultado vigente. Avisá al equipo."),
    "EXECUTION_PENDING": ("La ejecución en el servicio metodológico sigue en curso o su estado no pudo confirmarse ({detail}). Se conserva el "
                          "resultado vigente; al reintentar se retoma la MISMA ejecución, sin duplicarla ni consumir de nuevo."),
    "RESULT_UNAVAILABLE": ("Ya se había enviado una solicitud para esta operación y su resultado no puede recuperarse ({detail}). El proceso se detuvo: "
                           "no se pidió otra ejecución, no se consumió otro crédito y se conserva el resultado vigente. Una ejecución nueva puede "
                           "consumir otro crédito: el responsable del Hub tiene que habilitarla en Herramientas de gestión → Ejecuciones de VanHaus."),
}


def failure_message(code: str) -> str:
    head, _, rest = code.partition(":")
    if code.endswith(":EXECUTION_PENDING"):
        return GOVERNED_MESSAGES["EXECUTION_PENDING"].format(detail=code.rsplit(":", 1)[0])
    if head in GOVERNED_MESSAGES:
        return GOVERNED_MESSAGES[head].format(detail=rest or head)
    return FAILURE_MESSAGE.format(code=head)


PREFLIGHT_MESSAGES = {
    "CONFIG_INVALID": ("La integración con el motor metodológico está configurada de forma incompleta o inválida ({detail}). No se inició la "
                       "adquisición de evidencia. Avisá al equipo."),
    "CAPABILITIES": ("El motor metodológico no está disponible o rechazó la autenticación ({detail}). No se inició la adquisición de evidencia; "
                     "reintentá más tarde y, si persiste, avisá al equipo."),
}


def preflight_message(code: str) -> str:
    """Mensaje visible de la validación temprana (CIS-01 D): ``CONFIG_INVALID:<motivo>`` o ``CAPABILITIES:<código>``. Sin datos sensibles."""
    head, _, detail = code.partition(":")
    return PREFLIGHT_MESSAGES.get(head, FAILURE_MESSAGE).format(detail=detail or head, code=head)


# ═══════════════════════════ AD_HOC REMOTE (HCA-4/6B) ═══════════════════════════
# Diagnóstico Datasphere: la EXTRACCIÓN sigue siendo del Hub (extractor + credenciales SAP del usuario, workspace efímero); VanHaus ejecuta Assessment y
# Judgment AD_HOC sobre la evidencia ya extraída (NO es la extracción conectada autónoma U4/F3-C). El Juicio remoto se PERSISTE en el resultado (24 h):
# el informe deja de derivarlo LOCALMENTE al abrirse (``asvc.provisional_judgment``) y muestra el que ejecutó VanHaus, con su procedencia.
PATH_AD_HOC = "AD_HOC"


@dataclass
class RemoteAdhoc:
    state: str                                   # ASSESSED | DOMAIN_OUTCOME
    profile: dict | None
    extensions: dict
    judgment: dict | None
    provenance: dict
    domain_code: str | None = None
    record: dict = field(default_factory=dict)


def probe_adhoc(client: str, client_dir: str) -> dict | None:
    """Contenedor REMOTE AD_HOC (todos los clientes gobernados); ``None`` = LOCAL; ``excluded`` = error explícito de configuración."""
    return _probe()


def _record_adhoc(rec: dict) -> None:
    try:
        from webapp.services import vanhaus_telemetry as TL
        TL.write("assessment", "AD_HOC_REMOTE", rec)
    except Exception as exc:  # noqa: BLE001
        log.warning("vanhaus_remote registro omitido: %s", type(exc).__name__)


def execute_adhoc(pool: Path, client_dir: str, *, root_object: str, root_type: str | None, evidence_scope: dict | None, operation_id: str,
                  transport: Any = None) -> RemoteAdhoc:
    """Assessment + Judgment AD_HOC en VanHaus (request homologado de API-3.1: grupo seleccionado con bytes exactos + fichas de conexión en proyección
    mínima API-D07, ``generic_root``, ``root_type`` y ``evidence_scope`` reales, ruleset ACTIVO). Valida antes de devolver. Lanza ``RemoteFailure``."""
    from tools.catalog.modeling_assessment import profile as ma_profile
    from tools.catalog.modeling_assessment import shadow as ma_shadow
    from webapp.services import assessment_service as asvc
    from webapp.services import vanhaus_client as vh
    from webapp.services import vanhaus_request as VR

    t0 = time.perf_counter()
    ref = vh.operation_ref("assessment", PATH_AD_HOC, client_dir, root_object)    # estable entre reintentos (identidad gobernada)
    rec: dict[str, Any] = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "path": PATH_AD_HOC, "executor": EXECUTOR_REMOTE,
                           "client_ref": ref, "case": {"client_dir": client_dir, "root_object": root_object}, "ruleset": None, "execution_id": None,
                           "comparison": None, "error_code": None, "error": None, "signatures": {}, "diff_paths": [], "durations_s": {}, "sizes": {}}
    op: Any = None
    try:
        settings, why = vh.settings_from_config()
        if settings is None:
            raise _fail(rec, f"{CONFIG_INVALID}:{why}")
        ruleset = asvc.active_ruleset()
        rec["ruleset"] = ruleset
        client = vh.VanHausClient(settings, transport=transport)
        plan = _transport_plan(rec, transport)                             # CIS-01: el de la validación temprana (sin consulta redundante)
        try:
            tb = time.perf_counter()
            body, sizes = VR.build_request(pool, client_dir, root_object=root_object, root_type=root_type, evidence_scope=evidence_scope,
                                           ruleset=ruleset, client_ref=ref, **VR.limits_of(plan))
            files, _conns = VR.pool_files(pool, client_dir)
            local_sig = ma_shadow.pool_signature(pool, files)
            rec["sizes"].update(sizes)
            rec["durations_s"]["build"] = round(time.perf_counter() - tb, 3)
        except VR.RequestLimit as exc:
            raise _fail(rec, f"{LIMIT_EXCEEDED}:{exc.reason}") from None
        except Exception as exc:  # noqa: BLE001
            raise _fail(rec, f"{POOL_UNAVAILABLE}:{type(exc).__name__}") from None
        request_digest = hashlib.sha256(body).hexdigest()
        resp = _send(client, body, plan, rec)
        del body
        eid = resp.execution_id or (resp.body.get("execution_id") if isinstance(resp.body, dict) else None)
        rec["execution_id"] = eid
        rec["durations_s"]["rtt"] = round(resp.rtt_s, 3)
        rec["sizes"]["response_bytes"] = resp.response_bytes
        rec["resources"] = _resources(resp.body)
        op = resp.body.get("operation") or {}
        ex = op.get("execution") or {}
        prov = _provenance(eid, resp, op, ruleset, request_digest, local_sig, [], rec, path=PATH_AD_HOC)
        if op.get("path") != PATH_AD_HOC or op.get("mode") != PARITY_MODE:
            raise _fail(rec, f"{RESPONSE_INADMISSIBLE}:PATH_OR_MODE", execution_id=eid)
        if ex.get("status") == "REJECTED" and ex.get("error_code") in DOMAIN_OUTCOMES:
            rec.update(error_code=f"DOMAIN:{DOMAIN_OUTCOMES[ex['error_code']]}")
            return RemoteAdhoc(state=DOMAIN_OUTCOME, profile=None, extensions={}, judgment=None, provenance=prov,
                               domain_code=DOMAIN_OUTCOMES[ex["error_code"]], record=rec)
        if ex.get("status") != "SUCCEEDED":
            raise _fail(rec, f"{REMOTE_NOT_SUCCEEDED}:{ex.get('status')}:{ex.get('stage')}:{ex.get('error_code')}", execution_id=eid)
        assessed = op.get("assessment") or {}
        doc, meta = assessed.get("assessment"), assessed.get("meta") or {}
        if not isinstance(doc, dict):
            raise _fail(rec, f"{RESPONSE_INADMISSIBLE}:ASSESSMENT", execution_id=eid)
        if meta.get("pool_signature") != local_sig:
            raise _fail(rec, EVIDENCE_IDENTITY_MISMATCH, execution_id=eid)
        state = doc.get("assessment_state")
        if state in ("NOT_APPLICABLE", "INDETERMINATE"):            # mismos códigos que assess_evidence_root (LOCAL)
            return RemoteAdhoc(state=DOMAIN_OUTCOME, profile=None, extensions={}, judgment=None, provenance=prov,
                               domain_code="AM_NOT_TERMINAL" if state == "NOT_APPLICABLE" else "POOL_LOAD_ERROR", record=rec)
        if state != "ASSESSED":
            raise _fail(rec, f"{RESPONSE_INADMISSIBLE}:STATE", execution_id=eid)
        try:
            ma_profile.validate_assessment(doc)
        except Exception as exc:  # noqa: BLE001
            raise _fail(rec, f"{PROFILE_INVALID}:{type(exc).__name__}", execution_id=eid) from None
        jo = op.get("judgment") or {}
        judgment = jo.get("judgment")
        if (jo.get("execution") or {}).get("status") != "SUCCEEDED" or not isinstance(judgment, dict) \
                or judgment.get("ruleset_version") != ruleset or not judgment.get("output_signature"):
            raise _fail(rec, JUDGMENT_INADMISSIBLE, execution_id=eid)
        rec.update(signatures={"pool_signature": local_sig, "output_signature": judgment.get("output_signature")})
        return RemoteAdhoc(state="ASSESSED", profile=doc, extensions=dict(meta.get("evidence_extensions") or {}), judgment=judgment, provenance=prov,
                           record=rec)
    finally:
        rec["durations_s"]["total"] = round(time.perf_counter() - t0, 3)
        _observe(rec, "ad_hoc", op)
        _record_adhoc(rec)
        log.info("vanhaus_remote adhoc op=%s code=%s exec=%s", operation_id, rec.get("error_code"), rec.get("execution_id"))
