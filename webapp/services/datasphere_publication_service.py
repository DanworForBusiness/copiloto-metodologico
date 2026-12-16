"""
datasphere_publication_service.py — adaptador WEB de la PUBLICACIÓN de un modelo de SAP Datasphere al Catálogo gobernado.

Hermano de ``datasphere_assessment_service`` pero con el contrato OPUESTO: PUBLICAR, no evaluar. Una ejecución es

    adquirir evidencia (CSN) en el pool CANÓNICO (``catalog_local/.csn_cache``)
      → regenerar el Catálogo desde ese pool (``generate_catalog=True``)
      → invalidar la caché del Catálogo → el nuevo dominio queda disponible en la pestaña "Catálogo"
      → registrar el assessment CANÓNICO del modelo desde ESA MISMA evidencia (``register_assessment``: sin reconectar ni re-extraer)

Se apoya en la MISMA función que el CLI (``tools/catalog/DSP_CLI_Export_Lineage.py::run_export``), con el modo forzado por el
SERVIDOR (``mode="publish"``): la UI nunca elige el modo, y esta herramienta NO comparte su ruta POST con el Assessment (evaluar y
publicar son acciones de negocio distintas; ver webapp/routers/datasphere_publication.py).

Reusa del servicio de Assessment TODO lo que es manejo de entrada / saneamiento / validación (no es "acción de negocio"):
``FormValues``, ``validate``, ``cli_available``, ``sanitize``/``_trace``, ``requested_features``, ``Outcome``, los catálogos de
mensajes de error y de features, y el contexto de formulario NO sensible por sesión. Lo propio de acá es el ``run()`` que publica.

Secretos: el ``client_secret`` entra por argumento, vive solo durante la extracción, jamás se guarda ni se devuelve ni se registra.
A diferencia del Assessment, esta herramienta SÍ escribe en el pool/Catálogo canónicos (ese es su objetivo), SIEMPRE como unidad transaccional
(journal + deshacer + confirmación durable): con ``DANWOR_PERSISTENCE=remote`` la versión nueva solo es vigente confirmada en Spaces; en ``local`` vale el disco.
"""
from __future__ import annotations

import base64
import logging
import os
import threading
import urllib.parse
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import config
from webapp.services import datasphere_assessment_service as asd
from webapp.services import republication_stage

log = logging.getLogger("danwor.datasphere_publication")

# Módulos donde la publicación está disponible (mismo alcance que el Assessment: 04 · Modelado & Desarrollo).
PUBLICATION_MODULES = frozenset({"04_Modelado_y_Desarrollo"})

TITLE_PUBLISH = "No se pudo publicar el modelo"
# Fase semántica única: "extracting" es la inicial (sin evento); al terminar la extracción se regenera el Catálogo.
PHASE_PUBLISHING = "publishing"
PHASE_REGISTERING = "registering"
PHASE_PUBLISHED = "published"
PHASE_COPY = {PHASE_PUBLISHING: "Publicando en el catálogo...", PHASE_REGISTERING: "Registrando el assessment del modelo...",
              PHASE_PUBLISHED: "Catálogo actualizado"}


# ───────────────────────────── disponibilidad / autorización ─────────────────────────────
def tool_enabled(stem: str) -> bool:
    return stem in PUBLICATION_MODULES


# ── quién puede publicar ──
# Publicar ESCRIBE en el Catálogo gobernado (pool, manifiestos, Catálogo materializado, assessments). La AUTORIZACIÓN es el perfil, no la configuración: el dueño (APP_OWNER) o cualquier usuario
# autenticado con perfil COMPLETO del Hub (``user_tier == "full"``, el MISMO criterio que el Assessment). La integridad no es configurable: toda publicación es la unidad transaccional (P1),
# sea quien sea el que publica; la autorización solo decide quién puede ejecutarla.
# ``DANWOR_PUBLICATION_CONSULTANT_CLIENTS`` es una restricción OPCIONAL: ausente o vacía no restringe; si está definida, un consultor solo publica sobre esos clientes (el dueño, sobre cualquiera).
CONSULTANT_CLIENTS_ENV = "DANWOR_PUBLICATION_CONSULTANT_CLIENTS"
CLIENT_NOT_AUTHORIZED_TITLE = "No se pudo publicar el modelo"
CLIENT_NOT_AUTHORIZED_MESSAGE = ("Tu usuario no está autorizado para publicar en ese cliente. Pedile al administrador que lo habilite o elegí uno de los clientes autorizados.")


def _client_key(name: str) -> str:
    return " ".join(str(name or "").split()).casefold()


def consultant_clients() -> tuple[str, ...]:
    """Restricción OPCIONAL de clientes para consultores (``DANWOR_PUBLICATION_CONSULTANT_CLIENTS``, lista separada por comas). Vacía = sin restricción. Un ``*`` suelto no es un cliente: se ignora."""
    seen: dict[str, str] = {}
    for raw in os.getenv(CONSULTANT_CLIENTS_ENV, "").split(","):
        name = " ".join(raw.split())
        if name and name != "*":
            seen.setdefault(_client_key(name), name)
    return tuple(seen.values())


