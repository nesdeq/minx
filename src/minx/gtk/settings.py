"""The settings sidebar: every control runs one of minx's own commands, then shows the state minx reports."""

from __future__ import annotations

import shlex
from collections.abc import Callable
from typing import Protocol

from gi.repository import Adw, Gtk

from minx.gtk.widgets import icon_button, plain_row

_TOOL_NOTES = {
    "functions": "get_local_time, calc, read_file and list_dir, gated outside the output folder",
    "python": "run_python, every run gated",
    "news": "fetch_news behind the !news, !games and !finance bangs",
    "web_search": "hosted search; sources listed under the reply",
    "image_generation": "images land in the output folder",
    "shell": "local shell with check_job, every call gated; excludes code_interpreter",
    "apply_patch": "file edits, every patch gated",
    "code_interpreter": "hosted container billed per minute; excludes shell",
    "file_search": "searches the vector stores below",
    "mcp": "the remote MCP servers below",
    "programmatic_tool_calling": "a hosted runtime drives the tools; gpt-5.6 and later",
}


def _on_off(value: bool) -> str:
    return "on" if value else "off"


def _number(value: object) -> str:
    """A reported number at full precision, a whole one without its .0, as the macOS window shows it."""
    return "" if value is None else str(value).removesuffix(".0")


class _Synced(Protocol):
    """A control that shows a value minx reports."""

    def sync(self, value: object, /) -> None: ...


class ChoiceRow(Adw.ComboRow):
    """A combo over (value, label) pairs; picking one runs the command built from its value."""

    def __init__(self, panel: SettingsPanel, title: str, options: list[tuple[object, str]],
                 command: Callable[[object], str], subtitle: str = "") -> None:
        super().__init__()
        plain_row(self, title, subtitle)
        self._panel = panel
        self._command = command
        self._values = [value for value, _ in options]
        self._labels = Gtk.StringList.new([label for _, label in options])
        self.set_model(self._labels)
        self.connect("notify::selected", self._picked)

    def _picked(self, *_args) -> None:
        index = self.get_selected()
        if self._panel.syncing or index == Gtk.INVALID_LIST_POSITION:
            return
        self._panel.run(self._command(self._values[index]))

    def sync(self, value: object) -> None:
        if value not in self._values:
            self._values.append(value)  # a value minx accepted outside this list, such as an unlisted model
            self._labels.append(str(value))
        self.set_selected(self._values.index(value))


class ValueRow(Adw.EntryRow):
    """A typed value applied with its button; its command decides what an empty value does."""

    def __init__(self, panel: SettingsPanel, title: str, command: Callable[[str], str | None]) -> None:
        super().__init__(show_apply_button=True)
        plain_row(self, title)
        self._panel = panel
        self.connect("apply", self._applied, command)

    def _applied(self, _row: Adw.EntryRow, command: Callable[[str], str | None]) -> None:
        line = command(self.get_text().strip())
        if line:
            self._panel.run(line)

    def sync(self, value: object) -> None:
        text = _number(value)
        if text == self.get_text() or self.get_delegate().has_focus():
            return
        self.set_show_apply_button(False)  # a value minx reports is not an edit to apply
        self.set_text(text)
        self.set_show_apply_button(True)


class ToggleRow:
    """A switch row (a final type, so held rather than subclassed) running a command on change."""

    def __init__(self, panel: SettingsPanel, title: str, command: Callable[[bool], str],
                 subtitle: str = "") -> None:
        self.widget = plain_row(Adw.SwitchRow(), title, subtitle)
        self._panel = panel
        self.widget.connect("notify::active", self._toggled, command)

    def _toggled(self, row: Adw.SwitchRow, _param: object, command: Callable[[bool], str]) -> None:
        if not self._panel.syncing:
            self._panel.run(command(row.get_active()))

    def sync(self, value: object) -> None:
        self.widget.set_active(bool(value))

    def set_subtitle(self, text: str) -> None:
        self.widget.set_subtitle(text)


