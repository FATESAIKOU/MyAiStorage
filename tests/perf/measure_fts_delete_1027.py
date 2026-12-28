#!/usr/bin/env python3
"""Measure #1027 FTS delete by rowid on a synthetic index.

NOT a pytest test: run by hand from the worktree root::

    uv run python tests/perf/measure_fts_delete_1027.py --count 50 --body-kb 4 --runs 2
    uv run python tests/perf/measure_fts_delete_1027.py --count 5400 --body-kb 100 --runs 5
"""

from __future__ import annotations

import argparse
import json
import os
import re
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
FAKE_RCLONE = REPO / "tests" / "fakes" / "fake_rclone.py"
REFS = ("acdbcc03", "80f192f3", "head")
DROP_ENV = (
    "ANGAREION_IDENTITY",
    "XDG_DATA_HOME",
    "XDG_CONFIG_HOME",
    "XDG_STATE_HOME",
    "XDG_CACHE_HOME",
    "XDG_RUNTIME_DIR",
    "CLAUDE_CONFIG_DIR",
    "OPENCODE_CONFIG_CONTENT",
    "CODEX_HOME",
)
COLD_MIN_READ_BYTES = 64 * 1024
WORDS = (
    "agora", "session", "index", "sqlite", "fts", "rowid", "memory", "storage",
    "search", "update", "delete", "mirror", "drive", "upload", "batch", "token",
    "會議", "紀錄", "索引", "搜尋", "更新", "刪除", "備份", "測試", "效能", "資料",
)
IMPORT_SID = "11111111-1111-4111-8111-111111111111"
STAGE_END_RE = re.compile(r"^\[agora\] stage ([a-z_]+) end ms=([0-9]+)$")

# Single shared definition injected into probe subprocesses.
GEN_HELPER_CODE = f"""
WORDS = {WORDS!r}
def make_body(rng, kb):
    target = kb * 1024
    parts, size = [], 0
    while size < target:
        c = " ".join(rng.choices(WORDS, k=64)) + "\\n"
        parts.append(c)
        size += len(c.encode("utf-8"))
    raw = "".join(parts).encode("utf-8")[:target]
    return raw.decode("utf-8", errors="ignore")

def make_header(n, rng):
    h = {{
        "title": f"Synthetic session {{n}}",
        "description": " ".join(rng.choices(WORDS, k=20)),
        "tags": rng.sample(WORDS, 4),
        "agora": {{"source": {{"agent": "claude", "session_id": f"ses-{{n:06d}}"}}}},
    }}
    pad_target = 4096
    cur = len(json.dumps(h, ensure_ascii=False).encode("utf-8"))
    if cur < pad_target:
        h["notes"] = ("x " * ((pad_target - cur) // 2 + 1))[:max(0, pad_target - cur)]
    return h
"""


def _log(msg: str) -> None:
    print(f"[measure-1027] {msg}", file=sys.stderr, flush=True)


def _check_resources(target: Path, min_disk_gb: float, min_mem_gb: float) -> None:
    free_gb = shutil.disk_usage(target).free / (1024 ** 3)
    mem_avail_gb = 0.0
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        if line.startswith("MemAvailable:"):
            mem_avail_gb = int(line.split()[1]) / (1024 ** 2)
            break
    if free_gb < min_disk_gb:
        raise RuntimeError(f"disk free {free_gb:.1f} GB < {min_disk_gb:.1f} GB")
    if mem_avail_gb < min_mem_gb:
        raise RuntimeError(f"MemAvailable {mem_avail_gb:.1f} GB < {min_mem_gb:.1f} GB")


