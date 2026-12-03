# SPDX-License-Identifier: GPL-3.0-or-later
"""HTTP server bound to 127.0.0.1 on a random port. API calls need the session token in X-Token; the Host header must
be this address (against DNS rebinding)."""
import datetime
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .. import __version__, disclaimer, settings, state, update
from .. import cli
from ..firmware import recipes
from ..ops import backup as bkp, battery as battery_ops, battlog, dongle, probe, report as report_mod, shown, update_available
from ..ops import settings as settings_ops
from ..ops.plan import OpError
from ..protocol import ProtocolError, app
from ..transport import PermissionDenied
from . import jobs
from .linux_gamepad import GAMEPAD

STATIC = Path(__file__).parent / "static"
SETTINGS_MISSING = "Controller settings isn't installed. Install it in the Firmware tab to change the sticks, triggers, buttons and vibration."
KEEPALIVE_S = 15
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css"}


def make_server(store: Path, port: int = 0):
    token = secrets.token_urlsafe(24)
    runner = jobs.Runner(store)
    checked = {}   # GitHub is asked once per launch

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json"):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def host_ok(self):
            return self.headers.get("Host", "") in (f"127.0.0.1:{self.server.server_address[1]}", f"localhost:{self.server.server_address[1]}")

        def auth(self):
            given = self.headers.get("X-Token") or parse_qs(urlparse(self.path).query).get("token", [""])[0]
            if not self.host_ok() or not secrets.compare_digest(given, token):
                self.send(403, json.dumps({"error": "forbidden"}))
                return False
            return True

        def body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self):
            if not self.host_ok():
                return self.send(403, "forbidden", "text/plain")
            path = self.path.split("?")[0]
            route = {"/api/state": self.api_state, "/api/events": self.api_events, "/api/firmware": self.api_firmware,
                     "/api/settings": self.api_settings_read, "/api/linux-gamepad": self.api_linux_gamepad, "/api/busy": self.api_busy, "/api/update": self.api_update, "/api/battery": self.api_battery,
                     "/api/wired-extension": self.api_wired_extension}.get(path)
            if route:
                return route()
            name = "index.html" if path == "/" else path.lstrip("/").removeprefix("static/")
            f = (STATIC / name).resolve()
            if f.is_file() and f.is_relative_to(STATIC.resolve()):
                return self.send(200, f.read_bytes(), TYPES.get(f.suffix, "application/octet-stream"))
            self.send(404, "not found", "text/plain")

        def api_linux_gamepad(self):
            if not self.auth():
                return
            if sys.platform != "linux":
                return self.send(404, json.dumps({"error": "Linux only"}))
            self.send(200, json.dumps(GAMEPAD.snapshot()))

        def api_state(self):
            if not self.auth():
                return
            found = []
            try:
                found = [{"mode": f.mode, "vendor": f.info.vendor, "product": f.info.product, "name": f.info.name}
                         for f in cli.find()]
            except Exception as e:
                found = [{"mode": "error", "name": str(e)}]
            backups = sorted(p.name for p in Path(store).glob("controller-*.bin"))
            self.send(200, json.dumps({"version": __version__, "accepted": state.accepted(store), "devices": found,
                                       "backups": backups,
                                       "disclaimer": disclaimer.text()}))

        def api_battery_log(self):
            """Read the battery log by cable and save it as CSV in the app's folder, shown in Finder."""
            if runner.running:
                return self.send(409, json.dumps({"error": "Another task is running."}))
            ours = [f for f in cli.find() if f.mode in ("cable", "cable_360", "wired", "wired_dinput")]
            if len(ours) != 1:
                return self.send(200, json.dumps({"error": "Connect the controller by cable to save its battery log."}))
            try:
                ch = cli.open_channel(ours[0].info, 0x81)
                try:
                    probe._check_device(ch, ours[0].mode, None)
                    rows = battlog.read(ch, ours[0].mode)
                finally:
                    ch.close()
            except PermissionDenied as e:
                return self.send(200, json.dumps({"error": str(e), "permission": True}))
            except (OpError, OSError, ProtocolError) as e:
                return self.send(200, json.dumps({"error": str(e)}))
            if not rows:
                return self.send(200, json.dumps({"records": 0}))
            path = Path(store) / f"battery-log-{datetime.datetime.now():%Y%m%d-%H%M%S}.csv"
            path.write_text(battlog.csv(rows))
            if sys.platform == "darwin" and not os.environ.get("U2C_SIM"):
                subprocess.run(["/usr/bin/open", "-R", str(path)], check=False)
            return self.send(200, json.dumps({"records": len(rows), "summary": battlog.summary(rows), "name": path.name}))

        def api_battery(self):
            """The battery for the Diagnostics tab and the menu bar item: the controller's own reading by cable, or macOS's
            over Bluetooth when exactly one Xbox-ID pad is connected. {} when there's nothing to read; {"busy": true} while a
            task or another front end has the controller."""
            if not self.auth():
                return
            found = cli.find()
            cable = [f for f in found if f.mode in ("cable", "cable_360", "wired", "wired_dinput")]
            if len(cable) == 1:
                if not runner.claim():
                    return self.send(200, json.dumps({"busy": True}))
                answer = {}
                try:
                    ch = cli.open_channel(cable[0].info, 0x81)
                    try:
                        if app.open_session(ch) is not None:
                            probe.check_not_dongle(ch)
                            reading = app.battery(ch)
                            answer = {"source": "cable", **reading} if reading else {"source": "cable", "unavailable": True}
                    finally:
                        ch.close()
                except (OpError, PermissionDenied, OSError, ProtocolError):
                    answer = {}
                finally:
                    runner.release()
                return self.send(200, json.dumps(answer))
            bluetooth = [f for f in found if f.mode == "bluetooth_xbox"]
            if len(bluetooth) != 1:
                return self.send(200, json.dumps({}))
            name = bluetooth[0].info.name
            percent = battery_ops.bluetooth_percent(name)
            return self.send(200, json.dumps({"source": "bluetooth", "name": name, **({"percent": percent} if percent is not None else {})}))

        def api_busy(self):
            """For the Mac app's quit and close guard: the server knows, even when the page has lost track."""
            if self.auth():
                self.send(200, json.dumps({"writing": runner.writing}))

        def api_wired_extension(self):
            """Information about the Chrome extension for the 8BitDo Ultimate 2C Wired Controller.
            The extension remaps the D-input mode (2dc8:301d) to standard Xbox gamepad layout for browser games."""
            if not self.auth():
                return
            self.send(200, json.dumps({
                "name": "8BitDo Ultimate 2C Gamepad Fix",
                "version": "1.0.0",
                "description": "Remaps the 8BitDo Ultimate 2C Wired (D-input mode, 2dc8:301d) to the standard Xbox gamepad layout for Amazon Luna and other browser games.",
                "installation": {
                    "steps": [
                        "1. Put the controller in D-input mode: Hold B while plugging in the USB cable",
                        "2. Verify in System Information → USB: Product ID should show 0x301d",
                        "3. Open chrome://extensions and enable Developer mode",
                        "4. Click 'Load unpacked' and select the extension folder from this app",
                        "5. Click the extension icon and press buttons to verify mapping shows 'standard'",
                        "6. Open Amazon Luna or other browser games and play"
                    ],
                    "extension_path": "web/static/extension",
                    "test_page": "web/static/extension/test.html",
                    "raw_test_page": "web/static/tools/raw-gamepad-test.html"
                },
                "supported_sites": [
                    "luna.amazon.com",
                    "luna.amazon.co.uk",
                    "luna.amazon.de",
                    "luna.amazon.fr",
                    "luna.amazon.it",
                    "luna.amazon.es",
                    "luna.amazon.ca",
                    "hardwaretester.com"
                ],
                "button_mapping": {
                    "A/B/X/Y": "buttons 0/1/3/4 → A/B/X/Y",
                    "LB/RB": "buttons 6/7 → LB/RB",
                    "LT/RT": "buttons 8/9 + axes 4/3 (analog) → LT/RT",
                    "Select/Start": "buttons 10/11 → View/Menu",
                    "Home": "button 12 → Guide",
                    "L3/R3": "buttons 13/14 → L3/R3",
                    "L4/R4": "buttons 2/5 → not mapped",
                    "Left stick": "axes 0/1 → axes 0/1",
                    "Right stick": "axes 2/5 → axes 2/3",
                    "D-pad": "hat switch on last axis → buttons 12-15"
                }
            }))

        def api_update(self):
            """A newer version, if there is one: {version, url}, or {}. The simulation never asks GitHub."""
            if not self.auth():
                return
            if "answer" not in checked:
                checked["answer"] = {} if os.environ.get("U2C_SIM") else update.newer() or {}
            self.send(200, json.dumps(checked["answer"]))

        def api_firmware(self):
            """Read the connected controller's bank A (read-only) and name its firmware and tweaks."""
            if not self.auth():
                return
            if not runner.claim():   # one user of the device at a time: no job may start during this read
                return self.send(409, json.dumps({"error": "Another task is running."}))
            try:
                self.firmware_report()
            finally:
                runner.release()

        def api_ring(self, req):
            """The Home ring's live level or save, by cable; over Bluetooth the Mac app sends them itself."""
            level, save = req.get("level"), req.get("save") is True
            if (level is None and not save) or (level is not None and (type(level) is not int or not 0 <= level < len(recipes.RING_ORDER))):
                return self.send(400, json.dumps({"error": "bad request"}))

            def work(ch):
                if app.read(ch, recipes.RING_CODE[0], 4) in (None, b"\xff" * 4):
                    raise OpError("Install a Home ring brightness in Tweaks first.")
                if level is not None:
                    app.set_ring(ch, level)
                if save:
                    app.save_ring(ch)
                return {"ok": True}

            self.by_cable(work)

        def by_cable(self, work):
            """Runs work(channel) on the one controller connected by cable, holding the device, and sends its answer."""
            if not runner.claim():
                return self.send(409, json.dumps({"error": "Another task is running."}))
            try:
                ours = [f for f in cli.find() if f.mode in ("cable", "cable_360", "wired", "wired_dinput")]
                if len(ours) != 1:
                    return self.send(409, json.dumps({"error": "Connect the controller by cable, without other controllers."}))
                ch = cli.open_channel(ours[0].info, 0x81)
                try:
                    if app.open_session(ch) is None:
                        raise OpError(settings_ops.NO_ANSWER)
                    probe.check_not_dongle(ch)
                    answer = work(ch)
                finally:
                    ch.close()
                self.send(200, json.dumps(answer))
            except (OpError, PermissionDenied, OSError) as e:
                self.send(409, json.dumps({"error": str(e)}))
            finally:
                runner.release()

        def api_settings_read(self):
            """Always answers with the fields, which the page builds its controls from, and says if they can be changed now."""
            if not self.auth():
                return
            fields = [{"name": f.name, "low": f.low, "high": f.high, "default": f.default, "choices": list(f.choices) if f.choices else None}
                      for f in settings.FIELDS]
            for f in fields:
                if f["choices"] is None:
                    del f["choices"]

            def answer(**rest):
                self.send(200, json.dumps({"fields": fields, "available": False, "note": "", **rest}))

            if not runner.claim():
                return answer(note="Another task is running.")
            try:
                ours = [f for f in cli.find() if f.mode in ("cable", "cable_360", "wired", "wired_dinput")]
                if len(ours) != 1:
                    return answer(note="Connect the controller by cable to change these settings.")
                ch = cli.open_channel(ours[0].info, 0x81)
                try:
                    if app.open_session(ch) is None:
                        return answer(note=settings_ops.NO_ANSWER)
                    probe.check_not_dongle(ch)
                    if not settings_ops.installed(ch):
                        return answer(note=SETTINGS_MISSING)
                    answer(available=True, **settings_ops.load(ch))
                finally:
                    ch.close()
            except (OpError, PermissionDenied, OSError) as e:
                answer(note=str(e))
            finally:
                runner.release()

        def api_settings(self, req):
            """One request: change fields, a mapping or the dead zone switch, save, or reset."""
            changes, mapping, dead_zone = req.get("set"), req.get("mapping"), req.get("dead_zone_off")
            values, save, reset = req.get("values"), req.get("save") is True, req.get("reset") is True
            good = sum(x is not None for x in (changes, mapping, dead_zone)) + save + reset == 1
            if changes is not None:
                good = good and isinstance(changes, dict) and bool(changes) and all(settings.valid(n, v) for n, v in changes.items())
            if mapping is not None:
                good = good and isinstance(mapping, dict) and mapping.get("slot") in ("r4", "l4") and type(mapping.get("mask")) is int \
                    and mapping["mask"] >= 0 and not mapping["mask"] & ~settings.MAP_MASK
            if dead_zone is not None:
                good = good and type(dead_zone) is bool
            if save:
                good = good and isinstance(values, dict) and set(values) == set(settings.BY_NAME) and all(settings.valid(n, v) for n, v in values.items())
                kept_map, kept_dz = req.get("kept_mapping"), req.get("kept_dead_zone_off")
                good = good and (kept_dz is None or type(kept_dz) is bool) and (kept_map is None or (
                    isinstance(kept_map, dict) and set(kept_map) == {"r4", "l4"}
                    and all(type(m) is int and 0 <= m <= settings.MAP_MASK for m in kept_map.values())))
            if not good:
                return self.send(400, json.dumps({"error": "bad request"}))

            def work(ch):
                if not settings_ops.installed(ch):
                    raise OpError(SETTINGS_MISSING)
                if changes is not None:
                    settings_ops.change(ch, changes)
                elif mapping is not None:
                    app.set_mapping(ch, 1 if mapping["slot"] == "l4" else 0, mapping["mask"])
                elif dead_zone is not None:
                    app.set_dead_zone(ch, dead_zone)
                elif save and not settings_ops.save(ch, values, kept_map, kept_dz):
                    raise OpError("The controller didn't confirm the save. Check the cable and try again.")
                elif reset:
                    return {"ok": True, "values": settings_ops.reset(ch)}
                settings_ops.still_there(ch)
                return {"ok": True}

            self.by_cable(work)

        def firmware_report(self):
            found = cli.find()
            ours = [f for f in found if f.mode in cli.CONTROLLER_MODES]
            if len(ours) > 1:
                return self.send(200, json.dumps({"error": "More than one device is connected. Unplug all but one controller."}))
            if not ours:
                note = "Connect it by cable, or put it in update mode."
                if any(f.mode.startswith("bluetooth") for f in found):
                    note = "Connect the controller by cable to see or change its firmware."
                if any(f.mode == "bluetooth_xbox" for f in found):
                    note += " Over Bluetooth, you can test it in Diagnostics and change the Home ring in Settings."
                return self.send(200, json.dumps({"note": note}))
            f = ours[0]
            if f.mode in ("wired", "wired_dinput"):
                return self.send(200, json.dumps({"error": "This toolkit only supports the 8BitDo Ultimate 2C Wireless controller (firmware 1.09). The connected device is the Ultimate 2C Wired Controller, which has different firmware and is not supported."}))
            try:
                if f.mode.startswith("dongle") or cli._dongle_in_boot(f):
                    return self.dongle_report(f, in_boot=f.mode == "boot")
            except PermissionDenied as e:
                return self.send(200, json.dumps({"error": str(e), "permission": True}))
            except (OpError, OSError, ProtocolError) as e:
                return self.send(200, json.dumps({"error": str(e)}))
            try:
                ch = cli.open_channel(f.info, 0 if f.mode == "boot" else 0x81)
                try:
                    fw = probe.read_firmware(ch, f.mode)
                    here = cli.unit_backups(ch, store, f.mode, whole=False)   # shown only; writes check the bootloader too
                    pick = bkp.restorable(here)   # what Restore your backup would use
                finally:
                    ch.close()
                st, version = fw.state, fw.version
            except PermissionDenied as e:   # the page offers a button to Input Monitoring
                return self.send(200, json.dumps({"error": str(e), "permission": True}))
            except (OpError, OSError, ProtocolError) as e:
                return self.send(200, json.dumps({"error": str(e)}))
            keys = shown(st.recipes)
            ring = [recipes.RECIPES[k].title for k in keys if recipes.RECIPES[k].group == "ring"]
            
            # Filter tweaks for wired controller (no Bluetooth, no battery, no dongle)
            is_wired = f.mode in ("wired", "wired_dinput")
            wired_invalid = {"bt_xbox", "bt_rumble", "bt_rumble_long", "bt_plain_icon", "ble_interval", "ble_fast", "multi_host",
                            "battery_alerts", "battery_log", "battery_table", "dongle_360", "dongle_dinput"}
            
            available_tweaks = [{"key": k, "title": recipes.RECIPES[k].title, "on": k in keys}
                               for k in shown(k for k, r in recipes.RECIPES.items() if not r.group)
                               if not (is_wired and k in wired_invalid)]
            
            self.send(200, json.dumps({"known": st.known, "recipes": keys, "version": version, "version_from": fw.version_from,
                                       "pending": fw.pending, "boot_identity": fw.boot_identity, "outdated": st.outdated, "update": update_available(st), "ring_level": fw.ring_level,
                                       "restore_backup": pick and {"name": pick.path.name, "taken": bkp.taken(pick.path), "firmware": bkp.describe(pick.state)},
                                       "unit_backups": sorted(b.path.name for b in here),
                                       "titles": [recipes.RECIPES[k].title for k in keys],
                                       "names": {k: {"label": r.name.label, "default": r.name.default, "max": r.name.max_len, "held": st.names.get(k)}
                                                 for k, r in recipes.RECIPES.items() if r.name and not (is_wired and k in wired_invalid)},
                                       "tweaks": available_tweaks
                                            + [{"key": "ring", "title": ring[0] if ring else "Home ring: normal", "on": bool(ring)}]}))

        def dongle_report(self, f, in_boot=False):
            """The dongle, read-only: its firmware, its tweaks, and its backups here."""
            try:
                ch = cli.open_channel(f.info, 0 if in_boot else 0x81)
                try:
                    fw = dongle.read_firmware(ch, in_boot=in_boot)
                    found = dongle.unit_backups(store, dongle.read_unit(ch, in_boot))
                finally:
                    ch.close()
            except PermissionDenied as e:
                return self.send(200, json.dumps({"error": str(e), "permission": True}))
            except (OpError, OSError, ProtocolError) as e:
                return self.send(200, json.dumps({"error": str(e)}))
            usable = [(p, dongle.state(d[dongle.BASE:dongle.END])) for p, d in found]
            pick = next(((p, tweaks) for p, (known, tweaks) in usable if known), None)
            self.send(200, json.dumps({"device": "dongle", "paired": f.mode == "dongle_paired", "boot": in_boot, "backed": bool(found),
                                       "restore_backup": pick and {"name": pick[0].name, "taken": bkp.taken(pick[0]),
                                                                   "firmware": dongle.describe(pick[1])},
                                       "stock_ok": fw.known or pick is not None,
                                       "known": fw.known, "version": fw.version,
                                       "tweaks": [{"key": k, "title": title, "on": k in fw.tweaks} for k, (title, _) in dongle.TWEAKS.items()],
                                       "names": {k: {"label": n.label, "default": n.default, "max": n.max_len, "held": fw.names.get(k)}
                                                 for k, n in dongle.NAMES.items()}}))

        def api_events(self):
            if not self.auth():
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            i = 0
            while True:
                with runner.cond:
                    if i >= len(runner.events):
                        runner.cond.wait(timeout=KEEPALIVE_S)
                    batch = runner.events[i:]
                if not batch:   # written outside the lock, so a client that stops reading can't hold up the job
                    self.wfile.write(b": keepalive\n\n"); self.wfile.flush()
                    continue
                i += len(batch)
                for e in batch:
                    self.wfile.write(f"data: {json.dumps(e)}\n\n".encode())
                self.wfile.flush()
                if batch[-1]["type"] in ("done", "error"):
                    return

        def do_POST(self):
            if not self.auth():
                return
            try:
                req = self.body()
                if not isinstance(req, dict):
                    raise ValueError("not an object")
            except ValueError:
                return self.send(400, json.dumps({"error": "bad request"}))
            route = self.path.split("?")[0]
            if route == "/api/linux-gamepad/rumble":
                if sys.platform != "linux":
                    return self.send(404, json.dumps({"error": "Linux only"}))
                if req.get("locality") not in ("default", "left", "right"):
                    return self.send(400, json.dumps({"error": "Invalid locality"}))
                result = GAMEPAD.rumble(req["locality"])
                return self.send(200 if result["ok"] else 422, json.dumps(result))
            if route == "/api/accept":
                state.accept(store)
                return self.send(200, json.dumps({"accepted": True}))
            if route == "/api/ring":
                return self.api_ring(req)
            if route == "/api/settings":
                return self.api_settings(req)
            if route == "/api/battery-log":
                return self.api_battery_log()
            if route == "/api/report":
                return self.send(200, json.dumps({"text": report_mod.report(cli.find(), None, report_mod.log_tail(store), report_mod.clean_extras(req))}))
            if route in ("/api/patch", "/api/restore") and not state.accepted(store):
                return self.send(403, json.dumps({"error": "Accept the disclaimer first."}))
            shown = req.get("device") if req.get("device") in ("controller", "dongle") else None   # the device the page asked about
            params = {"/api/backup": ("backup", {}),
                      "/api/patch": ("patch", dict(tweaks=",".join(req.get("tweaks", [])), download=req.get("base") == "download", device=shown,
                                                    write=bool(req.get("write")),
                                                    **{arg: n[key] for n in [req.get("names") if isinstance(req.get("names"), dict) else {}]
                                                       for key, arg in (("bt_xbox", "bt_name"), ("cable_360", "cable_name"), ("dongle_360", "xinput_name"), ("dongle_dinput", "dinput_name"))
                                                       if isinstance(n.get(key), str)})),
                      "/api/restore": ("restore", dict(source=req.get("source", "backup"), write=bool(req.get("write")), device=shown,
                                                        expect=req.get("backup") if isinstance(req.get("backup"), str) else None,
                                                        force_unknown=bool(req.get("force_unknown"))))}.get(route)
            if params is None:
                return self.send(404, json.dumps({"error": "unknown call"}))
            if not runner.start(params[0], **params[1]):
                return self.send(409, json.dumps({"error": "Another task is running."}))
            self.send(202, json.dumps({"started": params[0]}))

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.runner = runner
    return httpd, token


