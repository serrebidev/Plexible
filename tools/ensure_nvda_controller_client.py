"""Download the NVDA controller client DLL that Plexible uses to speak.

Adapted from BlindRSS (tools/ensure_nvda_controller_client.py, MIT, serrebidev).

The DLL comes from NV Access's official stable release index and is saved
with its license next to it. It is not tracked in git (see .gitignore);
build_exe.bat runs this before PyInstaller so plexible.spec can bundle it.

Usage: python tools/ensure_nvda_controller_client.py --dest bin
"""
from __future__ import annotations

import argparse
import hashlib
import io
import platform
import re
import sys
import urllib.request
import zipfile
from pathlib import Path

STABLE_INDEX = "https://download.nvaccess.org/releases/stable/"


def _version_key(filename: str) -> tuple:
    match = re.search(r"nvda_([0-9][^_/]*)_controllerClient\.zip", filename)
    if not match:
        return (0,)
    parts = [int(part) for part in re.findall(r"\d+", match.group(1))]
    return tuple(parts or [0])


def _latest_controller_zip_url() -> str:
    with urllib.request.urlopen(STABLE_INDEX, timeout=60) as response:
        html = response.read().decode("utf-8", "replace")
    names = sorted(
        set(re.findall(r"nvda_[^\"'<>/]+_controllerClient\.zip", html)),
        key=_version_key,
        reverse=True,
    )
    if not names:
        raise RuntimeError("Could not find an NVDA controller client ZIP in the stable release index.")
    return STABLE_INDEX + names[0]


def _arch_folder() -> str:
    machine = platform.machine().lower()
    if "arm64" in machine or "aarch64" in machine:
        return "arm64"
    return "x64" if sys.maxsize > 2**32 else "x86"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _looks_like_dll(path: Path) -> bool:
    """Cheap PE check, so a truncated leftover is never trusted as the DLL."""
    try:
        with path.open("rb") as fh:
            header = fh.read(4096)
    except OSError:
        return False
    if len(header) < 0x40 or not header.startswith(b"MZ"):
        return False
    pe_offset = int.from_bytes(header[0x3C:0x40], "little")
    return header[pe_offset:pe_offset + 4] == b"PE\0\0"


def _existing_dll_is_valid(dest_dll: Path, checksum_file: Path) -> bool:
    """Reuse a downloaded DLL only when its recorded hash still matches."""
    try:
        expected = checksum_file.read_text(encoding="ascii").strip()
        actual = _sha256(dest_dll.read_bytes())
    except OSError:
        return False
    return bool(expected) and actual == expected and _looks_like_dll(dest_dll)


def ensure_nvda_controller_client(dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_dll = dest_dir / "nvdaControllerClient.dll"
    checksum_file = dest_dir / (dest_dll.name + ".sha256")
    if dest_dll.is_file() and _existing_dll_is_valid(dest_dll, checksum_file):
        return dest_dll

    url = _latest_controller_zip_url()
    with urllib.request.urlopen(url, timeout=120) as response:
        archive = zipfile.ZipFile(io.BytesIO(response.read()))

    dll_name = f"{_arch_folder()}/nvdaControllerClient.dll"
    try:
        dll_bytes = archive.read(dll_name)
    except KeyError as exc:
        raise RuntimeError(f"NVDA controller client ZIP did not contain {dll_name}.") from exc
    digest = _sha256(dll_bytes)
    # Write beside the destination and rename it over, so an interrupted run
    # leaves the old DLL or a stray .tmp, never a truncated DLL in place.
    tmp_dll = dest_dir / (dest_dll.name + ".tmp")
    tmp_dll.write_bytes(dll_bytes)
    if tmp_dll.stat().st_size != len(dll_bytes) or _sha256(tmp_dll.read_bytes()) != digest:
        tmp_dll.unlink(missing_ok=True)
        raise RuntimeError("Downloaded NVDA controller client failed verification.")
    tmp_dll.replace(dest_dll)
    checksum_file.write_text(digest + "\n", encoding="ascii")

    for source_name, output_name in (
        ("license.txt", "nvdaControllerClient-license.txt"),
        ("readme.md", "nvdaControllerClient-readme.md"),
    ):
        try:
            (dest_dir / output_name).write_bytes(archive.read(source_name))
        except KeyError:
            pass
    print(f"NVDA_CONTROLLER_CLIENT={dest_dll}")
    return dest_dll


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dest", type=Path, required=True)
    args = parser.parse_args()
    ensure_nvda_controller_client(args.dest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
