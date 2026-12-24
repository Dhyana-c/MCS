"""Verified BGE-M3 artifacts. Importing this module never starts a download."""

import argparse
import hashlib
import http.client
import os
import sys
import urllib.request
from pathlib import Path

REVISION = "4de13258303883538bd53b696b452bf8099f0858"
SOURCES = {
    "huggingface": f"https://huggingface.co/Xenova/bge-m3/resolve/{REVISION}",
    "modelscope": "https://www.modelscope.cn/models/Xenova/bge-m3/resolve/master",
}
TOKENIZER = (
    "tokenizer.json",
    17082821,
    "6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790",
)
WEIGHTS = (
    "onnx/model_int8.onnx",
    568456694,
    "a206e10e995aa2a833924bcd725ba5dd6c3425cd34bac3cf2b5677cd2a1c51d6",
)
ORIGINAL = (
    "int8/model.int8.onnx",
    569872326,
    "63e806d9763c82e8ffb55e32d577a64cacf2a57be1ac0d803f118cf770cb399d",
)


def directory():
    custom = os.getenv("MCS_MODEL_DIR")
    if custom:
        return Path(custom).expanduser().resolve()
    cache = Path(os.getenv("MCS_MODEL_CACHE") or Path.home() / ".cache" / "mcs")
    return cache.expanduser().resolve() / "bge-m3" / REVISION


def valid(path, artifact):
    if not path.is_file() or path.stat().st_size != artifact[1]:
        return False
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest() == artifact[2]


def download(base, root, artifact):
    name, size, _ = artifact
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(path.suffix + ".part")
    offset = part.stat().st_size if part.exists() else 0
    if offset >= size:
        if valid(part, artifact):
            part.replace(path)
            return
        offset = 0
    req = urllib.request.Request(f"{base.rstrip('/')}/{name}")
    if offset:
        req.add_header("Range", f"bytes={offset}-")
    with urllib.request.urlopen(req, timeout=30) as response:
        if response.status == 206:
            if response.headers.get("Content-Range") != f"bytes {offset}-{size - 1}/{size}":
                raise OSError("Unexpected download range")
        elif response.status == 200:
            offset = 0
        else:
            raise OSError("Unexpected download status")
        with part.open("ab" if offset else "wb") as out:
            for block in iter(lambda: response.read(1024 * 1024), b""):
                if out.tell() + len(block) > size:
                    raise OSError("Artifact larger than expected")
                out.write(block)
    if part.stat().st_size < size:
        raise OSError("Incomplete download, run pull again to resume")
    if not valid(part, artifact):
        part.unlink()
        raise OSError(f"SHA-256 mismatch for {name}")
    part.replace(path)


def ensure(root, *, original=False, offline=False, source=None):
    weights = ORIGINAL if original else WEIGHTS
    tok = ("onnx/tokenizer.json", *TOKENIZER[1:]) if original else TOKENIZER
    files = [weights, tok]
    paths = [root / item[0] for item in files]
    if all(valid(p, item) for p, item in zip(paths, files, strict=True)):
        return paths
    if original or offline:
        raise OSError(f"Missing or invalid BGE-M3 files in {root}")
    from filelock import FileLock

    source = source or os.getenv("MCS_MODEL_SOURCE", "auto")
    if source == "auto":
        bases = list(SOURCES.values())
    elif source in SOURCES:
        bases = [SOURCES[source]]
    elif source.startswith("https://"):
        bases = [source]
    else:
        raise ValueError("Expected auto, huggingface, modelscope or an HTTPS mirror")
    root.mkdir(parents=True, exist_ok=True)
    with FileLock(str(root / ".download.lock"), timeout=900):
        for item, path in zip(files, paths, strict=True):
            if valid(path, item):
                continue
            print(f"MCS downloading {item[0]} ({item[1] // 1048576} MiB)", file=sys.stderr)
            for base in bases:
                try:
                    download(base, root, item)
                    break
                except (OSError, http.client.HTTPException):
                    if base == bases[-1]:
                        raise
    return paths


def offline():
    return bool(os.getenv("MCS_MODEL_DIR")) or os.getenv("MCS_OFFLINE", "").lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def main(argv):
    parser = argparse.ArgumentParser(prog="mcs models")
    actions = parser.add_subparsers(dest="command", required=True)
    actions.add_parser("list")
    pull = actions.add_parser("pull")
    pull.add_argument("model", choices=["bge-m3"])
    pull.add_argument("--source", choices=["auto", *SOURCES])
    args = parser.parse_args(argv)
    root = directory()
    try:
        ensure(
            root,
            original=(root / ORIGINAL[0]).is_file(),
            offline=offline() or args.command == "list",
            source=getattr(args, "source", None),
        )
    except (OSError, http.client.HTTPException, ImportError, ValueError) as exc:
        if args.command == "list":
            print(f"bge-m3  missing or invalid  {root}")
            return 0
        print(
            f"Cannot prepare BGE-M3: {exc}. Check mcs-core[local] and model settings.",
            file=sys.stderr,
        )
        return 1
    print(f"bge-m3  verified  {root}")
    return 0
