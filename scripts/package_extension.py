"""
Validates manifest.json and packages the browser extension into a zip.

The extension is built with Vite (`npm run build`), so this packages the build
output in extension/dist/ rather than the sources, and the agents, dashboard, etc. never ship.
Every file in the build output is included: Vite splits the code into chunks that
load each other from inside JS, which the manifest and HTML never name. The files
the manifest and its HTML pages reference are still checked to exist.

Usage: python scripts/package_extension.py [--check-version vX.Y.Z]
       [--src extension/dist] [--out extension/dist]
"""
import argparse
import json
import re
import sys
import zipfile
from html.parser import HTMLParser
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
REQUIRED_KEYS = ("manifest_version", "name", "version")


class _RefParser(HTMLParser):
    """Collects local src/href references from an HTML page."""

    def __init__(self):
        super().__init__()
        self.refs = []

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key in ("src", "href") and value and not re.match(r"^(\w+:|//|#)", value):
                self.refs.append(value.split("?")[0].split("#")[0])


def manifestRefs(manifest: dict) -> set[str]:
    """Returns every file path the manifest points at."""
    refs = set()

    def addIcons(icons):
        if isinstance(icons, str):
            refs.add(icons)
        elif isinstance(icons, dict):
            refs.update(icons.values())

    addIcons(manifest.get("icons"))
    for key in ("action", "browser_action", "page_action"):
        action = manifest.get(key, {})
        addIcons(action.get("default_icon"))
        if action.get("default_popup"):
            refs.add(action["default_popup"])
    background = manifest.get("background", {})
    if background.get("service_worker"):
        refs.add(background["service_worker"])
    refs.update(background.get("scripts", []))
    for script in manifest.get("content_scripts", []):
        refs.update(script.get("js", []))
        refs.update(script.get("css", []))
    for key in ("options_page", "devtools_page"):
        if manifest.get(key):
            refs.add(manifest[key])
    for key in ("options_ui", "side_panel"):
        page = manifest.get(key, {}).get("page") or manifest.get(key, {}).get("default_path")
        if page:
            refs.add(page)
    for entry in manifest.get("web_accessible_resources", []):
        resources = entry.get("resources", []) if isinstance(entry, dict) else [entry]
        refs.update(resources)
    return {r.lstrip("/") for r in refs}


def collectFiles(root: Path, manifest: dict) -> tuple[set[Path], list[str]]:
    """Resolves manifest refs plus nested HTML refs; returns (files, errors)."""
    files, errors = {root / "manifest.json"}, []
    pending = []
    for ref in manifestRefs(manifest):
        if "*" in ref:
            pending.extend((str(m.relative_to(root)), "manifest.json")
                           for m in root.glob(ref) if m.is_file())
        else:
            pending.append((ref, "manifest.json"))
    while pending:
        ref, source = pending.pop()
        # "/x" is relative to the extension root, not the filesystem root
        if source == "manifest.json" or ref.startswith("/"):
            base = root
        else:
            base = (root / source).parent
        path = (base / ref.lstrip("/")).resolve()
        if not path.is_relative_to(root):
            errors.append(f"{source} references a file outside the repo: {ref}")
            continue
        if not path.is_file():
            errors.append(f"{source} references a missing file: {ref}")
            continue
        if path in files:
            continue
        files.add(path)
        if path.suffix == ".html":
            parser = _RefParser()
            parser.feed(path.read_text(encoding="utf-8"))
            rel = str(path.relative_to(root))
            pending.extend((r, rel) for r in parser.refs)
    return files, errors


def buildFiles(root: Path) -> list[Path]:
    """Every file in the build output, minus dotfiles and zips (earlier packages)."""
    return sorted(p for p in root.rglob("*") if p.is_file() and p.suffix != ".zip"
                  and not any(part.startswith(".") for part in p.relative_to(root).parts))


def storeManifest(manifest: dict) -> dict:
    """The manifest for the Chrome Web Store: no "key" (the store refuses it and gives its own ID)
    and no localhost hosts (only the local dev backend and sign-in page live there)."""
    store = {k: v for k, v in manifest.items() if k != "key"}
    store["host_permissions"] = [host for host in manifest.get("host_permissions", [])
                                 if not re.match(r"https?://(localhost|127\.0\.0\.1)[:/]", host)]
    return store


def main() -> int:
    """Entry point."""
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--check-version",
                      help="fail unless manifest version matches (e.g. a git tag)")
    args.add_argument("--src", default="extension/dist",
                      help="directory holding the built extension (run `npm run build` first)")
    args.add_argument("--out", default="extension/dist", help="output directory for the zip")
    opts = args.parse_args()

    root = (REPO / opts.src).resolve()
    if not (root / "manifest.json").is_file():
        print(f"::error::{root / 'manifest.json'} not found; run `npm run build` first")
        return 1
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    errors = [f"manifest.json is missing '{k}'" for k in REQUIRED_KEYS if k not in manifest]
    if manifest.get("manifest_version") != 3:
        errors.append("manifest_version must be 3 (Chrome Web Store rejects MV2)")
    version = str(manifest.get("version", ""))
    if not re.fullmatch(r"(0|[1-9]\d*)(\.(0|[1-9]\d*)){0,3}", version):
        errors.append(f"version '{version}' must be 1-4 dot-separated integers "
                      "without leading zeros")
    if opts.check_version and opts.check_version.lstrip("v") != version:
        errors.append(f"tag {opts.check_version} does not match manifest version {version}")

    _, fileErrors = collectFiles(root, manifest)
    errors.extend(fileErrors)
    if errors:
        for error in errors:
            print(f"::error::{error}")
        return 1

    files = buildFiles(root)
    outDir = REPO / opts.out
    outDir.mkdir(parents=True, exist_ok=True)
    zipPath = outDir / f"token-watching-{version}.zip"
    with zipfile.ZipFile(zipPath, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in files:
            if path == root / "manifest.json":
                bundle.writestr("manifest.json", json.dumps(storeManifest(manifest), indent=2))
            else:
                bundle.write(path, path.relative_to(root))
    print(f"Packaged {len(files)} files -> {zipPath}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
