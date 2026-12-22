"""The main window: one minx session with its chat, composer, settings and dialogs."""

from __future__ import annotations

import itertools
import sys
from collections.abc import Callable

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from minx.gtk import APP_NAME, dialogs, layout
from minx.gtk.backend import Backend
from minx.gtk.chat import ChatScroller, ChatView
from minx.gtk.composer import Composer
from minx.gtk.settings import SettingsPanel
from minx.gtk.widgets import TermView, open_path
from minx.gtk.zoom import Zoom

# menu actions that run one minx command as written, echoed into the chat
_COMMAND_ACTIONS = {
    "new-thread": "/new",
    "compact": "/compact",
    "tokens": "/tokens",
    "usage": "/usage",
    "thread-info": "/id",
    "command-help": "/help",
    "save-transcript": "/save all",
}
_IDLE_ACTIONS = (*_COMMAND_ACTIONS, "save-reply", "attach")
_READY_ACTIONS = ("memory", "jobs", "system-prompt")

_MENU = (
    (("New Thread", "new-thread"), ("Compact History", "compact"), ("Count Input Tokens", "tokens")),
    (("Save Last Reply…", "save-reply"), ("Save Transcript", "save-transcript")),
    (("Memory", "memory"), ("Background Jobs", "jobs"), ("System Prompt", "system-prompt")),
    (("Session Usage", "usage"), ("Thread Info", "thread-info"), ("minx Commands", "command-help"),
     ("minx Stderr", "diagnostics")),
    (("Keyboard Shortcuts", "shortcuts"), (f"About {APP_NAME}", "about")),
)


def _menu() -> Gio.Menu:
    menu = Gio.Menu()
    zoom = Gio.MenuItem()
    zoom.set_attribute_value("custom", GLib.Variant.new_string("zoom"))  # the slot _zoom_controls fills
    top = Gio.Menu()
    top.append_item(zoom)
    menu.append_section(None, top)
    for items in _MENU:
        section = Gio.Menu()
        for label, action in items:
            section.append(label, f"win.{action}")
        menu.append_section(None, section)
    return menu


def _without_prompt(argv: list[str]) -> list[str]:
    """minx's switches less --prompt, whose message a restarted minx must not send a second time."""
    kept: list[str] = []
    value = False
    for arg in argv:
        if value:
            value = False
        elif arg == "--prompt":
            value = True  # the parser takes the next token as the prompt, whatever it looks like
        elif not arg.startswith("--prompt="):
            kept.append(arg)
    return kept


def _zoom_controls(zoom: Zoom) -> Gtk.Box:
    """The menu's zoom row: smaller, the current size (a click resets it), larger."""
    smaller = Gtk.Button(icon_name="zoom-out-symbolic", action_name="app.zoom-out",
                         tooltip_text="Zoom Out (Ctrl+Minus)")
    level = Gtk.Button(action_name="app.zoom-reset", tooltip_text="Reset Zoom (Ctrl+0)", hexpand=True)
    zoom.bind_property("percent", level, "label", GObject.BindingFlags.SYNC_CREATE,
                       lambda _binding, percent: f"{percent}%")
    larger = Gtk.Button(icon_name="zoom-in-symbolic", action_name="app.zoom-in",
                        tooltip_text="Zoom In (Ctrl+Plus)")
    row = Gtk.Box(spacing=6)
    for button in (smaller, level, larger):
        button.add_css_class("flat")
        row.append(button)
    smaller.add_css_class("circular")
    larger.add_css_class("circular")
    return row


