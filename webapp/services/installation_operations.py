"""
installation_operations.py — la ejecución de una instalación en el aviso global de operaciones del Copiloto (``operation_registry``).

La instalación corre en el servicio (no en un hilo del Hub como el Assessment o la publicación): acá solo se la SIGUE. Cuando una vista muestra
una ejecución en curso (iniciar, reanudar o volver a la página), ``track`` registra una operación del usuario con tipo ``installation`` y un hilo
lee la vista del servicio hasta que deja de estar en curso; entonces cierra la operación con su resultado (completada, en pausa o con atención).

Contrato: no ejecuta, no reintenta, no reanuda ni detiene nada; solo LEE la vista. Idempotente por instalación (una sola operación en curso por
``iid`` en este proceso). Sin credenciales: solo metadatos no sensibles (cliente, modelo, Space y la ruta interna de la instalación). Mismo
límite que el registro: un reinicio del Hub lo pierde, y al volver a la página la operación se registra de nuevo si sigue en curso.
"""
from __future__ import annotations

import logging
import threading
import time

from webapp.services import operation_registry as reg

log = logging.getLogger(__name__)
POLL_S = 5.0
MAX_READ_FAILURES = 60                                   # ~5 min sin poder leer la vista: se deja de seguir (sin inventar un resultado)
_LOCK = threading.Lock()
_TRACKED: dict[str, str] = {}                            # iid → run_id de la operación EN CURSO
TIMEOUT_EVENT = {"t": "done", "state": "UNKNOWN", "title": "Seguimiento vencido",
                 "message": "La instalación puede seguir en el servicio: abrila para ver su estado."}

OUTCOMES = {
    "completed": ("SUCCESS", None, None),
    "paused": ("PAUSED", "Quedó en pausa", "La instalación se detuvo de forma segura: podés reanudarla desde su página."),
    "attention": ("FAILED", "Requiere atención", "La instalación terminó sin completarse: abrila para ver el detalle."),
}


def _view(iid: str):
    from webapp.services import installation_availability as ia
    from webapp.services import installation_flow as flow
    client = ia.client_from_config()
    if client is None:
        raise RuntimeError("NOT_CONFIGURED")
    return client, flow.view(client, iid)


def _outcome(client, v: dict) -> tuple[str, str | None, str | None] | None:
    """``None`` mientras siga en curso; si no, ``(estado, título, mensaje)`` del registro."""
    from webapp.services import installation_flow as flow
    if flow.stage(v)["id"] == "running":
        return None
    return OUTCOMES.get(flow.lifecycle(client, v), OUTCOMES["attention"])


def _watch(run_id: str, iid: str, page_url: str, read=_view, sleep=time.sleep) -> None:
    failures, last = 0, None
    try:
        while True:
            sleep(POLL_S)
            try:
                client, v = read(iid)
            except Exception as exc:                     # noqa: BLE001 — lectura incierta: se reintenta, nunca se interpreta como resultado
                failures += 1
                if failures >= MAX_READ_FAILURES:
                    log.warning("installation_operations: seguimiento suspendido (%s)", type(exc).__name__)
                    reg.publish_event(run_id, dict(TIMEOUT_EVENT, result_url=page_url))
                    return
                continue
            failures = 0
            prog = ((v.get("operation") or {}).get("progress") or {})
            mark = (prog.get("done"), prog.get("total"))
            if mark != last and all(isinstance(x, int) for x in mark) and mark[1]:
                reg.publish_event(run_id, {"t": "line", "v": f"Operaciones aplicadas: {mark[0]} de {mark[1]}"})
                last = mark
            out = _outcome(client, v)
            if out is not None:
                state, title, message = out
                reg.publish_event(run_id, {"t": "done", "state": state, "title": title, "message": message, "result_url": page_url})
                return
    finally:
        with _LOCK:
            if _TRACKED.get(iid) == run_id:
                del _TRACKED[iid]


def track(owner: str, iid: str, *, client: str, model: str, space: str | None, pack: str, page_url: str, start_thread: bool = True) -> str | None:
    """Registra (una vez) la ejecución en curso de ``iid`` para ``owner`` y empieza a seguirla. Devuelve el ``run_id`` (existente o nuevo)."""
    if not owner or not iid:
        return None
    with _LOCK:
        if iid in _TRACKED:
            return _TRACKED[iid]
        run_id = reg.start_operation(owner, meta={"kind": "installation", "client": client, "root_object": model, "space": space, "pack": pack,
                                                  "follow_url": page_url},
                                     timeout_event=dict(TIMEOUT_EVENT, result_url=page_url), accept_late_done=True)
        _TRACKED[iid] = run_id
    reg.publish_event(run_id, {"t": "start"})
    reg.publish_event(run_id, {"t": "line", "v": "Instalación en curso en el servicio"})
    if start_thread:
        threading.Thread(target=_watch, args=(run_id, iid, page_url), name=f"installation-follow-{iid}", daemon=True).start()
    return run_id
