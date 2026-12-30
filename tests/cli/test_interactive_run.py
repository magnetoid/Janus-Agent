"""``JanusCLI.run``: the interactive chat, driven by key presses.

The real function runs on prompt_toolkit's pipe input. Only the model
(``chat``) and process-wide effects (clean-up, banner) are replaced.
"""

import asyncio
import os
import queue
import re
import signal
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

import cli as cli_module

ENTER, ESC, TAB, UP, DOWN = "\r", "\x1b", "\t", "\x1b[A", "\x1b[B"
ALT_ENTER = "\x1b\r"


def ctrl(letter):
    return chr(ord(letter) - 96)


def paste(text):
    return f"\x1b[200~{text}\x1b[201~"


def wait_for(check, what="the expected state", timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.005)
    raise AssertionError(f"gave up waiting for {what}")


class _Output(DummyOutput):
    def get_size(self):
        return Size(rows=40, columns=100)


class _Session:
    """What a test's script can do while ``run`` is running."""

    def __init__(self, cli, pipe):
        self.cli, self._pipe = cli, pipe
        self.chats, self.commands = [], []

    @property
    def text(self):
        return self.cli._app.current_buffer.text

    def press(self, *keys):
        for key in keys:
            self._pipe.send_text(key)
            if key == ESC:
                time.sleep(0.02)

    def type(self, text):
        self.press(text)
        wait_for(lambda: text in self.text, f"{text!r} in the input")

    def screen(self):
        drawn = self.cli._app.renderer.last_rendered_screen
        if drawn is None:
            return ""
        # Rows and cells are defaultdicts. Indexing would add the missing ones from
        # this thread, and break a redraw that is going through them.
        rows = [drawn.data_buffer.get(y, {}) for y in range(drawn.height)]
        return "\n".join(
            "".join(row[x].char if x in row else " " for x in range(100)).rstrip() for row in rows
        )

    def sees(self, text):
        def drawn():
            self.cli._app.invalidate()
            return text in self.screen()

        wait_for(drawn, f"{text!r} on the screen")


@pytest.fixture
def chat(monkeypatch, tmp_path):
    """``chat(script)`` runs the CLI while ``script(session)`` presses keys.

    Returns the session after ``run`` returned. The script has to end the
    session; if it fails, the session is ended for it and the error raised.
    """
    monkeypatch.setattr(cli_module, "_janus_home", tmp_path)
    monkeypatch.setattr(cli_module, "_run_cleanup", Mock())
    monkeypatch.setattr(cli_module, "_detect_light_mode", Mock())
    monkeypatch.setattr(cli_module.atexit, "register", Mock())
    monkeypatch.setattr(cli_module.JanusCLI, "show_banner", Mock())
    monkeypatch.setattr(cli_module.JanusCLI, "_ensure_tirith_security", Mock())
    monkeypatch.setattr(cli_module.JanusCLI, "_print_exit_summary", Mock())
    monkeypatch.setattr("agent.curator.maybe_run_curator", Mock())
    monkeypatch.setattr("agent.sleep.maybe_run_sleep", Mock())
    monkeypatch.setattr("janus_cli.model_switch.prewarm_picker_cache_async", Mock())
    handlers = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGHUP)}
    policy = asyncio.get_event_loop_policy()

    cli = cli_module.JanusCLI()
    cli._history_file = tmp_path / "history"
    cli.agent = None
    cli._check_config_mcp_changes = Mock()
    cli._maybe_continue_goal_after_turn = Mock()

    def run(script, *, answer=None):
        failed = []
        with create_pipe_input() as pipe, create_app_session(input=pipe, output=_Output()):
            session = _Session(cli, pipe)

            def fake_chat(message, images=None):
                session.chats.append((message, images))
                if answer:
                    answer(session)

            cli.chat = fake_chat
            real_command = cli.process_command

            def command(text):
                session.commands.append(text)
                return real_command(text)

            cli.process_command = command

            def drive():
                try:
                    wait_for(lambda: getattr(cli, "_app", None) and cli._app.is_running, "the app")
                    script(session)
                    wait_for(lambda: not cli._app.is_running, "the session to end")
                except BaseException as error:  # noqa: BLE001 - raised in the test below
                    failed.append(error)
                    if cli._app.is_running:
                        cli._app.loop.call_soon_threadsafe(cli._app.exit)

            driver = threading.Thread(target=drive, daemon=True)
            driver.start()
            cli.run()
            driver.join(15)
        if failed:
            raise failed[0]
        return session

    run.cli = cli
    yield run
    cli._should_exit = True
    for number, handler in handlers.items():
        signal.signal(number, handler)
    asyncio.set_event_loop_policy(policy)