def can_execute(request) -> bool:
    """Publicar en el Catálogo gobernado: el dueño o un usuario con sesión válida y perfil COMPLETO del Hub (``asd.can_execute``: el mismo criterio del Assessment; el de solo lectura y quien está fuera de la
    allowlist quedan afuera, y el retiro de la allowlist surte efecto en la siguiente request). UN SOLO predicado gobierna la UI (botón «+», panel, deep links) y el backend (POST /run). NO amplía
    ``access.is_owner``: las capacidades administrativas siguen siendo del dueño (``can_use_client_profiles``, ``can_administer``)."""
    return asd.can_execute(request)


def can_use_client_profiles(request) -> bool:
    """Perfiles de clientes de SharePoint (credenciales OAuth de TODOS los clientes): solo el dueño; un consultor usa SUS credenciales en el formulario."""
    return asd.can_use_client_profiles(request)


def client_authorized(request, client: str) -> bool:
    """¿Puede ESTE usuario publicar sobre ``client``? El dueño, sobre cualquiera; un consultor, sobre cualquiera salvo que el dueño haya definido la restricción opcional de clientes (sin distinguir
    mayúsculas ni espacios repetidos)."""
    from webapp import access
    from webapp.services import auth_service
    if access.is_owner_user(auth_service.session_user(request)):
        return True
    allowed = consultant_clients()
    return not allowed or _client_key(client) in {_client_key(c) for c in allowed}


def denied_run_events(code: str, message: str) -> str:
    """Cuerpo NDJSON de una ejecución rechazada ANTES de empezar (mismo contrato que el stream del run; no se ejecuta nada)."""
    import json
    return (json.dumps({"t": "start"}) + "\n" + json.dumps({"t": "done", "state": "FAILED", "error_code": code, "message": message, "title": CLIENT_NOT_AUTHORIZED_TITLE,
                                                          "errors": {}, "operation_id": None, "duration_s": 0, "result_url": None}, ensure_ascii=False) + "\n")


def tool_context(request, stem: str) -> dict:
    """Contexto para la plantilla del panel de publicación. Mismo shape que el Assessment (``enabled/can_execute/stem/form/
    feature_options``) salvo que NO hay "recientes": publicar no genera un informe ad-hoc, escribe en el Catálogo. ``form`` son
    SOLO los campos no sensibles de la última ejecución de ESTA sesión (compartidos con el Assessment: mismas credenciales de
    tenant, nunca el secreto)."""
    enabled = tool_enabled(stem)
    can = bool(enabled and can_execute(request))
    owner_only = bool(can and can_use_client_profiles(request))
    values: dict[str, str] = {}
    if can:
        values = asd.publication_prefill(request, asd.load_form_context(asd.session_key(request)))
    selected = values.get("features")
    checked = list(asd.OPTIONAL_FEATURES) if selected is None else [f for f in asd.OPTIONAL_FEATURES if f in selected.split(",")]
    options = [{"value": f, "label": asd.FEATURE_LABELS[f], "checked": f in checked} for f in asd.OPTIONAL_FEATURES]
    from webapp.services import datasphere_profiles
    return {"enabled": enabled, "can_execute": can, "stem": stem, "form": values, "feature_options": options,
            "owner_profiles_url": datasphere_profiles.selector_url(stem, owner_only),               # el libro compartido de perfiles es SOLO del dueño
            "allowed_clients": [] if (owner_only or not can) else list(consultant_clients())}      # solo si hay restricción opcional de clientes (informativo; el servidor lo exige igual)


# ───────────────────────────── recuperación: confirmar o deshacer lo que quedó a medias, con la compuerta de lectores ─────────────────────────────
def resolve_pending(root=None) -> list[dict]:
    """Resuelve (VERIFICANDO Spaces) las publicaciones a medias o sin confirmar y descarta las cachés si algo cambió. Lo usa la compuerta de lectores (cada ≤30 s mientras haya un
    bloqueo), el arranque y el servicio antes de publicar. Nunca lanza."""
    from core import publication_gate as gate
    from tools.catalog import publication_txn as txn
    try:
        base = Path(root) if root else _canonical_roots()[0]
        was_closed = gate.read_state(base) is not None
        if gate.is_boot_closed(base):
            _retry_restore_async()                                      # un restore de arranque que falló o quedó incompleto se reintenta sin bloquear al lector
        results = txn.recover_pending(base, timeout=0)
    except Exception:                                                   # noqa: BLE001 — sin candado o sin poder restaurar: sigue pendiente (la compuerta no se abre)
        log.warning("datasphere_publication: la recuperación no pudo completarse", exc_info=True)
        return []
    if results or (was_closed and gate.read_state(base) is None):
        republication_stage.AssessmentStage().finished(None)           # lo restaurado/recuperado es la verdad: la memoria no conserva nada de antes
    for item in results:
        if item.get("action") in ("UNCERTAIN", "BLOCKED"):
            log.error("datasphere_publication: la publicación %s (cliente %s) NO pudo resolverse: %s %s; la lectura del Catálogo sigue bloqueada hasta resolverlo",
                      item.get("operation_id"), item.get("client_dir"), item.get("code"), item.get("detail"))
    return results


