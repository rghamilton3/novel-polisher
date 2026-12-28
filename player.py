"""player.py - Audiobook player (1.4.0).

A small player for the .m4b audiobooks: /player in Novel Polisher, opened in its own window by the "Player" button or
the tray icon. Lists every project's audiobook folder plus folders she adds, shows the chapters, plays with speed,
+-30 s, previous/next chapter and volume, and remembers the position per book (player_positions.json next to the app),
continuing into the next volume.

"Listen on phone" (off by default): a second small web server on port 5074 for phones on the home network. It only
answers computers/phones on the private home network (like lan_logs) and only after the 6-digit PIN shown in the player
was typed (or the QR code with the PIN was scanned); the browser then keeps a cookie signed with a secret that changes
with every new PIN. It serves only the player page, the book list, the audio files of the library and the position.
No settings, project files or folders can be read or changed from there.
"""
import hashlib
import hmac
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from flask import Blueprint, Flask, abort, jsonify, redirect, render_template, request, send_file, send_from_directory, current_app

import polisher as P
import lan_logs as LAN

PHONE_PORT = 5074
COOKIE = "np_player"
bp = Blueprint("player", __name__)          # shared by the PC app and the phone server
local_bp = Blueprint("player_local", __name__)   # PC app only
_SRV = {"srv": None, "thread": None, "error": ""}
_LOCK = threading.RLock()
_FAILS = {}
_APP = {"app": None}


# ---------------------------------------------------------------- settings / positions
def _settings_path():
    return Path(P.APP_DIR) / "player_settings.json"


def load_settings():
    d = P.read_json(_settings_path(), {}) or {}
    if not isinstance(d, dict):
        d = {}
    d.setdefault("folders", [])
    d.setdefault("phone", False)
    return d


def save_settings(d):
    P.write_json(_settings_path(), d)


def _pos_path():
    return Path(P.APP_DIR) / "player_positions.json"


def load_positions():
    d = P.read_json(_pos_path(), {}) or {}
    return d if isinstance(d, dict) else {}


# ---------------------------------------------------------------- library
def _vol_sort(f, side):
    return (side.get("vol") or 0, f.name.lower())


def library():
    """Books: [{id, title, author, folder, volumes: [{file, label, seconds, chapters: [{title, start, end}]}]}]."""
    books = []
    pd = Path(P.PROJECTS_DIR)
    if pd.is_dir():
        for d in sorted(pd.iterdir()):
            ab = d / "audiobook"
            if ab.is_dir() and any(ab.glob("*.m4b")):
                proj = P.read_json(d / "project.json", {}) or {}
                books += _books_in(ab, "p-" + d.name, proj.get("title") or d.name, proj.get("author") or "")
    for folder in load_settings().get("folders", []):
        f = Path(folder)
        if f.is_dir():
            fid = "f-" + hashlib.sha1(str(f).lower().encode("utf-8")).hexdigest()[:10]
            books += _books_in(f, fid, f.name, "")
    return books


def _books_in(folder, base_id, title, author):
    groups = {}
    for f in folder.glob("*.m4b"):
        side = P.read_json(f.with_suffix(".json"), {}) or {}
        name = side.get("book") or (f.stem.split(" - Vol ")[0] if " - Vol " in f.stem else f.stem)
        groups.setdefault(name, []).append((f, side))
    out = []
    for name in sorted(groups):
        files = sorted(groups[name], key=lambda fs: _vol_sort(*fs))
        bid = base_id if len(groups) == 1 else base_id + "-" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:6]
        vols = []
        for f, side in files:
            chs = [{"title": c.get("title") or "", "start": float(c.get("start") or 0), "end": float(c.get("end") or 0)}
                   for c in (side.get("chapters") or [])]
            vols.append({"file": f.name, "label": f.stem, "seconds": side.get("seconds"), "chapters": chs,
                         "size": f.stat().st_size})
        out.append({"id": bid, "title": name if len(groups) > 1 else (files[0][1].get("book") or title),
                    "author": files[0][1].get("author") or author, "folder": str(folder), "volumes": vols,
                    "cover": (folder / "_cache").is_dir() and any((folder / "_cache").glob("cover.*"))})
    return out