def _leave(session):
    wait_for(lambda: not session.text, "an empty input")
    session.press(ctrl("d"))


def _send(session, text):
    session.type(text)
    session.press(ENTER)
    wait_for(lambda: not session.text, "an empty input")


def _run_exits(session):
    wait_for(lambda: not session.cli._app.is_running, "the session to end")


# ── typing and sending ───────────────────────────────────────────────────


def test_message_is_sent_and_ctrl_d_leaves(chat):
    def script(session):
        _send(session, "hello")
        wait_for(lambda: session.chats)
        _leave(session)

    assert chat(script).chats == [("hello", None)]
    cli_module._run_cleanup.assert_called_once_with()
    chat.cli._print_exit_summary.assert_called_once_with()


def test_alt_enter_adds_a_line(chat):
    def script(session):
        session.type("one")
        session.press(ALT_ENTER)
        session.type("two")
        session.press(ENTER)
        wait_for(lambda: session.chats)
        _leave(session)

    assert chat(script).chats == [("one\ntwo", None)]


def test_ctrl_d_deletes_before_it_leaves(chat):
    def script(session):
        session.type("ab")
        session.press("\x1b[D", ctrl("d"))
        wait_for(lambda: session.text == "a")
        session.press(ctrl("c"))
        _leave(session)

    assert chat(script).chats == []


def test_up_and_down_walk_the_history(chat):
    def script(session):
        _send(session, "first")
        _send(session, "second")
        wait_for(lambda: len(session.chats) == 2)
        # prompt_toolkit loads the history again in the background after each message.
        wait_for(lambda: len(session.cli._app.current_buffer._working_lines) == 3, "the history")
        session.press(UP)
        wait_for(lambda: session.text == "second")
        session.press(UP)
        wait_for(lambda: session.text == "first")
        session.press(DOWN)
        wait_for(lambda: session.text == "second")
        session.press(ctrl("c"))
        _leave(session)

    chat(script)


def test_command_is_run_and_not_sent(chat):
    def script(session):
        _send(session, "/nonsense-command")
        wait_for(lambda: session.commands)
        _send(session, "/quit")
        _run_exits(session)

    done = chat(script)
    assert done.commands == ["/nonsense-command", "/quit"] and done.chats == []


def test_interrupted_command_does_not_end_the_session(chat):
    def script(session):
        def command(text):
            session.commands.append(text)
            raise KeyboardInterrupt

        session.cli.process_command = command
        _send(session, "/help")
        wait_for(lambda: session.commands)
        _send(session, "still here")
        wait_for(lambda: session.chats)
        _leave(session)

    assert chat(script).chats == [("still here", None)]


def test_interrupted_command_is_reported_without_markup(chat, monkeypatch):
    printed = []
    monkeypatch.setattr(cli_module, "_cprint", printed.append)

    def script(session):
        session.cli.process_command = Mock(side_effect=KeyboardInterrupt)
        _send(session, "/help")
        wait_for(lambda: any("Command interrupted." in line for line in printed))
        _leave(session)

    chat(script)
    assert not any("[dim]" in line for line in printed)


def test_error_in_a_turn_does_not_end_the_session(chat):
    def answer(session):
        if len(session.chats) == 1:
            raise RuntimeError("boom")

    def script(session):
        _send(session, "one")
        wait_for(lambda: session.chats)
        _send(session, "two")
        wait_for(lambda: len(session.chats) == 2)
        _leave(session)

    chat(script, answer=answer)
    assert chat.cli._agent_running is False


def test_tab_completes_a_command(chat):
    def script(session):
        session.type("/insigh")
        session.press(TAB)
        wait_for(lambda: session.text.strip() == "/insights")
        session.press(ctrl("c"))
        _leave(session)

    chat(script)


@pytest.mark.parametrize("key", [ctrl("g"), ESC + "g"])
def test_draft_opens_in_the_editor(chat, key):
    chat.cli._open_external_editor = Mock()

    def script(session):
        session.type("draft")
        session.press(key)
        wait_for(lambda: chat.cli._open_external_editor.called)
        session.press(ctrl("c"))
        _leave(session)

    chat(script)