_RESTORE_RETRY = {"running": False}


def _retry_restore_async() -> None:
    """Reintenta el restore de arranque (sin sobrescribir lo local) si falló o quedó incompleto: mientras tanto no se puede verificar que lo restaurado sea UNA versión publicada."""
    from core import remote_store
    if _RESTORE_RETRY["running"] or remote_store.restore_status() == "in_progress" or remote_store.sync_blocked_reason() is None:
        return
    _RESTORE_RETRY["running"] = True

    def run() -> None:
        try:
            remote_store.restore()
        finally:
            _RESTORE_RETRY["running"] = False

    threading.Thread(target=run, name="publication-restore-retry", daemon=True).start()


def begin_boot_gate() -> bool:
    """Arranque con persistencia remota: cierra la compuerta de lectores ANTES de servir, hasta que el restore termine y la recuperación verifique lo restaurado (un disco
    perdido con Spaces a medias no puede mostrarse como vigente). True si la cerró."""
    from core import publication_gate as gate, remote_store
    if not remote_store.enabled():
        return False
    gate.begin_boot(_canonical_roots()[0])
    return True


def _mirror_guard() -> str | None:
    """Guarda del sync periódico (siempre activa): NO sube mientras haya una publicación, una verificación de arranque o una recuperación sin resolver. Lee el estado del DISCO
    (compuerta y journals), así que vale entre procesos; no deja bloqueos permanentes: la compuerta se cierra con la operación y la recuperación la resuelve."""
    from core import publication_gate as gate
    from tools.catalog import publication_txn as txn
    root = _canonical_roots()[0]
    if gate.read_state(root) is not None:
        return "hay una publicación o una verificación de arranque en curso"
    if txn.has_pending(root):
        return "hay una publicación sin resolver"
    return None


try:
    from core import remote_store as _remote_store
    _remote_store.set_mirror_guard(_mirror_guard)
except Exception:                                                       # noqa: BLE001
    log.warning("datasphere_publication: no se pudo registrar la guarda del sync periódico")


def verify_ledgers(root=None) -> dict[str, list[str]]:
    """``{cliente: diferencias}`` de cada cliente cuyo disco NO coincide con la versión activa de su bitácora (digests de TODA la unidad: pool, linaje, Catálogo y assessments). Es la
    detección de una mezcla —p. ej. un restore desde un Spaces que quedó a medias por una caída— que ninguna publicación completó. Solo LECTURA; vacío = todo coherente."""
    from tools.catalog import publication_ledger as ledger_mod
    from webapp.services import assessment_service as assess
    catalog_root, csn_cache = _canonical_roots()
    base = Path(root) if root else catalog_root
    out: dict[str, list[str]] = {}
    folder = base / ledger_mod.STATE_DIR
    if not folder.is_dir():
        return out
    for lf in sorted(folder.glob("*" + ledger_mod.SUFFIX)):
        client = lf.name[: -len(ledger_mod.SUFFIX)]
        state, data = ledger_mod.load(base, client)
        if state != ledger_mod.L_OK:
            out[client] = ["ledger " + state]
            continue
        problems = ledger_mod.verify(data, ledger_mod.unit_files(base, csn_cache, client, assess.governed_client_dir(client)))
        if problems:
            out[client] = problems
    return out


def boot_recover() -> None:
    """Arranque (después del restore): completa o deshace una publicación que la caída del proceso dejó a medias y VERIFICA que lo restaurado sea una versión publicada (no una mezcla).
    Una incoherencia se registra con severidad de error: se corrige republicando el modelo (la republicación detecta el desvío y reescribe la unidad)."""
    resolve_pending()
    try:
        from core import publication_gate as gate
        st = gate.read_state(_canonical_roots()[0])
        if st is not None:
            log.error("datasphere_publication: la lectura del Catálogo sigue BLOQUEADA tras el arranque (%s, operación %s, cliente %s); se reintenta sola y se resuelve a mano según docs/PUBLICATION_SAFE_RUNBOOK.md",
                      st.get("reason") or st.get("state"), st.get("operation_id"), st.get("client_dir"))
    except Exception:                                                   # noqa: BLE001
        log.warning("datasphere_publication: no se pudo leer la compuerta tras el arranque", exc_info=True)
    try:
        for client, problems in verify_ledgers().items():
            log.error("datasphere_publication: el cliente %s NO coincide con su última publicación (%d diferencia(s): %s); republicá su modelo para reconstruirlo", client, len(problems), "; ".join(problems[:3]))
    except Exception:                                                   # noqa: BLE001 — la verificación nunca impide el arranque
        log.warning("datasphere_publication: no se pudo verificar la coherencia de las publicaciones", exc_info=True)


