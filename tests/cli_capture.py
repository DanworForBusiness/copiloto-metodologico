"""Acredita un pool sintético como captura por Datasphere CLI: un manifiesto por cliente en ``<catálogo>/.lineage_runs`` con los objetos de sus
carpetas-tipo (``<cliente>/<tipo>/<objeto>.json``), como los deja «Publicar modelo»."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path


def capture(pool: Path, catalog: Path, *, only=None, sha: bool = False) -> None:
    for client in sorted(p for p in Path(pool).iterdir() if p.is_dir() and not p.name.startswith(".")):
        if only is not None and client.name not in only:
            continue
        objects = [{"object_type": f.parent.name, "technical_name": f.stem,
                    **({"sha256": hashlib.sha256(f.read_bytes()).hexdigest()} if sha else {})} for f in sorted(client.glob("*/*.json"))]
        path = Path(catalog) / ".lineage_runs" / client.name / "DEV" / "analytic-model" / "AM" / "lineage-manifest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"client": client.name, "space": "DEV", "objects": objects}), encoding="utf-8")
