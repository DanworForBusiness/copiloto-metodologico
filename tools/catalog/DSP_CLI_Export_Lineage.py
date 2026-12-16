#!/usr/bin/env python3
from __future__ import annotations

import argparse
import contextvars
import contextlib
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

try:
    sys.stdout.reconfigure(line_buffering=True, write_through=True)
except Exception:
    pass
try:
    sys.stderr.reconfigure(line_buffering=True, write_through=True)
except Exception:
    pass


# Routable console output. CLI writes exactly as print(); programmatic callers
# can capture/stream each line without redirecting global stdout.
_SINK: contextvars.ContextVar = contextvars.ContextVar("dsp_export_sink", default=None)


def _say(*args: Any, file: Any = None, **kwargs: Any) -> None:
    sink = _SINK.get()
    if sink is None:
        print(*args, file=file, **kwargs)
        return
    sink.append(" ".join(str(a) for a in args))


class _LineSink(list):
    def __init__(self, on_line: Any = None) -> None:
        super().__init__()
        self._on_line = on_line

    def append(self, line: str) -> None:
        super().append(line)
        if self._on_line is not None:
            self._on_line(line)


class capture_output:
    """Capture export console lines per context, optionally streaming each one."""

    def __init__(self, on_line: Any = None) -> None:
        self.lines = _LineSink(on_line)
        self._token = None

    def __enter__(self) -> "capture_output":
        self._token = _SINK.set(self.lines)
        return self

    def __exit__(self, *exc: Any) -> None:
        _SINK.reset(self._token)

EXTRACTOR_VERSION = "2.2"

# Task Chains: pasos sobre Remote Tables reconocidos por ESTRUCTURA (`nodes[].taskIdentifier`). Solo pares verificados en una definición real
# (Contreras DEV · TC_SSF_Snapshot: 23 pasos REMOTE_TABLES / REPLICATE). Declaran una estrategia de replicación; nunca su estado operativo.
TASK_CHAIN_SCAN_VERSION = "task-chain-scan/v1"
REMOTE_TABLE_STEP_ACTIVITIES = frozenset({("REMOTE_TABLES", "REPLICATE")})
TC_SCAN_DISABLED, TC_SCAN_NOT_RUN, TC_SCAN_NO_CANDIDATES, TC_SCAN_SCANNED = "DISABLED", "NOT_RUN", "NO_CANDIDATES", "SCANNED"


def task_chain_steps(data: Any) -> list[dict[str, Any]]:
    """Pasos TASK de una definición de Task Chain (`taskchains.<TC>.nodes[].taskIdentifier`), tal cual los declara el JSON."""
    out: list[dict[str, Any]] = []
    chains = data.get("taskchains") if isinstance(data, dict) else None
    for tc_name, body in (chains.items() if isinstance(chains, dict) else ()):
        for node in (body.get("nodes") if isinstance(body, dict) and isinstance(body.get("nodes"), list) else ()):
            if not isinstance(node, dict) or node.get("type") != "TASK":
                continue
            ti = node.get("taskIdentifier")
            if not isinstance(ti, dict) or not isinstance(ti.get("objectId"), str):
                continue
            out.append({"taskChain": str(tc_name), "nodeId": node.get("id"), "applicationId": str(ti.get("applicationId") or ""),
                        "activity": str(ti.get("activity") or ""), "objectId": ti["objectId"]})
    return out

# Regla CANÓNICA, a nivel de nombre, de "¿el target de un flow produce la hoja local?". Es un ESPEJO DELIBERADO de
# ``tools.catalog.modeling_assessment.readers.canonical_target_match`` (la regla del resolver de procedencia): el paquete
# ``modeling_assessment`` está aislado del legacy por invariantes de frontera (R-I2/R-I3), así que el extractor NO puede
# importarlo. La equivalencia NO se garantiza por import compartido sino por un test de contrato
# (``tests/test_dsp_cli_export_lineage_producer_matching.py::test_g_resolver_and_acquisition_matcher_agree``), que falla si
# ambas reglas divergen. Mantener este cuerpo idéntico al del resolver.
_DELTA_SHADOW_SUFFIX = "_Delta"


def _canonical_target_match(target: str, leaf: str, known_entities=None) -> str | None:
    """``"EXACT"`` si ``target == leaf``; ``"DELTA_SHADOW_SUFFIX"`` si ``target`` es la sombra de captura de cambios
    ``<leaf>_Delta`` y ``<leaf>_Delta`` NO es a su vez una entidad real del universo adquirido (guarda ``known_entities``);
    ``None`` en cualquier otro caso. Sin matching difuso ni sufijos generales."""
    if target == leaf:
        return "EXACT"
    if target.endswith(_DELTA_SHADOW_SUFFIX) and target[: -len(_DELTA_SHADOW_SUFFIX)] == leaf:
        if known_entities is not None and target in known_entities:
            return None
        return "DELTA_SHADOW_SUFFIX"
    return None


OBJECT_TYPES = [
    "analytic-models",
    "views",
    "local-tables",
    "remote-tables",
    "replication-flows",
    "data-flows",
    "transformation-flows",
    "task-chains",
    "data-access-controls",
]
ROOT_OBJECT_TYPES = ["analytic-models", "views", "local-tables", "remote-tables"]
PRODUCER_TYPES = ["replication-flows", "data-flows", "transformation-flows"]
# Procedencia operativa (manifiesto `dataflowProvenance`): fuentes de los Data Flows que PRODUCEN una tabla local del linaje.
# Los Transformation Flows NO se siguen: el Modeling Assessment no los interpreta como procedencia (`readers`: solo propiedades).
DF_PROVENANCE_VERSION = "dataflow-provenance/v1"
DF_PROVENANCE_MAX_DEPTH = 3          # Data Flows encadenados (DF -> fuente -> ... -> otro DF); más allá queda registrado DEPTH_LIMIT
DF_SOURCE_ACQUIRED = "ACQUIRED"                # la fuente es un objeto del Space (tipo único en el inventario) y se adquirió
DF_SOURCE_NOT_IN_SPACE = "NOT_IN_SPACE"        # no figura en el inventario del Space (otro Space, borrada o inaccesible): no se fabrica
DF_SOURCE_AMBIGUOUS = "AMBIGUOUS_TYPE"         # el nombre figura en más de una familia: no se elige
DF_SOURCE_OUT_OF_SCOPE = "OUT_OF_SCOPE"        # su familia no está en el alcance pedido (views/tables)
DF_SOURCE_DEPTH_LIMIT = "DEPTH_LIMIT"          # alcanzada la profundidad máxima: se registra y no se sigue
FEATURES = [
    "analytic-models",
    "views",
    "tables",
    "replication-flows",
    "data-flows",
    "transformation-flows",
    "task-chains",
]
ALL_FEATURES = frozenset(FEATURES)
ROOT_TYPE_TO_OBJECT_TYPE = {
    "analytic-model": "analytic-models",
    "view": "views",
    "local-table": "local-tables",
    "remote-table": "remote-tables",
}
SUPPORTED_ROOT_TYPES = frozenset(ROOT_TYPE_TO_OBJECT_TYPE)
SPACE_LIST_SENTINEL = "--list-spaces"
DIAGNOSTIC_PHASES = (
    "PRECHECK",
    "ROOT / INVENTORY",
    "LINEAGE",
    "PRODUCER DISCOVERY",
    "TASK CHAINS",
    "WRITE / EXPORT",
)
OBJECT_TYPE_TO_ROOT_TYPE = {v: k for k, v in ROOT_TYPE_TO_OBJECT_TYPE.items()}
FEATURE_TO_OBJECT_TYPES = {
    "analytic-models": ("analytic-models",),
    "views": ("views",),
    "tables": ("local-tables", "remote-tables"),
    "replication-flows": ("replication-flows",),
    "data-flows": ("data-flows",),
    "transformation-flows": ("transformation-flows",),
    "task-chains": ("task-chains",),
}
FEATURE_LABELS = {
    "analytic-models": "Modelo Analítico",
    "views": "Vistas",
    "tables": "Tablas",
    "replication-flows": "Replication Flows",
    "data-flows": "Data Flows",
    "transformation-flows": "Transformation Flows",
    "task-chains": "Task Chains",
}
ROOT_LABELS = {
    "analytic-model": "Analytic Model",
    "view": "View",
    "local-table": "Local Table",
    "remote-table": "Remote Table",
}


@dataclass(frozen=True)
class Node:
    object_type: str
    technical_name: str


@dataclass(frozen=True)
class Edge:
    source_type: str
    source_name: str
    relation: str
    target_type: str
    target_name: str


class DatasphereCliError(RuntimeError):
    pass


class DatasphereCliOutputError(DatasphereCliError):
    """El CLI terminó pero su RESULTADO no es interpretable (archivo ausente/vacío/inválido/truncado, salida no UTF-8, salida ilegible).

    NO es un error de autenticación ni de autorización: quien clasifica por causa (p. ej. ``authorization_preflight``) debe propagarlo
    con su código y no reetiquetarlo como PRECHECK_AUTH_*. ``code`` es estable y lo expone ``classify_cli_error`` (conectividad).
    """
    code = "CLI_OUTPUT_UNPARSEABLE"


class ExtractionIncompleteError(DatasphereCliError):
    """La extracción tuvo fallos de lectura o de listado (o violó un invariante de completitud): jamás se publica. ``failures``: ``[{kind, object_type, technical_name, code}]``."""

    def __init__(self, failures: list[dict]):
        super().__init__(f"EXTRACTION_INCOMPLETE - {len(failures)} fallo(s) de lectura/listado/consistencia.")
        self.failures = list(failures)


class RootTypeConstraintError(DatasphereCliError):
    pass


class ExtractionDiagnostics:
    """Opt-in, in-memory forensic counters. Never persists credentials/tokens."""

    def __init__(self, enabled: bool = False) -> None:
        self.enabled = bool(enabled)
        self.current_phase = "PRECHECK"
        self.total_cli_process_launches = 0
        self.total_network_bearing_commands = 0
        self.family: dict[str, dict[str, float | int]] = {}
        self.phase_stats: dict[str, dict[str, float | int]] = {}
        self._logical_seen: set[tuple[str, str]] = set()
        self._physical_seen: set[tuple[str, str]] = set()

    def _bucket(self, mapping: dict[str, dict[str, float | int]], key: str) -> dict[str, float | int]:
        return mapping.setdefault(key, {})

    @staticmethod
    def _inc(bucket: dict[str, float | int], key: str, amount: float | int = 1) -> None:
        bucket[key] = bucket.get(key, 0) + amount

    @contextlib.contextmanager
    def phase(self, name: str):
        if not self.enabled:
            yield
            return
        previous = self.current_phase
        self.current_phase = name
        started = time.perf_counter()
        try:
            yield
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            self._inc(self._bucket(self.phase_stats, name), "elapsed_ms", elapsed_ms)
            self.current_phase = previous

    def record_inventory_request(self, family: str, *, cache_hit: bool = False) -> None:
        if not self.enabled:
            return
        bucket = self._bucket(self.family, family)
        self._inc(bucket, "inventory_requests")
        if cache_hit:
            self._inc(bucket, "inventory_cache_hits")

    def record_logical_read(self, family: str, technical_name: str, *, cache_hit: bool, reused: bool) -> None:
        if not self.enabled:
            return
        bucket = self._bucket(self.family, family)
        self._inc(bucket, "logical_reads")
        key = (family, technical_name)
        if key in self._logical_seen:
            self._inc(bucket, "duplicate_logical_reads")
        else:
            self._logical_seen.add(key)
        if cache_hit:
            self._inc(bucket, "cache_hits")
        if reused:
            self._inc(bucket, "reused_parsed_objects")

    def record_cli_call(
        self,
        *,
        family: str | None,
        operation: str,
        technical_name: str | None,
        elapsed_ms: float,
        parse_ms: float = 0.0,
        network_bearing: bool = True,
    ) -> None:
        if not self.enabled:
            return
        self.total_cli_process_launches += 1
        if network_bearing:
            self.total_network_bearing_commands += 1
        phase = self._bucket(self.phase_stats, self.current_phase)
        self._inc(phase, "cli_process_launches")
        if network_bearing:
            self._inc(phase, "network_bearing_commands")
        self._inc(phase, "cli_elapsed_ms", elapsed_ms)
        self._inc(phase, "local_parse_ms", parse_ms)
        if family:
            bucket = self._bucket(self.family, family)
            self._inc(bucket, "cli_process_launches")
            self._inc(bucket, "cli_elapsed_ms", elapsed_ms)
            self._inc(bucket, "local_parse_ms", parse_ms)
            if operation == "list":
                self._inc(bucket, "inventory_cli_calls")
            elif operation == "read":
                self._inc(bucket, "physical_reads")
                key = (family, technical_name or "")
                if key in self._physical_seen:
                    self._inc(bucket, "duplicate_physical_reads")
                else:
                    self._physical_seen.add(key)

    def record_local_work(self, elapsed_ms: float) -> None:
        if not self.enabled:
            return
        self._inc(self._bucket(self.phase_stats, self.current_phase), "local_work_ms", elapsed_ms)

    def snapshot(self) -> dict[str, Any]:
        def clean(mapping: dict[str, dict[str, float | int]]) -> dict[str, dict[str, float | int]]:
            out: dict[str, dict[str, float | int]] = {}
            for key, values in mapping.items():
                out[key] = {
                    k: round(v, 3) if isinstance(v, float) else v
                    for k, v in values.items()
                }
            return out

        return {
            "enabled": self.enabled,
            "total_cli_process_launches": self.total_cli_process_launches,
            "total_network_bearing_commands": self.total_network_bearing_commands,
            "by_family": clean(self.family),
            "by_phase": clean(self.phase_stats),
        }


@dataclass(frozen=True)
class DatasphereCliLauncher:
    command: tuple[str, ...]
    mode: str
    fallback_command: tuple[str, ...] | None = None


def resolve_datasphere_cli_launcher(project_root: Path) -> DatasphereCliLauncher:
    """Resolve the local Datasphere CLI once, preferring direct Node execution."""
    project_root = Path(project_root).resolve()
    node = shutil.which("node")
    local_entrypoint = (
        project_root / "node_modules" / "@sap" / "datasphere-cli" / "terminal.js"
    )
    npx_fallback = (
        ("npx", "--no-install", "datasphere")
        if shutil.which("npx") is not None
        else None
    )

    if node and local_entrypoint.is_file():
        return DatasphereCliLauncher(
            command=(node, str(local_entrypoint)),
            mode="direct",
            fallback_command=npx_fallback,
        )

    if npx_fallback is not None:
        return DatasphereCliLauncher(
            command=npx_fallback,
            mode="npx",
            fallback_command=None,
        )

    raise DatasphereCliError(
        "DATASPHERE_CLI_UNAVAILABLE - No se encontró el CLI local de Datasphere "
        "ni npx disponible como fallback."
    )


# Avisos informativos que @sap/cli-core escribe en STDOUT (``output()`` == ``console.log``) junto al resultado. Con ``--output <archivo>`` el
# resultado viaja por otro canal y estos avisos son solo diagnóstico. Catálogo CERRADO, extraído del código de cli-core 2026.19.0; solo
# ``CLI_OUTDATED`` está además acreditado en producción (Hub/DO, tenant Biogénesis QA, CLI 2026.20.0). Se registran por CÓDIGO: el texto no se propaga.
CLI_KNOWN_NOTICES: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    ("CLI_OUTDATED", re.compile(r"^Your local CLI installation is outdated\. Run 'npm install .+@latest \[-g\]' to update$")),
    ("CACHE_OUTDATED", re.compile(r"^Your local CLI cache is outdated\. Run '.+ config cache init' to update$")),
    ("DISCOVERY_INVALID", re.compile(r"^Warning: The discovery document contains invalid data\. Some commands may not work correctly\.$")),
    ("NODE_VERSION", re.compile(r"^WARNING: the current node version \S+ does not satisfy the required node version .+")),
    ("DEPRECATED_PROPERTIES", re.compile(r"^WARNING: the following properties are deprecated:")),
    ("DEPRECATED_COMMAND", re.compile(r"^WARNING: The command '.+' is deprecated")),
    ("PACKAGE_DEPRECATED", re.compile(r"^WARNING: This package has been deprecated")),
    ("UNKNOWN_TOKEN", re.compile(r"^WARNING: You are using an access token which is not known to the tenant")),
)
_CLI_OUTPUT_FLAG = "--output"
_HTTP_STATUS_RE = re.compile(r"\b(?:Request failed with|status code)\s+(\d{3})\b")      # formatos EXACTOS de HTTP de error: «Request failed with 403 Forbidden» (cli-core, solo con --verbose) y «…status code 403» (axios). Sin --verbose el CLI emite solo «Failed to <comando>» y NO expone el estado


