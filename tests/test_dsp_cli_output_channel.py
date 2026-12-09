"""Canal de DATOS separado del de DIAGNÓSTICO en ``DatasphereCli._run(expect_json=True)`` (hotfix de adquisición).

Causa raíz acreditada en producción (Hub/DO, Node v22.23.5, @sap/datasphere-cli 2026.20.0, @sap/cli-core 2026.19.0, tenant Biogénesis QA,
Space CALIDAD): el CLI terminó con exit 0 y escribió por STDOUT un aviso informativo («Your local CLI installation is outdated…») ANTES
del documento JSON; el parser estricto del wrapper rechazaba el stdout completo y ``authorization_preflight`` lo reetiquetaba como
``PRECHECK_AUTH_ERROR``/``SPACE_ACCESS_FAILED`` (un problema de interpretación presentado como de permisos).

Contrato implementado: con ``expect_json`` el resultado se lee del archivo ``--output`` (opción nativa del CLI, exclusivo por invocación);
el stdout es solo diagnóstico (avisos conocidos por código; texto desconocido = advertencia no fatal). Estas pruebas no usan red ni el CLI
real (el contrato contra el CLI real vive en ``test_dsp_cli_output_channel_contract.py``)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.cli_output_fakes import split_output_arg
from tools.catalog import DSP_CLI_Export_Lineage as dsp
from tools.catalog.connectivity_governance import classify_cli_error

VIEWS_LIST = ["objects", "views", "list", "--space", "CALIDAD", "--top", "200", "--skip", "0"]
OUTDATED = "Your local CLI installation is outdated. Run 'npm install @sap/datasphere-cli@latest [-g]' to update"


class FakeInvoke:
    """``_invoke_cli`` simulado. ``results``: contenido del archivo ``--output`` por llamada (None = el CLI no escribe archivo)."""

    def __init__(self, results=('[]',), *, stdout="", stderr="", rc=0, raises=None):
        self.results = list(results)
        self.stdout, self.stderr, self.rc, self.raises = stdout, stderr, rc, raises
        self.args_seen: list[list[str]] = []
        self.paths: list[Path | None] = []
        self.existed_before: list[bool] = []

    def __call__(self, args, timeout=None):
        logical, out = split_output_arg(args)
        self.args_seen.append(list(args))
        self.paths.append(Path(out) if out else None)
        self.existed_before.append(bool(out) and Path(out).exists())
        if self.raises is not None:
            raise self.raises
        result = self.results.pop(0) if self.results else None
        if result is not None and out:
            Path(out).write_bytes(result if isinstance(result, bytes) else result.encode("utf-8"))
        return subprocess.CompletedProcess(["datasphere", *logical], self.rc, stdout=self.stdout, stderr=self.stderr), ["datasphere", *args]


def make_cli(tmp_path):
    return dsp.DatasphereCli(
        host="https://example.test", client_id="client", client_secret="super-secret", token_url="https://auth.test/oauth/token",
        work_dir=tmp_path, launcher=dsp.DatasphereCliLauncher(command=("datasphere",), mode="direct"),
    )


@pytest.fixture
def said(monkeypatch):
    lines: list[str] = []
    monkeypatch.setattr(dsp, "_say", lambda *a, **k: lines.append(" ".join(str(x) for x in a)))
    return lines


def leftovers(tmp_path):
    root = tmp_path / "cli-output"
    return list(root.iterdir()) if root.exists() else []


# ── éxito: JSON válido y avisos ───────────────────────────────────────────────────────────────────────────────────────────────
def test_valid_json_from_the_output_file(tmp_path, monkeypatch):
    cli = make_cli(tmp_path)
    monkeypatch.setattr(cli, "_invoke_cli", FakeInvoke(['[{"technicalName": "AM_X"}]']))
    assert cli._run(VIEWS_LIST, expect_json=True) == [{"technicalName": "AM_X"}]
    assert cli.cli_notices == {} and cli.cli_unknown_stdout_lines == 0


def test_cli_outdated_notice_does_not_break_the_result_and_is_recorded_by_code(tmp_path, monkeypatch, said):
    """El caso de producción: aviso CLI_OUTDATED por stdout + resultado válido en el archivo, exit 0."""
    cli = make_cli(tmp_path)
    fake = FakeInvoke(['[{"technicalName": "AM_X"}]'], stdout=OUTDATED + "\n")
    monkeypatch.setattr(cli, "_invoke_cli", fake)
    assert cli._run(VIEWS_LIST, expect_json=True) == [{"technicalName": "AM_X"}]
    assert cli.cli_notices == {"CLI_OUTDATED": 1} and cli.cli_unknown_stdout_lines == 0
    assert said == ["Aviso del CLI de Datasphere (informativo): CLI_OUTDATED"]          # solo el CÓDIGO; el texto del CLI no se propaga
    assert not any("npm install" in line for line in said)


KNOWN_NOTICE_SAMPLES = {
    "CLI_OUTDATED": OUTDATED,
    "CACHE_OUTDATED": "Your local CLI cache is outdated. Run 'datasphere config cache init' to update",
    "DISCOVERY_INVALID": "Warning: The discovery document contains invalid data. Some commands may not work correctly.",
    "NODE_VERSION": "WARNING: the current node version 25.0.0 does not satisfy the required node version ^20 || ^21 || ^22 || ^23 || ^24. The CLI might not behave as expected.",
    "DEPRECATED_PROPERTIES": "WARNING: the following properties are deprecated:\r\n\tlegacyField. Deprecated since version 2026.20\r\n\totherField. Decommissioned after version 2027.1",
    "DEPRECATED_COMMAND": "WARNING: The command 'views list' is deprecated from version 2026.1 onwards. Please start using the new command 'objects views list'.",
    "PACKAGE_DEPRECATED": "WARNING: This package has been deprecated. Please consult the README or CHANGELOG for more information.",
    "UNKNOWN_TOKEN": "WARNING: You are using an access token which is not known to the tenant. Please check your login credentials.",
}


@pytest.mark.parametrize("code", sorted(KNOWN_NOTICE_SAMPLES))
@pytest.mark.parametrize("position", ["before", "after"])
def test_every_accredited_notice_is_recorded_by_code_before_or_after_the_result(tmp_path, monkeypatch, said, code, position):
    cli = make_cli(tmp_path)
    text = KNOWN_NOTICE_SAMPLES[code]
    monkeypatch.setattr(cli, "_invoke_cli", FakeInvoke(['{"ok": true}'], stdout=(text + "\n") if position == "before" else ("\n" + text + "\n")))
    assert cli._run(VIEWS_LIST, expect_json=True) == {"ok": True}
    assert cli.cli_notices == {code: 1} and cli.cli_unknown_stdout_lines == 0, "los avisos multilínea no deben dejar líneas «desconocidas»"
    assert said == [f"Aviso del CLI de Datasphere (informativo): {code}"]


def test_unknown_stdout_text_is_a_sanitized_non_fatal_warning(tmp_path, monkeypatch, said):
    cli = make_cli(tmp_path)
    fake = FakeInvoke(['[1, 2]', '[3]'], stdout="Something unexpected: client-secret=TOP-SECRET-XYZ\n" + OUTDATED + "\n")
    monkeypatch.setattr(cli, "_invoke_cli", fake)
    assert cli._run(VIEWS_LIST, expect_json=True) == [1, 2]                  # NO fatal: el archivo es válido y el exit code 0
    assert cli._run(VIEWS_LIST, expect_json=True) == [3]
    assert cli.cli_notices == {"CLI_OUTDATED": 2} and cli.cli_unknown_stdout_lines == 2
    assert all("TOP-SECRET-XYZ" not in line and "unexpected" not in line for line in said)     # el texto desconocido jamás se registra
    assert len(said) == 2 and said[1].startswith("Aviso del CLI de Datasphere: salida informativa no reconocida")   # una vez por instancia


def test_classify_cli_stdout_returns_only_codes_and_counts():
    known, unknown = dsp.classify_cli_stdout(OUTDATED + "\n\tstray indented line\nfoo bar\n\n" + KNOWN_NOTICE_SAMPLES["DEPRECATED_PROPERTIES"] + "\n")
    assert known == {"CLI_OUTDATED": 1, "DEPRECATED_PROPERTIES": 1}
    assert unknown == 2                         # «foo bar» y la línea con tabulador que NO sigue al encabezado de deprecados
    assert dsp.classify_cli_stdout(None) == ({}, 0) and dsp.classify_cli_stdout("") == ({}, 0)


# ── rechazo estricto ──────────────────────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("result, expected", [
    (None, "Command returned empty output"),                 # archivo ausente
    ("", "Command returned empty output"),                   # vacío
    ("  \n ", "Command returned empty output"),              # solo espacios
    ("{not json", "Expected JSON but could not parse CLI output"),
    ('[{"technicalName": "AM_X"}, {"technicalName"', "Expected JSON but could not parse CLI output"),    # truncado
    ('[1]\n[2]', "Expected JSON but could not parse CLI output"),                                           # documentos múltiples
    (b'{"label": "\xff\xfe"}', "CLI_OUTPUT_DECODE_FAILED"),                                                # no UTF-8
])
def test_missing_empty_truncated_or_invalid_result_is_rejected_with_the_output_error(tmp_path, monkeypatch, result, expected):
    cli = make_cli(tmp_path)
    monkeypatch.setattr(cli, "_invoke_cli", FakeInvoke([result], stdout=OUTDATED + "\n"))
    with pytest.raises(dsp.DatasphereCliOutputError, match=expected) as info:
        cli._run(VIEWS_LIST, expect_json=True)
    message = str(info.value)
    assert message.startswith(("CLI_OUTPUT_UNPARSEABLE", "CLI_OUTPUT_DECODE_FAILED"))
    assert "--output" not in message and "result.json" not in message           # el argv visible no arrastra la ruta temporal
    assert leftovers(tmp_path) == []


def test_there_is_no_silent_fallback_to_stdout(tmp_path, monkeypatch):
    """Un JSON perfectamente válido en stdout NO sustituye a un archivo de resultado ausente."""
    cli = make_cli(tmp_path)
    monkeypatch.setattr(cli, "_invoke_cli", FakeInvoke([None], stdout='[{"technicalName": "AM_X"}]\n'))
    with pytest.raises(dsp.DatasphereCliOutputError, match="Command returned empty output"):
        cli._run(VIEWS_LIST, expect_json=True)


def test_nonzero_exit_is_rejected_even_with_a_valid_result_file(tmp_path, monkeypatch):
    cli = make_cli(tmp_path)
    monkeypatch.setattr(cli, "_invoke_cli", FakeInvoke(['[{"technicalName": "AM_X"}]'], rc=2, stderr="boom-from-cli"))
    with pytest.raises(dsp.DatasphereCliError, match="boom-from-cli") as info:
        cli._run(VIEWS_LIST, expect_json=True)
    assert not isinstance(info.value, dsp.DatasphereCliOutputError)           # es un fallo del comando, no de interpretación
    assert leftovers(tmp_path) == []


def test_nonzero_exit_without_any_text_reports_the_exit_code(tmp_path, monkeypatch):
    cli = make_cli(tmp_path)
    monkeypatch.setattr(cli, "_invoke_cli", FakeInvoke([None], rc=3))
    with pytest.raises(dsp.DatasphereCliError, match="exit code 3"):
        cli._run(VIEWS_LIST, expect_json=True)


# ── archivo exclusivo y limpieza ─────────────────────────────────────────────────────────────────────────────────────────────
def test_each_invocation_gets_its_own_nonexistent_file_that_is_removed(tmp_path, monkeypatch):
    cli = make_cli(tmp_path)
    fake = FakeInvoke(['[1]', '[2]', '[3]'])
    monkeypatch.setattr(cli, "_invoke_cli", fake)
    assert [cli._run(VIEWS_LIST, expect_json=True) for _ in range(3)] == [[1], [2], [3]]
    assert len({p.parent for p in fake.paths}) == 3 and len(set(fake.paths)) == 3          # directorio y archivo distintos por invocación
    assert fake.existed_before == [False, False, False]                                    # el archivo NO preexiste
    assert all(not p.parent.exists() for p in fake.paths) and leftovers(tmp_path) == []
    assert all(tmp_path in p.parents for p in fake.paths)                                  # dentro del work_dir de la operación
    assert all(args[-2] == "--output" and args[:-2] == VIEWS_LIST for args in fake.args_seen)


@pytest.mark.parametrize("raises", [
    subprocess.TimeoutExpired(["datasphere"], 5),
    KeyboardInterrupt(),
    dsp.DatasphereCliError("DATASPHERE_CLI_UNAVAILABLE - no arranca"),
])
def test_temp_file_is_removed_on_timeout_cancellation_and_launch_failure(tmp_path, monkeypatch, raises):
    cli = make_cli(tmp_path)
    fake = FakeInvoke(raises=raises)
    monkeypatch.setattr(cli, "_invoke_cli", fake)
    with pytest.raises(type(raises)):
        cli._run(VIEWS_LIST, expect_json=True, timeout=5)
    assert fake.paths and not fake.paths[0].parent.exists() and leftovers(tmp_path) == []


def test_expect_json_false_keeps_the_historical_invocation(tmp_path, monkeypatch):
    cli = make_cli(tmp_path)
    fake = FakeInvoke(results=[], stdout="plain-output\n")
    monkeypatch.setattr(cli, "_invoke_cli", fake)
    assert cli._run(["login", "--force"], expect_json=False) == "plain-output\n"
    assert fake.args_seen == [["login", "--force"]] and "--output" not in fake.args_seen[0]
    assert not (tmp_path / "cli-output").exists()
    assert cli.cli_notices == {}                       # sin canal de datos separado no se interpreta el stdout


# ── consumidores centrales del wrapper ───────────────────────────────────────────────────────────────────────────────────────
def test_list_objects_pagination_semantics_are_preserved(tmp_path, monkeypatch):
    cli = make_cli(tmp_path)
    page1 = json.dumps([{"technicalName": f"V{i}"} for i in range(200)])
    page2 = json.dumps([{"technicalName": "V200"}, "no-dict-ignored"])
    fake = FakeInvoke([page1, page2], stdout=OUTDATED + "\n")
    monkeypatch.setattr(cli, "_invoke_cli", fake)
    rows = cli.list_objects("CALIDAD", "views")
    assert len(rows) == 201 and cli.last_list_incomplete is False
    assert [a[a.index("--skip") + 1] for a in fake.args_seen] == ["0", "200"]
    assert leftovers(tmp_path) == []


def test_list_spaces_and_read_object_keep_their_structural_validations(tmp_path, monkeypatch):
    cli = make_cli(tmp_path)
    monkeypatch.setattr(cli, "_invoke_cli", FakeInvoke(['["DEV", " QA ", 5, ""]']))
    assert cli.list_spaces() == ["DEV", "QA"]
    monkeypatch.setattr(cli, "_invoke_cli", FakeInvoke(['["not", "an", "object"]']))
    with pytest.raises(dsp.DatasphereCliError, match="Unexpected non-object JSON"):
        cli.read_object("DEV", "views", "3VF_X")
    monkeypatch.setattr(cli, "_invoke_cli", FakeInvoke(['{"definitions": {}}']))
    assert cli.read_object("DEV", "views", "3VF_X") == {"definitions": {}}


# ── clasificación de errores ─────────────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("space", ["CALIDAD", "SPACE401", "SPACE403", "AM_403_401"])
def test_output_failure_is_never_reclassified_as_auth_or_space_access(tmp_path, monkeypatch, space):
    """Bug original: el aviso rompía el parseo y el preflight lo etiquetaba PRECHECK_AUTH_ERROR → «SPACE_ACCESS_FAILED» (revisá permisos)."""
    cli = make_cli(tmp_path)
    monkeypatch.setattr(cli, "_invoke_cli", FakeInvoke([None], stdout=OUTDATED + "\n"))
    with pytest.raises(dsp.DatasphereCliOutputError) as info:
        cli.authorization_preflight(space)
    message = str(info.value)
    assert message.startswith("CLI_OUTPUT_UNPARSEABLE") and not message.startswith("PRECHECK_")
    assert dsp.classify_error(message) == "CLI_OUTPUT_UNPARSEABLE" != "SPACE_ACCESS_FAILED"      # el nombre del Space no cambia nada


def test_decode_failure_reaches_the_caller_unwrapped(tmp_path, monkeypatch):
    cli = make_cli(tmp_path)
    monkeypatch.setattr(cli, "_invoke_cli", FakeInvoke([b"\xff\xfe"]))
    with pytest.raises(dsp.DatasphereCliOutputError, match="CLI_OUTPUT_DECODE_FAILED"):
        cli.authorization_preflight("CALIDAD")


@pytest.mark.parametrize("stderr, stdout, expected_prefix, expected_code", [
    ("Request failed with 403 Forbidden", "", "PRECHECK_AUTH_403", "INSUFFICIENT_DATASPHERE_PRIVILEGES"),
    ("Request failed with 401 Unauthorized", "", "PRECHECK_AUTH_401", "AUTHENTICATION_FAILED"),
    ("(node:1) Warning: noise on stderr", "Request failed with 403 Forbidden\n", "PRECHECK_AUTH_403", "INSUFFICIENT_DATASPHERE_PRIVILEGES"),   # el HTTP viaja por stdout
    ("(node:1) Warning: noise on stderr", "Request failed with 401 Unauthorized\n", "PRECHECK_AUTH_401", "AUTHENTICATION_FAILED"),
    ("AxiosError: Request failed with status code 403", "", "PRECHECK_AUTH_403", "INSUFFICIENT_DATASPHERE_PRIVILEGES"),               # formato axios (LOG_LEVEL ≥ error)
    ("AxiosError: Request failed with status code 401", "", "PRECHECK_AUTH_401", "AUTHENTICATION_FAILED"),
    ("Failed to list the objects", "", "PRECHECK_AUTH_ERROR", "SPACE_ACCESS_FAILED"),                                                    # lo que el CLI emite SIN --verbose
    ("Correlation ID 8f403-401a\nRequest failed with 500 Internal Server Error", "", "PRECHECK_AUTH_ERROR", "SPACE_ACCESS_FAILED"),    # «401/403» en un id ≠ HTTP 401/403
    ("space 'SPACE403' does not exist", "", "PRECHECK_AUTH_ERROR", "SPACE_ACCESS_FAILED"),
    ("boom", "", "PRECHECK_AUTH_ERROR", "SPACE_ACCESS_FAILED"),                                                                            # un fallo real de acceso se conserva
])
def test_real_authentication_and_authorization_errors_keep_their_classification(tmp_path, monkeypatch, stderr, stdout, expected_prefix, expected_code):
    cli = make_cli(tmp_path)
    monkeypatch.setattr(cli, "_invoke_cli", FakeInvoke([None], rc=1, stderr=stderr, stdout=stdout))
    with pytest.raises(dsp.DatasphereCliError) as info:
        cli.authorization_preflight("CALIDAD")
    assert not isinstance(info.value, dsp.DatasphereCliOutputError)
    assert str(info.value).startswith(expected_prefix)
    assert dsp.classify_error(str(info.value)) == expected_code


def test_connectivity_adapter_classifies_output_errors_before_keyword_heuristics():
    err = dsp.DatasphereCliOutputError("CLI_OUTPUT_UNPARSEABLE - Expected JSON but could not parse CLI output for: datasphere objects views list --space SPACE403 --top 429")
    got = classify_cli_error(err)
    assert (got.code, got.retriable) == ("INVALID_OR_INCOMPLETE_JSON", False)                 # ni SCOPE_DENIED (403) ni RATE_LIMITED (429)
    assert classify_cli_error(Exception("CLI_OUTPUT_UNPARSEABLE - Command returned empty output: x 401")).code == "INVALID_OR_INCOMPLETE_JSON"
    # las clasificaciones previas no cambian
    assert classify_cli_error(Exception("HTTP 403 Forbidden")).code == "SCOPE_DENIED"
    assert classify_cli_error(Exception("401 Unauthorized")).code == "AUTH_401"
    assert classify_cli_error(Exception("HTTP 429 Too Many Requests; Retry-After: 3")).retriable is True
    assert classify_cli_error(Exception("Expected JSON but could not parse")).code == "INVALID_OR_INCOMPLETE_JSON"


def test_assessment_service_has_a_specific_non_permission_message_for_the_new_code():
    from webapp.services import datasphere_assessment_service as svc
    msg = svc.ERROR_MESSAGES["CLI_OUTPUT_UNPARSEABLE"]
    assert msg != svc.ERROR_MESSAGES["SPACE_ACCESS_FAILED"] and msg != svc.ERROR_MESSAGES["EXTRACTION_FAILED"]
    assert "no se pudo interpretar" in msg.lower() and "no es un problema de credenciales ni de permisos" in msg.lower()
