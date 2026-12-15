"""
installation_groupings.py — Selección gobernada de modelos del Catálogo para Instalación (alternativa a los paquetes del servicio de instalación).

Sin taxonomía ni registro paralelo:
  * CLIENTE delimita origen y autorización: solo flujos del MISMO cliente, con la vista gobernada del Catálogo (``catalog_reads._catalog_entries``: sin
    tiles retirados) y el universo navegable de ``catalog_navigation.browsable_flows``. Nunca se ofrece ni se acepta un flujo de otro cliente.
  * LÍNEA DE NEGOCIO = la clasificación VIGENTE del Catálogo (``domain_classification_service.effective_lob_by_entry``: manual del tile > histórica >
    automática HIGH > sin clasificar), leída en lote con ``assessment_service.statuses_for_entries``. Es un CRITERIO de selección, no una agrupación.
  * NOMBRE: ``assessment_presenter.model_title`` (nombre funcional + nombre técnico de apoyo); nunca el dominio legacy como nombre.
  * La RATIFICACIÓN vive en el vínculo ``INSTALLATION_BINDING`` (identidad ``hub_grouping_id(client, miembros)``) y conserva la selección concreta con
    su huella por modelo (sha256 del flujo + instante del Assessment disponible + LoB al ratificar). Reclasificar después NO cambia lo ratificado.
    Decisiones anteriores (orígenes FLOW/DOMAIN/CUSTOM) se conservan tal cual, sin reinterpretarlas.

Dos estados que NO se mezclan:
  * PREPARADA — todos sus miembros siguen hoy en el Catálogo del cliente (``INCOMPLETE`` si alguno fue retirado o ya no existe);
  * DISPONIBLE PARA INSTALAR — exige el contrato de entrega al servicio de instalación, que hoy NO existe: ``PENDING_CONTRACT``. Sin simulaciones.
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from webapp.services import catalog_navigation, catalog_reads

log = logging.getLogger("danwor.installation_groupings")

PREPARED, INCOMPLETE = "PREPARED", "INCOMPLETE"
PENDING_CONTRACT = "PENDING_CONTRACT"


def _same(a: str, b: str) -> bool:
    return (a or "").strip().lower() == (b or "").strip().lower()


def client_flows(client: str) -> list:
    """Flujos navegables y visibles del cliente (vista gobernada del Catálogo)."""
    mod, entries = catalog_reads._catalog_entries()
    if mod is None:
        return []
    return [e for e in catalog_navigation.browsable_flows(mod, entries) if _same(e.cliente, client) and e.entry_id]


def _flow_sha256(entry) -> str | None:
    try:
        return hashlib.sha256(Path(entry.path).read_bytes()).hexdigest()
    except Exception:                                   # noqa: BLE001 — huella no disponible: se omite, nunca se inventa
        return None


def describe(flows: list) -> list[dict]:
    """Modelos con identidad técnica, nombre funcional, LoB vigente y huellas disponibles. UNA lectura en lote (sin N+1). Fail-soft por modelo."""
    from webapp.services import assessment_presenter as ap
    from webapp.services import assessment_service as svc
    from webapp.services import domain_classification_service as dcs
    try:
        statuses = svc.statuses_for_entries(flows)
        eff = dcs.effective_lob_by_entry(flows, statuses)
    except Exception:                                   # noqa: BLE001 — sin lectura: la LoB queda «no disponible», la selección sigue
        log.exception("instalación: no se pudo leer el estado/clasificación de los modelos del cliente")
        statuses, eff = {}, {}
    out = []
    for e in flows:
        st = statuses.get(e.entry_id)
        am = getattr(st, "terminal_am", None)
        try:
            name, technical = ap.model_title(e, am)
        except Exception:                               # noqa: BLE001
            name, technical = None, am
        lob = eff.get(e.entry_id) or {}
        out.append({"entry_id": e.entry_id, "name": name or technical or e.entry_id, "model": technical or "",
                    "lob": lob.get("group") or dcs.UNAVAILABLE, "lob_label": ap.lob_display(lob or None)["label"],
                    "flow_sha256": _flow_sha256(e), "assessment_at": getattr(st, "generated_at", None)})
    return sorted(out, key=lambda m: (m["name"].lower(), m["entry_id"]))


def _plural(n: int) -> str:
    return f"{n} modelo{'s' if n != 1 else ''}"


def options_for(client: str, entry) -> dict:
    """Alcances del dropdown, derivados del gobierno vigente (sin agrupaciones nuevas): «Este modelo» (predeterminado), los modelos de cada Línea de
    negocio VIGENTE del cliente y todos los modelos del cliente. El modelo actual siempre integra el alcance (es el sujeto del vínculo). Dos alcances
    con los MISMOS miembros no se repiten: se conserva el más específico (este modelo > línea > todos). Cada opción trae su resumen visible."""
    from webapp.services import domain_classification_service as dcs
    models = describe(client_flows(client))
    current = next((m for m in models if m["entry_id"] == entry.entry_id), None) or describe([entry])[0]
    if all(m["entry_id"] != current["entry_id"] for m in models):
        models.append(current)
    tail = " Aprobar conserva este alcance; no transfiere ni instala modelos."
    scopes, seen = [], set()

    def add(value: str, label: str, members: set, summary: str) -> None:
        key = frozenset(members)
        if key in seen:
            return
        seen.add(key)
        scopes.append({"value": value, "label": label, "count": len(members), "summary": summary + tail})

    name = current["name"] + (f" ({current['model']})" if current["model"] and current["model"] != current["name"] else "")
    add("flow", f"Este modelo — {name}", {current["entry_id"]}, f"Incluye únicamente {current['name']} del cliente {client}.")
    for o in dcs.lob_options():
        if o["id"] in (dcs.UNCLASSIFIED, dcs.UNAVAILABLE):
            continue                                            # «Sin clasificar» no es una Línea de negocio
        in_lob = {m["entry_id"] for m in models if m["lob"] == o["id"]}
        if not in_lob:
            continue
        members = in_lob | {current["entry_id"]}
        extra = "" if current["entry_id"] in in_lob else f", más {current['name']}"
        add(f"lob:{o['id']}", f"Línea {o['label']} — {_plural(len(members))}", members,
            (f"Incluye el único modelo de {client} clasificado hoy en {o['label']}{extra}." if len(in_lob) == 1 else
             f"Incluye los {len(in_lob)} modelos de {client} clasificados hoy en {o['label']}{extra}."))
    every = {m["entry_id"] for m in models}
    add("all", f"Todos los modelos de {client} — {_plural(len(every))}", every, f"Incluye todos los modelos de {client} ({_plural(len(every))}).")
    return {"current": current, "models": models, "scopes": scopes, "lobs_all": dcs.lob_options()}


def members_for(client: str, entry, scope: str) -> tuple[list[str], str | None]:
    """Miembros del alcance elegido, recalculados en el servidor con la clasificación VIGENTE (nunca se confía en el navegador)."""
    opts = options_for(client, entry)
    if scope == "flow":
        return [entry.entry_id], None
    if scope == "all":
        return [m["entry_id"] for m in opts["models"]], None
    if scope.startswith("lob:"):
        lob = scope[4:]
        members = [m["entry_id"] for m in opts["models"] if m["lob"] == lob]
        if members:
            return members, lob
    raise ValueError("GROUPING_SCOPE_UNKNOWN")


def selection_ref(client: str, entry, members, *, lob: str | None = None) -> dict:
    """`package_ref` de la selección: miembros validados contra el Catálogo de HOY del cliente + huella por modelo. El modelo actual siempre se incluye.
    Lanza ``ValueError(code)`` si hay miembros ajenos al cliente."""
    from webapp.services import governed_decisions as gd
    opts = options_for(client, entry)
    by_id = {m["entry_id"]: m for m in opts["models"]} | {opts["current"]["entry_id"]: opts["current"]}
    chosen = sorted({m for m in members if m} | {entry.entry_id})
    if not set(chosen) <= set(by_id):
        raise ValueError("GROUPING_MEMBER_INVALID")
    if len(chosen) > gd.HUB_GROUPING_MAX_MEMBERS:
        raise ValueError("GROUPING_TOO_LARGE")
    only_this = chosen == [entry.entry_id]
    cur = by_id[entry.entry_id]
    if only_this:
        label = cur["name"]
    elif lob:
        label = f"Línea {next((o['label'] for o in opts['lobs_all'] if o['id'] == lob), lob)} de {client}"
    else:
        label = f"Todos los modelos de {client}" if set(chosen) == {m["entry_id"] for m in opts["models"]} else f"Selección de {len(chosen)} modelos de {client}"
    snapshot = []
    for m in chosen:
        d = by_id[m]
        item = {"entry_id": m, "name": d["name"][:200], "lob": d["lob"]}
        if d["model"]:
            item["model"] = d["model"][:200]
        if d["flow_sha256"]:
            item["flow_sha256"] = d["flow_sha256"]
        if d["assessment_at"]:
            item["assessment_at"] = str(d["assessment_at"])[:40]
        snapshot.append(item)
    ref = {"grouping_id": gd.hub_grouping_id(client, chosen), "label": label[:200], "members": chosen,
           "origin": "FLOW" if only_this else "SELECTION", "snapshot": snapshot}
    if lob and not only_this:
        ref["lob_filter"] = lob
    return ref


def preparation(client: str, ref: dict) -> dict:
    """Estado PREPARADA/INCOMPLETA de una agrupación ratificada, contra el Catálogo de hoy (solo lectura). Nombres: los conservados al ratificar."""
    visible = {e.entry_id for e in client_flows(client)}
    names = {s["entry_id"]: s for s in ref.get("snapshot") or []}
    members = [{"entry_id": m, "label": (names.get(m) or {}).get("name") or m, "model": (names.get(m) or {}).get("model"), "present": m in visible}
               for m in ref["members"]]
    missing = [m["entry_id"] for m in members if not m["present"]]
    return {"state": INCOMPLETE if missing else PREPARED, "members": members, "missing": missing}
