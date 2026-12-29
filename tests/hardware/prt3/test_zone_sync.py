"""Boot PAI repeatedly against fake self-options and a real temporary data directory."""

from copy import deepcopy
from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from paradox.config import Config, config as cfg
from paradox.hardware.prt3 import supervisor, zones
from paradox.hardware.prt3.adapter import labels_dict_from_replies
from paradox.hardware.prt3.panel import PRT3Panel
from paradox.hardware.prt3.parser import parse_line


class App:
    def __init__(self, directory):
        self.directory = directory
        self.options = dict(
            CONNECTION_TYPE="PRT3", LIMITS={"zone": "auto"}, PRT3_MAX_ZONES=192,
            PRT3_SERIAL_PORT="/dev/test", MQTT_PASSWORD="!secret broker",
            PRT3_USER_CODE="!secret panel_code",
        )
        self.writes = 0
        self.fail = False

    def request(self, endpoint, options=None):
        if endpoint == "info":
            return {"options": deepcopy(self.options)}
        assert endpoint == "options"
        if self.fail:
            raise supervisor.SupervisorError
        assert options["MQTT_PASSWORD"] == "!secret broker"
        assert options["PRT3_USER_CODE"] == "!secret panel_code"
        self.options = options
        self.writes += 1

    def boot(self, names, selected=range(1, 193)):
        startup = dict(self.options, MQTT_PASSWORD="resolved-password", PRT3_USER_CODE="098171")
        startup.pop("PRT3_ZONE_CLASSES", None)
        path = self.directory / "options.json"
        path.write_text(json.dumps(startup, ensure_ascii=False), encoding="utf-8")
        self.config = Config()
        self.config.load(str(path))
        self.labels = labels_dict_from_replies(
            parse_line(f"ZL{n:03d}{label:<16}") for n, label in names.items()
        ).get("zone", {})
        return zones.synchronize(self.config, self.directory, selected, self.labels)


@pytest.fixture
def app(monkeypatch, tmp_path):
    app = App(tmp_path)
    monkeypatch.setattr(supervisor, "_request", app.request)
    return app


EMPTY = {"active": [], "suspended": []}


def test_migration_partial_read_and_no_rewrites(app):
    app.options["PRT3_ZONE_CLASSES"] = [{"zones": "2,4-6", "device_class": "door"}]
    assert app.boot({2: "", 7: "Porch"}, [2, 4, 7, 8]) == EMPTY
    assert app.config.prt3_zone_classes == {2: "door", 4: "door", 7: "motion"}
    assert "PRT3_ZONE_CLASSES" not in app.options
    assert "PRT3_ZONE_005_CLASS" not in app.options
    assert "PRT3_ZONE_008_CLASS" not in app.options
    assert app.boot({4: "Door", 7: "Porch"}) == EMPTY
    assert app.config.prt3_zone_classes == {2: "door", 4: "door", 5: "door", 6: "door", 7: "motion"}
    assert app.labels[2] == {"key": "002", "id": 2, "label": ""}
    path, = app.directory.glob("prt3_zones_*.json")
    before = path.stat().st_mtime_ns
    for private in ("!secret", "098171", "resolved-password", "MQTT_PASSWORD"):
        assert private not in path.read_text()
    assert app.boot({4: "Door", 7: "Porch"}) == EMPTY
    assert app.writes == 2 and path.stat().st_mtime_ns == before


@pytest.mark.parametrize("old,new", [
    ("Door", "door"), ("A B", "A  B"), ("Door", " Door"), ("Door", "Door!"),
    ("Door", ""), ("", "Door"),
])
def test_each_detectable_change_needs_confirmation(app, old, new):
    assert app.boot({17: old}) == EMPTY
    app.options["PRT3_ZONE_017_REVIEW"] = "Vérifiée"
    app.options["PRT3_ZONE_017_CLASS"] = "door"
    pending = app.boot({17: new})
    assert pending == {"active": [{
        "zone": "017", "old_name": old, "new_name": new, "device_class": "door"
    }], "suspended": []}
    assert app.options["PRT3_ZONE_017_REVIEW"] == "À vérifier"
    assert app.boot({}) == pending
    assert app.boot({17: new}) == pending
    app.options["PRT3_ZONE_017_CLASS"] = "window"
    assert app.boot({17: new})["active"][0]["device_class"] == "window"
    app.options["PRT3_ZONE_017_REVIEW"] = "Vérifiée"
    assert app.boot({17: new}) == EMPTY
    assert "PRT3_ZONE_017_REVIEW" not in app.options