def _book(bid):
    for b in library():
        if b["id"] == bid:
            return b
    abort(404)


# ---------------------------------------------------------------- shared routes (PC + phone)
@bp.get("/player")
def page():
    return render_template("player.html", phone=bool(current_app.config.get("NP_PHONE")))


@bp.get("/player/static/<name>")
def static_file(name):
    if name != "qrcode.js":
        abort(404)
    return send_from_directory(current_app.template_folder, name, max_age=3600)


@bp.get("/api/player/library")
def api_library():
    pos = load_positions()
    books = library()
    for b in books:
        b["position"] = pos.get(b["id"])
    return jsonify({"ok": True, "books": books, "phone": bool(current_app.config.get("NP_PHONE"))})


@bp.get("/api/player/audio/<bid>/<int:i>")
def api_audio(bid, i):
    b = _book(bid)
    if i < 0 or i >= len(b["volumes"]):
        abort(404)
    path = Path(b["folder"]) / b["volumes"][i]["file"]
    if not path.is_file():
        abort(404)
    return send_file(str(path), mimetype="audio/mp4", conditional=True, max_age=0)


@bp.get("/api/player/download/<bid>/<int:i>")
def api_download(bid, i):
    """Save one volume (.m4b) to the phone. Streamed from disk; same PIN and home-network guard as streaming."""
    b = _book(bid)
    if i < 0 or i >= len(b["volumes"]):
        abort(404)
    path = Path(b["folder"]) / b["volumes"][i]["file"]
    if not path.is_file():
        abort(404)
    return send_file(str(path), mimetype="audio/mp4", as_attachment=True, download_name=path.name,
                     conditional=True, max_age=0)


@bp.get("/api/player/cover/<bid>")
def api_cover(bid):
    b = _book(bid)
    for f in sorted((Path(b["folder"]) / "_cache").glob("cover.*")):
        return send_file(str(f), max_age=3600)
    abort(404)


@bp.get("/api/player/position/<bid>")
def api_get_position(bid):
    return jsonify({"ok": True, "position": load_positions().get(bid)})


@bp.post("/api/player/position/<bid>")
def api_set_position(bid):
    d = request.get_json(silent=True) or {}
    try:
        rec = {"vol": max(0, int(d.get("vol") or 0)), "t": max(0.0, round(float(d.get("t") or 0), 1)),
               "speed": round(max(0.5, min(float(d.get("speed") or 1.0), 3.0)), 2),
               "client": str(d.get("client") or "")[:40], "device": "phone" if current_app.config.get("NP_PHONE") else "pc",
               "updated": time.time()}
    except (TypeError, ValueError):
        abort(400)
    with _LOCK:
        pos = load_positions()
        pos[bid[:80]] = rec
        P.write_json(_pos_path(), pos)
    return jsonify({"ok": True, "position": rec})


# ---------------------------------------------------------------- PC-only routes
@local_bp.get("/api/player/phone")
def api_phone_status():
    return jsonify(dict(phone_status(), ok=True))


@local_bp.post("/api/player/phone")
def api_phone_set():
    d = request.get_json(silent=True) or {}
    s = load_settings()
    if d.get("on"):
        s["phone"] = True
        s["pin"] = "%06d" % secrets.randbelow(1000000)       # new PIN (and so a new cookie secret) each time it is turned on
        s["secret"] = secrets.token_hex(16)
        save_settings(s)
        start_phone()
        P.log_event("player: Listen on phone turned on (port %d)" % PHONE_PORT)
    else:
        s["phone"] = False
        save_settings(s)
        stop_phone()
        P.log_event("player: Listen on phone turned off")
    return jsonify(dict(phone_status(), ok=True))


@local_bp.post("/api/player/folders")
def api_folders():
    d = request.get_json(silent=True) or {}
    s = load_settings()
    folders = [f for f in s.get("folders", []) if f]
    if d.get("add"):
        f = Path(str(d["add"]).strip().strip('"'))
        if f.is_file() and f.suffix.lower() == ".m4b":
            f = f.parent
        if not f.is_dir():
            return jsonify({"ok": False, "error": "That folder was not found."}), 400
        if not any(f.glob("*.m4b")):
            return jsonify({"ok": False, "error": "There are no .m4b files in that folder."}), 400
        if str(f) not in folders:
            folders.append(str(f))
    if d.get("remove"):
        folders = [x for x in folders if x != d["remove"]]
    s["folders"] = folders[:50]
    save_settings(s)
    return jsonify({"ok": True, "folders": s["folders"]})


