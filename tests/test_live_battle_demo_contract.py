"""ROM-free lifecycle and ownership contracts for the live battle demo."""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "live_battle_demo.py"
_SPEC = importlib.util.spec_from_file_location("live_battle_demo_contract", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
demo = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = demo
_SPEC.loader.exec_module(demo)


class _FakeSymbols:
    _ADDRS: ClassVar[dict[str, int]] = {
        "hSerialConnectionStatus": 0xFFAA,
        "wPartyMon1HP": 0xD16C,
    }

    def addr_of(self, symbol: str) -> int:
        return self._ADDRS.get(symbol, 0xC000)


class _FakeSession:
    def __init__(
        self,
        *,
        events: list[str] | None = None,
        close_error: BaseException | None = None,
        map_id: int = 0x25,
    ) -> None:
        self.symbols = _FakeSymbols()
        self._pyboy = SimpleNamespace(memory={0xFFAA: 0x02, 0xD16C: 0x00, 0xD16D: 0x20})
        self.events = events if events is not None else []
        self.close_error = close_error
        self.map_id = map_id
        self.presses: list[tuple[str, int]] = []

    def press(self, button: str, *, duration: int = 1) -> None:
        self.presses.append((button, duration))

    def step(self, *_args, **_kwargs) -> None:
        raise AssertionError("attached sessions must be stepped through the pair owner")

    def close(self) -> None:
        self.events.append("close")
        if self.close_error is not None:
            raise self.close_error

    def read_game_state(self):
        return SimpleNamespace(
            overworld=SimpleNamespace(map_id=self.map_id, x=0, y=0),
        )


class _FakeLink:
    def __init__(
        self,
        *,
        events: list[str] | None = None,
        attach_errors: list[BaseException | None] | None = None,
        detach_error: BaseException | None = None,
        on_step=None,
    ) -> None:
        self.events = events if events is not None else []
        self.attached: list[object] = []
        self.steps: list[int] = []
        self.attach_errors = list(attach_errors or [])
        self.detach_error = detach_error
        self.on_step = on_step

    def attach(self, pyboy: object) -> None:
        self.events.append("attach")
        if self.attach_errors:
            err = self.attach_errors.pop(0)
            if err is not None:
                raise err
        self.attached.append(pyboy)

    def step_interleaved(self, frames: int) -> None:
        assert frames > 0
        self.steps.append(frames)
        self.events.append(f"step_interleaved:{frames}")
        if self.on_step is not None:
            self.on_step(frames, self.steps)

    def detach_all(self) -> None:
        self.events.append("detach_all")
        if self.detach_error is not None:
            raise self.detach_error


def _install_demo_doubles(
    monkeypatch,
    tmp_path: Path,
    *,
    a: _FakeSession,
    b: _FakeSession,
    link: _FakeLink,
    counters_holder: dict[str, dict[str, list[int]]],
):
    import live_trade_demo

    import pokered_harness.link.pyboy_link_session as pls_mod

    monkeypatch.setattr(live_trade_demo, "_assert_fixtures_available", lambda _v: None)

    class _FakeShooter:
        def __init__(self, _outdir: Path) -> None:
            self.tags: list[str] = []

        def shoot_pair(self, _a, _b, tag: str) -> list[Path]:
            self.tags.append(tag)
            return []

    def _fake_install(sess, sym: str, bucket: list[int], idx: int) -> None:
        del sess, idx
        counters_holder[sym] = bucket

    monkeypatch.setattr(live_trade_demo, "Shooter", _FakeShooter)
    monkeypatch.setattr(live_trade_demo, "_install_hook_counter", _fake_install)
    monkeypatch.setattr(demo, "_open_battle_sessions", lambda *_args, **_kwargs: (a, b))
    monkeypatch.setattr(
        pls_mod.PyBoyLinkSession,
        "local",
        classmethod(lambda _cls, **_kwargs: link),
    )


def test_battle_demo_has_no_direct_attached_session_step_calls() -> None:
    tree = ast.parse(_SCRIPT.read_text(encoding="utf-8"), filename=str(_SCRIPT))
    direct_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "step"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in {"a", "b"}
    ]
    assert not direct_calls


def test_battle_demo_main_uses_paired_progression_and_detaches_on_exit(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.syspath_prepend(str(_SCRIPT.parent))
    events: list[str] = []
    a = _FakeSession(events=events)
    b = _FakeSession(events=events)
    counters_holder: dict[str, dict[str, list[int]]] = {}

    def _on_step(_frames: int, steps: list[int]) -> None:
        n = len(steps)
        if n == 1:
            counters_holder["LinkMenu"][0] = 1
            counters_holder["LinkMenu"][1] = 1
        elif n == 6:
            a.map_id = demo.COLOSSEUM_MAP_ID
            b.map_id = demo.COLOSSEUM_MAP_ID
        elif n == 7:
            counters_holder["CableClub_DoBattleOrTrade"][0] = 1
            counters_holder["CableClub_DoBattleOrTrade"][1] = 1
        elif n == 8:
            counters_holder["PlayerCalcMoveDamage"][0] = 1
            counters_holder["PlayerCalcMoveDamage"][1] = 1

    link = _FakeLink(events=events, on_step=_on_step)
    _install_demo_doubles(
        monkeypatch, tmp_path, a=a, b=b, link=link, counters_holder=counters_holder
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["live_battle_demo.py", "--outdir", str(tmp_path), "--view", "--hold-after-s", "2"],
    )

    rc = demo.main()

    assert rc == 0
    assert link.steps[-1] == 120
    assert events.index("detach_all") < events.index("close")
    assert events.count("close") == 2


def test_battle_demo_skips_zero_frame_hold_and_detaches_on_attach_failure(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.syspath_prepend(str(_SCRIPT.parent))
    events: list[str] = []
    a = _FakeSession(events=events)
    b = _FakeSession(events=events)
    attach_boom = RuntimeError("second attach failed")
    link = _FakeLink(events=events, attach_errors=[None, attach_boom])
    counters_holder: dict[str, dict[str, list[int]]] = {}
    _install_demo_doubles(
        monkeypatch, tmp_path, a=a, b=b, link=link, counters_holder=counters_holder
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["live_battle_demo.py", "--outdir", str(tmp_path), "--view", "--hold-after-s", "0"],
    )

    with pytest.raises(RuntimeError, match="second attach failed"):
        demo.main()

    assert events == ["attach", "attach", "detach_all", "close", "close"]


def test_cleanup_pair_continues_after_detach_and_base_exception(capsys) -> None:
    events: list[str] = []
    a = _FakeSession(events=events, close_error=RuntimeError("close A failed"))
    b = _FakeSession(events=events)
    link = _FakeLink(events=events, detach_error=RuntimeError("detach failed"))
    interrupt = KeyboardInterrupt("ctrl-c")

    with pytest.raises(ExceptionGroup) as raised:
        demo._cleanup_pair(link, ("A", a), ("B", b), active_error=interrupt)

    assert events == ["detach_all", "close", "close"]
    assert raised.value.__cause__ is interrupt
    assert len(raised.value.exceptions) == 2
    assert "pair link" in str(raised.value.exceptions[0].__notes__)
    assert "session A" in str(raised.value.exceptions[1].__notes__)
    assert "diagnostic cleanup" in capsys.readouterr().err
