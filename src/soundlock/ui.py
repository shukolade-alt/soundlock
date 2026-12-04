"""GTK 3 window: level meters with draggable limit lines, on/off switch, settings."""

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from soundlock import APP_NAME, config as cfgmod  # noqa: E402
from soundlock.limiter import MODE_CHANNEL, MODE_MASTER  # noqa: E402

DB_MIN = -60.0
TICKS = [0, -6, -12, -18, -24, -30, -40, -50, -60]
FALL_DB_S = 40.0  # meter fall-back speed

LIMIT_RGB = (0.96, 0.55, 0.12)
OUT_RGB = (0.25, 0.75, 0.38)
LIMITING_RGB = (0.93, 0.72, 0.18)


class MeterView(Gtk.DrawingArea):
    """Vertical per-channel meters. Grey = level without SoundLock,
    green = level actually sent to the device, orange line = limit."""

    ML, MR, MT, MB = 44, 14, 26, 26  # margins

    def __init__(self, on_limit):
        super().__init__()
        self.on_limit = on_limit
        self.snap = None
        self.disp_would = []
        self.disp_out = []
        self.drag = False
        self.drag_channel = None
        self.set_size_request(320, 260)
        self.set_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                        | Gdk.EventMask.POINTER_MOTION_MASK)
        self.connect("draw", self._draw)
        self.connect("button-press-event", self._press)
        self.connect("button-release-event", self._release)
        self.connect("motion-notify-event", self._motion)

    # geometry ----------------------------------------------------------
    def _area(self):
        a = self.get_allocation()
        return self.ML, self.MT, max(1, a.width - self.ML - self.MR), max(1, a.height - self.MT - self.MB)

    def _y(self, db):
        x0, y0, w, h = self._area()
        db = max(DB_MIN, min(0.0, db))
        return y0 + (-db / -DB_MIN) * h

    def _db(self, y):
        x0, y0, w, h = self._area()
        return max(DB_MIN, min(0.0, -(y - y0) / h * -DB_MIN))

    def _bars(self):
        n = len(self.snap["channels"]) if self.snap else 0
        if n == 0:
            return []
        x0, y0, w, h = self._area()
        gap = 10 if n < 8 else 4
        bw = min(70, (w - gap * (n - 1)) / n)
        total = bw * n + gap * (n - 1)
        start = x0 + (w - total) / 2
        return [(start + i * (bw + gap), bw) for i in range(n)]

    def _channel_at(self, x):
        bars = self._bars()
        if not bars:
            return None
        best = min(range(len(bars)), key=lambda i: abs(bars[i][0] + bars[i][1] / 2 - x))
        return best

    # data ----------------------------------------------------------------
    def update(self, snap, dt):
        self.snap = snap
        for name, src in (("disp_would", snap["would_db"]), ("disp_out", snap["out_db"])):
            cur = getattr(self, name)
            if len(cur) != len(src):
                cur = [DB_MIN] * len(src)
            cur = [max(s, c - FALL_DB_S * dt) for s, c in zip(src, cur)]
            setattr(self, name, cur)
        self.queue_draw()

    # input ---------------------------------------------------------------
    def _target(self, event):
        if not self.snap or self.snap["mode"] == MODE_MASTER:
            return None
        if event.state & (Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.CONTROL_MASK):
            return None
        return self._channel_at(event.x)

    def _press(self, _w, event):
        if event.button != 1 or not self.snap or not self.snap["channels"]:
            return False
        self.drag = True
        self.drag_channel = self._target(event)
        self.on_limit(self.drag_channel, round(self._db(event.y) * 2) / 2)
        return True

    def _release(self, _w, event):
        self.drag = False
        return True

    def _motion(self, _w, event):
        win = self.get_window()
        if self.drag:
            self.on_limit(self.drag_channel, round(self._db(event.y) * 2) / 2)
        elif win and self.snap and self.snap["limits_db"]:
            near = any(abs(self._y(l) - event.y) < 8 for l in self.snap["limits_db"])
            cur = Gdk.Cursor.new_from_name(win.get_display(), "ns-resize") if near else None
            win.set_cursor(cur)
        return True

    # drawing -------------------------------------------------------------
    def _draw(self, widget, cr):
        ctx = widget.get_style_context()
        fg = ctx.get_color(Gtk.StateFlags.NORMAL)
        x0, y0, w, h = self._area()
        cr.select_font_face("Sans")
        cr.set_font_size(10)

        # scale
        for t in TICKS:
            y = self._y(t)
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.10)
            cr.rectangle(x0, y, w, 1)
            cr.fill()
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.6)
            txt = f"{t}"
            ext = cr.text_extents(txt)
            cr.move_to(x0 - 8 - ext.width, y + ext.height / 2)
            cr.show_text(txt)
        cr.move_to(4, y0 - 10)
        cr.show_text("dB")

        snap = self.snap
        if not snap or not snap["channels"]:
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.7)
            cr.set_font_size(13)
            msg = "No output device"
            ext = cr.text_extents(msg)
            cr.move_to(x0 + (w - ext.width) / 2, y0 + h / 2)
            cr.show_text(msg)
            return

        bars = self._bars()
        bottom = self._y(DB_MIN)
        for i, (bx, bw) in enumerate(bars):
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.07)
            cr.rectangle(bx, y0, bw, h)
            cr.fill()
            would = self.disp_would[i] if i < len(self.disp_would) else DB_MIN
            out = self.disp_out[i] if i < len(self.disp_out) else DB_MIN
            gr = snap["gr_db"][i] if i < len(snap["gr_db"]) else 0.0
            if would > DB_MIN:
                cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.28)
                cr.rectangle(bx, self._y(would), bw, bottom - self._y(would))
                cr.fill()
            if out > DB_MIN:
                rgb = LIMITING_RGB if gr < -0.5 else OUT_RGB
                cr.set_source_rgb(*rgb)
                inset = bw * 0.18
                cr.rectangle(bx + inset, self._y(out), bw - 2 * inset, bottom - self._y(out))
                cr.fill()
            # channel label
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.8)
            lab = snap["channels"][i]
            ext = cr.text_extents(lab)
            cr.move_to(bx + (bw - ext.width) / 2, bottom + 16)
            cr.show_text(lab)
            # gain reduction readout
            if gr < -0.5:
                cr.set_source_rgb(*LIMITING_RGB)
                txt = f"{gr:.0f}"
                ext = cr.text_extents(txt)
                cr.move_to(bx + (bw - ext.width) / 2, y0 - 8)
                cr.show_text(txt)

        # limit line(s)
        cr.set_source_rgb(*LIMIT_RGB)
        cr.set_line_width(2)
        limits = snap["limits_db"]
        if snap["mode"] == MODE_MASTER and limits:
            segs = [(bars[0][0] - 6, bars[-1][0] + bars[-1][1] + 6, limits[0])]
        else:
            segs = [(bx - 3, bx + bw + 3, limits[i]) for i, (bx, bw) in enumerate(bars)
                    if i < len(limits)]
        for xa, xb, db in segs:
            y = self._y(db)
            cr.move_to(xa, y)
            cr.line_to(xb, y)
            cr.stroke()
            # grab handle
            cr.move_to(xb, y)
            cr.line_to(xb + 7, y - 5)
            cr.line_to(xb + 7, y + 5)
            cr.close_path()
            cr.fill()
        if snap["mode"] == MODE_MASTER and limits:
            txt = f"{limits[0]:.1f} dB"
            cr.move_to(segs[0][0], self._y(limits[0]) - 5)
            cr.show_text(txt)


