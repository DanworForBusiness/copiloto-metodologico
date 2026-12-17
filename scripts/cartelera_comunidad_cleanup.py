"""Depuración EXCEPCIONAL de Comunidad (Cartelera Virtual) antes del lanzamiento: inventario, respaldo y borrado de contenido de prueba.

Uso (desde la raíz del repo, en el MISMO entorno donde vive la Cartelera: local, o la consola del contenedor productivo):

    python scripts/cartelera_comunidad_cleanup.py inventory [--scope comunidad|social] [--json salida.json]
    python scripts/cartelera_comunidad_cleanup.py backup --out <carpeta> [--scope ...]
    python scripts/cartelera_comunidad_cleanup.py apply --backup <respaldo.zip> --confirm <huella> [--scope ...] [--include-modlog]

* `inventory` es de SOLO LECTURA: cuenta y lista lo que se borraría (con un extracto corto de cada texto) y la HUELLA del estado actual.
* `backup` copia TODOS los documentos alcanzados (JSON tal cual) a un .zip con manifiesto SHA-256 y la misma huella. No borra nada.
* `apply` borra SOLO si el respaldo indicado corresponde EXACTAMENTE al estado actual (misma huella) y se repite la huella en `--confirm`.
  Si algo cambió entre el respaldo y el borrado (alguien publicó o reaccionó), no borra: hay que volver a respaldar.

Alcance (`--scope`):
* `comunidad` (por defecto): publicaciones del muro (incluidas encuestas), sus votos, reportes y reacciones; los comentarios y respuestas
  sobre publicaciones, y las reacciones y reportes sobre esos comentarios.
* `social`: lo anterior + comentarios, reacciones y reportes sobre contenidos editoriales (Novedades) y saludos de cumpleaños.
El registro de moderación (`modlog`) se conserva salvo `--include-modlog` (es la traza de auditoría).

NUNCA toca: identidades (`people`), preferencias (`prefs`), ediciones, cumpleaños, saludos, configuración (`settings`), accesos, permisos
ni otras verticales. Las imágenes de Comunidad quedan sin referencia (el Hub deja de servirlas a terceros); se listan en el inventario.
Las notificaciones de Comunidad en la campana del Hub se calculan desde estos datos: desaparecen solas.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from webapp.services import cartelera_media as media, cartelera_repository as repo  # noqa: E402

COMMUNITY_KINDS = ("post",)                                     # objetivos de Comunidad
SOCIAL_KINDS = ("post", "item", "greeting")                     # + editorial y saludos


def _kind(target: str) -> str:
    return str(target or "").split(":", 1)[0]


def collect(scope: str, include_modlog: bool) -> dict[str, list[dict]]:
    """Documentos alcanzados por colección (orden estable por id)."""
    kinds = COMMUNITY_KINDS if scope == "comunidad" else SOCIAL_KINDS
    posts = repo.list_all("posts")
    comments = [c for c in repo.list_all("comments") if _kind(c.get("target")) in kinds]
    comment_ids = {c["id"] for c in comments}

    def touched(target: str) -> bool:
        k, _, ident = str(target or "").partition(":")
        return k in kinds or (k == "comment" and ident in comment_ids)

    def key_target(doc_id: str) -> str:                         # reacciones/votos usan «<tipo>-<id>» como id del documento
        k, _, ident = doc_id.partition("-")
        return f"{k}:{ident}"

    out = {
        "posts": posts,
        "comments": comments,
        "reactions": [r for r in repo.list_all("reactions") if touched(key_target(r["id"]))],
        "votes": [v for v in repo.list_all("votes") if v["id"].startswith("post-")],
        "reports": [r for r in repo.list_all("reports") if touched(r.get("target", ""))],
    }
    if include_modlog:
        out["modlog"] = repo.list_all("modlog")
    return {k: sorted(v, key=lambda d: d["id"]) for k, v in out.items()}


def fingerprint(docs: dict[str, list[dict]]) -> str:
    canon = json.dumps({k: [[d["id"], d.get("revision"), d.get("updated_at")] for d in v] for k, v in sorted(docs.items())}, sort_keys=True)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def _excerpt(doc: dict) -> str:
    text = " ".join(str(doc.get(k) or "") for k in ("title", "body", "text", "question") if doc.get(k)).replace("\n", " ")
    return (text[:80] + "…") if len(text) > 80 else text


def inventory(scope: str, include_modlog: bool) -> dict:
    docs = collect(scope, include_modlog)
    images = sorted({p.get("image") for p in docs["posts"] if p.get("image")})
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "scope": scope, "fingerprint": fingerprint(docs),
        "counts": {k: len(v) for k, v in docs.items()},
        "polls": sum(1 for p in docs["posts"] if p.get("poll")),
        "comments_by_target_kind": {k: sum(1 for c in docs["comments"] if _kind(c.get("target")) == k) for k in SOCIAL_KINDS},
        "community_images_left_unreferenced": [{"id": i, "scope": (media.meta(i) or {}).get("scope")} for i in images],
        "preserved": {c: len(repo.list_all(c)) for c in ("people", "prefs", "settings", "editions", "birthdays", "greetings")}
                     | ({} if include_modlog else {"modlog": len(repo.list_all("modlog"))}),
        "items": {k: [{"id": d["id"], "created_at": d.get("created_at"), "status": d.get("status"), "target": d.get("target"),
                       "excerpt": _excerpt(d)} for d in v] for k, v in docs.items()},
    }


def backup(out_dir: Path, scope: str, include_modlog: bool) -> Path:
    docs = collect(scope, include_modlog)
    fp = fingerprint(docs)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"comunidad_backup_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}_{fp}.zip"
    manifest = {"fingerprint": fp, "scope": scope, "include_modlog": include_modlog, "files": {}}
    with zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED) as zf:
        for coll, items in docs.items():
            for d in items:
                raw = json.dumps(d, ensure_ascii=False, indent=1, sort_keys=True).encode("utf-8")
                name = f"{coll}/{d['id']}.json"
                zf.writestr(name, raw)
                manifest["files"][name] = hashlib.sha256(raw).hexdigest()
        zf.writestr("MANIFEST.json", json.dumps(manifest, indent=1, sort_keys=True))
    return target


def apply(backup_zip: Path, confirm: str, scope: str, include_modlog: bool) -> dict:
    docs = collect(scope, include_modlog)
    fp = fingerprint(docs)
    with zipfile.ZipFile(backup_zip) as zf:
        manifest = json.loads(zf.read("MANIFEST.json"))
        for name, digest in manifest["files"].items():
            if hashlib.sha256(zf.read(name)).hexdigest() != digest:
                raise SystemExit(f"Respaldo corrupto: {name}")
    if manifest["fingerprint"] != fp or manifest["scope"] != scope or bool(manifest.get("include_modlog")) != include_modlog:
        raise SystemExit("El estado actual NO coincide con el respaldo (algo cambió o el alcance difiere): volvé a respaldar.")
    if confirm != fp:
        raise SystemExit(f"Confirmación inválida: repetí la huella {fp} en --confirm.")
    deleted: dict[str, int] = {}
    for coll in ("reactions", "votes", "reports", "comments", "posts", "modlog"):  # interacciones primero: nunca quedan huérfanas a medias
        for d in docs.get(coll, []):
            try:
                repo.delete(coll, d["id"])
                deleted[coll] = deleted.get(coll, 0) + 1
            except repo.CarteleraNotFoundError:
                pass
    return {"fingerprint": fp, "deleted": deleted, "remaining": {k: len(v) for k, v in collect(scope, include_modlog).items()}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("inventory", "backup", "apply"))
    ap.add_argument("--scope", choices=("comunidad", "social"), default="comunidad")
    ap.add_argument("--include-modlog", action="store_true")
    ap.add_argument("--json", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--backup", type=Path)
    ap.add_argument("--confirm", default="")
    a = ap.parse_args(argv)
    print(f"persistencia: {os.environ.get('DANWOR_PERSISTENCE', 'local')} · base: {repo._dir('posts').parent}", file=sys.stderr)
    if a.command == "inventory":
        inv = inventory(a.scope, a.include_modlog)
        text = json.dumps(inv, ensure_ascii=False, indent=1)
        if a.json:
            a.json.write_text(text, encoding="utf-8")
        summary = {k: inv[k] for k in ("scope", "fingerprint", "counts", "polls", "comments_by_target_kind", "preserved")}
        print(json.dumps(summary, ensure_ascii=False, indent=1) if a.json else text)
    elif a.command == "backup":
        if not a.out:
            ap.error("backup requiere --out")
        print(backup(a.out, a.scope, a.include_modlog))
    else:
        if not a.backup:
            ap.error("apply requiere --backup")
        print(json.dumps(apply(a.backup, a.confirm, a.scope, a.include_modlog), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