def test_ctrl_l_redraws(chat):
    chat.cli._force_full_redraw = Mock()

    def script(session):
        session.press(ctrl("l"))
        wait_for(lambda: chat.cli._force_full_redraw.called)
        _leave(session)

    chat(script)


# ── pasting, files and images ────────────────────────────────────────────


def test_short_paste_stays_in_the_input(chat):
    def script(session):
        session.press(paste("one\r\ntwo"))
        wait_for(lambda: session.text == "one\ntwo")
        session.press(ENTER)
        wait_for(lambda: session.chats)
        _leave(session)

    assert chat(script).chats == [("one\ntwo", None)]


@pytest.mark.parametrize("bracketed", [True, False])
def test_long_paste_is_folded_and_sent_whole(chat, tmp_path, bracketed):
    """Terminals that do not mark a paste just deliver all of it at once."""
    long = "\n".join(f"line {n}" for n in range(8))

    def script(session):
        if bracketed:
            session.type("see")
            session.press(paste(long))
        else:
            loop = session.cli._app.loop
            loop.call_soon_threadsafe(session.cli._app.current_buffer.insert_text, long)
        wait_for(lambda: re.search(r"\[Pasted text #1: 8 lines", session.text))
        assert "line 3" not in session.text
        session.press(ENTER)
        wait_for(lambda: session.chats)
        _leave(session)

    assert chat(script).chats == [(f"see\n{long}" if bracketed else long, None)]
    assert [f.read_text(encoding="utf-8") for f in (tmp_path / "pastes").iterdir()] == [long]


def test_terminal_noise_is_removed_from_the_input(chat):
    chat.cli._recover_terminal_input_modes = Mock()

    def script(session):
        loop = session.cli._app.loop
        loop.call_soon_threadsafe(session.cli._app.current_buffer.insert_text, "hi\x1b[<35;10;5M")
        wait_for(lambda: session.text == "hi")
        session.press(ctrl("c"))
        _leave(session)

    chat(script)
    assert chat.cli._recover_terminal_input_modes.called


def test_dropped_files_are_named_and_images_attached(chat, tmp_path):
    note, picture = tmp_path / "note.txt", tmp_path / "picture.png"
    note.write_text("x", encoding="utf-8")
    picture.write_bytes(b"x")

    def script(session):
        _send(session, f"{note} read it")
        wait_for(lambda: len(session.chats) == 1)
        _send(session, str(picture))
        wait_for(lambda: len(session.chats) == 2)
        _leave(session)

    first, second = chat(script).chats
    assert first == (f"[User attached file: {note}]\nread it", None)
    assert second == ("[User attached image: picture.png]", [picture])


@pytest.mark.parametrize("key", [ctrl("v"), ESC + "v", paste("")])
def test_image_from_the_clipboard_is_shown_and_sent(chat, tmp_path, key):
    picture = tmp_path / "clip.png"

    def attach():
        chat.cli._attached_images.append(picture)
        chat.cli._image_counter += 1
        return True

    chat.cli._try_attach_clipboard_image = attach

    def script(session):
        session.press(key)
        session.sees("Image #1")
        session.press(ctrl("d"))  # must not throw the image away
        session.press("look", ENTER)
        wait_for(lambda: session.chats)
        _leave(session)

    assert chat(script).chats == [("look", [picture])]
    assert chat.cli._attached_images == []


def test_ctrl_c_drops_an_image_before_it_leaves(chat, tmp_path):
    def script(session):
        chat.cli._attached_images.append(tmp_path / "a.png")
        session.press(ctrl("c"))
        wait_for(lambda: not chat.cli._attached_images)
        session.press(ctrl("c"))

    chat(script)


# ── while the agent is working ───────────────────────────────────────────


class _Busy:
    """An agent whose first turn lasts until ``release()`` or an interrupt."""

    session_id, model, platform = "s1", "m", "cli"

    def __init__(self, cli, steers=True):
        self.cli, self.steers = cli, steers
        self._done = threading.Event()
        self.interrupts, self.steered = [], []
        cli.agent = self

    def __call__(self, _session):
        self._done.wait(15)

    def interrupt(self, message=None):
        self.interrupts.append(message)

    def steer(self, text):
        self.steered.append(text)
        return self.steers

    def release(self):
        self._done.set()