try:                                                                    # la compuerta de lectores intenta resolver un bloqueo (UNCERTAIN) sin esperar a la próxima publicación
    from core import publication_gate as _gate
    _gate.set_resolver(resolve_pending)
except Exception:                                                       # noqa: BLE001
    log.warning("datasphere_publication: no se pudo registrar el resolvedor de la compuerta")


# ───────────────────────────── single-flight (espacio de claves propio) ─────────────────────────────
_LOCKS_GUARD = threading.Lock()
_RUNNING: dict[tuple[str, str, str], threading.Lock] = {}


def _lock_for(values: asd.FormValues) -> threading.Lock:
    key = (values.client.lower(), values.space.lower(), values.root_object.lower())
    with _LOCKS_GUARD:
        return _RUNNING.setdefault(key, threading.Lock())


def _canonical_roots() -> tuple[Path, Path]:
    """Raíces CANÓNICAS del Catálogo (las MISMAS que usa ``refresh_catalog`` del Assessment y el CLI): el directorio del Catálogo y
    su pool CSN. A diferencia del Assessment (workspace efímero por operación), publicar escribe acá a propósito."""
    catalog_root = Path(os.getenv("DANWOR_CATALOG_DIR", "").strip() or str(config.BASE_DIR / "catalog_local")).resolve()
    csn_cache = Path(os.getenv("DANWOR_CATALOG_CSN_CACHE", "").strip() or str(catalog_root / ".csn_cache")).resolve()
    return catalog_root, csn_cache


# ───────────────────────────── puente PUBLICAR → assessment canónico ─────────────────────────────
def register_assessment(values: asd.FormValues) -> list[tuple[str, str]]:
    """Registra el assessment CANÓNICO del modelo recién publicado. UNA adquisición, dos registros: la evidencia (CSN) que la
    extracción ya dejó en el pool canónico alimenta el catálogo Y este assessment; NO reconecta a Datasphere ni vuelve a extraer.

    Reusa SIN cambios la integración del Catálogo (``assessment_service.generate``: misma resolución entrada → AM terminal, misma
    llave de vigencia, mismo motor y misma caché operativa ``(cliente, AM)``). Es determinista y sin LLM. NUNCA lanza ni hace fallar la
    publicación: si algo falla, el modelo queda publicado y su assessment en el estado estable que corresponda (p. ej. FAILED →
    reintentable desde el Catálogo). Devuelve ``[(entry_id, estado)]`` de las entradas del Catálogo que contienen el modelo."""
    out: list[tuple[str, str]] = []
    try:
        from webapp.services import assessment_service as assess, catalog_reads
        _mod, entries = catalog_reads._catalog_entries()
        client, root = values.client.strip().lower(), values.root_object.strip()
        for entry in entries:
            if str(entry.cliente).strip().lower() == client and root in {str(a) for a in (entry.artefactos or [])}:
                out.append((entry.entry_id, assess.generate(entry).state))
    except Exception:                                                   # noqa: BLE001 — registrar el assessment jamás rompe la publicación
        log.exception("datasphere_publication: no se pudo registrar el assessment del modelo publicado")
    return out



# ───────────────────────────── contrato de resultado de la publicación SEGURA (fase 0) ─────────────────────────────
@dataclass
class PublicationOutcome(asd.Outcome):
    """``Outcome`` + el estado explícito de la publicación segura. ``state``: SUCCESS solo con ``status == COMPLETED``; PARTIAL (publicado con advertencias) para
    ``COMMITTED_UNCONFIRMED`` / ``COMMITTED_CLEANUP_DEFERRED``; FAILED para el resto. Nunca hay SUCCESS ante un estado degradado."""
    status: str = ""
    durability: str = ""
    stages: dict = field(default_factory=dict)
    deferred_reasons: list = field(default_factory=list)
    failures: list = field(default_factory=list)
    change: str = ""                                          # CHANGED | NO_CHANGE (una republicación idéntica no escribe nada)
    assessment: dict = field(default_factory=dict)           # resumen: regenerados / conservados / inciertos / retirados (P1)
    replacement: dict | None = None                           # alcance de un conflicto de identidad (exclusivos/compartidos, si es seguro y su token) o del reemplazo aplicado
    published_entries: list = field(default_factory=list)     # HCA-4/6D C2: ``entry_id`` VISIBLES del tile publicado (destino de «Abrir Catálogo»)


