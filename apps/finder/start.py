"""Start Finder AI (find the files a task is about).

    python3 start.py              # port 8810
    python3 start.py --port 9000  # another port

The first run makes a private Python environment in .venv and installs
what requirements.txt lists. Later runs reuse it (and update it when
requirements.txt changes). Works the same on Linux and macOS.
"""

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
REQUIREMENTS = ROOT / "requirements.txt"
STAMP = VENV / "requirements.sha256"


def venv_python() -> Path:
    if os.name == "nt":
        return VENV / "Scripts" / "python.exe"
    return VENV / "bin" / "python"


def ensure_venv() -> None:
    wanted = hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()
    if STAMP.exists() and STAMP.read_text().strip() == wanted:
        return
    # uv reuses packages already downloaded for the other tools (onnxruntime, numpy), so prefer it when it's here.
    uv = shutil.which("uv")
    if not venv_python().exists():
        print("First run: making .venv ...")
        if uv:
            subprocess.check_call([uv, "venv", "-q", "--python", sys.executable, str(VENV)])
        else:
            venv.create(VENV, with_pip=True)
    print("Installing requirements ...")
    if uv:
        subprocess.check_call([uv, "pip", "install", "-q", "--python", str(venv_python()), "-r", str(REQUIREMENTS)])
    else:
        subprocess.check_call([str(venv_python()), "-m", "pip", "install", "-q", "-r", str(REQUIREMENTS)])
    STAMP.write_text(wanted)


def main() -> None:
    if sys.version_info < (3, 11):
        sys.exit("Finder AI needs Python 3.11 or newer (this is %d.%d)." % sys.version_info[:2])

    parser = argparse.ArgumentParser(description="Start Finder AI.")
    parser.add_argument("--port", type=int, default=int(os.environ.get("FINDER_PORT", 8810)))
    parser.add_argument(
        "--host",
        default=os.environ.get("FINDER_HOST", "127.0.0.1"),
        help="127.0.0.1 = this computer only (default; the hub passes it through)",
    )
    args = parser.parse_args()

    ensure_venv()
    cmd = [str(venv_python()), "-m", "server", "--host", args.host, "--port", str(args.port)]
    sys.exit(subprocess.call(cmd, cwd=ROOT))


if __name__ == "__main__":
    main()
