"""Comparador PURO de la proyección institucional del Catálogo (HCA-2B) contra un oráculo institucional (Markdown generado por el generador del Hub).

Sin E/S ni red: recibe textos y conjuntos. Distingue niveles que se reportan por separado (nunca se agregan en un solo veredicto):

1. ``methodological``: contenido metodológico de los bloques ``auto`` (vistas completas; flujos: dominio, artefactos, linaje, orígenes,
   ``mirada_danwor``, hallazgos, portabilidad). No incluye ``apto_para`` (es traducción institucional) ni el bloque ``manual``.
2. ``contractual``: correspondencia de identidades y traducción: mismo conjunto de rutas, ``apto_para`` igual al del oráculo, propuestas de
   obsolescencia == dominios que el oráculo eliminó.
3. ``presentation``: Markdown íntegro byte a byte (texto UTF-8) y, por separado, el front-matter.
4. ``curation``: bloques ``manual``.
5. ``technical``: estado de la proyección.
6. ``not_evaluable``: rutas sin contraparte.

Única normalización: los finales de línea (los textos se comparan tal como se leen en modo texto, LF). No se normaliza nada más.
"""
from __future__ import annotations

import re
from typing import Any

import yaml

_FM = re.compile(r"^---\n(.*?)\n---", re.S)
FLOW_METHODOLOGICAL = ("tipo", "dominio", "artefactos", "linaje", "origenes", "portabilidad_bdc")


def _front(text: str) -> tuple[str | None, dict | None]:
    m = _FM.match(text)
    if not m:
        return None, None
    try:
        doc = yaml.safe_load(m.group(1))
    except Exception:  # noqa: BLE001
        return m.group(0), None
    return m.group(0), doc if isinstance(doc, dict) else None


def _methodological(auto: dict) -> dict:
    if auto.get("tipo") != "flujo":
        return auto
    out = {k: auto[k] for k in FLOW_METHODOLOGICAL if k in auto}
    comp = auto.get("compliance") or {}
    out["compliance"] = {"mirada_danwor": comp.get("mirada_danwor"), "hallazgos": comp.get("hallazgos")}
    return out


def _level(diffs: list) -> dict:
    return {"status": "MATCH" if not diffs else "DIFFERENT", "differences": diffs}


def compare_projection(*, status: str, outputs: dict[str, str], oracle: dict[str, str], proposals: list[dict] | None = None,
                       oracle_removed: list[tuple[str, str]] | None = None) -> dict[str, Any]:
    """``outputs``/``oracle``: {ruta relativa al Catálogo: Markdown}. ``oracle_removed``: dominios ``(cliente, carpeta)`` que el oráculo eliminó."""
    if status not in ("PROJECTED", "PARTIALLY_PROJECTED"):
        return {"technical": {"status": "NOT_PROJECTED", "differences": [status]}}
    common = sorted(set(outputs) & set(oracle))
    meth, contr, pres, front, cur = [], [], [], [], []
    only_out, only_ora = sorted(set(outputs) - set(oracle)), sorted(set(oracle) - set(outputs))
    if only_out or only_ora:
        contr.append({"paths": {"only_projection": only_out, "only_oracle": only_ora}})
    for p in common:
        a_txt, b_txt = outputs[p], oracle[p]
        if a_txt != b_txt:
            pres.append(p)
        fa, da = _front(a_txt)
        fb, db = _front(b_txt)
        if fa != fb:
            front.append(p)
        if da is None or db is None:
            meth.append({"path": p, "reason": "FRONT_MATTER_UNREADABLE"})
            continue
        aa, ab = da.get("auto") or {}, db.get("auto") or {}
        if _methodological(aa) != _methodological(ab):
            meth.append({"path": p, "keys": sorted(k for k in set(aa) | set(ab) if aa.get(k) != ab.get(k))})
        if aa.get("tipo") == "flujo" and (aa.get("compliance") or {}).get("apto_para") != (ab.get("compliance") or {}).get("apto_para"):
            contr.append({"path": p, "field": "compliance.apto_para"})
        if da.get("manual") != db.get("manual"):
            cur.append({"path": p, "keys": sorted(k for k in set(da.get("manual") or {}) | set(db.get("manual") or {})
                                                  if (da.get("manual") or {}).get(k) != (db.get("manual") or {}).get(k))})
    if oracle_removed is not None:
        proposed = sorted((o["client_dir"], o["domain_dir"]) for o in proposals or [])
        if proposed != sorted(tuple(x) for x in oracle_removed):
            contr.append({"obsolete": {"proposed": proposed, "oracle_removed": sorted(tuple(x) for x in oracle_removed)}})
    technical = {"status": "MATCH", "differences": []} if status == "PROJECTED" else {"status": "PARTIAL", "differences": [status]}
    return {"technical": technical, "methodological": _level(meth), "contractual": _level(contr),
            "presentation_markdown": _level(pres), "presentation_front_matter": _level(front), "curation": _level(cur),
            "not_evaluable": {"only_projection": only_out, "only_oracle": only_ora}, "compared_paths": len(common)}