STATE_PARTIAL = "PARTIAL"
TITLE_PARTIAL = "Publicación parcial"
# Mensajes estables (códigos del contrato). Jamás texto crudo del CLI, rutas ni secretos.
PUBLICATION_MESSAGES = {
    "EXTRACTION_INCOMPLETE": "La extracción desde Datasphere quedó incompleta (falló la lectura o el listado de algún objeto). No se modificó el Catálogo. Reintentá; si persiste, revisá la conexión y los permisos.",
    "POOL_IDENTITY_CONFLICT": "Un objeto ya está publicado desde otro Space o tenant con contenido distinto. No se modificó nada. Revisá el cliente, el Space y el tenant.",
    "REPLACEMENT_PLAN_CHANGED": "El reemplazo que confirmaste ya no coincide con el estado actual (cambió la publicación anterior, el modelo o sus dependencias). No se modificó nada: revisá el nuevo impacto.",
    "ASSESSMENT_FAILED": "No se pudo preparar el assessment de los modelos afectados por esta publicación. No se activó nada: se conserva la última versión válida del Catálogo y de sus assessments.",
    "PERSISTENCE_FAILED": "Spaces no aceptó la versión nueva. Se mantuvo la última versión confirmada (en el servidor y en Spaces). Reintentá la publicación.",
    "PERSISTENCE_UNCERTAIN": "No se pudo verificar en Spaces si la publicación quedó guardada. La lectura del Catálogo queda bloqueada temporalmente hasta resolverlo; se reintenta solo.",
    "PERSISTENCE_DIVERGED": "Se mantuvo la última versión confirmada en el servidor, pero Spaces todavía no la refleja. No se puede publicar hasta resolverlo; se reintenta solo.",
    "PERSISTENCE_NOT_AVAILABLE": "La persistencia en Spaces no está disponible en este modo. No se modificó nada.",
    "REMOTE_NOT_READY": "Spaces todavía no terminó de restaurar el estado (o lo hizo de forma incompleta). No se modificó nada; reintentá en unos minutos.",
    "REMOTE_LISTING_FAILED": "No se pudo leer el inventario de Spaces para verificar la publicación. No se modificó nada; reintentá en unos minutos.",
    "REMOTE_NOT_RECONCILED": "Hay archivos locales de este cliente que difieren de Spaces y no se reconciliaron. No se modificó nada; avisá al equipo técnico.",
    "POOL_ROOT_MISMATCH": "El assessment leería un pool distinto del que se está publicando. No se modificó nada; avisá al equipo técnico.",
    "CLIENT_KEY_CONFLICT": "El Catálogo ya tiene más de una variante del nombre de este cliente que solo difiere en mayúsculas o minúsculas. No se modificó nada; pedí a un administrador que unifique los directorios del cliente.",
    "CATALOG_BUSY": "Hay otra operación sobre el Catálogo en curso. No se modificó nada; reintentá en unos minutos.",
    "RECOVERY_REQUIRED": "Hay una operación anterior a medias que no pudo recuperarse. No se publica hasta resolverla; avisá al equipo técnico.",
    "CATALOG_GENERATION_FAILED": "La extracción terminó, pero falló la regeneración del catálogo. Se restauró el estado anterior del Catálogo.",
    "RESULT_UNAVAILABLE": "Ya se había enviado una solicitud a VanHaus para esta publicación y su resultado no puede recuperarse. La publicación se detuvo: no se pidió otra ejecución, no se consumió otro crédito y se conserva la última versión válida. Una ejecución nueva puede consumir otro crédito: el responsable del Hub tiene que habilitarla en Herramientas de gestión → Ejecuciones de VanHaus.",
    "SOURCE_NOT_CAPTURED": "El modelo usaría definiciones que no vienen de una captura por Datasphere CLI. La publicación se detuvo sin solicitar ni consumir nada y se restauró el estado anterior. El detalle está en el registro.",
    "VERIFY_FAILED": "La publicación no pasó la verificación posterior. Se restauró el estado anterior del Catálogo.",
    "APPLY_FAILED": "La publicación falló al aplicarse. Se restauró el estado anterior del Catálogo.",
    "PERSISTENCE_UNCONFIRMED": "Publicado en el Catálogo local, pero la persistencia en Spaces NO está confirmada. Reintentá la publicación (es idempotente) para confirmarla.",
    "PERSISTENCE_MODE_NOT_REMOTE": "El servidor tiene credenciales de Spaces pero no está en modo de persistencia remota: lo publicado se perdería en el próximo reinicio. No se modificó nada; avisá al equipo técnico (DANWOR_PERSISTENCE=remote).",
    "PERSISTENCE_NOT_WRITABLE": "La persistencia remota está indicada pero la escritura en Spaces no está habilitada. No se modificó nada; avisá al equipo técnico.",
    "CATALOG_NOT_PERSISTED": "El directorio del Catálogo no está entre los que se guardan en Spaces. No se modificó nada; avisá al equipo técnico (SPACES_PERSIST_PATHS).",
    "ASSESSMENT_NOT_PERSISTED": "Los assessments no se guardarían en Spaces (el almacén 'governed-assessments' no está cubierto por la persistencia). No se modificó nada; avisá al equipo técnico (SPACES_PERSIST_PATHS).",
    "ASSESSMENT_STORE_UNAVAILABLE": "El almacén de assessments no tiene un directorio válido, así que no habría dónde guardarlos. No se modificó nada; avisá al equipo técnico.",
    "CLEANUP_DEFERRED": "Publicado, pero no se limpiaron los objetos obsoletos porque no se pudo verificar la propiedad (manifiesto ilegible o restauración incompleta). No se borró nada; reintentá más tarde.",
}


