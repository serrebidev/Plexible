"""Keyboard access to Plex's hosted services."""
from datetime import datetime
import time
from urllib.parse import quote, urlsplit
import sys

import wx

from ..i18n import _
from ..online import OnlinePlex
from ..plex_service import PlayableMedia
from .wx_language import menu_shortcut
from .vod import CatalogDialog


def choose(parent, title, labels, *, channels=False, descriptions=None, reminders=False):
    if not labels:
        parent._set_status(_("No results."))
        return None, None
    with wx.Dialog(parent, title=title, style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER) as dialog:
        layout = wx.BoxSizer(wx.VERTICAL)
        layout.Add(wx.StaticText(dialog, label=title), 0, wx.ALL, 6)
        choices = wx.ListBox(dialog, choices=labels, size=(540, 320), name=title)
        choices.SetSelection(0)
        layout.Add(choices, 1, wx.ALL | wx.EXPAND, 6)
        if descriptions:
            layout.Add(wx.StaticText(dialog, label=_("Description:")), 0, wx.ALL, 6)
            details = wx.TextCtrl(dialog, value=descriptions[0], name=_("Description:"),
                                  style=wx.TE_MULTILINE | wx.TE_READONLY, size=(-1, 90))
            layout.Add(details, 0, wx.ALL | wx.EXPAND, 6)
            choices.Bind(wx.EVT_LISTBOX, lambda event: details.ChangeValue(descriptions[event.GetSelection()]))
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        actions = {}
        shortcuts = []

        def action(label, name, flags, key):
            button = wx.Button(dialog, label=label)
            buttons.Add(button, 0, wx.ALL, 5)
            identifier = button.GetId()
            actions[identifier] = name
            button.Bind(wx.EVT_BUTTON, lambda event: dialog.EndModal(identifier))
            dialog.Bind(wx.EVT_MENU, lambda event: dialog.EndModal(identifier), id=identifier)
            shortcuts.append((flags, key, identifier))

        if channels:
            action(_("Guide"), "guide", wx.ACCEL_CTRL, ord("D"))
            action(_("Toggle favorite"), "favorite", wx.ACCEL_CTRL | wx.ACCEL_SHIFT, ord("F"))
        if reminders:
            action(_("Cancel reminder"), "delete", wx.ACCEL_NORMAL, wx.WXK_DELETE)
        if shortcuts:
            dialog.SetAcceleratorTable(wx.AcceleratorTable(shortcuts))
        layout.Add(buttons)
        layout.Add(dialog.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL), 0, wx.ALL | wx.ALIGN_RIGHT, 6)
        dialog.SetSizerAndFit(layout)
        choices.Bind(wx.EVT_LISTBOX_DCLICK, lambda event: dialog.EndModal(wx.ID_OK))
        choices.SetFocus()
        result = dialog.ShowModal()
        return choices.GetSelection(), "open" if result == wx.ID_OK else actions.get(result)


def plex_page(url):
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc.lower() in {"watch.plex.tv", "app.plex.tv", "www.plex.tv", "plex.tv"}


def open_player(frame, title, url):
    """Keep protected playback, including Plex's ads, in the platform web engine."""
    if not plex_page(url):
        return
    try:
        import wx.html2 as html
        backend = html.WebViewBackendEdge if sys.platform == "win32" else html.WebViewBackendDefault
        if not html.WebView.IsBackendAvailable(backend):
            raise RuntimeError
    except (ImportError, RuntimeError):
        frame._set_status(_("Embedded Plex playback is unavailable."))
        return

    with wx.Dialog(frame, title=title, size=(980, 720),
                   style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER) as dialog:
        layout = wx.BoxSizer(wx.VERTICAL)
        try:
            view = html.WebView.New(dialog, backend=backend, name=title)
        except RuntimeError:
            view = None
        if not view:
            frame._set_status(_("Embedded Plex playback is unavailable."))
            return

        def navigate(event):
            if event.GetURL() != "about:blank" and not plex_page(event.GetURL()):
                event.Veto()

        def popup(event):
            event.Veto()
            if plex_page(event.GetURL()):
                wx.CallAfter(view.LoadURL, event.GetURL())

        view.Bind(html.EVT_WEBVIEW_NAVIGATING, navigate)
        view.Bind(html.EVT_WEBVIEW_NEWWINDOW, popup)
        view.Bind(html.EVT_WEBVIEW_LOADED, lambda event: view.SetFocus())
        view.EnableContextMenu(False)
        layout.Add(view, 1, wx.EXPAND)
        close = wx.Button(dialog, wx.ID_CANCEL, _("Close player"))
        layout.Add(close, 0, wx.ALL | wx.ALIGN_RIGHT, 6)
        dialog.SetSizer(layout)
        dialog.SetEscapeId(wx.ID_CANCEL)
        frame._playback_panel.stop_playback()
        view.LoadURL(url)
        dialog.ShowModal()


