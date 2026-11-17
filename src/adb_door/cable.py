"""The cable: the only way this server talks to the phone.

A request is a JSON document written to the standard input of `content write`;
the response is another JSON document read from `content read`. Both run inside
a single `adb shell -T`, and the only thing on the command line is a freshly
generated UUID. No data from the conversation ever travels through the command
line, so there is nothing to escape and no length limit to hit.

Why not pass the JSON as an argument: Windows cuts a command line at 32,767
characters (60,000 fail with the stock adb), and a realistic request can be
larger than that before it is even encoded.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = 1
"""Version of the wire contract. The app refuses a request that does not match."""

TIMEOUT_S = 90
"""The app waits up to 60 s for its own engine. The rest is cold start and USB."""

Runner = Callable[[list[str], bytes, float], "subprocess.CompletedProcess[bytes]"]


class CableError(Exception):
    """The phone could not be reached, or the door said the request is not valid."""


def find_adb() -> str:
    """`ADB_DOOR_ADB`, then `adb` on PATH, then the Android SDK's platform-tools."""
    explicit = os.environ.get("ADB_DOOR_ADB")
    if explicit:
        return explicit
    on_path = shutil.which("adb")
    if on_path:
        return on_path
    exe = "adb.exe" if os.name == "nt" else "adb"
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        root = os.environ.get(var)
        if root and (Path(root) / "platform-tools" / exe).is_file():
            return str(Path(root) / "platform-tools" / exe)
    return "adb"


def _run(args: list[str], stdin: bytes, timeout: float) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(args, input=stdin, capture_output=True, timeout=timeout, check=False)


@dataclass
class Cable:
    authority: str
    """The ContentProvider authority declared in the app's manifest."""
    adb: str = "adb"
    serial: str | None = None
    name: str = ""
    """Human name of the app, used in error messages. Defaults to the authority."""
    runner: Runner = field(default=_run, repr=False)

    def __post_init__(self) -> None:
        if not self.authority:
            raise ValueError("authority is required")
        if not self.name:
            self.name = self.authority

    @classmethod
    def from_env(cls) -> Cable:
        """`ADB_DOOR_AUTHORITY` (required), `ADB_DOOR_NAME`, `ADB_DOOR_ADB`, `ADB_DOOR_SERIAL`."""
        authority = (os.environ.get("ADB_DOOR_AUTHORITY") or "").strip()
        if not authority:
            raise ValueError(
                "Set ADB_DOOR_AUTHORITY to the authority of the app's door, "
                "for example com.example.myapp.door."
            )
        return cls(
            authority=authority,
            adb=find_adb(),
            serial=os.environ.get("ADB_DOOR_SERIAL") or None,
            name=os.environ.get("ADB_DOOR_NAME") or "",
        )

    def command(self, request_id: str) -> list[str]:
        """The whole command. The only thing that changes between calls is the UUID."""
        # Raises ValueError if it is not shaped like a UUID: nothing else gets in.
        request_id = str(uuid.UUID(request_id))
        remote = (
            f"content write --uri content://{self.authority}/request/{request_id}"
            f" && content read --uri content://{self.authority}/response/{request_id}"
        )
        base = [self.adb, "-s", self.serial] if self.serial else [self.adb]
        return [*base, "shell", "-T", remote]

    def ask(self, request: dict[str, Any]) -> dict[str, Any]:
        """Send one request and return the door's response, already checked."""
        request_id = str(uuid.uuid4())
        body = json.dumps({"version": PROTOCOL_VERSION, **request}, ensure_ascii=False).encode("utf-8")
        try:
            r = self.runner(self.command(request_id), body, TIMEOUT_S)
        except FileNotFoundError as e:
            raise CableError(f"adb not found at {self.adb}. Set ADB_DOOR_ADB.") from e
        except subprocess.TimeoutExpired as e:
            raise CableError(
                f"{self.name} did not answer in {TIMEOUT_S} s. The call may still have been "
                "applied: check the state before repeating it."
            ) from e

        out = r.stdout.decode("utf-8", errors="replace").strip()
        err = r.stderr.decode("utf-8", errors="replace").strip()
        # `content` can exit with code 0 after failing, so an empty output counts
        # as a failure even when adb says everything went fine.
        if r.returncode != 0 or not out:
            raise CableError(_explain(r.returncode, err or out, self.name))
        try:
            response = json.loads(out)
        except json.JSONDecodeError as e:
            raise CableError(f"{self.name} answered something that is not JSON: {out[:300]}") from e
        if not isinstance(response, dict):
            raise CableError(f"{self.name} answered JSON that is not an object.")
        if response.get("door") != "ok":
            raise CableError(f"The door of {self.name} says: {response.get('error', response)}")
        return response

    def declarations(self) -> list[dict[str, Any]]:
        """The tools as the app declares them. This server keeps no copy."""
        declared = self.ask({"method": "declarations"}).get("declarations")
        if not isinstance(declared, list):
            raise CableError(f"{self.name} did not send its tools.")
        return [d for d in declared if isinstance(d, dict)]

    def call(self, session: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """Use one of the app's tools inside a conversation and return what it says."""
        result = self.ask({"method": "call", "session": session, "tool": tool, "args": args}).get("result")
        if not isinstance(result, dict):
            raise CableError(f"{self.name} answered without a result.")
        return result


def _explain(code: int, text: str, app: str) -> str:
    """The adb failures you actually meet, worded so they can be fixed."""
    t = text.lower()
    if "no devices" in t or "device not found" in t or ("not found" in t and "device" in t):
        return "No phone is connected through adb. Plug it in and accept USB debugging."
    if "more than one device" in t:
        return "More than one phone is connected. Pick one with ADB_DOOR_SERIAL."
    if "unauthorized" in t:
        return "The phone has not authorized this computer. Accept the debugging prompt on its screen."
    if "unknown authority" in t or "could not find provider" in t:
        return f"The {app} app on the phone has no door with this authority. Install a build that has one."
    if "securityexception" in t:
        return f"Android rejected the call: {text[:300]}"
    return f"adb failed (code {code}): {text[:500]}"