class MainWindow(Adw.ApplicationWindow):
    """Owns the minx process; routes its events to the chat and its state to the controls."""

    busy = GObject.Property(type=bool, default=False)
    ready = GObject.Property(type=bool, default=False)
    idle = GObject.Property(type=bool, default=False)

    def __init__(self, application: Adw.Application, argv: list[str]) -> None:
        super().__init__(
            application=application,
            title=APP_NAME,
            default_width=layout.WINDOW_WIDTH,
            default_height=layout.WINDOW_HEIGHT,
        )
        self._argv = argv
        self._ids = itertools.count(1)
        self._origins: dict[int, str] = {}
        self._done: dict[int, Callable[[], None]] = {}
        self._queries: dict[int, Callable[[bool, object], None]] = {}
        self._origin: str | None = None
        self._closing = False
        self._abandoned = False
        self._startup: list[str] = []
        self._stderr: list[str] = []
        self._session_stderr = 0  # where this session's part of _stderr begins
        self._memory: dialogs.MemoryDialog | None = None
        self._jobs: dialogs.JobsDialog | None = None
        self._diagnostics: dialogs.DiagnosticsDialog | None = None
        self.hello: dict = {}
        self.state: dict = {}
        self.backend: Backend | None = None
        self._build()
        self._install_actions()
        self.connect("close-request", self._close_requested)
        self.connect("notify::busy", self._sync_sensitivity)
        self.connect("notify::ready", self._sync_sensitivity)
        self._start()

    def _build(self) -> None:
        self.chat = ChatView(self._answer, self.open_file, self._show_diagnostics)
        self.scroller = ChatScroller(self.chat)
        self.composer = Composer()
        self.composer.connect("send", self._send)
        self.composer.connect("stop", lambda _composer: self._stop())
        self.composer.connect("attach", lambda _composer: self.activate_action("win.attach", None))
        self.composer.connect("detach", lambda _composer, index: self.run_command(f"/ui-detach {index}"))
        chat_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        chat_page.append(self.scroller)
        chat_page.append(Adw.Clamp(maximum_size=layout.COLUMN_WIDTH, child=self.composer))
        # local, so Escape in a dialog closes the dialog instead of stopping minx
        stop = Gtk.ShortcutController(scope=Gtk.ShortcutScope.LOCAL)
        stop.add_shortcut(Gtk.Shortcut(
            trigger=Gtk.ShortcutTrigger.parse_string("Escape"), action=Gtk.NamedAction.new("win.stop")
        ))
        chat_page.add_controller(stop)
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", self._dropped)
        chat_page.add_controller(drop)

        starting = Adw.StatusPage(
            title="Starting minx", description="Checking the model and opening the memory store", child=Adw.Spinner()
        )
        self._failure_text = TermView()
        failure_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True, child=self._failure_text
        )
        failure_scroll.add_css_class("card")
        retry = Gtk.Button(label="Try Again", halign=Gtk.Align.CENTER)
        retry.add_css_class("pill")
        retry.add_css_class("suggested-action")
        retry.connect("clicked", lambda _button: self._restart())
        failure_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        failure_box.append(failure_scroll)
        failure_box.append(retry)
        failure = Adw.StatusPage(
            icon_name="dialog-error-symbolic",
            title="minx Did Not Start",
            child=Adw.Clamp(maximum_size=layout.COLUMN_WIDTH, child=failure_box),
        )
        self._abandon_label = Gtk.Label(label="Abandon Memory Writes", wrap=True, justify=Gtk.Justification.CENTER)
        abandon = Gtk.Button(child=self._abandon_label, halign=Gtk.Align.CENTER)
        abandon.add_css_class("pill")
        abandon.add_css_class("destructive-action")
        abandon.connect("clicked", lambda _button: self._abandon())
        self._closing_page = Adw.StatusPage(title="Closing minx", child=abandon)

        # only the shown page sizes the window, so a hidden page's wide button cannot widen it
        self._stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, hhomogeneous=False,
                                vhomogeneous=False)
        for name, page in (("starting", starting), ("chat", chat_page), ("failed", failure),
                           ("closing", self._closing_page)):
            self._stack.add_named(page, name)

        self._title = Adw.WindowTitle(title=APP_NAME)
        header = Adw.HeaderBar(title_widget=self._title)
        sidebar_toggle = Gtk.ToggleButton(icon_name="sidebar-show-symbolic", tooltip_text="Settings (F9)")
        header.pack_start(sidebar_toggle)
        menu = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=_menu(), primary=True,
                              tooltip_text="Main Menu")
        menu.get_popover().add_child(_zoom_controls(self.get_application().zoom), "zoom")
        header.pack_end(menu)
        self._spinner = Adw.Spinner(visible=False, tooltip_text="minx is working")
        header.pack_end(self._spinner)
        self._banner = Adw.Banner(button_label="Restart")
        self._banner.set_use_markup(False)
        self._banner.connect("button-clicked", lambda _banner: self._restart())
        content = Adw.ToolbarView()
        content.add_top_bar(header)
        content.add_top_bar(self._banner)
        content.set_content(self._stack)

        self.settings = SettingsPanel(
            self.run_command,
            self._choose_file,
            lambda heading, body, action, on_yes: dialogs.confirm(heading, body, action, on_yes).present(self),
            self.open_file,
        )
        sidebar = Adw.ToolbarView()
        sidebar.add_top_bar(Adw.HeaderBar(
            title_widget=Adw.WindowTitle(title="Settings"),
            show_start_title_buttons=False,
            show_end_title_buttons=False,
        ))
        sidebar.set_content(self.settings)

        self._split = Adw.OverlaySplitView(collapsed=True, sidebar=sidebar, content=content)
        self._split.bind_property(
            "show-sidebar", sidebar_toggle, "active",
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE,
        )
        self._toasts = Adw.ToastOverlay(child=self._split)
        self.set_content(self._toasts)

    def _install_actions(self) -> None:
        for name, line in _COMMAND_ACTIONS.items():
            self._action(name, lambda line=line: self.run_command(line, origin="menu"))
        self._action("save-reply", lambda: dialogs.save_reply(
            lambda name: self.run_command(f"/save {name}".rstrip(), origin="menu")).present(self))
        self._action("attach", lambda: self._choose_file(lambda path: self.run_command(f"/attach {path}")))
        self._action("stop", self._stop)
        self._action("memory", self._show_memory)
        self._action("jobs", self._show_jobs)
        self._action("system-prompt", lambda: dialogs.SystemPromptDialog(self).present(self))
        self._action("diagnostics", self._show_diagnostics)
        self._action("shortcuts", lambda: dialogs.shortcuts().present(self))
        self._action("about", lambda: dialogs.about(self.hello).present(self))
        self.add_action(Gio.PropertyAction.new("toggle-sidebar", self._split, "show-sidebar"))
        self._sync_sensitivity()

    def _action(self, name: str, callback: Callable[[], object]) -> None:
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", lambda _action, _param: callback())
        self.add_action(action)

    def _sync_sensitivity(self, *_args) -> None:
        busy, ready = self.props.busy, self.props.ready
        idle = ready and not busy and not self._closing
        if self.props.idle != idle:
            self.props.idle = idle
        self.composer.set_busy(busy)
        self.composer.set_sensitive(ready and not self._closing)
        self._spinner.set_visible(busy)
        self.settings.set_sensitive(idle)
        for name in _IDLE_ACTIONS:
            self.lookup_action(name).set_enabled(idle)
        for name in _READY_ACTIONS:
            self.lookup_action(name).set_enabled(ready and not self._closing)
        self.lookup_action("stop").set_enabled(busy)

    def _start(self) -> None:
        self._startup.clear()
        self._session_stderr = len(self._stderr)
        self._stack.set_visible_child_name("starting")
        backend = Backend(sys.executable, self._argv)  # minx runs in this very install
        backend.connect("event", self._event)
        backend.connect("stderr", self._on_stderr)
        backend.connect("exited", self._exited)
        self.backend = backend
        try:
            backend.start()
        except OSError as exc:
            self.backend = None
            self._fail(
                f"Cannot run this install's interpreter {backend.python}: {exc}\n\n"
                "Run ./install.sh again to rebuild it."
            )

    def _restart(self) -> None:
        if self.backend is not None and self.backend.running:
            return
        self._banner.set_revealed(False)
        if self.chat.get_first_child() is not None:
            self.chat.divider("minx restarted, in a fresh session")
        self._start()

    def _fail(self, text: str) -> None:
        self._failure_text.reset(text)
        self._stack.set_visible_child_name("failed")

    def toast(self, text: str) -> None:
        toast = Adw.Toast()
        toast.set_use_markup(False)  # before the title, which would otherwise be parsed
        toast.set_title(text)
        self._toasts.add_toast(toast)

    def open_file(self, path: str) -> None:
        if path:
            open_path(self, path, self.toast)

    def _can_run(self) -> bool:
        return self.backend is not None and self.props.idle

    def _submit(self, line: str, origin: str, history: bool, on_done: Callable[[], None] | None) -> None:
        assert self.backend is not None
        request = next(self._ids)
        self._origins[request] = origin
        if on_done is not None:
            self._done[request] = on_done
        self.props.busy = True  # at once, so a second click cannot queue behind this one
        self.backend.send("line", id=request, text=line, history=history)

    def run_command(self, line: str, origin: str = "quiet", on_done: Callable[[], None] | None = None) -> bool:
        """Runs a minx command; quiet ones answer in toasts, menu ones in the chat."""
        if not self._can_run():
            self.toast("minx is busy; try again when it is done")
            return False
        if origin == "menu":
            self.chat.user(line, command=True)
            self.scroller.scroll_to_end()
        self._submit(line, origin, False, on_done)
        return True

    def query(self, name: str, arg: object, callback: Callable[[bool, object], None]) -> None:
        """A read-only lookup the bridge answers even mid-turn."""
        if self.backend is None or not self.backend.running or not self.props.ready:
            callback(False, "minx is not running")
            return
        request = next(self._ids)
        self._queries[request] = callback
        self.backend.send("query", id=request, name=name, arg=arg)

    def _send(self, _composer: Composer, text: str) -> bool:
        """Takes the composer's message when minx can run it; a refusal leaves the text in the composer."""
        if not self._can_run():
            return False
        line = text.strip()
        command = line.startswith("/")
        self.chat.user(line, [] if command else list(self.state.get("attachments", [])), command)
        self.scroller.scroll_to_end()
        self._submit(line, "chat", True, None)
        return True

    def _answer(self, gate_id: int, value: str) -> None:
        if self.backend is not None:
            self.backend.send("answer", id=gate_id, value=value)

    def _stop(self) -> None:
        if self.props.busy and self.backend is not None:
            self.backend.interrupt()

    def _choose_file(self, on_path: Callable[[str], None]) -> None:
        def done(dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
            try:
                chosen = dialog.open_finish(result)
            except GLib.Error:
                return  # dismissed
            path = chosen.get_path() if chosen is not None else None
            if path:
                on_path(path)
            else:
                self.toast("only local files can be used")

        Gtk.FileDialog(title="Choose a File", modal=True).open(self, None, done)

    def _dropped(self, _target: Gtk.DropTarget, value: object, _x: float, _y: float) -> bool:
        files = value.get_files() if isinstance(value, Gdk.FileList) else []
        paths = [path for path in (item.get_path() for item in files) if path]
        if not paths or not self._can_run():
            self.toast("minx is busy; drop the file again when it is done" if paths else "only local files can be attached")
            return False

        def attach(remaining: list[str]) -> None:
            if remaining:
                self.run_command(f"/attach {remaining[0]}", on_done=lambda: attach(remaining[1:]))

        attach(paths)
        return True

    def _show_memory(self) -> None:
        if self._memory is None:
            self._memory = dialogs.MemoryDialog(self)
            self._memory.connect("closed", lambda _dialog: setattr(self, "_memory", None))
        self._memory.present(self)

    def _show_jobs(self) -> None:
        if self._jobs is None:
            self._jobs = dialogs.JobsDialog(self)
            self._jobs.connect("closed", lambda _dialog: setattr(self, "_jobs", None))
        self._jobs.present(self)

    def _show_diagnostics(self) -> None:
        if self._diagnostics is None:
            self._diagnostics = dialogs.DiagnosticsDialog(self, "".join(self._stderr))
            self._diagnostics.connect("closed", lambda _dialog: setattr(self, "_diagnostics", None))
        self._diagnostics.present(self)

    def _update_title(self) -> None:
        s = self.state
        parts = [str(s.get("model", "")), f"effort {s.get('effort') or 'model default'}"]
        if s.get("auto"):
            parts.append("answering every gate")
        elif s.get("yes"):
            parts.append("approving y/N gates")
        self._title.set_subtitle(" · ".join(parts))

    def _event(self, backend: Backend, event: dict) -> None:
        if backend is not self.backend:
            return
        handler = getattr(self, f"_ev_{event.get('ev')}", None)
        if handler is not None:
            handler(event)

    def _ev_hello(self, event: dict) -> None:
        self.hello = event
        self.settings.configure(event)

    def _ev_history(self, event: dict) -> None:
        self.composer.set_history([str(item) for item in event.get("items", [])])

    def _ev_out(self, event: dict) -> None:
        kind, text = str(event.get("kind", "info")), str(event.get("text", ""))
        if not self.props.ready:
            self._startup.append(text)
        if self._closing:
            self._closing_page.set_description(GLib.markup_escape_text(text))  # the description is markup
        if self._origin == "quiet":
            self.toast(text)
            return
        self.chat.out(kind, text)
        if kind != "status":
            return
        # a job's end and a background save each arrive as a status line, with no idle after it
        if self._jobs is not None:
            self._jobs.refresh()
        if self._memory is not None:
            self._memory.refresh_stored()

    def _ev_reply(self, _event: dict) -> None:
        self.chat.reply()

    def _ev_delta(self, event: dict) -> None:
        self.chat.delta(str(event.get("text", "")))

    def _ev_dim(self, event: dict) -> None:
        self.chat.dim(str(event.get("kind", "dim")), str(event.get("text", "")))

    def _ev_break(self, _event: dict) -> None:
        self.chat.split()

    def _ev_block(self, event: dict) -> None:
        self.chat.block(str(event.get("title", "")), str(event.get("body", "")))

    def _ev_confirm(self, event: dict) -> None:
        self.chat.confirm(int(event["id"]), str(event.get("prompt", "")),
                          [str(choice) for choice in event.get("choices", [])])

    def _ev_confirm_end(self, event: dict) -> None:
        self.chat.confirm_end(int(event["id"]), str(event.get("value", "")))

    def _ev_citations(self, event: dict) -> None:
        self.chat.citations(list(event.get("urls", [])), [str(name) for name in event.get("files", [])])

    def _ev_image(self, event: dict) -> None:
        self.chat.image(str(event.get("path", "")))

    def _ev_shell_start(self, event: dict) -> None:
        self.chat.shell_start(str(event.get("command", "")))

    def _ev_shell_end(self, event: dict) -> None:
        self.chat.shell_end(dict(event.get("outcome") or {}), bool(event.get("interrupted")))

    def _ev_busy(self, event: dict) -> None:
        request = event.get("id")
        self._origin = self._origins.pop(request, "chat") if request is not None else "chat"
        if event.get("text") is not None:
            self.chat.user(str(event["text"]))  # a --prompt from the command line
            self._argv = _without_prompt(self._argv)  # sent now, so a restart does not send it again
        self.props.busy = True

    def _ev_idle(self, event: dict) -> None:
        self.state = event.get("state") or {}
        self._origin = None
        self.chat.split()
        self.chat.retract_gates()
        self.props.busy = False
        if not self.props.ready:
            self.props.ready = True
            if not self._closing:  # a close during startup keeps the Closing page and its Abandon button
                self.set_focus(None)  # a page switch focuses the page's first label, which then selects itself whole
                self._stack.set_visible_child_name("chat")
                self.composer.focus()
        self.settings.sync(self.state)
        self.composer.set_attachments([str(path) for path in self.state.get("attachments", [])])
        self._update_title()
        if self._memory is not None:
            self._memory.refresh()
        if self._jobs is not None:
            self._jobs.refresh(self.state.get("jobs", []))
        done = self._done.pop(event.get("id"), None)
        if done is not None:
            done()

    def _ev_result(self, event: dict) -> None:
        callback = self._queries.pop(event.get("id"), None)
        if callback is not None:
            callback(bool(event.get("ok")), event.get("data"))

    def _on_stderr(self, _backend: Backend, text: str) -> None:
        self._stderr.append(text)
        if self._diagnostics is not None:
            self._diagnostics.feed(text)
        if self.props.ready and not self._closing:
            self.chat.stderr_notice()

    def _exited(self, backend: Backend, code: int) -> None:
        if backend is not self.backend:
            return
        was_ready = self.props.ready
        self._origin = None
        self._origins.clear()
        self._done.clear()
        queries, self._queries = self._queries, {}
        for callback in queries.values():
            callback(False, "minx exited")
        self.chat.split()
        self.chat.retract_gates()
        self.chat.end_shell()
        self.props.busy = False
        self.props.ready = False
        if self._closing or (was_ready and code == 0):
            self.destroy()  # a close, or /exit typed in the chat
            return
        if was_ready:
            self._banner.set_title(f"minx exited unexpectedly (exit code {code}) and its thread is gone")
            self._banner.set_revealed(True)
            return
        stderr = "".join(self._stderr[self._session_stderr:]).strip()
        self._fail("\n".join(part for part in [*self._startup, stderr, f"exit code {code}"] if part))

    def _close_requested(self, _window: Gtk.Window) -> bool:
        if self._closing:
            return True
        if self.backend is None or not self.backend.running:
            return False
        if self.props.busy:
            dialogs.confirm(
                "Stop and Quit?", "minx is still working. Quitting stops it first.", "Quit", self._shut_down
            ).present(self)
            return True
        self._shut_down()
        return True

    def _shut_down(self) -> None:
        """EOF to minx, and the window stays until it has flushed memory and exited; with no running minx it closes at once."""
        if self.backend is None or not self.backend.running:
            self.destroy()  # a dead minx sends no exit to wait for
            return
        self._closing = True
        self._sync_sensitivity()
        self._closing_page.set_description("Waiting for minx to finish")
        self._stack.set_visible_child_name("closing")
        self.backend.close()

    def _abandon(self) -> None:
        """The first press interrupts minx's memory writes; a minx that ignores it is killed by the second."""
        if self.backend is None:
            return
        if self._abandoned:
            self.backend.kill()
            return
        self.backend.interrupt()
        self._abandoned = True
        self._abandon_label.set_label("Force Quit")
