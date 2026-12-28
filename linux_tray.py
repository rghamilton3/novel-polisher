"""linux_tray.py - tray icon for Novel Polisher on Linux.

Talks to the desktop over D-Bus (StatusNotifierItem plus the com.canonical.dbusmenu menu), which KDE Plasma and most
other panels support; GNOME needs the "AppIndicator" extension. Needs the small dbus-fast package. Without it, or
without such a panel, there is simply no icon and the Quit button on the page still works.
Left click opens Novel Polisher, right click shows the same menu as on Windows.
"""
import asyncio
import os
import threading

from dbus_fast import Message, MessageType, PropertyAccess, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, dbus_method, dbus_property, dbus_signal

WATCHER = "org.kde.StatusNotifierWatcher"
ITEM_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"
READ = PropertyAccess.READ


def _in_thread(fn):
    """Menu actions may block (stopping jobs, starting a browser), so they never run in the D-Bus loop."""
    threading.Thread(target=fn, name="tray-action", daemon=True).start()


class _Item(ServiceInterface):
    def __init__(self, title, pixmaps, on_activate):
        super().__init__("org.kde.StatusNotifierItem")
        self._title, self._pixmaps, self._on_activate = title, pixmaps, on_activate

    @dbus_property(access=READ)
    def Category(self) -> "s":
        return "ApplicationStatus"

    @dbus_property(access=READ)
    def Id(self) -> "s":
        return "novel-polisher"

    @dbus_property(access=READ)
    def Title(self) -> "s":
        return self._title

    @dbus_property(access=READ)
    def Status(self) -> "s":
        return "Active"

    @dbus_property(access=READ)
    def WindowId(self) -> "i":
        return 0

    @dbus_property(access=READ)
    def IconName(self) -> "s":
        return ""               # empty: the panel uses IconPixmap

    @dbus_property(access=READ)
    def IconPixmap(self) -> "a(iiay)":
        return self._pixmaps

    @dbus_property(access=READ)
    def ToolTip(self) -> "(sa(iiay)ss)":
        return ["", [], self._title, ""]

    @dbus_property(access=READ)
    def ItemIsMenu(self) -> "b":
        return False

    @dbus_property(access=READ)
    def Menu(self) -> "o":
        return MENU_PATH

    @dbus_method()
    def Activate(self, x: "i", y: "i"):
        _in_thread(self._on_activate)

    @dbus_method()
    def SecondaryActivate(self, x: "i", y: "i"):
        pass

    @dbus_method()
    def ContextMenu(self, x: "i", y: "i"):
        pass                    # the panel shows the menu from the Menu property itself

    @dbus_method()
    def Scroll(self, delta: "i", orientation: "s"):
        pass


class _Menu(ServiceInterface):
    """A flat menu: entries = [(label, function), ...], with ids 1, 2, 3 ... below the root (id 0)."""

    def __init__(self, entries):
        super().__init__("com.canonical.dbusmenu")
        self._entries = dict(enumerate(entries, 1))

    def _props(self, i):
        if i == 0:
            return {"children-display": Variant("s", "submenu")}
        return {"label": Variant("s", self._entries[i][0]), "enabled": Variant("b", True), "visible": Variant("b", True)}

    def _event(self, i, kind):
        if kind == "clicked" and i in self._entries:
            _in_thread(self._entries[i][1])

    @dbus_property(access=READ)
    def Version(self) -> "u":
        return 3

    @dbus_property(access=READ)
    def TextDirection(self) -> "s":
        return "ltr"

    @dbus_property(access=READ)
    def Status(self) -> "s":
        return "normal"

    @dbus_property(access=READ)
    def IconThemePath(self) -> "as":
        return []

    @dbus_method()
    def GetLayout(self, parent: "i", depth: "i", names: "as") -> "u(ia{sv}av)":
        kids = []
        if parent == 0 and depth != 0:
            kids = [Variant("(ia{sv}av)", [i, self._props(i), []]) for i in self._entries]
        known = parent == 0 or parent in self._entries
        return 1, [parent, self._props(parent) if known else {}, kids]

    @dbus_method()
    def GetGroupProperties(self, ids: "ai", names: "as") -> "a(ia{sv})":
        return [[i, self._props(i)] for i in (ids or [0, *self._entries]) if i == 0 or i in self._entries]

    @dbus_method()
    def GetProperty(self, i: "i", name: "s") -> "v":
        props = self._props(i) if i == 0 or i in self._entries else {}
        return props.get(name, Variant("s", ""))

    @dbus_method()
    def Event(self, i: "i", kind: "s", data: "v", timestamp: "u"):
        self._event(i, kind)

    @dbus_method()
    def EventGroup(self, events: "a(isvu)") -> "ai":
        for i, kind, _data, _time in events:
            self._event(i, kind)
        return [e[0] for e in events if e[0] != 0 and e[0] not in self._entries]

    @dbus_method()
    def AboutToShow(self, i: "i") -> "b":
        return False

    @dbus_method()
    def AboutToShowGroup(self, ids: "ai") -> "aiai":
        return [], []

    @dbus_signal()
    def LayoutUpdated(self) -> "ui":
        return 1, 0


def _pixmap(bgra, size):
    """The Windows icon's B,G,R,A bytes as the A,R,G,B bytes the panel wants."""
    out = bytearray(len(bgra))
    for k in range(4):
        out[k::4] = bgra[3 - k::4]
    return [size, size, bytes(out)]


async def _serve(title, pixmaps, entries, say):
    bus = await MessageBus().connect()
    bus.export(ITEM_PATH, _Item(title, pixmaps, entries[0][1]))
    bus.export(MENU_PATH, _Menu(entries))
    name = "org.kde.StatusNotifierItem-%d-1" % os.getpid()
    await bus.request_name(name)

    async def dbus_call(member, signature, body):
        return await bus.call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                                      interface="org.freedesktop.DBus", member=member, signature=signature, body=body))

    async def register():
        r = await bus.call(Message(destination=WATCHER, path="/StatusNotifierWatcher", interface=WATCHER,
                                   member="RegisterStatusNotifierItem", signature="s", body=[name]))
        return r.message_type == MessageType.METHOD_RETURN

    appeared = asyncio.Event()

    def on_message(msg):        # the panel was started or restarted: show the icon there again
        if (msg.message_type == MessageType.SIGNAL and msg.sender == "org.freedesktop.DBus"
                and msg.member == "NameOwnerChanged" and msg.body[0] == WATCHER and msg.body[2]):
            appeared.set()

    bus.add_message_handler(on_message)
    await dbus_call("AddMatch", "s", ["type='signal',sender='org.freedesktop.DBus',interface='org.freedesktop.DBus',"
                                      "member='NameOwnerChanged',arg0='%s'" % WATCHER])
    if not await register():
        say("No tray found on this desktop, so there is no icon. Use the Quit button on the page.")
    while True:
        await appeared.wait()
        appeared.clear()
        await register()


def start(title, draw, entries, say):
    """Show the icon from a background thread. draw(size) gives BGRA bytes; entries = [(label, function), ...], and the
    first one is also the left click. The icon goes away by itself when the process ends."""
    pixmaps = [_pixmap(draw(s), s) for s in (22, 32, 48, 64)]

    def run():
        try:
            asyncio.run(_serve(title, pixmaps, entries, say))
        except Exception as e:
            say("Tray icon is not available: %s" % e)
    threading.Thread(target=run, name="tray", daemon=True).start()
