# OpenWrt WAN Monitor

A [DOCSight](https://github.com/itsDNNS/docsight) community module that records your OpenWrt router's WAN outages and reconnects in the event log. Meant for Generic Router mode.

**Offered as is, not maintained.** Fork it or take it over if it is useful to you.

Status: tested on OpenWrt 25.12.6 with a real disconnect (2026-12-26). Tested with DOCSight v2026-10-08.1 and main; live run on main.

| Event | Meaning |
|-------|---------|
| `openwrt_wan_down` | The WAN interface is down |
| `openwrt_wan_restored` | It came back after being down |
| `openwrt_wan_reconnected` | Its uptime reset between two checks, so it dropped in between |

No DSL or GPON line statistics. A router that cannot be reached is a failed check, not an outage.

## Router setup

You need ubus over HTTP (`uhttpd-mod-ubus` and `rpcd`, both already installed with LuCI). Create a login that can read the WAN status and nothing else. Do not use root.

1. Save this as `/usr/share/rpcd/acl.d/docsight.json` on the router. Change `wan` if your interface has another name.

```json
{
  "docsight": {
    "description": "DOCSight: read WAN status",
    "read": { "ubus": { "network.interface.wan": ["status"] } }
  }
}
```

2. Make a password hash: `uhttpd -m 'your-long-password'`
3. Add the login, pasting the hash between the single quotes:

```sh
uci add rpcd login
uci set rpcd.@login[-1].username='docsight'
uci set rpcd.@login[-1].password='PASTE_HASH_HERE'
uci add_list rpcd.@login[-1].read='docsight'
uci commit rpcd
/etc/init.d/rpcd restart
```

**Never leave the password empty.** rpcd accepts any password for a login without one.

A firmware upgrade can remove the ACL file. Add its path to `/etc/sysupgrade.conf` to keep it.

## Install

Copy `openwrt-wan-monitor/` into DOCSight's modules directory (`MODULES_DIR`), restart DOCSight, then enter the router address and password under the module's settings. Save, then use **Test connection**.

Needs DOCSight 2026.10 or newer (the oldest release the tests were run against).

## Limits

- Redirects are not followed, to keep the password from being sent elsewhere. If your router redirects HTTP to HTTPS, enter the `https://` address.
- With `http://` the password crosses your network unencrypted. Use `https://` if your router offers it.
- Until the first event is recorded, a reconnect that happens while DOCSight is stopped goes unnoticed.
- A drop shorter than the check interval shows as `reconnected`, stamped at the time it was noticed.
- A link drop of a few seconds that the router rides out without restarting the WAN interface is not recorded (seen with a 3 second cable pull).
- The module only sees the connection of this router. Behind an ISP box that dials the connection itself (your router gets its address by DHCP), a fiber or line outage does not change the router's WAN and is not recorded. It works when OpenWrt dials (PPPoE, ISP box bridged) or is the modem.

## Tests

```sh
DOCSIGHT_SRC=/path/to/docsight python -m pytest tests
```

Use a Python environment with DOCSight's requirements and pytest.