def _start_turn(session):
    _send(session, "work")
    wait_for(lambda: session.cli._agent_running and session.chats)


@pytest.mark.parametrize(
    ("mode", "steers", "goes_to"),
    [("queue", True, "next turn"), ("interrupt", True, "interrupt"),
     ("steer", True, "agent"), ("steer", False, "next turn")],
)
def test_message_while_busy(chat, mode, steers, goes_to):
    busy = _Busy(chat.cli, steers)
    chat.cli.busy_input_mode = mode

    def script(session):
        _start_turn(session)
        _send(session, "more")
        if goes_to == "interrupt":
            assert chat.cli._interrupt_queue.get(timeout=5) == "more"
        busy.release()
        wait_for(lambda: not chat.cli._agent_running and chat.cli._pending_input.empty())
        wait_for(lambda: len(session.chats) == (2 if goes_to == "next turn" else 1))
        _leave(session)

    chat(script, answer=busy)
    assert busy.steered == (["more"] if mode == "steer" else [])


def test_command_while_busy_waits_for_its_turn(chat):
    busy = _Busy(chat.cli)

    def script(session):
        _start_turn(session)
        _send(session, "/nonsense-command")
        assert session.commands == []
        busy.release()
        wait_for(lambda: session.commands)
        _leave(session)

    assert len(chat(script, answer=busy).chats) == 1


def test_steer_command_acts_at_once(chat):
    busy = _Busy(chat.cli)

    def script(session):
        _start_turn(session)
        _send(session, "/steer left")
        assert busy.steered == ["left"]
        busy.release()
        wait_for(lambda: not chat.cli._agent_running)
        _leave(session)

    chat(script, answer=busy)


def test_second_ctrl_c_forces_the_exit(chat):
    busy = _Busy(chat.cli)

    def script(session):
        _start_turn(session)
        session.press(ctrl("c"))
        wait_for(lambda: busy.interrupts == [None])
        assert chat.cli._app.is_running
        session.press(ctrl("c"))
        _run_exits(session)
        busy.release()

    chat(script, answer=busy)


def test_ctrl_q_interrupts_but_never_forces_the_exit(chat):
    busy = _Busy(chat.cli)

    def script(session):
        _start_turn(session)
        session.press(ctrl("q"), ctrl("q"))
        wait_for(lambda: len(busy.interrupts) == 2)
        assert chat.cli._app.is_running
        busy.release()
        wait_for(lambda: not chat.cli._agent_running)
        session.press(ctrl("q"))

    chat(script, answer=busy)


def test_after_a_turn_goals_and_process_news_are_taken_up(chat, monkeypatch):
    from tools.process_registry import process_registry

    news = [[({}, "process done")]]
    monkeypatch.setattr(
        process_registry, "drain_notifications", lambda: news.pop() if news and chat.cli.talked else []
    )
    chat.cli.talked = False

    def answer(session):
        chat.cli.talked = True

    def script(session):
        _send(session, "hello")
        wait_for(lambda: len(session.chats) == 2)
        wait_for(lambda: chat.cli._maybe_continue_goal_after_turn.call_count == 2)
        _leave(session)

    assert chat(script, answer=answer).chats[1] == ("process done", None)


# ── questions shown above the input ──────────────────────────────────────


def _ask(cli, kind, reply):
    """Open a prompt the way its callback does; answers arrive in ``reply``."""
    if kind == "sudo":
        cli._sudo_deadline = time.monotonic() + 30
        cli._sudo_state = {"response_queue": reply}
    elif kind == "secret":
        cli._secret_deadline = time.monotonic() + 30
        cli._secret_state = {
            "var_name": "KEY", "prompt": "Key please", "metadata": {"help": "see site"},
            "response_queue": reply,
        }
    elif kind == "approval":
        cli._approval_deadline = time.monotonic() + 30
        cli._approval_state = {
            "command": "rm x", "description": "deletes x", "selected": 0,
            "choices": ["once", "session", "deny"], "response_queue": reply,
        }
    elif kind == "confirm":
        cli._slash_confirm_deadline = time.monotonic() + 30
        cli._slash_confirm_state = {
            "title": "Sure?", "detail": "", "selected": 0, "response_queue": reply,
            "choices": [("once", "Yes", "now"), ("always", "Always", ""), ("cancel", "No", "")],
        }
    elif kind == "clarify":
        cli._clarify_deadline = time.monotonic() + 30
        cli._clarify_state = {
            "question": "Which colour?", "choices": ["red", "blue"], "selected": 0,
            "response_queue": reply,
        }


