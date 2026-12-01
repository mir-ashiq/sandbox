"""Acceptance of SBX-085: adapter base class, lamp example and template."""

from __future__ import annotations

import importlib.util
import json
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from openmind_protocol import Command, CommandName, Event, Message, Status, encode, topic_of, topics

from openmind_sandbox.adapters import Adapter
from openmind_sandbox.adapters.examples.fake_lamp import FakeLampServer
from openmind_sandbox.adapters.examples.lamp import LampAdapter


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Recorder(Adapter):
    def __init__(
        self,
        clock: Clock,
        allow_action: bool = False,
        confirm: bool = False,
        heartbeat_timeout_s: float = 2.0,
    ) -> None:
        self.sent: list[Message] = []
        super().__init__(
            "recorder",
            clock=clock,
            publish=self.sent.append,
            confirm_action=confirm,
            heartbeat_timeout_s=heartbeat_timeout_s,
        )
        self.armed_calls = 0
        self.commands: list[tuple[str, float]] = []
        self.stops = 0
        self.allow_action = allow_action

    def on_command(self, command: str, confidence: float) -> None:
        self.commands.append((command, confidence))

    def stop(self) -> None:
        self.stops += 1

    def context_allows_action(self) -> bool:
        return self.allow_action

    def on_action_armed(self) -> None:
        self.armed_calls += 1


class Feeder:
    """Feeds an adapter like the broker would."""

    def __init__(self, adapter: Adapter, clock: Clock) -> None:
        self.adapter, self.clock, self.seq = adapter, clock, 0

    def status(self, state: str = "running") -> None:
        message = Status(state=state, model="test", user="P00")  # type: ignore[arg-type]
        self.adapter.handle_message(topic_of(message), encode(message))

    def command(self, name: CommandName, confidence: float = 0.95, seq: int | None = None) -> None:
        if seq is None:
            self.seq += 1
            seq = self.seq
        message = Command(command=name, confidence=confidence, user="P00", seq=seq)
        self.adapter.handle_message(topic_of(message), encode(message))


def kinds(adapter: Recorder) -> list[str]:
    return [m.kind for m in adapter.sent if isinstance(m, Event)]


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def adapter(clock: Clock) -> Recorder:
    return Recorder(clock)


@pytest.fixture
def feed(adapter: Recorder, clock: Clock) -> Feeder:
    return Feeder(adapter, clock)


def test_no_command_before_first_status(adapter: Recorder, feed: Feeder) -> None:
    feed.command("forward")
    assert adapter.commands == []
    feed.status()
    feed.command("forward")
    assert adapter.commands == [("forward", 0.95)]


def test_stop_at_start_once(adapter: Recorder) -> None:
    adapter.tick()
    adapter.tick()
    assert adapter.stops == 1
    assert adapter.stopped


def test_stop_on_heartbeat_loss_once(adapter: Recorder, feed: Feeder, clock: Clock) -> None:
    feed.status()
    feed.command("forward")
    adapter.tick()
    assert adapter.stops == 0
    clock.now += 1.9
    adapter.tick()
    assert adapter.stops == 0
    clock.now += 0.2
    for _ in range(5):
        adapter.tick()
    assert adapter.stops == 1
    feed.command("left")  # silent decoder: refused
    assert len(adapter.commands) == 1
    feed.status()
    feed.command("left", seq=10)
    assert len(adapter.commands) == 2
    clock.now += 3
    adapter.tick()
    assert adapter.stops == 2


def test_stop_when_decoder_not_running(adapter: Recorder, feed: Feeder) -> None:
    feed.status()
    feed.command("forward")
    feed.status("calibrating")
    feed.status("calibrating")
    assert adapter.stops == 1
    feed.command("forward")
    assert len(adapter.commands) == 1


def test_low_confidence_refused_but_rest_accepted(adapter: Recorder, feed: Feeder) -> None:
    feed.status()
    feed.command("forward", 0.5)
    assert adapter.commands == []
    feed.command("rest", 0.1)
    assert adapter.commands == [("rest", 0.1)]


