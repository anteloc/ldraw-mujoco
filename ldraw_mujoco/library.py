"""Parts library and LDCad shadow loading, both given explicitly; libraries stay read-only."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import platformdirs
from ldraw import Parts
from ldraw.generate import generate_parts_lst

# Where read-through library indexes go unless a caller passes ``cache``: the user's
# cache folder (~/Library/Caches/ldraw-mujoco on macOS, ~/.cache/ldraw-mujoco on Linux).
CACHE = platformdirs.user_cache_path("ldraw-mujoco")


def shadow_sources(shadows=None):
    """The LDCad shadow libraries to load: ``shadows``, else ``LDCAD_SHADOW_LIB``.

    The shadow library decides which parts attach, so it is never picked silently.
    ``shadows=[]`` loads none.
    """
    if shadows is None:
        configured = os.environ.get("LDCAD_SHADOW_LIB")
        if not configured:
            raise ValueError(
                "No LDCad shadow library: pass --shadow or LDCAD_SHADOW_LIB "
                "(--no-shadow checks without connector metadata)"
            )
        return configured.split(os.pathsep)
    return [shadows] if isinstance(shadows, (str, Path)) else list(shadows)


def load_library(library=None, shadows=None, cache=None):
    """The parts index and shadow paths; the library is ``library``, else ``LDRAW_DIR``."""
    library = library or os.environ.get("LDRAW_DIR")
    if not library:
        raise ValueError("No LDraw parts library: pass --library or LDRAW_DIR")
    root = Path(library).resolve()
    for name in ("parts", "p", "LDConfig.ldr"):
        if not (root / name).exists():
            raise ValueError(f"LDraw library is missing {name}: {root}; pass --library")

    # pyldraw3 expects parts.lst alongside parts/, p/ and LDConfig.ldr. Build a
    # read-through view, and let its existing index generator own the format.
    cache = Path(cache or CACHE)
    key = hashlib.sha256(str(root).encode()).hexdigest()[:16]
    version = cache / "libraries" / key
    view = version / "ldraw"
    view.mkdir(parents=True, exist_ok=True)
    for name in ("parts", "p", "LDConfig.ldr"):
        link = view / name
        if not link.is_symlink():
            link.symlink_to(root / name, target_is_directory=(root / name).is_dir())
    signature = hashlib.sha256(
        "\n".join(
            f"{p.name}:{p.stat().st_size}:{p.stat().st_mtime_ns}"
            for p in sorted((root / "parts").glob("*.dat"))
        ).encode()
    ).hexdigest()
    stamp = version / "signature"
    if not (view / "parts.lst").exists() or not stamp.exists() or stamp.read_text() != signature:
        generate_parts_lst("number", version)
        stamp.write_text(signature)

    parts = Parts(view / "parts.lst")
    selected = []
    for source in shadow_sources(shadows):
        source = Path(source).resolve()
        if not source.exists():
            raise ValueError(f"Shadow library does not exist: {source}; use --no-shadow to disable")
        parts.add_connection_shadow(source)
        selected.append(str(source))
    return parts, root, selected