def pending_note(summary: dict) -> str:
    """Modelos que comparten algo con lo publicado y no pudieron reevaluarse solo con capturas CLI. Vacío si no hay."""
    names = list(summary.get("pending") or [])
    return (f"Assessment pendiente: {', '.join(names)}. Comparte objetos con lo publicado, pero usa definiciones o conexiones sin captura CLI. No se envió a evaluar y se "
            "conserva el anterior. Para actualizarlo, publicá ese modelo desde «Publicar modelo».") if names else ""


def _safe_outcome(values: asd.FormValues, result, trace: list, secrets: tuple, roots: dict, started: datetime, user_email: str, on_line, on_phase) -> "PublicationOutcome":
    """Traduce el ``ExportResult`` de la publicación segura al ``Outcome`` de la UI. SUCCESS ⇔ ``status == COMPLETED``."""
    from tools.catalog import publication_txn as txn
    code = result.error_code or ""
    if any("RESULT_UNAVAILABLE" in str((f or {}).get("code")) for f in (result.failures or [])):
        code = "RESULT_UNAVAILABLE"                           # exige una decisión: nunca se confunde con una falla genérica del assessment
    common = dict(trace=trace, operation_id=result.operation_id, duration_s=result.duration_s, status=result.status, durability=result.durability,
                  stages=dict(result.stages), deferred_reasons=list(result.deferred_reasons), failures=list(result.failures),
                  replacement=(dict(result.replacement) if getattr(result, "replacement", None) else None))
    if result.status in txn.SUCCESS_STATUSES or result.status in txn.PARTIAL_STATUSES:
        # P1: el assessment YA es parte de la unidad activada (se preparó, validó y escribió ANTES de activar, y las cachés se descartaron antes de abrir la compuerta): no hay registro posterior.
        if on_phase is not None:
            on_phase(PHASE_PUBLISHED)
        summary = dict((result.applied or {}).get("assessment") or {})
        common["change"] = result.outcome or ""
        common["assessment"] = summary
        if on_line is not None:
            changes = ", ".join(f"{k} {len(v)}" for k, v in summary.items() if v)
            on_line("Assessment: " + (changes or "sin cambios"))
        duration = round((datetime.now(timezone.utc) - started).total_seconds(), 1)
        common["duration_s"] = duration
        if result.status in txn.SUCCESS_STATUSES:
            log.info("datasphere_publication op=%s user=%s client=%s space=%s model=%s status=COMPLETED change=%s durability=%s duration=%.1fs files=%s",
                     result.operation_id, user_email, values.client, values.space, values.root_object, result.outcome, result.durability, duration, result.exported_files)
            return PublicationOutcome("SUCCESS", message=pending_note(summary), stage="publish", terminal_am=values.root_object, **common)
        log.warning("datasphere_publication op=%s user=%s client=%s space=%s model=%s status=%s code=%s", result.operation_id, user_email, values.client, values.space,
                    values.root_object, result.status, code)
        return PublicationOutcome(STATE_PARTIAL, code, " ".join(filter(None, (PUBLICATION_MESSAGES.get(code, "Publicación parcial."), pending_note(summary)))), stage="publish", title=TITLE_PARTIAL,
                                  terminal_am=values.root_object, **common)
    log.warning("datasphere_publication op=%s user=%s client=%s space=%s model=%s status=%s code=%s", result.operation_id, user_email, values.client, values.space,
                values.root_object, result.status, code)
    message = PUBLICATION_MESSAGES.get(code) or asd.ERROR_MESSAGES.get(code) or asd.ERROR_MESSAGES["EXTRACTION_FAILED"]
    return PublicationOutcome("FAILED", code or "EXTRACTION_FAILED", message, stage="publish", title=TITLE_PUBLISH, **common)


CONFIRMED_STATUSES = frozenset({"COMPLETED", "COMMITTED_CLEANUP_DEFERRED"})   # versión activada Y confirmada (CLEANUP_DEFERRED solo difiere la limpieza); COMMITTED_UNCONFIRMED NO


def confirmed_activation_at(catalog_root: Path, operation_id: str, status: str) -> str | None:
    """HCA-4/6D C4: ``activated_at`` del ledger cuya versión ACTIVA es esta operación, SOLO si quedó confirmada. Es la metadata institucional explícita de la activación (se escribe en el
    commit y vuelve atrás con el rollback). Sin ledger legible, de otra operación o sin confirmación ⇒ None (la fecha visible no se mueve)."""
    if status not in CONFIRMED_STATUSES or not operation_id:
        return None
    from tools.catalog import publication_ledger as ledger_mod
    try:
        for lf in sorted((Path(catalog_root) / ledger_mod.STATE_DIR).glob("*" + ledger_mod.SUFFIX)):
            state, data = ledger_mod.load(catalog_root, lf.name[: -len(ledger_mod.SUFFIX)])
            active = (data.get("active") or {}) if state == ledger_mod.L_OK else {}
            if active.get("operation_id") == operation_id and active.get("activated_at"):
                return str(active["activated_at"])
    except Exception:                                                   # noqa: BLE001 — sin fecha confirmada: se conserva la previa
        log.warning("datasphere_publication: no se pudo leer la activación confirmada de %s", operation_id, exc_info=True)
    return None


