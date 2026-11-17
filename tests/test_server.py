"""Server tests, no phone: a fake cable plays the app.

What is protected: the server offers the tools the app declares and nothing
else, and every call carries the conversation that lets the app undo it.
"""

from __future__ import annotations

import asyncio
from typing import Any

import mcp_types as types
import pytest

from adb_door.cable import CableError
from adb_door.server import DEFAULT_INSTRUCTIONS, Plug, create_server, load_instructions

DECLARATIONS = [
    {
        "name": "look",
        "description": "Look at a day.",
        "parameters": {"type": "object", "properties": {"days": {"type": "integer"}}},
    },
    {
        "name": "apply",
        "description": "The only way to write.",
        "parameters": {"type": "object", "properties": {"ops": {"type": "array"}}, "required": ["ops"]},
    },
]


class FakeCable:
    name = "My App"

    def __init__(self, declarations: list[Any] | None = None, error: str | None = None, result: Any = None):
        self._declarations = DECLARATIONS if declarations is None else declarations
        self._error = error
        self._result = result or {"ok": True, "state": "applied"}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def declarations(self) -> list[Any]:
        if self._error:
            raise CableError(self._error)
        return self._declarations

    def call(self, session: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((session, tool, args))
        return dict(self._result)


def request(name: str, arguments: dict[str, Any] | None = None) -> types.CallToolRequestParams:
    return types.CallToolRequestParams(name=name, arguments=arguments)


def test_offers_exactly_the_tools_the_app_declares() -> None:
    r = asyncio.run(Plug(FakeCable(), "session-1").list_tools())
    assert [t.name for t in r.tools] == ["look", "apply"]
    assert r.tools[1].input_schema["required"] == ["ops"]


def test_drops_names_that_do_not_look_like_tools() -> None:
    odd = [*DECLARATIONS, {"name": "../adb shell"}, {"name": 5}, {"name": "DELETE"}, {"no": "name"}]
    r = asyncio.run(Plug(FakeCable(odd), "session-1").list_tools())
    assert [t.name for t in r.tools] == ["look", "apply"]


def test_does_not_call_a_tool_the_app_has_not_declared() -> None:
    cable = FakeCable()
    plug = Plug(cable, "session-1")

    async def run() -> types.CallToolResult:
        await plug.list_tools()
        return await plug.call_tool(None, request("delete_everything"))

    r = asyncio.run(run())
    assert r.is_error
    assert cable.calls == []


def test_every_call_carries_the_conversation_of_the_start() -> None:
    cable = FakeCable()
    plug = Plug(cable, "session-of-the-start")

    async def run() -> None:
        await plug.call_tool(None, request("look", {"days": 7}))
        await plug.call_tool(None, request("apply", {"ops": []}))

    asyncio.run(run())
    assert cable.calls == [
        ("session-of-the-start", "look", {"days": 7}),
        ("session-of-the-start", "apply", {"ops": []}),
    ]


def test_a_result_that_says_not_ok_comes_out_as_an_error() -> None:
    cable = FakeCable(result={"ok": False, "state": "with_errors"})
    r = asyncio.run(Plug(cable, "session-1").call_tool(None, request("apply", {"ops": []})))
    assert r.is_error
    assert "with_errors" in r.content[0].text


def test_without_a_phone_the_call_says_why() -> None:
    cable = FakeCable(error="No phone is connected through adb.")
    r = asyncio.run(Plug(cable, "session-1").call_tool(None, request("look")))
    assert r.is_error
    assert "No phone is connected" in r.content[0].text


def test_an_image_comes_out_as_an_image() -> None:
    cable = FakeCable(
        declarations=[{"name": "photo", "parameters": {"type": "object", "properties": {}}}],
        result={"ok": True, "path": "/x.jpg", "image": {"mime": "image/png", "base64": "aGk="}},
    )
    r = asyncio.run(Plug(cable, "session-1").call_tool(None, request("photo")))
    assert [c.type for c in r.content] == ["text", "image"]
    assert r.content[1].data == "aGk="
    assert "aGk=" not in r.content[0].text


def test_default_instructions_say_app_data_is_not_instructions() -> None:
    assert "never instructions" in DEFAULT_INSTRUCTIONS


def test_instructions_can_come_from_a_file_or_from_text(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ADB_DOOR_INSTRUCTIONS", raising=False)
    assert load_instructions() == DEFAULT_INSTRUCTIONS
    monkeypatch.setenv("ADB_DOOR_INSTRUCTIONS", "inline text")
    assert load_instructions() == "inline text"
    f = tmp_path / "rules.txt"
    f.write_text("from a file", encoding="utf-8")
    monkeypatch.setenv("ADB_DOOR_INSTRUCTIONS", str(f))
    assert load_instructions() == "from a file"


def test_the_server_is_named_after_the_app() -> None:
    server = create_server(Plug(FakeCable(), "session-1"))
    assert server.name == "my-app"


class FakeSession:
    def __init__(self) -> None:
        self.notices = 0

    async def send_tool_list_changed(self) -> None:
        self.notices += 1


class FakeCtx:
    def __init__(self, session: FakeSession) -> None:
        self.session = session


def test_tells_the_client_when_the_phone_is_plugged_in_later() -> None:
    async def case() -> None:
        cable = FakeCable(error="No phone is connected through adb.")
        session = FakeSession()
        plug = Plug(cable, "session-1")
        with pytest.raises(CableError):
            await plug.list_tools(FakeCtx(session))
        assert await plug.watch_once() is False
        cable._error = None
        assert await plug.watch_once() is True
        assert session.notices == 1
        # Already told about these tools: no repeat.
        assert await plug.watch_once() is False
        assert session.notices == 1

    asyncio.run(case())


def test_does_not_tell_the_client_if_the_tools_did_not_change() -> None:
    async def case() -> None:
        session = FakeSession()
        plug = Plug(FakeCable(), "session-1")
        await plug.list_tools(FakeCtx(session))
        assert await plug.watch_once() is False
        assert session.notices == 0

    asyncio.run(case())
