"""Linux tray icon (AyatanaAppIndicator through the system's PyGObject).

If the indicator library isn't there (no tray on this desktop), Mailroom keeps running without an icon:
the app launcher still opens it, because the launcher talks to the running app over its control socket.
"""
from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger("mailroom.tray")
ICON_DIR = Path(__file__).parent / "assets"


def run(menu) -> None:
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("AyatanaAppIndicator3", "0.1")
        from gi.repository import AyatanaAppIndicator3 as AI
        from gi.repository import GLib, Gtk
    except (ImportError, ValueError) as e:
        log.warning("no tray available (%s); running without an icon", e)
        menu.wait()
        return
    if not Gtk.init_check()[0]:
        log.warning("no display; running without an icon")
        menu.wait()
        return

    ind = AI.Indicator.new("mailroom", "mailroom", AI.IndicatorCategory.COMMUNICATIONS)
    ind.set_icon_theme_path(str(ICON_DIR))
    ind.set_icon_full("mailroom", "Mailroom")
    ind.set_title("Mailroom")
    ind.set_status(AI.IndicatorStatus.ACTIVE)

    gmenu = Gtk.Menu()
    item_open = Gtk.MenuItem(label="Open Mailroom")
    item_pause = Gtk.MenuItem(label="")
    item_quit = Gtk.MenuItem(label="Quit Mailroom")

    def refresh(*_):
        item_pause.set_label("Resume watching" if menu.paused() else "Pause watching")
        return True

    item_open.connect("activate", lambda *_: menu.open())
    item_pause.connect("activate", lambda *_: (menu.toggle_pause(), refresh()))
    item_quit.connect("activate", lambda *_: menu.quit())
    for it in (item_open, item_pause, Gtk.SeparatorMenuItem(), item_quit):
        gmenu.append(it)
    gmenu.show_all()
    ind.set_menu(gmenu)
    ind.set_secondary_activate_target(item_open)
    refresh()
    GLib.timeout_add_seconds(5, refresh)            # follow pauses made in the web page

    menu.on_quit = lambda: GLib.idle_add(Gtk.main_quit)
    if menu.quitting:
        return
    Gtk.main()
