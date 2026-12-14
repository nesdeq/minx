"""Dialogs over minx's memory, background jobs, system prompt, saved replies and stderr."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from gi.repository import Adw, GObject, Gtk, GtkSource

from minx import __version__
from minx.gtk import APP_ID, APP_NAME, layout
from minx.gtk.memorylines import parse_entry, split_meta
from minx.gtk.widgets import SourceBuffer, TermView, icon_button, plain_row, text_label

if TYPE_CHECKING:
    from minx.gtk.window import MainWindow

SHORTCUTS = (
    ("Send", "Return"),
    ("New line", "<Shift>Return"),
    ("Stop minx", "Escape"),
    ("Earlier input", "Up"),
    ("Later input", "Down"),
    ("Attach a file", "<Control>o"),
    ("Settings", "F9"),
    ("Zoom in", "<Control>plus"),
    ("Zoom out", "<Control>minus"),
    ("Reset zoom", "<Control>0"),
    ("Keyboard shortcuts", "<Control>question"),
    ("Quit", "<Control>q"),
)


class _Latest:
    """Wraps result handlers so only the latest lookup's answer is shown, since the bridge answers each on its own thread and an older one can arrive after it."""

    def __init__(self) -> None:
        self._asked = 0

    def __call__(self, show: Callable[[bool, object], None]) -> Callable[[bool, object], None]:
        self._asked += 1
        asked = self._asked

        def answer(ok: bool, data: object) -> None:
            if asked == self._asked:
                show(ok, data)

        return answer


def _scrolled(child: Gtk.Widget) -> Gtk.ScrolledWindow:
    return Gtk.ScrolledWindow(
        hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True, vexpand=True, child=child
    )


def _page(child: Gtk.Widget) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    box.add_css_class("dialog-page")
    box.append(child)
    return box


def _while_idle(window: MainWindow, widget: Gtk.Widget) -> None:
    """A widget that runs a command is usable only while minx is idle."""
    window.bind_property("idle", widget, "sensitive", GObject.BindingFlags.SYNC_CREATE)


class _Dialog(Adw.Dialog):
    """A dialog one reading column wide and as tall as the window, under a header bar."""

    def __init__(self, title: str, window: Gtk.Window) -> None:
        # text views report their height only once laid out, so the window's height stands in
        super().__init__(title=title, content_width=layout.COLUMN_WIDTH, content_height=window.get_height())
        self.header = Adw.HeaderBar()
        self.toolbar = Adw.ToolbarView()
        self.toolbar.add_top_bar(self.header)
        self.set_child(self.toolbar)


