"""Build a reproducible, allowlisted BSGW Connect ZIP for manual EDMC tests.

The archive contains only public plugin source and its README. Never package
the Windows profile, pending Journal events, EDMC settings or personal keys.
This script does not upload, publish or enable the plugin.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


PLUGIN_FILES = ("__init__.py", "client.py", "load.py", "overlay.py", "overlay_names.json", "station_client.py", "carrier_client.py", "carrier_backfill.py", "updater.py", "hud_data.py", "hud_engine.py", "hud_view.py", "hud_settings.py", "supply_core.js", "supply_host.js", "icons_core.js", "presentation_core.js", "hud_icons.py", "icon-map.json", "hud_presenter.py", "hud_control.py", "modules.py", "powerplay_lane.py", "powerplay_journal.py", "operation_journal.py", "planetary.py")
PLUGIN_FILES += tuple('assets/'+name for name in ('OFL.txt','Montserrat-OFL.txt','Montserrat-Regular.ttf','Montserrat-Bold.ttf','lt-gram-400.ttf','lt-gram-500.ttf','lt-gram-700.ttf','lt-gram-800.ttf','bsgw-emblem.png','emblem-44.png','icons-sources.json','station-carrier.png','station-coriolis.png','station-orbis.png','station-ocellus.png','station-outpost.png','station-surface.png','station-settlement.png','station-megaship.png','station-asteroid.png','station-orbital-installation.png','station-dodec.png','station-ground-installation.png','construction-generic.png','hud-settings.png','hud-lock.png','hud-unlock.png','hud-controls-source.json')) + ("README_RU.md",)

PLUGIN_DIRECTORY = Path(__file__).resolve().parent / "BSGWConnect"
ZIP_TIMESTAMP = (2026, 1, 1, 0, 0, 0)


class PackageError(ValueError):
    """The candidate plugin archive is incomplete or inconsistent."""


def _declared_version(path: Path) -> str:
    """Read a literal VERSION without importing Tk, EDMC or the plugin."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "VERSION"
            for target in node.targets
        ):
            if not isinstance(node.value, ast.Constant) or not isinstance(node.value.value, str):
                raise PackageError(f"VERSION must be a literal string in {path.name}")
            found.append(node.value.value)
    if len(found) != 1 or not found[0]:
        raise PackageError(f"Expected exactly one VERSION in {path.name}")
    return found[0]


def build_archive(output: Path, *, source_dir: Path = PLUGIN_DIRECTORY) -> tuple[str, str]:
    """Create a fresh ZIP; return (version, sha256). Existing ZIPs are never overwritten."""
    source_dir = Path(source_dir)
    output = Path(output)
    if output.suffix.lower() != ".zip":
        raise PackageError("Output filename must end in .zip")
    if output.resolve().is_relative_to(source_dir.resolve()):
        raise PackageError("Keep the archive outside the EDMC plugin directory")
    files = []
    for name in PLUGIN_FILES:
        candidate = source_dir / name
        if not candidate.is_file() or candidate.is_symlink() or any((source_dir / parent).is_symlink() for parent in Path(name).parents if str(parent)!='.') :
            raise PackageError(f"Required regular plugin file missing: {name}")
        files.append((name, candidate.read_bytes()))
    client_version = _declared_version(source_dir / "client.py")
    loader_version = _declared_version(source_dir / "load.py")
    if client_version != loader_version:
        raise PackageError("The client and EDMC loader VERSION values differ")

    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with ZipFile(output, mode="x", compression=ZIP_DEFLATED, compresslevel=9) as archive:
            for name, content in files:
                info = ZipInfo(f"BSGWConnect/{name}", date_time=ZIP_TIMESTAMP)
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                info.compress_type = ZIP_DEFLATED
                archive.writestr(info, content, compress_type=ZIP_DEFLATED, compresslevel=9)
    except FileExistsError as exc:
        raise PackageError(f"Archive already exists, choose another output: {output}") from exc
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    return client_version, digest


def main() -> int:
    parser = argparse.ArgumentParser(description="Build BSGW Connect EDMC ZIP")
    parser.add_argument("--output", type=Path, required=True, help="New .zip path; existing files are not replaced")
    args = parser.parse_args()
    try:
        version, digest = build_archive(args.output)
    except (PackageError, OSError, SyntaxError) as exc:
        parser.error(str(exc))
    print(f"BSGW Connect {version}: {args.output}")
    print(f"SHA-256: {digest}")
    print("Local package only. Not a public release or VPS deployment.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
