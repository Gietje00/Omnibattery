"""Conservative first-install packages. Never replace local packages or history."""

from pathlib import Path
import re, time, json
from .maintenance import atomic, PACKAGES

ACTIVE = tuple(n for n in PACKAGES if n != "omnibattery_goedkope_reserve_helpers.yaml")
INCLUDE = "packages: !include_dir_named packages"


def install_packages(root):
    root = Path(root).resolve()
    cfg = root / "configuration.yaml"
    folder = root / "packages"
    if cfg.is_symlink() or folder.is_symlink() or not cfg.is_file():
        raise RuntimeError("Onveilige of ontbrekende configuratie; niets gewijzigd.")
    before = cfg.read_bytes()
    text = before.decode()
    found = [n for n in ACTIVE if (folder / n).exists() or (folder / n).is_symlink()]
    if found:
        if len(found) == len(ACTIVE):
            return {"message": "Bestaande packages behouden", "restart_required": False}
        raise RuntimeError(
            "Gedeeltelijke installatie; bestaande packages niet overschreven: "
            + ", ".join(found)
        )
    # Do not silently duplicate a local archive configured outside the standard directory.
    if "omni_energy_archive" in text or "omnibattery_kosten_logboek" in text:
        raise RuntimeError("Bestaande maatwerkconfiguratie gevonden; niets gewijzigd.")
    add_include = False
    if not re.search(
        r"(?m)^[ \t]+packages:[ \t]+!include_dir_named[ \t]+packages[ \t]*(?:#.*)?$",
        text,
    ):
        import yaml

        doc = yaml.compose(text)
        if not isinstance(doc, yaml.MappingNode):
            raise RuntimeError("Onbekende YAML-structuur.")
        if any(k.value == "homeassistant" for k, v in doc.value):
            raise RuntimeError(
                "Voeg onder je bestaande homeassistant: zelf packages: !include_dir_named packages toe; niets gewijzigd."
            )
        if any(k.value == "packages" for k, v in doc.value):
            raise RuntimeError("Onbekende packages-configuratie; niets gewijzigd.")
        add_include = True
    # Other package names can contain our entities. Prefer a conservative stop.
    for p in folder.rglob("*.yaml") if folder.is_dir() else []:
        if p.is_symlink():
            raise RuntimeError("Symlink in packages; handmatige controle vereist.")
        if any(
            marker in p.read_text(errors="replace")
            for marker in (
                "omni_energy_archive",
                "omnibattery_kosten_logboek",
                "omni_fin_logboek_v1",
                "omnibattery_inkoopprijs_allin_v1",
            )
        ):
            raise RuntimeError(
                "Mogelijk bestaand maatwerk in " + p.name + "; niets gewijzigd."
            )
    journal = (
        root
        / "omnibattery"
        / "migration_backups"
        / ("bootstrap-" + str(time.time_ns()))
    )
    journal.mkdir(parents=True, exist_ok=False)
    atomic(journal / "configuration.yaml", before)
    created = []
    marker = folder / "omni_tools_initial_setup.yaml"
    marker_content = b"input_boolean:\n  omni_tools_fresh_install:\n    name: OmniBattery Tools nieuwe installatie\n    initial: true\n"
    if marker.exists() or marker.is_symlink():
        raise RuntimeError("Bestaande installatiemarkering gevonden.")
    try:
        for name in ACTIVE:
            dest = folder / name
            if dest.exists() or dest.is_symlink():
                raise RuntimeError("Package ondertussen aangemaakt: " + name)
            atomic(
                dest,
                (
                    "!include ../custom_components/omnibattery/tools/bundled/"
                    + name
                    + "\n"
                ).encode(),
            )
            created.append(dest)
        atomic(marker, marker_content)
        created.append(marker)
        if add_include:
            if cfg.read_bytes() != before:
                raise RuntimeError("Configuratie ondertussen gewijzigd.")
            atomic(
                cfg,
                before.rstrip()
                + b"\n\nhomeassistant:\n  packages: !include_dir_named packages\n",
            )
        atomic(
            journal / "bootstrap.json",
            json.dumps(
                {
                    "created": [str(p.relative_to(root)) for p in created],
                    "added_include": add_include,
                },
                indent=2,
            ).encode(),
        )
    except BaseException:
        for p in created:
            expected = (
                marker_content
                if p == marker
                else (
                    "!include ../custom_components/omnibattery/tools/bundled/"
                    + p.name
                    + "\n"
                ).encode()
            )
            if p.is_file() and p.read_bytes() == expected:
                p.unlink()
        if (
            add_include
            and cfg.read_bytes()
            == before.rstrip()
            + b"\n\nhomeassistant:\n  packages: !include_dir_named packages\n"
        ):
            atomic(cfg, before)
        raise
    return {
        "message": "Packages aangemaakt; controleer configuratie en herstart Home Assistant",
        "restart_required": True,
        "journal": str(journal),
    }