SEEN = {
    "sudo": "Sudo Password Required", "secret": "Key please", "approval": "rm x",
    "confirm": "Always", "clarify": "Which colour?",
}
STATES = {
    "sudo": "_sudo_state", "secret": "_secret_state", "approval": "_approval_state",
    "confirm": "_slash_confirm_state", "clarify": "_clarify_state",
}
CANCELLED = "The user cancelled. Use your best judgement to proceed."


@pytest.mark.parametrize(
    ("kind", "keys", "expected"),
    [
        ("sudo", ["pw", ENTER], "pw"),
        ("sudo", [ctrl("c")], ""),
        ("sudo", [ctrl("q")], ""),
        ("sudo", [ESC], ""),
        ("secret", ["abc", ENTER], "abc"),
        ("secret", [ctrl("c")], ""),
        ("secret", [ctrl("q")], ""),
        ("secret", [ESC], ""),
        ("approval", [ENTER], "once"),
        ("approval", [DOWN, DOWN, DOWN, UP, ENTER], "session"),
        ("approval", ["3"], "deny"),
        ("approval", [ctrl("c")], "deny"),
        ("approval", [ctrl("q")], "deny"),
        ("confirm", [ENTER], "once"),
        ("confirm", [DOWN, DOWN, DOWN, UP, ENTER], "always"),
        ("confirm", ["2"], "always"),
        ("confirm", ["always", ENTER], "always"),
        ("confirm", [ctrl("c")], "cancel"),
        ("confirm", [ctrl("q")], "cancel"),
        ("confirm", [ESC], "cancel"),
        ("clarify", [ENTER], "red"),
        ("clarify", [DOWN, ENTER], "blue"),
        ("clarify", [DOWN, UP, UP, ENTER], "red"),
        ("clarify", ["2"], "blue"),
        ("clarify", [DOWN, DOWN, DOWN, ENTER, "green", ENTER], "green"),
        ("clarify", ["3", "green", ENTER], "green"),
        ("clarify", [ctrl("c")], CANCELLED),
        ("clarify", [ctrl("q")], CANCELLED),
    ],
)
def test_question_is_shown_and_answered(chat, kind, keys, expected):
    reply = queue.Queue()

    def script(session):
        _ask(chat.cli, kind, reply)
        session.sees(SEEN[kind])
        session.press(*keys)
        assert reply.get(timeout=5) == expected
        wait_for(lambda: getattr(chat.cli, STATES[kind]) is None)
        assert chat.cli._app.is_running
        session.press(ctrl("c")) if session.text else None
        _leave(session)

    assert chat(script).chats == []


@pytest.mark.parametrize("kind", ["sudo", "secret"])
def test_typed_password_is_masked(chat, kind):
    def script(session):
        _ask(chat.cli, kind, queue.Queue())
        session.type("hunter2")
        session.sees("*******")
        assert "hunter2" not in session.screen()
        session.press(ENTER)
        wait_for(lambda: getattr(chat.cli, STATES[kind]) is None)
        session.press(ctrl("c")) if session.text else None
        _leave(session)

    chat(script)


def test_model_picker_keys(chat):
    cli = chat.cli

    def opened(**more):
        providers = [{"name": "One", "models": ["a"], "is_current": True}, {"name": "Two", "models": []}]
        cli._model_picker_state = {"stage": "provider", "providers": providers, "selected": 0, **more}

    chosen = []

    def choose():
        chosen.append(cli._model_picker_state["selected"])
        raise RuntimeError("no such model")

    cli._handle_model_picker_selection = choose

    def closed():
        return cli._model_picker_state is None

    def script(session):
        opened()
        session.sees("One (1 model)  ← current")
        session.press(DOWN, DOWN, DOWN, UP, ENTER)
        wait_for(closed)  # a failed choice closes it
        opened(stage="model", provider_data={"name": "Two"}, model_list=["m1", "m2"])
        session.sees("m2")
        session.press(ESC)
        wait_for(closed)
        for key in (ctrl("c"), ctrl("q")):
            opened()
            session.press(key)
            wait_for(closed)
        _leave(session)

    chat(script)
    assert chosen == [1]


