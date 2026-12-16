"""Comprobación de SOLO LECTURA de la conexión del Hub con Installation (para conectar producción). Uso, con el entorno del Hub cargado:

    python tools/installation_access_check.py

Lee ``VANHAUS_API_KEY`` (la credencial única de la organización) y ``VANHAUS_API_BASE_URL`` (la misma configuración del servidor) y hace DOS lecturas:
``GET …/supplies`` (acceso de la organización, paquetes recibidos y ``rights``) y ``GET …/installations`` (instalaciones existentes).
No crea, aprueba, ejecuta ni transfiere nada; no reserva ni consume unidades. Nunca imprime la clave. El saldo informado no garantiza la
admisión de una ejecución: eso lo decide el servicio al ejecutar. Salida: una línea JSON; código 0 si ambas lecturas respondieron.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from webapp.services import installation_availability as ia  # noqa: E402
from webapp.services import vanhaus_client as vh  # noqa: E402


def main() -> int:
    settings, problem = vh.installation_settings_from_config()
    if settings is None:
        print(json.dumps({"configured": False, "problem": problem}))
        return 2
    client = vh.InstallationClient(settings)
    out: dict = {"configured": True, "destination": settings.base_url, "simulated": ia.simulated()}
    try:
        supplies, rights = client.listing()
        out.update(access="GRANTED", supplies=len(supplies), rights=ia.rights_state(rights))
        out["installations"] = len(client.flow("GET", "/installations").get("installations") or [])
    except vh.VanHausError as e:
        out.update(access="REFUSED" if e.http_status in (401, 403) else "UNAVAILABLE", error=e.as_record())
        print(json.dumps(out, ensure_ascii=False))
        return 1
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