@local_bp.post("/api/player/open_window")
def api_open_window():
    return jsonify({"ok": open_window(request.host_url.rstrip("/") + "/player")})


def _edge():
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.is_file():
                return str(p)
    return shutil.which("msedge")


def open_window(url):
    """Open the player in its own small app window (Edge --app). False when Edge is not found."""
    exe = _edge() if os.name == "nt" else None
    if not exe:
        return False
    try:
        subprocess.Popen([exe, "--app=" + url, "--window-size=480,820"], close_fds=True,
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        return True
    except OSError:
        return False



# ---------------------------------------------------------------- phone addresses
# The QR code and the phone links use the first address of phone_ips(). local_ips() sorts addresses as text, so a VPN
# address such as 10.x comes before the home Wi-Fi address 192.168.x, and the phone cannot reach the VPN address.
# phone_ips() keeps only addresses of physical Wi-Fi and Ethernet adapters, so VPN and other virtual adapters are left
# out even when the home network itself uses 10.x or 172.16-31.x. It is read again on every status request, so turning
# the VPN on or off shows up without restarting. lan_logs.local_ips() is unchanged.
_NCF_VIRTUAL = 0x1
_NCF_PHYSICAL = 0x4
_IF_TYPE_ETHERNET = 6
_IF_TYPE_WIFI = 71
_IF_OPER_UP = 1


def _ipv4_from_sockaddr(ptr, length):
    import ctypes
    if not ptr or length < 8:
        return ""
    if ctypes.c_ushort.from_address(ptr).value != 2:      # AF_INET
        return ""
    b = (ctypes.c_ubyte * 4).from_address(ptr + 4)
    return ".".join(str(x) for x in b)


def _adapter_characteristics():
    """NetCfgInstanceId (the adapter GUID) -> Characteristics, from the Windows network adapter class key."""
    import winreg
    found = {}
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e972-e325-11ce-bfc1-08002be10318}"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as key:
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(key, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(key, sub) as sk:
                    guid = str(winreg.QueryValueEx(sk, "NetCfgInstanceId")[0]).upper()
                    chars = int(winreg.QueryValueEx(sk, "Characteristics")[0])
            except (OSError, ValueError, TypeError):
                continue
            found[guid] = chars
    return found


def _windows_lan_adapters():
    """[(metric, has_gateway, [ipv4, ...]), ...] for physical Wi-Fi and Ethernet adapters that are up."""
    import ctypes

    class _SA(ctypes.Structure):
        _fields_ = [("lpSockaddr", ctypes.c_void_p), ("iSockaddrLength", ctypes.c_int)]

    class _U(ctypes.Union):
        _fields_ = [("Alignment", ctypes.c_ulonglong), ("Length", ctypes.c_ulong)]

    class _AA(ctypes.Structure):
        pass
    _AA._fields_ = [
        ("u", _U), ("Next", ctypes.POINTER(_AA)), ("AdapterName", ctypes.c_char_p),
        ("FirstUnicastAddress", ctypes.c_void_p), ("FirstAnycastAddress", ctypes.c_void_p),
        ("FirstMulticastAddress", ctypes.c_void_p), ("FirstDnsServerAddress", ctypes.c_void_p),
        ("DnsSuffix", ctypes.c_wchar_p), ("Description", ctypes.c_wchar_p), ("FriendlyName", ctypes.c_wchar_p),
        ("PhysicalAddress", ctypes.c_ubyte * 8), ("PhysicalAddressLength", ctypes.c_ulong),
        ("Flags", ctypes.c_ulong), ("Mtu", ctypes.c_ulong), ("IfType", ctypes.c_ulong),
        ("OperStatus", ctypes.c_int), ("Ipv6IfIndex", ctypes.c_ulong), ("ZoneIndices", ctypes.c_ulong * 16),
        ("FirstPrefix", ctypes.c_void_p),
        ("TransmitLinkSpeed", ctypes.c_ulonglong), ("ReceiveLinkSpeed", ctypes.c_ulonglong),
        ("FirstWinsServerAddress", ctypes.c_void_p), ("FirstGatewayAddress", ctypes.c_void_p),
        ("Ipv4Metric", ctypes.c_ulong), ("Ipv6Metric", ctypes.c_ulong),
    ]

    class _UA(ctypes.Structure):
        pass
    _UA._fields_ = [("u", _U), ("Next", ctypes.POINTER(_UA)), ("Address", _SA)]

    class _GA(ctypes.Structure):
        pass
    _GA._fields_ = [("u", _U), ("Next", ctypes.POINTER(_GA)), ("Address", _SA)]

    chars = _adapter_characteristics()
    iphlpapi = ctypes.WinDLL("iphlpapi")
    flags = 0x0080                                   # GAA_FLAG_INCLUDE_GATEWAYS
    size = ctypes.c_ulong(0)
    iphlpapi.GetAdaptersAddresses(2, flags, None, None, ctypes.byref(size))
    buf = ctypes.create_string_buffer(max(size.value, 15000))
    size = ctypes.c_ulong(len(buf))
    if iphlpapi.GetAdaptersAddresses(2, flags, None, buf, ctypes.byref(size)) != 0:
        raise OSError("GetAdaptersAddresses failed")
    out = []
    p = ctypes.cast(buf, ctypes.POINTER(_AA))
    seen = 0
    while p and seen < 256:
        seen += 1
        a = p.contents
        p = a.Next
        if a.OperStatus != _IF_OPER_UP or a.IfType not in (_IF_TYPE_ETHERNET, _IF_TYPE_WIFI):
            continue
        guid = (a.AdapterName or b"").decode("ascii", "ignore").upper()
        c = chars.get(guid)
        if c is None or not (c & _NCF_PHYSICAL) or (c & _NCF_VIRTUAL):
            continue
        ips = []
        q = ctypes.cast(a.FirstUnicastAddress, ctypes.POINTER(_UA)) if a.FirstUnicastAddress else None
        n = 0
        while q and n < 32:
            n += 1
            ip = _ipv4_from_sockaddr(q.contents.Address.lpSockaddr, q.contents.Address.iSockaddrLength)
            if ip and LAN.is_private(ip) and not ip.startswith("127.") and not ip.startswith("169.254."):
                ips.append(ip)
            q = q.contents.Next
        if not ips:
            continue
        has_gw = False
        g = ctypes.cast(a.FirstGatewayAddress, ctypes.POINTER(_GA)) if a.FirstGatewayAddress else None
        n = 0
        while g and n < 16:
            n += 1
            gw = _ipv4_from_sockaddr(g.contents.Address.lpSockaddr, g.contents.Address.iSockaddrLength)
            if gw and gw != "0.0.0.0":
                has_gw = True
            g = g.contents.Next
        out.append((0 if has_gw else 1, int(a.Ipv4Metric), ips))
    out.sort(key=lambda row: (row[0], row[1]))
    return out


def _linux_lan_ips():
    """IPv4 addresses of physical Wi-Fi and Ethernet adapters (and bridges, bonds or VLANs on top of one), default route first."""
    import fcntl
    import socket
    import struct
    net = Path("/sys/class/net")

    def physical(name, depth=0):
        d = net / name
        return (d / "device").exists() or (depth < 4 and any(physical(x.name[6:], depth + 1) for x in d.glob("lower_*")))

    metric = {}
    for line in Path("/proc/net/route").read_text().splitlines()[1:]:
        f = line.split()
        if len(f) > 6 and f[1] == "00000000":
            metric[f[0]] = min(int(f[6]), metric.get(f[0], 1 << 32))
    out = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for d in sorted(net.iterdir()):
            if not physical(d.name):
                continue
            try:
                r = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", d.name.encode()[:15]))     # SIOCGIFADDR
            except OSError:         # no IPv4 address
                continue
            ip = socket.inet_ntoa(r[20:24])
            if LAN.is_private(ip) and not ip.startswith(("127.", "169.254.")):
                out.append((metric.get(d.name, 1 << 32), ip))
    return [ip for _m, ip in sorted(out, key=lambda row: row[0])]


def phone_ips():
    """Private IPv4 addresses a phone on the home network can use, best first. VPN addresses are left out."""
    if os.name == "nt":
        try:
            ips = []
            for _gw, _metric, found in _windows_lan_adapters():
                for ip in found:
                    if ip not in ips:
                        ips.append(ip)
            return ips
        except Exception:
            return []
    if sys.platform.startswith("linux"):
        try:
            ips = _linux_lan_ips()
            if ips:
                return ips
        except (OSError, ValueError):
            pass
    return [ip for ip in LAN.local_ips() if not ip.startswith("169.254.")]


# ---------------------------------------------------------------- phone server
def phone_status():
    s = load_settings()
    running = _SRV["srv"] is not None
    urls = ["http://%s:%d/" % (ip, PHONE_PORT) for ip in phone_ips()] if running else []
    return {"on": bool(s.get("phone")), "running": running, "pin": s.get("pin") if running else "",
            "urls": urls, "port": PHONE_PORT, "error": _SRV["error"]}


def _token(s):
    return hmac.new(str(s.get("secret") or "").encode(), ("ok:" + str(s.get("pin") or "")).encode(), hashlib.sha256).hexdigest()


def _make_phone_app():
    ph = Flask("np_player_phone", template_folder=_APP["app"].template_folder if _APP["app"] else str(Path(P.APP_DIR) / "templates"))
    ph.config["NP_PHONE"] = True
    ph.register_blueprint(bp)

    @ph.before_request
    def guard():
        ip = request.remote_addr or ""
        if not LAN.is_private(ip):
            abort(403)
        if request.path in ("/login", "/favicon.ico"):
            return None
        s = load_settings()
        pin = request.args.get("pin")
        if pin is not None:
            return _try_pin(ip, pin, s)
        if not s.get("secret") or not hmac.compare_digest(request.cookies.get(COOKIE, ""), _token(s)):
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "error": "PIN needed"}), 401
            return redirect("/login")
        return None

    @ph.route("/login", methods=["GET", "POST"])
    def login():
        msg = ""
        if request.method == "POST":
            r = _try_pin(request.remote_addr or "", request.form.get("pin", ""), load_settings())
            if r.status_code in (302, 303):
                return r
            msg = r.get_data(as_text=True)
        return render_template("player.html", phone=True, login=True, msg=msg)

    @ph.get("/")
    def root():
        return redirect("/player")
    return ph


