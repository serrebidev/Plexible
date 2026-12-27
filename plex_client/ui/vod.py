"""Native Plex on-demand catalog. Keep the parent selection when returning from a player."""
import threading

import wx

from ..i18n import _
from ..online import OnlinePlex
from .. import screen_reader


class CatalogDialog(wx.Dialog):
    def __init__(self, frame, play):
        super().__init__(frame, title=_("Free movies and shows..."),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.frame = frame
        self.api = OnlinePlex(frame._config)
        self.play = play
        self.history = []
        self.request = 0
        self.rows = []
        self.heading = wx.StaticText(self, label=_("Choose a title"))
        self.list = wx.ListBox(self, size=(560, 345))
        description = wx.StaticText(self, label=_("Description:"))
        self.summary = wx.TextCtrl(self, style=wx.TE_MULTILINE | wx.TE_READONLY, size=(-1, 90),
                                   name=_("Description:"))
        self.open = wx.Button(self, wx.ID_OPEN, _("&Open"))
        self.open.SetDefault()
        self.back = wx.Button(self, wx.ID_BACKWARD, _("&Back"))
        close = wx.Button(self, wx.ID_CANCEL, _("Close"))
        layout = wx.BoxSizer(wx.VERTICAL)
        for control in (self.heading, self.list, description, self.summary):
            layout.Add(control, int(control is self.list), wx.ALL | wx.EXPAND, 5)
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        for button in (self.open, self.back, close):
            buttons.Add(button, 0, wx.ALL, 5)
        layout.Add(buttons, 0, wx.ALIGN_RIGHT)
        self.SetSizerAndFit(layout)
        self.list.Bind(wx.EVT_LISTBOX, self.describe)
        self.list.Bind(wx.EVT_LISTBOX_DCLICK, self.activate)
        self.open.Bind(wx.EVT_BUTTON, self.activate)
        self.back.Bind(wx.EVT_BUTTON, self.go_back)
        self.Bind(wx.EVT_CHAR_HOOK, self.key)
        self.Bind(wx.EVT_CLOSE, lambda event: self.EndModal(wx.ID_CANCEL))
        self.show_rows(_("Free movies and shows..."), [
            {"title": _("Search free movies and shows..."), "action": "search"},
            {"title": _("Continue Watching"), "action": "resume"},
            {"title": _("Featured collections"), "action": "categories"},
            {"title": _("Movies by genre"), "action": "movies"},
            {"title": _("Shows by genre"), "action": "shows"},
        ])

    def key(self, event):
        if event.GetKeyCode() == wx.WXK_BACK:
            self.go_back(event)
        elif event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and self.list.HasFocus():
            self.activate(event)
        else:
            event.Skip()

    def show_rows(self, title, rows, index=0):
        self.rows = rows
        self.heading.SetLabel(title)
        self.list.SetName(title)
        labels = []
        for row in rows:
            name = row["title"]
            if row.get("type") == "episode":
                name = f"{row.get('grandparentTitle', '')} S{row.get('parentIndex', '')} E{row.get('index', '')} {name}"
            if row.get("year"):
                name += f" ({row['year']})"
            labels.append(name)
        self.list.Set(labels)
        self.list.SetSelection(index)
        self.open.Enable()
        self.back.Enable(bool(self.history))
        self.describe()
        self.list.SetFocus()

    def describe(self, event=None):
        index = self.list.GetSelection()
        if index != wx.NOT_FOUND:
            self.summary.ChangeValue(self.rows[index].get("summary") or "")

    def go_back(self, event):
        self.request += 1
        if self.history:
            self.show_rows(*self.history.pop())
        else:
            self.EndModal(wx.ID_CANCEL)

    def activate(self, event):
        index = self.list.GetSelection()
        if index == wx.NOT_FOUND or not self.open.IsEnabled():
            return
        row = self.rows[index]
        action = row.get("action")
        title = row["title"]
        if action == "search":
            with wx.TextEntryDialog(self, title, title) as prompt:
                if prompt.ShowModal() != wx.ID_OK:
                    return
                title = prompt.GetValue().strip()
                if not title:
                    return
        self.request += 1
        request = self.request
        self.history.append((self.heading.GetLabel(), self.rows, index))
        self.back.Enable()
        self.open.Disable()
        self.heading.SetLabel(_("Loading..."))
        self.summary.ChangeValue("")
        self.list.Clear()

        def fetch():
            if action == "search":
                return self.api.search(title)
            if action == "resume":
                return self.api.resume()
            if action == "categories":
                return self.api.categories()
            if action in ("movies", "shows"):
                return self.api.genres(1 if action == "movies" else 2)
            if row.get("type") in ("movie", "episode", "clip") and not row.get("key", "").startswith("/hubs/"):
                return self.api.web_url(row) or self.api.web_url(self.api.details(row))
            items, more = self.api.titles(row, row.get("start", 0))
            if more:
                items.append({"title": _("More titles..."), "key": row["key"], "start": more})
            return items

        def finish(result):
            if not self or not self.IsModal() or self.request != request:
                return
            if not result or isinstance(result, str):
                self.go_back(None)
                if result:
                    self.play(self.frame, row["title"], result)
                    self.list.SetFocus()
                else:
                    message = _("No results.") if result == [] else _("Plex could not complete this action.")
                    self.summary.ChangeValue(message)
                    screen_reader.speak(message)
                return
            self.show_rows(title, result)

        def worker():
            try:
                result = fetch()
            except Exception:
                result = None
            wx.CallAfter(finish, result)

        threading.Thread(target=worker, daemon=True).start()
