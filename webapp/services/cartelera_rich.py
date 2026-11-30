"""cartelera_rich.py — cuerpo ENRIQUECIDO de los contenidos generales de Cartelera Virtual (`body_rich`).

Modelo de bloques constreñido (nunca HTML): el lienzo lo lee del DOM y el servidor lo valida, deriva el texto plano y lo dibuja con etiquetas
y clases FIJAS, escapando siempre el texto. Mismo criterio que `commercial_strategy_markup` (escapar primero, generar después solo lo
conocido); acá no hay ningún parser de HTML: lo que llega es JSON con tipos cerrados.

    body_rich = [
      {"t": "p",  "align": "center", "runs": [{"x": "Hola ", "b": true}, {"x": "equipo", "i": true, "u": true}]},
      {"t": "ul", "items": [{"runs": [{"x": "Punto uno"}]}, {"align": "right", "runs": [{"x": "Punto dos", "b": true}]}]},
    ]

  - Bloques: `p` (párrafo), `ul` (viñetas), `ol` (numerada). Sin anidamiento.
  - `align`: center | right | justify (izquierda = ausente). En listas, por ítem.
  - Marcas por fragmento: `b`, `i`, `u` (solo `true`). Nada más: ni tipografías, ni tamaños, ni colores, ni enlaces.
  - `\\n` dentro de un fragmento = salto de línea dentro del párrafo.

`body` (texto plano) SIEMPRE se deriva de este mismo contenido (`plain`): una sola fuente de verdad. Si el contenido no tiene ningún formato,
no se guarda `body_rich` (queda solo `body`, exactamente como un artículo histórico). Los artículos sin `body_rich` no cambian en nada.
La derivación y los límites tienen su espejo en `static/cartelera_rich.js` (mismas reglas, mismo texto plano).
"""
from __future__ import annotations

import html
import re

from markupsafe import Markup

BLOCK_TYPES = ("p", "ul", "ol")
ALIGNS = ("center", "right", "justify")
MARKS = ("b", "i", "u")

MAX_BLOCKS = 100            # bloques de primer nivel (párrafos + listas)
MAX_LINES = 300             # párrafos + ítems de lista en total
MAX_LIST_ITEMS = 100        # ítems de una misma lista
MAX_RUNS_PER_LINE = 80      # fragmentos con formato distinto dentro de un párrafo o ítem
MAX_RUNS = 1200             # fragmentos en total

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class RichLimitError(ValueError):
    """La estructura supera los límites razonables (mensaje apto para mostrar)."""


def _runs(raw) -> list[dict]:
    """Fragmentos válidos: texto (sin controles salvo `\\n`, `\\t`) + marcas autorizadas; vacíos fuera y contiguos iguales fusionados."""
    out: list[dict] = []
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, dict):
            continue
        x = _CTRL.sub("", str(r.get("x") or "").replace("\r\n", "\n").replace("\r", "\n").replace(" ", " "))
        if not x:
            continue
        run = {"x": x, **{m: True for m in MARKS if r.get(m) is True}}
        if out and {k: v for k, v in out[-1].items() if k != "x"} == {k: v for k, v in run.items() if k != "x"}:
            out[-1]["x"] += x
        else:
            out.append(run)
    return out


def _align(value) -> dict:
    return {"align": value} if value in ALIGNS else {}


def _line_text(runs: list[dict]) -> str:
    return "".join(r["x"] for r in runs)


def _trim_line(runs: list[dict]) -> list[dict]:
    """Un salto final en un párrafo/ítem es el marcador de línea vacía del editor, no contenido."""
    if runs and runs[-1]["x"].endswith("\n"):
        runs[-1] = {**runs[-1], "x": runs[-1]["x"][:-1]}
        if not runs[-1]["x"]:
            runs.pop()
    return runs