def test_old_seq_refused(adapter: Recorder, feed: Feeder) -> None:
    feed.status()
    feed.command("forward", seq=5)
    feed.command("left", seq=5)
    feed.command("left", seq=4)
    feed.command("right", seq=6)
    assert [c for c, _ in adapter.commands] == ["forward", "right"]


def test_action_needs_context(adapter: Recorder, feed: Feeder) -> None:
    feed.status()
    feed.command("action")
    assert adapter.commands == []
    adapter.allow_action = True
    feed.command("action")
    assert adapter.commands == [("action", 0.95)]


@pytest.mark.parametrize("payload", [b"not json", b'{"v":1,"command":"fly"}'])
def test_invalid_message_stops_until_running_status(
    adapter: Recorder, feed: Feeder, payload: bytes
) -> None:
    # Stop, and refuse commands until a valid running status (the mock robot too).
    feed.status()
    feed.command("forward")
    assert not adapter.stopped
    adapter.handle_message(topics.COMMANDS, payload)
    assert adapter.stopped and adapter.stops == 1
    feed.command("forward")
    assert adapter.commands == [("forward", 0.95)]  # refused
    feed.status()
    feed.command("forward")
    assert adapter.commands == [("forward", 0.95), ("forward", 0.95)]
    assert not adapter.stopped


def test_invalid_message_cancels_an_armed_action(clock: Clock) -> None:
    adapter = Recorder(clock, allow_action=True, confirm=True)
    feed = Feeder(adapter, clock)
    feed.status()
    feed.command("action")
    assert adapter.action_armed
    adapter.handle_message(topics.STATUS, b"{}")
    assert not adapter.action_armed
    assert kinds(adapter)[-1] == "action_cancelled"
    assert adapter.sent[-1].data == {"reason": "invalid_message"}  # type: ignore[union-attr]


def test_message_on_another_topic_is_ignored(adapter: Recorder, feed: Feeder) -> None:
    feed.status()
    feed.command("forward")
    adapter.handle_message("other/topic", b"{}")  # not addressed to the object
    assert not adapter.stopped
    feed.command("forward")
    assert len(adapter.commands) == 2


def test_per_command_thresholds_override_the_default(clock: Clock) -> None:
    adapter = Recorder(clock)
    adapter.thresholds = {"forward": 0.9}
    feed = Feeder(adapter, clock)
    feed.status()
    feed.command("forward", confidence=0.85)  # below its own threshold
    feed.command("left", confidence=0.75)  # above min_confidence (0.7)
    feed.command("rest", confidence=0.1)  # no threshold
    assert adapter.commands == [("left", 0.75), ("rest", 0.1)]
    assert adapter.ignored_low_confidence == 1
    assert adapter.threshold("forward") == 0.9
    assert adapter.threshold("right") == 0.7
    assert adapter.threshold("rest") == 0.0


def test_shorter_heartbeat_timeout(clock: Clock) -> None:
    adapter = Recorder(clock, heartbeat_timeout_s=0.5)
    feed = Feeder(adapter, clock)
    feed.status()
    clock.now += 0.6
    assert not adapter.heartbeat_alive
    adapter.tick()
    assert adapter.stopped


@pytest.mark.parametrize("timeout", [0.0, 2.5])
def test_heartbeat_timeout_must_stay_within_the_protocol(clock: Clock, timeout: float) -> None:
    with pytest.raises(ValueError):
        Recorder(clock, heartbeat_timeout_s=timeout)


def test_fault_stops_until_running_status_with_its_reason(adapter: Recorder, feed: Feeder) -> None:
    feed.status()
    feed.command("forward")
    adapter.fault("disconnected")
    assert adapter.stopped and adapter.fault_reason == "disconnected"
    feed.command("forward")
    assert len(adapter.commands) == 1  # refused
    feed.status()
    assert adapter.fault_reason is None
    feed.command("forward")
    assert len(adapter.commands) == 2


