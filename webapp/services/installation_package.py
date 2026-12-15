"""
installation_package.py — Arma los paquetes ``installation-supply/v1`` de un alcance ratificado y los entrega al servicio de instalación.

Un paquete de VanHaus describe UNA raíz (``root``/``flow``): un alcance de N modelos se entrega como N paquetes, uno por modelo, sin alterar el
contrato. Nada se replica de VanHaus (ni validación metodológica ni planificación): el Hub solo reúne lo que YA tiene y gobierna:
  * ``root``  — AM terminal del flujo (``assessment_service``, misma resolución que el Assessment);
  * ``files`` — las definiciones del CIERRE semántico del AM (``closure_artifacts`` del perfil gobernado), con las MISMAS rutas que el Hub envía al
                servicio Catalog (``catalog_request_adapter.select_evidence``): ``<cliente>/<…>/<nombre>.json``;
  * ``flow``  — la ruta del flujo en el Catálogo (``<cliente>/<carpeta>``), la que nombra el kernel de Catalog sobre ese pool;
  * ``space`` — Space desde el que se publicó la raíz (``assessment_service.published_space``: solo evidencia persistida);
  * ``label`` — nombre funcional (``assessment_presenter.model_title``);
  * ``transfer.authorized_by`` — la identidad del dueño que AUTORIZA la transferencia en el Hub (atribución del consumidor; no es una firma).
Si a un modelo le falta cualquiera de esos datos NO se arma su paquete (``NOT_BUILDABLE`` con el motivo): nunca se completa ni se inventa.

La entrega exige una autorización EXPLÍCITA y auditada (``INSTALLATION_TRANSFER`` en el almacén gobernado), distinta de ratificar el vínculo, que se
registra ANTES de enviar con el ``supply_id`` esperado de cada paquete (huella del documento). La entrega solo envía; el ``supply_id`` que devuelve
VanHaus debe coincidir con el autorizado.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone
from pathlib import Path

from webapp.services import governed_decisions as gd
from webapp.services import governed_decisions_store as store_mod
from webapp.services import installation_groupings as groupings
from webapp.services import vanhaus_client as vh

BUILT, NOT_BUILDABLE = "BUILT", "NOT_BUILDABLE"
SUPPLY_MAX_BYTES = 16 * 1024 * 1024          # límite de la recepción de VanHaus (cable y decodificado); el paquete nunca lleva campos de organización
TRANSFER_NOTE = "Paquete entregado por el Hub Danwor desde un alcance ratificado por el dueño del Catálogo."


class TransferError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _entry(client: str, entry_id: str):
    return next((e for e in groupings.client_flows(client) if e.entry_id == entry_id), None)


def _closure_files(res, names: set[str]) -> tuple[dict[str, str], list[str]]:
    from webapp.services import catalog_request_adapter as cra
    import json
    selected, _ = cra.select_evidence(res.pool_root, frozenset({res.client_dir}))
    # Cada objeto del cierre se toma del archivo que CONTIENE su definición (no del nombre del archivo): una tabla local con captura delta
    # tiene dos lecturas en el pool, la de la carpeta por tipo (solo la tabla) y la de diseño con hash en el nombre (tabla + ``<tabla>_Delta``).
    # Se prefiere la que trae el ``_Delta``: sin él, el servicio declara la tabla insuficiente y el plan no es ejecutable.
    best: dict[str, tuple[tuple, str, str]] = {}
    for rel, path in selected:
        if not rel.endswith(".json"):
            continue
        text = Path(path).read_text(encoding="utf-8")
        try:
            defs = (json.loads(text) or {}).get("definitions") or {}
        except ValueError:
            defs = {}
        stem = Path(rel).stem
        for name in names & (set(defs) | {stem}):
            rank = (f"{name}_Delta" in defs, name in defs, stem == name, -len(rel))
            if name not in best or rank > best[name][0]:
                best[name] = (rank, rel, text)
    files = {rel: text for _, rel, text in best.values()}
    return files, sorted(names - set(best))


def _lineage_space(svc, client_dir: str, am: str) -> str | None:
    """Space donde se CAPTURÓ el linaje de la raíz (``.lineage_runs/<cliente>/<Space>/analytic-model/<AM>/lineage-manifest.json``), solo si es
    UNO: dos o más Spaces con captura no determinan el origen."""
    base = svc.catalog_dir() / ".lineage_runs" / client_dir
    try:
        hits = sorted(d.name for d in base.iterdir() if d.is_dir() and (d / "analytic-model" / am / "lineage-manifest.json").is_file())
    except OSError:
        return None
    return hits[0] if len(hits) == 1 and gd.SOURCE_SPACE_RE.match(hits[0]) else None


def confirmed_source_space(client: str, am: str, *, store=store_mod) -> dict | None:
    """Última confirmación del dueño del Space de origen de `{client, AM}` (o None)."""
    events = store._dedupe_and_check(store.load_events(client, gd.installation_source_space_technical_id(am)))
    events = [e for e in events if e.get("kind") == gd.KIND_INSTALLATION_SOURCE_SPACE]
    return max(events, key=lambda e: (gd.parse_utc(e["decided_at"]), e["event_id"])) if events else None


def source_space(client: str, client_dir: str, am: str, *, store=store_mod) -> tuple[str | None, str | None]:
    """Space de ORIGEN del modelo y su base, por procedencia ya disponible: historial de publicación → linaje capturado en un único Space →
    confirmación explícita del dueño. Nunca se infiere ni se completa; no es el Space destino de la instalación (ese lo elige quien instala)."""
    from webapp.services import assessment_service as svc
    space = svc.published_space(client_dir, am)
    if space:
        return space, "PUBLICATION_LEDGER"
    space = _lineage_space(svc, client_dir, am)
    if space:
        return space, "LINEAGE_CAPTURE"
    ev = confirmed_source_space(client, am, store=store)
    return (ev["source_space"], "OWNER_CONFIRMED") if ev else (None, None)


def member_source(client: str, entry_id: str, *, store=store_mod) -> dict:
    """Raíz, nombre y Space de origen de UN miembro (liviano: sin leer definiciones). ``space`` None ⇒ requiere confirmación del dueño."""
    from webapp.services import assessment_presenter as ap
    from webapp.services import assessment_service as svc
    entry = _entry(client, entry_id)
    out = {"entry_id": entry_id, "root": None, "label": entry_id, "space": None, "basis": None}
    if entry is None:
        return out
    try:
        am = svc.status_for_entry(entry).terminal_am
        client_dir = svc.resolve_entry(entry).client_dir
    except Exception:                                   # noqa: BLE001
        return out
    if not am or not client_dir:
        return out
    name, _tech = ap.model_title(entry, am)
    space, basis = source_space(client, client_dir, am, store=store)
    return {**out, "root": am, "label": name or am, "space": space, "basis": basis}


def record_source_spaces(*, client: str, ref: dict, confirmations: dict[str, str], rationale: str, actor: str, store=store_mod,
                         now: datetime | None = None) -> int:
    """Registra la confirmación explícita del Space de origen de cada miembro SIN procedencia (``{entry_id: Space}``). Solo miembros del alcance;
    un modelo con procedencia acreditada no se sobreescribe con una confirmación. Valor vacío ⇒ no se confirma (sin inventar)."""
    decided_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    events = []
    for entry_id, value in (confirmations or {}).items():
        value = (value or "").strip()
        if not value:
            continue
        if entry_id not in ref["members"]:
            raise TransferError("SOURCE_SPACE_NOT_A_MEMBER", "El modelo no pertenece al alcance vinculado.")
        if not gd.SOURCE_SPACE_RE.match(value):
            raise TransferError("SOURCE_SPACE_INVALID", f"El Space de origen «{value[:40]}» no es un identificador de Space válido.")
        m = member_source(client, entry_id, store=store)
        if not m["root"]:
            raise TransferError("NOT_BUILDABLE", f"No se puede identificar el modelo {entry_id}.")
        if m["basis"] in ("PUBLICATION_LEDGER", "LINEAGE_CAPTURE"):
            continue
        events.append(gd.build_installation_source_space(event_id="is_" + secrets.token_hex(12), client=client, model=m["root"],
                                                         source_space=value, rationale=rationale.strip(), actor=actor, decided_at=decided_at))
    for e in events:
        store.append_event(e)
    return len(events)


def pool_flow(files: dict[str, str]) -> tuple[str | None, int]:
    """``flow`` de ``installation-supply/v1``: la ruta del flujo que el Catálogo COMPONE sobre el pool del paquete (no la carpeta del modelo en el
    Catálogo completo del cliente: ahí el nombre puede llevar desambiguación por colisión con otros modelos que el paquete no contiene). El
    servicio reconstruye el Catálogo con esos mismos archivos y busca esta ruta exacta. Se usa el MISMO generador del Catálogo del Hub, con la
    misma agrupación por (cliente, dominio) y sin nombres gobernados, en directorios temporales (nada se escribe en el Catálogo).
    Devuelve ``(ruta, cantidad de flujos compuestos)``: solo hay ruta si el pool compone exactamente UN flujo (sin elegir uno por inferencia)."""
    import tempfile
    from tools.catalog import generate_catalog as gc
    with tempfile.TemporaryDirectory(prefix="hub-supply-in-") as tin, tempfile.TemporaryDirectory(prefix="hub-supply-out-") as tout:
        tin_p, tout_p = Path(tin), Path(tout)
        groups: dict[tuple[str, str], list[Path]] = {}
        for key, text in files.items():
            parts = tuple(key.split("/"))
            target = tin_p.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            cd = gc._client_domain_for(parts) if key.endswith(".json") else None
            if cd is not None:
                groups.setdefault(cd, []).append(target)
        for (cli, dom), jsons in sorted(groups.items()):
            gc.process_folder(tin_p / cli / dom, tout_p, cli.replace("_", " "), dom.replace("_", " "), json_files=sorted(jsons), txt_files=[],
                              governed_names={})
        flows = sorted({f"{q.parent.parent.name}/{q.parent.name}" for q in tout_p.rglob("flujo_*.md")})
    return (flows[0] if len(flows) == 1 else None), len(flows)


def build_member(client: str, entry_id: str, actor: str) -> dict:
    """Paquete de UN modelo del alcance: ``{entry_id, state, document?, supply_id?, reason?}``. Solo lectura."""
    from webapp.services import assessment_presenter as ap
    from webapp.services import assessment_service as svc
    entry = _entry(client, entry_id)
    if entry is None:
        return {"entry_id": entry_id, "state": NOT_BUILDABLE, "reason": "El modelo ya no está en el Catálogo del cliente."}
    try:
        status = svc.status_for_entry(entry)
        res = svc.resolve_entry(entry)
    except Exception:                                   # noqa: BLE001
        return {"entry_id": entry_id, "state": NOT_BUILDABLE, "reason": "No se pudo leer el Assessment del modelo."}
    am = status.terminal_am
    ident = svc.closure_identity(status.profile)
    if not am or res.pool_root is None or not res.client_dir or ident is None:
        return {"entry_id": entry_id, "state": NOT_BUILDABLE, "reason": "El modelo no tiene un Assessment con su cierre de definiciones."}
    names = set(ident[3]) | {am}
    try:
        files, missing = _closure_files(res, names)
    except Exception:                                   # noqa: BLE001
        return {"entry_id": entry_id, "state": NOT_BUILDABLE, "reason": "No se pudieron leer las definiciones del modelo."}
    if missing:
        return {"entry_id": entry_id, "state": NOT_BUILDABLE, "reason": f"Faltan {len(missing)} definiciones del cierre en el Catálogo.",
                "missing": missing[:20]}
    if len(files) > 500:
        return {"entry_id": entry_id, "state": NOT_BUILDABLE, "reason": "El cierre supera las 500 definiciones que admite un paquete."}
    space, basis = source_space(client, res.client_dir, am)
    if not space:
        return {"entry_id": entry_id, "state": NOT_BUILDABLE, "needs_source_space": True,
                "reason": "Falta el Space de origen: no hay procedencia acreditada ni confirmación del dueño."}
    name, _tech = ap.model_title(entry, am)
    try:
        flow, n_flows = pool_flow(files)
    except Exception:                                   # noqa: BLE001
        flow, n_flows = None, -1
    if not flow:
        return {"entry_id": entry_id, "state": NOT_BUILDABLE,
                "reason": ("No se pudo componer el flujo del paquete con el Catálogo." if n_flows < 0 else
                           f"Las definiciones del paquete componen {n_flows} flujos en el Catálogo; no se puede identificar el del modelo.")}
    doc = {"contract": vh.SUPPLY_CONTRACT, "label": (name or am)[:200], "space": space[:200], "root": am, "flow": flow[:200],
           "nota": TRANSFER_NOTE, "files": files, "source_alternatives": {}, "transfer": {"authorized_by": actor[:200]}}
    if len(vh.supply_canonical(doc)) > SUPPLY_MAX_BYTES:
        return {"entry_id": entry_id, "state": NOT_BUILDABLE, "reason": "El paquete supera los 16 MiB que admite la recepción del servicio."}
    return {"entry_id": entry_id, "state": BUILT, "document": doc, "supply_id": vh.supply_id_of(doc), "files": len(files), "root": am,
            "label": doc["label"], "space": doc["space"], "space_basis": basis}


def build(client: str, ref: dict, actor: str, *, builder=None) -> list[dict]:
    """Paquetes de todos los modelos del alcance ratificado (en el orden de sus miembros)."""
    make = builder or build_member
    return [make(client, m, actor) for m in ref["members"]]


def authorize_and_deliver(*, client: str, model: str, binding: dict, rationale: str, actor: str, vh_client, builder=None,
                          store=store_mod, now: datetime | None = None, source_spaces: dict[str, str] | None = None) -> dict:
    """Autoriza (registro gobernado) y entrega los paquetes del alcance vinculado. Todo o nada en el ARMADO: si un modelo no es empaquetable no se
    registra ni se envía nada. La autorización se registra ANTES de enviar; luego se envía cada paquete y se verifica su ``supply_id``."""
    ref = binding.get("package_ref") or {}
    if not gd.is_grouping_ref(ref):
        raise TransferError("NOT_A_HUB_GROUPING", "Solo se transfieren alcances del Hub.")
    if not (rationale or "").strip():
        raise TransferError("RATIONALE_REQUIRED", "Indicá el motivo de la autorización.")
    if vh_client is None:
        raise TransferError("NOT_CONFIGURED", "El servicio de instalación no está configurado en el Hub.")
    if source_spaces:
        record_source_spaces(client=client, ref=ref, confirmations=source_spaces, rationale=rationale, actor=actor, store=store, now=now)
    pkgs = build(client, ref, actor, builder=builder)
    blocked = [p for p in pkgs if p["state"] != BUILT]
    if blocked:
        first = blocked[0]
        raise TransferError("NOT_BUILDABLE", f"No se puede armar el paquete de {first['entry_id']}: {first['reason']}")
    decided_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    event = gd.build_installation_transfer(
        event_id="it_" + secrets.token_hex(12), client=client, model=model, binding_event_id=binding["event_id"], grouping_id=ref["grouping_id"],
        packages=[{"entry_id": p["entry_id"], "root": p["root"], "supply_id": p["supply_id"], "files": p["files"], "label": p["label"],
                   **({"space": p["space"], "space_basis": p["space_basis"]} if p.get("space_basis") else {})} for p in pkgs],
        rationale=rationale.strip(), actor=actor, decided_at=decided_at)
    store.append_event(event)
    delivered = []
    for p in pkgs:
        try:
            out = vh_client.deliver_supply(p["document"])
            delivered.append({"entry_id": p["entry_id"], "supply_id": out["supply_id"], "state": out.get("state") or "STORED"})
        except vh.VanHausError as exc:
            delivered.append({"entry_id": p["entry_id"], "supply_id": p["supply_id"], "state": "FAILED", "code": exc.service_code or exc.code})
    return {"event": event, "delivered": delivered}


def retry_pending(*, client: str, model: str, binding: dict, vh_client, builder=None, store=store_mod) -> dict:
    """Reintenta SOLO los paquetes aún no recibidos de la transferencia autorizada para ESTE alcance vigente (sin un registro nuevo: la
    autorización ya existe). Cada paquete se rearma y debe tener EXACTAMENTE el ``supply_id`` autorizado; si cambió, no se envía (hace falta una
    autorización nueva). Reenviar lo recibido es idempotente del lado del servicio; igual no se reenvía."""
    ref = binding.get("package_ref") or {}
    tr = latest_transfer(client, model, store=store)
    if not tr or tr.get("binding_event_id") != binding.get("event_id") or tr.get("grouping_id") != ref.get("grouping_id"):
        raise TransferError("TRANSFER_NOT_FOR_SCOPE", "No hay una transferencia autorizada para el alcance vigente.")
    if vh_client is None:
        raise TransferError("NOT_CONFIGURED", "El servicio de instalación no está configurado en el Hub.")
    listed = {s["supply_id"] for s in vh_client.supplies()}
    pending = [p for p in tr["packages"] if p["supply_id"] not in listed]
    delivered = []
    for p in pending:
        m = (builder or build_member)(client, p["entry_id"], tr["actor"])
        if m.get("state") != BUILT or m.get("supply_id") != p["supply_id"]:
            delivered.append({"entry_id": p["entry_id"], "supply_id": p["supply_id"], "state": "FAILED", "code": "PACKAGE_CHANGED"})
            continue
        try:
            out = vh_client.deliver_supply(m["document"])
            delivered.append({"entry_id": p["entry_id"], "supply_id": out["supply_id"], "state": out.get("state") or "STORED"})
        except vh.VanHausError as exc:
            delivered.append({"entry_id": p["entry_id"], "supply_id": p["supply_id"], "state": "FAILED", "code": exc.service_code or exc.code})
    return {"event": tr, "delivered": delivered}


def latest_transfer(client: str, model: str, *, store=store_mod) -> dict | None:
    """Última autorización de transferencia de `{client, AM}` (o None)."""
    events = store._dedupe_and_check(store.load_events(client, gd.installation_transfer_technical_id(model)))
    events = [e for e in events if e.get("kind") == gd.KIND_INSTALLATION_TRANSFER]
    return max(events, key=lambda e: (gd.parse_utc(e["decided_at"]), e["event_id"])) if events else None
