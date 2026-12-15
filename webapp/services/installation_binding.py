"""
installation_binding.py — Vínculo institucional producto del Catálogo ↔ paquete de VanHaus (Installation, incremento 1).

Kind `INSTALLATION_BINDING` de `governed-decision/v1`, en el MISMO almacén append-only (`governed_decisions_store`): sin registro paralelo.
Sujeto `{client, AM terminal}`; el vínculo apunta al `supply_id` EXACTO que lista VanHaus. Cambiar de paquete exige una ratificación nueva.

Cadena lineal: cada evento declara `base_event_id` = la cabeza que vio (ninguna en el primero). El estado se deriva por replay determinista:
  * NONE      — sin eventos, o el último es una revocación;
  * BOUND     — el último es un RATIFIED;
  * CONTESTED — la cadena no es lineal (carrera entre escritores o revocación de un vínculo que no era la cabeza): fail-closed, no hay vínculo
                utilizable hasta que el dueño lo resuelva.
Escritura: detección (no exclusión atómica, como todo el almacén): antes de escribir se relee el estado y se exige `base_event_id` == cabeza.
El I/O pasa SOLO por el `store` inyectado; el actor lo impone la capa web.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from webapp.services import governed_decisions as gd
from webapp.services import governed_decisions_store as store_mod

NONE, BOUND, CONTESTED = "NONE", "BOUND", "CONTESTED"


class BindingError(RuntimeError):
    """Operación de vínculo rechazada. ``code`` estable para la UI."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def technical_id(model: str) -> str:
    return gd.installation_binding_technical_id(model)


def _ordered(events: list[dict]) -> list[dict]:
    return sorted(events, key=lambda e: (gd.parse_utc(e["decided_at"]), str(e["event_id"])))


def derive(events: list[dict]) -> dict:
    """Estado del vínculo + historial ordenado. Solo eventos `INSTALLATION_BINDING` (cualquier otro kind con esta identidad es corrupción)."""
    if any(e.get("kind") != gd.KIND_INSTALLATION_BINDING for e in events):
        return {"state": CONTESTED, "head": None, "binding": None, "history": _ordered(events), "reason": "FOREIGN_KIND"}
    history = _ordered(events)
    prev = None
    for e in history:
        expected = prev["event_id"] if prev else None
        if e.get("base_event_id") != expected:
            return {"state": CONTESTED, "head": None, "binding": None, "history": history, "reason": "FORKED_HISTORY"}
        if e["event"] == gd.EVENT_REVOKED and (prev is None or prev["event"] != gd.EVENT_RATIFIED or e["revokes_event_id"] != prev["event_id"]):
            return {"state": CONTESTED, "head": None, "binding": None, "history": history, "reason": "INVALID_REVOCATION"}
        prev = e
    if prev is None:
        return {"state": NONE, "head": None, "binding": None, "history": history, "reason": None}
    if prev["event"] == gd.EVENT_RATIFIED:
        return {"state": BOUND, "head": prev["event_id"], "binding": prev, "history": history, "reason": None}
    return {"state": NONE, "head": prev["event_id"], "binding": None, "history": history, "reason": None}


def read(client: str, model: str, *, store=store_mod) -> dict:
    """Estado vigente del vínculo de `{client, AM}`. Propaga errores de lectura/integridad del almacén (nunca equivale a «sin vínculo»)."""
    events = store._dedupe_and_check(store.load_events(client, technical_id(model)))
    return derive(events)


def _now_iso(now: datetime | None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()       # con microsegundos: el orden de la cadena no depende del azar


def _event_id() -> str:
    return "ib_" + secrets.token_hex(12)


def package_identity(ref: dict | None) -> str | None:
    """Identidad exacta de lo vinculado: el `supply_id` de un suministro o el `grouping_id` de una agrupación del Hub."""
    if not isinstance(ref, dict):
        return None
    return ref.get("grouping_id") or ref.get("supply_id")


def _check_head(current: dict, base_event_id: str | None) -> None:
    if current["state"] == CONTESTED:
        raise BindingError("BINDING_CONTESTED", "El historial del vínculo no es lineal: no se registra nada hasta resolverlo.")
    if (base_event_id or None) != current["head"]:
        raise BindingError("BINDING_CHANGED", "El vínculo cambió desde que lo viste. Volvé a cargar el panel antes de decidir.")


def bind(*, client: str, model: str, package_ref: dict, rationale: str, actor: str, base_event_id: str | None,
         now: datetime | None = None, store=store_mod) -> dict:
    """Ratifica el vínculo con el `supply_id` exacto o una agrupación del Hub. Si ya hay uno vigente lo reemplaza (nueva ratificación, append-only); el MISMO supply ya
    vigente se rechaza (no hay nada que ratificar)."""
    if not (rationale or "").strip():
        raise BindingError("RATIONALE_REQUIRED", "Indicá el motivo del vínculo.")
    current = read(client, model, store=store)
    _check_head(current, base_event_id)
    if current["state"] == BOUND and package_identity(current["binding"]["package_ref"]) == package_identity(package_ref):
        raise BindingError("ALREADY_BOUND", "Este producto ya está vinculado a ese paquete.")
    event = gd.build_installation_binding(event_id=_event_id(), client=client, model=model, package_ref=package_ref,
                                          rationale=rationale.strip(), actor=actor, decided_at=_now_iso(now), base_event_id=current["head"])
    store.append_event(event)
    return read(client, model, store=store)


def unbind(*, client: str, model: str, rationale: str, actor: str, base_event_id: str | None,
           now: datetime | None = None, store=store_mod) -> dict:
    """Revoca el vínculo vigente (append-only)."""
    if not (rationale or "").strip():
        raise BindingError("RATIONALE_REQUIRED", "Indicá el motivo de la desvinculación.")
    current = read(client, model, store=store)
    _check_head(current, base_event_id)
    if current["state"] != BOUND:
        raise BindingError("NOT_BOUND", "Este producto no tiene un vínculo vigente.")
    event = gd.build_installation_unbinding(event_id=_event_id(), client=client, model=model, revokes_event_id=current["head"],
                                            rationale=rationale.strip(), actor=actor, decided_at=_now_iso(now))
    store.append_event(event)
    return read(client, model, store=store)
