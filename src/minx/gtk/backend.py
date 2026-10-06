"""The GUI half of the bridge: spawns minx, streams its events, carries requests back."""

from __future__ import annotations

import codecs
import io
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import ClassVar

import gi

gi.require_version("GioUnix", "2.0")

from gi.repository import Gio, GioUnix, GLib, GObject  # noqa: E402

import minx  # noqa: E402
from minx.gtk.termtext import TermFilter  # noqa: E402

# run under -I, so no PYTHON* variable, user site-packages or working directory reaches the bridge; this package's root goes first
BOOT = "import sys; sys.path.insert(0, sys.argv.pop(1)); from minx.bridge import main; main()"
SOURCE_ROOT = str(Path(minx.__file__).resolve().parent.parent)


class Backend(GObject.Object):
    """One minx process: events and stderr in, requests out, SIGINT for Stop, SIGKILL for Force Quit."""

    __gsignals__: ClassVar[dict[str, tuple]] = {
        "event": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "stderr": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "exited": (GObject.SignalFlags.RUN_FIRST, None, (int,)),
    }

    def __init__(self, python: str, argv: list[str]) -> None:
        super().__init__()
        self.python = python
        self._argv = argv
        self._proc: subprocess.Popen | None = None
        self._requests: int | None = None
        self._pending: set[str] = set()
        self._code = 0
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._terminal = TermFilter()

    @property
    def running(self) -> bool:
        return "process" in self._pending

    def start(self) -> None:
        """Spawns the bridge; raises OSError when the interpreter cannot run."""
        request_r, request_w = os.pipe()
        event_r, event_w = os.pipe()
        error_r, error_w = os.pipe()
        try:
            self._proc = subprocess.Popen(
                [self.python, "-I", "-c", BOOT, SOURCE_ROOT, str(request_r), str(event_w), *self._argv],
                stdin=subprocess.DEVNULL,  # a command minx runs must never read the protocol
                stdout=error_w,
                stderr=error_w,
                pass_fds=(request_r, event_w),
                start_new_session=True,  # its own group: Stop reaches minx and the children that stay in it; a foreground shell command has its own session, and minx ends it on the interrupt
            )
        except BaseException:
            for fd in (request_w, event_r, error_r):
                os.close(fd)
            raise
        finally:
            for fd in (request_r, event_w, error_w):
                os.close(fd)
        self._requests = request_w
        self._pending = {"events", "stderr", "process"}
        events = Gio.DataInputStream.new(GioUnix.InputStream.new(event_r, True))
        events.read_line_async(GLib.PRIORITY_DEFAULT, None, self._on_line)
        errors = GioUnix.InputStream.new(error_r, True)
        errors.read_bytes_async(io.DEFAULT_BUFFER_SIZE, GLib.PRIORITY_DEFAULT, None, self._on_stderr)
        GLib.child_watch_add(GLib.PRIORITY_DEFAULT, self._proc.pid, self._on_exit)

    def send(self, op: str, **fields) -> None:
        if self._requests is None:
            return
        data = memoryview((json.dumps({"op": op, **fields}) + "\n").encode())
        try:
            while data:
                data = data[os.write(self._requests, data):]
        except OSError:
            self.close()  # the bridge is gone; its exit reports why

    def interrupt(self) -> None:
        """Ctrl+C for the minx process group."""
        self._signal(signal.SIGINT)

    def kill(self) -> None:
        """SIGKILL for the minx process group, for a minx that no longer answers Ctrl+C."""
        self._signal(signal.SIGKILL)

    def _signal(self, sig: signal.Signals) -> None:
        if self._proc is not None and self.running:
            try:
                os.killpg(self._proc.pid, sig)
            except ProcessLookupError:
                pass

    def close(self) -> None:
        """EOF to the bridge: minx leaves its REPL, flushes memory, and exits."""
        if self._requests is not None:
            os.close(self._requests)
            self._requests = None

    def _on_line(self, stream: Gio.DataInputStream, result: Gio.AsyncResult) -> None:
        try:
            line, _length = stream.read_line_finish_utf8(result)
        except GLib.Error as exc:
            self._report(f"[minx.gtk] event stream failed: {exc.message}\n")
            line = None
        if line is None:
            stream.close()
            self._finish("events")
            return
        try:
            event = json.loads(line)
        except ValueError:
            self._report(f"[minx.gtk] unreadable event: {line}\n")
        else:
            if isinstance(event, dict):
                self.emit("event", event)
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self._on_line)

    def _on_stderr(self, stream: Gio.InputStream, result: Gio.AsyncResult) -> None:
        try:
            data = stream.read_bytes_finish(result).get_data() or b""
        except GLib.Error as exc:
            self._report(f"[minx.gtk] stderr stream failed: {exc.message}\n")
            data = b""
        if not data:
            self._report(self._decoder.decode(b"", final=True))
            self._echo(self._terminal.finish())
            stream.close()
            self._finish("stderr")
            return
        self._report(self._decoder.decode(data))
        stream.read_bytes_async(io.DEFAULT_BUFFER_SIZE, GLib.PRIORITY_DEFAULT, None, self._on_stderr)

    def _report(self, text: str) -> None:
        if not text:
            return
        self._echo(self._terminal.feed(text))
        self.emit("stderr", text)

    @staticmethod
    def _echo(ops: list[tuple[str, str]]) -> None:
        """Mirrors minx's stderr to a launching terminal, escapes and controls dropped, since model text can ride it."""
        if sys.stderr is None or not ops:
            return
        try:
            sys.stderr.write("".join("\r" if op == "cr" else text for op, text in ops))
            sys.stderr.flush()
        except (OSError, ValueError):
            pass  # a terminal that went away must not stop the window reading minx

    def _on_exit(self, pid: int, status: int) -> None:
        self._code = os.waitstatus_to_exitcode(status)
        if self._proc is not None:
            self._proc.returncode = self._code  # GLib reaped it; Popen must not wait again
        GLib.spawn_close_pid(pid)
        self._finish("process")

    def _finish(self, part: str) -> None:
        self._pending.discard(part)
        if not self._pending:
            self.close()
            self.emit("exited", self._code)
