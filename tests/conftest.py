import pytest


@pytest.fixture
def systemd_state(tmp_path, monkeypatch):
    executable = tmp_path / "systemctl"
    executable.write_text(
        '#!/bin/sh\n[ "$1" = show ] || exit 2\ncat "$FAKE_SYSTEMD_STATE"\n',
        encoding="utf-8",
    )
    executable.chmod(0o755)
    path = tmp_path / "systemd-state"
    monkeypatch.setenv("FAKE_SYSTEMD_STATE", str(path))
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    return path
