"""Prepare the previous packages for one OmniBattery config entry, with backups."""

import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .bootstrap import ACTIVE, install_packages
from .maintenance import BUNDLE, PACKAGES, atomic

OLD = "custom_components/omni_energy_archive/bundled/"
NEW = "custom_components/omnibattery/tools/bundled/"
PLATFORM = re.compile(r"(?m)^[ \t]*-[ \t]*platform:[ \t]*['\"]?omni_energy_archive\b")
HEADER = re.compile(
    r"(?m)^sensor:[ \t]*\r?\n[ \t]*-[ \t]*platform:[ \t]*omni_energy_archive[ \t]*\r?\n(?=[a-zA-Z_])"
)


def _safe(root, path):
    if any(p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(root)):
        raise ValueError(f"Controleer de symbolische koppeling bij {path.name}.")


def _snapshot(root, journal):
    old = root / "omni_energy_archive"
    new = root / "omnibattery" / "data"
    _safe(root, new)
    if old.is_symlink() and (
        old.resolve() != new.resolve() or not (new / "energy.sqlite3").is_file()
    ):
        raise ValueError("Controleer de archiefverwijzing.")
    if not old.is_symlink() and old.exists() and new.exists():
        raise ValueError("Er zijn twee archieven. Controleer eerst de databasepaden.")
    path = (new if new.exists() else old) / "energy.sqlite3"
    _safe(root, path)
    if not path.exists():
        return
    with (
        closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db,
        closing(sqlite3.connect(journal / "energy.sqlite3")) as backup,
    ):
        db.backup(backup)
        if backup.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("De controle van de archiefback-up is mislukt.")


def restore_packages(root, journal):
    """Only revert our own changed files if no one has edited them since."""
    root, journal = Path(root), Path(journal)
    changes = json.loads((journal / "changes.json").read_text())
    for name in changes:
        dest = root / name
        _safe(root, dest)
        if dest.read_bytes() not in (
            (journal / "before" / name).read_bytes(),
            (journal / "after" / name).read_bytes(),
        ):
            raise ValueError(f"Ondertussen aangepast: {name}")
    for name in changes:
        atomic(root / name, (journal / "before" / name).read_bytes())


def prepare_packages(root):
    root = Path(root).resolve()
    cfg = root / "configuration.yaml"
    folder = root / "packages"
    central = root / "omnibattery"
    common = central / "packages"
    for path in (cfg, folder, common, central / "migration_backups"):
        _safe(root, path)
    text = cfg.read_text()
    if OLD in text or PLATFORM.search(text):
        raise ValueError(
            "Handmatige archiefconfiguratie in configuration.yaml. Zie de overstapgids."
        )
    changes = {}
    seen = set()
    for base in (folder, common):
        for path in base.rglob("*.yaml"):
            _safe(root, path)
            before = path.read_bytes()
            raw = before.decode()
            result = raw
            if path.parent == base and path.name in PACKAGES:
                if base == folder:
                    seen.add(path.name)
                prefix = "../" if base == folder else "../../"
                if raw.strip() == f"!include {prefix}{OLD}{path.name}":
                    result = raw.replace(OLD, NEW)
                elif (
                    base == folder
                    and raw.strip() == f"!include ../omnibattery/packages/{path.name}"
                ):
                    if not (common / path.name).is_file():
                        raise ValueError(f"Verwijzing ontbreekt: {path.name}")
                elif (
                    before.strip()
                    == (BUNDLE / "original" / path.name).read_bytes().strip()
                ):
                    result = f"!include {prefix}{NEW}{path.name}\n"
                elif path.name == "omni_energy_archive.yaml":
                    # Preserve local additions and helper values in copied packages.
                    result = HEADER.sub("", raw, count=1)
            if OLD in result or PLATFORM.search(result):
                raise ValueError(
                    f"Controleer de afwijkende archiefconfiguratie in {path.name}."
                )
            if result != raw:
                changes[path] = (before, result.encode())
    if not seen:
        if changes:
            raise ValueError(
                "Losse centrale packages gevonden. Controleer eerst de verwijzingen."
            )
        return install_packages(root)
    if not set(ACTIVE).issubset(seen) or not re.search(
        r"(?m)^[ \t]+packages:[ \t]+!include_dir_named[ \t]+packages[ \t]*(?:#.*)?$",
        text,
    ):
        raise ValueError(
            "Geen volledige standaardinstallatie. Controleer de packages volgens de overstapgids."
        )
    journal = central / "migration_backups" / ("tools-" + str(time.time_ns()))
    journal.mkdir(parents=True, exist_ok=False)
    _snapshot(root, journal)
    atomic(journal / "configuration.yaml", cfg.read_bytes())
    for path, (before, after) in changes.items():
        name = path.relative_to(root)
        atomic(journal / "before" / name, before)
        atomic(journal / "after" / name, after)
    atomic(
        journal / "changes.json",
        json.dumps([str(p.relative_to(root)) for p in changes]).encode(),
    )
    written = []
    try:
        for path, (before, after) in changes.items():
            if path.read_bytes() != before:
                raise ValueError(f"Ondertussen aangepast: {path.name}")
            atomic(path, after)
            written.append(path)
    except BaseException:
        for path in reversed(written):
            if path.read_bytes() == changes[path][1]:
                atomic(path, changes[path][0])
        raise
    return {
        "message": "Overstap voorbereid. Controleer de configuratie en herstart Home Assistant.",
        "restart_required": True,
        "journal": str(journal),
    }
