"""Application entry point: single instance, tray icon, clean shutdown."""

import importlib
import os
import signal
import sys

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from soundlock import APP_ID, APP_NAME, __version__  # noqa: E402
from soundlock.config import Config  # noqa: E402
from soundlock.engine import Engine  # noqa: E402
from soundlock.pulse import PulseBackend, missing_tools  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE_ICONS = os.path.normpath(os.path.join(HERE, "..", "..", "data", "icons"))


def _load_indicator():
    for name in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(name, "0.1")
            return importlib.import_module("gi.repository." + name)
        except (ValueError, ImportError):
            continue
    return None


def _tray_host_running():
    """True when a StatusNotifier host (GNOME AppIndicator extension, KDE, XFCE,
    Cinnamon, MATE...) is on the session bus. Without one the indicator falls
    back to an XEmbed icon that many desktops never show."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        res = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                            "org.freedesktop.DBus", "NameHasOwner",
                            GLib.Variant("(s)", ("org.kde.StatusNotifierWatcher",)),
                            GLib.VariantType("(b)"), Gio.DBusCallFlags.NONE, 1000, None)
        return bool(res.unpack()[0])
    except GLib.Error:
        return False


class Tray:
    def __init__(self, app, mod):
        self.app = app
        self.ind = mod.Indicator.new("soundlock", "soundlock",
                                     mod.IndicatorCategory.APPLICATION_STATUS)
        if os.path.isdir(SOURCE_ICONS):
            self.ind.set_icon_theme_path(SOURCE_ICONS)
        self.ind.set_title(APP_NAME)
        self.ind.set_status(mod.IndicatorStatus.ACTIVE)
        menu = Gtk.Menu()
        show = Gtk.MenuItem(label=f"Show {APP_NAME}")
        show.connect("activate", lambda *_: app.show_window())
        menu.append(show)
        self.toggle = Gtk.CheckMenuItem(label="Limiter on")
        self._h = self.toggle.connect("toggled", self._toggled)
        menu.append(self.toggle)
        menu.append(Gtk.SeparatorMenuItem())
        quit_ = Gtk.MenuItem(label="Quit")
        quit_.connect("activate", lambda *_: app.quit())
        menu.append(quit_)
        menu.show_all()
        self.ind.set_menu(menu)
        self.ind.set_secondary_activate_target(show)  # middle click
        self.refresh()

    def _toggled(self, item):
        self.app.engine.set_enabled(item.get_active())

    def refresh(self):
        on = self.app.engine.enabled
        self.toggle.handler_block(self._h)
        self.toggle.set_active(on)
        self.toggle.handler_unblock(self._h)
        self.ind.set_icon_full("soundlock" if on else "soundlock-off",
                               "SoundLock on" if on else "SoundLock off")


class SoundLockApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.add_main_option("hidden", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             "Start hidden in the tray", None)
        self.add_main_option("version", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             "Print version and exit", None)
        self.engine = None
        self.window = None
        self.tray = None
        self.tray_visible = False  # can the user actually see the tray icon?
        self._first = True
        self._broken = False

    def do_startup(self):
        Gtk.Application.do_startup(self)
        GLib.set_application_name(APP_NAME)
        if os.path.isdir(SOURCE_ICONS):
            Gtk.IconTheme.get_default().append_search_path(SOURCE_ICONS)
        Gtk.Window.set_default_icon_name("soundlock")

        missing = missing_tools()
        if missing:
            dlg = Gtk.MessageDialog(message_type=Gtk.MessageType.ERROR,
                                    buttons=Gtk.ButtonsType.CLOSE,
                                    text=f"{APP_NAME} needs {', '.join(missing)}")
            dlg.format_secondary_text("Install them with:\n  sudo apt install pulseaudio-utils")
            dlg.run()
            dlg.destroy()
            self._broken = True
            return

        self.engine = Engine(Config(), PulseBackend())
        self.engine.listeners.append(lambda: GLib.idle_add(self._on_engine_change))
        mod = _load_indicator()
        if mod is not None:
            try:
                self.tray = Tray(self, mod)
                self.tray_visible = _tray_host_running()
            except Exception as e:  # broken indicator setup: run without tray
                print(f"soundlock: tray icon unavailable: {e}", file=sys.stderr)
        self.window = MainWindow(self, self.engine, has_tray=self.tray_visible)
        self.window.connect("delete-event", self._on_delete)
        self.window.hide()
        self.engine.start()
        self.hold()
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, self._on_signal)

    def do_command_line(self, cmdline):
        if self._broken:
            return 1
        opts = cmdline.get_options_dict().end().unpack()
        if opts.get("version"):
            cmdline.print_literal(f"{APP_NAME} {__version__}\n")
            if self._first:
                self.quit()
            return 0
        hidden = opts.get("hidden") or self.engine.cfg["start_hidden"]
        if self._first and hidden and self.tray_visible:
            pass  # stay in the tray
        else:
            self.show_window()
        self._first = False
        return 0

    def show_window(self):
        self.window.show()
        self.window.present()
        self.window.refresh_state()

    def _on_delete(self, win, _event):
        if self.tray_visible:
            win.hide()
            return True
        self.quit()
        return True

    def _on_signal(self):
        self.quit()
        return GLib.SOURCE_REMOVE

    def _on_engine_change(self):
        if self.window:
            self.window.refresh_state()
        if self.tray:
            self.tray.refresh()
        return False

    def do_shutdown(self):
        if self.engine:
            self.engine.shutdown()  # puts the volume back where the user had it
        Gtk.Application.do_shutdown(self)


from soundlock.ui import MainWindow  # noqa: E402  (after Gtk version is set)


def main():
    sys.exit(SoundLockApp().run(sys.argv))
