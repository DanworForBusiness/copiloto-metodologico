"""Auxiliares de prueba para el canal de DATOS del Datasphere CLI (``--output <archivo>``).

Desde el hotfix «canal de datos separado», ``DatasphereCli._run(expect_json=True)`` agrega ``--output <archivo>`` al comando y lee el resultado
de ESE archivo (el stdout del CLI queda como canal de diagnóstico). Los dobles de prueba que antes devolvían el JSON por stdout lo entregan
ahora donde lo haría el CLI real: en el archivo indicado por ``--output``. Estos helpers lo hacen sin cambiar la lógica de cada prueba.
"""
from __future__ import annotations

import types

OUTPUT_FLAG = "--output"


def split_output_arg(args):
    """``(argumentos_lógicos, ruta_del_archivo|None)``: separa el par ``--output <ruta>`` que agrega el wrapper (siempre al final)."""
    args = list(args)
    if len(args) >= 2 and args[-2] == OUTPUT_FLAG:
        return args[:-2], args[-1]
    return args, None


def deliver_via_output_file(proc, out_path):
    """Escribe el stdout «de datos» del ``proc`` simulado en el archivo ``--output`` (como el CLI real) y deja el stdout vacío.

    Solo si el comando terminó con exit 0 y devolvió texto: un exit != 0 no escribe archivo y un stdout vacío/None tampoco (archivo ausente).
    """
    if out_path is None or proc is None or getattr(proc, "returncode", 1) != 0 or not isinstance(getattr(proc, "stdout", None), (str, bytes)):
        return proc
    data = proc.stdout if isinstance(proc.stdout, bytes) else proc.stdout.encode("utf-8")
    if not data:
        return proc
    with open(out_path, "wb") as fh:
        fh.write(data)
    return types.SimpleNamespace(returncode=proc.returncode, stdout="", stderr=getattr(proc, "stderr", ""), args=getattr(proc, "args", None))
