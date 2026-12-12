import _guard  # noqa: F401  (T8: these helpers need isolation)

"""C-8: one source for the five exit codes, and the direction of the new modules (#663).

The command's exit codes are part of its contract, so they are defined once, in
`aicomm.exit_codes`; `cli`, `inbox` and `local_send` take them from there, and nothing in
`inbox` or `local_send` imports `cli` back. Every check is on the AST, so a comment or a
docstring cannot satisfy it.
"""

import ast
import sys
from pathlib import Path

import pytest

from aicomm import exit_codes

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src" / "aicomm"

CODES = {
    "EXIT_OK": 0,
    "EXIT_USAGE": 1,
    "EXIT_BACKEND": 2,
    "EXIT_TIMEOUT": 3,
    "EXIT_NOT_WOKEN": 4,
    "EXIT_NO_IDENTITY": 8,
}


def _tree(name: str) -> ast.AST:
    return ast.parse((SRC / name).read_text(encoding="utf-8"))


def _imports_in(tree: ast.AST) -> set[str]:
    """Every module a file imports, with a relative import resolved to `aicomm.*`.

    `inbox.py` is one module inside the package, so `node.level == 1` is that package:
    `from . import cli` is `aicomm.cli` and `from .cli import main` is `aicomm.cli` too.
    `from aicomm import cli` and `import aicomm.cli` are the same import spelled out; a
    guard that only reads `node.module` sees `""` for the relative form and misses it.
    """
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 1:
                module = "aicomm" + (f".{node.module}" if node.module else "")
            elif node.level > 1:
                module = "." * node.level + (node.module or "")  # beyond this package
            else:
                module = node.module or ""
            found.add(module)
            if node.level == 1 and node.module is None:
                # `from . import cli` imports the submodule `aicomm.cli` (or a package name).
                found.update(f"{module}.{alias.name}" for alias in node.names)
            elif node.level == 0 and node.module == "aicomm":
                found.update(f"aicomm.{alias.name}" for alias in node.names)
    return found


def _submodules(modules: set[str]) -> set[str]:
    """The `aicomm` submodules an import set names, in the two spellings' common shape."""
    return {module.split(".", 1)[1].split(".", 1)[0]
            for module in modules if module.startswith("aicomm.")}


def _aicomm_modules(name: str) -> set[str]:
    """The `aicomm` submodules a file imports, whichever spelling it uses."""
    return _submodules(_imports_in(_tree(name)))


def _submodules_of_source(text: str) -> set[str]:
    """The same reading, for a source string a test hands in as a positive/negative case."""
    return _submodules(_imports_in(ast.parse(text)))


def _outside_the_standard_library(modules: set[str]) -> set[str]:
    """The imports a standard-library-only module may not have (top-level name checked)."""
    return {module for module in modules
            if module.split(".", 1)[0] not in sys.stdlib_module_names}


def _module_level_names(tree: ast.AST) -> set[str]:
    """Names a module binds at its top level (definitions and imports included)."""
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[0])
    return names


def test_c8_the_five_exit_codes_are_the_command_contract():
    assert {name: getattr(exit_codes, name) for name in CODES} == CODES


def test_c8_no_other_module_defines_or_aliases_an_exit_code():
    """One definition; no module repeats it and `cli` does not re-export it as an alias."""
    bound = []
    for path in sorted(SRC.glob("*.py")):
        if path.name == "exit_codes.py":
            continue
        names = _module_level_names(ast.parse(path.read_text(encoding="utf-8")))
        bound.extend(f"{path.name}:{name}" for name in sorted(names & set(CODES)))
    assert bound == []


def test_c8_exit_codes_depends_on_the_standard_library_only():
    """Standard library only: a third-party import is refused, not just an `aicomm` one."""
    modules = _imports_in(_tree("exit_codes.py"))
    assert _outside_the_standard_library(modules) == set(), modules


def test_c8_the_standard_library_guard_is_not_just_an_aicomm_exclusion():
    """The same guard with a synthetic module proves it checks names, not the package."""
    assert _outside_the_standard_library({"__future__", "json", "os.path", "typing"}) == set()
    assert _outside_the_standard_library({"requests"}) == {"requests"}
    assert _outside_the_standard_library({"aicomm.protocol", "numpy"}) == {
        "aicomm.protocol", "numpy"}


def test_c8_relative_and_absolute_imports_of_cli_are_both_seen():
    """Positive and negative cases for the spelling the guard used to miss."""
    assert _submodules_of_source("from . import cli\n") == {"cli"}
    assert _submodules_of_source("from .cli import main\n") == {"cli"}
    assert _submodules_of_source("import aicomm.cli\n") == {"cli"}
    assert _submodules_of_source("from aicomm import cli as c\n") == {"cli"}
    assert _submodules_of_source("from . import protocol, spool\n") == {"protocol", "spool"}
    assert _submodules_of_source("from . import cli_helpers\n") == {"cli_helpers"}


def test_c8_the_no_reverse_import_guard_catches_an_appended_relative_import():
    """The guard the real test uses would fail on `from . import cli` (the review's counter)."""
    text = (SRC / "inbox.py").read_text(encoding="utf-8") + "\nfrom . import cli\n"
    assert "cli" in _submodules_of_source(text)


@pytest.mark.parametrize("name", ["inbox.py", "local_send.py"])
def test_c8_the_new_modules_take_the_codes_from_exit_codes_and_do_not_import_cli(name):
    modules = _aicomm_modules(name)
    assert "exit_codes" in modules
    assert "cli" not in modules
    assert modules <= {"exit_codes", "protocol", "spool"}, modules


def test_c8_the_sidecar_api_module_is_standard_library_only():
    """#704: the shared sidecar reading is pure, and imports no `aicomm` module at all."""
    assert _aicomm_modules("sidecar_api.py") == set()
    assert _outside_the_standard_library(_imports_in(_tree("sidecar_api.py"))) == set()


def test_c8_direct_takes_the_codes_from_exit_codes_and_does_not_import_cli():
    """#704: `direct` now also reads `sidecar_api`; the reverse import is still refused."""
    modules = _aicomm_modules("direct.py")
    assert "exit_codes" in modules
    assert "cli" not in modules
    assert "sidecar_api" in modules
    assert modules <= {"exit_codes", "protocol", "sidecar_link", "sidecar_api"}, modules


@pytest.mark.parametrize("code", ["EXIT_REFUSED", "EXIT_UNKNOWN", "EXIT_BACKFILL_MANUAL"])
def test_c8_the_other_exit_codes_are_defined_once_too(code):
    """The hardening for the codes the five-code test does not cover (#704 n1)."""
    bound = []
    for path in sorted(SRC.glob("*.py")):
        if path.name == "exit_codes.py":
            continue
        names = _module_level_names(ast.parse(path.read_text(encoding="utf-8")))
        bound.extend(f"{path.name}:{name}" for name in sorted(names & {code}))
    assert bound == []


def test_c8_cli_takes_the_codes_from_exit_codes():
    assert "exit_codes" in _aicomm_modules("cli.py")


def test_c8_cli_and_the_new_modules_read_the_codes_as_exit_codes_attributes():
    for name in ("cli.py", "inbox.py", "local_send.py"):
        used = {node.attr for node in ast.walk(_tree(name))
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id == "exit_codes"}
        assert used and used <= set(CODES), (name, used)


def test_c8_local_send_defaults_a_delivered_result_to_the_ok_code():
    """The result's default is the shared constant, not a second zero written down."""
    from aicomm import local_send

    assert local_send.LocalSendResult(False).code == exit_codes.EXIT_OK
    assert local_send.LocalSendResult(False).skip_wake is False