class MemoryDialog(_Dialog):
    """The mem0 archive: list, search, forget, save, and the core digest."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__("Memory", window)
        self._window = window
        self._query = ""
        self._newest = _Latest()
        stack = Adw.ViewStack()
        self.header.set_title_widget(Adw.ViewSwitcher(stack=stack, policy=Adw.ViewSwitcherPolicy.WIDE))
        # a command's own idle refreshes the dialog, so none of them asks again when done
        reload = icon_button("view-refresh-symbolic", "Reload the digest from the store",
                             lambda: window.run_command("/memory reload"))
        _while_idle(window, reload)
        self.header.pack_start(reload)

        archive = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self._search = Gtk.SearchEntry(placeholder_text="Search the archive (Enter runs it)")
        self._search.connect("activate", self._searched)
        self._search.connect("stop-search", self._cleared)
        self._search.connect("changed", self._maybe_cleared)
        archive.append(self._search)
        self._status = text_label("", "caption", "dim-label")
        archive.append(self._status)
        self._entries = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self._entries.add_css_class("boxed-list")
        archive.append(_scrolled(self._entries))
        stack.add_titled_with_icon(_page(archive), "archive", "Archive", "view-list-symbolic")

        self._digest = text_label("")
        digest = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        digest.append(text_label("Core facts ride every request as the digest.", "caption", "dim-label"))
        digest.append(self._digest)
        stack.add_titled_with_icon(_page(_scrolled(digest)), "digest", "Core Digest", "starred-symbolic")

        form = Adw.PreferencesGroup(
            description="Explicit saves are stored verbatim. A core fact joins the digest at once."
        )
        self._fact = Adw.EntryRow(title="Fact")
        self._fact.connect("entry-activated", lambda _row: self._save())
        self._core = Adw.SwitchRow(title="Core Fact", subtitle="Always in the prompt")
        save = Adw.ButtonRow(title="Save", start_icon_name="document-save-symbolic")
        save.connect("activated", lambda _row: self._save())
        _while_idle(window, save)
        for row in (self._fact, self._core, save):
            form.add(row)
        saving = Adw.PreferencesPage()
        saving.add(form)
        stack.add_titled_with_icon(saving, "save", "Save", "list-add-symbolic")

        self.toolbar.set_content(stack)
        self.refresh()

    def refresh(self) -> None:
        digest = self._window.state.get("memory_digest")
        self._digest.set_text(digest or "The digest is empty: no core facts yet.")
        if self._query:
            self._window.query("memory_search", self._query, self._newest(self._found))
        else:
            self._window.query("memory_list", None, self._newest(self._listed))

    def _searched(self, entry: Gtk.SearchEntry) -> None:
        self._query = entry.get_text().strip()
        self._status.set_text("Searching...")
        self.refresh()

    def _cleared(self, entry: Gtk.SearchEntry) -> None:
        entry.set_text("")

    def _maybe_cleared(self, entry: Gtk.SearchEntry) -> None:
        if self._query and not entry.get_text().strip():
            self._query = ""
            self.refresh()

    def _failed(self, data: object) -> None:
        self._entries.remove_all()
        self._entries.append(self._row("", f"error: {data}", None))
        self._status.set_text("")  # no caption: "no memories" or "results" would disguise the failure

    def _listed(self, ok: bool, data: object) -> None:
        if not ok or not isinstance(data, list):
            self._failed(data)
            return
        self._entries.remove_all()
        entries = 0
        for line in (str(line) for line in data):
            parsed = parse_entry(line)
            if parsed is None:
                self._entries.append(self._row("", line, None))
                continue
            entries += 1
            memory_id, meta, text = parsed
            self._entries.append(self._row(meta, text, memory_id))
        self._status.set_text(
            f"{entries} entr{'y' if entries == 1 else 'ies'}" if entries else "No memories stored yet."
        )

    def _found(self, ok: bool, data: object) -> None:
        if not ok:
            self._failed(data)
            return
        self._entries.remove_all()
        for line in str(data).splitlines():
            meta, text = split_meta(line)
            self._entries.append(self._row(meta, text, None))
        self._status.set_text(f"Results for “{self._query}”, best match first")

    def _row(self, meta: str, text: str, memory_id: str | None) -> Adw.ActionRow:
        row = plain_row(Adw.ActionRow(title_selectable=True), text, meta)
        if memory_id:
            forget = icon_button("user-trash-symbolic", "Forget this memory", lambda: confirm(
                "Forget This Memory?", text, "Forget",
                lambda: self._window.run_command(f"/memory forget id:{memory_id}"),
            ).present(self._window))
            _while_idle(self._window, forget)
            row.add_suffix(forget)
        return row

    def _save(self) -> None:
        fact = self._fact.get_text().strip()
        if not fact:
            return
        verb = "core" if self._core.get_active() else "add"
        if self._window.run_command(f"/memory {verb} {fact}"):
            self._fact.set_text("")


class JobsDialog(_Dialog):
    """Background shell jobs and their logs, each running one stoppable."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__("Background Jobs", window)
        self._window = window
        self._log: tuple[int, TermView] | None = None
        self._stop: Gtk.Button | None = None
        self._running: dict[object, bool] = {}
        self._newest_listing = _Latest()
        self._newest_log = _Latest()
        self._jobs = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self._jobs.add_css_class("boxed-list")
        self._listing = _page(_scrolled(self._jobs))
        self._empty = Adw.StatusPage(
            icon_name="utilities-terminal-symbolic",
            title="No Background Jobs",
            description="Answer a shell approval with Run in Background to start one.",
        )
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(self._empty)
        box.append(self._listing)
        self.header.pack_start(icon_button("view-refresh-symbolic", "Refresh", self.refresh))
        self.toolbar.set_content(box)
        self._nav = Adw.NavigationView()
        self.set_child(self._nav)  # frees the toolbar to become the first page
        self._nav.add(Adw.NavigationPage(title="Background Jobs", child=self.toolbar))
        self._nav.connect("popped", self._popped)
        self._show(window.state.get("jobs", []))
        self.refresh()  # a job can end after the last snapshot; the bridge knows now

    def refresh(self, jobs: list | None = None) -> None:
        """The listing from a snapshot's jobs, or asked of minx without one; either leaves an answer still on its way stale."""
        # a failed lookup keeps the last listing: its jobs are detached and may well still run
        show = self._newest_listing(lambda ok, data: self._show(data) if ok else None)
        if jobs is None:
            self._window.query("jobs", None, show)
        else:
            show(True, jobs)

    def _show(self, jobs: object) -> None:
        items = [job for job in jobs if isinstance(job, dict)] if isinstance(jobs, list) else []
        running = {job.get("id"): bool(job.get("running")) for job in items}
        if self._log is not None:
            job_id, view = self._log
            if self._running.get(job_id) and not running.get(job_id):
                self._load(job_id, view)  # the open job just ended, so its log is whole; a running one reloads on Reload
            if self._stop is not None:
                self._stop.set_visible(bool(running.get(job_id)))
        self._running = running
        self._jobs.remove_all()
        for job in items:
            row = plain_row(
                Adw.ActionRow(activatable=True),
                f"Job {job.get('id')} ({job.get('status')})",
                "; ".join(job.get("commands", [])),
            )
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda _row, job=job: self._open(job))
            self._jobs.append(row)
        self._empty.set_visible(not items)
        self._listing.set_visible(bool(items))

    def _open(self, job: dict) -> None:
        view = TermView()
        job_id = int(job.get("id", 0))
        header = Adw.HeaderBar()
        header.pack_start(icon_button("view-refresh-symbolic", "Reload the log", lambda: self._load(job_id, view)))
        header.pack_end(icon_button("document-open-symbolic", "Open the log file",
                                    lambda: self._window.open_file(str(job.get("log", "")))))
        stop = Gtk.Button(label="Stop", tooltip_text="End the job: SIGTERM to its process group",
                          visible=bool(self._running.get(job.get("id"))))
        stop.add_css_class("destructive-action")
        stop.connect("clicked", lambda _button: self._window.run_command(f"/jobs stop {job_id}"))
        _while_idle(self._window, stop)
        header.pack_end(stop)
        page = Adw.ToolbarView()
        page.add_top_bar(header)
        page.set_content(_page(_scrolled(view)))
        self._log = (job_id, view)
        self._stop = stop
        self._nav.push(Adw.NavigationPage(title=f"Job {job_id}", child=page))
        self._load(job_id, view)

    def _load(self, job_id: int, view: TermView) -> None:
        self._window.query("job_log", job_id, self._newest_log(lambda ok, data: view.reset(
            (str(data) or "(no output yet)") if ok else f"error: {data}")))

    def _popped(self, *_args) -> None:
        self._log = None
        self._stop = None