def clean(raw, *, strict: bool = True) -> list[dict] | None:
    """`body_rich` recibido → modelo válido (o `None` si no es una lista). Descarta tipos, claves y marcas no autorizadas.

    `strict` (guardar / vista previa): estructura excesiva → `RichLimitError`. Sin `strict` (borradores recuperados, render defensivo): se
    recorta en silencio. Los párrafos vacíos del principio y del final se descartan; los intermedios son líneas en blanco (se conservan)."""
    if not isinstance(raw, list):
        return None
    blocks: list[dict] = []
    lines = runs_total = 0

    def over(msg: str) -> bool:
        if strict:
            raise RichLimitError(msg)
        return True

    for b in raw:
        if not isinstance(b, dict) or b.get("t") not in BLOCK_TYPES:
            continue
        if len(blocks) >= MAX_BLOCKS and over(f"El texto admite hasta {MAX_BLOCKS} párrafos o listas."):
            break
        if b["t"] == "p":
            runs = _trim_line(_runs(b.get("runs")))
            entries = [runs]
        else:
            items = [i for i in (b.get("items") if isinstance(b.get("items"), list) else []) if isinstance(i, dict)]
            if len(items) > MAX_LIST_ITEMS and over(f"Una lista admite hasta {MAX_LIST_ITEMS} ítems."):
                items = items[:MAX_LIST_ITEMS]
            entries = [_trim_line(_runs(i.get("runs"))) for i in items]
        src = entries if b["t"] == "p" else items
        for runs in entries:
            if len(runs) > MAX_RUNS_PER_LINE and over("Un párrafo tiene demasiados cambios de formato."):
                del runs[MAX_RUNS_PER_LINE:]
        lines += len(entries)
        runs_total += sum(len(r) for r in entries)
        if lines > MAX_LINES and over(f"El texto admite hasta {MAX_LINES} párrafos e ítems de lista."):
            break
        if runs_total > MAX_RUNS and over("El texto tiene demasiados cambios de formato."):
            break
        if b["t"] == "p":
            blocks.append({"t": "p", **_align(b.get("align")), "runs": entries[0]})
        else:
            items = [{**_align(i.get("align")), "runs": runs} for i, runs in zip(src, entries)]
            items = [i for i in items if i["runs"]]                       # un ítem vacío no es contenido (la viñeta sola no se guarda)
            if items:
                blocks.append({"t": b["t"], "items": items})
    while blocks and blocks[0]["t"] == "p" and not blocks[0]["runs"]:
        blocks.pop(0)
    while blocks and blocks[-1]["t"] == "p" and not blocks[-1]["runs"]:
        blocks.pop()
    return blocks


def plain(blocks: list[dict]) -> str:
    """Texto plano derivado (lo que usan Destacado, la validación de vacío y cualquier superficie sin formato): un renglón por párrafo o
    ítem; viñetas «• » y numeración «1. ». Espejo exacto de `plain()` en `cartelera_rich.js`."""
    lines: list[str] = []
    for b in blocks or []:
        if b["t"] == "p":
            lines.append(_line_text(b["runs"]))
        else:
            for n, it in enumerate(b["items"], 1):
                lines.append(("• " if b["t"] == "ul" else f"{n}. ") + _line_text(it["runs"]))
    return "\n".join(lines).strip()


def text_length(blocks: list[dict]) -> int:
    """Caracteres de TEXTO (sin viñetas ni numeración): el límite funcional es el mismo con o sin formato."""
    lines = [_line_text(b["runs"]) for b in blocks or [] if b["t"] == "p"] + \
            [_line_text(i["runs"]) for b in blocks or [] if b["t"] != "p" for i in b["items"]]
    return len("\n".join(lines).strip())


def is_plain(blocks: list[dict]) -> bool:
    """Sin ningún formato (solo párrafos, sin alineación ni marcas): equivale exactamente a un `body` de texto plano."""
    return all(b["t"] == "p" and "align" not in b and all(len(r) == 1 for r in b["runs"]) for b in blocks or [])


def from_plain(body: str) -> list[dict]:
    """`body` histórico → bloques (un párrafo por renglón; los renglones vacíos se conservan). Solo para dibujarlo en el editor."""
    text = str(body or "").replace("\r\n", "\n")
    return [{"t": "p", "runs": [{"x": line}] if line else []} for line in text.split("\n")] if text.strip() else []


# ── render: etiquetas y clases FIJAS, texto siempre escapado ─────────────────────────────────────────────────────────────────────────
def _cls(entry: dict) -> str:
    return f' class="rt-{entry["align"]}"' if entry.get("align") in ALIGNS else ""


def _render_runs(runs: list[dict]) -> str:
    out = []
    for r in runs:
        s = html.escape(r["x"], quote=True)
        if r.get("u"):
            s = f"<u>{s}</u>"
        if r.get("i"):
            s = f"<em>{s}</em>"
        if r.get("b"):
            s = f"<strong>{s}</strong>"
        out.append(s)
    # Línea vacía: `<br>` para que el párrafo ocupe su renglón (y el editor pueda posicionar el cursor en él).
    return "".join(out) or "<br>"


def render(blocks) -> Markup:
    """Bloques → HTML seguro. Revalida siempre (sin `strict`): nunca dibuja nada que no salga del modelo autorizado."""
    out = []
    for b in clean(blocks, strict=False) or []:
        if b["t"] == "p":
            out.append(f"<p{_cls(b)}>{_render_runs(b['runs'])}</p>")
        else:
            lis = "".join(f"<li{_cls(i)}>{_render_runs(i['runs'])}</li>" for i in b["items"])
            out.append(f"<{b['t']}>{lis}</{b['t']}>")
    return Markup("".join(out))


def editor_html(item: dict) -> Markup:
    """Contenido inicial del cuerpo en el lienzo: el enriquecido si existe; si no, el texto plano histórico como párrafos."""
    rich = item.get("body_rich")
    return render(rich if isinstance(rich, list) and rich else from_plain(item.get("body") or ""))