def _isolated_env(pg: Path, src_dir: Path, fake_rclone_sh: Path) -> dict[str, str]:
    env = dict(os.environ)
    for k in DROP_ENV:
        env.pop(k, None)
    env.update({
        "HOME": str(pg / "home"),
        "TMPDIR": str(pg / "tmp"),
        "AGORA_CONFIG": str(pg / "config"),
        "AGORA_CACHE_DIR": str(pg / "cache"),
        "AGORA_STATE_DIR": str(pg / "state"),
        "AGORA_CODEX_HOME": str(pg / "codex"),
        "ANGAREION_CONFIG": str(pg / "ang-config"),
        "ANGAREION_STATE_DIR": str(pg / "ang-state"),
        "ANGAREION_TOKEN_FILE": str(pg / "ang-token"),
        "AGORA_RCLONE": str(fake_rclone_sh),
        "AGORA_FOLDER_NAME": "agora-test",
        "FAKE_REMOTE": str(pg / "remote"),
        "AGORA_STAGE_TIMING": "1",
        "AGORA_UPLOAD": "inline",
        "PYTHONPATH": str(src_dir),
    })
    for d in (
        pg / "home", pg / "tmp", pg / "config", pg / "cache",
        pg / "state", pg / "codex", pg / "remote",
    ):
        d.mkdir(parents=True, exist_ok=True)
    return env


def _write_fake_rclone_wrapper(path: Path) -> Path:
    wrapper = path / "fake_rclone.sh"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} \"$@\"\n", encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