class SystemPromptDialog(_Dialog):
    """The instructions minx sends, editable; Apply runs /system with them."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__("System Prompt", window)
        self._window = window
        self._buffer = SourceBuffer("markdown")
        self._buffer.set_text(window.state.get("instructions", ""))
        view = GtkSource.View(buffer=self._buffer, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        view.add_css_class("prompt-view")
        self._buffer.follow_theme(view)
        default = Gtk.Button(label="Default", tooltip_text="Fill in minx's built-in instructions")
        default.connect("clicked", lambda _button: self._buffer.set_text(
            window.hello.get("default_instructions", "")))
        apply = Gtk.Button(label="Apply")
        apply.add_css_class("suggested-action")
        apply.connect("clicked", self._apply)
        _while_idle(window, apply)
        self.header.pack_start(default)
        self.header.pack_end(apply)
        self.toolbar.set_content(_scrolled(view))

    def _apply(self, _button: Gtk.Button) -> None:
        text = self._buffer.text.strip()
        if not text:
            self._window.toast("the system prompt cannot be empty")
            return
        self._window.run_command(f"/system {text}", on_done=self.close)


class DiagnosticsDialog(_Dialog):
    """Everything minx wrote to stderr while this window was open."""

    def __init__(self, window: Gtk.Window, text: str) -> None:
        super().__init__("minx Stderr", window)
        self._view = TermView()
        self._placeholder = not text
        self._view.reset(text or "(nothing yet)")
        self.header.pack_start(icon_button("edit-copy-symbolic", "Copy all",
                                           lambda: self.get_clipboard().set(self._view.text)))
        self.toolbar.set_content(_page(_scrolled(self._view)))

    def feed(self, text: str) -> None:
        if self._placeholder:
            self._placeholder = False
            self._view.reset("")  # the first thing minx writes replaces the placeholder
        self._view.feed(text)


def save_reply(on_save: Callable[[str], None]) -> Adw.AlertDialog:
    dialog = Adw.AlertDialog(
        heading="Save Last Reply",
        body="Leave the name empty and the model names the file. Either way it lands in the output folder.",
    )
    entry = Gtk.Entry(placeholder_text="name.md (optional)", activates_default=True)
    dialog.set_extra_child(entry)
    dialog.add_response("cancel", "Cancel")
    dialog.add_response("save", "Save")
    dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
    dialog.set_default_response("save")
    dialog.set_close_response("cancel")
    dialog.connect("response", lambda _dialog, response: response == "save" and on_save(entry.get_text().strip()))
    return dialog


def confirm(heading: str, body: str, action: str, on_yes: Callable[[], None]) -> Adw.AlertDialog:
    dialog = Adw.AlertDialog(heading=heading, body=body)
    dialog.add_response("cancel", "Cancel")
    dialog.add_response("go", action)
    dialog.set_response_appearance("go", Adw.ResponseAppearance.DESTRUCTIVE)
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")
    dialog.connect("response", lambda _dialog, response: response == "go" and on_yes())
    return dialog


def shortcuts() -> Adw.ShortcutsDialog:
    dialog = Adw.ShortcutsDialog()
    section = Adw.ShortcutsSection.new(None)
    for title, accelerator in SHORTCUTS:
        section.add(Adw.ShortcutsItem.new(title, accelerator))
    dialog.add(section)
    return dialog


def about(hello: dict) -> Adw.AboutDialog:
    return Adw.AboutDialog(
        application_name=APP_NAME,
        application_icon=APP_ID,
        version=__version__,
        comments=f"The GTK4 window of minx {hello.get('minx_version', '')}, "
        "the OpenAI Responses API chat harness.",
    )