def test_running_command_shows_its_status(chat):
    def script(session):
        chat.cli._command_running, chat.cli._command_status = True, "Loading skills"
        session.sees("Loading skills")
        session.sees("input temporarily disabled")
        chat.cli._command_running = False
        _leave(session)

    chat(script)


@pytest.mark.parametrize("count", [0, 12])
def test_all_choices_fit_their_numbers(chat, count):
    """The tenth choice is key 0, later ones have no key; without choices it is free text."""
    choices = [f"choice {n}" for n in range(1, count + 1)]

    def script(session):
        _ask(chat.cli, "clarify", queue.Queue())
        chat.cli._clarify_state["choices"] = choices
        chat.cli._clarify_freetext = not choices
        session.sees("Which colour?")
        if choices:
            lines = session.screen()
            assert re.search(r"9\. choice 9", lines) and re.search(r"0\. choice 10", lines)
            assert not re.search(r"\d\. choice 1[12]", lines) and "choice 12" in lines
            session.press(*[DOWN] * 12)
            wait_for(lambda: chat.cli._clarify_state["selected"] == 12)
            session.press(ENTER)
        session.sees("type your answer")
        session.press(ctrl("c"))
        wait_for(lambda: chat.cli._clarify_state is None)
        _leave(session)

    chat(script)


def test_model_command_runs_on_the_spot(chat):
    chat.cli._should_handle_model_command_inline = lambda text, has_images=False: text.startswith("/model")

    def script(session):
        threads = []
        session.cli.process_command = lambda text: threads.append(threading.current_thread()) or True
        _send(session, "/model x")
        assert threads == [threading.main_thread()]
        session.cli.process_command = lambda text: False
        session.press("/model y", ENTER)
        _run_exits(session)

    chat(script)


def test_working_line_shows_what_the_agent_does(chat):
    busy = _Busy(chat.cli)

    def script(session):
        _start_turn(session)
        chat.cli._spinner_text = "reading a file"
        session.sees("reading a file")
        session.sees("Ctrl+C cancel")
        busy.release()
        wait_for(lambda: not chat.cli._agent_running)
        _leave(session)

    chat(script, answer=busy)
    assert chat.cli._spinner_text == ""


# ── voice ────────────────────────────────────────────────────────────────


def test_voice_key_starts_and_stops_a_recording(chat):
    cli = chat.cli

    def start():
        cli._voice_recording = True

    def stop():
        cli._voice_recording = False

    cli._voice_start_recording, cli._voice_stop_and_transcribe = Mock(side_effect=start), Mock(side_effect=stop)

    def script(session):
        session.press(ctrl("b"))  # voice mode is off
        session.type("x")
        session.press(ctrl("c"))
        assert not cli._voice_start_recording.called
        cli._voice_mode = True
        session.sees("to record")
        session.press(ctrl("b"))
        session.sees("recording...")
        assert cli._voice_continuous
        session.press(ctrl("b"))
        wait_for(lambda: cli._voice_stop_and_transcribe.called and not cli._voice_recording)
        assert not cli._voice_continuous
        cli._voice_processing = True
        session.sees("transcribing...")
        session.press(ctrl("b"))
        session.type("y")
        assert cli._voice_start_recording.call_count == 1
        session.press(ctrl("c"))
        _leave(session)

    chat(script)


@pytest.mark.parametrize("key", [ctrl("c"), ctrl("q")])
def test_recording_is_cancelled_first(chat, key):
    recorder = Mock(current_rms=0)

    def script(session):
        chat.cli._voice_recorder, chat.cli._voice_recording = recorder, True
        session.press(key)
        wait_for(lambda: recorder.cancel.called)
        assert not chat.cli._voice_recording and chat.cli._app.is_running
        _leave(session)

    chat(script)
    recorder.shutdown.assert_called_once_with()
    assert chat.cli._voice_recorder is None


def test_continuous_voice_records_again_after_the_answer(chat):
    cli = chat.cli
    cli._voice_start_recording = Mock()

    def script(session):
        cli._voice_mode = cli._voice_continuous = True
        _send(session, "hello")
        wait_for(lambda: cli._voice_start_recording.called)
        _leave(session)

    chat(script)


# ── start and end ────────────────────────────────────────────────────────


