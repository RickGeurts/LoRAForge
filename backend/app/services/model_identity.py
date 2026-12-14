"""What exactly answered: content identities for models and adapter weights.

A model tag such as `llama3.1:8b` names a moving target: `ollama pull`
can replace the weights behind it, and an adapter directory can be
overwritten by a retrain. An audit record that cites only names cannot
show which weights produced a step. These helpers return identities that
change when the content changes:

- the Ollama digest of the model that ran, plus the Ollama version;
- a sha256 over every file in an adapter's weights directory;
- the versions of the libraries that ran local LoRA inference.
"""
from __future__ import annotations

import hashlib
from importlib import metadata
from pathlib import Path
from threading import Lock

# Adapter weights paths in the registry are stored relative to the
# backend root (e.g. "data/adapters/adp_xxxx").
_BACKEND_ROOT = Path(__file__).resolve().parent.parent.parent

_LOCAL_LORA_LIBRARIES = ("torch", "transformers", "peft", "bitsandbytes", "accelerate")

_weights_cache: dict[str, tuple[tuple, str]] = {}
_weights_lock = Lock()


def resolve_weights_path(weights_path: str) -> Path:
    p = Path(weights_path)
    return p if p.is_absolute() else _BACKEND_ROOT / weights_path


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def weights_sha256(weights_path: str | None) -> str | None:
    """sha256 over an adapter directory's files, or None if it isn't there.

    Hashes "relative/path\\0<file sha256>\\n" for every file in sorted
    order, so renaming, adding, removing or changing any file changes the
    result. Cached on (path, size, mtime) of every file: weight files run
    to hundreds of megabytes and a run may cite the same adapter often.
    """
    if not weights_path:
        return None
    root = resolve_weights_path(weights_path)
    if not root.is_dir():
        return None
    files = sorted(p for p in root.rglob("*") if p.is_file())
    if not files:
        return None
    stamp = tuple(
        (p.relative_to(root).as_posix(), p.stat().st_size, p.stat().st_mtime_ns)
        for p in files
    )
    key = str(root)
    with _weights_lock:
        cached = _weights_cache.get(key)
        if cached is not None and cached[0] == stamp:
            return cached[1]
    outer = hashlib.sha256()
    for p in files:
        rel = p.relative_to(root).as_posix()
        outer.update(f"{rel}\0{_file_sha256(p)}\n".encode())
    result = outer.hexdigest()
    with _weights_lock:
        _weights_cache[key] = (stamp, result)
    return result


def library_versions(names: tuple[str, ...] = _LOCAL_LORA_LIBRARIES) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for name in names:
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            out[name] = None
    return out


def ollama_identity(
    model: str, *, digests: dict[str, str | None], runtime_version: str | None
) -> dict[str, str | None]:
    """Identity of an Ollama model as installed when the step ran."""
    return {
        "runtime": "ollama",
        "runtimeVersion": runtime_version,
        "model": model,
        "digest": digests.get(model),
    }
