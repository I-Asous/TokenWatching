"""Tests for scripts/package_extension.py, which zips the built extension."""
import json
import sys
import zipfile

import pytest

from scripts import package_extension


def makeBuild(root, manifest=None):
    """A small Vite build: the service worker loader imports a chunk no manifest entry names."""
    (root / "assets").mkdir(parents=True)
    (root / "manifest.json").write_text(json.dumps(manifest or {
        "manifest_version": 3, "name": "Token Watching", "version": "1.2.3",
        "background": {"service_worker": "service-worker-loader.js", "type": "module"},
        "side_panel": {"default_path": "index.html"},
    }))
    (root / "service-worker-loader.js").write_text("import './assets/background-abc.js';")
    (root / "index.html").write_text('<script type="module" src="/assets/index-def.js"></script>')
    (root / "assets" / "background-abc.js").write_text("console.log('bg');")
    (root / "assets" / "index-def.js").write_text("import('./SignUp-ghi.js');")
    (root / "assets" / "SignUp-ghi.js").write_text("export default 1;")


def runPackager(monkeypatch, src, out):
    monkeypatch.setattr(sys, "argv", ["package_extension.py", "--src", str(src), "--out", str(out)])
    return package_extension.main()


#Chunks loaded from inside JS (the background script, lazy sign-in screens) ship too,
#not only what the manifest names
def test_package_includes_chunks_imported_from_js(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    makeBuild(dist)
    assert runPackager(monkeypatch, dist, dist) == 0
    with zipfile.ZipFile(dist / "token-watching-1.2.3.zip") as bundle:
        names = set(bundle.namelist())
    assert {"manifest.json", "service-worker-loader.js", "index.html", "assets/background-abc.js",
            "assets/index-def.js", "assets/SignUp-ghi.js"} <= names


#A zip from an earlier run in the same folder, and dotfiles, stay out
def test_package_skips_old_zips_and_dotfiles(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    makeBuild(dist)
    (dist / "token-watching-1.2.2.zip").write_bytes(b"old")
    (dist / ".DS_Store").write_bytes(b"")
    (dist / ".vite").mkdir()
    (dist / ".vite" / "manifest.json").write_text("{}")
    assert runPackager(monkeypatch, dist, dist) == 0
    with zipfile.ZipFile(dist / "token-watching-1.2.3.zip") as bundle:
        names = bundle.namelist()
    assert not [n for n in names if n.endswith(".zip") or n.startswith(".") or "/." in n]


#The manifest's references are still checked: a missing one fails without writing a zip
def test_package_fails_on_missing_manifest_reference(tmp_path, monkeypatch, capsys):
    dist = tmp_path / "dist"
    makeBuild(dist, {"manifest_version": 3, "name": "Token Watching", "version": "1.2.3",
                     "background": {"service_worker": "missing.js"}})
    assert runPackager(monkeypatch, dist, dist) == 1
    assert "missing.js" in capsys.readouterr().out
    assert not list(dist.glob("*.zip"))


@pytest.mark.parametrize("version", ["1.2", "01.2.3"])
def test_package_rejects_bad_versions(tmp_path, monkeypatch, version):
    dist = tmp_path / "dist"
    makeBuild(dist, {"manifest_version": 3, "name": "Token Watching", "version": version})
    assert runPackager(monkeypatch, dist, dist) == (0 if version == "1.2" else 1)


# The zipped manifest drops "key" and the localhost hosts for the Chrome Web Store; the build's own stays as is
def test_package_makes_a_store_manifest(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    makeBuild(dist, {"manifest_version": 3, "name": "Token Watching", "version": "1.2.3", "key": "abc",
                     "host_permissions": ["http://localhost:5173/*", "http://127.0.0.1:8000/*",
                                          "https://claude.ai/*"]})
    assert runPackager(monkeypatch, dist, dist) == 0
    with zipfile.ZipFile(dist / "token-watching-1.2.3.zip") as bundle:
        zipped = json.loads(bundle.read("manifest.json"))
    assert "key" not in zipped and zipped["host_permissions"] == ["https://claude.ai/*"]
    assert "key" in json.loads((dist / "manifest.json").read_text())
