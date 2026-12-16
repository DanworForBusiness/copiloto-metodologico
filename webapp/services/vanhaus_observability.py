"""OBS-01 B2/B3: diagnóstico saneado y métricas de ejecución de VanHaus en el Hub (``hub-execution-stats/v1``). Fuera de toda firma metodológica.

Cada componente mide lo suyo:
  * VanHaus informa ``execution-resources/v1`` (RSS de SU proceso, CPU, etapas, tamaños de entrada) dentro de la respuesta: se CONSUME, no se recalcula.
  * El Hub mide lo suyo (RTT, construcción de la solicitud, tamaño de la respuesta) y clasifica el desenlace.
Diagnóstico conservado (también en fallos): ``stage``, ``code``, ``cause_class`` y ``execution_id``. Solo tokens estables (``[A-Za-z0-9_:.-]``):
nunca ``error_detail`` del motor, mensajes ni excepciones crudas, nombres técnicos del cliente, contenido de evidencia ni credenciales.

Clases de causa (se preservan distintas):
  ``TRANSPORT`` (red, HTTP, capacidad de transporte), ``TECHNICAL_FAILURE`` (el motor FALLÓ o configuración/evidencia técnica inutilizable),
  ``METHODOLOGICAL_REJECTION`` (el motor RECHAZÓ: admisibilidad o desenlace de dominio), ``INSTITUTIONAL_VALIDATION`` (el Hub no admitió el resultado
  o se abstuvo por gobernanza) y ``ROLLBACK`` (la unidad de publicación se deshizo; lo decide el llamador, no la llamada a VanHaus).

Integración con el log operativo: ``collecting()`` abre un colector por operación (ContextVar: la cadena publicación/AD_HOC es sincrónica en un
hilo); ``record()`` agrega un bloque por llamada a VanHaus; ``final_lines()`` arma el bloque compacto final que el llamador emite con su ``on_line``
y anexa a su traza. Sin colector activo (CLI, administración) ``record()`` no hace nada: la telemetría JSONL sigue siendo la custodia.
"""
from __future__ import annotations

import contextlib
import re
from contextvars import ContextVar
from typing import Any, Iterator

CONTRACT = "hub-execution-stats/v1"
RESOURCES_CONTRACT = "execution-resources/v1"

TRANSPORT = "TRANSPORT"
TECHNICAL_FAILURE = "TECHNICAL_FAILURE"
METHODOLOGICAL_REJECTION = "METHODOLOGICAL_REJECTION"
INSTITUTIONAL_VALIDATION = "INSTITUTIONAL_VALIDATION"
ROLLBACK = "ROLLBACK"
CAUSE_LABELS = {TRANSPORT: "error de transporte", TECHNICAL_FAILURE: "falla técnica", METHODOLOGICAL_REJECTION: "rechazo metodológico",
                INSTITUTIONAL_VALIDATION: "validación institucional", ROLLBACK: "unidad deshecha (rollback)"}
CAPABILITY_LABELS = {"catalog": "Catálogo", "governed": "Assessment GOVERNED", "ad_hoc": "Assessment AD_HOC"}

_TOKEN = re.compile(r"^[A-Za-z0-9_.:-]{1,96}$")
_HEX_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")              # execution_id de VanHaus (uuid4 hex) o identificador opaco equivalente
_TRANSPORT_CODES = frozenset({"TRANSPORT_ERROR", "TIMEOUT", "TLS_ERROR", "REDIRECT_REFUSED", "UNAUTHORIZED", "ENGINE_BUSY", "HTTP_ERROR",
                              "RESPONSE_INVALID", "REQUEST_INVALID", "LIMIT_EXCEEDED", "ENDPOINT_NOT_ALLOWED", "CAPABILITIES",
                              # modalidad gobernada: rechazo de autorización, rechazo antes de ejecutar, falla técnica sin respuesta (sin consumo)
                              "GOVERNED_REFUSED", "NOT_STARTED", "EXECUTION_FAILED", "RESULT_UNAVAILABLE"})
_TECHNICAL_CODES = frozenset({"CONFIG_INVALID", "POOL_UNAVAILABLE", "PROBE_ERROR"})

_SINK: ContextVar[list | None] = ContextVar("vanhaus_observability_sink", default=None)


def token(value: Any) -> str | None:
    """Token estable o None. Cualquier otra cosa (texto libre, excepciones, rutas) se descarta."""
    return value if isinstance(value, str) and _TOKEN.match(value) else None


def execution_ref(value: Any) -> str | None:
    return value if isinstance(value, str) and _HEX_ID.match(value) else None