def test_receive_decoded_messages_and_decoder_state(adapter: Recorder, clock: Clock) -> None:
    assert adapter.decoder_state is None
    adapter.receive(Status(state="running", model="test", user="P00"))
    adapter.receive(Command(command="left", confidence=0.9, user="P00", seq=1))
    assert adapter.commands == [("left", 0.9)]
    adapter.receive(Status(state="degraded", model="test", user="P00"))
    assert adapter.decoder_state == "degraded" and adapter.stopped


def test_failing_hook_stops_object(clock: Clock) -> None:
    class Broken(Recorder):
        def on_command(self, command: str, confidence: float) -> None:
            raise RuntimeError("boom")

    broken = Broken(clock)
    feeder = Feeder(broken, clock)
    feeder.status()
    feeder.command("forward")
    assert broken.stops == 1


def test_events_published(adapter: Recorder) -> None:
    adapter.emit_event("state", {"on": True})
    (event,) = adapter.sent
    assert isinstance(event, Event)
    assert (event.object, event.kind, event.data) == ("recorder", "state", {"on": True})


# --- lamp ---------------------------------------------------------------------------


@pytest.fixture
def lamp_server() -> Iterator[FakeLampServer]:
    server = FakeLampServer(port=0)
    server.quiet = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def test_lamp_toggle_and_dim(lamp_server: FakeLampServer, clock: Clock) -> None:
    sent: list[Message] = []
    lamp = LampAdapter(f"http://127.0.0.1:{lamp_server.port}", clock=clock, publish=sent.append)
    feeder = Feeder(lamp, clock)
    feeder.status()
    feeder.command("action")
    assert lamp_server.light["on"] is True
    feeder.command("left")
    assert lamp_server.light["brightness"] == 40
    feeder.command("right")
    feeder.command("right")
    assert lamp_server.light["brightness"] == 60
    feeder.command("rest")
    feeder.command("forward")
    assert lamp_server.light == {"on": True, "brightness": 60}
    feeder.command("action")
    assert lamp_server.light["on"] is False
    assert len(sent) == 5
    lamp.stop()
    assert lamp_server.light == {"on": False, "brightness": 60}


def test_lamp_unreachable_is_not_fatal(clock: Clock) -> None:
    lamp = LampAdapter("http://127.0.0.1:9", clock=clock)  # nothing listens on port 9
    feeder = Feeder(lamp, clock)
    feeder.status()
    feeder.command("action")  # logged, not raised


# --- template -----------------------------------------------------------------------