def classify_cli_stdout(stdout: str | None) -> tuple[dict[str, int], int]:
    """Clasifica el stdout del CLI (canal de diagnóstico): ``({código_de_aviso_conocido: ocurrencias}, líneas_desconocidas)``.

    Solo devuelve CÓDIGOS y conteos: jamás el texto de una línea. El aviso de propiedades deprecadas es multilínea (continuación con tabulador).
    """
    known: dict[str, int] = {}
    unknown = 0
    in_deprecated_block = False
    for raw_line in (stdout or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        code = next((c for c, rx in CLI_KNOWN_NOTICES if rx.match(line)), None)
        if code is not None:
            known[code] = known.get(code, 0) + 1
            in_deprecated_block = code == "DEPRECATED_PROPERTIES"
        elif in_deprecated_block and raw_line[:1] == "\t":
            continue
        else:
            in_deprecated_block = False
            unknown += 1
    return known, unknown


# Flags del CLI cuyo VALOR es sensible: nunca deben aparecer en mensajes de error/excepciones.
_SENSITIVE_CLI_FLAGS = frozenset({"--client-secret", "--access-token", "--refresh-token", "--code", "--passcode"})

# Variables del entorno del operador que el perfil AISLADO hereda (allowlist). Todo lo demás se descarta:
# el CLI lee opciones desde env (HOST, CLIENT_SECRET, ACCESS_TOKEN, SECRETS_FILE, OPTIONS_FILE…), y
# CLI_LEGACY_CACHE_LOCATION / NODE_CONFIG* / NODE_OPTIONS alteran caché, destino o código cargado.
_ISOLATED_ENV_KEEP = frozenset({
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "SYSTEMDRIVE", "OS",
    "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES", "PROGRAMDATA",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS", "LANG", "LC_ALL",
})


def redact_cli_argv(cmd: Iterable[str]) -> list[str]:
    """Copia del argv con los valores de flags sensibles reemplazados (para mensajes/excepciones)."""
    out: list[str] = []
    hide_next = False
    for part in cmd:
        part = str(part)
        if hide_next:
            out.append("[REDACTED]")
            hide_next = False
            continue
        flag, sep, _ = part.partition("=")
        if flag in _SENSITIVE_CLI_FLAGS:
            if sep:
                out.append(f"{flag}=[REDACTED]")
            else:
                out.append(part)
                hide_next = True
            continue
        out.append(part)
    return out


def isolated_cli_env(profile_dir: Path, base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Entorno MÍNIMO para un perfil del CLI aislado en `profile_dir`.

    En Windows Node resuelve `os.homedir()` desde USERPROFILE (HOME se ignora; sin USERPROFILE vuelve al perfil
    real vía API del SO), y @sap/cli-core guarda secrets.json/settings.json bajo `homedir()/.@sap/<cli>/.cache`.
    Por eso se redirigen USERPROFILE + HOME (+ APPDATA/LOCALAPPDATA/TEMP/TMP/XDG_*) al perfil efímero y se
    descarta el resto del entorno salvo una allowlist técnica (proxy/CA/sistema)."""
    base = os.environ if base_env is None else base_env
    env = {k: v for k, v in base.items() if k.upper() in _ISOLATED_ENV_KEEP}
    roaming = profile_dir / "AppData" / "Roaming"
    local = profile_dir / "AppData" / "Local"
    temp = profile_dir / "Temp"
    node_config = profile_dir / "node-config"          # vacío: ningún `config/` del cwd redefine tenant.host
    for d in (roaming, local, temp, node_config):
        d.mkdir(parents=True, exist_ok=True)
    env.update({
        "USERPROFILE": str(profile_dir), "HOME": str(profile_dir),
        "APPDATA": str(roaming), "LOCALAPPDATA": str(local),
        "TEMP": str(temp), "TMP": str(temp),
        "XDG_CONFIG_HOME": str(profile_dir / ".config"), "XDG_CACHE_HOME": str(profile_dir / ".cache"),
        "NODE_CONFIG_DIR": str(node_config),
    })
    return env


class DatasphereCli:
    def __init__(
        self, host: str, client_id: str, client_secret: str, token_url: str, work_dir: Path,
        diagnostics: ExtractionDiagnostics | None = None,
        launcher: DatasphereCliLauncher | None = None,
        *, isolated_profile: bool = False,
    ) -> None:
        self.host = host.rstrip("/") + "/"
        self.client_id = client_id
        self.client_secret = client_secret
        self.token_url = token_url
        self.work_dir = work_dir
        self.diagnostics = diagnostics or ExtractionDiagnostics(False)
        self.project_root = Path(__file__).resolve().parents[2]
        self.home_dir = self.work_dir / "home"
        self.home_dir.mkdir(parents=True, exist_ok=True)
        # `isolated_profile` es OPT-IN (default False = comportamiento histórico: entorno completo + HOME, que en
        # Windows NO aísla el perfil del CLI). Solo el adaptador de conectividad lo activa.
        if isolated_profile:
            self.env = isolated_cli_env(self.home_dir)
        else:
            self.env = os.environ.copy()
            self.env["HOME"] = str(self.home_dir)
        self.launcher = launcher or resolve_datasphere_cli_launcher(self.project_root)
        self.cli_notices: dict[str, int] = {}                # avisos informativos conocidos del stdout del CLI: código → ocurrencias (sin texto)
        self.cli_unknown_stdout_lines = 0                    # líneas de stdout no reconocidas (conteo; el texto se omite)
        self._cli_notices_said: set[str] = set()

    def _invoke_cli(self, args: list[str], *, timeout: float | None = None) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        # `timeout` es OPT-IN (default None = comportamiento histórico idéntico: subprocess.run(timeout=None)).
        # Solo el adaptador de conectividad lo pasa; los consumidores existentes (publicación de modelos) no se
        # ven afectados. Al vencer, subprocess.run lanza TimeoutExpired (no es OSError) y propaga sin disparar
        # el fallback npx — quien llama con timeout la clasifica como error estructurado.
        cmd = [*self.launcher.command, *args]
        timed_out = False
        try:
            proc = subprocess.run(
                cmd,
                cwd=self.project_root,
                env=self.env,
                capture_output=True,
                text=True,
                encoding="utf-8",            # el CLI (Node) emite UTF-8: sin esto Windows decodifica con cp1252 (falla con Á/Í y corrompe é/ñ)
                errors="strict",             # nunca reemplazo silencioso: un byte inválido es un error visible, no un dato alterado
                timeout=timeout,
            )
            return proc, cmd
        except subprocess.TimeoutExpired:
            timed_out = True
        except UnicodeDecodeError as exc:
            # POSIX decodifica la salida en el hilo principal y la excepción llega acá (en Windows falla el hilo lector y `_run` ve
            # stdout=None). Evidencia directa: la salida NO es UTF-8 válido. Se clasifica sin arrastrar los bytes ni el argv crudo.
            raise DatasphereCliOutputError(
                f"CLI_OUTPUT_DECODE_FAILED - La salida del comando no es UTF-8 válido (byte {exc.start}): {' '.join(redact_cli_argv(cmd))}"
            ) from None
        except OSError as exc:
            fallback = self.launcher.fallback_command
            if self.launcher.mode != "direct" or fallback is None:
                raise DatasphereCliError(
                    f"DATASPHERE_CLI_UNAVAILABLE - No se pudo iniciar el launcher de Datasphere: {exc}"
                ) from exc

            fallback_cmd = [*fallback, *args]
            try:
                proc = subprocess.run(
                    fallback_cmd,
                    cwd=self.project_root,
                    env=self.env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",        # misma decodificación que la ruta principal
                    errors="strict",
                    timeout=timeout,
                )
                return proc, fallback_cmd
            except subprocess.TimeoutExpired:
                timed_out = True
            except UnicodeDecodeError as dec_exc:
                raise DatasphereCliOutputError(
                    f"CLI_OUTPUT_DECODE_FAILED - La salida del comando no es UTF-8 válido (byte {dec_exc.start}): "
                    f"{' '.join(redact_cli_argv(fallback_cmd))}"
                ) from None
            except OSError as fallback_exc:
                raise DatasphereCliError(
                    "DATASPHERE_CLI_UNAVAILABLE - No se pudo iniciar el CLI local "
                    f"ni el fallback npx: {fallback_exc}"
                ) from fallback_exc
        # TimeoutExpired original lleva el argv completo (incluido --client-secret <valor>) y la salida parcial:
        # se relanza FUERA del except (sin __context__) con argv redactado y sin stdout/stderr.
        assert timed_out
        raise subprocess.TimeoutExpired(redact_cli_argv(cmd), timeout)

    def _note_cli_stdout(self, stdout: str | None) -> None:
        """Registra el stdout del CLI como DIAGNÓSTICO (no es canal de datos con ``--output``): avisos conocidos por código y texto
        desconocido como advertencia no fatal. Nunca propaga el texto de una línea (solo códigos y conteos); una vez por instancia y código."""
        known, unknown = classify_cli_stdout(stdout)
        for code in known:
            self.cli_notices[code] = self.cli_notices.get(code, 0) + known[code]
            if code not in self._cli_notices_said:
                self._cli_notices_said.add(code)
                _say(f"Aviso del CLI de Datasphere (informativo): {code}")
        if unknown:
            self.cli_unknown_stdout_lines += unknown
            if "UNRECOGNIZED" not in self._cli_notices_said:
                self._cli_notices_said.add("UNRECOGNIZED")
                _say("Aviso del CLI de Datasphere: salida informativa no reconocida (texto omitido; el resultado se leyó del archivo del CLI)")

    def _run(self, args: list[str], *, expect_json: bool = False, timeout: float | None = None) -> Any:
        family: str | None = None
        operation = args[0] if args else "unknown"
        technical_name: str | None = None
        if len(args) >= 3 and args[0] == "objects":
            family = args[1]
            operation = args[2]
            if operation == "read" and "--technical-name" in args:
                idx = args.index("--technical-name")
                if idx + 1 < len(args):
                    technical_name = args[idx + 1]

        # Canal de DATOS separado del de DIAGNÓSTICO: con expect_json el resultado se lee del archivo ``--output`` (opción nativa del CLI) y el
        # stdout, que el CLI usa también para avisos informativos (p. ej. "Your local CLI installation is outdated"), deja de ser un dato.
        # Un directorio EXCLUSIVO por invocación (``mkdtemp``, 0700) garantiza que el archivo no preexiste ni se reutiliza; se borra en ``finally``
        # (éxito, error, timeout y cancelación). expect_json=False conserva la invocación histórica sin ``--output``.
        out_dir: Path | None = None
        out_path: Path | None = None
        run_args = args
        if expect_json:
            output_root = self.work_dir / "cli-output"
            output_root.mkdir(parents=True, exist_ok=True)
            out_dir = Path(tempfile.mkdtemp(prefix="out-", dir=output_root))
            out_path = out_dir / "result.json"
            run_args = [*args, _CLI_OUTPUT_FLAG, str(out_path)]
        try:
            return self._run_invocation(
                args, run_args, out_path, expect_json=expect_json, timeout=timeout,
                family=family, operation=operation, technical_name=technical_name,
            )
        finally:
            if out_dir is not None:
                shutil.rmtree(out_dir, ignore_errors=True)

    def _run_invocation(
        self, args: list[str], run_args: list[str], out_path: Path | None, *, expect_json: bool, timeout: float | None,
        family: str | None, operation: str, technical_name: str | None,
    ) -> Any:
        started = time.perf_counter()
        proc, cmd = self._invoke_cli(run_args, timeout=timeout)   # timeout opt-in; TimeoutExpired propaga al llamador
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        shown_cmd = cmd[:-2] if out_path is not None else cmd      # el mensaje/argv visible no arrastra la ruta temporal de ``--output``
        parse_ms = 0.0
        parsed: Any = None
        if proc.returncode == 0 and expect_json:
            assert out_path is not None
            self._note_cli_stdout(proc.stdout)                     # diagnóstico: avisos conocidos por código; el resto, advertencia no fatal
            parse_started = time.perf_counter()
            try:
                raw_bytes = out_path.read_bytes()
            except OSError:
                raw_bytes = None
            if raw_bytes is None or not raw_bytes.strip():
                self.diagnostics.record_cli_call(
                    family=family, operation=operation, technical_name=technical_name,
                    elapsed_ms=elapsed_ms, network_bearing=True,
                )
                raise DatasphereCliOutputError(f"CLI_OUTPUT_UNPARSEABLE - Command returned empty output: {' '.join(redact_cli_argv(shown_cmd))}")
            try:
                parsed = json.loads(raw_bytes.decode("utf-8"))
            except UnicodeDecodeError as exc:
                self.diagnostics.record_cli_call(
                    family=family, operation=operation, technical_name=technical_name,
                    elapsed_ms=elapsed_ms, network_bearing=True,
                )
                raise DatasphereCliOutputError(
                    f"CLI_OUTPUT_DECODE_FAILED - El resultado del comando no es UTF-8 válido (byte {exc.start}): {' '.join(redact_cli_argv(shown_cmd))}"
                ) from None
            except json.JSONDecodeError as exc:
                parse_ms = (time.perf_counter() - parse_started) * 1000.0
                self.diagnostics.record_cli_call(
                    family=family, operation=operation, technical_name=technical_name,
                    elapsed_ms=elapsed_ms, parse_ms=parse_ms, network_bearing=True,
                )
                raise DatasphereCliOutputError(
                    f"CLI_OUTPUT_UNPARSEABLE - Expected JSON but could not parse CLI output for: {' '.join(redact_cli_argv(shown_cmd))}"
                ) from exc
            parse_ms = (time.perf_counter() - parse_started) * 1000.0

        self.diagnostics.record_cli_call(
            family=family, operation=operation, technical_name=technical_name,
            elapsed_ms=elapsed_ms, parse_ms=parse_ms, network_bearing=True,
        )
        if proc.returncode != 0:                                   # exit != 0 se rechaza SIEMPRE, aunque exista un archivo de resultado válido
            stderr = (proc.stderr or "").strip()
            stdout = (proc.stdout or "").strip()
            err = DatasphereCliError(stderr or stdout or f"datasphere CLI failed with exit code {proc.returncode}")
            err.cli_stdout = stdout                                # el mensaje conserva `stderr or stdout`; la clasificación por HTTP mira ambos canales
            raise err
        if expect_json:
            return parsed
        return proc.stdout

    def oauth_preflight(self, *, timeout: float = 30) -> None:
        # `timeout` opt-in (default 30 = histórico); el adaptador de conectividad lo acota al presupuesto restante.
        _say("Preflight OAuth: validando client_credentials...")
        raw = f"{self.client_id}:{self.client_secret}".encode("utf-8")
        basic = base64.b64encode(raw).decode("ascii")
        request = urllib.request.Request(
            self.token_url,
            data=b"grant_type=client_credentials",
            method="POST",
            headers={
                "Authorization": f"Basic {basic}",
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status = int(getattr(response, "status", 0) or response.getcode() or 0)
                payload = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            payload = exc.read().decode("utf-8", errors="replace")
        except urllib.error.URLError as exc:
            raise DatasphereCliError(
                "PRECHECK_OAUTH_NETWORK_ERROR - No se pudo contactar el endpoint OAuth. "
                f"Revisá Token URL, DNS/conectividad y disponibilidad del tenant. Detalle: {exc.reason}"
            ) from exc
        except Exception as exc:
            raise DatasphereCliError(f"PRECHECK_OAUTH_ERROR - Error inesperado validando OAuth: {exc}") from exc

        if status == 200:
            try:
                token_data = json.loads(payload)
            except Exception:
                token_data = {}
            if not isinstance(token_data, dict) or not token_data.get("access_token"):
                raise DatasphereCliError(
                    "PRECHECK_OAUTH_INVALID_RESPONSE - OAuth devolvió HTTP 200 pero no incluyó access_token."
                )
            _say("Preflight OAuth: OK (HTTP 200)")
            return
        if status == 401:
            raise DatasphereCliError(
                "PRECHECK_OAUTH_401 - OAuth rechazó las credenciales (HTTP 401). "
                "Revisá Client ID, Client Secret, Token URL y que el OAuth/Technical User siga vigente."
            )
        raise DatasphereCliError(
            f"PRECHECK_OAUTH_HTTP_{status} - OAuth devolvió HTTP {status}. "
            "Revisá la configuración del OAuth Technical User y el endpoint de token."
        )

    def authorization_preflight(self, space: str) -> None:
        _say(f"Preflight autorización: validando acceso al Space {space}...")
        try:
            self._run(
                ["objects", "analytic-models", "list", "--space", space, "--top", "1"],
                expect_json=True,
            )
        except DatasphereCliOutputError:
            raise                                   # la salida del CLI no se pudo interpretar: NO es un fallo de autenticación/autorización
        except DatasphereCliError as exc:
            msg = str(exc)
            status = _HTTP_STATUS_RE.search(msg) or _HTTP_STATUS_RE.search(getattr(exc, "cli_stdout", "") or "")   # HTTP de error EXACTO ("Request failed with 403"), no cualquier "401"/"403" del texto
            if status and status.group(1) == "403":
                raise DatasphereCliError(
                    "PRECHECK_AUTH_403 - OAuth válido, pero el Technical User no tiene "
                    f"permisos suficientes sobre el Space '{space}'. Revisá los scoped roles "
                    "y autorizaciones asignadas al Technical User."
                ) from exc
            if status and status.group(1) == "401":
                raise DatasphereCliError(
                    "PRECHECK_AUTH_401 - El token fue emitido, pero Datasphere rechazó la sesión "
                    "al consultar objetos. Revisá la configuración del OAuth Technical User."
                ) from exc
            raise DatasphereCliError(
                f"PRECHECK_AUTH_ERROR - No se pudo validar acceso al Space '{space}'. Detalle: {msg}"
            ) from exc
        _say(f"Preflight autorización: OK - acceso al Space {space}")

    def login(self, *, timeout: float | None = None, use_secrets_file: bool = False) -> None:
        # `use_secrets_file` es OPT-IN (default False = histórico: secreto por argv). Con True el secreto viaja en
        # un archivo efímero (`--secrets-file`, soportado por @sap/cli-core) dentro del perfil del CLI y se borra al
        # terminar: no queda en la línea de comandos del proceso ni en excepciones que incluyan el argv.
        if use_secrets_file:
            self._login_with_secrets_file(timeout=timeout)
            return
        # Sin timeout pedido, la llamada conserva la forma HISTÓRICA exacta (`_run(args)`): los consumidores existentes
        # (y sus dobles de prueba) no reciben un kwarg nuevo.
        run_kwargs = {} if timeout is None else {"timeout": timeout}
        self._run(
            [
                "login",
                "--client-id", self.client_id,
                "--client-secret", self.client_secret,
                "--token-url", self.token_url,
                "--host", self.host,
                "--authorization-flow", "client_credentials",
                "--force",
            ],
            **run_kwargs,
        )

    def _login_with_secrets_file(self, *, timeout: float | None) -> None:
        # authorization_url no se usa en client_credentials, pero @sap/cli-core la exige como URL válida para
        # clientes custom (sb-…); se deriva del token endpoint XSUAA estándar.
        token_url = self.token_url
        authorization_url = (
            token_url[: -len("/oauth/token")] + "/oauth/authorize" if token_url.endswith("/oauth/token") else token_url
        )
        payload = json.dumps({
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "token_url": token_url,
            "authorization_url": authorization_url,
            "authorization_flow": "client_credentials",
        })
        secrets_path = self.home_dir / f"login-secrets-{os.getpid()}-{time.monotonic_ns()}.json"
        fd = os.open(secrets_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            self._run(
                ["login", "--secrets-file", str(secrets_path), "--host", self.host, "--force"],
                timeout=timeout,
            )
        finally:
            with contextlib.suppress(FileNotFoundError):
                secrets_path.unlink()

    def list_spaces(self) -> list[str]:
        data = self._run(
            ["spaces", "list"],
            expect_json=True,
        )
        if not isinstance(data, list):
            raise DatasphereCliError(
                "Unexpected non-list JSON for spaces list"
            )
        return [
            space.strip()
            for space in data
            if isinstance(space, str) and space.strip()
        ]

    def list_objects(self, space: str, object_type: str) -> list[dict[str, Any]]:
        page_size = 200
        skip = 0
        rows: list[dict[str, Any]] = []
        self.last_list_incomplete = False
        while True:
            data = self._run(
                [
                    "objects", object_type, "list",
                    "--space", space,
                    "--top", str(page_size),
                    "--skip", str(skip),
                ],
                expect_json=True,
            )
            if not isinstance(data, list):
                self.last_list_incomplete = True            # respuesta inesperada: el listado puede estar truncado (lo registra el exportador)
                break
            rows.extend(row for row in data if isinstance(row, dict))
            if len(data) < page_size:
                break
            skip += page_size
        return rows

    def read_object(self, space: str, object_type: str, technical_name: str) -> dict[str, Any]:
        data = self._run(
            ["objects", object_type, "read", "--space", space, "--technical-name", technical_name],
            expect_json=True,
        )
        if not isinstance(data, dict):
            raise DatasphereCliError(f"Unexpected non-object JSON for {object_type}/{technical_name}")
        return data


def _parse_features(raw: str | Iterable[str] | None) -> set[str]:
    if raw is None:
        return set(ALL_FEATURES)
    if isinstance(raw, str):
        values = [part.strip() for part in raw.split(",") if part.strip()]
    else:
        values = [str(part).strip() for part in raw if str(part).strip()]
    unknown = sorted(set(values) - ALL_FEATURES)
    if unknown:
        raise DatasphereCliError(f"INVALID_FEATURE_SCOPE - Features no reconocidas: {', '.join(unknown)}")
    return set(values)


def _parse_allowed_root_types(raw: str | Iterable[str] | None) -> frozenset[str] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        values = [part.strip() for part in raw.split(",") if part.strip()]
    else:
        values = [str(part).strip() for part in raw if str(part).strip()]
    normalized = frozenset(values)
    unknown = sorted(normalized - SUPPORTED_ROOT_TYPES)
    if unknown:
        raise DatasphereCliError(
            "INVALID_ROOT_TYPE_CONSTRAINT - Tipos de raíz no reconocidos: " + ", ".join(unknown)
        )
    if not normalized:
        raise DatasphereCliError(
            "INVALID_ROOT_TYPE_CONSTRAINT - allowed_root_types no puede estar vacío; use None para no restringir."
        )
    return normalized


def _resolve_effective_features(requested: set[str], root_type: str) -> set[str]:
    effective = set(requested)
    flow_features = set(PRODUCER_TYPES)
    if "task-chains" in effective and not (effective & flow_features):
        raise DatasphereCliError(
            "INVALID_FEATURE_SCOPE - Task Chains requiere al menos una familia de flows habilitada "
            "(replication-flows, data-flows o transformation-flows)."
        )
    if effective & flow_features:
        effective.add("tables")
    # To reach tables from an AM/View root we must traverse Views even if the user
    # only requested Tables or a producer family.
    if "tables" in effective and root_type in {"analytic-model", "view"}:
        effective.add("views")
    return effective


def _feature_for_object_type(object_type: str) -> str | None:
    if object_type == "analytic-models":
        return "analytic-models"
    if object_type == "views":
        return "views"
    if object_type in {"local-tables", "remote-tables"}:
        return "tables"
    if object_type in PRODUCER_TYPES or object_type == "task-chains":
        return object_type
    return None


class LineageExporter:
    """Reusable Datasphere upstream lineage acquisition engine.

    Backward compatible constructor:
        LineageExporter(cli, space, analytic_model, output_dir)

    New canonical form:
        LineageExporter(cli, space, output_dir=..., root_object=..., requested_features=...)
    """

    def __init__(
        self,
        cli: DatasphereCli,
        space: str,
        analytic_model: str | None = None,
        output_dir: Path | None = None,
        *,
        root_object: str | None = None,
        requested_features: str | Iterable[str] | None = None,
        root_type: str | None = None,
        mode: str = "assessment",
        allowed_root_types: str | Iterable[str] | None = None,
        diagnostics: ExtractionDiagnostics | None = None,
    ) -> None:
        if analytic_model and root_object:
            raise DatasphereCliError("ROOT_ARGUMENT_CONFLICT - Use analytic_model o root_object, no ambos.")
        normalized_root = (root_object or analytic_model or "").strip()
        if not normalized_root:
            raise DatasphereCliError("ROOT_OBJECT_REQUIRED - Debe informarse root_object/analytic_model.")
        if output_dir is None:
            raise DatasphereCliError("OUTPUT_DIR_REQUIRED - Debe informarse output_dir.")
        if root_type is not None and root_type not in ROOT_TYPE_TO_OBJECT_TYPE:
            raise DatasphereCliError(f"INVALID_ROOT_TYPE - Tipo de raíz no soportado: {root_type}")
        if mode not in {"assessment", "publish"}:
            raise DatasphereCliError(f"INVALID_MODE - Modo no soportado: {mode}")

        self.cli = cli
        self.space = space
        self.root_object = normalized_root
        self.analytic_model = normalized_root if analytic_model else None  # compatibility attribute
        self.output_dir = Path(output_dir)
        self.root_type_override = root_type
        self.root_type: str | None = root_type
        self.mode = mode
        self.requested_features = _parse_features(requested_features)
        self.allowed_root_types = _parse_allowed_root_types(allowed_root_types)
        self.effective_features: set[str] = set()
        self.diagnostics = diagnostics or getattr(cli, "diagnostics", ExtractionDiagnostics(False))

        self.inventory: dict[str, set[str]] = {}
        self.inventory_rows: dict[str, list[dict[str, Any]]] = {}
        self.nodes: dict[tuple[str, str], Node] = {}
        self.edges: set[Edge] = set()
        self.external_sources: set[str] = set()
        self.read_cache: dict[tuple[str, str], dict[str, Any] | None] = {}
        self.failures: list[dict[str, Any]] = []     # fallos de lectura/listado (códigos estables, sin texto crudo del CLI)
        # Cobertura REAL del escaneo de Task Chains (manifiesto `taskChainScan`): distingue «se miró y no hay» de «no se miró».
        self.task_chain_scan: dict[str, Any] = {"version": TASK_CHAIN_SCAN_VERSION, "state": TC_SCAN_DISABLED}
        # Procedencia operativa de Data Flows productores (manifiesto `dataflowProvenance`): qué se siguió y qué NO, con causa.
        self.dataflow_provenance: dict[str, Any] = {"version": DF_PROVENANCE_VERSION, "flows": [], "sources": []}

    def ensure_inventory(self, object_type: str) -> set[str]:
        if object_type in self.inventory:
            self.diagnostics.record_inventory_request(object_type, cache_hit=True)
            return self.inventory[object_type]
        self.diagnostics.record_inventory_request(object_type, cache_hit=False)
        try:
            rows = self.cli.list_objects(self.space, object_type)
            if getattr(self.cli, "last_list_incomplete", False):
                self.failures.append({"kind": "inventory", "object_type": object_type, "technical_name": None, "code": "INVENTORY_INCOMPLETE"})
        except DatasphereCliError as exc:
            _say(f"WARN inventory {object_type}: {exc}", file=sys.stderr)
            self.failures.append({"kind": "inventory", "object_type": object_type, "technical_name": None, "code": "INVENTORY_FAILED"})
            rows = []
        self.inventory_rows[object_type] = rows
        names = {
            row.get("technicalName")
            for row in rows
            if isinstance(row, dict) and isinstance(row.get("technicalName"), str)
        }
        self.inventory[object_type] = {str(n) for n in names if n}
        _say(f"Inventory {object_type}: {len(self.inventory[object_type])}")
        return self.inventory[object_type]

    def build_inventory(self) -> None:
        """Compatibility method: acquire only inventory needed by effective scope.

        Root detection always needs the four eligible root families. Expensive flow/
        orchestrator inventories are acquired only when enabled.
        """
        for object_type in ROOT_OBJECT_TYPES:
            self.ensure_inventory(object_type)
        for feature in sorted(self.effective_features):
            for object_type in FEATURE_TO_OBJECT_TYPES.get(feature, ()): 
                self.ensure_inventory(object_type)

    def detect_root_type(self) -> str:
        # Root detection intentionally queries only eligible root families.
        matches: list[str] = []
        for object_type in ROOT_OBJECT_TYPES:
            if self.root_object in self.ensure_inventory(object_type):
                matches.append(object_type)

        if self.root_type_override:
            expected = ROOT_TYPE_TO_OBJECT_TYPE[self.root_type_override]
            if expected not in matches:
                raise DatasphereCliError(
                    f"ROOT_OBJECT_NOT_FOUND - '{self.root_object}' no existe como {self.root_type_override} "
                    f"en el Space '{self.space}'."
                )
            self.root_type = self.root_type_override
            return self.root_type

        if not matches:
            raise DatasphereCliError(
                f"ROOT_OBJECT_NOT_FOUND - No se encontró '{self.root_object}' en el Space '{self.space}' "
                "como Analytic Model, View, Local Table o Remote Table."
            )
        if len(matches) > 1:
            semantic = [OBJECT_TYPE_TO_ROOT_TYPE[m] for m in matches]
            raise DatasphereCliError(
                "AMBIGUOUS_ROOT_OBJECT_TYPE - El technical name "
                f"'{self.root_object}' existe en múltiples tipos: {', '.join(semantic)}."
            )
        self.root_type = OBJECT_TYPE_TO_ROOT_TYPE[matches[0]]
        return self.root_type

    def normalize_scope(self) -> None:
        if not self.root_type:
            raise DatasphereCliError("ROOT_TYPE_NOT_RESOLVED - No se resolvió el tipo de raíz.")
        self.effective_features = _resolve_effective_features(self.requested_features, self.root_type)

    def validate_root_constraint(self) -> None:
        if self.allowed_root_types is None:
            return
        if not self.root_type:
            raise DatasphereCliError("ROOT_TYPE_NOT_RESOLVED - No se resolvió el tipo de raíz.")
        if self.root_type not in self.allowed_root_types:
            allowed = ", ".join(sorted(self.allowed_root_types))
            raise RootTypeConstraintError(
                "ROOT_TYPE_CONSTRAINT_FAILED - "
                f"Detected root type '{self.root_type}' is not allowed by this caller constraint "
                f"(allowed: {allowed})."
            )

    def print_scope(self) -> None:
        assert self.root_type
        _say("\n==========================================")
        _say("CONTEXTO DE EXTRACCION")
        _say("==========================================")
        _say(f"Objeto raíz: {self.root_object}")
        _say(f"Tipo detectado: {ROOT_LABELS[self.root_type]}")
        _say(f"Modo: {self.mode.upper()}")
        _say("\nAlcance efectivo:")
        for feature in FEATURES:
            _say(f"  {FEATURE_LABELS[feature]:24} {'SI' if feature in self.effective_features else 'NO'}")
        if self.requested_features != self.effective_features:
            added = sorted(self.effective_features - self.requested_features)
            if added:
                _say("Dependencias agregadas por backend: " + ", ".join(added))

    def resolve_type(self, technical_name: str) -> str | None:
        # Dependency resolution is intentionally limited to model families, not
        # operational artefacts, so a FROM/JOIN cannot silently become a Flow.
        candidates: list[str] = []
        for object_type in ROOT_OBJECT_TYPES:
            if technical_name in self.ensure_inventory(object_type):
                candidates.append(object_type)
        if not candidates:
            return None
        if len(candidates) > 1:
            _say(
                f"WARN dependencia ambigua '{technical_name}' encontrada en: {', '.join(candidates)}; "
                "se omite para evitar precedencia silenciosa.",
                file=sys.stderr,
            )
            return None
        return candidates[0]

    def safe_read(self, object_type: str, technical_name: str) -> dict[str, Any] | None:
        key = (object_type, technical_name)
        if key in self.read_cache:
            cached = self.read_cache[key]
            self.diagnostics.record_logical_read(
                object_type, technical_name, cache_hit=True, reused=cached is not None
            )
            return cached
        self.diagnostics.record_logical_read(
            object_type, technical_name, cache_hit=False, reused=False
        )
        try:
            data = self.cli.read_object(self.space, object_type, technical_name)
        except DatasphereCliError as exc:
            _say(f"WARN read {object_type}/{technical_name}: {exc}", file=sys.stderr)
            self.failures.append({"kind": "read", "object_type": object_type, "technical_name": technical_name, "code": "READ_FAILED"})
            self.read_cache[key] = None
            return None
        self.read_cache[key] = data
        return data

    def add_node(self, object_type: str, technical_name: str) -> None:
        self.nodes[(object_type, technical_name)] = Node(object_type, technical_name)

    def add_edge(self, source_type: str, source_name: str, relation: str, target_type: str, target_name: str) -> None:
        self.edges.add(Edge(source_type, source_name, relation, target_type, target_name))

    def parse_analytic_model_dependencies(self, data: dict[str, Any]) -> set[str]:
        deps: set[str] = set()
        bld = data.get("businessLayerDefinitions", {})
        if not isinstance(bld, dict):
            return deps
        for layer in bld.values():
            if not isinstance(layer, dict):
                continue
            source_model = layer.get("sourceModel", {})
            if not isinstance(source_model, dict):
                continue
            for bucket_name in ("factSources", "dimensionSources"):
                bucket = source_model.get(bucket_name, {})
                if not isinstance(bucket, dict):
                    continue
                for source in bucket.values():
                    if not isinstance(source, dict):
                        continue
                    entity = source.get("dataEntity", {})
                    if isinstance(entity, dict):
                        key = entity.get("key")
                        if isinstance(key, str) and key:
                            deps.add(key)
        return deps

    @staticmethod
    def _extract_sql_dependencies(sql: str) -> set[str]:
        return set(re.findall(r'(?:FROM|JOIN)\s+"([^"]+)"', sql, flags=re.IGNORECASE))

    @staticmethod
    def classify_view_type(data: dict[str, Any], technical_name: str) -> str:
        """Tipo de vista (GRAPHICAL | SQL | UNKNOWN). FUENTE ÚNICA: ``tools/catalog/dsp_view_type.py`` (la misma función que consume el
        Modeling Assessment); acá solo se delega, sin segunda implementación."""
        project_root = Path(__file__).resolve().parents[2]
        if str(project_root) not in sys.path:                     # el exportador puede correr como script
            sys.path.insert(0, str(project_root))
        from tools.catalog.dsp_view_type import classify_view_type
        return classify_view_type(data, technical_name)

    def parse_view_dependencies(self, data: dict[str, Any], technical_name: str) -> set[str]:
        definitions = data.get("definitions", {})
        if not isinstance(definitions, dict):
            return set()
        definition = definitions.get(technical_name)
        if not isinstance(definition, dict):
            definition = next((v for v in definitions.values() if isinstance(v, dict)), None)
        if not isinstance(definition, dict):
            return set()
        sql = definition.get("@DataWarehouse.sqlEditor.query")
        deps = self._extract_sql_dependencies(sql) if isinstance(sql, str) else set()
        # Vistas GRÁFICAS (y SQL compiladas): la fuente vive en `query.SELECT.from` del CSN, no en el SQL. Sin esto, las fuentes de una
        # vista gráfica nunca se adquirían y la evidencia quedaba corta respecto de la que lee el Assessment. MISMA regla que el loader
        # del Catálogo: `generate_catalog._extract_query_sources` (FROM/JOIN/UNION) filtrado a ENTIDADES (el loader filtra `r in
        # entities`; acá, el inventario del Space). Así se descartan alias y columnas de subconsultas del FROM sin heurísticas, y una
        # referencia estructural que no es un objeto del Space no se convierte en fuente externa. Import diferido (script).
        from tools.catalog.generate_catalog import _extract_query_sources
        deps |= {r for r in _extract_query_sources(definition)
                 if isinstance(r, str) and any(r in self.ensure_inventory(t) for t in ROOT_OBJECT_TYPES)}
        return deps

    def parse_association_targets(self, data: dict[str, Any], technical_name: str) -> set[str]:
        """Targets de las asociaciones ``cds.Association`` declaradas en la definición CSN del artefacto (``elements``).
        Fuente canónica estructural compartida con el catálogo (``tools.catalog.csn_associations``): misma regla para
        vistas SQL y graphical y para Analytic Models. Import diferido: el extractor puede correr como script antes del
        bootstrap de ``sys.path`` (ver ``classify_view_type``)."""
        from tools.catalog.csn_associations import association_targets
        definitions = data.get("definitions", {})
        if not isinstance(definitions, dict):
            return set()
        defn = definitions.get(technical_name)
        if not isinstance(defn, dict):
            defn = next((v for v in definitions.values() if isinstance(v, dict)), None)
        return association_targets(defn) if isinstance(defn, dict) else set()

    def parse_replication_flow(self, data: dict[str, Any], technical_name: str) -> dict[str, set[str]]:
        root = data.get("replicationflows", {})
        if not isinstance(root, dict):
            return {"targets": set(), "connections": set(), "sources": set()}
        flow = root.get(technical_name)
        if not isinstance(flow, dict):
            flow = next((v for v in root.values() if isinstance(v, dict)), None)
        if not isinstance(flow, dict):
            return {"targets": set(), "connections": set(), "sources": set()}
        targets = set(flow.get("targets", {}).keys()) if isinstance(flow.get("targets"), dict) else set()
        connections = set(flow.get("connections", {}).keys()) if isinstance(flow.get("connections"), dict) else set()
        sources: set[str] = set()
        contents = flow.get("contents", {})
        if isinstance(contents, dict):
            tasks = contents.get("replicationTasks", [])
            if isinstance(tasks, list):
                for task in tasks:
                    if not isinstance(task, dict):
                        continue
                    src_obj = task.get("sourceObject", {})
                    if isinstance(src_obj, dict):
                        name = src_obj.get("name")
                        if isinstance(name, str) and name:
                            sources.add(name)
        return {"targets": targets, "connections": connections, "sources": sources}

    @staticmethod
    def _contains_exact_string(data: Any, value: str) -> bool:
        if isinstance(data, str):
            return data == value
        if isinstance(data, list):
            return any(LineageExporter._contains_exact_string(v, value) for v in data)
        if isinstance(data, dict):
            return any(k == value or LineageExporter._contains_exact_string(v, value) for k, v in data.items())
        return False

    def _dependency_allowed(self, dep_type: str) -> bool:
        feature = _feature_for_object_type(dep_type)
        return bool(feature and feature in self.effective_features)

    def walk_model_graph(self) -> None:
        assert self.root_type
        root_object_type = ROOT_TYPE_TO_OBJECT_TYPE[self.root_type]
        _say("\n==========================================")
        _say("RESOLVIENDO LINAJE UPSTREAM")
        _say("==========================================")
        started = time.perf_counter()
        self._walk([Node(root_object_type, self.root_object)])
        _say("\n------------------------------------------")
        _say(f"LINAJE UPSTREAM terminado en {time.perf_counter() - started:.1f}s")
        _say(f"Nodos actuales: {len(self.nodes)}")
        _say("------------------------------------------")

    def _walk(self, start: list[Node]) -> None:
        """Recorrido upstream COMPARTIDO (linaje del modelo y procedencia operativa): misma lectura, misma resolución de tipos por
        inventario (`resolve_type`) y mismo gating de alcance. Un nodo ya adquirido en una fase anterior no se recorre de nuevo
        (control de ciclos y duplicados); sus dependencias ya están en el grafo."""
        queue: list[Node] = list(start)
        processed: set[tuple[str, str]] = {key for key in self.nodes if key not in {(n.object_type, n.technical_name) for n in start}}
        i = 0

        while queue:
            node = queue.pop(0)
            key = (node.object_type, node.technical_name)
            if key in processed:
                continue
            processed.add(key)
            i += 1
            _say(f"\n[{i}] {node.object_type} / {node.technical_name}")
            self.add_node(node.object_type, node.technical_name)

            data = self.safe_read(node.object_type, node.technical_name)
            if data is None:
                _say("ERROR - no se pudo leer")
                continue

            deps: set[str] = set()
            if node.object_type == "analytic-models":
                # AM dependencies are useful only if Views/Tables are in effective scope.
                if "views" in self.effective_features or "tables" in self.effective_features:
                    deps = self.parse_analytic_model_dependencies(data)
                    # Cierre semántico: una asociación del AM/vista puede ser la ÚNICA ruta a una hoja (p. ej. una tabla
                    # de textos ``_Text`` o una dimensión reusada) que el FROM/JOIN no referencia. Se unen al mismo set
                    # y atraviesan el MISMO gating (resolve_type + _dependency_allowed + visitados) que el resto.
                    deps |= self.parse_association_targets(data, node.technical_name)
            elif node.object_type == "views":
                if "views" in self.effective_features or "tables" in self.effective_features:
                    deps = self.parse_view_dependencies(data, node.technical_name)
                    deps |= self.parse_association_targets(data, node.technical_name)

            if not deps:
                _say("OK - sin dependencias upstream dentro del alcance")
                continue

            accepted = 0
            for dep_name in sorted(deps):
                dep_type = self.resolve_type(dep_name)
                if not dep_type:
                    _say(f"  EXTERNAL/UNKNOWN: {dep_name}")
                    self.external_sources.add(dep_name)
                    continue
                if not self._dependency_allowed(dep_type):
                    _say(f"  SKIP scope - {dep_type}: {dep_name}")
                    continue
                accepted += 1
                _say(f"  -> {dep_type}: {dep_name}")
                self.add_edge(node.object_type, node.technical_name, "DEPENDS_ON", dep_type, dep_name)
                queue.append(Node(dep_type, dep_name))
            _say(f"Dependencias incluidas: {accepted}/{len(deps)}")

    def discover_producers(self) -> None:
        enabled = [feature for feature in PRODUCER_TYPES if feature in self.effective_features]
        if not enabled:
            _say("\nProductores: SKIP - ninguna familia de flows habilitada.")
            return
        _say("\n==========================================")
        _say("BUSCANDO PRODUCTORES")
        _say("==========================================")
        started = time.perf_counter()
        local_tables = [n.technical_name for n in self.nodes.values() if n.object_type == "local-tables"]
        known_names = {n.technical_name for n in self.nodes.values()}
        # Universo de entidades REALES ya adquiridas (mismo criterio que ``entities`` del resolver): guarda de
        # independencia para la normalización ``X_Delta -> X``. Si ``X_Delta`` es una entidad propia del universo
        # adquirido, NO es la sombra de captura de cambios de ``X`` y no se colapsa. (No se usa el inventario vivo
        # del Space: puede listar tablas ``_Delta`` que nunca se materializan como entidad del pool.)
        acquired_universe = known_names

        if "replication-flows" in self.effective_features and not local_tables:
            # Un RF solo se relaciona si un target matchea una HOJA local-table del linaje: sin hojas, ningún RF puede producir el
            # linaje y leer sus definiciones no aporta evidencia (mismo resultado, sin costo). Se informa explícitamente.
            _say("\nReplication Flows: SKIP - el linaje no tiene Local Tables que un Replication Flow pueda producir")
        elif "replication-flows" in self.effective_features:
            # La lista del CLI solo trae nombres: el target de un RF está en su definición, así que se leen TODOS (completitud).
            # Cada lectura informa su duración (trazabilidad de una lectura lenta; la conexión del Hub la sostiene el latido).
            rf_names = sorted(self.ensure_inventory("replication-flows"))
            rf_ok = 0
            for i, rf_name in enumerate(rf_names, start=1):
                _say(f"\n[RF {i}/{len(rf_names)}] {rf_name}")
                read_started = time.perf_counter()
                data = self.safe_read("replication-flows", rf_name)
                _say(f"  lectura: {time.perf_counter() - read_started:.1f}s")
                if data is None:
                    _say("ERROR")
                    continue
                info = self.parse_replication_flow(data, rf_name)
                # Un leaf del linaje se produce si ALGÚN target declarado del RF matchea canónicamente (EXACT o la
                # sombra de captura de cambios ``<leaf>_Delta``). Misma regla que ``readers.target_flows`` (resolver).
                matched_targets = sorted(
                    leaf for leaf in local_tables
                    if any(_canonical_target_match(t, leaf, acquired_universe) for t in info["targets"])
                )
                if not matched_targets:
                    _say("SKIP - sin target del linaje")
                    continue
                rf_ok += 1
                _say(f"OK - target(s): {', '.join(matched_targets)}")
                self.add_node("replication-flows", rf_name)
                for target in matched_targets:
                    self.add_edge("replication-flows", rf_name, "PRODUCES", "local-tables", target)
                for src in sorted(info["sources"]):
                    self.external_sources.add(src)
                    _say(f"  SOURCE: {src}")
                    self.add_edge("external-source", src, "REPLICATED_BY", "replication-flows", rf_name)
                for connection in sorted(info["connections"]):
                    _say(f"  CONNECTION: {connection}")
                    self.add_edge("connection", connection, "USED_BY", "replication-flows", rf_name)
            _say(f"\nReplication Flows relacionados: {rf_ok}/{len(rf_names)}")

        for object_type in ("data-flows", "transformation-flows"):
            if object_type not in self.effective_features:
                continue
            flow_names = sorted(self.ensure_inventory(object_type))
            matches = 0
            for i, flow_name in enumerate(flow_names, start=1):
                _say(f"\n[{object_type} {i}/{len(flow_names)}] {flow_name}")
                data = self.safe_read(object_type, flow_name)
                if data is None:
                    _say("ERROR")
                    continue
                refs = [name for name in known_names if self._contains_exact_string(data, name)]
                if not refs:
                    _say("SKIP - sin referencia al linaje")
                    continue
                matches += 1
                _say(f"OK - referencias: {len(refs)}")
                self.add_node(object_type, flow_name)
                for ref in refs:
                    ref_type = self.resolve_type(ref) or "unknown"
                    _say(f"  -> {ref_type}: {ref}")
                    self.add_edge(object_type, flow_name, "REFERENCES", ref_type, ref)
            _say(f"\n{object_type} relacionados: {matches}/{len(flow_names)}")

        _say("\n------------------------------------------")
        _say(f"PRODUCTORES terminados en {time.perf_counter() - started:.1f}s")
        _say("------------------------------------------")

    def _dataflow_io(self, flow_name: str) -> tuple[set[str], set[str]] | None:
        """(fuentes, destinos) DECLARADOS del Data Flow (`dataflows.<DF>.sources/targets`, misma lectura que el Modeling Assessment:
        `readers._read_data_flow`). Usa la lectura ya hecha por el descubrimiento de productores (sin relectura)."""
        data = self.read_cache.get(("data-flows", flow_name))
        if not isinstance(data, dict):
            return None
        flows = data.get("dataflows")
        body = flows.get(flow_name) if isinstance(flows, dict) else None
        if not isinstance(body, dict) and isinstance(flows, dict):
            body = next((v for v in flows.values() if isinstance(v, dict)), None)
        if not isinstance(body, dict):
            return None
        srcs = body.get("sources") if isinstance(body.get("sources"), dict) else {}
        tgts = body.get("targets") if isinstance(body.get("targets"), dict) else {}
        return {str(k) for k in srcs if k}, {str(k) for k in tgts if k}

    def _source_family(self, name: str) -> tuple[str | None, str]:
        """Familia ÚNICA de ``name`` en el inventario del Space, o la causa por la que no se adquiere (sin inferencias)."""
        candidates = [t for t in ROOT_OBJECT_TYPES if name in self.ensure_inventory(t)]
        if not candidates:
            return None, DF_SOURCE_NOT_IN_SPACE
        if len(candidates) > 1:
            return None, DF_SOURCE_AMBIGUOUS
        if not self._dependency_allowed(candidates[0]):
            return None, DF_SOURCE_OUT_OF_SCOPE
        return candidates[0], DF_SOURCE_ACQUIRED

    def discover_dataflow_provenance(self) -> None:
        """PROCEDENCIA OPERATIVA de las tablas locales del linaje producidas por un Data Flow: se adquieren las FUENTES declaradas del
        Data Flow (y su linaje upstream, con el mismo walker) para que la frontera de procedencia sea verificable. Reglas:
          * solo Data Flows cuyo DESTINO declarado es una tabla local ya adquirida (productor, no consumidor del linaje);
          * tipos por inventario del Space; un nombre ausente o ambiguo NO se adquiere y queda registrado con su causa;
          * no cambia el cierre semántico: el Assessment lo calcula desde la raíz (un DF es plano de procesamiento);
          * profundidad acotada (``DF_PROVENANCE_MAX_DEPTH``), nodos ya adquiridos no se releen (ciclos/duplicados);
          * las tablas locales nuevas se emparejan con los Replication Flows YA leídos (sin lecturas extra).
        Todo queda en el manifiesto (`dataflowProvenance`)."""
        if "data-flows" not in self.effective_features:
            return
        flows_seen: set[str] = set()
        rf_names = sorted(self.inventory.get("replication-flows", ())) if "replication-flows" in self.effective_features else []
        started = time.perf_counter()
        header = False
        for depth in range(1, DF_PROVENANCE_MAX_DEPTH + 2):
            leaves = {n.technical_name for n in self.nodes.values() if n.object_type == "local-tables"}
            producers: list[tuple[str, set[str], set[str]]] = []
            for flow_name in sorted(self.inventory.get("data-flows", ())):
                if flow_name in flows_seen:
                    continue
                io = self._dataflow_io(flow_name)
                if io is None:
                    continue
                sources, targets = io
                produced = targets & leaves
                if produced:
                    producers.append((flow_name, sources, produced))
            if not producers:
                break
            if not header:
                _say("\n==========================================")
                _say("PROCEDENCIA DE DATA FLOWS PRODUCTORES")
                _say("==========================================")
                header = True
            new_nodes: list[Node] = []
            for flow_name, sources, produced in producers:
                flows_seen.add(flow_name)
                self.add_node("data-flows", flow_name)
                for target in sorted(produced):
                    self.add_edge("data-flows", flow_name, "PRODUCES", "local-tables", target)
                self.dataflow_provenance["flows"].append({"flow": flow_name, "produces": sorted(produced), "depth": depth})
                _say(f"\n[DF] {flow_name} -> {', '.join(sorted(produced))}")
                for src in sorted(sources):
                    if depth > DF_PROVENANCE_MAX_DEPTH:
                        family, state = None, DF_SOURCE_DEPTH_LIMIT
                    else:
                        family, state = self._source_family(src)
                    self.dataflow_provenance["sources"].append({"flow": flow_name, "entity": src, "object_type": family, "state": state})
                    if family is None:
                        _say(f"  FUENTE {state}: {src}")
                        continue
                    _say(f"  FUENTE {family}: {src}")
                    self.add_edge(family, src, "SOURCE_OF", "data-flows", flow_name)
                    if (family, src) not in self.nodes:
                        new_nodes.append(Node(family, src))
            if new_nodes:
                self._walk(new_nodes)
                self._match_replication_producers(rf_names)
        if header:
            acquired = sum(1 for s in self.dataflow_provenance["sources"] if s["state"] == DF_SOURCE_ACQUIRED)
            _say(f"\nFuentes de Data Flows adquiridas: {acquired}/{len(self.dataflow_provenance['sources'])} "
                 f"({time.perf_counter() - started:.1f}s)")

    def _match_replication_producers(self, rf_names: list[str]) -> None:
        """Empareja Replication Flows YA LEÍDOS con las tablas locales nuevas del grafo (misma regla canónica de targets que
        ``discover_producers``). Sin lecturas: un RF no leído antes no se lee acá."""
        local_tables = [n.technical_name for n in self.nodes.values() if n.object_type == "local-tables"]
        acquired_universe = {n.technical_name for n in self.nodes.values()}
        for rf_name in rf_names:
            data = self.read_cache.get(("replication-flows", rf_name))
            if not isinstance(data, dict):
                continue
            info = self.parse_replication_flow(data, rf_name)
            matched = sorted(leaf for leaf in local_tables if any(_canonical_target_match(t, leaf, acquired_universe) for t in info["targets"]))
            fresh = [leaf for leaf in matched if Edge("replication-flows", rf_name, "PRODUCES", "local-tables", leaf) not in self.edges]
            if not fresh:
                continue
            _say(f"  [RF] {rf_name} produce: {', '.join(fresh)}")
            self.add_node("replication-flows", rf_name)
            for target in fresh:
                self.add_edge("replication-flows", rf_name, "PRODUCES", "local-tables", target)
            for src in sorted(info["sources"]):
                self.external_sources.add(src)
                self.add_edge("external-source", src, "REPLICATED_BY", "replication-flows", rf_name)
            for connection in sorted(info["connections"]):
                self.add_edge("connection", connection, "USED_BY", "replication-flows", rf_name)

    def discover_task_chains(self) -> None:
        if "task-chains" not in self.effective_features:
            _say("\nTask Chains: SKIP - feature deshabilitada.")
            return
        self.task_chain_scan = {"version": TASK_CHAIN_SCAN_VERSION, "state": TC_SCAN_NOT_RUN}
        _say("\n==========================================")
        _say("BUSCANDO TASK CHAINS")
        _say("==========================================")
        started = time.perf_counter()
        operational_names = {
            n.technical_name for n in self.nodes.values() if n.object_type in PRODUCER_TYPES
        }
        remote_tables = {n.technical_name for n in self.nodes.values() if n.object_type == "remote-tables"}
        if not operational_names and not remote_tables:
            self.task_chain_scan = {**self.task_chain_scan, "state": TC_SCAN_NO_CANDIDATES}
            _say("SKIP - no hay productores operativos ni Remote Tables en el linaje")
            return
        failures_before = len(self.failures)
        tc_names = sorted(self.ensure_inventory("task-chains"))
        inventory_complete = not any(f["kind"] == "inventory" and f["object_type"] == "task-chains" for f in self.failures)
        read_failures: list[str] = []
        remote_steps: list[dict[str, Any]] = []
        unrecognized_steps: list[dict[str, Any]] = []
        matches = 0
        for i, tc_name in enumerate(tc_names, start=1):
            _say(f"\n[TC {i}/{len(tc_names)}] {tc_name}")
            data = self.safe_read("task-chains", tc_name)
            if data is None:
                _say("ERROR")
                read_failures.append(tc_name)
                continue
            # Replication / Data / Transformation Flows: criterio HISTÓRICO sin cambios (coincidencia exacta de nombre en la definición).
            refs = [name for name in operational_names if self._contains_exact_string(data, name)]
            # Remote Tables: SOLO pasos estructurales cuyo `objectId` es EXACTAMENTE una Remote Table del linaje y cuyo
            # (applicationId, activity) está verificado; un nombre en etiquetas u otros campos nunca crea la relación.
            steps = [s for s in task_chain_steps(data) if s["objectId"] in remote_tables]
            recognized = [s for s in steps if (s["applicationId"], s["activity"]) in REMOTE_TABLE_STEP_ACTIVITIES]
            unrecognized_steps.extend(s for s in steps if (s["applicationId"], s["activity"]) not in REMOTE_TABLE_STEP_ACTIVITIES)
            if not refs and not recognized:
                _say("SKIP - sin referencia al linaje")
                continue
            matches += 1
            _say(f"OK - referencias: {len(refs) + len(recognized)}")
            # SEPARACIÓN DE EVIDENCIAS. Las relaciones con flujos son evidencia del POOL (nodo + arista `ORCHESTRATES`, comportamiento histórico, sujetas
            # a la compuerta de completitud de la publicación). Los pasos sobre Remote Tables son evidencia DESCRIPTIVA DEL CATÁLOGO: viven SOLO en
            # `taskChainScan.remoteTableSteps` (sin nodo ni arista): no entran al pool (su JSON mencionaría objetos de la clausura y cambiaría la firma
            # de dependencias de los assessments) ni condicionan la publicación del modelo.
            if refs:
                self.add_node("task-chains", tc_name)
            label = ((data.get("taskchains") or {}).get(tc_name) or {}).get("@EndUserText.label") if isinstance(data.get("taskchains"), dict) else None
            for ref in refs:
                ref_type = next((t for t in PRODUCER_TYPES if (t, ref) in self.nodes), "unknown")
                _say(f"  -> {ref_type}: {ref}")
                self.add_edge("task-chains", tc_name, "ORCHESTRATES", ref_type, ref)
            for s in recognized:
                s["taskChainLabel"] = str(label) if label else None
                _say(f"  -> remote-tables: {s['objectId']} ({s['applicationId']} / {s['activity']})")
                remote_steps.append(s)
        self.task_chain_scan = {
            **self.task_chain_scan,
            "state": TC_SCAN_SCANNED,
            "inventoryComplete": inventory_complete,
            "chainsListed": len(tc_names),
            "chainsRead": len(tc_names) - len(read_failures),
            "readFailures": sorted(read_failures),
            "remoteTables": sorted(remote_tables),
            "remoteTableSteps": sorted(remote_steps, key=lambda s: (s["objectId"], s["taskChain"], str(s["nodeId"]))),
            "unrecognizedRemoteTableSteps": sorted(unrecognized_steps, key=lambda s: (s["objectId"], s["taskChain"], str(s["nodeId"]))),
        }
        if not operational_names:
            # Escaneo SOLO por Remote Tables: sus fallas de listado/lectura no bloquean la publicación del modelo (evidencia descriptiva); quedan registradas
            # en `taskChainScan` y el Catálogo las muestra como NOT_ASSESSED. Con flujos en el linaje rige el criterio histórico (bloquean).
            own = [f for f in self.failures[failures_before:] if f.get("object_type") == "task-chains"]
            self.failures[failures_before:] = [f for f in self.failures[failures_before:] if f.get("object_type") != "task-chains"]
            self.task_chain_scan["nonBlockingFailures"] = sorted({f["code"] for f in own})
        _say("\n------------------------------------------")
        _say(f"Task Chains relacionadas: {matches}/{len(tc_names)}")
        _say(f"TASK CHAINS terminadas en {time.perf_counter() - started:.1f}s")
        _say("------------------------------------------")

    @staticmethod
    def _safe_filename(technical_name: str) -> str:
        return re.sub(r'[\\/:*?"<>|]', "_", technical_name)

    def write_outputs(self) -> Path:
        client_cache_dir = self.output_dir
        client_cache_dir.mkdir(parents=True, exist_ok=True)
        selected_by_type: dict[str, set[str]] = {object_type: set() for object_type in OBJECT_TYPES}
        for node in self.nodes.values():
            if node.object_type in selected_by_type:
                selected_by_type[node.object_type].add(node.technical_name)

        _say("\n==========================================")
        _say("EXPORTANDO CSN AL POOL DE EVIDENCIA")
        _say("==========================================")
        _say(f"Destino: {client_cache_dir}")
        exported = 0
        errors = 0
        for object_type in OBJECT_TYPES:
            names = sorted(selected_by_type.get(object_type, set()))
            if not names:
                continue
            target_dir = client_cache_dir / object_type
            target_dir.mkdir(parents=True, exist_ok=True)
            _say(f"\nProcesando: {object_type} ({len(names)})")
            for i, technical_name in enumerate(names, start=1):
                _say(f"[{i}/{len(names)}] {technical_name}")
                data = self.safe_read(object_type, technical_name)
                if data is None:
                    _say("ERROR")
                    errors += 1
                    continue
                output_file = target_dir / f"{self._safe_filename(technical_name)}.json"
                local_started = time.perf_counter()
                output_data = data
                if object_type == "views":
                    output_data = dict(data)
                    output_data["viewType"] = self.classify_view_type(
                        data,
                        technical_name,
                    )
                output_file.write_text(
                    json.dumps(output_data, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
                self.diagnostics.record_local_work((time.perf_counter() - local_started) * 1000.0)
                _say("OK")
                exported += 1
        _say("\n==========================================")
        _say("EXPORT CSN FINALIZADO")
        _say(f"Archivos exportados: {exported}")
        _say(f"Errores:             {errors}")
        _say(f"Pool:                {client_cache_dir}")
        _say("==========================================")
        return client_cache_dir

    def render_outputs(self) -> tuple[dict[tuple[str, str], str], list[tuple[str, str]]]:
        """Texto EXACTO que ``write_outputs`` escribiría por objeto (sin escribir nada), y los objetos sin contenido. Usa lo ya leído (``read_cache``)."""
        texts: dict[tuple[str, str], str] = {}
        missing: list[tuple[str, str]] = []
        for node in sorted(self.nodes.values(), key=lambda n: (n.object_type, n.technical_name)):
            if node.object_type not in OBJECT_TYPES:
                continue
            data = self.safe_read(node.object_type, node.technical_name)
            if data is None:
                missing.append((node.object_type, node.technical_name))
                continue
            output_data = data
            if node.object_type == "views":
                output_data = dict(data)
                output_data["viewType"] = self.classify_view_type(data, node.technical_name)
            texts[(node.object_type, node.technical_name)] = json.dumps(output_data, indent=2, ensure_ascii=False)
        return texts, missing

    def assert_complete(self) -> None:
        """Compuerta de completitud (H1): lanza ``ExtractionIncompleteError`` si hubo CUALQUIER fallo de lectura o listado, si un nodo quedó sin contenido, si una arista
        apunta a un objeto que no está en el plan o si falta la raíz. Se invoca ANTES de escribir nada."""
        problems = list(self.failures)
        keys = set(self.nodes)
        for (otype, name) in sorted(keys):
            if otype in OBJECT_TYPES and self.read_cache.get((otype, name)) is None:
                problems.append({"kind": "read", "object_type": otype, "technical_name": name, "code": "NODE_WITHOUT_CONTENT"})
        for edge in sorted(self.edges, key=lambda e: (e.source_type, e.source_name, e.relation, e.target_type, e.target_name)):
            for t, n in ((edge.source_type, edge.source_name), (edge.target_type, edge.target_name)):
                if t in OBJECT_TYPES and (t, n) not in keys:
                    problems.append({"kind": "edge", "object_type": t, "technical_name": n, "code": "EDGE_TARGET_NOT_IN_PLAN"})
        if not self.root_type or (ROOT_TYPE_TO_OBJECT_TYPE[self.root_type], self.root_object) not in keys:
            problems.append({"kind": "root", "object_type": ROOT_TYPE_TO_OBJECT_TYPE.get(self.root_type or "", ""), "technical_name": self.root_object, "code": "ROOT_MISSING"})
        unique = {(p["kind"], p["object_type"], p["technical_name"], p["code"]): p for p in problems}
        if unique:
            raise ExtractionIncompleteError(list(unique.values()))

    def extract(self) -> Path:
        """Las fases de ADQUISICIÓN (sin escribir nada). ``run()`` = ``extract()`` + exportar al pool (camino de siempre)."""
        with self.diagnostics.phase("ROOT / INVENTORY"):
            self.detect_root_type()
            self.normalize_scope()
            # Caller constraint is deliberately enforced after root resolution and
            # before any recursive traversal, producer/orchestrator discovery or export.
            self.validate_root_constraint()
            self.print_scope()
        # Root inventories are already acquired by detect_root_type; all expensive
        # families remain lazy and are only acquired by producer/orchestrator phases.
        with self.diagnostics.phase("LINEAGE"):
            self.walk_model_graph()
        with self.diagnostics.phase("PRODUCER DISCOVERY"):
            self.discover_producers()
            self.discover_dataflow_provenance()
        with self.diagnostics.phase("TASK CHAINS"):
            self.discover_task_chains()
        return self.output_dir

    def run(self) -> Path:
        self.extract()
        with self.diagnostics.phase("WRITE / EXPORT"):
            return self.write_outputs()


def _manifest_object_keys(manifest: dict[str, Any]) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for obj in manifest.get("objects") or []:
        if not isinstance(obj, dict):
            continue
        object_type = str(obj.get("object_type") or "").strip()
        technical_name = str(obj.get("technical_name") or "").strip()
        if object_type and technical_name:
            out.add((object_type, technical_name))
    return out


def _load_json_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _other_manifest_ownership(
    client_runs_root: Path,
    excluded_manifest_paths: Iterable[Path],
) -> set[tuple[str, str]]:
    owned: set[tuple[str, str]] = set()
    if not client_runs_root.exists():
        return owned
    excluded: set[Path] = set()
    for path in excluded_manifest_paths:
        try:
            excluded.add(path.resolve())
        except OSError:
            excluded.add(path)
    for path in client_runs_root.rglob("lineage-manifest.json"):
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved in excluded:
            continue
        owned |= _manifest_object_keys(_load_json_file(path))
    return owned


def _cleanup_stale_owned_objects(
    *,
    client_cache_dir: Path,
    previous_manifest: dict[str, Any],
    current_objects: set[tuple[str, str]],
    other_owned_objects: set[tuple[str, str]],
) -> tuple[int, int]:
    previous_objects = _manifest_object_keys(previous_manifest)
    stale = previous_objects - current_objects
    deleted = 0
    retained_shared = 0
    if not stale:
        _say("\nLimpieza incremental: sin objetos obsoletos.")
        return deleted, retained_shared
    _say("\n==========================================")
    _say("LIMPIEZA INCREMENTAL DEL POOL")
    _say("==========================================")
    _say(f"Objetos previos:       {len(previous_objects)}")
    _say(f"Objetos actuales:      {len(current_objects)}")
    _say(f"Candidatos obsoletos:  {len(stale)}")
    for object_type, technical_name in sorted(stale):
        if (object_type, technical_name) in other_owned_objects:
            retained_shared += 1
            _say(f"KEEP shared - {object_type}/{technical_name}")
            continue
        path = client_cache_dir / object_type / f"{LineageExporter._safe_filename(technical_name)}.json"
        if not path.exists():
            _say(f"SKIP missing - {object_type}/{technical_name}")
            continue
        try:
            path.unlink()
            deleted += 1
            _say(f"DELETE - {object_type}/{technical_name}")
        except OSError as exc:
            _say(f"WARN no se pudo borrar {path}: {exc}")
    for child in sorted(client_cache_dir.iterdir()) if client_cache_dir.exists() else []:
        if child.is_dir():
            try:
                child.rmdir()
            except OSError:
                pass
    _say("------------------------------------------")
    _say(f"Eliminados:             {deleted}")
    _say(f"Retenidos compartidos:  {retained_shared}")
    _say("------------------------------------------")
    return deleted, retained_shared


def _safe_path_component(value: str) -> str:
    return re.sub(r'[\\/:*?"<>|]', "_", value.strip()).replace(" ", "_")


def _canonical_run_dir(
    catalog_root: Path,
    client_dir_name: str,
    space: str,
    root_type: str,
    root_object: str,
) -> Path:
    return (
        catalog_root
        / ".lineage_runs"
        / client_dir_name
        / _safe_path_component(space)
        / _safe_path_component(root_type)
        / _safe_path_component(root_object)
    )


def _v1_space_manifest(catalog_root: Path, client_dir_name: str, space: str, analytic_model: str) -> Path:
    return (
        catalog_root
        / ".lineage_runs"
        / client_dir_name
        / _safe_path_component(space)
        / _safe_path_component(analytic_model)
        / "lineage-manifest.json"
    )


def _legacy_run_manifest(catalog_root: Path, client_dir_name: str, analytic_model: str) -> Path:
    return (
        catalog_root
        / ".lineage_runs"
        / client_dir_name
        / _safe_path_component(analytic_model)
        / "lineage-manifest.json"
    )


def _load_previous_manifest_with_migration_candidates(
    *,
    catalog_root: Path,
    client_dir_name: str,
    space: str,
    root_type: str,
    root_object: str,
    canonical_manifest_path: Path,
) -> tuple[dict[str, Any], Path | None]:
    current = _load_json_file(canonical_manifest_path)
    if current:
        return current, None
    if root_type != "analytic-model":
        return {}, None
    candidates = [
        _v1_space_manifest(catalog_root, client_dir_name, space, root_object),
        _legacy_run_manifest(catalog_root, client_dir_name, root_object),
    ]
    for candidate_path in candidates:
        if not candidate_path.exists():
            continue
        candidate = _load_json_file(candidate_path)
        if (
            str(candidate.get("space") or "") == space
            and str(candidate.get("analyticModel") or candidate.get("rootObject") or "") == root_object
        ):
            _say(f"  Previous ownership: V1 manifest {candidate_path}")
            return candidate, candidate_path
    return {}, None


def _write_manifest_v2(
    *,
    path: Path,
    client: str,
    space: str,
    exporter: LineageExporter,
    mode: str,
    deleted_stale: int,
    retained_shared: int,
) -> None:
    assert exporter.root_type
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "schemaVersion": 2,
        "extractorVersion": EXTRACTOR_VERSION,
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "client": client,
        "space": space,
        "rootObject": exporter.root_object,
        "rootType": exporter.root_type,
        "mode": mode.upper(),
        "requestedFeatures": sorted(exporter.requested_features),
        "effectiveFeatures": sorted(exporter.effective_features),
        "objects": [
            asdict(n)
            for n in sorted(exporter.nodes.values(), key=lambda n: (n.object_type, n.technical_name))
        ],
        "edges": [
            asdict(e)
            for e in sorted(
                exporter.edges,
                key=lambda e: (e.source_type, e.source_name, e.relation, e.target_type, e.target_name),
            )
        ],
        "externalSources": sorted(exporter.external_sources),
        "taskChainScan": exporter.task_chain_scan,
        "dataflowProvenance": exporter.dataflow_provenance,
        "cleanup": {
            "deletedStaleObjects": deleted_stale,
            "retainedSharedObjects": retained_shared,
        },
    }
    # Transitional compatibility for consumers that still inspect analyticModel.
    if exporter.root_type == "analytic-model":
        manifest["analyticModel"] = exporter.root_object
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")



@dataclass
class ExportRequest:
    """Programmatic extraction contract used by CLI and web orchestration.

    ``analytic_model`` remains as a deprecated compatibility input. New callers
    should use ``root_object`` and optionally ``root_type``. Output/persistence
    policy is supplied by the orchestrator, not inferred by traversal logic.
    """

    host: str
    client_id: str
    client_secret: str = field(repr=False)
    token_url: str = ""
    space: str = ""
    analytic_model: str = ""
    client: str = ""
    catalog_root: Path | None = None
    csn_cache_dir: Path | None = None
    generate_catalog: bool = True
    root_object: str = ""
    root_type: str | None = None
    features_requested: str | Iterable[str] | None = None
    mode: str = "assessment"
    allowed_root_types: str | Iterable[str] | None = None
    diagnostics: bool = False
    stage_hooks: Any = None           # etapas adicionales de la unidad de publicación (P1: el assessment gobernado); ver ``publication_txn.StageHooks``. Solo modo PUBLISH
    replace_token: str = ""           # reemplazo EXPLÍCITO confirmado por el usuario: huella exacta del plan (``publication_replacement``). NO desactiva la guarda: solo
                                      # autoriza ese reemplazo si, recalculado bajo el candado, sigue siendo idéntico y seguro


@dataclass
class ExportResult:
    ok: bool
    error_code: str | None = None
    message: str = ""
    client: str = ""
    space: str = ""
    analytic_model: str = ""
    root_object: str = ""
    root_type: str | None = None
    mode: str = "assessment"
    requested_features: list[str] = field(default_factory=list)
    effective_features: list[str] = field(default_factory=list)
    duration_s: float = 0.0
    objects: int = 0
    edges: int = 0
    external_sources: int = 0
    exported_files: int = 0
    export_errors: int = 0
    files_by_type: dict[str, int] = field(default_factory=dict)
    deleted_stale: int = 0
    retained_shared: int = 0
    pool_dir: Path | None = None
    manifest_path: Path | None = None
    catalog_generated: bool = False
    storage_enabled: bool = False
    mirrored_files: int | None = None
    diagnostics: dict[str, Any] | None = None
    exit_code: int = 0
    # ── contrato de la publicación segura (vacío en el camino anterior) ──
    status: str = ""                  # COMPLETED | FAILED_NO_CHANGE | ROLLED_BACK | COMMITTED_UNCONFIRMED | COMMITTED_CLEANUP_DEFERRED | RECOVERY_REQUIRED
    operation_id: str = ""
    durability: str = ""
    failures: list[dict[str, Any]] = field(default_factory=list)
    stages: dict[str, str] = field(default_factory=dict)
    applied: dict[str, Any] = field(default_factory=dict)
    observations: dict[str, Any] = field(default_factory=dict)
    deferred_reasons: list[str] = field(default_factory=list)
    client_dir: str = ""              # directorio canónico del cliente con el que se publicó (una sola identidad por cliente)
    outcome: str = ""                 # CHANGED | NO_CHANGE (una republicación idéntica no escribe nada)
    replacement: dict[str, Any] | None = None   # alcance de un POOL_IDENTITY_CONFLICT (o del reemplazo aplicado): exclusivos/compartidos y si es seguro


_PRECHECK_CODES = (
    ("PRECHECK_OAUTH_NETWORK_ERROR", "OAUTH_ENDPOINT_UNREACHABLE"),
    ("PRECHECK_OAUTH_ERROR", "OAUTH_ENDPOINT_UNREACHABLE"),
    ("PRECHECK_OAUTH_401", "AUTHENTICATION_FAILED"),
    ("PRECHECK_OAUTH_INVALID_RESPONSE", "AUTHENTICATION_FAILED"),
    ("PRECHECK_OAUTH_HTTP_", "AUTHENTICATION_FAILED"),
    ("PRECHECK_AUTH_403", "INSUFFICIENT_DATASPHERE_PRIVILEGES"),
    ("PRECHECK_AUTH_401", "AUTHENTICATION_FAILED"),
    ("PRECHECK_AUTH_ERROR", "SPACE_ACCESS_FAILED"),
    ("CLI_OUTPUT_UNPARSEABLE", "CLI_OUTPUT_UNPARSEABLE"),
    ("ROOT_OBJECT_NOT_FOUND", "ROOT_OBJECT_NOT_FOUND"),
    ("AMBIGUOUS_ROOT_OBJECT_TYPE", "AMBIGUOUS_ROOT_OBJECT_TYPE"),
    ("INVALID_FEATURE_SCOPE", "INVALID_FEATURE_SCOPE"),
    ("ROOT_ARGUMENT_CONFLICT", "ROOT_ARGUMENT_CONFLICT"),
    ("EXTRACTION_INCOMPLETE", "EXTRACTION_INCOMPLETE"),
    ("ROOT_TYPE_CONSTRAINT_FAILED", "ROOT_TYPE_CONSTRAINT_FAILED"),
    ("INVALID_ROOT_TYPE_CONSTRAINT", "INVALID_ROOT_TYPE_CONSTRAINT"),
)


def classify_error(message: str) -> str:
    for prefix, code in _PRECHECK_CODES:
        if str(message).startswith(prefix):
            return code
    return "EXTRACTION_FAILED"


def regenerate_catalog_from_pool(csn_cache_root: Path, catalog_root: Path, only_clients: set[str] | None = None, reactivate: set[str] | None = None) -> str:
    project_root = Path(__file__).resolve().parents[2]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    from tools.catalog.generate_catalog import generate_all

    try:                                                # HCA-4/6B: Catalog REMOTE (VanHaus construye; el Hub gobierna). Sin webapp (CLI aislado) ⇒ LOCAL
        from webapp.services import catalog_remote
    except ImportError:
        catalog_remote = None
    if catalog_remote is not None and catalog_remote.applies(csn_cache_root, only_clients):
        return catalog_remote.regenerate(csn_cache_root, catalog_root, only_clients=only_clients, reactivate=reactivate)
    if only_clients is not None:
        return str(generate_all(csn_cache_root, catalog_root, only_clients=only_clients, reactivate=reactivate))
    return str(generate_all(csn_cache_root, catalog_root, reactivate=reactivate))


def publish_catalog_from_capture(csn_cache_root: Path, catalog_root: Path, client_dir: str, root_object: str, *, changed: set[str], released: set[str],
                                 reactivate: set[str] | None = None) -> str:
    """Catálogo del cliente tras publicar: solo con capturas CLI acreditadas y conservando lo ajeno que esa captura no cubre (``catalog_cli_pool.publish``)."""
    project_root = Path(__file__).resolve().parents[2]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    from webapp.services import catalog_cli_pool
    return catalog_cli_pool.publish(csn_cache_root, catalog_root, client_dir, root_object,
                                    lambda stage, clients: regenerate_catalog_from_pool(stage, catalog_root, only_clients=clients, reactivate=reactivate),
                                    changed=changed, released=released)


def format_runtime(seconds: float) -> str:
    """Duración legible: < 60 s => ``47.2s``; >= 60 s => ``06m 52s (412.3 s)`` (minutos y segundos + los segundos exactos con un decimal)."""
    total = round(max(0.0, float(seconds)), 1)
    if total < 60:
        return f"{total:.1f}s"
    minutes = int(total // 60)
    return f"{minutes:02d}m {int(total - 60 * minutes):02d}s ({total:.1f} s)"



# ════════════════════════════════════════════════════════════════════════════════════════
# PUBLICACIÓN TRANSACCIONAL (fase 0 + P1: H1/H3/H5/H6) — el ÚNICO camino del modo PUBLISH (sin interruptor ni camino alternativo).
# Diseño: docs/audit/CATALOG_REPUBLICATION_PHASE0_DESIGN_20261026.md. La confirmación en Spaces la decide el modo de persistencia (``_remote_confirmation_required``).
#   EXTRACT (sin candado) → VALIDATE (completitud) → [hold] → candado de ESCRITOR ÚNICO → recuperar pendientes → REVALIDAR manifiestos/precondiciones (bajo candado)
#   → journal + undo → APPLY atómico → VERIFY → COMMIT (journal) → confirmación remota (persist_changed) → resultado con ``status`` explícito.
# ════════════════════════════════════════════════════════════════════════════════════════
_SAFE_LOCK_TIMEOUT_S = 30.0


def _txn():
    """Import diferido: el exportador puede correr como script antes del bootstrap de ``sys.path``."""
    root = str(Path(__file__).resolve().parents[2])
    if root not in sys.path:
        sys.path.insert(0, root)
    from tools.catalog import publication_txn
    return publication_txn


def _remote_confirmation_required(remote_store) -> bool:
    """Contrato de persistencia de la publicación: con ``DANWOR_PERSISTENCE=remote`` la versión nueva SOLO es vigente confirmada en Spaces; en ``local`` (desarrollo)
    la fuente de verdad es el disco; en ``read-only`` no se puede confirmar y la publicación se rechaza sin tocar nada. No hay otra variable que lo cambie."""
    return not remote_store.local_only()


def _txn_call(hooks, name):
    fn = getattr(hooks, name, None) if hooks is not None else None
    return fn() if callable(fn) else None


def _tenant_id(host: str) -> str:
    from urllib.parse import urlparse
    return (urlparse(host if "://" in host else "https://" + host).hostname or "").lower()


def _safe_failure(req: "ExportRequest", base: "ExportResult", finish, status: str, code: str, message: str, *, operation_id: str = "",
                  stages: dict | None = None, failures: list | None = None, exit_code: int = 1) -> "ExportResult":
    _say(f"ERROR: {code} - {message}", file=sys.stderr)
    _say("\nESTADO DE LA PUBLICACIÓN: " + status + " (no se modificó el Catálogo)" if status == "FAILED_NO_CHANGE" else "\nESTADO DE LA PUBLICACIÓN: " + status)
    base.ok = False
    base.error_code = code
    base.message = message
    base.status = status
    base.operation_id = operation_id
    base.failures = list(failures or [])
    base.stages = dict(stages or {})
    base.exit_code = exit_code
    return finish(base)


PERSISTENCE_GAP_MESSAGE = ("La persistencia efectiva no cubre esta publicación ({code}): {detail}. No se modificó nada; corregí la configuración "
                           "(DANWOR_PERSISTENCE=remote, SPACES_PERSIST_PATHS con 'governed-assessments') y reintentá.")


def _persistence_gap(req: "ExportRequest", txn, remote_store, catalog_root: Path, csn_cache_root: Path, client_dir_name: str, root_object: str, root_type: str | None) -> "tuple[str, str] | None":
    """B2 — ``(código, detalle)`` si la persistencia EFECTIVA no cubre lo que esta publicación va a escribir (el Catálogo y el almacén de assessments de la etapa), o ``None``. Se evalúa antes de
    conectar con Datasphere y otra vez bajo el candado, y siempre ANTES de modificar nada."""
    from tools.catalog import publication_remote as pr
    hooks = req.stage_hooks
    store = None
    if hooks is not None and callable(getattr(hooks, "durable_store", None)):
        ctx = txn.StageContext(operation_id="", client_dir=client_dir_name, catalog_root=catalog_root, csn_cache_root=csn_cache_root, root_object=root_object, root_type=root_type or "", space=req.space)
        store = hooks.durable_store(ctx)
    return pr.persistence_gap(remote_store, catalog_root=catalog_root, durable_store=store)


def _publish_safe(req: "ExportRequest", exporter: "LineageExporter", *, base: "ExportResult", client_dir_name: str, catalog_root: Path,
                  csn_cache_root: Path, client_cache_dir: Path, diagnostics: Any, finish) -> "ExportResult":
    txn = _txn()
    op_id = txn.new_operation_id()
    base.root_type = exporter.root_type
    base.requested_features = sorted(exporter.requested_features)
    base.effective_features = sorted(exporter.effective_features)
    stages: dict[str, str] = {"extraction": "OK"}
    _say("\n==========================================")
    _say("PUBLICACION TRANSACCIONAL")
    _say("==========================================")

    # ── VALIDATE: una extracción incompleta NO llega a tocar nada ──
    try:
        exporter.assert_complete()
        planned, missing = exporter.render_outputs()
        if missing:
            raise ExtractionIncompleteError([{"kind": "render", "object_type": t, "technical_name": n, "code": "NO_CONTENT"} for t, n in missing])
    except ExtractionIncompleteError as exc:
        stages["extraction"] = "INCOMPLETE"
        _say(f"Objetos con lectura/listado incompleto: {len(exc.failures)}")
        for f in exc.failures[:20]:
            _say(f"  - {f.get('kind')}: {f.get('object_type') or '-'}/{f.get('technical_name') or '-'} ({f.get('code')})")
        return _safe_failure(req, base, finish, txn.FAILED_NO_CHANGE, "EXTRACTION_INCOMPLETE",
                             "La extracción quedó incompleta (falló la lectura o el listado de algún objeto): no se modificó el Catálogo.",
                             operation_id=op_id, stages=stages, failures=exc.failures)
    planned_sha = {key: txn.sha256_text(text) for key, text in planned.items()}
    current_objects = set(planned)
    stages["validation"] = "OK"
    txn.fault("after_validate")

    from core import remote_store
    want_remote = _remote_confirmation_required(remote_store)
    hold_names = ("catalog_local", *(_txn_call(req.stage_hooks, "persisted_names") or ()))
    hold_cm = remote_store.hold_publication(hold_names) if (want_remote and remote_store.write_enabled()) else contextlib.nullcontext(None)
    try:
        with hold_cm as hold:
            if hold is not None and not hold.exclusive:
                return _safe_failure(req, base, finish, txn.FAILED_NO_CHANGE, "CATALOG_BUSY",
                                     "Hay una publicación periódica en curso sobre el Catálogo: no se modificó nada. Reintentá en unos minutos.",
                                     operation_id=op_id, stages=stages)
            with txn.writer_lock(_SAFE_LOCK_TIMEOUT_S):
                return _apply_locked(req, exporter, base=base, txn=txn, op_id=op_id, stages=stages, planned=planned, planned_sha=planned_sha,
                                     current_objects=current_objects, client_dir_name=client_dir_name, catalog_root=catalog_root,
                                     csn_cache_root=csn_cache_root, client_cache_dir=client_cache_dir, remote_store=remote_store, hold=hold, finish=finish,
                                     diagnostics=diagnostics)
    except txn.CatalogBusyError:
        return _safe_failure(req, base, finish, txn.FAILED_NO_CHANGE, "CATALOG_BUSY",
                             "Hay otra operación sobre el Catálogo en curso: no se modificó nada. Reintentá en unos minutos.", operation_id=op_id, stages=stages)


def _pool_path(client_cache_dir: Path, key: tuple[str, str]) -> Path:
    return client_cache_dir / key[0] / f"{LineageExporter._safe_filename(key[1])}.json"


def _remote_dirs(remote_store) -> dict[str, Path]:
    """Directorios persistidos (nombre lógico → ruta local) tal como los resuelve ``remote_store`` (la MISMA fuente de verdad del mapeo local→clave)."""
    return {name: Path(local).resolve() for name, local in remote_store._persist_dirs()}


def _key_of(dirs: dict[str, Path], path: Path) -> str | None:
    """Clave estable ``<dir persistido>/<ruta relativa>`` de una ruta local, o None si no cae bajo un directorio persistido."""
    resolved = Path(path).resolve()
    for name, base in dirs.items():
        try:
            return f"{name}/{resolved.relative_to(base).as_posix()}"
        except ValueError:
            continue
    return None


def _path_of(dirs: dict[str, Path], key: str) -> Path | None:
    name, _, rel = key.partition("/")
    return dirs[name] / rel if name in dirs else None


def _apply_locked(req, exporter, *, base, txn, op_id, stages, planned, planned_sha, current_objects, client_dir_name, catalog_root,
                  csn_cache_root, client_cache_dir, remote_store, hold, finish, diagnostics) -> "ExportResult":
    from core import atomic_io, publication_gate
    from tools.catalog import publication_ledger as ledger_mod
    from tools.catalog import publication_remote as pr
    hooks = req.stage_hooks
    ctx = txn.StageContext(operation_id=op_id, client_dir=client_dir_name, catalog_root=catalog_root, csn_cache_root=csn_cache_root,
                           root_object=exporter.root_object, root_type=exporter.root_type, space=req.space)
    # ── 0. recuperar cualquier operación a medias ANTES de decidir nada ──
    try:
        recovered = txn.recover_pending(catalog_root)
    except txn.RecoveryError as exc:
        return _safe_failure(req, base, finish, txn.RECOVERY_REQUIRED, "RECOVERY_REQUIRED",
                             "Hay una operación anterior a medias que no pudo recuperarse: no se publica hasta resolverla.", operation_id=op_id, stages=stages)
    for item in recovered:
        _say(f"Recuperación previa: operación {item['operation_id']} {item['from']} → {item['action']}")
    if recovered:
        txn.call_hook(hooks, "after_rollback", ctx)                       # el disco pudo cambiar: la memoria del servicio no puede conservar la versión anterior
    if txn.has_pending(catalog_root):
        return _safe_failure(req, base, finish, txn.RECOVERY_REQUIRED, "RECOVERY_REQUIRED",
                             "Una publicación anterior sigue sin confirmarse en Spaces: no se publica hasta resolverla.", operation_id=op_id, stages=stages)
    txn.fault("after_lock")

    # ── 1. REVALIDAR bajo el candado: manifiestos y precondiciones se calculan ACÁ (nada calculado antes de adquirirlo se da por válido) ──
    space = req.space
    diag_dir = _canonical_run_dir(catalog_root, client_dir_name, space, exporter.root_type, exporter.root_object)
    manifest_path = diag_dir / "lineage-manifest.json"
    own = txn.load_manifest(manifest_path)
    migrated_from: Path | None = None
    legacy_problem: str | None = None
    if own.state == txn.M_ABSENT and exporter.root_type == "analytic-model":
        for cand in (_v1_space_manifest(catalog_root, client_dir_name, space, exporter.root_object),
                     _legacy_run_manifest(catalog_root, client_dir_name, exporter.root_object)):
            if not cand.exists():
                continue
            loaded = txn.load_manifest(cand)
            if not loaded.usable:
                legacy_problem = f"legacy_manifest_{loaded.state.lower()}"
                continue
            if str(loaded.data.get("space") or "") == space and str(loaded.data.get("analyticModel") or loaded.data.get("rootObject") or "") == exporter.root_object:
                _say(f"  Previous ownership: V1 manifest {cand}")
                own, migrated_from = loaded, cand
                break
    runs_root = catalog_root / ".lineage_runs" / client_dir_name
    excluded = {manifest_path.resolve()} | ({migrated_from.resolve()} if migrated_from else set())
    other_owned: set[tuple[str, str]] = set()
    claims: dict[tuple[str, str], list[dict]] = {}
    claim_paths: dict[int, Path] = {}
    unusable: list[str] = []
    if runs_root.exists():
        for mp in sorted(runs_root.rglob("lineage-manifest.json")):
            try:
                if mp.resolve() in excluded:
                    continue
            except OSError:
                pass
            loaded = txn.load_manifest(mp)
            if not loaded.usable:
                unusable.append(f"{mp.parent.name}:{loaded.state}")
                continue
            claim_paths[id(loaded.data)] = mp
            for key in _manifest_object_keys(loaded.data):
                other_owned.add(key)
                claims.setdefault(key, []).append(loaded.data)

    reasons: list[str] = []
    if own.state in (txn.M_UNREADABLE, txn.M_INVALID_SCHEMA, txn.M_DIGEST_MISMATCH):
        reasons.append("previous_manifest_" + own.state.lower())
    if legacy_problem:
        reasons.append(legacy_problem)
    if unusable:
        reasons.append("other_manifest_unusable")
    if remote_store.read_enabled() and remote_store.sync_blocked_reason():
        reasons.append("restore_incomplete")
    deletes_allowed = not reasons
    own_unknown = own.state in (txn.M_UNREADABLE, txn.M_INVALID_SCHEMA, txn.M_DIGEST_MISMATCH) or bool(legacy_problem)
    previous_objects = _manifest_object_keys(own.data) if own.usable else set()
    pending_prev = {(o.get("object_type"), o.get("technical_name")) for o in (own.data.get("pendingCleanup") or []) if isinstance(o, dict)} if own.usable else set()
    stale = (previous_objects | pending_prev) - current_objects      # lo que un cleanup DIFERIDO anterior dejó pendiente se retoma acá (no queda huérfano)
    retained_shared = sorted(k for k in stale if k in other_owned)
    deletable = sorted(k for k in stale if k not in other_owned and _pool_path(client_cache_dir, k).exists()) if deletes_allowed else []
    pending_next = sorted(k for k in stale if k not in other_owned and _pool_path(client_cache_dir, k).exists()) if not deletes_allowed else []
    if stale and not deletes_allowed:
        _say(f"\nLimpieza DIFERIDA (no se borra nada): {', '.join(reasons)}")
        if unusable:
            _say("  Manifiestos no utilizables: " + ", ".join(unusable))

    # observabilidad (sin bloqueo): contracción fuerte del conjunto de objetos
    observations: dict[str, Any] = {}
    if len(previous_objects) >= 4 and len(current_objects) * 2 < len(previous_objects):
        observations["contraction"] = {"previous": len(previous_objects), "current": len(current_objects)}
        _say(f"OBSERVACION: el modelo pasó de {len(previous_objects)} a {len(current_objects)} objetos (contracción > 50 %); revisá que sea un cambio real del Space.")

    # guardia de identidad (red de seguridad transitoria): no pisar un objeto de OTRO Space/tenant con contenido distinto
    tenant = _tenant_id(req.host)
    conflicts: dict[tuple[str, str], list[dict]] = {}
    for key in sorted(current_objects):
        path = _pool_path(client_cache_dir, key)
        if not path.exists():
            continue
        existing = txn.sha256_text_file(path)
        if existing == planned_sha[key]:
            continue
        foreign = [claim for claim in claims.get(key, [])
                   if str(claim.get("space") or "") != space or (str(claim.get("tenantId") or "") and tenant and str(claim.get("tenantId") or "") != tenant)]
        if foreign:
            conflicts[key] = foreign
    from tools.catalog import publication_replacement as replacement
    replace_token = replacement.valid_token(getattr(req, "replace_token", ""))
    displaced: dict[str, Any] | None = None
    if conflicts:
        analysis = replacement.analyze(client=req.client, client_dir=client_dir_name, root_type=exporter.root_type, root_object=exporter.root_object,
                                       target_space=space, target_tenant=tenant, conflicts=conflicts, planned_sha=planned_sha, claims=claims,
                                       claim_paths=claim_paths, unusable=unusable, catalog_root=catalog_root, client_cache_dir=client_cache_dir,
                                       current_objects=current_objects)
        base.replacement = analysis.as_dict()
        first = sorted(conflicts)[0]
        if not replace_token:
            return _safe_failure(req, base, finish, txn.FAILED_NO_CHANGE, "POOL_IDENTITY_CONFLICT",
                                 f"El objeto {first[0]}/{first[1]} ya está publicado desde otro Space/tenant con contenido distinto: no se modificó nada.",
                                 operation_id=op_id, stages=stages)
        if not analysis.safe or analysis.token != replace_token:
            return _safe_failure(req, base, finish, txn.FAILED_NO_CHANGE, "REPLACEMENT_PLAN_CHANGED",
                                 "El reemplazo confirmado ya no coincide con el estado actual (cambió la publicación anterior, el modelo o sus dependencias): no se modificó nada.",
                                 operation_id=op_id, stages=stages)
        displaced = analysis.displaced
        _say(f"REEMPLAZO CONFIRMADO: la publicación de {exporter.root_object} desde {displaced['space']} se reemplaza por la de {space} "
             f"({len(conflicts)} objeto(s) en conflicto; {sum(1 for c in analysis.conflicts if not c.exclusive)} compartido(s) con otras fichas del cliente).")
        # la publicación desplazada deja de reclamar objetos: lo que solo ella reclamaba y la nueva ya no incluye se limpia si es exclusivo del modelo
        displaced_ids = {id(c) for cs_ in conflicts.values() for c in cs_ if replacement._same_root(c, exporter.root_type, exporter.root_object)}
        other_owned = {k for k, cl in claims.items() if any(id(c) not in displaced_ids for c in cl)}
        extra = [k for k in analysis.displaced_only_exclusive if k not in other_owned and _pool_path(client_cache_dir, k).exists()]
        if deletes_allowed:
            deletable = sorted(set(deletable) | set(extra))
    elif replace_token:
        return _safe_failure(req, base, finish, txn.FAILED_NO_CHANGE, "REPLACEMENT_PLAN_CHANGED",
                             "El reemplazo confirmado ya no corresponde: no hay conflicto que reemplazar con el estado actual. No se modificó nada.",
                             operation_id=op_id, stages=stages)

    writes = [(key, _pool_path(client_cache_dir, key), planned[key]) for key in sorted(current_objects)
              if not (_pool_path(client_cache_dir, key).exists() and txn.sha256_text_file(_pool_path(client_cache_dir, key)) == planned_sha[key])]
    new_manifest = txn.seal_manifest({
        "schemaVersion": 3, "extractorVersion": EXTRACTOR_VERSION, "createdAt": txn.now_iso(), "operationId": op_id, "hostId": txn.host_id(),
        "client": req.client, "space": space, "tenantId": tenant, "rootObject": exporter.root_object, "rootType": exporter.root_type, "mode": req.mode.upper(),
        "requestedFeatures": sorted(exporter.requested_features), "effectiveFeatures": sorted(exporter.effective_features),
        "objects": [{**asdict(n), "sha256": planned_sha[(n.object_type, n.technical_name)]}
                    for n in sorted(exporter.nodes.values(), key=lambda n: (n.object_type, n.technical_name)) if (n.object_type, n.technical_name) in planned_sha],
        "edges": [asdict(e) for e in sorted(exporter.edges, key=lambda e: (e.source_type, e.source_name, e.relation, e.target_type, e.target_name))],
        "externalSources": sorted(exporter.external_sources),
        "taskChainScan": exporter.task_chain_scan,
        "dataflowProvenance": exporter.dataflow_provenance,
        "cleanup": {"deletedStaleObjects": len(deletable), "retainedSharedObjects": len(retained_shared)},
        **({"pendingCleanup": [{"object_type": t, "technical_name": n} for t, n in pending_next]} if pending_next else {}),
        **({"replaces": {"space": displaced["space"], "tenantId": displaced["tenant"], "manifest_sha256": displaced["manifest_sha256"]}} if displaced
           # trazabilidad: una republicación desde el MISMO Space conserva el reemplazo de origen que ya registra su manifiesto (no se pierde al regenerar)
           else ({"replaces": own.data["replaces"]} if own.usable and isinstance(own.data.get("replaces"), dict) and str(own.data.get("space") or "") == space else {})),
    })
    if exporter.root_type == "analytic-model":
        new_manifest = txn.seal_manifest({**{k: v for k, v in new_manifest.items() if k != "integrity"}, "analyticModel": exporter.root_object})
    same_manifest = displaced is None and own.usable and migrated_from is None and own.state == txn.M_OK and txn.semantic_signature(new_manifest) == txn.semantic_signature(own.data) and "integrity" in own.data
    write_manifest = not same_manifest
    pool_changed = bool(writes or deletable or write_manifest)
    ctx.pool_changed = pool_changed

    # ── 1b. persistencia remota: ¿hay que confirmarla? Antes de tocar nada se verifica que se PUEDA (un fallo de lectura/listado es un resultado explícito, no «sin huérfanos») ──
    client_catalog_dir = catalog_root / client_dir_name
    catalog_manifest = catalog_root / ".catalog_manifest.json"
    ledger_file = ledger_mod.ledger_path(catalog_root, client_dir_name)
    stage_names = tuple(txn.call_hook(hooks, "persisted_names", default=()) or ())
    stage_dir = txn.call_hook(hooks, "governed_client_dir", ctx)
    persisted = ("catalog_local", *stage_names)
    want_remote = bool(_remote_confirmation_required(remote_store) and remote_store.write_enabled())
    dirs = _remote_dirs(remote_store) if want_remote else {}
    markers = (catalog_manifest.name, ledger_file.name)
    prefix_keys: list[str] = []
    listing: dict[str, dict] = {}
    gap = _persistence_gap(req, txn, remote_store, catalog_root, csn_cache_root, client_dir_name, exporter.root_object, exporter.root_type)      # B2, revalidado bajo el candado
    if gap is not None:
        stages["persistence"] = "FAILED"
        return _safe_failure(req, base, finish, txn.FAILED_NO_CHANGE, gap[0], PERSISTENCE_GAP_MESSAGE.format(code=gap[0], detail=gap[1]), operation_id=op_id, stages=stages)
    if want_remote:
        prefix_keys = _client_prefix_keys(dirs, catalog_root, csn_cache_root, client_dir_name, stage_dir)
        pre = pr.preflight(remote_store, persisted, prefix_keys, probe=ledger_file)
        if not pre.ok:
            stages["remote"] = "FAILED"
            return _safe_failure(req, base, finish, txn.FAILED_NO_CHANGE, pre.code,
                                 "No se puede confirmar la publicación en Spaces (" + pre.code + "): no se modificó nada.", operation_id=op_id, stages=stages)
        listing = pre.listing
    elif _remote_confirmation_required(remote_store):
        stages["remote"] = "FAILED"
        return _safe_failure(req, base, finish, txn.FAILED_NO_CHANGE, "PERSISTENCE_NOT_AVAILABLE",
                             "La persistencia en Spaces no está disponible en este modo (solo lectura o sin autorizar): no se modificó nada.", operation_id=op_id, stages=stages)

    # ── 1c. ¿hay algo que hacer? Una republicación idéntica NO escribe nada (ni pool, ni Catálogo, ni assessments, ni bitácora) ──
    ledger_state, ledger = ledger_mod.load(catalog_root, client_dir_name)
    stage_work = True if pool_changed else bool(txn.call_hook(hooks, "needs_work", ctx, default=False))
    unit_now = ledger_mod.unit_files(catalog_root, csn_cache_root, client_dir_name, stage_dir) if (not pool_changed and not stage_work) else {}
    ledger_problems = (["ledger " + ledger_state] if ledger_state != ledger_mod.L_OK else ledger_mod.verify(ledger, unit_now)) if (not pool_changed and not stage_work) else ["pendiente"]
    verify_now = _verify_applied(txn, planned_sha, client_cache_dir, manifest_path, client_catalog_dir, require_flows=bool(req.generate_catalog and planned)) if (not pool_changed and not stage_work and not ledger_problems) else ["pendiente"]
    if not pool_changed and not stage_work and not ledger_problems and not verify_now:
        return _finish_no_change(req, exporter, base=base, txn=txn, op_id=op_id, stages=stages, planned=planned, client_cache_dir=client_cache_dir, manifest_path=manifest_path,
                                 client_dir_name=client_dir_name, ledger_file=ledger_file, deferred=(list(reasons) if ((stale and not deletes_allowed) or own_unknown) else []), observations=observations,
                                 want_remote=want_remote, remote_store=remote_store, pr=pr, markers=markers, unit_now=unit_now, listing=listing, dirs=dirs, persisted=persisted,
                                 diagnostics=diagnostics, finish=finish, retained_shared=retained_shared, space=space)
    changed = True

    # ── 2. journal + undo (la compuerta de lectores se cierra ANTES de tocar nada y se abre sólo con la versión confirmada o deshecha) ──
    journal = txn.Journal(catalog_root, op_id, {
        "operation_id": op_id, "mode": "publish", "client_dir": client_dir_name, "space": space, "root_object": exporter.root_object,
        "root_type": exporter.root_type, "catalog_root": str(catalog_root), "csn_cache_root": str(csn_cache_root), "host_id": txn.host_id(),
        "started_at": txn.now_iso(), "planned_writes": [f"{k[0]}/{k[1]}" for k, _, _ in writes], "planned_deletes": [f"{k[0]}/{k[1]}" for k in deletable],
        "touched_dirs": [str(client_cache_dir), str(client_catalog_dir), str(diag_dir), *([str(stage_dir)] if stage_dir else [])],
        **({"replaces": {"space": displaced["space"], "manifest": str(displaced["path"]), "manifest_sha256": displaced["manifest_sha256"]}} if displaced else {})})
    journal.update(txn.J_PLANNED)
    publication_gate.begin(op_id, client_dir_name, catalog_root)
    keep_closed = {"on": False}
    try:
        return _apply_unit(req, exporter, base=base, txn=txn, op_id=op_id, stages=stages, planned=planned, planned_sha=planned_sha, client_dir_name=client_dir_name,
                           catalog_root=catalog_root, csn_cache_root=csn_cache_root, client_cache_dir=client_cache_dir, remote_store=remote_store, hold=hold, finish=finish,
                           diagnostics=diagnostics, hooks=hooks, ctx=ctx, journal=journal, writes=writes, deletable=deletable, retained_shared=retained_shared, reasons=reasons,
                           stale=stale, deletes_allowed=deletes_allowed, own_unknown=own_unknown, previous_objects=previous_objects, observations=observations,
                           manifest_path=manifest_path, new_manifest=new_manifest, write_manifest=write_manifest, migrated_from=migrated_from, diag_dir=diag_dir,
                           displaced=displaced,
                           client_catalog_dir=client_catalog_dir, catalog_manifest=catalog_manifest, ledger_file=ledger_file, ledger=ledger, stage_dir=stage_dir, persisted=persisted,
                           want_remote=want_remote, dirs=dirs, markers=markers, prefix_keys=prefix_keys, listing=listing, keep_closed=keep_closed, atomic_io=atomic_io,
                           ledger_mod=ledger_mod, pr=pr, space=space, changed=changed, publication_gate=publication_gate)
    except BaseException as exc:                  # noqa: BLE001 — una caída (no una ``Exception`` controlada) deja la unidad a medias: la compuerta SIGUE cerrada hasta que la recuperación la resuelva
        if not isinstance(exc, Exception):
            keep_closed["on"] = True
        raise
    finally:
        if not keep_closed["on"]:
            publication_gate.end(op_id, catalog_root)


def _client_prefix_keys(dirs: dict[str, Path], catalog_root: Path, csn_cache_root: Path, client_dir: str, stage_dir: Path | None) -> list[str]:
    """Prefijos de claves remotas del cliente (pool, linaje, Catálogo, ledger, y la carpeta del cliente de la etapa)."""
    out: list[str] = []
    for folder in (csn_cache_root / client_dir, catalog_root / ".lineage_runs" / client_dir, catalog_root / client_dir):
        key = _key_of(dirs, folder)
        if key:
            out.append(key + "/")
    key = _key_of(dirs, catalog_root / ".publication_state" / f"{client_dir}.publication.json")
    if key:
        out.append(key)
    if stage_dir is not None:
        key = _key_of(dirs, Path(stage_dir))
        if key:
            out.append(key + "/")
    return out


def _finish_no_change(req, exporter, *, base, txn, op_id, stages, planned, client_cache_dir, manifest_path, client_dir_name, ledger_file, deferred, observations, want_remote, remote_store, pr,
                      markers, unit_now, listing, dirs, persisted, diagnostics, finish, retained_shared, space) -> "ExportResult":
    """Republicación idéntica: no se escribió NADA. Si hay persistencia remota se verifica (solo lectura salvo que Spaces estuviera atrasado) y se informa sin cambios."""
    durability = txn.DURABILITY_NOT_REQUESTED
    stages.update({"apply": "SKIPPED", "catalog": "SKIPPED", "assessment": "SKIPPED"})
    if want_remote:
        keyed = dict(unit_now)
        ledger_key = _key_of(dirs, ledger_file)
        if ledger_key and ledger_file.exists():
            keyed[ledger_key] = ledger_file
        outcome = pr.converge(remote_store, keyed, last=[k for k, p in keyed.items() if p.name in markers])
        if outcome.status != pr.CONFIRMED:
            stages["remote"] = "FAILED" if outcome.status == pr.FAILED else "PARTIAL"
            return _safe_failure(req, base, finish, txn.FAILED_NO_CHANGE, "PERSISTENCE_UNCONFIRMED",
                                 "La versión local ya es la publicada, pero no se pudo confirmar en Spaces. Reintentá (es idempotente).", operation_id=op_id, stages=stages)
        durability = txn.DURABILITY_REMOTE
        stages["remote"] = "OK"
    else:
        stages["remote"] = "SKIPPED"
        durability = txn.DURABILITY_LOCAL_BY_CONFIG                              # solo se llega acá en modo local (remote confirma o rechaza antes)
    files_by_type = {t: sum(1 for _ in (client_cache_dir / t).glob("*.json")) if (client_cache_dir / t).is_dir() else 0 for t in OBJECT_TYPES}
    base.ok, base.status, base.exit_code, base.outcome = True, txn.COMPLETED, 0, "NO_CHANGE"
    base.client, base.space, base.analytic_model = req.client, space, req.analytic_model
    base.root_object, base.root_type = exporter.root_object, exporter.root_type
    base.objects, base.edges, base.external_sources = len(exporter.nodes), len(exporter.edges), len(exporter.external_sources)
    base.exported_files, base.files_by_type = sum(files_by_type.values()), {k: v for k, v in files_by_type.items() if v}
    base.retained_shared = len(retained_shared)
    base.pool_dir, base.manifest_path, base.catalog_generated = client_cache_dir, manifest_path, False
    base.operation_id, base.durability, base.stages, base.observations, base.client_dir = op_id, durability, stages, observations, client_dir_name
    base.deferred_reasons = list(deferred)
    base.applied = {"added": [], "modified": [], "removed": [], "retained_shared": [f"{k[0]}/{k[1]}" for k in retained_shared], "changed": False}
    base.diagnostics = diagnostics.snapshot() if diagnostics.enabled else None
    if base.deferred_reasons:
        base.status, base.ok, base.error_code, base.exit_code = txn.COMMITTED_CLEANUP_DEFERRED, False, "CLEANUP_DEFERRED", 3
        base.message = "Sin cambios; quedan objetos obsoletos sin limpiar (no se pudo verificar la propiedad): no se borró nada."
    _say("\nREPUBLICACION SIN CAMBIOS: el Catálogo y los assessments ya reflejan exactamente esta extracción; no se escribió nada.")
    _say(f"ESTADO DE LA PUBLICACIÓN: {base.status}")
    _say("STATUS: SUCCESS" if base.status == txn.COMPLETED else f"STATUS: {base.status}")
    return finish(base)


def _apply_unit(req, exporter, *, base, txn, op_id, stages, planned, planned_sha, client_dir_name, catalog_root, csn_cache_root, client_cache_dir, remote_store, hold, finish,
                diagnostics, hooks, ctx, journal, writes, deletable, retained_shared, reasons, stale, deletes_allowed, own_unknown, previous_objects, observations, manifest_path,
                new_manifest, write_manifest, migrated_from, diag_dir, client_catalog_dir, catalog_manifest, ledger_file, ledger, stage_dir, persisted, want_remote, dirs, markers,
                prefix_keys, listing, keep_closed, atomic_io, ledger_mod, pr, space, changed, publication_gate, displaced=None) -> "ExportResult":
    undo = txn.UndoLog(txn.undo_dir(catalog_root, op_id))
    displaced_path: Path | None = Path(displaced["path"]) if displaced else None
    stage = "snapshot"
    catalog_generated = False
    stage_summary: dict[str, Any] = {}
    failures: list[dict] = []
    try:
        txn.fault("after_journal_planned")
        txn.call_hook(hooks, "before_apply", ctx)                                  # estado PREVIO del assessment (nada escrito todavía)
        for _key, path, _text in writes:
            undo.capture(path)
        for key in deletable:
            undo.capture(_pool_path(client_cache_dir, key))
        undo.capture(manifest_path)
        if migrated_from is not None:
            undo.capture(migrated_from)
        if displaced_path is not None:
            undo.capture(displaced_path)
        undo.capture(client_catalog_dir)
        undo.capture(catalog_manifest)
        undo.capture(ledger_file)
        for extra in txn.call_hook(hooks, "undo_paths", ctx, default=[]) or []:
            undo.capture(extra)
        undo.save()
        journal.update(txn.J_APPLYING)
        txn.fault("after_undo_snapshot")
        # ── 3. APPLY (atómico por archivo) → ETAPAS → VERIFY ──
        stage = "apply"
        for index, (key, path, text) in enumerate(writes):
            txn.fault("mid_pool_write", index=index, key=key)
            atomic_io.write_text(path, text)
        txn.fault("after_pool")
        for key in deletable:
            _pool_path(client_cache_dir, key).unlink(missing_ok=True)
        for child in sorted(client_cache_dir.iterdir()) if client_cache_dir.exists() else []:
            if child.is_dir():
                try:
                    child.rmdir()
                except OSError:
                    pass
        txn.fault("after_cleanup")
        txn.fault("before_manifest")
        if write_manifest:
            atomic_io.write_text(manifest_path, json.dumps(new_manifest, indent=2, ensure_ascii=False))
        txn.fault("after_manifest")
        if migrated_from is not None and migrated_from != manifest_path:
            migrated_from.unlink(missing_ok=True)
            try:
                migrated_from.parent.rmdir()
            except OSError:
                pass
        if displaced_path is not None and displaced_path != manifest_path:
            if txn.sha256_text_file(displaced_path) != displaced["manifest_sha256"]:      # revalidación final: nadie tocó la publicación desplazada desde el análisis
                raise RuntimeError("REPLACEMENT_PLAN_CHANGED: la publicación desplazada cambió durante la aplicación")
            displaced_path.unlink()
            txn.fault("after_displaced_removed")
        if req.generate_catalog:
            stage = "catalog"
            _say("\n==========================================")
            _say("REGENERANDO CATALOGO (acotado al cliente)")
            _say("==========================================")
            _say(publish_catalog_from_capture(csn_cache_root, catalog_root, client_dir_name, exporter.root_object,
                                              changed={n for (_t, n), _p, _x in writes} | {n for _t, n in deletable}, released={n for _t, n in {*stale, *deletable}},
                                              reactivate={exporter.root_object} if exporter.root_type == "analytic-model" else set()))      # D-LC-01: publicar el PROPIO modelo retirado lo reactiva
            catalog_generated = True
        txn.fault("after_catalog")
        if hooks is not None:
            stage = "assessment"
            _say("\n==========================================")
            _say("ASSESSMENT DEL CLIENTE (preparar → validar → escribir en local)")
            _say("==========================================")
            txn.call_hook(hooks, "after_catalog", ctx)                              # PREPARA en memoria; falla ⇒ se deshace la unidad entera
            txn.fault("after_assessment_prepare")
            stage_summary = txn.call_hook(hooks, "commit", ctx, default={}) or {}
            txn.fault("after_assessment_commit")
        stage = "verify"
        txn.fault("before_verify")
        problems = _verify_applied(txn, planned_sha, client_cache_dir, manifest_path, client_catalog_dir, require_flows=bool(req.generate_catalog and planned))
        problems += list(txn.call_hook(hooks, "verify", ctx, default=[]) or [])
        if problems:
            raise RuntimeError("VERIFY_FAILED: " + "; ".join(problems[:5]))
        stage = "ledger"
        unit = ledger_mod.unit_files(catalog_root, csn_cache_root, client_dir_name, stage_dir)
        new_ledger = ledger_mod.build(
            ledger, operation_id=op_id, activated_at=txn.now_iso(), client_dir=client_dir_name, space=space, root_object=exporter.root_object, root_type=exporter.root_type,
            extra={"manifest_sha256": txn.sha256_text_file(manifest_path), "objects": {f"{t}/{n}": planned_sha[(t, n)] for (t, n) in sorted(planned_sha)}, **stage_summary,
                   **({"replaced": {"space": displaced["space"], "tenant": displaced["tenant"], "manifest_sha256": displaced["manifest_sha256"]}} if displaced else {})},
            file_digests=ledger_mod.digests(unit),
            counts={"written": len(writes), "removed": len(deletable), "assessment": {k: len(v) for k, v in (stage_summary.get("assessment") or {}).items()}})
        ledger_mod.write(catalog_root, client_dir_name, new_ledger)
        txn.fault("after_ledger")
    except Exception as exc:                     # noqa: BLE001 — una caída real (BaseException) NO pasa por acá: la recupera el journal
        code = {"catalog": "CATALOG_GENERATION_FAILED", "verify": "VERIFY_FAILED", "assessment": "ASSESSMENT_FAILED", "ledger": "APPLY_FAILED"}.get(stage, "APPLY_FAILED")
        if stage == "catalog" and str(getattr(exc, "code", "")).startswith("RESULT_UNAVAILABLE"):
            code = "RESULT_UNAVAILABLE"                                                # VanHaus: resultado anterior no recuperable (exige una decisión)
        if stage == "catalog" and getattr(exc, "code", "") == "SOURCE_NOT_CAPTURED":
            code = "SOURCE_NOT_CAPTURED"                                               # mezclaría fuentes: se detuvo ANTES de solicitar el Catálogo
            _say(str(exc), file=sys.stderr)
        if stage == "assessment":
            code = str(getattr(exc, "code", "") or code)
            failures = list(getattr(exc, "failures", []) or [])
        # observabilidad: modelo y código de cada falla de la etapa (códigos estables del StageError; sin trazas ni datos sensibles)
        detail = "; ".join(f"{f.get('technical_name') or '?'}: {f.get('code') or '?'}" for f in failures[:5] if isinstance(f, dict))
        _say(f"ERROR: {code} - {type(exc).__name__}" + (f" ({detail})" if detail else ""), file=sys.stderr)
        stages.update({"apply": "FAILED", "catalog": "FAILED" if stage == "catalog" else "SKIPPED", "assessment": "FAILED" if stage == "assessment" else "SKIPPED"})
        residue = undo.restore()
        txn.call_hook(hooks, "after_rollback", ctx)
        if residue:
            keep_closed["on"] = True
            publication_gate.mark_uncertain(op_id, client_dir_name, catalog_root, "LOCAL_RESTORE_UNVERIFIED")
            return _safe_failure(req, base, finish, txn.RECOVERY_REQUIRED, "RECOVERY_REQUIRED",
                                 "La publicación falló y la restauración no pudo verificarse por completo: no se publica hasta resolverlo.", operation_id=op_id, stages=stages)
        journal.update(txn.J_ROLLED_BACK, error_code=code)
        shutil.rmtree(txn.undo_dir(catalog_root, op_id), ignore_errors=True)
        _say("Estado anterior RESTAURADO y verificado.")
        message = {"CATALOG_GENERATION_FAILED": "La extracción terminó, pero falló la regeneración del catálogo: se restauró el estado anterior.",
                   "RESULT_UNAVAILABLE": "Hay una solicitud anterior a VanHaus cuyo resultado no puede recuperarse: no se pidió otra ejecución y se restauró el estado anterior.",
                   "SOURCE_NOT_CAPTURED": f"{exc}. No se solicitó nada y se restauró el estado anterior.",
                   "VERIFY_FAILED": "La publicación falló y se restauró el estado anterior del Catálogo."}.get(code)
        return _safe_failure(req, base, finish, txn.ROLLED_BACK, code, message or "La publicación falló y se restauró el estado anterior del Catálogo.",
                             operation_id=op_id, stages=stages, failures=failures)
    stages.update({"apply": "OK", "catalog": "OK" if catalog_generated else "SKIPPED", "assessment": "OK" if hooks is not None else "SKIPPED"})

    # ── 4. confirmación DURABLE: la versión nueva NO es vigente hasta que Spaces la confirma (cuerpo + marcador al final). Hasta entonces la compuerta sigue cerrada ──
    unit = ledger_mod.unit_files(catalog_root, csn_cache_root, client_dir_name, stage_dir)
    removed_keys: dict[str, Path] = {}
    if want_remote:
        for gone in undo.removed_paths():
            k = _key_of(dirs, gone)
            if k:
                removed_keys[k] = gone
        ledger_key = _key_of(dirs, ledger_file)
        for k in pr.orphans(listing, prefix_keys, {*unit, *([ledger_key] if ledger_key else [])}):          # el marcador de activación es de la unidad: jamás es un «huérfano» a borrar
            p = _path_of(dirs, k)
            if p is not None and k not in removed_keys and len(removed_keys) < _MAX_REMOTE_DELETES:
                removed_keys[k] = p
        unit_keyed = {k: p for k, p in unit.items() if k.split("/", 1)[0] in persisted}
        if ledger_key:
            unit_keyed[ledger_key] = ledger_file                                    # el marcador de activación: se confirma el ÚLTIMO
    else:
        unit_keyed = {}
    journal.update(txn.J_COMMIT_UNCERTAIN if want_remote else txn.J_LOCAL_COMMITTED, changed=changed,
                   unit={"keyed": {k: str(p) for k, p in {**unit_keyed, **removed_keys}.items()}, "removed": sorted(removed_keys), "markers": list(markers), "persisted": list(persisted)})
    txn.fault("after_local_commit")
    durability = txn.DURABILITY_NOT_REQUESTED
    remote_note = ""
    if want_remote:
        txn.fault("before_remote")
        _say("\n==========================================")
        _say("PERSISTENCIA EN DIGITALOCEAN SPACES (confirmación durable)")
        _say("==========================================")
        base.storage_enabled = True
        from tools.catalog import publication_intent as pi
        outcome = None
        intent_failed = False
        try:                                                                        # B1: ANTES de escribir un solo objeto del cuerpo, la evidencia para recuperar desde Spaces (aunque se pierda el disco)
            pi.write(remote_store, catalog_root, client_dir_name, operation_id=op_id, previous_operation_id=(ledger.get("active") or {}).get("operation_id"),
                     created_at=txn.now_iso(), keyed=unit_keyed, removed=removed_keys, listing=listing, markers=markers)
        except Exception as exc:                                                    # noqa: BLE001 — el cuerpo remoto sigue intacto: se vuelve a la última versión confirmada
            _say(f"ERROR: no se pudo registrar la intención de la publicación en Spaces ({type(exc).__name__}): {exc}", file=sys.stderr)
            outcome = pr.RemoteOutcome(pr.FAILED, detail="intent")
            intent_failed = True
        txn.fault("after_intent")
        if outcome is None:
            try:
                outcome = pr.confirm(remote_store, persisted, markers, unit_keyed, removed_keys, ledger_file)
            except Exception:                                                       # noqa: BLE001 — una falla inesperada no decide nada: se resuelve verificando el remoto
                outcome = pr.RemoteOutcome(pr.UNCERTAIN, detail="confirmación interrumpida")
        txn.fault("after_remote")
        if outcome.status == pr.CONFIRMED:
            durability = txn.DURABILITY_REMOTE
            stages["remote"] = "OK"
            journal.update(txn.J_REMOTE_CONFIRMED, durability=durability, reconciled=outcome.reconciled)
            txn.fault("after_confirm_journal")
            txn.fault("before_intent_close")
            pi.close_if(remote_store, catalog_root, client_dir_name, op_id)         # confirmada: la evidencia ya no hace falta (si no se pudo retirar, la recuperación lo hace: idempotente)
            txn.fault("after_intent_close")
        elif outcome.status == pr.FAILED:
            # Se leyó el remoto y se verificó que NO refleja la versión: se mantiene la última versión confirmada (local y remoto vuelven a la previa).
            stages["remote"] = "FAILED"
            if hold is not None:
                hold.fail()
            residue = undo.restore()
            txn.call_hook(hooks, "after_rollback", ctx)
            if residue:
                keep_closed["on"] = True
                journal.update(txn.J_COMMIT_UNCERTAIN)
                publication_gate.mark_uncertain(op_id, client_dir_name, catalog_root, "LOCAL_RESTORE_UNVERIFIED")
                return _safe_failure(req, base, finish, txn.RECOVERY_REQUIRED, "RECOVERY_REQUIRED", "No se pudo restaurar la versión previa: no se publica hasta resolverlo.",
                                     operation_id=op_id, stages=stages)
            journal.update(txn.J_REMOTE_DIVERGED, local_restored=True)
            if intent_failed:                                                       # el cuerpo remoto no se tocó (la intención se registra antes): no hay nada que compensar
                back = pr.RemoteOutcome(pr.CONFIRMED)
            else:
                back = pr.converge(remote_store, {**unit_keyed, **removed_keys}, last=[k for k, p in unit_keyed.items() if p.name in markers])
            if back.status == pr.CONFIRMED:
                journal.update(txn.J_ROLLED_BACK, error_code="PERSISTENCE_FAILED")
                shutil.rmtree(txn.undo_dir(catalog_root, op_id), ignore_errors=True)
                pi.close_if(remote_store, catalog_root, client_dir_name, op_id)
                return _safe_failure(req, base, finish, txn.ROLLED_BACK, "PERSISTENCE_FAILED",
                                     "No se pudo confirmar la publicación en Spaces: se mantuvo la última versión confirmada.", operation_id=op_id, stages=stages)
            return _safe_failure(req, base, finish, txn.RECOVERY_REQUIRED, "PERSISTENCE_DIVERGED",
                                 "La versión previa quedó activa en local, pero Spaces todavía no la refleja: se reintenta; no se publica hasta resolverlo.", operation_id=op_id, stages=stages)
        else:
            # No se pudo leer/verificar el remoto: ni se confirma ni se deshace. Los lectores NO ven la versión nueva: la compuerta queda cerrada hasta resolverlo.
            stages["remote"] = "UNCERTAIN"
            keep_closed["on"] = True
            if hold is not None:
                hold.fail()
            journal.update(txn.J_COMMIT_UNCERTAIN, durability=txn.DURABILITY_UNCONFIRMED)
            publication_gate.mark_uncertain(op_id, client_dir_name, catalog_root, "PERSISTENCE_UNCERTAIN")
            return _safe_failure(req, base, finish, txn.RECOVERY_REQUIRED, "PERSISTENCE_UNCERTAIN",
                                 "No se pudo verificar en Spaces si la publicación quedó guardada: la lectura queda bloqueada hasta resolverlo.", operation_id=op_id, stages=stages)
    else:
        stages["remote"] = "SKIPPED"
        durability = txn.DURABILITY_LOCAL_BY_CONFIG                              # solo se llega acá en modo local (remote confirma o rechaza antes)
        journal.update(txn.J_LOCAL_COMMITTED, durability=durability)
    shutil.rmtree(txn.undo_dir(catalog_root, op_id), ignore_errors=True)
    txn.call_hook(hooks, "finished", ctx)                                           # cachés fuera ANTES de abrir la compuerta: los lectores ven SOLO la versión nueva

    # ── 5. resultado: SUCCESS ⇔ COMPLETED ──
    files_by_type = {t: sum(1 for _ in (client_cache_dir / t).glob("*.json")) if (client_cache_dir / t).is_dir() else 0 for t in OBJECT_TYPES}
    base.ok = False
    base.client, base.space, base.analytic_model = req.client, space, req.analytic_model
    base.root_object, base.root_type = exporter.root_object, exporter.root_type
    base.objects, base.edges, base.external_sources = len(exporter.nodes), len(exporter.edges), len(exporter.external_sources)
    base.exported_files, base.files_by_type = sum(files_by_type.values()), {k: v for k, v in files_by_type.items() if v}
    base.deleted_stale, base.retained_shared = len(deletable), len(retained_shared)
    base.pool_dir, base.manifest_path, base.catalog_generated = client_cache_dir, manifest_path, catalog_generated
    base.operation_id, base.durability, base.stages, base.observations, base.client_dir, base.outcome = op_id, durability, stages, observations, client_dir_name, "CHANGED"
    base.deferred_reasons = list(reasons) if ((stale and not deletes_allowed) or own_unknown) else []
    base.applied = {"added": [f"{k[0]}/{k[1]}" for k, _, _ in writes if k not in previous_objects],
                    "modified": [f"{k[0]}/{k[1]}" for k, _, _ in writes if k in previous_objects],
                    "removed": [f"{k[0]}/{k[1]}" for k in deletable], "retained_shared": [f"{k[0]}/{k[1]}" for k in retained_shared], "changed": changed,
                    "remote_removed": sorted(removed_keys), **stage_summary}
    base.diagnostics = diagnostics.snapshot() if diagnostics.enabled else None
    if base.deferred_reasons:
        base.status, base.error_code, base.exit_code = txn.COMMITTED_CLEANUP_DEFERRED, "CLEANUP_DEFERRED", 3
        base.message = "Publicado, pero no se limpiaron objetos obsoletos (no se pudo verificar la propiedad): no se borró nada."
    else:
        base.status, base.ok, base.exit_code = txn.COMPLETED, True, 0
    _say("\nEXTRACCION DE LINAJE FINALIZADA")
    _say(f"Cliente: {req.client}")
    _say(f"Space: {space}")
    _say(f"Objeto raíz: {exporter.root_object}")
    _say(f"Tipo raíz: {exporter.root_type}")
    _say(f"Objetos incluidos: {len(exporter.nodes)}")
    _say(f"Obsoletos eliminados: {len(deletable)}")
    _say(f"Compartidos retenidos: {len(retained_shared)}")
    _say(f"Catálogo materializado: {'SI' if catalog_generated else 'NO'}")
    _say(f"Persistencia canónica: {'OK' if durability == txn.DURABILITY_REMOTE else 'NO CONFIRMADA (' + durability + ')'}")
    _say(f"ESTADO DE LA PUBLICACIÓN: {base.status}")
    _say("STATUS: SUCCESS" if base.status == txn.COMPLETED else f"STATUS: {base.status}")
    return finish(base)


_MAX_REMOTE_DELETES = 500                  # tope de borrados remotos por publicación (red de seguridad: un error de cálculo no puede vaciar el bucket)


def _verify_applied(txn, planned_sha: dict, client_cache_dir: Path, manifest_path: Path, client_catalog_dir: Path, *, require_flows: bool) -> list[str]:
    problems: list[str] = []
    for key, sha in planned_sha.items():
        path = _pool_path(client_cache_dir, key)
        if not path.is_file() or txn.sha256_text_file(path) != sha:
            problems.append(f"objeto {key[0]}/{key[1]}")
    loaded = txn.load_manifest(manifest_path)
    if not loaded.usable:
        problems.append(f"manifiesto {loaded.state}")
    else:
        for obj in loaded.data.get("objects") or []:
            sha = obj.get("sha256")
            key = (obj.get("object_type"), obj.get("technical_name"))
            if sha and key in planned_sha and planned_sha[key] != sha:
                problems.append(f"manifiesto≠pool {key[0]}/{key[1]}")
    if require_flows and not any(client_catalog_dir.rglob("flujo_*.md")):
        problems.append("catálogo sin flujos")
    return problems



def run_export(req: ExportRequest) -> ExportResult:
    """Run one extraction without reading argv or exiting the process.

    The caller owns business orchestration. In particular, alternate output roots
    can be used for ephemeral assessments, while canonical roots can be used for
    governed publication. ``generate_catalog`` is an explicit orchestration decision. PUBLISH always runs the transactional unit (``_publish_safe``);
    whether it must be confirmed in Spaces follows the persistence mode, never a per-call flag.
    """
    started_at = time.perf_counter()
    safe_flag = {"on": False}

    def finish(result: ExportResult) -> ExportResult:
        result.duration_s = round(time.perf_counter() - started_at, 1)
        if safe_flag["on"] and not result.ok and not result.status:
            result.status = "FAILED_NO_CHANGE"          # publicación segura: una falla previa a APPLY no modificó nada
        return result

    list_spaces_only = req.space.strip().lower() == SPACE_LIST_SENTINEL
    root_object = (
        ""
        if list_spaces_only
        else (req.root_object or req.analytic_model or "").strip()
    )

    if not list_spaces_only and req.root_object and req.analytic_model:
        msg = "ROOT_ARGUMENT_CONFLICT - Use root_object o analytic_model, no ambos."
        _say(f"ERROR: {msg}")
        return finish(ExportResult(ok=False, error_code="ROOT_ARGUMENT_CONFLICT", message=msg, client=req.client, space=req.space, exit_code=2))
    if not list_spaces_only and not root_object:
        msg = "ROOT_OBJECT_REQUIRED - Debe informarse root_object/analytic_model."
        _say(f"ERROR: {msg}")
        return finish(ExportResult(ok=False, error_code="INVALID_PARAMETER", message=msg, client=req.client, space=req.space, exit_code=2))
    if req.mode not in {"assessment", "publish"}:
        msg = f"INVALID_MODE - Modo no soportado: {req.mode}"
        _say(f"ERROR: {msg}")
        return finish(ExportResult(ok=False, error_code="INVALID_PARAMETER", message=msg, client=req.client, space=req.space, exit_code=2))

    legacy_root = bool(req.analytic_model)
    base = ExportResult(
        ok=False, client=req.client, space=req.space,
        analytic_model=req.analytic_model, root_object=root_object,
        root_type=req.root_type or ("analytic-model" if legacy_root else None),
        mode=req.mode,
    )

    project_root = Path(__file__).resolve().parents[2]
    try:
        launcher = resolve_datasphere_cli_launcher(project_root)
    except DatasphereCliError as exc:
        _say(f"ERROR: {exc}", file=sys.stderr)
        base.error_code = "DATASPHERE_CLI_UNAVAILABLE"
        base.message = str(exc)
        base.exit_code = 2
        return finish(base)

    diagnostics = ExtractionDiagnostics(req.diagnostics)

    if list_spaces_only:
        with tempfile.TemporaryDirectory(prefix="dsp-space-discovery-") as tmp:
            cli = DatasphereCli(
                host=req.host,
                client_id=req.client_id,
                client_secret=req.client_secret,
                token_url=req.token_url,
                work_dir=Path(tmp),
                diagnostics=diagnostics,
                launcher=launcher,
            )
            try:
                _say("\n==========================================")
                _say("PRECHECK DE CONEXION Y AUTORIZACION")
                _say("==========================================")
                cli.oauth_preflight()

                _say("\nLogging in to SAP Datasphere...")
                cli.login()
                _say("Login OK")

                spaces = cli.list_spaces()

                _say("\n==========================================")
                _say("SPACE IDs DISPONIBLES")
                _say("==========================================")
                for space_id in spaces:
                    _say(f"  {space_id}")
                _say("------------------------------------------")
                _say(f"Total: {len(spaces)}")
                _say("==========================================")

                base.ok = True
                base.message = f"{len(spaces)} Space IDs disponibles."
                base.exit_code = 0
                if diagnostics.enabled:
                    base.diagnostics = diagnostics.snapshot()
                return finish(base)

            except DatasphereCliError as exc:
                _say(f"ERROR: {exc}")
                base.error_code = classify_error(str(exc))
                base.message = str(exc)
                base.exit_code = 1
                if diagnostics.enabled:
                    base.diagnostics = diagnostics.snapshot()
                return finish(base)

    catalog_root = Path(
        req.catalog_root or os.getenv("DANWOR_CATALOG_DIR") or (project_root / "catalog_local")
    ).resolve()
    csn_cache_root = Path(
        req.csn_cache_dir or os.getenv("DANWOR_CATALOG_CSN_CACHE") or (catalog_root / ".csn_cache")
    ).resolve()

    client_dir_name = _safe_path_component(req.client)
    if not client_dir_name:
        _say("ERROR: --client cannot be empty", file=sys.stderr)
        base.error_code = "INVALID_PARAMETER"
        base.message = "client cannot be empty"
        base.exit_code = 2
        return finish(base)

    safe = req.mode == "publish"                       # PUBLISH = siempre la unidad transaccional; el resto del flujo es solo el modo ASSESSMENT (destino efímero)
    safe_flag["on"] = safe
    if safe:                                          # un cliente es UNA identidad aunque se escriba con otra capitalización (P1): se reusa el directorio existente o se rechaza el conflicto
        txn = _txn()
        try:
            client_dir_name = txn.canonical_client_dir(client_dir_name, txn.existing_client_dirs(catalog_root, csn_cache_root))
        except txn.ClientKeyConflict as exc:
            _say("ERROR: CLIENT_KEY_CONFLICT - el Catálogo tiene más de una variante del cliente: " + ", ".join(exc.variants), file=sys.stderr)
            base.error_code, base.message, base.exit_code = "CLIENT_KEY_CONFLICT", "CLIENT_KEY_CONFLICT", 1
            base.failures = [{"kind": "client_key", "object_type": "", "technical_name": v, "code": "CASE_VARIANT"} for v in exc.variants]
            return finish(base)
    base.client_dir = client_dir_name
    if safe:                                          # B2: sin persistencia efectiva para lo que se va a escribir, ni se empieza (antes de conectar con Datasphere)
        from core import publication_gate as _gate, remote_store as _rs
        try:
            gap = _persistence_gap(req, _txn(), _rs, catalog_root, csn_cache_root, client_dir_name, root_object, req.root_type)
        except (_gate.PublicationInProgress, _gate.PublicationBlocked):
            gap = None                                # hay una publicación activándose o en verificación: la validación definitiva la repite, bajo el candado, esta misma operación
        if gap is not None:
            _say(f"ERROR: {gap[0]} - {gap[1]}", file=sys.stderr)
            base.error_code, base.message, base.exit_code = gap[0], PERSISTENCE_GAP_MESSAGE.format(code=gap[0], detail=gap[1]), 1
            base.status, base.stages = "FAILED_NO_CHANGE", {"persistence": "FAILED"}
            return finish(base)

    client_cache_dir = csn_cache_root / client_dir_name
    _say("Extraction integration:")
    _say(f"  Client:       {req.client}")
    _say(f"  Mode:         {req.mode.upper()}")
    _say(f"  Catalog root: {catalog_root}")
    _say(f"  CSN cache:    {csn_cache_root}")
    _say(f"  Client pool:  {client_cache_dir}")

    try:
        requested_features = _parse_features(req.features_requested)
    except DatasphereCliError as exc:
        _say(f"ERROR: {exc}")
        base.error_code = classify_error(str(exc))
        base.message = str(exc)
        base.exit_code = 2
        return finish(base)

    with tempfile.TemporaryDirectory(prefix="dsp-lineage-") as tmp:
        cli = DatasphereCli(
            host=req.host, client_id=req.client_id, client_secret=req.client_secret,
            token_url=req.token_url, work_dir=Path(tmp), diagnostics=diagnostics,
            launcher=launcher,
        )
        try:
            _say("\n==========================================")
            _say("PRECHECK DE CONEXION Y AUTORIZACION")
            _say("==========================================")
            cli.oauth_preflight()
            _say("\nLogging in to SAP Datasphere...")
            cli.login()
            _say("Login OK")

            cli.authorization_preflight(req.space)
            _say("\nPrechecks OK. Iniciando export de linaje...")

            exporter = LineageExporter(
                cli=cli,
                space=req.space,
                analytic_model=root_object if legacy_root else None,
                root_object=None if legacy_root else root_object,
                output_dir=client_cache_dir,
                requested_features=requested_features,
                root_type=req.root_type or ("analytic-model" if legacy_root else None),
                mode=req.mode,
                allowed_root_types=req.allowed_root_types,
                diagnostics=diagnostics,
            )
            exported_pool = exporter.extract() if safe else exporter.run()
        except RootTypeConstraintError as exc:
            _say(f"ERROR: {exc}")
            base.error_code = "ROOT_TYPE_CONSTRAINT_FAILED"
            base.message = str(exc)
            base.exit_code = 1
            if 'exporter' in locals():
                base.root_type = exporter.root_type
                base.requested_features = sorted(exporter.requested_features)
                base.effective_features = sorted(exporter.effective_features)
            if diagnostics.enabled:
                base.diagnostics = diagnostics.snapshot()
            return finish(base)
        except DatasphereCliError as exc:
            _say(f"ERROR: {exc}")
            base.error_code = classify_error(str(exc))
            if safe and base.error_code in ("ROOT_OBJECT_NOT_FOUND", "AMBIGUOUS_ROOT_OBJECT_TYPE") and "exporter" in locals() and exporter.failures:
                base.error_code = "EXTRACTION_INCOMPLETE"             # el «no existe» es consecuencia de un listado fallido, no del Space
                base.failures = list(exporter.failures)
            base.message = str(exc)
            base.exit_code = 1
            if diagnostics.enabled:
                base.diagnostics = diagnostics.snapshot()
            return finish(base)

    if safe:
        return _publish_safe(req, exporter, base=base, client_dir_name=client_dir_name, catalog_root=catalog_root, csn_cache_root=csn_cache_root,
                             client_cache_dir=client_cache_dir, diagnostics=diagnostics, finish=finish)

    assert exporter.root_type
    base.root_type = exporter.root_type
    base.requested_features = sorted(exporter.requested_features)
    base.effective_features = sorted(exporter.effective_features)

    diagnostics_dir = _canonical_run_dir(
        catalog_root, client_dir_name, req.space, exporter.root_type, exporter.root_object
    )
    manifest_path = diagnostics_dir / "lineage-manifest.json"
    previous_manifest, migrated_from = _load_previous_manifest_with_migration_candidates(
        catalog_root=catalog_root,
        client_dir_name=client_dir_name,
        space=req.space,
        root_type=exporter.root_type,
        root_object=exporter.root_object,
        canonical_manifest_path=manifest_path,
    )

    current_objects = {
        (node.object_type, node.technical_name)
        for node in exporter.nodes.values()
        if node.object_type in OBJECT_TYPES
    }
    client_runs_root = catalog_root / ".lineage_runs" / client_dir_name
    excluded = [manifest_path]
    if migrated_from:
        excluded.append(migrated_from)
    other_owned_objects = _other_manifest_ownership(client_runs_root, excluded)
    deleted_stale, retained_shared = _cleanup_stale_owned_objects(
        client_cache_dir=client_cache_dir,
        previous_manifest=previous_manifest,
        current_objects=current_objects,
        other_owned_objects=other_owned_objects,
    )

    _write_manifest_v2(
        path=manifest_path,
        client=req.client,
        space=req.space,
        exporter=exporter,
        mode=req.mode,
        deleted_stale=deleted_stale,
        retained_shared=retained_shared,
    )

    if migrated_from and migrated_from != manifest_path:
        try:
            migrated_from.unlink()
            try:
                migrated_from.parent.rmdir()
            except OSError:
                pass
            _say(f"Manifest V1 migrado: {migrated_from}")
        except OSError as exc:
            _say(f"WARN no se pudo retirar manifest V1: {exc}")

    files_by_type = {
        t: sum(1 for _ in (client_cache_dir / t).glob("*.json"))
        if (client_cache_dir / t).is_dir() else 0
        for t in OBJECT_TYPES
    }
    result = ExportResult(
        ok=True, client=req.client, space=req.space, analytic_model=req.analytic_model,
        root_object=exporter.root_object, root_type=exporter.root_type, mode=req.mode,
        requested_features=sorted(exporter.requested_features),
        effective_features=sorted(exporter.effective_features),
        objects=len(exporter.nodes), edges=len(exporter.edges),
        external_sources=len(exporter.external_sources),
        exported_files=sum(files_by_type.values()),
        files_by_type={k: v for k, v in files_by_type.items() if v},
        deleted_stale=deleted_stale, retained_shared=retained_shared,
        pool_dir=exported_pool, manifest_path=manifest_path,
        diagnostics=diagnostics.snapshot() if diagnostics.enabled else None,
    )

    if req.generate_catalog:
        _say("\n==========================================")
        _say("REGENERANDO CATALOGO EXISTENTE")
        _say("==========================================")
        try:
            own = {n.technical_name for n in exporter.nodes.values()}
            summary = publish_catalog_from_capture(csn_cache_root, catalog_root, client_dir_name, exporter.root_object, changed=own, released=set())
            _say(summary)
            result.catalog_generated = True
        except Exception as exc:
            _say(f"ERROR: CATALOG_GENERATION_FAILED - {exc}", file=sys.stderr)
            result.ok = False
            result.error_code = "CATALOG_GENERATION_FAILED"
            result.message = f"{type(exc).__name__}: {exc}"
            result.exit_code = 1
            return finish(result)
    elif req.mode == "assessment":
        _say("\nCatálogo: SKIP - modo ASSESSMENT.")
    else:
        _say("\nCatálogo: SKIP - deshabilitado por el orquestador.")

    _say("\nEXTRACCION DE LINAJE FINALIZADA")
    _say(f"Cliente: {req.client}")
    _say(f"Space: {req.space}")
    _say(f"Objeto raíz: {exporter.root_object}")
    _say(f"Tipo raíz: {exporter.root_type}")
    _say(f"Objetos incluidos: {len(exporter.nodes)}")
    _say(f"Relaciones: {len(exporter.edges)}")
    _say(f"Fuentes externas: {len(exporter.external_sources)}")
    _say(f"Obsoletos eliminados: {deleted_stale}")
    _say(f"Compartidos retenidos: {retained_shared}")
    _say(f"Pool CSN: {exported_pool}")
    _say(f"Manifest diagnóstico: {manifest_path}")
    _say("Publicación en catálogo: NO")
    _say(f"Total Runtime: {format_runtime(time.perf_counter() - started_at)}")      # duración MEDIDA por el backend (reloj monotónico), solo la extracción
    _say("STATUS: SUCCESS")
    return finish(result)

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Export SAP Datasphere upstream lineage into the Danwor evidence/catalog pool."
    )
    parser.add_argument("--host", required=True)
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--client-secret", required=True)
    parser.add_argument("--token-url", required=True)
    parser.add_argument("--space", required=True)
    roots = parser.add_mutually_exclusive_group(required=False)
    roots.add_argument("--root-object", help="Technical name of AM, View, Local Table or Remote Table.")
    roots.add_argument("--analytic-model", help="DEPRECATED alias for --root-object (Analytic Model).")
    parser.add_argument(
        "--features",
        default=",".join(FEATURES),
        help="Comma-separated acquisition families. Default: all.",
    )
    parser.add_argument(
        "--mode",
        choices=("assessment", "publish"),
        default="assessment",
        help="Orchestration intent. Default: assessment.",
    )
    parser.add_argument("--client", required=True, help="Cliente de catálogo/evidencia (ej. Pampa).")
    parser.add_argument("--catalog-root", default=None)
    parser.add_argument("--csn-cache-dir", default=None)
    parser.add_argument(
        "--no-generate-catalog",
        action="store_true",
        help="Compatibility override: never run generate_catalog even in publish mode.",
    )
    return parser.parse_args(argv)


def _resolve_cli_paths(args: argparse.Namespace, project_root: Path) -> tuple[Path, Path, bool]:
    """Return (catalog_root, csn_cache_root, ephemeral_destination)."""
    if args.mode == "assessment" and not args.catalog_root and not args.csn_cache_dir:
        # Standalone safe default. The web assessment orchestrator can (and should)
        # pass its own alternate roots. We intentionally do not use TemporaryDirectory
        # because downstream assessment may need the files after this process returns.
        base = Path(tempfile.mkdtemp(prefix="dsp-assessment-evidence-"))
        return base / "catalog_local", base / "catalog_local" / ".csn_cache", True

    catalog_root = Path(
        args.catalog_root
        or os.getenv("DANWOR_CATALOG_DIR")
        or (project_root / "catalog_local")
    ).resolve()
    csn_cache_root = Path(
        args.csn_cache_dir
        or os.getenv("DANWOR_CATALOG_CSN_CACHE")
        or (catalog_root / ".csn_cache")
    ).resolve()
    return catalog_root, csn_cache_root, args.mode == "assessment"


def main(argv: list[str] | None = None) -> int:
    """CLI adapter over the same run_export() contract used by the web app."""
    args = parse_args(argv)
    root_object = (args.root_object or args.analytic_model or "").strip()
    legacy_root = bool(args.analytic_model)
    project_root = Path(__file__).resolve().parents[2]
    catalog_root, csn_cache_root, ephemeral_destination = _resolve_cli_paths(args, project_root)

    if legacy_root:
        _say("WARN: --analytic-model está deprecated; use --root-object en nuevas integraciones.")
    _say(f"Destination policy: {'EPHEMERAL' if ephemeral_destination else 'CANONICAL'}")

    result = run_export(ExportRequest(
        host=args.host,
        client_id=args.client_id,
        client_secret=args.client_secret,
        token_url=args.token_url,
        space=args.space,
        analytic_model=root_object if legacy_root else "",
        root_object="" if legacy_root else root_object,
        client=args.client,
        catalog_root=catalog_root,
        csn_cache_dir=csn_cache_root,
        generate_catalog=(args.mode == "publish" and not args.no_generate_catalog),
        features_requested=args.features,
        mode=args.mode,
    ))
    return 0 if result.ok else (result.exit_code or 1)


if __name__ == "__main__":
    raise SystemExit(main())
