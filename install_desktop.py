"""Install this checkout's KAT Walk desktop application for the current user."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent


def desktop_entry(python: Path) -> str:
    # Desktop Entry values and quoted Exec arguments have separate escaping rules.
    def value(path: Path | str) -> str:
        return str(path).replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r")

    executable = str(python).replace("%", "%%")
    for special in ('\\', '"', '$', '`'):
        executable = executable.replace(special, "\\" + special)
    return f"""[Desktop Entry]
Type=Application
Name=KAT Walk
Comment=Manage the treadmill, tune movement and review sessions
Exec="{value(executable)}" -m katwalk.desktop
Path={value(ROOT)}
Icon={value(ROOT / 'katwalk' / 'desktop.png')}
Terminal=false
Categories=Utility;
"""


def prepare_environment(directory: Path) -> None:
    uv = shutil.which("uv")
    python = directory / "bin/python"
    marker = directory / ".katwalk-desktop"
    if directory.is_symlink() or (directory.exists() and not marker.is_file()):
        raise RuntimeError(f"Existing unmanaged Python environment at {directory}")
    if not directory.exists():
        directory.mkdir(parents=True, mode=0o700)
        marker.touch()
    if not python.is_file() or (not uv and not (directory / "bin/pip").is_file()):
        if uv:
            create = [uv, "venv", "--allow-existing", "--python", sys.executable]
        else:
            create = [sys.executable, "-m", "venv"]
        subprocess.run([*create, directory], check=True)
    if uv:
        pip = [uv, "pip", "install", "--python", python]
    else:
        pip = [python, "-m", "pip", "install"]
    subprocess.run([*pip, "-r", ROOT / "requirements.txt", "PySide6-Essentials"], check=True)
    subprocess.run(
        [python, "-I", "-c", "from PySide6 import QtWidgets, QtNetwork; import PIL, usb"],
        check=True,
    )


def install(uninstall: bool = False) -> Path:
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    if not data.is_absolute():
        raise RuntimeError("XDG_DATA_HOME must be an absolute path.")
    directory = data / "katwalk/desktop-env"
    entry = data / "applications/katwalk-linux.desktop"
    expected = desktop_entry(directory / "bin/python")
    if entry.is_symlink() or (entry.exists() and entry.read_text() != expected):
        raise RuntimeError(f"A different desktop entry exists at {entry}. Review it first.")
    if uninstall:
        entry.unlink(missing_ok=True)
    else:
        prepare_environment(directory)
        entry.parent.mkdir(parents=True, exist_ok=True)
        if not entry.exists():
            with entry.open("x") as output:
                output.write(expected)
    return entry


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uninstall", action="store_true", help="Remove this menu entry only")
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("Run as your desktop user. The app requests device access separately.")
    try:
        entry = install(args.uninstall)
    except subprocess.CalledProcessError:
        print(
            "Check the errors above. Install uv or Python venv and pip, then retry.",
            file=sys.stderr,
        )
        return 1
    except (RuntimeError, OSError, UnicodeError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"Removed {entry}" if args.uninstall else "Open KAT Walk from your application menu.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