def test_template_adapter_works_unchanged(clock: Clock, capsys: pytest.CaptureFixture[str]) -> None:
    path = Path(__file__).parents[1] / "template" / "adapter" / "my_object.py"
    spec = importlib.util.spec_from_file_location("my_object_template", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    obj = module.MyObject()
    assert isinstance(obj, Adapter)
    obj._clock = clock
    obj._watchdog._clock = clock
    feeder = Feeder(obj, clock)
    feeder.command("forward")  # no status yet
    feeder.status()
    feeder.command("forward", 0.9)
    feeder.command("left", 0.3)  # below the template threshold
    clock.now += 3
    obj.tick()
    out = capsys.readouterr().out
    assert "forward (0.90)" in out
    assert "left" not in out
    assert out.strip().endswith("stop")


@pytest.fixture
def confirming(clock: Clock) -> Recorder:
    return Recorder(clock, allow_action=True, confirm=True)


def running(adapter: Recorder, clock: Clock) -> Feeder:
    feed = Feeder(adapter, clock)
    feed.status()
    return feed


def test_action_not_confirmed_by_default(clock: Clock) -> None:
    adapter = Recorder(clock, allow_action=True)
    feed = running(adapter, clock)
    feed.command("action")
    assert adapter.commands == [("action", 0.95)]
    assert kinds(adapter) == []


def test_confirmation_arms_then_executes(confirming: Recorder, clock: Clock) -> None:
    feed = running(confirming, clock)
    feed.command("action")
    assert confirming.commands == []
    assert confirming.action_armed
    assert confirming.armed_calls == 1
    clock.now += 2.0
    feed.status()
    feed.command("action")
    assert confirming.commands == [("action", 0.95)]
    assert not confirming.action_armed
    assert kinds(confirming) == ["action_armed", "action_confirmed"]
    armed = confirming.sent[0]
    assert isinstance(armed, Event) and armed.data == {"window_s": 5.0}


def test_confirmation_expires_in_tick(confirming: Recorder, clock: Clock) -> None:
    feed = running(confirming, clock)
    feed.command("action")
    clock.now += 1.0
    feed.status()
    confirming.tick()
    assert confirming.action_armed
    clock.now += 4.5
    feed.status()
    confirming.tick()
    assert not confirming.action_armed
    last = confirming.sent[-1]
    assert isinstance(last, Event)
    assert (last.kind, last.data) == ("action_cancelled", {"reason": "timeout"})
    feed.command("action")  # arms again, does not execute
    assert confirming.commands == []


def test_late_second_action_only_rearms(confirming: Recorder, clock: Clock) -> None:
    feed = running(confirming, clock)
    feed.command("action")
    clock.now += 5.5
    feed.status()
    feed.command("action")
    assert confirming.commands == []
    assert kinds(confirming) == ["action_armed", "action_cancelled", "action_armed"]


@pytest.mark.parametrize("other", ["forward", "left", "right"])
def test_movement_cancels(confirming: Recorder, clock: Clock, other: CommandName) -> None:
    feed = running(confirming, clock)
    feed.command("action")
    feed.command(other)
    assert confirming.commands == [(other, 0.95)]
    last = [m for m in confirming.sent if isinstance(m, Event)][-1]
    assert last.kind == "action_cancelled" and last.data == {"reason": "other_command"}
    feed.command("action")
    assert [c for c, _ in confirming.commands] == [other]  # armed again, not executed


def test_repeated_rest_keeps_the_action_armed(confirming: Recorder, clock: Clock) -> None:
    # core repeats rest every 0.5 s between the two gestures.
    feed = running(confirming, clock)
    feed.command("action")
    for _ in range(4):
        clock.now += 0.5
        feed.status()
        feed.command("rest", confidence=0.4)
        confirming.tick()
    assert confirming.action_armed
    assert [c for c, _ in confirming.commands] == ["rest"] * 4  # rest is still applied
    feed.command("action")
    assert [c for c, _ in confirming.commands] == ["rest"] * 4 + ["action"]
    assert kinds(confirming) == ["action_armed", "action_confirmed"]


def test_rest_then_movement_cancels(confirming: Recorder, clock: Clock) -> None:
    feed = running(confirming, clock)
    feed.command("action")
    feed.command("rest")
    feed.command("forward")
    assert not confirming.action_armed
    feed.command("action")
    assert [c for c, _ in confirming.commands] == ["rest", "forward"]  # armed again


def test_rest_does_not_extend_the_window(confirming: Recorder, clock: Clock) -> None:
    feed = running(confirming, clock)
    feed.command("action")
    for _ in range(2):
        clock.now += 1.5
        feed.status()
        feed.command("rest")
    assert confirming.action_armed
    clock.now += 2.5  # 5.5 s after the first action
    feed.status()
    feed.command("rest")
    assert not confirming.action_armed
    assert kinds(confirming) == ["action_armed", "action_cancelled"]


def test_low_confidence_command_does_not_cancel(confirming: Recorder, clock: Clock) -> None:
    feed = running(confirming, clock)
    feed.command("action")
    feed.command("forward", confidence=0.1)
    assert confirming.action_armed


def test_heartbeat_loss_cancels(confirming: Recorder, clock: Clock) -> None:
    feed = running(confirming, clock)
    feed.command("action")
    clock.now += 2.5
    confirming.tick()
    assert not confirming.action_armed
    events = [m for m in confirming.sent if isinstance(m, Event)]
    assert events[-1].data == {"reason": "heartbeat_lost"}
    feed.status()
    feed.command("action")
    assert confirming.commands == []


def test_decoder_not_running_cancels(confirming: Recorder, clock: Clock) -> None:
    feed = running(confirming, clock)
    feed.command("action")
    feed.status("calibrating")
    events = [m for m in confirming.sent if isinstance(m, Event)]
    assert events[-1].data == {"reason": "decoder_not_running"}
    assert not confirming.action_armed


def test_context_lost_cancels(confirming: Recorder, clock: Clock) -> None:
    feed = running(confirming, clock)
    feed.command("action")
    confirming.allow_action = False
    feed.command("action")
    events = [m for m in confirming.sent if isinstance(m, Event)]
    assert events[-1].data == {"reason": "context_lost"}
    assert confirming.commands == []


def test_confirmation_needs_context_to_arm(clock: Clock) -> None:
    adapter = Recorder(clock, allow_action=False, confirm=True)
    feed = running(adapter, clock)
    feed.command("action")
    assert not adapter.action_armed
    assert kinds(adapter) == []


def test_confirm_window_must_be_positive(clock: Clock) -> None:
    class Dummy(Recorder):
        def __init__(self) -> None:
            Adapter.__init__(self, "bad", clock=clock, confirm_window_s=0.0)

    with pytest.raises(ValueError):
        Dummy()


# --- confirmation against the real decoder cadence ---------------------------------

EMITTER_CADENCE = Path(__file__).parent / "data" / "emitter_cadence.json"


def replay_emitter(adapter: Recorder, clock: Clock, scenario: str) -> None:
    """Feed messages recorded from core's CommandEmitter and StatusEmitter.

    ``tests/data/emitter_cadence.json`` holds their output for a decoder that
    decides ``rest`` every 0.25 s window: ``rest`` repeated every 0.5 s, a status
    every 0.25 s and a one-off ``action`` at 2.0 s, then again at 4.0 s
    (``confirmed``), 5.5 s (``slow``) or 7.5 s (``too_late``). See its ``source``
    field.
    """
    messages = json.loads(EMITTER_CADENCE.read_text(encoding="utf-8"))[scenario]
    start = clock.now
    for message in messages:
        clock.now = start + message["t"]
        adapter.tick()
        adapter.handle_message(message["topic"], message["payload"].encode())


def test_action_is_confirmed_with_the_real_emitter_cadence(clock: Clock) -> None:
    adapter = Recorder(clock, allow_action=True, confirm=True)
    replay_emitter(adapter, clock, "confirmed")
    # The rest commands repeated between the two gestures keep the action armed.
    assert kinds(adapter) == ["action_armed", "action_confirmed"]
    assert ("action", 1.0) in adapter.commands
    assert adapter.commands.count(("rest", 0.9)) > 4


def test_slow_second_action_is_confirmed_with_the_default_window(clock: Clock) -> None:
    adapter = Recorder(clock, allow_action=True, confirm=True)
    replay_emitter(adapter, clock, "slow")
    # 3.5 s after the first action: inside the default 5 s window (it was too late
    # with the former 3 s, which left the user about 1 s to start the gesture).
    assert kinds(adapter) == ["action_armed", "action_confirmed"]
    assert ("action", 1.0) in adapter.commands


def test_action_too_late_for_the_window_is_not_confirmed(clock: Clock) -> None:
    adapter = Recorder(clock, allow_action=True, confirm=True)
    replay_emitter(adapter, clock, "too_late")
    # 5.5 s after the first action: the window (5 s) has closed, so the second
    # action only arms a new confirmation.
    assert kinds(adapter) == ["action_armed", "action_cancelled", "action_armed"]
    assert adapter.sent[1].data == {"reason": "timeout"}  # type: ignore[union-attr]
    assert ("action", 1.0) not in adapter.commands
