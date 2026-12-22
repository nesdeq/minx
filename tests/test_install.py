"""install.sh with every outside tool a stub: which venv survives a run cut short, how the launcher names the app, which failures end the install."""

from __future__ import annotations

import shutil
import signal
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).parent.parent
CACHE_TOOLS = ("gtk4-update-icon-cache", "desktop-file-validate", "update-desktop-database")

# END names where a run is cut short; uv marks each venv it makes with the RUN that made it
STUBS = {
    "uname": 'echo "$SYSTEM"',
    "python3": "echo /usr/bin/python3.14",
    "swift": "exit 1",  # past the launcher, before anything outside the checkout and HOME is touched
    "uv": """
for last; do :; done
case "$1 $END" in
    venv*) mkdir -p "$last/bin"; echo "$RUN" > "$last/pyvenv.cfg"; ln -s /usr/bin/true "$last/bin/python" ;;
    "pip killed in pip") kill -KILL "$PPID" ;;
    "pip failed in pip") exit 1 ;;
esac
""",
    "rm": """
[ "$END" = "killed in commit" ] && [ -d "$2" ] && kill -KILL "$PPID" && exit
exec /bin/rm "$@"
""",
    **dict.fromkeys(CACHE_TOOLS, '[ "$END" != "${0##*/}" ]'),
}


@pytest.fixture(scope="module")
def stubs(tmp_path_factory):
    folder = tmp_path_factory.mktemp("stubs")
    for name, body in STUBS.items():
        stub = folder / name
        stub.write_text(f"#!/bin/sh\n{body}\n")
        stub.chmod(0o755)
    return folder


class Checkout:
    """A copy of the installer and the icons it copies, beside a home folder."""

    def __init__(self, folder: Path, stubs: Path) -> None:
        self.folder, self.home, self.stubs = folder / "minx", folder / "home", stubs
        shutil.copytree(REPO / "src/minx/gtk/icons", self.folder / "src/minx/gtk/icons")
        shutil.copy(REPO / "install.sh", self.folder)

    def install(self, system: str = "Linux", run: str = "", end: str = "", **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["/bin/sh", self.folder / "install.sh"], cwd=self.folder.parent, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, check=False,
            env={"PATH": f"{self.stubs}:/usr/bin:/bin", "HOME": str(self.home), "SYSTEM_PYTHON": str(self.stubs / "python3"),
                 "SYSTEM": system, "RUN": run, "END": end, **env},
        )


@pytest.fixture
def checkout(tmp_path, stubs):
    return Checkout(tmp_path, stubs)


@pytest.mark.parametrize(("end", "survivor"), [("killed in pip", "first"), ("killed in commit", "second")])
def test_a_run_killed_outright_leaves_the_last_whole_venv_to_the_next(checkout, end, survivor):
    # until the commit the old venv is the one known to work, and from the commit on the new one is
    assert checkout.install(run="first").returncode == 0
    assert checkout.install(run="second", end=end).returncode == -signal.SIGKILL
    failed = checkout.install(run="third", end="failed in pip")
    assert failed.returncode == 1
    assert "the previous venv is back" in failed.stderr
    assert (checkout.folder / ".venv/pyvenv.cfg").read_text() == f"{survivor}\n"
    assert not (checkout.folder / ".venv.previous").exists()


@pytest.mark.parametrize(
    ("app_dir", "named"),
    [("/Applications/", None), ("{home}/Applications/", None), ("{here}/apps", "{here}/apps"), ("apps/", "{here}/apps")],
)
def test_the_launcher_names_only_an_app_minx_does_not_look_for_and_by_its_whole_path(checkout, app_dir, named):
    places = {"home": checkout.home, "here": checkout.folder.parent}
    checkout.install(system="Darwin", MINX_APP_DIR=app_dir.format(**places))
    launcher = (checkout.home / ".local/bin/minx").read_text().splitlines()
    exported = [f'export MINX_APP="{named.format(**places)}/Minx.app/Contents/MacOS/Minx"'] if named else []
    assert [line for line in launcher if line.startswith("export")] == exported


@pytest.mark.parametrize("tool", CACHE_TOOLS)
def test_a_desktop_tool_that_fails_does_not_end_the_install(checkout, tool):
    icons = checkout.home / ".local/share/icons/hicolor"
    icons.mkdir(parents=True)
    (icons / "icon-theme.cache").touch()
    done = checkout.install(end=tool)
    assert done.returncode == 0, done.stderr
    assert "installed:" in done.stdout
    assert (checkout.home / ".local/share/applications/local.minx.desktop").is_file()
