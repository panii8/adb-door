"""Cable tests, no phone: a fake adb answers what the real one would.

What is protected: data travels through standard input and the command line only
carries a UUID. If that breaks, a note with quotes becomes a shell command on the
phone, or a big request stops fitting.
"""

from __future__ import annotations

import json
import subprocess
import uuid

import pytest

from adb_door.cable import PROTOCOL_VERSION, Cable, CableError

AUTHORITY = "com.example.myapp.door"


class FakeAdb:
    def __init__(self, out: bytes = b"", err: bytes = b"", code: int = 0, raises: Exception | None = None):
        self.out, self.err, self.code, self.raises = out, err, code, raises
        self.calls: list[tuple[list[str], bytes, float]] = []

    def __call__(self, args: list[str], stdin: bytes, timeout: float) -> subprocess.CompletedProcess[bytes]:
        self.calls.append((args, stdin, timeout))
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(args, self.code, self.out, self.err)


def json_bytes(**fields: object) -> bytes:
    return json.dumps(fields).encode()


def cable(adb: FakeAdb | None = None, **kw: object) -> Cable:
    return Cable(authority=AUTHORITY, adb="adb", runner=adb or FakeAdb(), **kw)  # type: ignore[arg-type]


def test_the_command_only_carries_the_identifier() -> None:
    ident = str(uuid.uuid4())
    command = cable(serial="SERIAL123").command(ident)
    assert command[:5] == ["adb", "-s", "SERIAL123", "shell", "-T"]
    assert command[5] == (
        f"content write --uri content://{AUTHORITY}/request/{ident}"
        f" && content read --uri content://{AUTHORITY}/response/{ident}"
    )
    assert len(command) == 6


def test_the_command_accepts_nothing_that_is_not_a_uuid() -> None:
    with pytest.raises(ValueError):
        cable().command("x && reboot")


def test_data_travels_on_stdin_not_on_the_command_line() -> None:
    adb = FakeAdb(out=json_bytes(door="ok", result={"ok": True}))
    args = {"title": "Dinner' && reboot; echo \""}

    cable(adb).call("session-1234", "create_event", args)

    command, stdin, _ = adb.calls[0]
    assert "Dinner" not in " ".join(command)
    assert json.loads(stdin) == {
        "version": PROTOCOL_VERSION,
        "method": "call",
        "session": "session-1234",
        "tool": "create_event",
        "args": args,
    }


def test_a_request_bigger_than_the_windows_command_line_fits() -> None:
    adb = FakeAdb(out=json_bytes(door="ok", result={"ok": True}))
    ops = [{"title": "x" * 200} for _ in range(400)]

    cable(adb).call("session-1234", "apply", {"ops": ops})

    command, stdin, _ = adb.calls[0]
    assert len(stdin) > 32_767
    assert len(" ".join(command)) < 300


def test_returns_what_the_tool_says() -> None:
    adb = FakeAdb(out=json_bytes(door="ok", result={"ok": True, "state": "applied"}))
    assert cable(adb).call("s-12345678", "look", {}) == {"ok": True, "state": "applied"}


def test_declarations_arrive_over_the_cable() -> None:
    adb = FakeAdb(out=json_bytes(door="ok", declarations=[{"name": "look"}, "garbage"]))
    assert cable(adb).declarations() == [{"name": "look"}]
    assert json.loads(adb.calls[0][1]) == {"version": PROTOCOL_VERSION, "method": "declarations"}


@pytest.mark.parametrize(
    ("adb", "phrase"),
    [
        (FakeAdb(out=json_bytes(door="error", error="Unknown tool")), "Unknown tool"),
        (FakeAdb(code=1, err=b"adb: no devices/emulators found"), "No phone is connected"),
        (FakeAdb(code=1, err=b"adb: device unauthorized."), "has not authorized"),
        (FakeAdb(err=b"IllegalArgumentException: Unknown authority"), "has no door"),
        (FakeAdb(err=b"java.lang.SecurityException: Permission Denial"), "Android rejected"),
        (FakeAdb(out=b"<html>"), "not JSON"),
        (FakeAdb(raises=subprocess.TimeoutExpired(["adb"], 90)), "check the state before repeating"),
        (FakeAdb(raises=FileNotFoundError()), "adb not found"),
    ],
)
def test_every_failure_says_how_to_fix_it(adb: FakeAdb, phrase: str) -> None:
    with pytest.raises(CableError, match=phrase):
        cable(adb).call("s-12345678", "look", {})


def test_from_env_requires_an_authority(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ADB_DOOR_AUTHORITY", raising=False)
    with pytest.raises(ValueError, match="ADB_DOOR_AUTHORITY"):
        Cable.from_env()


def test_from_env_reads_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADB_DOOR_AUTHORITY", AUTHORITY)
    monkeypatch.setenv("ADB_DOOR_SERIAL", "ABC")
    monkeypatch.setenv("ADB_DOOR_NAME", "My App")
    monkeypatch.setenv("ADB_DOOR_ADB", "/opt/adb")
    c = Cable.from_env()
    assert (c.authority, c.serial, c.name, c.adb) == (AUTHORITY, "ABC", "My App", "/opt/adb")
