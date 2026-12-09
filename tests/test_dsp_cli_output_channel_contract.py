"""Contrato del canal de datos con el Datasphere CLI REAL (``--output``), sin credenciales ni red externa.

Ejecuta el ``@sap/datasphere-cli`` instalado (``npm ci``, versión del lockfile) contra un «tenant» FALSO en 127.0.0.1 que sirve un documento de
descubrimiento con la forma real (subconjunto solo-esquema de ``objects analytic-models list/read``: ``fixtures/datasphere_cli_discovery_min.json``).
Acredita el COMPORTAMIENTO EFECTIVO (no solo que exista ``OPTION_OUTPUT``):

  * el resultado llega por el archivo ``--output`` (JSON estricto) y el stdout NO contiene datos;
  * con el tenant «por delante» el CLI escribe «Your local CLI installation is outdated» por stdout (la causa raíz de producción): el stdout
    deja de ser JSON puro y, aun así, ``_run(expect_json=True)`` devuelve los datos y registra el aviso por código;
  * el aviso de propiedades deprecadas (header del servidor) sale DESPUÉS del resultado y no lo afecta;
  * un HTTP 401/403 real sigue clasificándose como autenticación/autorización por ``authorization_preflight``.

Si cambia la versión del CLI y el comportamiento de ``--output`` o de los avisos, ESTOS tests fallan en la CI (que instala desde el lockfile).
Se omite si no hay Node ni el CLI instalados."""
from __future__ import annotations

import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from tools.catalog import DSP_CLI_Export_Lineage as dsp

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "node_modules" / "@sap" / "datasphere-cli" / "terminal.js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None or not ENTRY.is_file(), reason="requiere Node y el CLI instalado (npm ci)")

DOC = (Path(__file__).parent / "fixtures" / "datasphere_cli_discovery_min.json").read_text(encoding="utf-8")
CLI_VERSION = json.loads((ROOT / "node_modules" / "@sap" / "datasphere-cli" / "package.json").read_text(encoding="utf-8"))["version"] if ENTRY.is_file() else "0"
PAYLOAD = [{"technicalName": "AM_CONTRACT", "label": "Índice · niño"}]
LIST_ARGS = ["objects", "analytic-models", "list", "--space", "CALIDAD", "--top", "1"]
SYNTHETIC_SECRET = "CONTRACT-SYNTHETIC-NOT-A-REAL-SECRET"


class _Tenant(BaseHTTPRequestHandler):
    cfg: dict = {}

    def _send(self, status, body, headers=None):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._send(200, {"access_token": "FAKE-AT", "token_type": "bearer", "expires_in": 3600})

    def do_GET(self):
        cfg = type(self).cfg
        if self.path.startswith("/dwaas-core/api/v1/discovery"):
            self._send(200, DOC.replace("__DOC_VERSION__", cfg["doc_version"]).encode("utf-8"))
        elif "/analyticmodels" in self.path:
            status = cfg.get("list_status", 200)
            headers = {}
            if cfg.get("deprecated_header"):
                headers["x-dsp-api-deprecated-properties"] = json.dumps([{"name": "legacyField", "deprecatedWithWave": "2026.20"}])
            self._send(status, PAYLOAD if status == 200 else {"details": {"message": "denied"}}, headers)
        else:
            self._send(404, {})

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        pass


@pytest.fixture
def tenant():
    started = []

    def start(**cfg):
        handler = type("T", (_Tenant,), {"cfg": {"doc_version": CLI_VERSION, **cfg}})
        server = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        started.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}"

    yield start
    for server in started:
        server.shutdown()


def logged_in_cli(tmp_path, url):
    cli = dsp.DatasphereCli(host=url + "/", client_id="sb-contract", client_secret=SYNTHETIC_SECRET, token_url=url + "/oauth/token",
                            work_dir=tmp_path, isolated_profile=True)         # perfil efímero: nunca toca ~/.@sap
    cli.login(use_secrets_file=True)
    return cli


