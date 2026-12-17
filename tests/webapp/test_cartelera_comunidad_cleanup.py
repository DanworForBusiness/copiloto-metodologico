"""Depuración excepcional de Comunidad: el inventario es de solo lectura, el borrado exige un respaldo que coincida con el estado actual y la
huella repetida, y nunca toca identidades, preferencias, ediciones ni configuración."""
from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path

import pytest

from tests.webapp.test_busqueda_solicitud_i1 import env, remote  # noqa: F401
from webapp.services import cartelera_repository as repo

_spec = importlib.util.spec_from_file_location("cleanup", Path(__file__).resolve().parents[2] / "scripts/cartelera_comunidad_cleanup.py")
cleanup = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(cleanup)


@pytest.fixture
def social_data():
    s = lambda c, i, f: repo.save(c, i, f, expected_revision=None)  # noqa: E731
    s("people", "p1", {"email": "a@example.com", "name": "A"}); s("prefs", "p1", {"digest": True})
    s("editions", "2031-05", {"title": "E", "state": "published", "sections": []})
    s("posts", "po1", {"body": "Hola prueba", "status": "published"}); s("posts", "po2", {"body": "Encuesta", "poll": {"q": "¿?"}})
    s("comments", "c1", {"target": "post:po1", "body": "comentario"}); s("comments", "c2", {"target": "post:po1", "parent_id": "c1", "body": "rta"})
    s("comments", "c3", {"target": "item:abc", "body": "sobre Novedades"})
    s("reactions", "post-po1", {"by": {"x": "like"}}); s("reactions", "comment-c1", {"by": {"x": "like"}})
    s("reactions", "item-abc", {"by": {"x": "like"}}); s("reactions", "comment-c3", {"by": {"x": "like"}})
    s("votes", "post-po2", {"by": {"x": 0}}); s("reports", "r1", {"target": "post:po1"}); s("modlog", "m1", {"action": "approve"})


def test_inventory_is_read_only_and_separates_editorial_interactions(social_data):
    inv = cleanup.inventory("comunidad", False)
    assert inv["counts"] == {"posts": 2, "comments": 2, "reactions": 2, "votes": 1, "reports": 1} and inv["polls"] == 1
    assert inv["comments_by_target_kind"] == {"post": 2, "item": 0, "greeting": 0}
    assert inv["preserved"]["people"] == 1 and inv["preserved"]["modlog"] == 1
    assert cleanup.inventory("social", False)["counts"]["comments"] == 3
    assert len(repo.list_all("posts")) == 2                                          # nada borrado


def test_apply_requires_a_matching_backup_and_the_repeated_fingerprint(social_data, tmp_path):
    zip_path = cleanup.backup(tmp_path, "comunidad", False)
    fp = cleanup.inventory("comunidad", False)["fingerprint"]
    with zipfile.ZipFile(zip_path) as zf:
        assert "posts/po1.json" in zf.namelist() and "MANIFEST.json" in zf.namelist()
    with pytest.raises(SystemExit, match="Confirmación"):
        cleanup.apply(zip_path, "otra", "comunidad", False)
    repo.save("posts", "po3", {"body": "nueva"}, expected_revision=None)             # el estado cambió después del respaldo
    with pytest.raises(SystemExit, match="NO coincide"):
        cleanup.apply(zip_path, fp, "comunidad", False)
    repo.delete("posts", "po3")
    result = cleanup.apply(zip_path, fp, "comunidad", False)
    assert result["deleted"] == {"reactions": 2, "votes": 1, "reports": 1, "comments": 2, "posts": 2}
    assert all(v == 0 for v in result["remaining"].values())
    for coll, n in (("people", 1), ("prefs", 1), ("editions", 1), ("modlog", 1), ("comments", 1), ("reactions", 2)):
        assert len(repo.list_all(coll)) == n, coll                                   # identidades, config, auditoría y editorial intactos
