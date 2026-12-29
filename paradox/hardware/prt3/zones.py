"""Reconcile the app's startup options, PRT3 label replies and saved zone history."""

from dataclasses import asdict, dataclass
import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Optional

from paradox.config import (
    PRT3_DEVICE_CLASSES,
    PRT3_REVIEW_CONFIRMED,
    PRT3_REVIEW_PENDING,
    _prt3_zone_classes,
    prt3_zone_options,
)
from paradox.lib.utils import sanitize_key

from . import supervisor

logger = logging.getLogger("PAI").getChild(__name__)


@dataclass
class Zone:
    device_class: str = "motion"
    # None means there has never been a valid reply. "" is a valid blank name.
    label: Optional[str] = None
    previous: Optional[str] = None
    visible: bool = False
    offered: bool = False

    def observe(self, label, confirmation):
        if self.label is not None and self.label != label:
            self.previous = self.label
            self.offered = False
        elif self.offered and confirmation == PRT3_REVIEW_CONFIRMED:
            self.previous = None
            self.offered = False
        self.label = label


def _read(path):
    try:
        original = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, None
    data = json.loads(original)
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("Unknown zone history format")
    entries = data.get("zones")
    if not isinstance(entries, dict):
        raise ValueError("Invalid zone history")
    zones = {}
    for key, entry in entries.items():
        zone = Zone(**entry)
        if (
            not 1 <= int(key) <= 192
            or zone.device_class not in PRT3_DEVICE_CLASSES
            or not isinstance(zone.label, (str, type(None)))
            or not isinstance(zone.previous, (str, type(None)))
            or type(zone.visible) is not bool
            or type(zone.offered) is not bool
        ):
            raise ValueError("Invalid zone history entry")
        zones[int(key)] = zone
    return zones, original


def _save(path, zones, original):
    data = {"version": 1, "zones": {n: asdict(z) for n, z in zones.items()}}
    serialized = json.dumps(data, sort_keys=True)
    if serialized == original:
        return original
    temp = NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with temp:
            temp.write(serialized.encode())
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)
    return serialized


def _reconcile(zones, selected, labels, fields, legacy):
    for number, device_class in legacy.items():
        zones.setdefault(number, Zone()).device_class = device_class

    desired = {}
    diagnostic = {"active": [], "suspended": []}
    for number in range(1, 193):
        key = f"{number:03d}"
        class_key = f"PRT3_ZONE_{key}_CLASS"
        review_key = f"PRT3_ZONE_{key}_REVIEW"
        included = number in selected
        if number not in zones:
            if not included or (number not in labels and class_key not in fields):
                continue
            zones[number] = Zone(visible=True)
        zone = zones[number]
        # Accept edits made alongside a filter change, never hidden YAML overrides.
        if zone.visible and class_key in fields:
            zone.device_class = fields[class_key]
        zone.visible = included
        if not included:
            zone.offered = False
            if zone.previous is not None:
                diagnostic["suspended"].append(key)
            continue

        if number in labels:
            zone.observe(labels[number]["label"], fields.get(review_key))
        desired[class_key] = zone.device_class
        if zone.previous is not None:
            desired[review_key] = PRT3_REVIEW_PENDING
            diagnostic["active"].append({
                "zone": key,
                "old_name": zone.previous,
                "new_name": zone.label,
                "device_class": zone.device_class,
            })
    return desired, diagnostic


def synchronize(cfg, directory, selected, labels):
    """Run once before discovery. Never write resolved startup options to Supervisor."""
    port = sanitize_key(cfg.PRT3_SERIAL_PORT) or "prt3"
    path = Path(directory) / f"prt3_zones_{port}.json"
    try:
        zones, original = _read(path)
    except (OSError, ValueError, TypeError):
        logger.error("PRT3: unreadable zone history, keeping the file and app options intact")
        return None

    raw = None
    legacy = {}
    try:
        snapshot = supervisor.read_options()
        # Removed schema options may still exist in the raw user settings.
        legacy = _prt3_zone_classes(snapshot.get("PRT3_ZONE_CLASSES", []))
        if (
            prt3_zone_options(snapshot) != cfg.prt3_zone_options
            or snapshot.get("LIMITS") != cfg.LIMITS
            or snapshot.get("PRT3_MAX_ZONES") != cfg.PRT3_MAX_ZONES
            or snapshot.get("PRT3_SERIAL_PORT") != cfg.PRT3_SERIAL_PORT
        ):
            raise supervisor.SupervisorError
        raw = snapshot
    except (supervisor.SupervisorError, ValueError, TypeError):
        logger.warning("PRT3: app options unavailable or changed, skipping options update")

    desired, diagnostic = _reconcile(zones, set(selected), labels, cfg.prt3_zone_options, legacy)
    cfg.prt3_zone_classes = {n: z.device_class for n, z in zones.items() if z.visible}
    for number, zone in zones.items():
        if zone.visible and zone.label is not None and number not in labels:
            labels[number] = {"id": number, "key": f"{number:03d}", "label": zone.label}

    try:
        # Commit the history before hiding fields or consuming a confirmation.
        saved = _save(path, zones, original)
        if raw is not None:
            updated = {
                k: v for k, v in raw.items()
                if k not in cfg.prt3_zone_options and k != "PRT3_ZONE_CLASSES"
            }
            updated.update(desired)
            supervisor.replace_options(raw, updated)
            # A failed POST must never allow a stale confirmation on the next boot.
            newly_offered = [
                z for z in zones.values() if z.visible and z.previous is not None and not z.offered
            ]
            if newly_offered:
                for zone in newly_offered:
                    zone.offered = True
                _save(path, zones, saved)
    except supervisor.SupervisorError:
        logger.warning("PRT3: cannot update app options, retrying on next startup")
    except OSError:
        logger.error("PRT3: cannot save zone history, check app data storage")
    return diagnostic
