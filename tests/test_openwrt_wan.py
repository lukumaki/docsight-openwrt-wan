"""Offline tests. Run with DOCSIGHT_SRC pointing at a DOCSight checkout."""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "openwrt-wan-monitor"
SOURCE = os.environ["DOCSIGHT_SRC"]
sys.path.insert(0, SOURCE)

from flask import Flask  # noqa: E402

from app.config import ConfigManager  # noqa: E402
from app.module_loader import ModuleLoader  # noqa: E402
from app.runtime import get_runtime  # noqa: E402
from app.storage import SnapshotStorage  # noqa: E402


class Clock:
    """Fake wall and monotonic time, advanced together unless a test says otherwise."""

    def __init__(self):
        self.wall, self.mono = 1_800_000_000.0, 5_000.0

    def advance(self, seconds):
        self.wall += seconds
        self.mono += seconds


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture(scope="module")
def loaded():
    app = Flask(__name__)
    loader = ModuleLoader(app, search_paths=[str(ROOT)])
    (module,) = loader.load_all()
    assert module.error is None
    return module


@pytest.fixture
def storage(tmp_path):
    return SnapshotStorage(str(tmp_path / "test.db"))


class Router:
    """Stands in for rpcd: answers the two ubus calls from shared state."""

    def __init__(self):
        self.status = {"up": True, "uptime": 1000}
        self.fail = None
        self.calls = []
        self.reply = {}  # ubus method -> (HTTP status, body) sent instead of success

    def post(self, url, json, **kwargs):
        if self.fail:
            raise self.fail
        self.calls.append((url, json["params"], kwargs))
        login = json["params"][1] == "session"
        result = [0, {"ubus_rpc_session": "s" * 32} if login else dict(self.status)]

        status, body = self.reply.get(json["params"][2], (200, {"result": result}))

        class Response:
            status_code = status

            def json(self):
                return body

        return Response()


@pytest.fixture
def router(monkeypatch, clock):
    router = Router()
    monkeypatch.setattr(requests, "post", router.post)
    monkeypatch.setattr("time.time", lambda: clock.wall)
    monkeypatch.setattr("time.monotonic", lambda: clock.mono)
    monkeypatch.setattr("app.tz.datetime", _frozen_datetime(clock))
    return router


def _frozen_datetime(clock):
    from datetime import datetime

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(clock.wall, tz)

    return Frozen


@pytest.fixture
def config():
    return {"openwrt_wan_enabled": True, "openwrt_wan_url": "http://router.test",
            "openwrt_wan_password": "pw", "openwrt_wan_interface": "wan"}


@pytest.fixture
def start(loaded, config, storage, router):
    """A new collector instance, as after a DOCSight restart."""
    return lambda: loaded.collector_class(config_mgr=config, storage=storage, web=None)


def poll(collector, router, clock, after, **status):
    clock.advance(after)
    router.status = status
    return collector.collect()


def types(storage):
    return [e["event_type"].removeprefix("openwrt_wan_")
            for e in reversed(storage.get_events(event_prefix="openwrt_"))]


UP, DOWN = True, False


@pytest.mark.parametrize("readings, expected", [
    # (seconds since last poll, up, uptime)
    ([(0, UP, 1000), (60, UP, 1060), (60, UP, 1115)], []),
    ([(0, UP, 1000), (60, DOWN, 0), (60, DOWN, 0), (60, UP, 20)], ["down", "restored"]),
    ([(0, DOWN, 0), (60, DOWN, 0)], ["down"]),
    ([(0, UP, 1000), (60, UP, 30)], ["reconnected"]),
    # New uptime higher than the old one, but too low for the time that passed.
    ([(0, UP, 20), (600, UP, 400)], ["reconnected"]),
    ([(0, UP, 1000), (60, UP, 30), (60, UP, 90)], ["reconnected"]),
])
def test_detection(start, router, clock, storage, readings, expected):
    collector = start()
    for after, up, uptime in readings:
        status = {"up": up, "uptime": uptime} if up else {"up": up}
        assert poll(collector, router, clock, after, **status).success
    assert types(storage) == expected


@pytest.mark.parametrize("uptime_after_restart, expected", [
    (3720, ["down", "restored"]),
    (100, ["down", "restored", "reconnected"]),
])
def test_restart_rebuilds_uptime_baseline(start, router, clock, storage,
                                          uptime_after_restart, expected):
    collector = start()
    poll(collector, router, clock, 0, up=False)
    poll(collector, router, clock, 60, up=True, uptime=120)
    poll(start(), router, clock, 3600, up=True, uptime=uptime_after_restart)
    assert types(storage) == expected


MONTH = 30 * 86400


@pytest.mark.parametrize("uptime, expected", [
    (120 + MONTH - 30, ["down", "restored"]),  # clock drift, same connection
    (3600, ["down", "restored", "reconnected"]),
])
def test_month_old_baseline(start, router, clock, storage, uptime, expected):
    collector = start()
    poll(collector, router, clock, 0, up=False)
    poll(collector, router, clock, 60, up=True, uptime=120)
    poll(start(), router, clock, MONTH, up=True, uptime=uptime)
    assert types(storage) == expected


REFUSALS = [
    (200, {"result": [6]}),
    (200, {"result": [4]}),
    (200, {"error": {"code": -32002, "message": "Access denied"}}),
    (302, {}),
    (500, {}),
]