class OnlineMenu:
    def __init__(self, frame, menu):
        self.frame = frame
        self.channels = []
        self.index = 0
        self.reminders = {}
        for label, handler in [
            (_("Free movies and shows..."), self.movies),
            (_("Live TV..."), self.live),
            (_("Favorite channels..."), lambda: self.live(True)),
            (_("Reminders..."), self.list_reminders),
            (_("Current channel guide") + menu_shortcut("Ctrl+D"), self.current_guide),
        ]:
            item = menu.Append(wx.ID_ANY, label)
            frame.Bind(wx.EVT_MENU, lambda e, action=handler: action(), item)

    def load(self, fetch, done):
        if not self.frame._account:
            self.frame._set_status(_("Sign in to begin."))
            return
        self.frame._set_status(_("Loading..."))
        self.frame._library_action(lambda service: fetch(OnlinePlex(self.frame._config)), done)

    def movies(self):
        if not self.frame._account:
            self.frame._set_status(_("Sign in to begin."))
            return
        with CatalogDialog(self.frame, open_player) as dialog:
            dialog.ShowModal()

    def live(self, favorites=False):
        key = f"favorite_channels:{self.frame._account.id}" if self.frame._account else ""

        def show(rows):
            saved = set(self.frame._config.get(key, []))
            if favorites:
                rows = [r for r in rows if r["gridKey"] in saved]
            labels = [r["title"] + (" " + _("Favorite") if r["gridKey"] in saved else "") for r in rows]
            index, action = choose(self.frame, _("Enter to play, Ctrl+D for guide, Ctrl+Shift+F to toggle favorite"),
                                   labels, channels=True, descriptions=[r.get("summary", "") for r in rows])
            if not action:
                return
            if action == "favorite":
                saved.symmetric_difference_update([rows[index]["gridKey"]])
                self.frame._config.set(key, sorted(saved))
                self.frame._set_status(_("Favorites updated."))
            elif action == "guide":
                self.guide(rows, index)
            else:
                self.tune(rows, index)

        self.load(lambda api: api.channels(), show)

    def tune(self, rows, index):
        channel = rows[index]
        url = OnlinePlex(self.frame._config).live_url(channel)
        if not url:
            open_player(self.frame, channel["title"], "https://watch.plex.tv/live-tv/channel/" + quote(channel["slug"], safe=""))
            return
        self.channels, self.index = rows, index
        self.frame._start_playback(PlayableMedia(channel["title"], "live", channel["gridKey"], url, None, 0, channel))

    def current_guide(self):
        current = self.frame._playback_panel._current
        if current and current.media_type == "live":
            self.guide(self.channels, self.index)
        else:
            self.live()

    def guide(self, rows, index):
        channel = rows[index]
        account = self.frame._account

        def show(programs):
            labels = [f"{datetime.fromtimestamp(start):%a %H:%M} – {datetime.fromtimestamp(end):%H:%M} {name}"
                      for start, end, name, summary in programs]
            selected, action = choose(self.frame, channel["title"], labels, descriptions=[p[3] for p in programs])
            if not action:
                return
            start, end, name, summary = programs[selected]
            now = time.time()
            if start <= now:
                self.tune(rows, index)
                return
            key = (channel["gridKey"], start)
            if key in self.reminders:
                self.cancel(key)
                return
            message = _("Remind me when {title} starts?", title=name)
            if wx.MessageBox(message + "\n" + summary, channel["title"], wx.YES_NO, self.frame) != wx.YES:
                return

            def remind():
                self.reminders.pop(key, None)
                if not self.frame._closing and self.frame._account is account:
                    text = _("Starting now on {channel}: {title}", channel=channel["title"], title=name)
                    wx.Bell()
                    if wx.MessageBox(text + "\n" + _("Watch now?"), "Plexible",
                                     wx.YES_NO | wx.NO_DEFAULT, self.frame) == wx.YES:
                        self.tune(rows, index)

            timer = wx.CallLater(max(1, int((start - time.time()) * 1000)), remind)
            self.reminders[key] = (timer, channel["title"] + " " + labels[selected])
            self.frame._set_status(_("Reminder set."))

        self.load(lambda api: api.guide(channel), show)

    def cancel(self, key):
        if key in self.reminders:
            self.reminders.pop(key)[0].Stop()
            self.frame._set_status(_("Reminder canceled."))

    def list_reminders(self):
        keys = sorted(self.reminders, key=lambda key: key[1])
        labels = [self.reminders[key][1] for key in keys]
        index, action = choose(self.frame, _("Reminders..."), labels, reminders=True)
        if action == "delete":
            self.cancel(keys[index])

    def reset(self):
        for timer, label in self.reminders.values():
            timer.Stop()
        self.reminders.clear()
        self.channels = []
