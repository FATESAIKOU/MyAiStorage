import _guard  # noqa: F401  (T8: these helpers need isolation)

"""The local route must never look at a role or an agent kind (#653 design §5 item 5).

The guard is an AST check on `src/aicomm`: comments and ordinary identifier substrings
are not source, and the one direct form that would be a routing-by-role rule - a
condition that splits a name on `-` and compares a piece with a role word - is what it
looks for. It is not a proof against every semantic disguise; it is a tripwire for the
shape someone would actually write.
"""

import ast
from pathlib import Path

import pytest

from _aicomm_fakes import aicomm_world as world  # noqa: F401 - the fixture

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src" / "aicomm"

# The words a routing rule could key on: the seat roles and the agent kinds.
WORDS = frozenset({
    "pm", "pmo", "arch", "impl", "test", "rev", "qa", "secretary",
    "claude", "codex", "agy", "opencode", "tui", "headless",
})

# The tables aicomm must not import: the seat grammar and the two packages that own it.
FORBIDDEN_IMPORTS = ("ainame", "angareion", "pmo")


def _split_of(node: ast.AST) -> bool:
    """Whether the node is `<something>.split(<sep>)` (the piece-taking call itself)."""
    return (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute) and node.func.attr == "split")


def _takes_a_piece(node: ast.AST) -> bool:
    """Whether the node is a `split` result or an index/subscript of one."""
    if _split_of(node):
        return True
    if isinstance(node, ast.Subscript):
        return _takes_a_piece(node.value)
    return False


def _role_constant(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.lower() in WORDS
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)) and node.elts:
        return all(_role_constant(element) for element in node.elts)
    return False


def judgments(tree: ast.AST) -> list[ast.AST]:
    """Every comparison that puts a role/kind word next to a piece of a split name."""
    found: list[ast.AST] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        sides = [node.left, *node.comparators]
        words = [side for side in sides if _role_constant(side)]
        pieces = [side for side in sides if side not in words and _takes_a_piece(side)]
        if words and pieces:
            found.append(node)
    return found


def imports_of(tree: ast.AST) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


POSITIVE = """
def route(who, ident):
    if who.split("-")[1] == "pm":
        return True
    if ident.split("-")[-2] in ("pm", "arch"):
        return True
    while who.split("-")[1] != "impl":
        pass
    value = 1 if who.split("-")[2] == "rev" else 2
    return value
"""

NEGATIVE = """
ROLES = ("pm", "arch", "impl")
def route(search, name, segments):
    if "arch" in search:              # an identifier containing a role word is not a rule
        return True
    if "pm" in name:
        return False
    if segments[1] in ROLES:          # compared to a table, not to a string constant
        return True
    # if who.split("-")[1] == "pm": this comment is not code
    return False
"""


def test_the_detector_catches_the_direct_form():
    found = judgments(ast.parse(POSITIVE))
    assert len(found) == 4, [ast.dump(node) for node in found]


def test_the_detector_does_not_catch_identifier_substrings_or_comments():
    assert judgments(ast.parse(NEGATIVE)) == []


def test_the_real_sources_have_no_role_or_kind_judgment():
    findings = []
    for path in sorted(SRC.glob("*.py")):
        findings.extend(judgments(ast.parse(path.read_text(encoding="utf-8"))))
    assert findings == [], [ast.dump(node) for node in findings]


def test_aicomm_imports_neither_the_seat_grammar_nor_the_other_packages():
    for path in sorted(SRC.glob("*.py")):
        roots = imports_of(ast.parse(path.read_text(encoding="utf-8")))
        assert not roots & set(FORBIDDEN_IMPORTS), path


def test_an_invalid_name_is_not_routeable_whatever_role_word_it_carries(world, monkeypatch, capsys):
    """`demo-pm-t1-1` and `x-impl-y` are invalid names; validity, not the role, decides."""
    from aicomm import local_send, protocol

    for name in ("demo-pm-t1-1", "x-impl-y", "x-pm-y", "demo-impl-t1-1"):
        assert (protocol.is_valid_address(name) is False) == (name in ("demo-pm-t1-1", "x-impl-y"))

    def options(to: str) -> local_send.LocalSendOptions:
        return local_send.LocalSendOptions(
            to=to, mention=[], channel="team-demo", body="hi", urgency=None, ticket=None,
            ref=[], in_reply_to=None, no_wake=False, interrupt=False)

    def not_called(*args, **kwargs):
        raise AssertionError("no port may be touched for an invalid name")

    # real-shaped ports, every one of them refusing to be called: validity is checked
    # before the ready marker, the sidecar or the spool is touched.
    ports = local_send.LocalSendPorts(
        sidecar_base=not_called, request=not_called, agent_state=not_called,
        poke_local=not_called, unknown_wake=not_called, get_timeout=3.0,
        wakeable_states=("idle", "running"))

    # an invalid recipient never takes the local route, and no role word changes that
    for recipient in ("demo-pm-t1-1", "x-impl-y"):
        assert local_send.try_send(options(recipient), "demo-impl-t1-1", None,
                                   ports=ports).handled is False