def _resolve_sha(ref: str) -> str:
    git_ref = "HEAD" if ref == "head" else ref
    return subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", git_ref],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _check_src_clean() -> None:
    dirty = subprocess.run(
        ["git", "-C", str(REPO), "status", "--porcelain", "src"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if dirty:
        raise RuntimeError(f"src/ has uncommitted changes:\n{dirty}")


def _extract_ref(ref: str, dest: Path) -> Path:
    git_ref = "HEAD" if ref == "head" else ref
    out = dest / ref
    out.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(
        ["git", "-C", str(REPO), "archive", git_ref, "src"],
        check=True,
        capture_output=True,
    )
    subprocess.run(["tar", "-x", "-C", str(out)], input=archive.stdout, check=True)
    return out / "src"


def _make_ulid(n: int) -> str:
    return f"01J{n:023d}"


def _claude_session_path(pg: Path) -> Path:
    return pg / "home" / ".claude" / "projects" / "fake-proj" / f"{IMPORT_SID}.jsonl"


def _claude_turn_lines(turn_no: int, text: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    user_rec = {
        "type": "user",
        "uuid": f"u-{turn_no}",
        "timestamp": ts,
        "sessionId": IMPORT_SID,
        "cwd": "/tmp/fake-proj",
        "message": {"role": "user", "content": f"Turn {turn_no} user: {text}"},
    }
    asst_rec = {
        "type": "assistant",
        "uuid": f"a-{turn_no}",
        "parentUuid": f"u-{turn_no}",
        "timestamp": ts,
        "sessionId": IMPORT_SID,
        "cwd": "/tmp/fake-proj",
        "message": {"role": "assistant", "content": [{"type": "text", "text": f"Turn {turn_no} assistant: {text}"}]},
    }
    return json.dumps(user_rec, ensure_ascii=False) + "\n" + json.dumps(asst_rec, ensure_ascii=False) + "\n"


def _drop_page_cache(root: Path) -> None:
    os.sync()
    for p in root.rglob("*"):
        if p.is_file():
            try:
                fd = os.open(p, os.O_RDONLY)
                try:
                    os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                finally:
                    os.close(fd)
            except OSError:
                pass


def _warm_index(pg: Path) -> None:
    db_path = pg / "cache" / "index.sqlite"
    if not db_path.exists():
        return
    with open(db_path, "rb") as f:
        while f.read(4 << 20):
            pass


def _restore_snapshot(snap: Path, pg: Path) -> None:
    if pg.exists():
        shutil.rmtree(pg)
    shutil.copytree(snap, pg)


def _isolation_prefix(src_dir: Path, pg: Path) -> str:
    return f"""
import json, os, resource, time
from pathlib import Path
import agora
from agora import store
p = store.Paths.from_env()
pg = Path({str(pg)!r}).resolve()
for name, d in (
    ("config", p.config),
    ("cache", p.cache),
    ("state", p.state),
    ("HOME", Path(os.environ["HOME"])),
    ("TMPDIR", Path(os.environ["TMPDIR"])),
    ("AGORA_CODEX_HOME", Path(os.environ["AGORA_CODEX_HOME"])),
):
    rp = d.resolve()
    assert pg in rp.parents or rp == pg, f"NOT ISOLATED ({{name}}): {{rp}}"
assert Path(agora.__file__).resolve().is_relative_to(Path({str(src_dir)!r}).resolve()), agora.__file__
"""


def _run_probe(env: dict[str, str], src_dir: Path, pg: Path, code: str) -> dict:
    prefix = _isolation_prefix(src_dir, pg) + """
def _io_read():
    try:
        for line in Path("/proc/self/io").read_text().splitlines():
            if line.startswith("read_bytes:"):
                return int(line.split()[1])
    except OSError:
        pass
    return 0
_io0 = _io_read()
_t0 = time.perf_counter()
"""
    suffix = """
_elapsed = time.perf_counter() - _t0
_io1 = _io_read()
_ru = resource.getrusage(resource.RUSAGE_SELF)
result["elapsed_s"] = _elapsed
result["read_bytes"] = _io1 - _io0
result["ru_inblock"] = _ru.ru_inblock
print("RESULT:" + json.dumps(result))
"""
    proc = subprocess.run(
        [sys.executable, "-c", prefix + code + suffix],
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"probe failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    for line in proc.stdout.splitlines():
        if line.startswith("RESULT:"):
            data = json.loads(line[len("RESULT:"):])
            data["stderr"] = proc.stderr
            return data
    raise RuntimeError(f"no RESULT line in stdout:\n{proc.stdout}\n{proc.stderr}")


def _run_import_cli(env: dict[str, str], src_dir: Path, pg: Path) -> dict:
    ru0 = resource.getrusage(resource.RUSAGE_CHILDREN).ru_inblock
    t0 = time.perf_counter()
    proc = subprocess.run(
        [
            sys.executable, "-c",
            _isolation_prefix(src_dir, pg)
            + "import sys; from agora import cli; "
            + f"sys.exit(cli.main(['import', 'session', '--agent', 'claude', '--external-session-id', {IMPORT_SID!r}]))",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    elapsed = time.perf_counter() - t0
    ru1 = resource.getrusage(resource.RUSAGE_CHILDREN).ru_inblock
    if proc.returncode != 0:
        raise RuntimeError(f"agora import failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    stages = _parse_stages(proc.stderr)
    return {
        "elapsed_s": elapsed,
        "ru_inblock": ru1 - ru0,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr,
        "stages": stages,
    }


def _parse_stages(stderr: str) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for line in stderr.splitlines():
        m = STAGE_END_RE.match(line)
        if m:
            out.setdefault(m.group(1), []).append(float(m.group(2)))
    return out


def _verify_import_state(env: dict[str, str], src_dir: Path, pg: Path, expected_sessions: int, imported_ulid: str) -> None:
    code = f"""
idx = store.Index(p)
total = idx.db.execute("SELECT count(*) FROM sessions").fetchone()[0]
fts_cnt = idx.db.execute("SELECT count(*) FROM fts WHERE ulid=?", ({imported_ulid!r},)).fetchone()[0]
idx.db.close()
assert total == {expected_sessions}, f"expected {expected_sessions} sessions, got {{total}}"
assert fts_cnt == 1, f"expected 1 fts row for {imported_ulid}, got {{fts_cnt}}"
result = {{"total": total, "fts_cnt": fts_cnt}}
"""
    _run_probe(env, src_dir, pg, code)


def _build_snapshot(snap: Path, src_dir: Path, fake_rclone_sh: Path, count: int, body_kb: int, seed: int) -> dict:
    _log(f"building snapshot: count={count}, body_kb={body_kb}, seed={seed}")
    env = _isolated_env(snap, src_dir, fake_rclone_sh)
    target_ulid = _make_ulid(count // 2)
    code = f"""
import random
{GEN_HELPER_CODE}
rng = random.Random({seed})
idx = store.Index(p)
for n in range({count}):
    idx.put(f"01J{{n:023d}}", f"m{{n:06d}}", make_header(n, rng), make_body(rng, {body_kb}))
idx.db.close()
result = {{"count": {count}, "target_ulid": {target_ulid!r}}}
"""
    res = _run_probe(env, src_dir, snap, code)
    # Seed a small fake claude session and import it with acdbcc03.
    sfile = _claude_session_path(snap)
    sfile.parent.mkdir(parents=True, exist_ok=True)
    sfile.write_text(_claude_turn_lines(1, "initial seed turn"), encoding="utf-8")
    imp = _run_import_cli(env, src_dir, snap)
    imported_ulid = imp["stdout"].strip().removeprefix("agora:")
    if not imported_ulid:
        raise RuntimeError(f"seed import returned empty ulid: {imp}")
    _verify_import_state(env, src_dir, snap, count + 1, imported_ulid)
    align = _run_probe(
        env,
        src_dir,
        snap,
        """
idx = store.Index(p)
total = idx.db.execute("SELECT count(*) FROM sessions").fetchone()[0]
aligned = idx.db.execute(
    "SELECT count(*) FROM sessions s JOIN fts f ON s.rowid = f.rowid AND s.ulid = f.ulid"
).fetchone()[0]
idx.db.close()
assert aligned == total, f"rowid misalignment in snapshot: aligned={aligned} total={total}"
result = {"total": total, "aligned": aligned}
""",
    )
    db_path = snap / "cache" / "index.sqlite"
    res["index_bytes"] = db_path.stat().st_size
    res["imported_ulid"] = imported_ulid
    res["aligned_rows"] = align["aligned"]
    return res


def _stats(values: list[float]) -> dict:
    return {
        "median": round(statistics.median(values), 6),
        "min": round(min(values), 6),
        "max": round(max(values), 6),
    }


def _print_comparison_table(report: dict) -> None:
    print("\n=== Comparison Table (median seconds; fts_delete in ms) ===")
    items = [
        ("put_first", "put_first_second", "first_s"),
        ("put_first_fts", "put_first_second", "fts_delete_first_ms"),
        ("put_second", "put_first_second", "second_s"),
        ("put_second_fts", "put_first_second", "fts_delete_second_ms"),
        ("drop", "drop", "op_s"),
        ("by_source", "by_source", "op_s"),
        ("import", "import", "op_s"),
        ("mismatch_1st", "mismatch_put_twice", "first_s"),
        ("mismatch_1st_fts", "mismatch_put_twice", "fts_delete_first_ms"),
        ("mismatch_2nd", "mismatch_put_twice", "second_s"),
        ("mismatch_2nd_fts", "mismatch_put_twice", "fts_delete_second_ms"),
    ]
    print(f"{'item':<18} {'mode':<6} {'acdbcc03':>12} {'80f192f3':>12} {'head':>12}")
    print("-" * 64)
    for item_label, base_key, field in items:
        for mode in ("cold", "warm"):
            vals = []
            for ref in REFS:
                entry = report["results"].get(ref, {}).get(f"{base_key}_{mode}")
                if entry and field in entry:
                    flag = "*" if entry.get("invalid") else ""
                    vals.append(f"{entry[field]['median']:.6f}{flag}")
                else:
                    vals.append("n/a")
            print(f"{item_label:<18} {mode:<6} {vals[0]:>12} {vals[1]:>12} {vals[2]:>12}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=5400)
    ap.add_argument("--body-kb", type=int, default=100)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--seed", type=int, default=1027)
    ap.add_argument("--min-disk-gb", type=float, default=20.0)
    ap.add_argument("--min-mem-gb", type=float, default=8.0)
    args = ap.parse_args()

    work = Path(tempfile.mkdtemp(prefix="agora-1027-"))
    try:
        _check_src_clean()
        _check_resources(work, args.min_disk_gb, args.min_mem_gb)
        fake_rclone_sh = _write_fake_rclone_wrapper(work)
        ref_shas = {ref: _resolve_sha(ref) for ref in REFS}
        srcs = {ref: _extract_ref(ref, work / "refs") for ref in REFS}
        snap = work / "snapshot"
        built = _build_snapshot(snap, srcs["acdbcc03"], fake_rclone_sh, args.count, args.body_kb, args.seed)
        target_ulid = built["target_ulid"]
        target_sid = f"ses-{args.count // 2:06d}"
        imported_ulid = built["imported_ulid"]
        index_gb = built["index_bytes"] / (1024 ** 3)
        size_in_range = (2.5 <= index_gb <= 3.0) if (args.count == 5400 and args.body_kb == 100) else True
        if args.count == 5400 and args.body_kb == 100 and not size_in_range:
            _log(f"WARNING: index size {index_gb:.2f} GB is outside target range 2.5-3.0 GB")

        report: dict = {
            "count": args.count,
            "body_kb": args.body_kb,
            "runs": args.runs,
            "refs": ref_shas,
            "aligned_rows": built["aligned_rows"],
            "cold_min_read_bytes": COLD_MIN_READ_BYTES,
            "index_bytes": built["index_bytes"],
            "index_mb": round(built["index_bytes"] / (1024 ** 2), 2),
            "index_size_in_range": size_in_range,
            "results": {ref: {} for ref in REFS},
        }

        pg = work / "pg"
        ops = {
            "put_first_second": f"""
from agora import stage_timing
idx = store.Index(p)
h = {{"title": "Updated", "agora": {{"source": {{"agent": "claude", "session_id": {target_sid!r}}}}}}}
with stage_timing.reporting(True):
    t1 = time.perf_counter()
    idx.put({target_ulid!r}, "m-upd-1", h, "updated body one " * 100)
    t2 = time.perf_counter()
    idx.put({target_ulid!r}, "m-upd-2", h, "updated body two " * 100)
    t3 = time.perf_counter()
idx.db.close()
result = {{"put_first_s": t2 - t1, "put_second_s": t3 - t2}}
""",
            "drop": f"""
idx = store.Index(p)
t1 = time.perf_counter()
idx.drop({target_ulid!r})
t2 = time.perf_counter()
idx.db.close()
result = {{"op_s": t2 - t1}}
""",
            "by_source": f"""
idx = store.Index(p)
t1 = time.perf_counter()
found = idx.by_source("claude", {target_sid!r})
t2 = time.perf_counter()
idx.db.close()
result = {{"op_s": t2 - t1, "found": found}}
""",
            "mismatch_put_twice": f"""
from agora import stage_timing
idx = store.Index(p)
idx.db.execute("UPDATE sessions SET rowid = 99999999 WHERE ulid=?", ({target_ulid!r},))
idx.db.commit()
h = {{"title": "Mismatch", "agora": {{"source": {{"agent": "claude", "session_id": {target_sid!r}}}}}}}
with stage_timing.reporting(True):
    t1 = time.perf_counter()
    idx.put({target_ulid!r}, "m-mis-1", h, "mismatch body one " * 100)
    t2 = time.perf_counter()
    idx.put({target_ulid!r}, "m-mis-2", h, "mismatch body two " * 100)
    t3 = time.perf_counter()
idx.db.close()
result = {{"put_first_s": t2 - t1, "put_second_s": t3 - t2}}
""",
        }

        for op_name in ("put_first_second", "drop", "by_source", "import", "mismatch_put_twice"):
            active_refs = ("head",) if op_name == "mismatch_put_twice" else REFS
            for mode in ("cold", "warm"):
                _log(f"running op={op_name} mode={mode} ({args.runs} runs x {len(active_refs)} refs interleaved)")
                acc = {
                    ref: {
                        "times_1": [], "times_2": [], "reads": [],
                        "fts_1": [], "fts_2": [], "stages": {}, "invalid_runs": 0,
                    }
                    for ref in active_refs
                }
                for run_idx in range(args.runs):
                    shift = run_idx % len(active_refs)
                    order = active_refs[shift:] + active_refs[:shift]
                    for ref in order:
                        _restore_snapshot(snap, pg)
                        env = _isolated_env(pg, srcs[ref], fake_rclone_sh)
                        slot = acc[ref]
                        if op_name == "import":
                            sfile = _claude_session_path(pg)
                            with open(sfile, "a", encoding="utf-8") as f:
                                f.write(_claude_turn_lines(run_idx + 2, f"update turn {run_idx + 2}"))
                            if mode == "cold":
                                _drop_page_cache(pg)
                            else:
                                _warm_index(pg)
                            r = _run_import_cli(env, srcs[ref], pg)
                            _verify_import_state(env, srcs[ref], pg, args.count + 1, imported_ulid)
                            if "fts_delete" not in r["stages"]:
                                raise RuntimeError(f"import did not trigger fts_delete: {r['stages']}")
                            slot["times_1"].append(r["elapsed_s"])
                            slot["reads"].append(float(r["ru_inblock"]))
                            if mode == "cold" and r["ru_inblock"] * 512 < COLD_MIN_READ_BYTES:
                                slot["invalid_runs"] += 1
                            for st_name, st_vals in r["stages"].items():
                                slot["stages"].setdefault(st_name, []).extend(st_vals)
                        else:
                            if mode == "cold":
                                _drop_page_cache(pg)
                            else:
                                _warm_index(pg)
                            r = _run_probe(env, srcs[ref], pg, ops[op_name])
                            slot["reads"].append(float(r["read_bytes"]))
                            if mode == "cold" and r["read_bytes"] < COLD_MIN_READ_BYTES:
                                slot["invalid_runs"] += 1
                            if "put_first_s" in r:
                                slot["times_1"].append(r["put_first_s"])
                                slot["times_2"].append(r["put_second_s"])
                                fts_vals = _parse_stages(r["stderr"]).get("fts_delete", [])
                                if len(fts_vals) >= 1:
                                    slot["fts_1"].append(fts_vals[0])
                                if len(fts_vals) >= 2:
                                    slot["fts_2"].append(fts_vals[1])
                            else:
                                slot["times_1"].append(r["op_s"])
                read_key = "ru_inblock" if op_name == "import" else "read_bytes"
                for ref in active_refs:
                    slot = acc[ref]
                    entry: dict = {read_key: _stats(slot["reads"])}
                    if slot["invalid_runs"]:
                        entry["invalid"] = True
                        entry["invalid_runs"] = slot["invalid_runs"]
                    if slot["times_2"]:
                        entry["first_s"] = _stats(slot["times_1"])
                        entry["second_s"] = _stats(slot["times_2"])
                        if slot["fts_1"]:
                            entry["fts_delete_first_ms"] = _stats(slot["fts_1"])
                        if slot["fts_2"]:
                            entry["fts_delete_second_ms"] = _stats(slot["fts_2"])
                    else:
                        entry["op_s"] = _stats(slot["times_1"])
                    if slot["stages"]:
                        entry["stages_ms"] = {k: _stats(v) for k, v in sorted(slot["stages"].items())}
                    report["results"][ref][f"{op_name}_{mode}"] = entry

        print(json.dumps(report, indent=2, ensure_ascii=False))
        _print_comparison_table(report)
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
