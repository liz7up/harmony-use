"""Check the built archives against this checkout and emit SHA-256 sums."""

import argparse
import ast
import hashlib
import re
import tarfile
import zipfile
from email.parser import BytesParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def check_metadata(data, version):
    metadata = BytesParser().parsebytes(data)
    require(metadata["Name"] == "harmony-use", "Wrong project")
    require(metadata["Version"] == version, "Version mismatch")
    require(metadata["Requires-Python"] == ">=3.10", "Unexpected Python requirement")
    require(metadata["License-Expression"] == "MIT", "Check license metadata")
    dependencies = metadata.get_all("Requires-Dist", [])
    require(
        len(dependencies) == 1
        and dependencies[0].lower().startswith("pillow")
        and 'extra == "vision"' in dependencies[0],
        "Expected Pillow only as the vision extra",
    )


def check_privacy(files):
    # Keep real wireless HDC examples out of both archives. Tests can use
    # documentation addresses such as 192.0.2.42 instead.
    private_target = re.compile(
        rb"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2[0-9]|3[01]))\.\d{1,3}\.\d{1,3}:\d+"
    )
    for path, data in files.items():
        require(not private_target.search(data), f"Private network target in {path}")
        require(
            not re.search(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----", data),
            f"Signing data in {path}",
        )


def check_sources(files, prefix=""):
    expected = {
        prefix + path.relative_to(ROOT / "src").as_posix(): path.read_bytes()
        for path in (ROOT / "src/harmony_use").rglob("*.py")
    }
    actual = {
        path: data
        for path, data in files.items()
        if path.startswith(prefix + "harmony_use/")
    }
    require(actual == expected, "Package sources differ from checkout")


def inspect_archives(directory):
    version = next(
        ast.literal_eval(node.value)
        for node in ast.parse((ROOT / "src/harmony_use/__init__.py").read_bytes()).body
        if isinstance(node, ast.Assign)
        and getattr(node.targets[0], "id", None) == "__version__"
    )
    base = f"harmony_use-{version}"
    wheel = directory / f"{base}-py3-none-any.whl"
    source = directory / f"{base}.tar.gz"
    require(
        set(directory.iterdir())
        <= {wheel, source, directory / ".gitignore", directory / "SHA256SUMS"},
        "Unexpected files in distribution directory",
    )
    info = f"{base}.dist-info/"
    with zipfile.ZipFile(wheel) as archive:
        files = {path: archive.read(path) for path in archive.namelist()}
    check_privacy(files)
    check_sources(files)
    check_metadata(files[info + "METADATA"], version)
    require(info + "licenses/LICENSE" in files, "Missing wheel license")
    for path in files:
        require(
            path.startswith(("harmony_use/", info)), f"Unexpected wheel path {path}"
        )

    with tarfile.open(source) as archive:
        files = {}
        for member in archive:
            if member.isdir():
                continue
            require(
                member.isfile() and member.name.startswith(base + "/"),
                "Unexpected source archive member",
            )
            path = member.name[len(base) + 1 :]
            require(
                ".." not in Path(path).parts and not Path(path).is_absolute(),
                "Invalid archive path",
            )
            files[path] = archive.extractfile(member).read()
    check_privacy(files)
    check_sources(files, "src/")
    check_metadata(files["PKG-INFO"], version)
    expected = {
        "CHANGELOG.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "README.md",
        "README_ZH.md",
        "LICENSE",
        "MANIFEST.in",
        "pyproject.toml",
        "scripts/check_release.py",
    }
    for pattern in ("examples/*.py", "examples/README.md", "docs/*.md", "tests/*.py"):
        expected.update(
            path.relative_to(ROOT).as_posix() for path in ROOT.glob(pattern)
        )
    for path in expected:
        require(
            files.get(path) == (ROOT / path).read_bytes(),
            f"Missing or stale file {path}",
        )
    for path in files.keys() - expected - {"PKG-INFO", "setup.cfg"}:
        require(
            path.startswith(("src/harmony_use/", "src/harmony_use.egg-info/")),
            f"Unexpected source path {path}",
        )
    for artifact in (wheel, source):
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        print(f"{digest}  {artifact.name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", default="dist", type=Path)
    inspect_archives(parser.parse_args().directory)