def classify(code: str | None) -> str | None:
    """Clase de causa a partir del código estable del Hub (``CatalogRemoteError`` / ``RemoteFailure``). ``None`` = sin fallo."""
    if not code:
        return None
    parts = str(code).split(":")
    head = parts[0]
    if head in ("REMOTE_NOT_SUCCEEDED", "PROJECTION") and len(parts) > 1:   # PROJECTION:<estado>:<código> | REMOTE_NOT_SUCCEEDED:<estado>:<etapa>:<código>
        sub = set(parts[1:3])
        if sub & {"REJECTED", "RESULT_REJECTED"}:
            return METHODOLOGICAL_REJECTION
        if sub & {"FAILED", "RESULT_FAILED"}:
            return TECHNICAL_FAILURE
        return INSTITUTIONAL_VALIDATION
    if head == "DOMAIN":
        return METHODOLOGICAL_REJECTION
    if head == "REQUEST":
        return TRANSPORT if "LIMIT_EXCEEDED" in parts else INSTITUTIONAL_VALIDATION
    if head in _TRANSPORT_CODES:
        return TRANSPORT
    if head in _TECHNICAL_CODES:
        return TECHNICAL_FAILURE
    return INSTITUTIONAL_VALIDATION                                       # inadmisibilidad, identidad, abstención de gobernanza, lock


def diagnostic(*, code: str | None, execution_id: Any = None, operation: Any = None) -> dict | None:
    """Diagnóstico saneado. ``operation`` (``*-operation/v1``) aporta ``stage`` y ``error_code`` del MOTOR cuando no SUCCEEDED (nunca ``error_detail``)."""
    if not code:
        return None
    ex = (operation.get("execution") or {}) if isinstance(operation, dict) else {}
    engine_failed = ex.get("status") in ("REJECTED", "FAILED")
    cause = classify(code)
    if engine_failed and cause in (INSTITUTIONAL_VALIDATION, TECHNICAL_FAILURE, METHODOLOGICAL_REJECTION) and not str(code).startswith(("DOMAIN:", "ABSTAINED:")):
        cause = METHODOLOGICAL_REJECTION if ex.get("status") == "REJECTED" else TECHNICAL_FAILURE   # lo decidió el MOTOR, no el Hub
    return {"cause_class": cause, "code": token(str(code)[:96]) or "UNSPECIFIED",
            "stage": token(ex.get("stage")) if engine_failed else None,
            "engine_code": token(ex.get("error_code")) if engine_failed else None,
            "engine_status": ex.get("status") if engine_failed else None, "execution_id": execution_ref(execution_id)}


def _num(v: Any) -> float | int | None:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def resources_summary(body: Any) -> dict | None:
    """Reduce ``execution-resources/v1`` (de la respuesta de VanHaus) a campos numéricos conocidos. Contrato ausente o distinto ⇒ None."""
    res = body.get("resources") if isinstance(body, dict) else None
    if not isinstance(res, dict) or res.get("contract") != RESOURCES_CONTRACT:
        return None
    rss = res.get("rss_bytes") if isinstance(res.get("rss_bytes"), dict) else {}
    method = res.get("method") if isinstance(res.get("method"), dict) else {}
    transport = res.get("transport") if isinstance(res.get("transport"), dict) else {}
    stages = res.get("stages_s") if isinstance(res.get("stages_s"), dict) else {}
    return {"contract": RESOURCES_CONTRACT, "scope": "process",
            "rss_bytes": {k: _num(rss.get(k)) for k in ("start", "peak_observed", "end")},
            "process_peak_rss_bytes": _num(res.get("process_peak_rss_bytes")),
            "peak_exact": method.get("peak_exact") is True, "samples": _num(method.get("samples")),
            "sample_interval_ms": _num(method.get("sample_interval_ms")), "rss_source": token(method.get("rss_source")),
            "cpu_s": _num(res.get("cpu_s")), "total_s": _num(res.get("total_s")),
            "stages_s": {k: _num(stages.get(k)) for k in ("read", "decode", "operate") if k in stages},
            "transport": {"content_encoding": token(transport.get("content_encoding")), "wire_bytes": _num(transport.get("wire_bytes")),
                          "decoded_body_bytes": _num(transport.get("decoded_body_bytes")), "files": _num(transport.get("files")),
                          "file_bytes": _num(transport.get("file_bytes"))},
            "status": token(res.get("status"))}


@contextlib.contextmanager
def collecting() -> Iterator[list]:
    blocks: list = []
    tok = _SINK.set(blocks)
    try:
        yield blocks
    finally:
        _SINK.reset(tok)


def record(capability: str, *, execution_id: Any = None, status: str | None = None, diag: dict | None = None, resources: dict | None = None,
           hub: dict | None = None) -> dict | None:
    """Agrega un bloque al colector activo (si hay). ``hub`` = medidas del Hub (rtt_s, build_s, total_s, response_bytes, files, body_bytes)."""
    sink = _SINK.get()
    if sink is None:
        return None
    block = {"contract": CONTRACT, "capability": capability, "execution_id": execution_ref(execution_id), "status": token(status),
             "diagnostic": diag, "resources": resources, "hub": {k: _num(v) for k, v in (hub or {}).items() if _num(v) is not None}}
    sink.append(block)
    return block


