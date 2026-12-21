from __future__ import annotations
import argparse, hashlib, os, platform, shutil, subprocess, sys, tarfile, urllib.error, urllib.request, zipfile
from pathlib import Path

REPO = "HumInvLitterae/tradingview-cli"

def parse_sha256sums(text: str) -> dict[str, str]:
    result = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and len(parts[0]) == 64:
            result[parts[1].lstrip("* ")] = parts[0].lower()
    return result

def verify_file_sha256(path: Path, expected_hex: str) -> bool:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().lower() == expected_hex.strip().lower()

def _asset_name(version: str) -> str:
    system, machine = platform.system().lower(), platform.machine().lower()
    if system == "linux" and machine in ("x86_64", "amd64"):
        return f"tv-{version}-x86_64-unknown-linux-gnu.tar.gz"
    if system == "windows" and machine in ("x86_64", "amd64"):
        return f"tv-{version}-x86_64-pc-windows-msvc.zip"
    if system == "darwin" and machine in ("arm64", "aarch64"):
        return f"tv-{version}-aarch64-apple-darwin.tar.gz"
    if system == "darwin" and machine in ("x86_64", "amd64"):
        return f"tv-{version}-x86_64-apple-darwin.tar.gz"
    raise RuntimeError(f"Unsupported platform: {system}/{machine}")

def install(dest: Path, version: str, force: bool = False) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    binary = dest / ("tv.exe" if os.name == "nt" else "tv")
    if binary.is_file() and not force:
        try:
            result = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=8)
            if version.lstrip("v") in (result.stdout + result.stderr):
                return binary
        except (OSError, subprocess.SubprocessError) as exc:
            pass
    name = _asset_name(version)
    base = f"https://github.com/{REPO}/releases/download/{version}"
    archive = dest / name
    urllib.request.urlretrieve(f"{base}/{name}", archive)
    sums = urllib.request.urlopen(f"{base}/SHA256SUMS", timeout=15).read().decode("utf-8")
    expected = parse_sha256sums(sums).get(name)
    if not expected or not verify_file_sha256(archive, expected):
        archive.unlink(missing_ok=True)
        raise ValueError("SHA256 mismatch")
    try:
        if name.endswith(".zip"):
            with zipfile.ZipFile(archive) as zf:
                member = next(n for n in zf.namelist() if Path(n).name == ("tv.exe" if os.name == "nt" else "tv"))
                with zf.open(member) as src, binary.open("wb") as out: shutil.copyfileobj(src, out)
        else:
            with tarfile.open(archive, "r:gz") as tf:
                member = next(m for m in tf.getmembers() if Path(m.name).name == "tv" and m.isfile())
                src = tf.extractfile(member)
                if src is None: raise RuntimeError("tv binary missing")
                with src, binary.open("wb") as out: shutil.copyfileobj(src, out)
        if os.name != "nt": binary.chmod(0o755)
        result = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=10)
        if result.returncode or version.lstrip("v") not in (result.stdout + result.stderr):
            binary.unlink(missing_ok=True)
            raise RuntimeError("Installed tv binary version verification failed")
    finally:
        archive.unlink(missing_ok=True)
    return binary

def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dest", type=Path, default=Path("logs/tv_bin"))
    parser.add_argument("--version", default=os.getenv("TV_CLI_VERSION", "v0.42.0"))
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--soft", action="store_true")
    args = parser.parse_args(argv)
    try:
        path = install(args.dest, args.version, args.force)
        print(f"Installed TradingView CLI: {path}")
        return 0
    except Exception as exc:
        if args.soft:
            print(f"Warning: TradingView CLI network/install unavailable: {exc}", file=sys.stderr)
            return 0
        raise

if __name__ == "__main__": raise SystemExit(main())