@pytest.mark.parametrize("method", ["login", "status"])
@pytest.mark.parametrize("reply", REFUSALS)
def test_refused_call_is_not_down(start, router, storage, method, reply):
    router.reply = {method: reply}
    assert not start().collect().success
    assert types(storage) == []


def test_restart_after_down_reports_restored(start, router, clock, storage):
    poll(start(), router, clock, 0, up=False)
    poll(start(), router, clock, 60, up=False)
    poll(start(), router, clock, 60, up=True, uptime=10)
    assert types(storage) == ["down", "restored"]


def test_other_interface_baseline_is_ignored(start, router, clock, storage, config):
    poll(start(), router, clock, 0, up=False)
    config["openwrt_wan_interface"] = "wwan"
    poll(start(), router, clock, 60, up=True, uptime=10)
    assert types(storage) == ["down"]


def test_wall_clock_jump_is_not_a_reconnect(start, router, clock, storage):
    collector = start()
    poll(collector, router, clock, 0, up=True, uptime=1000)
    clock.wall += 86400
    poll(collector, router, clock, 60, up=True, uptime=1060)
    assert types(storage) == []


@pytest.mark.parametrize("broken", [
    {"fail": requests.ConnectionError("http://router.test refused")},
    {"status": {}},
    {"status": {"up": "yes"}},
    {"status": {"up": True}},
])
def test_unreadable_router_is_not_down(start, router, clock, storage, broken, caplog):
    collector = start()
    poll(collector, router, clock, 0, up=True, uptime=1000)
    vars(router).update(broken)
    result = collector.collect()
    assert not result.success
    assert types(storage) == []
    assert "router.test" not in caplog.text + result.error


def test_failed_save_is_retried(start, router, clock, storage, monkeypatch):
    collector = start()
    poll(collector, router, clock, 0, up=True, uptime=1000)
    save = storage.save_events_with_ids

    def broken(events):
        raise OSError("disk full")

    monkeypatch.setattr(storage, "save_events_with_ids", broken)
    with pytest.raises(OSError):
        poll(collector, router, clock, 60, up=False)
    monkeypatch.setattr(storage, "save_events_with_ids", save)
    poll(collector, router, clock, 60, up=False)
    assert types(storage) == ["down"]


def test_login_is_read_only_and_not_redirected(start, router, clock):
    poll(start(), router, clock, 0, up=True, uptime=1)
    assert [call[1][1:3] for call in router.calls] == [
        ["session", "login"], ["network.interface.wan", "status"]]
    assert all(call[2]["allow_redirects"] is False for call in router.calls)


@pytest.mark.parametrize("key, value", [
    ("openwrt_wan_url", "file:///etc/passwd"),
    ("openwrt_wan_url", "http://root:pw@router.test"),
    ("openwrt_wan_interface", "wan/../system"),
])
def test_bad_settings_are_never_sent(start, router, config, key, value):
    config[key] = value
    assert not start().collect().success
    assert router.calls == []


def test_docsight_app_loads_the_module(router, tmp_path, storage):
    from app.app_factory import create_app, default_module_loader_factory
    from app.collectors import discover_collectors
    from app.i18n import get_translations

    manager = ConfigManager(str(tmp_path / "data"))
    app = create_app(
        config_manager=manager,
        storage=storage,
        module_loader_factory=default_module_loader_factory(manager, search_paths=[str(ROOT)]),
        environ={"AUTH_DISABLED": "true"},
        testing=True,
    )
    manager.save({"openwrt_wan_enabled": True, "openwrt_wan_url": "http://router.test",
                  "openwrt_wan_password": "s3cret-pw"})
    loader = get_runtime(app).module_loader
    module = next(m for m in loader.get_modules() if m.id == "community.openwrt_wan")
    assert module.error is None

    web = SimpleNamespace(get_module_loader=lambda: loader)
    collector = next(c for c in discover_collectors(manager, storage, None, None, web, None)
                     if c.name == "openwrt_wan")
    assert collector.is_enabled() and collector.collect().success

    client = app.test_client()
    response = client.post("/api/openwrt-wan/test", headers={"X-DOCSight-Request": "1"})
    assert response.get_json() == {"ok": True, "up": True}
    logins = [c[1][3]["password"] for c in router.calls if c[1][2] == "login"]
    assert logins == ["s3cret-pw", "s3cret-pw"]  # collector, then test route
    router.reply = {"login": (200, {"result": [6]})}
    response = client.post("/api/openwrt-wan/test", headers={"X-DOCSight-Request": "1"})
    assert response.status_code == 502
    assert response.get_json() == {"ok": False, "error": "Connection failed"}
    page = client.get("/settings").get_data(as_text=True)
    assert "panel-mod-community_openwrt_wan" in page and "s3cret-pw" not in page

    with app.app_context():
        for lang in ("en", "de", "fr", "es"):
            for kind in ("down", "restored", "reconnected"):
                assert get_translations(lang)[f"event_type_openwrt_wan_{kind}"]


def test_i18n_parity_and_newlines():
    catalogs = {p.name: json.loads(p.read_text()) for p in (MODULE / "i18n").glob("*.json")}
    assert set(catalogs) == {"en.json", "de.json", "fr.json", "es.json", "template.json"}
    assert len({tuple(sorted(c)) for c in catalogs.values()}) == 1
    assert all(p.read_bytes().endswith(b"\n") for p in MODULE.rglob("*.json"))