# ─────────────────────────── bloque final del log operativo ───────────────────────────
def _mib(n: Any) -> str:
    return "—" if _num(n) is None else f"{n / 1048576:,.1f} MiB".replace(",", "§").replace(".", ",").replace("§", ".")


def _s(n: Any) -> str:
    return "—" if _num(n) is None else f"{n:,.2f} s".replace(",", "§").replace(".", ",").replace("§", ".")


def _int(n: Any) -> str:
    return "—" if _num(n) is None else f"{int(n):,}".replace(",", ".")


def block_lines(block: dict) -> list[str]:
    cap = CAPABILITY_LABELS.get(block.get("capability"), str(block.get("capability")))
    head = f"{cap} · exec {block.get('execution_id') or '—'} · {block.get('status') or '—'}"
    hub = block.get("hub") or {}
    if _num(hub.get("total_s")) is not None:
        head += f" · total Hub {_s(hub['total_s'])}"
    if _num(hub.get("rtt_s")) is not None:
        head += f" · RTT {_s(hub['rtt_s'])}"
    out = [head]
    res = block.get("resources")
    if res:
        st = res.get("stages_s") or {}
        rss = res.get("rss_bytes") or {}
        tr = res.get("transport") or {}
        out.append(f"  Motor metodológico: {_s(res.get('total_s'))} (lectura {_s(st.get('read'))} · decodificación {_s(st.get('decode'))} · "
                   f"operación {_s(st.get('operate'))}) · CPU {_s(res.get('cpu_s'))}")
        out.append(f"  RSS del motor: inicio {_mib(rss.get('start'))} · pico de la operación {_mib(rss.get('peak_observed'))}"
                   f"{'' if res.get('peak_exact') else ' (muestreado)'} · fin {_mib(rss.get('end'))} · máximo histórico del proceso "
                   f"{_mib(res.get('process_peak_rss_bytes'))}")
        out.append(f"  Entrada: {_int(tr.get('files'))} archivo(s) · {_mib(tr.get('wire_bytes'))} transportados ({tr.get('content_encoding') or '—'}) · "
                   f"{_mib(tr.get('decoded_body_bytes'))} decodificados" + (f" · respuesta {_mib(hub.get('response_bytes'))}"
                                                                           if _num(hub.get("response_bytes")) is not None else ""))
    elif _num(hub.get("response_bytes")) is not None or _num(hub.get("body_bytes")) is not None:
        out.append(f"  Sin métricas del motor · solicitud {_mib(hub.get('body_bytes'))} · respuesta {_mib(hub.get('response_bytes'))}")
    diag = block.get("diagnostic")
    if diag:
        bits = [CAUSE_LABELS.get(diag.get("cause_class"), "—"), f"código {diag.get('code')}"]
        if diag.get("stage"):
            bits.append(f"etapa {diag['stage']}")
        if diag.get("engine_code"):
            bits.append(f"motor {diag.get('engine_status')}:{diag['engine_code']}")
        out.append("  Diagnóstico: " + " · ".join(bits))
    return out


def drain(*, unit_status: str | None = None, rolled_back: bool = False) -> list[str]:
    """Bloque final de lo recolectado HASTA AHORA en el colector activo, y lo vacía (evita duplicar si el llamador emite en dos puntos)."""
    sink = _SINK.get()
    if not sink:
        return []
    lines = final_lines(list(sink), unit_status=unit_status, rolled_back=rolled_back)
    sink.clear()
    return lines


def emit(lines: list[str], *, trace: list | None = None, on_line=None) -> None:
    """Emite el bloque por el mecanismo de salida vigente del llamador (``on_line`` en vivo + traza del resultado). Nunca lanza."""
    for line in lines:
        try:
            if trace is not None:
                trace.append(line)
            if on_line is not None:
                on_line(line)
        except Exception:  # noqa: BLE001 — la observabilidad jamás altera la operación
            pass


def final_lines(blocks: list, *, unit_status: str | None = None, rolled_back: bool = False) -> list[str]:
    """Bloque compacto final (vacío si no hubo llamadas a VanHaus). ``rolled_back`` marca la clase ROLLBACK de la UNIDAD (no de la llamada)."""
    if not blocks:
        return []
    lines = ["── Estadísticas de ejecución ──"]
    for b in blocks:
        lines.extend(block_lines(b))
    if rolled_back:
        lines.append(f"  Unidad: {CAUSE_LABELS[ROLLBACK]}" + (f" · estado {token(unit_status)}" if token(unit_status) else ""))
    lines.append("  (RSS = memoria residente del motor; no es el consumo total del contenedor)")
    return lines