def _try_pin(ip, pin, s):
    from flask import make_response
    now = time.time()
    f = _FAILS.get(ip, {"n": 0, "until": 0})
    if f["until"] > now:
        return make_response("Too many wrong PINs - wait a minute and try again.", 429)
    if s.get("pin") and hmac.compare_digest(str(pin).strip(), str(s["pin"])):
        _FAILS.pop(ip, None)
        r = redirect("/player")
        r.set_cookie(COOKIE, _token(s), max_age=30 * 24 * 3600, httponly=True, samesite="Lax")
        P.log_event("player: a phone at %s signed in with the PIN" % ip)
        return r
    f["n"] += 1
    if f["n"] >= 10:
        f = {"n": 0, "until": now + 60}
    _FAILS[ip] = f
    return make_response("Wrong PIN.", 403)


def start_phone():
    with _LOCK:
        if _SRV["srv"] is not None:
            return
        try:
            from werkzeug.serving import make_server
            srv = make_server("0.0.0.0", PHONE_PORT, _make_phone_app(), threaded=True)
        except Exception as e:
            _SRV["error"] = "Could not start the phone player on port %d: %s" % (PHONE_PORT, e)
            P.log_event("player: " + _SRV["error"])
            return
        _SRV.update({"srv": srv, "error": ""})
        _SRV["thread"] = threading.Thread(target=srv.serve_forever, name="player-phone", daemon=True)
        _SRV["thread"].start()


def stop_phone():
    with _LOCK:
        srv = _SRV["srv"]
        _SRV.update({"srv": None, "thread": None})
    if srv is not None:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass


def start_if_enabled():
    s = load_settings()
    if s.get("phone") and s.get("pin") and s.get("secret"):
        start_phone()


def register(app):
    _APP["app"] = app
    app.register_blueprint(bp)
    app.register_blueprint(local_bp)