class InfoRow(Adw.ActionRow):
    """A value minx reports, selectable under its title."""

    def __init__(self, title: str) -> None:
        super().__init__(subtitle_selectable=True)
        plain_row(self, title)

    def sync(self, value: object) -> None:
        self.set_subtitle("" if value is None else str(value))


class ListGroup(Adw.PreferencesGroup):
    """A group whose rows mirror a list minx reports, rebuilt only when that list changes."""

    def __init__(self, title: str, description: str, make_row: Callable[[object], Gtk.Widget]) -> None:
        super().__init__(title=title, description=description)
        self._make_row = make_row
        self._items: list = []
        self._rows: list[Gtk.Widget] = []
        self._empty = Adw.ActionRow(title="None")
        self._empty.add_css_class("dim-label")
        self.add(self._empty)

    def sync(self, items: list) -> None:
        if items == self._items:
            return
        for row in self._rows:
            self.remove(row)
        self._items = list(items)
        self._rows = [self._make_row(item) for item in items]
        for row in self._rows:
            self.add(row)
        self._empty.set_visible(not items)


class SettingsPanel(Adw.PreferencesPage):
    """Built from minx's vocabularies at hello, kept in step with each state snapshot."""

    def __init__(self, run: Callable[[str], None], choose_file: Callable[[Callable[[str], None]], None],
                 confirm: Callable[[str, str, str, Callable[[], None]], None],
                 open_folder: Callable[[str], None]) -> None:
        super().__init__()
        self._run = run
        self._choose_file = choose_file
        self._confirm = confirm
        self._open_folder = open_folder
        self.syncing = False
        self._groups: list[Adw.PreferencesGroup] = []
        self._updates: list[Callable[[dict], None]] = []
        self._tool_rows: dict[str, ToggleRow] = {}
        self._state: dict = {}

    def run(self, line: str) -> None:
        self._run(line)

    def _track(self, row: _Synced, read: Callable[[dict], object]) -> Gtk.Widget:
        """Registers a control for state syncs; returns the widget to add."""
        self._updates.append(lambda state: row.sync(read(state)))
        return getattr(row, "widget", row)

    def configure(self, hello: dict) -> None:
        """Builds the controls from a hello, taking down the ones an earlier session's hello built."""
        for group in self._groups:
            self.remove(group)
        self._groups.clear()
        self._updates.clear()
        self._tool_rows.clear()
        self.syncing = True  # building a combo selects its first item; that is no command
        try:
            self._build(hello)
        finally:
            self.syncing = False

    def _build(self, hello: dict) -> None:
        vocab = hello.get("vocab", {})

        def plain(values):
            return [(value, value) for value in values]

        def cleared(values, label="Model default"):
            return [(None, label), *plain(values)]

        model = self._group("Model", f"Prices and context windows verified {hello.get('model_data_verified', '')}")
        default_model = hello.get("default_model")
        models = [(name, f"{name} (default)" if name == default_model else name) for name in hello.get("models", [])]
        model.add(self._track(ChoiceRow(self, "Model", models, lambda v: f"/model {v}"),
                              lambda s: s.get("model")))
        model.add(ValueRow(self, "Other Model ID", lambda text: f"/model {text}" if text else None))

        reasoning = self._group("Reasoning")
        reasoning.add(self._track(ChoiceRow(self, "Effort", cleared(vocab.get("effort", [])),
                                            lambda v: f"/effort {v or 'off'}"), lambda s: s.get("effort")))
        reasoning.add(self._track(ChoiceRow(self, "Verbosity", cleared(vocab.get("verbosity", [])),
                                            lambda v: f"/verbosity {v or 'off'}"), lambda s: s.get("verbosity")))
        reasoning.add(self._track(ToggleRow(self, "Show Summaries", lambda v: f"/reasoning {_on_off(v)}",
                                            "requests reasoning summaries and shows them"),
                                  lambda s: s.get("show_reasoning")))
        reasoning.add(self._track(ChoiceRow(self, "Summary Style", plain(vocab.get("summary", [])),
                                            lambda v: f"/summary {v}"), lambda s: s.get("summary")))
        reasoning.add(self._track(ChoiceRow(self, "Reasoning Context", cleared(vocab.get("reasoning_context", []), "Unset"),
                                            lambda v: f"/set reasoning_context {v or 'off'}",
                                            "which reasoning items replay on later turns"),
                                  lambda s: s.get("reasoning_context")))

        sampling = self._group("Sampling", "Temperature and Top P are sent only at effort none; an empty value clears a field")
        for key, title in (("temperature", "Temperature"), ("top_p", "Top P"),
                           ("max_output_tokens", "Max Output Tokens")):
            sampling.add(self._track(ValueRow(self, title, lambda text, key=key: f"/set {key} {text or 'off'}"),
                                     lambda s, key=key: s.get(key)))

        request = self._group("Request")
        request.add(self._track(ChoiceRow(self, "Service Tier", cleared(vocab.get("service_tier", []), "Unset"),
                                          lambda v: f"/set service_tier {v or 'off'}"),
                                lambda s: s.get("service_tier")))
        request.add(self._track(ChoiceRow(self, "Cache Retention", plain(vocab.get("cache_retention", [])),
                                          lambda v: f"/set cache_retention {v}"),
                                lambda s: s.get("cache_retention")))
        request.add(self._track(ChoiceRow(self, "Tool Choice", plain(vocab.get("tool_choice", [])),
                                          lambda v: f"/set tool_choice {v}"), lambda s: s.get("tool_choice")))
        request.add(self._track(ChoiceRow(self, "Parallel Tool Calls",
                                          [(None, "API default"), (True, "On"), (False, "Off")],
                                          lambda v: f"/set parallel {'off' if v is None else str(v).lower()}"),
                                lambda s: s.get("parallel_tool_calls")))
        request.add(self._track(ChoiceRow(self, "Web Search Context", cleared(vocab.get("web_context", []), "Unset"),
                                          lambda v: f"/set web_context {v or 'off'}"),
                                lambda s: s.get("web_context_size")))
        request.add(self._track(ValueRow(self, "Stall Notice Seconds (0 disables)",
                                         lambda text: f"/set stall_notice {text or 'off'}"),
                                lambda s: s.get("stall_notice_seconds")))
        request.add(self._track(ValueRow(self, "Auto-Compact Fraction (0 disables)",
                                         lambda text: f"/set auto_compact {text or 'off'}"),
                                lambda s: s.get("auto_compact_threshold")))
        domains = InfoRow("Web Search Domains")
        request.add(self._track(domains, _domains))

        tools = self._group("Tools", "Toggling a group changes the prompt prefix; the cache restarts next call")
        for key in vocab.get("tool_keys", []):
            row = ToggleRow(self, key, lambda v, key=key: f"/tool {key} {_on_off(v)}", _TOOL_NOTES.get(key, ""))
            self._tool_rows[key] = row
            tools.add(row.widget)

        self._user_tools = ListGroup("User Tools", "Tools the model wrote with create_tool", self._user_tool_row)
        self._place(self._user_tools)

        approvals = self._group("Approvals")
        answer = ToggleRow(self, "Answer Every Gate", lambda v: f"/auto {_on_off(v)}")
        approvals.add(self._track(answer, lambda s: s.get("auto")))
        self._updates.append(lambda s: answer.set_subtitle(_approvals(s)))

        image = self._group("Image Generation")
        image.add(self._track(ValueRow(self, "Image Model (empty: server default)",
                                       lambda text: f"/image model {text or 'default'}"),
                              lambda s: s.get("image", {}).get("model")))
        for key, field, title in (("size", "size", "Size"), ("quality", "quality", "Quality"),
                                  ("format", "output_format", "Format"),
                                  ("background", "background", "Background")):
            image.add(self._track(ChoiceRow(self, title, plain(vocab.get(f"image_{key}", [])),
                                            lambda v, key=key: f"/image {key} {v}"),
                                  lambda s, field=field: s.get("image", {}).get(field)))
        image.add(self._track(ChoiceRow(self, "Input Fidelity", cleared(vocab.get("image_fidelity", []), "Unset"),
                                        lambda v: f"/image fidelity {v or 'default'}"),
                              lambda s: s.get("image", {}).get("input_fidelity")))

        self._mcp = ListGroup("MCP Servers", "Remote servers the mcp tool group reaches", self._mcp_row)
        self._place(self._mcp)
        self._mcp_form(vocab.get("mcp_approval", []))

        self._stores = ListGroup("Vector Stores", "Stores the file_search tool group searches", self._store_row)
        self._place(self._stores)
        stores_actions = self._group("")
        upload = Adw.ButtonRow(title="Upload a File", start_icon_name="document-send-symbolic")
        upload.connect("activated", lambda _row: self._choose_file(
            lambda path: self.run(f"/files add {path}")))
        stores_actions.add(upload)
        stores_actions.add(ValueRow(self, "Attach a Store by ID", lambda text: f"/files store {text}" if text else None))

        output = self._group("Output and Logging")
        folder = InfoRow("Output Folder")
        folder.add_suffix(icon_button("folder-open-symbolic", "Open the output folder",
                                      lambda: self._open_folder(self._state.get("out_dir", ""))))
        output.add(self._track(folder, lambda s: s.get("out_dir")))
        output.add(self._track(ToggleRow(self, "Per-Turn Stats", lambda v: f"/stats {_on_off(v)}",
                                         "token and cost line after every response"),
                               lambda s: s.get("stats")))
        wire_log = ToggleRow(self, "JSON Wire Log", lambda v: f"/json {_on_off(v)}")
        output.add(self._track(wire_log, lambda s: s.get("log_json")))
        self._updates.append(lambda s: wire_log.set_subtitle(
            s.get("log_path") or "requests and responses as JSONL in the output folder"))

        session = self._group("Session", "Fixed at launch by minx's switches")
        for title, read in (
            ("Memory", lambda s: f"{s.get('memory_dir')} (user {s.get('memory_user') or 'from the OS'})"),
            ("Prompt Cache Key", lambda s: s.get("cache_key")),
            ("Code Interpreter Memory", lambda s: s.get("ci_memory_limit") or "container default"),
            ("Model Tools", lambda s: "create_tool on" if s.get("usertools") else "create_tool off (--no-usertools)"),
            ("Thread", _thread),
            ("Usage", lambda s: s.get("usage", {}).get("summary")),
        ):
            session.add(self._track(InfoRow(title), read))

        defaults = self._group("Defaults")
        reset_row = plain_row(Adw.ActionRow(), "Reset All Settings",
                              "back to the built-in defaults; memory, user tools and this thread are kept")
        reset = Gtk.Button(label="Reset", valign=Gtk.Align.CENTER)
        reset.add_css_class("destructive-action")
        reset.connect("clicked", lambda _button: self._confirm(
            "Reset All Settings?",
            "Every setting in this panel goes back to its built-in default and the saved settings file is "
            "deleted. MCP servers and vector stores are detached. Memory, user tools and this conversation "
            "are kept.",
            "Reset", lambda: self.run("/set reset")))
        reset_row.add_suffix(reset)
        defaults.add(reset_row)

    def _group(self, title: str, description: str = "") -> Adw.PreferencesGroup:
        return self._place(Adw.PreferencesGroup(title=title, description=description))

    def _place(self, group: Adw.PreferencesGroup) -> Adw.PreferencesGroup:
        """Adds a group to the page, kept so the next hello can take it down."""
        self.add(group)
        self._groups.append(group)
        return group

    def _user_tool_row(self, name: object) -> Gtk.Widget:
        row = plain_row(Adw.ActionRow(), str(name))
        row.add_suffix(icon_button("user-trash-symbolic", "Delete this tool", lambda: self._confirm(
            "Delete User Tool?", f"{name} is removed from the tools folder for good.", "Delete",
            lambda: self.run(f"/tool rm {name}"))))
        return row

    def _mcp_row(self, server: object) -> Gtk.Widget:
        assert isinstance(server, dict)
        label = str(server.get("label", ""))
        auth = ", token set" if server.get("authorized") else ""
        row = plain_row(Adw.ActionRow(subtitle_selectable=True), label,
                        f"{server.get('url')} (approval {server.get('require_approval')}{auth})")
        row.add_suffix(icon_button("user-trash-symbolic", "Remove this server",
                                   lambda: self.run(f"/mcp rm {shlex.quote(label)}")))
        return row

    def _store_row(self, store_id: object) -> Gtk.Widget:
        return plain_row(Adw.ActionRow(title_selectable=True), str(store_id))

    def _mcp_form(self, approvals: list[str]) -> None:
        group = self._group("")
        form = Adw.ExpanderRow(title="Add an MCP Server")
        label = Adw.EntryRow(title="Label")
        url = Adw.EntryRow(title="URL")
        token = Adw.PasswordEntryRow(title="Bearer Token (optional)")
        approval = Adw.ComboRow(title="Approval", model=Gtk.StringList.new(approvals))
        add = Adw.ButtonRow(title="Add Server", start_icon_name="list-add-symbolic")

        def submit(_row: Adw.ButtonRow) -> None:
            name, address, secret = label.get_text().strip(), url.get_text().strip(), token.get_text().strip()
            if not name or not address:
                return
            line = f"/mcp add {shlex.quote(name)} {shlex.quote(address)}"
            if secret:
                line += f" auth {shlex.quote(secret)}"
            choice = approval.get_selected_item()
            if choice:  # none picked leaves minx's own default
                line += f" approve {choice.get_string()}"
            self.run(line)
            for entry in (label, url, token):
                entry.set_text("")

        add.connect("activated", submit)
        for row in (label, url, token, approval, add):
            form.add_row(row)
        group.add(form)

    def sync(self, state: dict) -> None:
        self._state = state
        self.syncing = True
        try:
            for update in self._updates:
                update(state)
            enabled = set(state.get("enabled_tools", []))
            for key, row in self._tool_rows.items():
                row.sync(key in enabled)
                note = _TOOL_NOTES.get(key, "")
                if key == "file_search" and not state.get("vector_store_ids"):
                    note += " (needs a vector store)"
                if key == "mcp" and not state.get("mcp_servers"):
                    note += " (needs a server)"
                row.set_subtitle(note)
            self._user_tools.sync(state.get("user_tools", []) if state.get("usertools") else [])
            self._mcp.sync(state.get("mcp_servers", []))
            self._stores.sync(state.get("vector_store_ids", []))
        finally:
            self.syncing = False


def _domains(state: dict) -> str:
    allowed, blocked = state.get("web_allowed_domains") or [], state.get("web_blocked_domains") or []
    parts = []
    if allowed:
        parts.append("only " + ", ".join(allowed))
    if blocked:
        parts.append("never " + ", ".join(blocked))
    return "; ".join(parts) or "any (set with --allow-domain and --block-domain)"


def _approvals(state: dict) -> str:
    if state.get("auto"):
        return "shell calls go to the background, every other gate is approved"
    if state.get("yes"):
        return "y/N gates approved unasked, tool creation still asks (--yes)"
    return "asks at every gate"


def _thread(state: dict) -> str:
    items = state.get("history_items", 0)
    tokens, window = state.get("context_tokens", 0), state.get("context_window")
    if window:
        return f"{items} items, {tokens:,} of {window:,} context tokens"
    return f"{items} items, {tokens:,} context tokens (no window data for this model)"
