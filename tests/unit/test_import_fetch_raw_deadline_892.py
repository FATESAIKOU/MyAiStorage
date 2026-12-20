import _guard  # noqa: F401

import shutil

import pytest

from agora import cli, deadline, store
from test_agent_codex import SID, document, lab, rollout, run  # noqa: F401


def tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()} if root.exists() else {}


@pytest.mark.parametrize('duration,expected', [(2.0, 11), (0.5, 0)])
def test_reimport_raw_download_deadline(rollout, lab, capsys, monkeypatch, tmp_path, duration, expected):
    monkeypatch.setenv('AGORA_UPLOAD', 'inline')
    args = ('import', 'session', '--agent', 'codex', '--external-session-id', SID)
    code, aid, err = run(capsys, *args)
    assert code == 0, err
    paths = store.Paths.from_env()
    ulid = aid.split(':')[1]
    old = document(aid)[0]
    (paths.mirror / ulid / store.raw_name(old['agora']['raw'])).unlink()
    rollout.write_bytes(rollout.read_bytes() + b'{"type":"future_event","payload":{}}\n')
    before = [tree(root) for root in (paths.mirror, paths.outbox, tmp_path / 'remote')]
    clock = [0.0]
    calls = []
    monkeypatch.setattr(cli, '_remote_deadline', lambda: deadline.Deadline(1, clock=lambda: clock[0]))

    def download(self, session, names, dest):
        calls.append(session)
        clock[0] += duration
        self.check_deadline('download')
        for name in names:
            shutil.copyfile(tmp_path / 'remote' / 'agora' / 'sessions' / session / name, dest / name)

    monkeypatch.setattr(store.Drive, 'download_segments', download)
    code, out, err = run(capsys, *args)
    assert calls == [ulid]
    assert code == expected, err
    assert '舊 raw 讀不到' not in err
    if expected == 11:
        assert out == ''
        assert f'agora-deadline presync agora:{ulid}' in err
        assert [tree(root) for root in (paths.mirror, paths.outbox, tmp_path / 'remote')] == before
    else:
        assert out == aid
        assert document(aid)[0]['agora']['raw']['md5'] != old['agora']['raw']['md5']