def test_suspend_then_resume_with_hidden_fields_and_partial_confirmation(app):
    app.boot({17: "A", 18: "", 21: "B"})
    app.options["PRT3_ZONE_017_CLASS"] = "window"
    assert [r["zone"] for r in app.boot({17: "C", 21: "D"})["active"]] == ["017", "021"]
    suspended = app.boot({21: "D"}, [21])
    assert suspended["suspended"] == ["017"]
    assert [r["zone"] for r in suspended["active"]] == ["021"]
    assert not any(k.startswith("PRT3_ZONE_017_") for k in app.options)
    app.options.update(PRT3_ZONE_017_CLASS="heat", PRT3_ZONE_017_REVIEW="Vérifiée",
                       PRT3_ZONE_021_REVIEW="Vérifiée")
    assert app.boot({21: "D"}, [21]) == {"active": [], "suspended": ["017"]}
    app.options["PRT3_ZONE_017_REVIEW"] = "Vérifiée"
    restored = app.boot({17: "C"})
    assert restored["suspended"] == []
    assert restored["active"] == [{
        "zone": "017", "old_name": "A", "new_name": "C", "device_class": "window"
    }]
    app.boot({}, [])
    assert app.boot({17: "E"})["active"][0]["old_name"] == "C"
    app.options["PRT3_ZONE_017_REVIEW"] = "Vérifiée"
    assert app.boot({17: "E"}) == EMPTY


def test_newer_rename_and_failed_reset_cannot_reuse_confirmation(app):
    app.boot({17: "A", 21: "B"})
    app.boot({17: "C", 21: "D"})
    app.options.update(PRT3_ZONE_017_REVIEW="Vérifiée", PRT3_ZONE_021_REVIEW="Vérifiée")
    app.fail = True
    latest = app.boot({17: "A", 21: "D"})
    assert latest["active"] == [{
        "zone": "017", "old_name": "C", "new_name": "A", "device_class": "motion"
    }]
    app.fail = False
    assert app.boot({17: "A", 21: "D"}) == latest
    assert app.options["PRT3_ZONE_017_REVIEW"] == "À vérifier"
    app.options["PRT3_ZONE_017_REVIEW"] = "Vérifiée"
    assert app.boot({}) == latest
    assert app.options["PRT3_ZONE_017_REVIEW"] == "À vérifier"


def test_change_during_read_is_preserved(app, monkeypatch):
    def edit(endpoint, options=None):
        result = app.request(endpoint, options)
        app.options["LOGGING_LEVEL_CONSOLE"] = "ERROR"
        return result

    monkeypatch.setattr(supervisor, "_request", edit)
    app.boot({17: "Door"})
    assert app.writes == 0 and app.options["LOGGING_LEVEL_CONSOLE"] == "ERROR"
    assert app.boot({17: "Door"}) == EMPTY
    assert app.options["PRT3_ZONE_017_CLASS"] == "motion"


def test_stale_startup_options_never_replace_newer_settings(app, monkeypatch):
    def edit(endpoint, options=None):
        app.options["PRT3_ZONE_017_CLASS"] = "door"
        return app.request(endpoint, options)

    monkeypatch.setattr(supervisor, "_request", edit)
    app.boot({17: "Door"})
    assert app.writes == 0 and app.config.prt3_zone_classes == {17: "motion"}
    app.boot({17: "Door"})
    assert app.config.prt3_zone_classes == {17: "door"}


def test_damaged_storage_not_overwritten(app):
    app.boot({1: "A"})
    path, = app.directory.glob("prt3_zones_*.json")
    path.write_text("{")
    assert app.boot({2: "B"}) is None
    assert path.read_text() == "{" and app.writes == 1


def test_storage_failure_keeps_previous_file_and_options(app, monkeypatch):
    app.boot({17: "Door"})
    path, = app.directory.glob("prt3_zones_*.json")
    previous = path.read_bytes()
    with monkeypatch.context() as context:
        context.setattr(zones.os, "replace", Mock(side_effect=OSError))
        app.boot({17: "Window"})
    assert app.writes == 1 and path.read_bytes() == previous
    assert app.boot({17: "Window"})["active"][0]["old_name"] == "Door"