def test_start_shows_skills_notices_and_history(chat, monkeypatch, capsys):
    cli = chat.cli
    monkeypatch.setenv("JANUS_REDACT_SECRETS", "false")
    monkeypatch.setattr("agent.sleep_undo.take_notice", lambda: "learned a thing")
    monkeypatch.setattr("agent.onboarding.detect_openclaw_residue", lambda: True)
    printed = []
    cli._console_print = lambda *args, **_kwargs: printed.append(" ".join(map(str, args)))
    cli.preloaded_skills, cli._startup_skills_line_shown = ["one", "two"], False
    cli._resumed = True
    cli._preload_resumed_session, cli._display_resumed_history = Mock(return_value=True), Mock()
    cli._show_security_advisories = Mock()
    chat(_leave)
    text = "\n".join(printed)
    for part in ("Secret redaction is DISABLED", "learned a thing", "one, two", "Tip:", "penClaw"):
        assert part in text
    cli._display_resumed_history.assert_called_once_with()
    cli._show_security_advisories.assert_called_once_with()


def test_terminate_signal_ends_the_session_and_the_turn(chat, monkeypatch):
    monkeypatch.setenv("JANUS_SIGTERM_GRACE", "0")
    hooks = []
    monkeypatch.setattr("janus_cli.plugins.invoke_hook", lambda name, **kwargs: hooks.append((name, kwargs)))
    busy = _Busy(chat.cli)

    def script(session):
        _start_turn(session)
        os.kill(os.getpid(), signal.SIGTERM)
        _run_exits(session)

    chat(script, answer=busy)
    busy.release()
    assert busy.interrupts == [f"received signal {int(signal.SIGTERM)}", None]
    ended = [kwargs for name, kwargs in hooks if name == "on_session_end"]
    assert [(e["session_id"], e["interrupted"], e["reason"]) for e in ended] == [("s1", True, "shutdown")]


@pytest.mark.parametrize("delete", [False, True])
def test_session_is_closed_and_deleted_if_asked(chat, delete):
    cli = chat.cli
    cli.agent, cli._session_db, cli._delete_session_on_exit = SimpleNamespace(session_id="s1"), Mock(), delete
    chat(_leave)
    cli._session_db.end_session.assert_called_once_with("s1", "cli_close")
    assert cli._session_db.delete_session.called is delete


def test_update_restarts_after_the_screen_is_restored(chat, monkeypatch):
    relaunch = Mock()
    monkeypatch.setattr("janus_cli.relaunch.relaunch", relaunch)
    chat.cli._pending_relaunch = ["chat"]
    cli_module._run_cleanup.side_effect = lambda: relaunch.assert_not_called()
    chat(_leave)
    relaunch.assert_called_once_with(["chat"], preserve_inherited=False)


def test_harmless_loop_errors_are_hidden_and_others_are_not(chat, monkeypatch):
    shown = []
    monkeypatch.setattr(
        cli_module.Application, "_handle_exception",
        lambda _app, _loop, context: shown.append(context["exception"]),
    )
    harmless = [RuntimeError("Event loop is closed"), KeyError("0 is not registered"), OSError(5, "I/O error")]
    real = ValueError("a real error")

    def script(session):
        loop = session.cli._app.loop
        for error in [*harmless, real]:
            loop.call_soon_threadsafe(loop.call_exception_handler, {"message": "x", "exception": error})
        wait_for(lambda: real in shown)
        _leave(session)

    chat(script)
    assert shown == [real]


def test_missing_input_is_explained(chat, monkeypatch, capsys):
    real = os.fstat

    def fstat(fd):
        if fd == 0:
            raise OSError("bad descriptor")
        return real(fd)

    monkeypatch.setattr(cli_module.os, "fstat", fstat)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=_Output()):
        chat.cli.run()
    assert "stdin (fd 0) is not available" in capsys.readouterr().out
    cli_module._run_cleanup.assert_called_once_with()


@pytest.mark.parametrize("error", [OSError(22, "Invalid argument"), KeyError("0 is not registered")])
def test_unusable_input_is_explained(chat, monkeypatch, capsys, error):
    monkeypatch.setattr(cli_module.Application, "run", Mock(side_effect=error))
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=_Output()):
        chat.cli.run()
    assert "stdin is not usable" in capsys.readouterr().out


def test_unknown_error_is_raised_after_the_clean_up(chat, monkeypatch):
    monkeypatch.setattr(cli_module.Application, "run", Mock(side_effect=OSError(28, "No space left")))
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=_Output()):
        with pytest.raises(OSError, match="No space"):
            chat.cli.run()
    cli_module._run_cleanup.assert_called_once_with()
