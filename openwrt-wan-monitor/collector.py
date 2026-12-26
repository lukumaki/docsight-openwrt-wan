"""Record OpenWrt WAN outages and reconnects as DOCSight events (read-only ubus)."""

import calendar
import logging
import re
import time
from urllib.parse import urlsplit

import requests

from app.collectors.base import Collector, CollectorResult
from app.tz import utc_now

log = logging.getLogger("docsight.openwrt_wan")

EVENT_PREFIX = "openwrt_"
_NO_SESSION = "0" * 32
_TIMEOUT = 10
# Uptime is whole seconds and each poll has some latency. The drift share covers
# clocks disagreeing over a baseline that can be weeks old.
_TOLERANCE = 10
_DRIFT = 0.001


def _ubus(url, verify, session_id, obj, method, args):
    response = requests.post(
        url,
        json={"jsonrpc": "2.0", "id": 1, "method": "call",
              "params": [session_id, obj, method, args]},
        timeout=_TIMEOUT,
        verify=verify,
        allow_redirects=False,  # never forward the password elsewhere
    )
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}")
    result = response.json().get("result")
    if not isinstance(result, list) or len(result) < 2 or result[0] != 0:
        raise RuntimeError(f"ubus {obj} {method} refused or not found")
    return result[1]


def detect(previous, up, uptime, now):
    """Return the event kind for a new reading, or None.

    previous is (up, uptime, monotonic time) or None when nothing is known yet.
    """
    if previous is None:
        return None if up else "down"
    was_up, last_uptime, seen_at = previous
    if was_up != up:
        return "restored" if up else "down"
    # An unchanged connection must have aged by the time that passed.
    elapsed = now - seen_at
    if up and uptime < last_uptime + elapsed - (_TOLERANCE + elapsed * _DRIFT):
        return "reconnected"
    return None


class OpenWrtWanCollector(Collector):
    name = "openwrt_wan"

    _EVENTS = {
        "down": ("critical", "OpenWrt WAN down"),
        "restored": ("info", "OpenWrt WAN restored"),
        "reconnected": ("warning", "OpenWrt WAN reconnected between two checks"),
    }

    def __init__(self, config_mgr, storage, web, **kwargs):
        super().__init__(max(10, int(config_mgr.get("openwrt_wan_interval", 60))))
        self._config = config_mgr
        self._storage = storage
        self._previous = None
        self._loaded = False

    def is_enabled(self):
        return bool(self._config.get("openwrt_wan_enabled", False)
                    and self._config.get("openwrt_wan_url", ""))

    @staticmethod
    def fetch_status(config):
        """Return (interface, up, uptime). Raises on any failure to read it."""
        base = str(config.get("openwrt_wan_url", "")).strip().rstrip("/")
        parts = urlsplit(base)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username:
            raise ValueError("router URL must be http(s)://host")
        interface = str(config.get("openwrt_wan_interface", "wan")).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]+", interface):
            raise ValueError("invalid interface name")
        url = base + "/ubus"
        verify = bool(config.get("openwrt_wan_verify_ssl", True))
        login = _ubus(url, verify, _NO_SESSION, "session", "login", {
            "username": config.get("openwrt_wan_username", ""),
            "password": config.get("openwrt_wan_password", ""),
            "timeout": 30,  # a new short session per poll, so none pile up
        })
        status = _ubus(url, verify, login["ubus_rpc_session"],
                       f"network.interface.{interface}", "status", {})
        up = status.get("up")
        uptime = status.get("uptime", 0 if up is False else None)
        if not isinstance(up, bool) or not isinstance(uptime, int):
            raise RuntimeError("unexpected interface status")
        return interface, up, uptime

    def _load_baseline(self, interface):
        """Rebuild the last known state from this module's newest event."""
        events = self._storage.get_events(limit=1, event_prefix=EVENT_PREFIX)
        if not events:
            return None
        details = events[0].get("details")
        if not isinstance(details, dict) or details.get("interface") != interface:
            return None
        stored_at = calendar.timegm(time.strptime(events[0]["timestamp"], "%Y-%m-%dT%H:%M:%SZ"))
        age = max(0, time.time() - stored_at)
        return details["up"], details["uptime"], time.monotonic() - age

    def collect(self):
        try:
            interface, up, uptime = self.fetch_status(self._config)
        except Exception as exc:
            # An unreadable router is not "WAN down". requests errors carry the
            # router address, so only our own messages are logged.
            reason = str(exc) if type(exc) in (RuntimeError, ValueError) else type(exc).__name__
            log.warning("OpenWrt WAN status unavailable: %s", reason)
            return CollectorResult(source=self.name, success=False,
                                   error="OpenWrt WAN status unavailable")

        now = time.monotonic()
        if not self._loaded:
            self._previous = self._load_baseline(interface)
            self._loaded = True

        kind = detect(self._previous, up, uptime, now)
        if kind:
            severity, message = self._EVENTS[kind]
            self._storage.save_events_with_ids([{
                "timestamp": utc_now(),
                "severity": severity,
                "event_type": f"openwrt_wan_{kind}",
                "message": f"{message} ({interface})",
                "details": {"interface": interface, "up": up, "uptime": uptime},
            }])
        # Only after saving, so a database error does not lose the event.
        self._previous = (up, uptime, now)
        return CollectorResult(source=self.name, data={"up": up, "uptime": uptime})
