"""Assemble the redistributable installer from a checkout and a local web build.

Run from the root of the repository after prepare-web.sh. No .env, backups,
runtime volumes, Git metadata or workspace directories go into the release.
"""
import gzip
import hashlib
import io
import subprocess
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = ROOT / ".dev" / "release"
WEB = ROOT / ".dev" / "web-release"


def archive(files: dict[str, bytes], prefix: str = "") -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w") as tar:
            for name, data in sorted(files.items()):
                entry = tarfile.TarInfo(prefix + name)
                entry.mode = 0o755 if name.endswith(".sh") else 0o644
                entry.size = len(data)
                tar.addfile(entry, io.BytesIO(data))
    return buf.getvalue()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main() -> None:
    paths = [
        "LICENSE", "server/alembic.ini", "server/migrations", "server/pyproject.toml",
        "server/src", "protocol/pyproject.toml", "protocol/src", "web/src",
        "web/package.json", "web/package-lock.json", "web/next.config.ts",
        "web/tsconfig.json", "web/postcss.config.mjs",
    ]
    names = subprocess.check_output(
        ["git", "ls-files", "-z", "--", *paths], cwd=ROOT
    ).decode("utf-8").split("\0")
    src = {name: (ROOT / name).read_bytes() for name in names if name}
    if not {"server/src/proofxiv_server/main.py", "web/package-lock.json", "LICENSE"} <= src.keys():
        raise ValueError("Incomplete checkout")
    files = {name: (HERE / name).read_bytes() for name in (
        ".env.example .gitignore build-api.sh build-web.sh build.sh check.sh compose.yaml "
        "configure.sh images.env install-native.cjs proofxiv.slice px.sh README.md "
        "requirements.txt slice.yaml upgrade.sh update.py"
    ).split()}
    files["backup.sh"] = (ROOT / "deploy/backup.sh").read_bytes()
    files["Caddyfile"] = (ROOT / "deploy/Caddyfile").read_bytes()
    files["LICENSE"] = src["LICENSE"]
    files["proofxiv-src.tar.gz"] = archive(src)
    files["standalone.tar.gz"] = (WEB / "standalone.tar.gz").read_bytes()
    files["WEB-NOTICES.txt"] = (
        b"==== Next.js 16.4.6 (https://github.com/vercel/next.js/blob/v16.4.6/license.md) ====\n\n"
        + (HERE / "NEXT-LICENSE.md").read_bytes()
        + (WEB / "WEB-NOTICES.txt").read_bytes()
    )
    with tarfile.open(fileobj=io.BytesIO(files["standalone.tar.gz"])) as tar:
        required = {"server.js", ".next/BUILD_ID", "node_modules/next/package.json"}
        for item in tar:
            path = Path(item.name)
            if path.is_absolute() or ".." in path.parts or not (item.isfile() or item.isdir()):
                raise ValueError(f"Unexpected member {item.name}")
            if "node_modules/@img/sharp-" in item.name or path.name.startswith(".env"):
                raise ValueError(f"Do not redistribute {item.name}")
            required.discard(path.as_posix())
        if required:
            raise ValueError(f"Missing files {required}")
    for name, data in files.items():
        if not data or (name.endswith(".sh") and b"\r" in data):
            raise ValueError(f"Invalid file {name}")
    inputs = ["proofxiv-src.tar.gz", "standalone.tar.gz", "requirements.txt",
              "install-native.cjs", "build.sh", "build-api.sh", "build-web.sh"]
    files["files.sha256"] = "".join(f"{digest(files[n])}  {n}\n" for n in inputs).encode()
    OUT.mkdir(parents=True, exist_ok=True)
    artifact = archive(files, "proofxiv-full/")
    sha = digest(artifact)
    (OUT / "proofxiv-full.tar.gz").write_bytes(artifact)
    (OUT / "proofxiv-full.tar.gz.sha256").write_text(f"{sha}  proofxiv-full.tar.gz\n", encoding="ascii", newline="\n")
    print(f"{sha}  proofxiv-full.tar.gz ({len(artifact)} bytes)")


if __name__ == "__main__":
    main()