def test_output_file_carries_the_data_and_stdout_carries_none(tmp_path, tenant):
    cli = logged_in_cli(tmp_path, tenant())
    out = tmp_path / "manual" / "result.json"
    out.parent.mkdir()
    proc, _ = cli._invoke_cli([*LIST_ARGS, "--output", str(out)])
    assert proc.returncode == 0
    assert json.loads(out.read_text(encoding="utf-8")) == PAYLOAD                    # JSON estricto y UTF-8 íntegro (Í/·/ñ)
    assert "AM_CONTRACT" not in (proc.stdout or "")                                   # el stdout no es un canal de datos
    assert cli._run(LIST_ARGS, expect_json=True) == PAYLOAD
    assert cli.cli_notices == {} and cli.cli_unknown_stdout_lines == 0
    assert not list((tmp_path / "cli-output").iterdir())


def test_outdated_cli_notice_reproduces_the_production_stdout_and_no_longer_breaks_the_read(tmp_path, tenant):
    """Reproducción del incidente: tenant con ``x-document-version`` MAYOR que el CLI ⇒ aviso por stdout antes del JSON."""
    cli = logged_in_cli(tmp_path, tenant(doc_version="2099.1.0"))
    raw, _ = cli._invoke_cli(LIST_ARGS)                                               # modo STDOUT (lo que parseaba el wrapper anterior)
    assert raw.returncode == 0
    first, _, rest = raw.stdout.partition("\n")
    assert first == "Your local CLI installation is outdated. Run 'npm install @sap/datasphere-cli@latest [-g]' to update"
    assert json.loads(rest) == PAYLOAD                                                # el JSON está, pero NO es el stdout completo
    with pytest.raises(json.JSONDecodeError):
        json.loads(raw.stdout)                                                        # ⇒ el parser estricto sobre stdout fallaba
    assert cli._run(LIST_ARGS, expect_json=True) == PAYLOAD                           # ⇒ con --output, no
    assert cli.cli_notices == {"CLI_OUTDATED": 1} and cli.cli_unknown_stdout_lines == 0
    cli.authorization_preflight("CALIDAD")                                            # el preflight de autorización ya no falla por el aviso


def test_deprecated_properties_notice_follows_the_result_and_is_recorded(tmp_path, tenant):
    cli = logged_in_cli(tmp_path, tenant(deprecated_header=True))
    raw, _ = cli._invoke_cli(LIST_ARGS)
    lines = raw.stdout.splitlines()
    assert json.loads("\n".join(lines[: next(i for i, l in enumerate(lines) if l.startswith("WARNING"))])) == PAYLOAD    # aviso DESPUÉS del JSON
    assert cli._run(LIST_ARGS, expect_json=True) == PAYLOAD
    assert cli.cli_notices == {"DEPRECATED_PROPERTIES": 1} and cli.cli_unknown_stdout_lines == 0       # multilínea: sin «desconocidas»


@pytest.mark.parametrize("status", [401, 403, 500])
def test_real_http_errors_stay_command_failures_and_never_become_output_errors(tmp_path, tenant, status):
    """Hallazgo del contrato: SIN ``--verbose`` el CLI real NO expone el código HTTP (solo «Failed to <descripción del comando>»), de modo que
    un 401/403 real llega al preflight como fallo del COMANDO (exit != 0) con la etiqueta histórica ``PRECHECK_AUTH_ERROR`` (``SPACE_ACCESS_FAILED``,
    cuyo mensaje manda a revisar credenciales/permisos: correcto para este caso). Lo que se garantiza acá: sigue siendo un fallo del comando
    —no de interpretación—, no hay archivo de resultado aceptado y no quedan temporales. El 401/403 explícito (con --verbose o texto axios)
    se cubre en ``test_dsp_cli_output_channel.py``."""
    cli = logged_in_cli(tmp_path, tenant(list_status=status))
    raw, _ = cli._invoke_cli(LIST_ARGS)
    assert raw.returncode != 0 and "AM_CONTRACT" not in raw.stdout
    with pytest.raises(dsp.DatasphereCliError) as info:
        cli.authorization_preflight("CALIDAD")
    assert not isinstance(info.value, dsp.DatasphereCliOutputError)
    assert str(info.value).startswith("PRECHECK_AUTH_")
    assert dsp.classify_error(str(info.value)) in {"SPACE_ACCESS_FAILED", "INSUFFICIENT_DATASPHERE_PRIVILEGES", "AUTHENTICATION_FAILED"}
    assert SYNTHETIC_SECRET not in str(info.value)
    assert not list((tmp_path / "cli-output").iterdir())                              # limpieza también ante exit != 0
