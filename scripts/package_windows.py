"""Create a Windows release from reviewed, tracked source plus one release client."""

import hashlib
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT = "clients/target/release/freefall-windows.exe"


def main():
    output = Path(sys.argv[1]).resolve()
    output.mkdir(parents=True, exist_ok=True)
    client = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else ROOT / CLIENT
    binary = client.read_bytes()
    for word in [str(ROOT), str(Path.home()), "C:\\Users\\"]:
        if any(word.encode(enc).lower() in binary.lower() for enc in ("utf-8", "utf-16-le")):
            raise ValueError("Rebuild with path remapping before publishing")
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().strip("\0").split("\0")
    dest = output / "Freefall-Windows-x64.zip"
    with zipfile.ZipFile(dest, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for name in sorted(names):
            if name.startswith(".github/") or name == ".env.example":
                continue
            f = ROOT / name
            if (
                not f.is_file()
                or f.is_symlink()
                or not f.resolve().is_relative_to(ROOT)
                or any(p in {".git", ".scratch", ".env", ".venv", "__pycache__"} for p in f.parts)
                or f.suffix.lower()
                in {".key", ".pyc", ".log", ".exe", ".dll", ".zip", ".pdb", ".sqlite", ".db", ".dpapi"}
                or f.name.startswith("cc-switch.db")
            ):
                raise ValueError(name)
            z.write(f, "Freefall-Windows/" + name)
        z.writestr("Freefall-Windows/" + CLIENT, binary)
    with zipfile.ZipFile(dest) as z:
        if z.testzip() is not None:
            raise ValueError("ZIP verification failed")
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    (output / "SHA256SUMS.txt").write_text(f"{digest}  {dest.name}\n", encoding="ascii")
    print(dest.name, dest.stat().st_size, digest)


if __name__ == "__main__":
    main()
