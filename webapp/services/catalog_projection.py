"""Frontera de SALIDA del Catálogo VanHaus → representación institucional del Hub (HCA-2B).

Proyecta un resultado ``catalog-response/v1`` (``catalog-operation/v1`` → ``catalog-build/v2``) VÁLIDO hacia el Markdown histórico del Catálogo
(``flujo_*.md`` + ``vistas/*.md``), SIN recalcular nada metodológico (HCA-D05): los bloques ``auto`` llegan de VanHaus y se toman TAL CUAL; la única
transformación de contenido es la traducción institucional de ``compliance`` (``verdict`` → ``mirada_danwor``, ``fitness`` → ``apto_para`` con las 6
frases históricas). No invoca ``generate_all`` / ``process_folder`` / ``render_*`` / ``evaluate_*`` / ``load_folder`` ni ningún evaluador.

Reutiliza del generador institucional congelado (``tools/catalog/generate_catalog.py``, sin modificarlo) SOLO helpers de presentación:
``_fm`` (serialización del front-matter), ``artifact_metadata_rows`` (fuente única de la tabla de metadata), ``_typed_artifact`` (si la fila «Capa»
se omite) y ``_capa_of`` (prefijo de capa en el bloque de linaje del flujo, calculado sobre los campos que VanHaus ya devolvió en el ``auto`` de cada
vista). Ninguno participa del veredicto, la aptitud, los hallazgos, el linaje ni la portabilidad, que llegan resueltos.

Curaduría (HCA-D02 / HCA-D06): la fusión es LOCAL. El bloque ``manual`` se lee de los ``.md`` existentes del Catálogo del consumidor (lectura estricta
de HCA-2A: un bloque ilegible o inválido NO se proyecta, HCA-D04) y se fusiona con la plantilla histórica. La migración de la curaduría del
'General' previo a un modelo único se reproduce con la misma regla del generador (ver ``_general_migration``). La curaduría que pudiera venir en la
respuesta (solo con FULL) se ignora: no hay una segunda fuente de verdad.

``obsolete_outputs`` es una PROPUESTA del motor: se valida y se devuelve, nunca se poda. No hay escrituras: el resultado es en memoria;
``materialize`` escribe solo en un destino efímero explícito, vacío y fuera de las raíces prohibidas. Las firmas de VanHaus se preservan verbatim
(HCA-D07); ``representation_digest`` es del CONSUMIDOR (Markdown materializado) y no se atribuye a VanHaus.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

PROJECTION_VERSION = "catalog-projection/v1"
RESPONSE_CONTRACT = "catalog-response/v1"
OPERATION_VERSION = "catalog-operation/v1"
BUILD_CONTRACT = "catalog-build/v2"
PROJECTED, PARTIALLY_PROJECTED, NOT_PROJECTABLE = "PROJECTED", "PARTIALLY_PROJECTED", "NOT_PROJECTABLE"
MATERIALIZABLE = frozenset({PROJECTED, PARTIALLY_PROJECTED})

# Códigos (estables; sin datos sensibles)
RESPONSE_INVALID = "RESPONSE_INVALID"
CONTRACT_UNEXPECTED = "CONTRACT_UNEXPECTED"
RESULT_REJECTED = "RESULT_REJECTED"
RESULT_FAILED = "RESULT_FAILED"
RESULT_INVALID = "RESULT_INVALID"
VERDICT_UNKNOWN = "VERDICT_UNKNOWN"
FITNESS_UNKNOWN = "FITNESS_UNKNOWN"
PATH_INVALID = "PATH_INVALID"
CURATION_UNREADABLE = "CURATION_UNREADABLE"
CURATION_INVALID = "CURATION_INVALID"
MATERIALIZATION_REFUSED = "MATERIALIZATION_REFUSED"
CLIENT_IDENTITY_COLLISION = "CLIENT_IDENTITY_COLLISION"
OUTPUT_PATH_COLLISION = "OUTPUT_PATH_COLLISION"

GROUP_OUTCOMES = frozenset({"BUILT", "NO_ENTITIES", "RETIRED", "OUT_OF_SCOPE"})
_FLOW_AUTO_KEYS = ("tipo", "dominio", "artefactos", "linaje", "origenes", "compliance")
_SEGMENT = re.compile(r"^[^/\\\x00]+$")


class ProjectionError(Exception):
    def __init__(self, code: str, reason: str | None = None):
        super().__init__(f"{code}:{reason}" if reason else code)
        self.code, self.reason = code, reason


def _gc():
    from tools.catalog import generate_catalog as gc                    # import perezoso: el generador no se importa en LOCAL
    return gc


def fitness_table() -> dict[str, str]:
    """``fitness`` (código neutral de VanHaus) → frase institucional histórica de ``apto_para``. Las 6 ramas de ``evaluate_compliance`` del
    generador institucional (acreditadas en F3-B.4): las canónicas se construyen desde ``APTO_CANONICAL`` (fuente única) y las descriptivas son
    los literales del generador. Es TRADUCCIÓN de representación: la rama ya la decidió VanHaus."""
    apto = _gc().APTO_CANONICAL
    return {
        "CONCEPTUAL_INSPIRATION_WITH_RESERVATIONS": apto["parcial"],
        "REUSABLE_WITH_LOCALIZED_RESERVATION": "Reutilizable con reserva puntual — origen crudo minoritario y periférico",
        "REUSABLE_WITH_SPECIFICITY_BW_BRIDGE": f"{apto['buena']} (BW Bridge)",
        "REUSABLE_REFERENCE_MINOR_NOTES": f"{apto['plena']} (atender notas menores)",
        "REUSABLE_STANDARD_VIEW_ORIGIN": "Reutilizable — origen por vista estándar SAP",
        "REUSABLE_REVIEW_ORIGIN": "Reutilizable — revisar origen",
    }


VERDICT_ICON = {"plena": "🟢", "buena": "🟡", "parcial": "🟠"}     # render_flujo del generador institucional
FINDING_ICON = {"alto": "🔴", "medio": "🟡", "nota": "🔵"}


@dataclass
class ProjectionResult:
    status: str
    code: str | None = None
    reason: str | None = None
    outputs: dict[str, str] = field(default_factory=dict)             # {ruta relativa al Catálogo: Markdown} en el orden del generador
    proposals: list[dict] = field(default_factory=list)               # obsolete_outputs del motor (propuesta; nunca aplicada)
    retired: list[dict] = field(default_factory=list)
    diagnostics: list[dict] = field(default_factory=list)
    curation: dict[str, dict] = field(default_factory=dict)           # {ruta: {"source": LOCAL|MIGRATED_FROM_GENERAL|NONE}}
    provenance: dict = field(default_factory=dict)                    # firmas VanHaus VERBATIM + identidad de la solicitud
    representation_digest: str | None = None                          # del CONSUMIDOR

    def as_record(self) -> dict:
        """Metadatos no sensibles para telemetría (sin contenido)."""
        return {"projection_version": PROJECTION_VERSION, "status": self.status, "code": self.code, "reason": self.reason,
                "outputs": len(self.outputs), "proposals": len(self.proposals), "retired": len(self.retired),
                "diagnostics": [d.get("code") for d in self.diagnostics], "representation_digest": self.representation_digest,
                "vanhaus_signatures": {k: self.provenance.get("vanhaus_signatures", {}).get(k) for k in ("evidence", "result", "context", "policy")}}


# ─────────────────────────── admisibilidad del resultado ───────────────────────────
def _require(cond: bool, code: str, reason: str) -> None:
    if not cond:
        raise ProjectionError(code, reason)


def materialization_client(client_dir: str) -> str:
    """Identidad de MATERIALIZACIÓN institucional del cliente, la transformación efectiva del generador histórico: ``generate_all`` pasa
    ``cliente = cliente_dir.replace("_", " ")`` y ``process_folder`` escribe en ``cli_dir = out_root / cliente.replace(" ", "_")``, es decir
    ``client_dir.replace(" ", "_")``. Distingue tres identidades: carpeta física del pool (= ``group.client_dir`` que devuelve VanHaus, que no se
    modifica), carpeta de materialización (= ``flow.client_dir``) y la clave de alcance del adaptador (HCA-2A)."""
    return client_dir.replace(" ", "_")


def _segment(value: Any) -> str:
    _require(isinstance(value, str) and bool(_SEGMENT.match(value)) and value not in (".", ".."), PATH_INVALID, "SEGMENT")
    return value


def _operation(response: Any) -> dict:
    _require(isinstance(response, dict), RESPONSE_INVALID, "NOT_A_MAPPING")
    if response.get("contract") == RESPONSE_CONTRACT:
        op = response.get("operation")
    elif "operation_version" in response:                                 # operación directa (sin envoltorio HTTP)
        op = response
    else:
        raise ProjectionError(CONTRACT_UNEXPECTED, "RESPONSE_CONTRACT")
    _require(isinstance(op, dict), RESPONSE_INVALID, "OPERATION_MISSING")
    _require(op.get("operation_version") == OPERATION_VERSION and op.get("catalog_contract") == BUILD_CONTRACT, CONTRACT_UNEXPECTED, "OPERATION_CONTRACT")
    return op


def _check_flow(f: Any, group: dict, fitness: dict) -> None:
    _require(isinstance(f, dict), RESULT_INVALID, "FLOW")
    for k in ("client_dir", "folder", "path", "cliente", "dominio", "auto", "vistas", "portability"):
        _require(k in f, RESULT_INVALID, f"FLOW_{k.upper()}")
    _require(_segment(f["client_dir"]) == materialization_client(group["client_dir"]), RESULT_INVALID, "FLOW_CLIENT")
    _require(f["path"] == f"{f['client_dir']}/{_segment(f['folder'])}", PATH_INVALID, "FLOW_PATH")
    auto = f["auto"]
    _require(isinstance(auto, dict) and tuple(auto)[:6] == _FLOW_AUTO_KEYS and set(auto) <= set(_FLOW_AUTO_KEYS) | {"portabilidad_bdc"},
             RESULT_INVALID, "FLOW_AUTO_KEYS")
    _require(auto["tipo"] == "flujo" and auto["dominio"] == f["dominio"], RESULT_INVALID, "FLOW_AUTO_IDENTITY")
    comp = auto["compliance"]
    _require(isinstance(comp, dict) and list(comp) == ["verdict", "fitness", "hallazgos"], RESULT_INVALID, "COMPLIANCE_KEYS")
    _require(comp["verdict"] in VERDICT_ICON, VERDICT_UNKNOWN, "VERDICT")
    _require(comp["fitness"] in fitness, FITNESS_UNKNOWN, "FITNESS")
    _require(isinstance(comp["hallazgos"], list), RESULT_INVALID, "FINDINGS")
    vistas = f["vistas"]
    _require(isinstance(vistas, dict) and isinstance(auto["artefactos"], list) and set(vistas) == set(auto["artefactos"]), RESULT_INVALID, "VIEWS")
    for name, v in vistas.items():
        _segment(name)
        _require(isinstance(v, dict) and v.get("tipo") == "vista" and v.get("nombre") == name, RESULT_INVALID, "VIEW_AUTO")
    port = f["portability"]
    _require(isinstance(port, dict) and port.get("status") in ("EVALUATED", "NOT_EVALUATED"), RESULT_INVALID, "PORTABILITY_STATUS")
    _require((port["status"] == "EVALUATED") == ("portabilidad_bdc" in auto), RESULT_INVALID, "PORTABILITY_INCONSISTENT")


def _admit(response: Any) -> tuple[dict, dict]:
    op = _operation(response)
    ex, adm, cat = op.get("execution") or {}, op.get("admissibility") or {}, op.get("catalog")
    if ex.get("status") == "REJECTED" or adm.get("status") == "REJECTED":
        raise ProjectionError(RESULT_REJECTED, str(ex.get("error_code") or adm.get("error_code") or "REJECTED")[:64])
    if ex.get("status") == "FAILED":
        raise ProjectionError(RESULT_FAILED, str(ex.get("error_code") or "FAILED")[:64])
    _require(ex.get("status") == "SUCCEEDED" and adm.get("status") == "ADMITTED", RESULT_INVALID, "EXECUTION")
    _require(isinstance(cat, dict) and cat.get("contract") == BUILD_CONTRACT, CONTRACT_UNEXPECTED, "BUILD_CONTRACT")
    _require((cat.get("execution") or {}).get("status") == "SUCCEEDED", RESULT_INVALID, "BUILD_EXECUTION")
    for k, kind in (("groups", list), ("obsolete_outputs", list), ("signatures", dict), ("diagnostics", dict)):
        _require(isinstance(cat.get(k), kind), RESULT_INVALID, k.upper())
    fitness = fitness_table()
    for g in cat["groups"]:
        _require(isinstance(g, dict) and g.get("outcome") in GROUP_OUTCOMES, RESULT_INVALID, "GROUP")
        _segment(g.get("client_dir"))
        _segment(g.get("domain_dir"))
        _require(isinstance(g.get("flows"), list) and isinstance(g.get("retired"), list), RESULT_INVALID, "GROUP_FIELDS")
        _require(g["outcome"] == "BUILT" or not g["flows"], RESULT_INVALID, "GROUP_FLOWS_OUTCOME")
        for f in g["flows"]:
            _check_flow(f, g, fitness)
    clients = {materialization_client(g["client_dir"]) for g in cat["groups"]}         # obsolete_outputs viene en identidad de materialización
    for o in cat["obsolete_outputs"]:
        _require(isinstance(o, dict) and o.get("proposal") == "SUPERSEDED", RESULT_INVALID, "OBSOLETE")
        _require(_segment(o.get("client_dir")) in clients, RESULT_INVALID, "OBSOLETE_CLIENT")
        _segment(o.get("domain_dir"))
    return op, cat


def _identity_collisions(groups: list[dict]) -> dict[str, list[str]]:
    """Identidades físicas DISTINTAS que resuelven a la misma carpeta de materialización (sin distinguir mayúsculas: el Catálogo puede vivir en un
    sistema de archivos que no las distingue). Ej.: ``Cliente Esp`` y ``Cliente_Esp``. El generador las escribiría en la misma carpeta."""
    by_mat: dict[str, set[str]] = {}
    for g in groups:
        by_mat.setdefault(materialization_client(g["client_dir"]).casefold(), set()).add(g["client_dir"])
    return {k: sorted(v) for k, v in by_mat.items() if len(v) > 1}


# ─────────────────────────── curaduría local (HCA-D06) ───────────────────────────
def _local_manual(catalog_root: Path | None, rel: str) -> dict | None:
    """Bloque manual del ``.md`` existente (``None`` si no existe). Lectura ESTRICTA de HCA-2A (inválido ⇒ no se proyecta)."""
    if catalog_root is None:
        return None
    path = Path(catalog_root).joinpath(*PurePosixPath(rel).parts)
    if path.is_symlink():
        raise ProjectionError(PATH_INVALID, "SYMLINK")
    if not path.is_file():
        return None
    from webapp.services import catalog_request_adapter as A
    try:
        return A.read_manual(path)
    except A.CatalogRequestError as exc:
        raise ProjectionError(CURATION_UNREADABLE if exc.code == A.CURATION_UNREADABLE else CURATION_INVALID, exc.reason) from None


def _vocab_domains() -> frozenset[str]:
    return frozenset(canonical for canonical, _kws in _gc()._DOMAIN_VOCAB)


def _general_migration(group: dict, catalog_root: Path | None) -> tuple[dict, dict] | None:
    """Regla del generador (``process_folder``, gc:1360-1378): con dominio 'General' y UN único modelo analítico sin vocabulario de dominio, el
    flujo se nombra por el cubo y la curaduría del 'General' previo (sin ``proyecto``) se siembra donde el destino no tiene curaduría propia.
    Se identifica desde el resultado de VanHaus, sin recalcular el dominio: grupo 'General', un solo flujo construido, ningún modelo retirado
    (⇒ un único cubo) y dominio final fuera del vocabulario canónico (⇒ nombrado por el cubo, no por ``_infer_domain``)."""
    if group["domain_dir"] != "General" or group["outcome"] != "BUILT" or len(group["flows"]) != 1 or group["retired"]:
        return None
    flow = group["flows"][0]
    if flow["folder"] == "General" or flow["dominio"] in _vocab_domains():
        return None
    mat = flow["client_dir"]                                              # el generador lee el 'General' previo desde ``cli_dir`` (materialización)
    base = f"{mat}/General"
    clean = lambda m: {k: v for k, v in (m or {}).items() if k != "proyecto"}
    legacy_flow = clean(_local_manual(catalog_root, f"{base}/flujo_General.md"))
    legacy_vistas = {}
    root = Path(catalog_root) / mat / "General" / "vistas" if catalog_root is not None else None
    for vp in sorted(root.glob("*.md")) if root is not None and root.is_dir() else []:
        manual = clean(_local_manual(catalog_root, f"{base}/vistas/{vp.name}"))
        if manual:
            legacy_vistas[vp.stem] = manual
    return legacy_flow, legacy_vistas


def _overrides(group: dict, flow: dict, catalog_root: Path | None) -> tuple[dict, dict, dict]:
    """(override del flujo, {vista: override}, {ruta: fuente}). Precedencia del generador: la curaduría propia del destino gana; si no hay, la
    migrada del 'General' (solo en la rama de migración); si no hay ninguna, ``{}``."""
    migration = _general_migration(group, catalog_root)
    base = flow["path"]
    sources = {}

    def pick(rel: str, migrated: dict | None) -> dict:
        own = _local_manual(catalog_root, rel)
        if own:
            sources[rel] = {"source": "LOCAL"}
            return own
        if migrated:
            sources[rel] = {"source": "MIGRATED_FROM_GENERAL"}
            return copy.deepcopy(migrated)
        sources[rel] = {"source": "NONE"}
        return {}

    fl = pick(f"{base}/flujo_{flow['folder']}.md", migration[0] if migration else None)
    vs = {n: pick(f"{base}/vistas/{n}.md", (migration[1] if migration else {}).get(n)) for n in flow["vistas"]}
    return fl, vs, sources


# ─────────────────────────── renderer institucional ───────────────────────────
class _Ent:
    """Vista de SOLO LECTURA sobre el ``auto`` de una vista devuelto por VanHaus, para los helpers de presentación (``_capa_of``)."""

    def __init__(self, a: dict):
        self.name, self.remote_entity = a["nombre"], a.get("origen_remoto") or ""
        self.data_category, self.modeling_pattern = a.get("data_category") or "", a.get("modeling_pattern") or ""


def project_compliance(comp: dict) -> dict:
    """``{verdict, fitness, hallazgos}`` → ``{mirada_danwor, apto_para, hallazgos}`` (mismo orden de claves que el generador)."""
    return {"mirada_danwor": comp["verdict"], "apto_para": fitness_table()[comp["fitness"]], "hallazgos": comp["hallazgos"]}


def render_vista(auto: dict, cliente: str, proyecto: str, manual_override: dict) -> str:
    gc = _gc()
    typed_key, _layer = gc._typed_artifact(auto["nombre"])
    manual = {"cliente": cliente, "proyecto": proyecto, "descripcion_negocio": "", "notas": "", **(manual_override or {})}
    rows = gc.artifact_metadata_rows(
        capa="" if typed_key else auto["capa"], artefacto=auto["artefacto_tecnico"], uso=auto["uso_semantico"] or None,
        origen=(f"`{auto['origen_remoto']}` · conexión `{auto['conexion']}`" if auto["origen_remoto"] else None),
        deriva_de=auto["upstreams"] or (), modeling_pattern=auto["modeling_pattern"] or None)
    md = [gc._fm(auto, manual), f"# {auto['nombre']}", "", "| Propiedad | Valor |", "|---|---|"]
    md += [f"| {k} | {v} |" for k, v in rows]
    md.append("")
    fields = auto["campos"]
    measures = [f for f in fields if f.get("medida")]
    attrs = [f for f in fields if not f.get("medida")]
    if measures:
        md += [f"#### Medidas ({len(measures)})", "", "| Medida | Descripción | Tipo | Long. |", "|---|---|---|---|"]
        md += [f"| `{f['campo']}` | {f['label'] or '—'} | {f['tipo']} | {f['longitud'] or '—'} |" for f in measures]
        md.append("")
    if attrs:
        md += [f"#### {'Atributos' if measures else 'Campos'} ({len(attrs)})", ""]
        md += ["| Campo | Descripción | Tipo | Long. | Clave | Relación |", "|---|---|---|---|:--:|---|"]
        for f in attrs:
            rel = f"→ `{f['assoc']}`" if f.get("assoc") else ""
            md.append(f"| `{f['campo']}` | {f['label'] or '—'} | {f['tipo']} | {f['longitud'] or '—'} | {'🔑' if f['key'] else ''} | {rel} |")
        md.append("")
    return "\n".join(md)


def render_flujo(flow_auto: dict, vistas: dict, cliente: str, proyecto: str, manual_override: dict) -> str:
    gc = _gc()
    comp = flow_auto["compliance"]
    manual = {"cliente": cliente, "proyecto": proyecto, "dominio": "", "intent_negocio": "", "extraccion_corporativa": "",
              "compliance_veredicto_confirmado": "", "notas_senior": "", **(manual_override or {})}
    veredicto, apto, dominio = comp["mirada_danwor"], comp["apto_para"], flow_auto["dominio"]
    md = [gc._fm(flow_auto, manual), f"# Flujo · {dominio} — {cliente}", "",
          f"**Cumplimiento:** {VERDICT_ICON.get(veredicto, '⚪')} mirada Danwor **{veredicto}** — {apto}", "", "## Linaje", "", "```text"]
    for name in flow_auto["artefactos"]:                                  # orden de VanHaus (= orden del generador)
        v = vistas[name]
        up = v["upstreams"]
        arrow = f"  ← {', '.join(up)}" if up else (f"  (origen: {v['origen_remoto']})" if v["origen_remoto"] else "")
        md.append(f"{gc._capa_of(_Ent(v))} · {name}{arrow}")
    md += ["```", "", "## Hallazgos de cumplimiento", ""]
    if not comp["hallazgos"]:
        md.append("Sin desvíos detectados.")
    for f in comp["hallazgos"]:
        md.append(f"- {FINDING_ICON.get(f['severidad'], '•')} **{f['titulo']}**  \n  _Evidencia:_ {f['evidencia']}")
    md.append("")
    return "\n".join(md)


# ─────────────────────────── proyección ───────────────────────────
def project_catalog(response: Any, *, catalog_root: Path | None = None, request_digest: str | None = None, execution_id: str | None = None) -> ProjectionResult:
    """Proyecta un resultado VÁLIDO de VanHaus. Nunca lanza: un resultado no proyectable vuelve como ``NOT_PROJECTABLE`` con código, sin outputs.
    ``catalog_root``: Catálogo institucional del consumidor (solo LECTURA de los bloques manual existentes). No muta la entrada."""
    try:
        op, cat = _admit(response)
        cat = copy.deepcopy(cat)
        res = ProjectionResult(status=PROJECTED)
        res.provenance = {"projection_version": PROJECTION_VERSION, "request_digest": request_digest, "execution_id": execution_id,
                          "vanhaus_signatures": copy.deepcopy(cat["signatures"]), "vanhaus_contracts": {"operation": OPERATION_VERSION, "build": BUILD_CONTRACT}}
        if cat["diagnostics"].get("pending_capabilities"):
            res.diagnostics.append({"code": "PENDING_CAPABILITIES", "items": copy.deepcopy(cat["diagnostics"]["pending_capabilities"])})
        collided = _identity_collisions(cat["groups"])
        for key, physical in sorted(collided.items()):                    # se impide SOLO la materialización afectada; nunca se fusiona ni se sobrescribe
            res.diagnostics.append({"code": CLIENT_IDENTITY_COLLISION, "materialization_client": materialization_client(physical[0]),
                                    "physical_clients": physical})
        for g in cat["groups"]:
            if materialization_client(g["client_dir"]).casefold() in collided:
                continue
            res.retired += [copy.deepcopy(h) for h in g["retired"]]
            if g["outcome"] != "BUILT":
                res.diagnostics.append({"code": f"GROUP_{g['outcome']}", "group": f"{g['client_dir']}/{g['domain_dir']}"})
                continue
            for f in g["flows"]:
                if any(f.get("curation", {}).get(k) for k in ("flow",)) or any((f.get("curation") or {}).get("vistas", {}).values()):
                    res.diagnostics.append({"code": "CURATION_ECHO_IGNORED", "flow": f["path"]})
                if f["portability"]["status"] != "EVALUATED":
                    res.diagnostics.append({"code": "PORTABILITY_NOT_EVALUATED", "flow": f["path"], "error_code": f["portability"].get("error_code")})
                proyecto = f"{f['cliente']} · {f['dominio']}"
                fl_ov, vs_ov, sources = _overrides(g, f, catalog_root)
                res.curation.update(sources)
                for name, vauto in f["vistas"].items():              # orden del generador: primero las vistas, después el flujo
                    res.outputs[f"{f['path']}/vistas/{name}.md"] = render_vista(vauto, f["cliente"], proyecto, vs_ov[name])
                fauto = {k: (project_compliance(v) if k == "compliance" else v) for k, v in f["auto"].items()}
                res.outputs[f"{f['path']}/flujo_{f['folder']}.md"] = render_flujo(fauto, f["vistas"], f["cliente"], proyecto, fl_ov)
        res.proposals = [{**copy.deepcopy(o), "action": "NONE"} for o in cat["obsolete_outputs"] if o["client_dir"].casefold() not in collided]
        folded: dict[str, str] = {}
        for path in res.outputs:                                          # dos salidas que el sistema de archivos confundiría: no se materializa
            if folded.setdefault(path.casefold(), path) != path:
                raise ProjectionError(OUTPUT_PATH_COLLISION, "OUTPUT")
        if collided:
            res.status = PARTIALLY_PROJECTED
        res.representation_digest = _digest(res.outputs)
        return res
    except ProjectionError as exc:
        return ProjectionResult(status=NOT_PROJECTABLE, code=exc.code, reason=exc.reason)


def _digest(outputs: dict[str, str]) -> str:
    items = [[p, hashlib.sha256(t.encode("utf-8")).hexdigest()] for p, t in sorted(outputs.items())]
    return hashlib.sha256(json.dumps(items, separators=(",", ":")).encode("utf-8")).hexdigest()


def materialize(result: ProjectionResult, dest: Path, *, forbidden_roots: tuple[Path, ...] = ()) -> list[str]:
    """Escribe los outputs en un destino EFÍMERO explícito (debe existir y estar vacío; nunca dentro de ``forbidden_roots``). Texto UTF-8 con LF.
    No escribe manifiestos, no poda, no aplica propuestas."""
    if result.status not in MATERIALIZABLE:
        raise ProjectionError(MATERIALIZATION_REFUSED, "NOT_PROJECTED")
    dest = Path(dest)
    if dest.is_symlink() or not dest.is_dir() or any(dest.iterdir()):
        raise ProjectionError(MATERIALIZATION_REFUSED, "DEST_NOT_EMPTY_DIR")
    real = dest.resolve()
    for root in forbidden_roots:
        r = Path(root).resolve()
        if real == r or r in real.parents or real in r.parents:
            raise ProjectionError(MATERIALIZATION_REFUSED, "FORBIDDEN_ROOT")
    written = []
    for rel, text in result.outputs.items():
        parts = PurePosixPath(rel).parts
        if not parts or any(not _SEGMENT.match(p) or p in (".", "..") for p in parts):
            raise ProjectionError(PATH_INVALID, "OUTPUT")
        target = real.joinpath(*parts)
        if real not in target.parents:
            raise ProjectionError(PATH_INVALID, "ESCAPE")
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "x", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        written.append(rel)
    return written
