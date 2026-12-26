"""Connection test for the saved OpenWrt WAN settings."""

import logging

from flask import Blueprint, jsonify

from app.web import get_config_manager, get_module_loader, require_auth

log = logging.getLogger("docsight.openwrt_wan")

bp = Blueprint("openwrt_wan_bp", __name__)


@bp.route("/api/openwrt-wan/test", methods=["POST"])
@require_auth
def test_connection():
    collector_class = next(
        m.collector_class for m in get_module_loader().get_enabled_modules()
        if m.id == "community.openwrt_wan"
    )
    try:
        _, up, _ = collector_class.fetch_status(get_config_manager())
    except Exception as exc:
        log.warning("OpenWrt connection test failed: %s", type(exc).__name__)
        return jsonify({"ok": False, "error": "Connection failed"}), 502
    return jsonify({"ok": True, "up": up})