def test_full_panel_and_reducing_maximum(app):
    names = {n: "" for n in range(1, 193)}
    assert app.boot(names) == EMPTY
    assert len(app.config.prt3_zone_options) == 0
    assert len(app.config.prt3_zone_classes) == 192
    changed = {n: f"Zone {n}" for n in names}
    assert len(app.boot(changed)["active"]) == 192
    assert len([k for k in app.options if k.startswith("PRT3_ZONE_")]) == 384
    app.options["PRT3_MAX_ZONES"] = 0
    hidden = app.boot({}, [])
    assert hidden["active"] == [] and hidden["suspended"] == [f"{n:03d}" for n in names]
    assert not any(k.startswith("PRT3_ZONE_") for k in app.options)
    app.options["PRT3_MAX_ZONES"] = 192
    assert len(app.boot(changed)["active"]) == 192


def test_unavailable_supervisor_does_not_erase_history(app, monkeypatch):
    app.boot({17: "Door"})
    with monkeypatch.context() as context:
        context.setattr(supervisor, "read_options", Mock(side_effect=supervisor.SupervisorError))
        warning = app.boot({17: "Window"})
    assert app.boot({17: "Window"}) == warning
    assert app.options["PRT3_ZONE_017_REVIEW"] == "À vérifier"


@pytest.mark.parametrize("socket_api", [True, False])
def test_self_options_transport(monkeypatch, socket_api):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    monkeypatch.delenv("SUPERVISOR_SOCKET", raising=False)
    if socket_api:
        monkeypatch.setenv("SUPERVISOR_SOCKET", "/run/api/supervisor.sock")
    client = Mock()
    monkeypatch.setattr(supervisor, "_SocketConnection" if socket_api else "HTTPConnection", client)
    response = BytesIO(b'{"result":"ok","data":{"options":{"CONNECTION_TYPE":"PRT3"}}}')
    response.status = 200
    client.return_value.getresponse.return_value = response
    assert supervisor.read_options() == {"CONNECTION_TYPE": "PRT3"}
    headers = {"Content-Type": "application/json"}
    if not socket_api:
        headers["Authorization"] = "Bearer token"
    client.return_value.request.assert_called_once_with("GET", "/addons/self/info", None, headers)
    client.return_value.close.assert_called_once()


def test_supervisor_post_body_and_http_error(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_SOCKET", raising=False)
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    client = Mock()
    monkeypatch.setattr(supervisor, "HTTPConnection", client)
    response = BytesIO(b'{"result":"ok","data":{}}')
    response.status = 200
    client.return_value.getresponse.return_value = response
    options = {"PRT3_ZONE_017_REVIEW": "À vérifier", "MQTT_PASSWORD": "!secret mqtt"}
    supervisor._request("options", options)
    method, endpoint, body, headers = client.return_value.request.call_args.args
    assert (method, endpoint) == ("POST", "/addons/self/options")
    assert json.loads(body) == {"options": options}
    response.status = 403
    with pytest.raises(supervisor.SupervisorError):
        supervisor.read_options()


async def test_once_per_startup_after_actual_filtered_label_scan(app, monkeypatch):
    monkeypatch.setenv("PAI_ZONE_DATA_DIR", str(app.directory))
    app.options.update(PRT3_MAX_ZONES=18, LIMITS={"zone": "16-18,21"})
    for key in ("PRT3_SERIAL_PORT", "PRT3_MAX_ZONES", "LIMITS"):
        monkeypatch.setattr(cfg, key, app.options[key])
    monkeypatch.setattr(cfg, "prt3_zone_classes", {})
    monkeypatch.setattr(cfg, "prt3_zone_options", {})
    core = SimpleNamespace()
    for label in ("A", "B"):
        panel = PRT3Panel(core)
        panel._load_label_range = AsyncMock(side_effect=[
            [], [parse_line(f"ZL017{label:<16}")], []
        ])
        assert list(panel._zone_ids()) == [16, 17, 18]
        await panel.load_labels()
        assert core.prt3_zone_reviews == EMPTY
    assert app.writes == 1
    assert app.boot({17: "B"})["active"][0]["old_name"] == "A"


@pytest.mark.parametrize("field,value", [
    ("PRT3_ZONE_000_CLASS", "door"), ("PRT3_ZONE_193_REVIEW", "Vérifiée"),
    ("PRT3_ZONE_017_CLASS", "wrong"), ("PRT3_ZONE_017_REVIEW", True),
])
def test_invalid_fields(app, field, value):
    app.options[field] = value
    with pytest.raises(ValueError, match=field):
        app.boot({})