def record_provenance(values: asd.FormValues, actor: str, operation_id: str, confirmed_at: str | None = None) -> list[str]:
    """Registra QUIÉN publicó/actualizó cada tile resultante (procedencia: ver ``catalog_governance``) y levanta el retiro de los tiles que se vuelven a publicar. NUNCA lanza ni hace fallar la
    publicación: el modelo ya quedó publicado; sin procedencia, el tile solo lo puede retirar el dueño (falla cerrado). ``confirmed_at`` (HCA-4/6D C4): activación confirmada del ledger."""
    try:
        from webapp.services import catalog_governance
        from tools.catalog import catalog_service as _cs
        client, root = values.client.strip().lower(), values.root_object.strip()
        # catálogo COMPLETO tal como está en disco (incluye retirados): un tile retirado que se vuelve a publicar debe reconocerse para levantar el retiro
        mine = [e for e in _cs.load_catalog(str(catalog_governance.catalog_root()))
                if str(e.cliente).strip().lower() == client and root in {str(a) for a in (e.artefactos or [])}]
        ids = catalog_governance.record_publication(mine, actor, operation_id, confirmed_at=confirmed_at)
        # D-LC-01: solo se REACTIVA el propio modelo publicado. Un tile retirado que apenas comparte el objeto publicado (p. ej. una vista raíz) sigue retirado.
        from webapp.services import model_lifecycle
        ret = model_lifecycle.retirements(values.client)
        own = {m.entry_id for m in ret.models.values() if m.terminal_am == root}
        resolved = {m.entry_id for m in ret.models.values()}                # sin identidad resoluble se conserva el criterio previo (el tile contiene lo publicado)
        liftable = [i for i in ids if not catalog_governance.is_retired(i) or i in own or i not in resolved]
        if catalog_governance.lift_retirement(liftable, actor=actor, operation_id=operation_id):
            try:
                from webapp import main as hub_main
                hub_main._invalidate_catalog_cache()
            except Exception:                                           # noqa: BLE001
                pass
        return ids
    except Exception:                                                   # noqa: BLE001 — registrar la procedencia jamás rompe la publicación
        log.exception("datasphere_publication: no se pudo registrar la procedencia del tile publicado")
        return []


# ───────────────────────────── ejecución (PUBLICAR) ─────────────────────────────
def run(values: asd.FormValues, client_secret: str, *, user_email: str = "", on_line=None, on_phase=None, replace_token: str = "") -> asd.Outcome:
    """Valida y ejecuta la PUBLICACIÓN: extracción + regeneración del Catálogo (MISMA función que el CLI, ``mode="publish"``,
    ``generate_catalog=True``) contra las raíces canónicas, y luego invalida la caché del Catálogo. El secreto no se almacena ni se
    devuelve. ``on_line`` recibe, en tiempo real y saneada, cada línea del extractor. CIS-01: un único ejecutor metodológico (y plan de transporte)
    para TODA la unidad (Catálogo y Assessment gobernado)."""
    from webapp.services import vanhaus_adoption as adoption
    with adoption.operation_scope():
        return _run(values, client_secret, user_email=user_email, on_line=on_line, on_phase=on_phase, replace_token=replace_token)