class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app, engine, has_tray):
        super().__init__(application=app, title=APP_NAME)
        self.engine = engine
        self.has_tray = has_tray
        self.set_default_size(420, 380)
        self.set_icon_name("soundlock")

        hb = Gtk.HeaderBar(show_close_button=True, title=APP_NAME)
        self.set_titlebar(hb)
        self.switch = Gtk.Switch(valign=Gtk.Align.CENTER, tooltip_text="Turn SoundLock on/off")
        self._switch_handler = self.switch.connect("notify::active", self._on_switch)
        hb.pack_start(self.switch)
        gear = Gtk.Button.new_from_icon_name("emblem-system-symbolic", Gtk.IconSize.BUTTON)
        gear.set_tooltip_text("Settings")
        gear.connect("clicked", lambda *_: self.open_settings())
        hb.pack_end(gear)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=10)
        self.device_label = Gtk.Label(xalign=0, ellipsize=3)
        self.device_label.get_style_context().add_class("dim-label")
        box.pack_start(self.device_label, False, False, 0)
        self.meter = MeterView(self._on_limit)
        box.pack_start(self.meter, True, True, 0)
        self.status = Gtk.Label(xalign=0, wrap=True)
        box.pack_start(self.status, False, False, 0)
        self.add(box)
        self.show_all()

        self._last_tick = GLib.get_monotonic_time()
        GLib.timeout_add(33, self._tick)
        self.refresh_state()

    def _on_limit(self, channel, db):
        self.engine.set_limit(channel, db)

    def _on_switch(self, sw, _pspec):
        self.engine.set_enabled(sw.get_active())

    def refresh_state(self):
        snap = self.engine.snapshot()
        self.switch.handler_block(self._switch_handler)
        self.switch.set_active(snap["enabled"])
        self.switch.handler_unblock(self._switch_handler)
        dev = snap["device"] or "No output device"
        self.device_label.set_text(f"Output: {dev}")
        return False

    def _tick(self):
        t = GLib.get_monotonic_time()
        dt, self._last_tick = (t - self._last_tick) / 1e6, t
        if not self.get_visible():
            return True
        snap = self.engine.snapshot()
        self.meter.update(snap, dt)
        if snap["error"]:
            text = f"⚠ {snap['error']}"
        elif not snap["channels"]:
            text = "Waiting for an output device…"
        elif not snap["enabled"]:
            text = "SoundLock is off. Drag the orange line to set the limit, then switch it on."
        else:
            gr = min(snap["gr_db"]) if snap["gr_db"] else 0.0
            vol = max(snap["user_pct"]) if snap["user_pct"] else 0
            cur = max(snap["applied_pct"]) if snap["applied_pct"] else 0
            if gr < -0.5:
                text = f"Limiting: {gr:.1f} dB  (volume {vol}% → {cur}%)"
            else:
                text = f"Watching. Volume {vol}%"
        self.status.set_text(text)
        return True

    # settings ------------------------------------------------------------
    def open_settings(self):
        e = self.engine
        cfg = e.cfg
        snap = e.snapshot()
        dlg = Gtk.Dialog(title="SoundLock settings", transient_for=self, modal=True)
        dlg.add_button("Close", Gtk.ResponseType.CLOSE)
        grid = Gtk.Grid(column_spacing=12, row_spacing=10, margin=14)
        dlg.get_content_area().add(grid)
        row = 0

        def add(label, widget, hint=None):
            nonlocal row
            lab = Gtk.Label(label=label, xalign=0)
            grid.attach(lab, 0, row, 1, 1)
            widget.set_halign(Gtk.Align.START)
            grid.attach(widget, 1, row, 1, 1)
            if hint:
                lab.set_tooltip_text(hint)
                widget.set_tooltip_text(hint)
            row += 1

        mode = Gtk.ComboBoxText()
        mode.append(MODE_MASTER, "Master (one limit, keeps balance)")
        mode.append(MODE_CHANNEL, "Per channel")
        mode.set_active_id(snap["mode"])
        mode.connect("changed", lambda c: e.set_mode(c.get_active_id()))
        add("Filter mode", mode,
            "Per channel: every channel gets its own limit (Shift-drag moves all).")

        rel = Gtk.SpinButton.new_with_range(1, 40, 1)
        rel.set_value(cfg["release_db_per_s"])
        rel.connect("value-changed", lambda s: e.set_timing(release_db_s=s.get_value()))
        add("Release speed (dB/s)", rel,
            "How fast the volume comes back after a loud part. Lower = smoother.")

        hold = Gtk.SpinButton.new_with_range(0, 3000, 50)
        hold.set_value(cfg["hold_ms"])
        hold.connect("value-changed", lambda s: e.set_timing(hold_ms=s.get_value()))
        add("Hold time (ms)", hold, "Wait this long before bringing the volume back up.")

        tap = Gtk.ComboBoxText()
        tap.append("auto", "Auto-detect")
        tap.append("pre", "Before device volume")
        tap.append("post", "After device volume")
        tap.set_active_id(cfg["tap"])
        tap.connect("changed", lambda c: e.set_tap(c.get_active_id()))
        add("Level measured", tap,
            "Only change this if the meters react wrongly to the volume slider.")

        auto = Gtk.Switch(active=cfgmod.autostart_enabled())
        auto.connect("notify::active", lambda s, _p: cfgmod.set_autostart(s.get_active()))
        add("Start at login", auto)

        hidden = Gtk.Switch(active=bool(cfg["start_hidden"]), sensitive=self.has_tray)
        hidden.connect("notify::active", lambda s, _p: cfg.__setitem__("start_hidden", s.get_active()))
        add("Start hidden in tray", hidden,
            None if self.has_tray else "Needs AppIndicator support (gir1.2-ayatanaappindicator3-0.1).")

        reset = Gtk.Button(label="Reset limits for this device")
        reset.connect("clicked", lambda *_: e.reset_limits())
        grid.attach(reset, 0, row, 2, 1)

        dlg.show_all()
        dlg.run()
        dlg.destroy()
        try:
            cfg.save()
        except OSError:
            pass
        self.refresh_state()
