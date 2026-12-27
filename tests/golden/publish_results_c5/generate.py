"""#729 T-5: the C-5 baseline - what `upload_batch` says and leaves behind, case by case.

Run against the commit *before* the result recorder exists, this writes the golden files
next to it (`python generate.py --write`); the test runs the same cases with the recorder
on and compares byte for byte. Only modules that exist before the recorder are used.

Every random source is pinned: `header.new_ulid` (a fixed sequence) and `secrets.token_hex`
(a fixed value; unused before the recorder, used by it). The clock is `AGORA_NOW`.
What is normalised: the temporary directory path. Nothing else (ULIDs and `batch` are fixed).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import secrets
import shutil
import socket
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
if str(REPO / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "src"))

from agora import header as h, lease, store  # noqa: E402

FAKE = REPO / "tests" / "fakes" / "fake_rclone.py"
NOW = 1_800_000_000
ME, OTHER = "golden-owner-w1-1", "golden-other-w2-1"
NEW_FILE = "publish-results.jsonl"          # the one file the recorder adds; not compared
SKIP_STATE = {NEW_FILE, NEW_FILE + ".1", "upload.lock", "outbox-errors.json"}      # #744 PR-D C-49: the second side channel
_CLEAR = ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME", "CLAUDE_CONFIG_DIR",
          "OPENCODE_CONFIG_CONTENT", "CODEX_HOME", "FAKE_RCLONE_FAIL", "ANGAREION_CONFIG",
          "ANGAREION_STATE_DIR", "ANGAREION_TOKEN_FILE")


@contextlib.contextmanager
def isolated(root: Path):
    """HOME, AGORA_* and TMPDIR inside `root`, pinned clock and ids; everything restored after."""
    saved = dict(os.environ)
    real_ulid, real_hex, real_host = h.new_ulid, secrets.token_hex, socket.gethostname
    counter = iter(range(1, 10_000))
    try:
        for name in _CLEAR:
            os.environ.pop(name, None)
        for sub in ("home", "config", "cache", "state", "remote", "tmp", "codex"):
            (root / sub).mkdir(parents=True, exist_ok=True)
        wrapper = root / "rclone"
        wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE} \"$@\"\n")
        wrapper.chmod(0o755)
        os.environ.update(
            HOME=str(root / "home"), TMPDIR=str(root / "tmp"), AGORA_CONFIG=str(root / "config"),
            AGORA_CACHE_DIR=str(root / "cache"), AGORA_STATE_DIR=str(root / "state"),
            AGORA_CODEX_HOME=str(root / "codex"), AGORA_RCLONE=str(wrapper), FAKE_REMOTE=str(root / "remote"),
            ANGAREION_CONFIG=str(root / "config" / "angareion.json"), ANGAREION_STATE_DIR=str(root / "state-angareion"),
            ANGAREION_TOKEN_FILE=str(root / "config" / "angareion.token"),
            AGORA_UPLOAD="inline", AGORA_NOW=str(NOW), AGORA_LEASE_SETTLE="0", ANGAREION_IDENTITY=ME)
        paths = store.Paths.from_env()
        for where in (paths.config, paths.cache, paths.state, Path(os.environ["HOME"]), Path(os.environ["TMPDIR"])):
            assert Path(where).resolve().is_relative_to(root.resolve()), f"NOT ISOLATED: {where}"
        h.new_ulid = lambda: "01ARZ3NDEKTSV4RRFFQ69G" + f"{next(counter):04d}"
        secrets.token_hex = lambda n=None: "00" * (n or 32)
        socket.gethostname = lambda: "golden-host"
        yield paths
    finally:
        h.new_ulid, secrets.token_hex, socket.gethostname = real_ulid, real_hex, real_host
        os.environ.clear()
        os.environ.update(saved)


def _header(ulid: str, title: str) -> dict:
    return {"type": "Session", "title": title, "tags": [], "id": f"agora:{ulid}", "refs": [], "case": None,
            "agora": {"header": 2, "created_at": "2026-10-02T00:00:00Z", "updated_at": "2026-10-02T00:00:00Z",
                      "relation": "import", "parents": [],
                      "source": {"agent": "opencode", "session_id": "ses_x", "created_at": "2026-10-01T00:00:00Z"}}}


def new_session(paths, title="第一版", send=True) -> str:
    ulid = h.new_ulid()
    store.remember(paths, store.stage(paths, _header(ulid, title), f"## user\n{title}\n", b'{"v": 1}'))
    if send:
        assert store.upload_batch(store.Drive(paths), paths) == []
    return ulid


def edit(paths, ulid, title) -> Path:
    folder = store.stage(paths, _header(ulid, title), f"## user\n{title}\n", b'{"v": 2}', update=True, kind="continue")
    store.remember(paths, folder)
    return folder


def _remote(paths) -> Path:
    return Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions"


# --- the cases (design T-2); each prepares the world and returns the one call to compare --------

def case_sent(paths, mp):
    new_session(paths, send=False)


def case_refused_occupied(paths, mp):
    ulid = new_session(paths)
    lease.mark_seen(paths, ulid)
    data = {"version": 1, "session_id": f"agora:{ulid}", "owner_id": OTHER, "host": socket.gethostname(),
            "agent": None, "started_at": lease.timestamp(NOW - 100), "expires_at": lease.timestamp(NOW + 500),
            "ttl": 600, "lease_epoch": 1}
    (_remote(paths) / ulid / "lease.json").write_text(json.dumps(data), encoding="utf-8")
    edit(paths, ulid, "被拒的")


def case_waiting_failure(paths, mp):
    new_session(paths, send=False)
    os.environ["FAKE_RCLONE_FAIL"] = "copy"


def case_quarantined(paths, mp):
    ulid = new_session(paths)
    shutil.rmtree(_remote(paths) / ulid)
    folder = edit(paths, ulid, "壞掉的")
    (folder / "session.md").unlink()


def case_legacy_waiting(paths, mp):
    ulid = new_session(paths, send=False)
    doc = paths.outbox / ulid / "session.md"
    hdr, body = h.split_document(doc.read_text(encoding="utf-8"))
    raw = hdr["agora"]["raw"]
    hdr["agora"]["raw"] = {"file": f"raw-{raw['md5'][:12]}.json", "md5": raw["md5"], "size": raw["size"]}  # no `layout`
    doc.write_text(h.dump_document(hdr, body), encoding="utf-8")


def case_rescued(paths, mp):
    ulid = new_session(paths)
    shutil.rmtree(_remote(paths) / ulid)                    # another machine deleted it
    edit(paths, ulid, "遠端被刪後的修改")


def case_clean_segments_raises(paths, mp):
    new_session(paths, send=False)

    def boom(*a, **kw):
        raise RuntimeError("clean segments failed")
    mp(store, "_clean_segments", boom)


def case_rebase_newer_version(paths, mp):
    ulid = new_session(paths, send=False)
    real = store._entry_md5s
    state = {"done": False}

    def newer_lands_first(done, **kw):
        if not state["done"]:
            state["done"] = True
            store.remember(paths, store.stage(paths, _header(ulid, "較新的版本"), "## user\n較新的版本\n", b'{"v": 3}'))
        return real(done, **kw)
    mp(store, "_entry_md5s", newer_lands_first)


CASES = {
    "sent": case_sent,
    "refused_occupied": case_refused_occupied,
    "waiting_failure": case_waiting_failure,
    "quarantined": case_quarantined,
    "legacy_waiting": case_legacy_waiting,
    "rescued": case_rescued,
    "clean_segments_raises": case_clean_segments_raises,
    "rebase_newer_version": case_rebase_newer_version,
}


def _state_tree(root: Path) -> dict:
    """The state tree, without the per-session write-lock files (#946), the outbox `.since`
    timestamp mark (#973) or the own-publish record (#828): none is what the recorder owns."""
    return {k: v for k, v in _tree(root, SKIP_STATE).items()
            if not k.startswith(("edit-locks/", "own-publish/")) and not k.endswith("/.since")}


def _tree(root: Path, skip=()) -> dict:
    out = {}
    if not root.exists():
        return out
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.name not in skip:
            data = p.read_bytes()
            try:
                out[str(p.relative_to(root))] = data.decode("utf-8")
            except UnicodeDecodeError:
                out[str(p.relative_to(root))] = "hex:" + data.hex()
    return out


class _Patches:
    def __init__(self):
        self.undo = []

    def __call__(self, obj, name, value):
        self.undo.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def restore(self):
        for obj, name, old in reversed(self.undo):
            setattr(obj, name, old)


def run_case(name: str, root: Path) -> dict:
    """One case in a fresh isolated world under `root`; what it said, returned and left behind."""
    from agora import publish
    with isolated(root) as paths:
        mp = _Patches()
        try:
            with contextlib.redirect_stderr(io.StringIO()):         # the set-up's own lines are not the case's
                CASES[name](paths, mp)
            publish.REFUSED.clear()
            err = io.StringIO()
            ret, exc = None, None
            with contextlib.redirect_stderr(err):
                try:
                    ret = store.upload_batch(store.Drive(paths), paths, notices=True)
                except Exception as e:                                  # noqa: BLE001 - the case may expect it
                    exc = f"{type(e).__name__}: {e}"
            result = {
                "return": ret, "exception": exc, "stderr": err.getvalue(),
                "refused": dict(publish.REFUSED),
                "outbox": _tree(paths.outbox, (".since",)), "state": _state_tree(paths.state),
                "remote": _tree(_remote(paths)),
            }
        finally:
            mp.restore()
            publish.REFUSED.clear()
    return json.loads(json.dumps(result).replace(str(root), "<TMP>").replace(str(root.resolve()), "<TMP>"))


def main(argv: list[str]) -> int:
    write = "--write" in argv
    with tempfile.TemporaryDirectory(prefix="golden-c5-") as tmp:
        for name in CASES:
            result = run_case(name, Path(tmp) / name)
            text = json.dumps(result, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
            if write:
                (HERE / f"{name}.json").write_text(text, encoding="utf-8")
            print(f"{name}: return={result['return']} exception={result['exception']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