def _run(values: asd.FormValues, client_secret: str, *, user_email: str = "", on_line=None, on_phase=None, replace_token: str = "") -> asd.Outcome:
    op_id = uuid.uuid4().hex[:10]
    errors = asd.validate(values, client_secret)
    if errors:
        return asd.Outcome("INVALID", "INVALID_PARAMETER", asd.ERROR_MESSAGES["INVALID_PARAMETER"], errors=errors, operation_id=op_id)
    if not asd.cli_available():
        log.warning("datasphere_publication op=%s status=FAILED code=DATASPHERE_CLI_UNAVAILABLE", op_id)
        return asd.Outcome("FAILED", "DATASPHERE_CLI_UNAVAILABLE", asd.ERROR_MESSAGES["DATASPHERE_CLI_UNAVAILABLE"],
                           operation_id=op_id, stage="extraction", title=TITLE_PUBLISH)
    lock = _lock_for(values)
    if not lock.acquire(blocking=False):
        return asd.Outcome("FAILED", "OPERATION_ALREADY_RUNNING", asd.ERROR_MESSAGES["OPERATION_ALREADY_RUNNING"],
                           operation_id=op_id, stage="extraction", title=TITLE_PUBLISH)
    # Formas derivadas del secreto que podrían aparecer en una línea de log (Basic = base64(id:secret), urlencoded): se redactan.
    secrets = tuple(dict.fromkeys(s for s in (
        client_secret,
        base64.b64encode(f"{values.client_id}:{client_secret}".encode("utf-8")).decode("ascii"),
        urllib.parse.quote(client_secret, safe=""), urllib.parse.quote_plus(client_secret)) if s))
    try:
        from webapp.services import assessment_remote as RM
        from webapp.services import vanhaus_adoption as adoption
        try:                                                             # CIS-01 D: validación temprana ANTES de la extracción SAP
            adoption.preflight()
        except adoption.PreflightError as exc:
            log.warning("datasphere_publication op=%s status=FAILED stage=preflight code=REMOTE_%s", op_id, exc.code)
            return asd.Outcome("FAILED", f"REMOTE_{exc.code}", RM.preflight_message(exc.code), operation_id=op_id, stage="publish",
                               title=TITLE_PUBLISH)
        from tools.catalog import DSP_CLI_Export_Lineage as dsp
        catalog_root, csn_cache = _canonical_roots()
        catalog_root.mkdir(parents=True, exist_ok=True)
        csn_cache.mkdir(parents=True, exist_ok=True)
        from tools.catalog import publication_txn as txn
        try:                                                             # un journal a medias nunca se pisa: se completa o se deshace antes de publicar
            txn.recover_pending(catalog_root)
        except txn.RecoveryError:
            return PublicationOutcome("FAILED", "RECOVERY_REQUIRED", PUBLICATION_MESSAGES["RECOVERY_REQUIRED"], operation_id=op_id, stage="publish", title=TITLE_PUBLISH,
                                      status=txn.RECOVERY_REQUIRED)
        roots = {str(catalog_root): "<catalog_local>", str(csn_cache): "<pool>", str(config.BASE_DIR): "<app>"}
        request = dsp.ExportRequest(
            host=values.host, client_id=values.client_id, client_secret=client_secret, token_url=values.token_url,
            space=values.space, root_object=values.root_object, client=values.client,
            catalog_root=catalog_root, csn_cache_dir=csn_cache,         # raíces CANÓNICAS: acá SÍ se escribe el Catálogo
            generate_catalog=True,                                      # la confirmación en Spaces la decide DANWOR_PERSISTENCE (remote: obligatoria)
            mode="publish",                                             # forzado en el servidor: la UI no elige el modo
            features_requested=asd.requested_features(values),         # SOLO lo pedido: las dependencias las resuelve el extractor
            stage_hooks=republication_stage.AssessmentStage(),          # P1: el assessment gobernado forma parte de la unidad (preparar → validar → activar)
            replace_token=replace_token,                                # reemplazo EXPLÍCITO confirmado (huella del plan); vacío = la guarda decide como siempre
        )

        def live(line: str) -> None:
            if on_line is not None:
                on_line(asd.sanitize(line, secrets, roots)[:2000])

        if on_phase is not None:
            on_phase(PHASE_PUBLISHING)
        started = datetime.now(timezone.utc)
        from webapp.services import vanhaus_observability as OBS
        with OBS.collecting():                                              # OBS-01 B3: métricas/diagnóstico de cada llamada a VanHaus de la unidad
            with dsp.capture_output(on_line=live) as cap:
                result = dsp.run_export(request)
            trace = asd._trace(cap.lines, secrets, roots)
            outcome = _safe_outcome(values, result, trace, secrets, roots, started, user_email, on_line, on_phase)
            unit_status = getattr(result, "status", None)
            OBS.emit(OBS.drain(unit_status=unit_status, rolled_back=unit_status == txn.ROLLED_BACK),
                     trace=outcome.trace if isinstance(getattr(outcome, "trace", None), list) else None, on_line=on_line)
        if outcome.state in ("SUCCESS", STATE_PARTIAL):                     # el modelo quedó publicado (aunque con advertencias): se registra quién lo publicó
            confirmed_at = confirmed_activation_at(catalog_root, getattr(result, "operation_id", ""), getattr(result, "status", ""))   # HCA-4/6D C4: solo una activación CONFIRMADA mueve la fecha visible
            ids = record_provenance(values, user_email, outcome.operation_id or op_id, confirmed_at=confirmed_at)
            if isinstance(outcome, PublicationOutcome):
                from webapp.services import catalog_governance
                outcome.published_entries = [i for i in ids if not catalog_governance.is_retired(i)]   # HCA-4/6D C2: destino de «Abrir Catálogo»
        return outcome
    except Exception as exc:                                            # noqa: BLE001 — jamás se muestra el texto crudo
        log.warning("datasphere_publication op=%s status=FAILED code=EXTRACTION_FAILED exc=%s", op_id, type(exc).__name__)
        return asd.Outcome("FAILED", "EXTRACTION_FAILED", asd.ERROR_MESSAGES["EXTRACTION_FAILED"], trace=[f"{type(exc).__name__}"],
                           operation_id=op_id, stage="extraction", title=TITLE_PUBLISH)
    finally:
        lock.release()


# Reexport para que la plantilla/el router compartan los mismos textos de campo que el Assessment.
owner_email = asd.owner_email
session_key = asd.session_key
save_form_context = asd.save_form_context
FormValues = asd.FormValues
