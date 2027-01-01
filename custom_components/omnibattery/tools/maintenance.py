"""Explicit, reversible maintenance. No writes to upstream OmniBattery or .storage."""

from pathlib import Path
import argparse, json, shutil, os, sqlite3, time, hashlib
from contextlib import closing

PACKAGES = (
    "omni_energy_archive.yaml",
    "omnibattery_tarieven.yaml",
    "omnibattery_laadplanning_status.yaml",
    "omnibattery_kostenvergelijking.yaml",
    "omnibattery_goedkope_reserve_helpers.yaml",
)
OLD = (
    "omnibattery_161_reparatie",
    "omnibattery_161_reparatie_v2",
    "omnibattery_1_6_1",
    "omnibattery_combined_161",
    "omnibattery_combined_161_backup",
    "omnibattery_goedkope_reserve_1_6_0",
    "omnibattery_horizon_161",
    "omnibattery_horizon_161_backup.py",
    "omnibattery_piekreserve_v1",
    "omnibattery_patch_backups",
    "omnibattery_oude_reserve_broncode.zip",
    "omnibattery_huidige_versie.tar.gz",
    "omnibattery_broncode.txt",
    "omnibattery_controle.txt",
    "omnibattery_onderzoek.txt",
    "omnibattery_onderzoek_2.txt",
    "omnibattery_inventarisatie.txt",
)
BUNDLE = Path(__file__).parent / "bundled"


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".omnitmp")
    if path.is_symlink() or temp.exists() or temp.is_symlink():
        raise RuntimeError(f"Onveilig pad: {path}")
    with temp.open("xb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    temp.replace(path)


def prepare_base(config):
    """Called in HA startup executor, never from CLI with running archive."""
    config = Path(config)
    old = config / "omni_energy_archive"
    central = config / "omnibattery"
    new = central / "data"
    marker = central / "migrate-data.request"
    if central.is_symlink() or new.is_symlink():
        raise RuntimeError("Onveilige archiefmap")
    if old.is_symlink():
        if old.resolve() != new.resolve() or not (new / "energy.sqlite3").is_file():
            raise RuntimeError("Onverwachte archiefverwijzing")
        marker.unlink(missing_ok=True)
        return new
    if old.exists() and new.exists():
        raise RuntimeError(
            "Twee archiefmappen gevonden; geen automatische samenvoeging"
        )
    if not marker.exists():
        return new if new.exists() else old
    if not old.exists():
        if (new / "energy.sqlite3").exists():
            old.symlink_to(new, target_is_directory=True)
            marker.unlink()
            return new
        raise RuntimeError("Oorspronkelijk archief ontbreekt; migratie afgebroken")
    db = old / "energy.sqlite3"
    if not db.is_file() or db.is_symlink():
        raise RuntimeError("Oorspronkelijke database ontbreekt")
    # consistent standalone snapshot, even with SQLite WAL; old code retained until rollback
    backups = central / "migration_backups"
    backups.mkdir(parents=True, exist_ok=True)
    backup = backups / f"energy-before-{time.time_ns()}.sqlite3"
    with closing(sqlite3.connect(db)) as src, closing(sqlite3.connect(backup)) as dst:
        src.backup(dst)
        if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("Databasecontrole mislukt")
    old.rename(new)
    try:
        old.symlink_to(new, target_is_directory=True)
    except BaseException:
        new.rename(old)
        raise
    marker.unlink()
    return new


def references(config):
    files = [
        config / x
        for x in (
            "configuration.yaml",
            "automations.yaml",
            "scripts.yaml",
            "scenes.yaml",
        )
    ]
    files.extend((config / "packages").rglob("*.yaml"))
    # Dashboard is read only, do not access registry credentials.
    files.extend((config / ".storage").glob("lovelace*"))
    return "\n".join(
        p.read_text(errors="replace")
        for p in files
        if p.is_file() and not p.is_symlink()
    )


def migrate(config, apply=False):
    config = Path(config).resolve()
    central = config / "omnibattery"
    packages = config / "packages"
    if central.is_symlink() or packages.is_symlink():
        raise RuntimeError("Onveilige configuratiemap")
    if (
        "packages: !include_dir_named packages"
        not in (config / "configuration.yaml").read_text()
    ):
        raise RuntimeError("Onbekende packages-include; geen wijziging")
    refs = references(config)
    planned = []
    updates = []
    for name in PACKAGES:
        src = packages / name
        dest = central / "packages" / name
        pointer = f"!include ../omnibattery/packages/{name}\n".encode()
        if src.is_symlink() or dest.is_symlink():
            raise RuntimeError(f"Onveilig bestand: {name}")
        if not src.is_file():
            planned.append(f"ONTBREEKT: {src} (niet aangemaakt)")
            continue
        current = src.read_bytes()
        if current == pointer:
            if not dest.is_file():
                raise RuntimeError(f"Ontbrekende include: {dest}")
            planned.append(f"AL CENTRAAL: {name}")
            continue
        if dest.exists():
            raise RuntimeError(f"Doel bestaat: {dest}")
        original = (BUNDLE / "original" / name).read_bytes()
        updated = (BUNDLE / name).read_bytes()
        managed = current.strip() == original.strip()
        managed_pointer = f"!include ../../custom_components/omnibattery/tools/bundled/{name}\n".encode()
        updates.append((src, dest, pointer, managed_pointer if managed else current))
        planned.append(
            f"CENTRALISEREN {name}"
            + (" + pakketupdate" if managed else " (lokale versie behouden)")
        )
    moves = []
    for name in OLD:
        src = config / name
        dest = central / "archief" / "oude_versies" / name
        if not src.exists() or src.is_symlink():
            continue
        if name in refs or dest.exists():
            planned.append(f"OVERSLAAN: {name} (verwijzing of doel aanwezig)")
            continue
        moves.append((src, dest))
        planned.append(f"ARCHIVEREN: {name}")
    if not apply:
        return planned
    backup = central / "migration_backups" / str(time.time_ns())
    backup.mkdir(parents=True)
    journal = backup / "journal.json"
    entries = []

    def record():
        atomic(journal, json.dumps(entries, indent=2).encode())

    try:
        for src, dest, pointer, content in updates:
            saved = backup / src.name
            shutil.copy2(src, saved)
            entries.append(
                {
                    "kind": "package",
                    "src": str(src.relative_to(config)),
                    "dest": str(dest.relative_to(config)),
                    "backup": saved.name,
                    "pointer": pointer.decode(),
                    "installed_sha256": hashlib.sha256(content).hexdigest(),
                }
            )
            record()
            atomic(dest, content)
            atomic(src, pointer)
        for src, dest in moves:
            dest.parent.mkdir(parents=True, exist_ok=True)
            entries.append(
                {
                    "kind": "move",
                    "src": str(src.relative_to(config)),
                    "dest": str(dest.relative_to(config)),
                }
            )
            record()
            src.rename(dest)
        if (config / "omni_energy_archive" / "energy.sqlite3").is_file() and not (
            config / "omni_energy_archive"
        ).is_symlink():
            atomic(
                central / "migrate-data.request", b"Migrate at next archive startup\n"
            )
        planned.append(f"JOURNAL: {journal}")
    except BaseException:
        print(f"Migratie onderbroken. Herstel met rollback {journal}.")
        raise
    return planned


def rollback(config, journal):
    config = Path(config).resolve()
    journal = Path(journal).resolve()
    central = config / "omnibattery"
    if not journal.is_relative_to(central / "migration_backups"):
        raise RuntimeError("Onbekend journalpad")
    for item in reversed(json.loads(journal.read_text())):
        src = config / item["src"]
        dest = config / item["dest"]
        if (
            src.is_symlink()
            or dest.is_symlink()
            or not src.resolve().is_relative_to(config)
            or not dest.resolve().is_relative_to(config)
        ):
            raise RuntimeError("Onveilig journalpad")
        if item["kind"] == "move":
            if dest.exists() and not src.exists():
                dest.rename(src)
        elif item["kind"] == "package":
            saved = journal.parent / item["backup"]
            if src.is_file() and src.read_text() == item["pointer"]:
                atomic(src, saved.read_bytes())
            elif src.exists() and src.read_bytes() != saved.read_bytes():
                raise RuntimeError(f"Lokale wijziging: {src}")
            # Preserve the centralized version too, but remove a matching managed copy
            # from the active path so migration can be retried.
            if dest.is_file() and hashlib.sha256(
                dest.read_bytes()
            ).hexdigest() == item.get("installed_sha256"):
                archived = journal.parent / ("central-" + dest.name)
                if not archived.exists():
                    dest.rename(archived)
    (central / "migrate-data.request").unlink(missing_ok=True)
    return [
        "YAML en oude bestanden hersteld; database en historische data blijven intact."
    ]


def archive_old_files(config):
    """Archive only known retired files; never touch packages or databases."""
    config = Path(config).resolve()
    central = config / "omnibattery"
    folder = central / "archief" / "oude_versies"
    backups = central / "migration_backups"
    for p in (central, central / "archief", folder, backups):
        if p.is_symlink():
            raise RuntimeError("Onveilige archiefmap")
    refs = references(config)
    for p in (central / "packages").rglob("*.yaml"):
        if p.is_file() and not p.is_symlink():
            refs += "\n" + p.read_text(errors="replace")
    moves = []
    notes = []
    for name in OLD:
        src = config / name
        dest = folder / name
        if not src.exists():
            continue
        if src.is_symlink() or dest.exists() or dest.is_symlink() or name in refs:
            notes.append("OVERSLAAN: " + name)
            continue
        moves.append((src, dest))
    if not moves:
        return notes or ["Geen oude bestanden gevonden."]
    folder.mkdir(parents=True, exist_ok=True)
    backup = backups / str(time.time_ns())
    backup.mkdir(parents=True)
    journal = backup / "journal.json"
    entries = [
        {
            "kind": "move",
            "src": str(src.relative_to(config)),
            "dest": str(dest.relative_to(config)),
        }
        for src, dest in moves
    ]
    atomic(journal, json.dumps(entries, indent=2).encode())
    for src, dest in moves:
        if dest.exists() or dest.is_symlink() or src.is_symlink():
            raise RuntimeError(
                "Bestand tussentijds gewijzigd; journal: " + str(journal)
            )
        src.rename(dest)
        notes.append("GEARCHIVEERD: " + src.name)
    return notes + ["JOURNAL: " + str(journal)]


RESERVE_IDS = (
    "omnibattery_goedkope_reserve",
    "omnibattery_reserve_doel_soc",
    "omnibattery_reserve_max_inkoopprijs",
    "omnibattery_reserve_min_besparing",
    "omnibattery_reserve_goedkoopste_deel",
)


def retire_reserve(config, apply=False):
    config = Path(config).resolve()
    central = config / "omnibattery"
    name = PACKAGES[-1]
    src = config / "packages" / name
    if not src.exists():
        return ["Reservepackage is al afwezig."]
    if src.is_symlink() or central.is_symlink():
        raise RuntimeError("Onveilige map")
    paths = [
        config / x
        for x in (
            "configuration.yaml",
            "automations.yaml",
            "scripts.yaml",
            "scenes.yaml",
        )
    ]
    paths += (
        list((config / "packages").rglob("*.yaml"))
        + list((central / "packages").rglob("*.yaml"))
        + list((config / ".storage").glob("lovelace*"))
        + list((config / "custom_components" / "omnibattery").rglob("*.py"))
    )
    skip = {src, central / "packages" / name}
    matches = []
    for path in paths:
        if path in skip or not path.is_file() or path.is_symlink():
            continue
        if any(x in path.read_text(errors="replace") for x in RESERVE_IDS):
            matches.append(str(path))
    if matches:
        return ["NIET UITGEFASEERD: verwijzingen gevonden", *matches]
    if not apply:
        return [
            "Reservepackage kan worden gearchiveerd. Gebruik retire-reserve --apply na dashboardcontrole."
        ]
    backup = central / "migration_backups" / str(time.time_ns())
    backup.mkdir(parents=True)
    dest = backup / name
    journal = backup / "journal.json"
    atomic(
        journal,
        json.dumps(
            [
                {
                    "kind": "move",
                    "src": str(src.relative_to(config)),
                    "dest": str(dest.relative_to(config)),
                }
            ],
            indent=2,
        ).encode(),
    )
    src.rename(dest)
    return [
        f"Reservepackage gearchiveerd; controleer YAML en herstart handmatig. JOURNAL: {journal}"
    ]


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--config", default="/config")
    p.add_argument(
        "command",
        choices=["plan", "migrate", "rollback", "dashboard", "retire-reserve"],
    )
    p.add_argument("--journal")
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()
    if args.command == "dashboard":
        from dashboard import export_dashboard

        print(export_dashboard(Path(args.config)))
    elif args.command == "retire-reserve":
        print("\n".join(retire_reserve(args.config, args.apply)))
    elif args.command == "rollback":
        if not args.journal:
            p.error("--journal verplicht")
        print("\n".join(rollback(args.config, args.journal)))
    else:
        print("\n".join(migrate(args.config, args.command == "migrate")))
