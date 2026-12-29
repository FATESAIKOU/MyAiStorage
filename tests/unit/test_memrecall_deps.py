"""C-17: memrecall and agora stay on opposite sides of a subprocess boundary."""

from __future__ import annotations
import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"

# design 2: the allowed edges between memrecall's own modules (PR-3 adds retrieve; the CLI is the composition root)
ALLOWED = {
    "agora_cli": set(),
    "store": set(),
    "graph": set(),
    "scope": {"graph"},
    "indexer": {"agora_cli", "store", "graph", "scope"},
    "retrieve": {"store", "graph", "scope", "status"},
    "status": {"graph", "scope"},
    "cli": {"indexer", "retrieve", "store", "agora_cli", "scope", "status"},
    "__main__": {"cli"},
    "__init__": set(),
}


def _imports(path: Path) -> list[tuple[str, int]]:
    out = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out += [(a.name, node.lineno) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = ("." * node.level) + (node.module or "")
            out.append((base, node.lineno))
            out += [(f"{base}.{a.name}", node.lineno) for a in node.names]
    return out


def _top(name: str) -> str:
    return name.lstrip(".").split(".")[0]


def test_memrecall_never_imports_agora():
    for path in sorted((SRC / "memrecall").glob("*.py")):
        for name, line in _imports(path):
            assert _top(name) != "agora", f"{path.name}:{line} imports {name}"


def test_agora_and_aicomm_never_import_memrecall():
    for pkg in ("agora", "aicomm"):
        for path in sorted((SRC / pkg).rglob("*.py")):
            for name, line in _imports(path):
                assert _top(name) != "memrecall", f"{path}:{line} imports {name}"


def test_memrecall_module_dependency_direction_matches_design():
    seen = {}
    for path in sorted((SRC / "memrecall").glob("*.py")):
        mod = path.stem
        assert mod in ALLOWED, f"{mod} is not in the design's module list"
        deps = set()
        for name, _ in _imports(path):
            parts = name.lstrip(".").split(".")
            if name.startswith("memrecall.") or name == "memrecall":
                if len(parts) > 1:
                    deps.add(parts[1])
            elif name.startswith(".") and parts[0]:
                deps.add(parts[0])
        deps.discard(mod)
        deps = {d for d in deps if not d.startswith("__")}   # the package's own __version__
        seen[mod] = deps
        assert deps <= ALLOWED[mod], f"{mod} imports {sorted(deps - ALLOWED[mod])}"
    # no cycle: repeatedly peel modules that depend on nothing left
    left = dict(seen)
    while left:
        free = [m for m, d in left.items() if not (d & left.keys())]
        assert free, f"import cycle among {sorted(left)}"
        for m in free:
            del left[m]


def test_wheel_ships_memrecall_and_script():
    text = (Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8")
    assert '"src/memrecall"' in text
    assert 'memrecall = "memrecall.cli:main"' in text