def serve(store: Path, port: int = 0) -> None:
    httpd, token = make_server(store, port)
    page = os.environ.get("U2C_PAGE_QUERY", "") if os.environ.get("U2C_SIM") else ""   # macos/preview.sh: the page simulator, never with real devices
    url = f"http://127.0.0.1:{httpd.server_address[1]}/?token={token}{page}"
    print(f"U2C_URL {url}", flush=True)
    if os.environ.get("U2C_EXIT_ON_EOF"):   # started by the Mac app, which holds our stdin open while it lives
        threading.Thread(target=exit_when_orphaned, args=(httpd.runner,), daemon=True).start()
    elif should_open_browser():
        print("Opening the app in your browser. If it doesn't open, open the address above, with its token.", flush=True)
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()   # a console browser waits until it ends
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping WebUI...", flush=True)
    finally:
        # Firmware jobs run in daemon threads. Never exit while a write is active.
        with httpd.runner.cond:
            if httpd.runner.running:
                print("Waiting for the current operation to finish...", flush=True)
            httpd.runner.cond.wait_for(lambda: not httpd.runner.running)
        httpd.server_close()


def should_open_browser() -> bool:
    """Started by hand (on Linux, or with python -m on a Mac): open the page with its token, which is easy to leave out
    when copying the address. Not under the Mac app, which shows it itself, nor in the simulation the tests drive."""
    return not os.environ.get("U2C_EXIT_ON_EOF") and not os.environ.get("U2C_SIM") and not os.environ.get("U2C_NO_BROWSER")


def exit_when_orphaned(runner, stdin=None, wait: float = 1.0, exit=os._exit) -> None:
    """When the app's end of stdin closes, however the app ended, exit; but a task, a write above all, runs to its end."""
    for _ in stdin or sys.stdin:
        pass
    while runner.running:
        time.sleep(wait)
    exit(0)
