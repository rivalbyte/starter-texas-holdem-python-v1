"""The kit's own tests. Standard library only, no network, no fixtures.

These run in a copy of this directory on its own — a participant who downloads
the kit gets a suite that passes. The conformance suite next door
(``test_conformance.py``) is the one that needs the repository, because it
drives the shared fixture corpus.

    python3 -m unittest discover -v
"""

from __future__ import annotations

import io
import itertools
import json
import os
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bot  # noqa: E402

SESSION_ID = "01JQ8Z9K3M4N5P6Q7R8S9T1VWX"
KIT_DIRECTORY = os.path.dirname(os.path.abspath(__file__))


def session_start() -> bytes:
    return _line(
        {
            "schema": bot.SESSION_START,
            "session_id": SESSION_ID,
            "game": "texas-holdem",
            "competitive_ruleset": {"key": "texas-holdem-nl-heads-up", "revision": 1},
            "seat": 0,
            "player_id": "01JQ8Z9K3M4N5P6Q7R8S9TAAAA",
            "table": [
                {"seat": 0, "player_id": "01JQ8Z9K3M4N5P6Q7R8S9TAAAA"},
                {"seat": 1, "player_id": "01JQ8Z9K3M4N5P6Q7R8S9TBBBB"},
            ],
            "configuration": {
                "starting_stack": 20000,
                "small_blind": 50,
                "big_blind": 100,
                "hand_cap": 200,
            },
            "action_timeout_millis": 2000,
        }
    )


def action_request(
    request_id: int = 1,
    kinds=("fold", "call", "raise_to"),
    min_raise_to: int = 200,
    max_raise_to: int = 19950,
    to_call: int = 50,
    hole_cards=("As", "Kd"),
) -> bytes:
    return _line(
        {
            "schema": bot.ACTION_REQUEST,
            "session_id": SESSION_ID,
            "request_id": request_id,
            "deadline_millis": 2000,
            "observation": observation(kinds, min_raise_to, max_raise_to, to_call, hole_cards),
        }
    )


def observation(
    kinds=("fold", "call", "raise_to"),
    min_raise_to: int = 200,
    max_raise_to: int = 19950,
    to_call: int = 50,
    hole_cards=("As", "Kd"),
) -> dict:
    return {
        "hand_number": 1,
        "betting_round": "preflop",
        "button_seat": 0,
        "acting_seat": 0,
        "board": [],
        "hole_cards": list(hole_cards),
        "seats": [
            {
                "seat": 0,
                "player_id": "01JQ8Z9K3M4N5P6Q7R8S9TAAAA",
                "stack": 19900,
                "committed_this_round": 50,
                "committed_this_hand": 50,
                "status": "active",
            },
            {
                "seat": 1,
                "player_id": "01JQ8Z9K3M4N5P6Q7R8S9TBBBB",
                "stack": 19900,
                "committed_this_round": 100,
                "committed_this_hand": 100,
                "status": "active",
            },
        ],
        "pot": {"total": 150, "layers": [{"amount": 150, "eligible_seats": [0, 1]}]},
        "to_call": to_call,
        "legal_actions": {
            "kinds": list(kinds),
            "min_raise_to": min_raise_to,
            "max_raise_to": max_raise_to,
        },
    }


def session_end() -> bytes:
    return _line(
        {
            "schema": bot.SESSION_END,
            "session_id": SESSION_ID,
            "reason": "completed",
            "standings": [
                {"seat": 0, "player_id": "01JQ8Z9K3M4N5P6Q7R8S9TAAAA", "final_stack": 40000},
                {"seat": 1, "player_id": "01JQ8Z9K3M4N5P6Q7R8S9TBBBB", "final_stack": 0},
            ],
        }
    )


def _line(message: dict) -> bytes:
    return json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"


def play(stdin: bytes):
    """Run the kit against ``stdin``; return (exit code, stdout, stderr)."""
    stdout = io.BytesIO()
    stderr = io.StringIO()
    code = bot.run(io.BytesIO(stdin), stdout, stderr)

    return code, stdout.getvalue(), stderr.getvalue()


def responses(stdout: bytes):
    """Every stdout line after the handshake, decoded."""
    lines = stdout.split(b"\n")

    return [json.loads(line) for line in lines[1:] if line]


class CleanShutdownTest(unittest.TestCase):
    def test_it_says_nothing_when_the_controller_never_speaks(self) -> None:
        code, stdout, _ = play(b"")

        self.assertEqual(bot.EXIT_OK, code)
        self.assertEqual(b"", stdout)

    def test_it_exits_zero_and_writes_nothing_more_when_stdin_closes(self) -> None:
        code, stdout, stderr = play(session_start() + action_request())

        self.assertEqual(bot.EXIT_OK, code)
        self.assertEqual(2, len(stdout.splitlines()), stdout)
        self.assertIn("shutting down", stderr)

    def test_it_stops_after_session_end_without_answering_it(self) -> None:
        code, stdout, stderr = play(session_start() + action_request() + session_end())

        self.assertEqual(bot.EXIT_OK, code)
        self.assertEqual(1, len(responses(stdout)))
        self.assertIn("session ended: completed", stderr)

    def test_a_forfeit_reason_reaches_stderr(self) -> None:
        end = json.loads(session_end())
        end["reason"] = "forfeit"
        end["failure"] = {"code": "bot.response_timeout", "seat": 1}

        _, _, stderr = play(session_start() + _line(end))

        self.assertIn("bot.response_timeout", stderr)


class StdoutDisciplineTest(unittest.TestCase):
    def test_the_handshake_is_the_first_and_only_line_before_a_request(self) -> None:
        _, stdout, _ = play(session_start())

        self.assertEqual(1, len(stdout.splitlines()))

        handshake = json.loads(stdout)
        self.assertEqual(bot.SESSION_READY, handshake["schema"])
        self.assertEqual(SESSION_ID, handshake["session_id"])

    def test_the_handshake_names_the_kit_from_starter_kit_json(self) -> None:
        with open(os.path.join(KIT_DIRECTORY, "starter.json"), "rb") as handle:
            metadata = json.load(handle)

        _, stdout, _ = play(session_start())
        client = json.loads(stdout)["client"]

        self.assertEqual(metadata["name"], client["name"])
        self.assertEqual(metadata["version"], client["version"])

    def test_every_line_is_compact_and_terminated_exactly_once(self) -> None:
        _, stdout, _ = play(session_start() + action_request() + action_request(2))

        self.assertTrue(stdout.endswith(b"\n"))
        self.assertNotIn(b"\r", stdout)
        self.assertNotIn(b", ", stdout)
        self.assertNotIn(b"\n\n", stdout)

    def test_nothing_reaches_stdout_when_a_message_is_refused(self) -> None:
        code, stdout, stderr = play(b'{"schema":"codesports.session_hello.v2"}\n')

        self.assertEqual(bot.EXIT_REFUSED, code)
        self.assertEqual(b"", stdout)
        self.assertIn("schema.const_mismatch", stderr)

    def test_it_answers_each_request_exactly_once(self) -> None:
        _, stdout, _ = play(session_start() + action_request(1) + action_request(2) + action_request(3))
        answers = responses(stdout)

        self.assertEqual([1, 2, 3], [answer["request_id"] for answer in answers])


class FramingTest(unittest.TestCase):
    """The framing faults report the manifest's own `bot.*` vocabulary.

    Not `json.*`: a line that was never finished, or that ran past its bound,
    has not reached the JSON layer at all, and the PHP and JavaScript kits and
    the controller all name the same fault the same way. Three kits reporting
    three codes for one byte sequence is how a competitor is told the wrong
    thing about why their bot lost.
    """

    def test_a_line_the_controller_never_finished_is_not_a_message(self) -> None:
        code, stdout, stderr = play(session_start().rstrip(b"\n"))

        self.assertEqual(bot.EXIT_REFUSED, code)
        self.assertEqual(b"", stdout)
        self.assertIn("bot.line_unterminated", stderr)

    def test_the_bound_is_decided_before_the_bytes_are_parsed(self) -> None:
        oversized = b"x" * (bot.MAX_BYTES[bot.ACTION_REQUEST] + 1) + b"\n"

        code, stdout, stderr = play(session_start() + oversized)

        self.assertEqual(bot.EXIT_REFUSED, code)
        self.assertEqual(1, len(stdout.splitlines()))
        self.assertIn("bot.line_too_large", stderr)

    def test_a_line_at_the_bound_is_parsed_rather_than_refused_for_size(self) -> None:
        at_bound = b"x" * bot.MAX_BYTES[bot.ACTION_REQUEST] + b"\n"

        _, _, stderr = play(session_start() + at_bound)

        self.assertIn("json.syntax", stderr)

    def test_a_carriage_return_is_a_byte_and_not_a_terminator(self) -> None:
        crlf = session_start().rstrip(b"\n") + b"\r\n"

        code, _, stderr = play(crlf)

        self.assertEqual(bot.EXIT_REFUSED, code)
        self.assertIn("bot.malformed_line", stderr)

    def test_a_bare_newline_is_a_zero_length_line_and_not_an_absence(self) -> None:
        code, _, stderr = play(session_start() + b"\n")

        self.assertEqual(bot.EXIT_REFUSED, code)
        self.assertIn("json.syntax", stderr)


class LegalityTest(unittest.TestCase):
    """It must never emit an action the observation did not declare legal."""

    def test_it_only_ever_plays_a_kind_the_observation_declared(self) -> None:
        hands = [("As", "Ad"), ("As", "Kd"), ("7c", "2d"), ("9h", "9s"), ("Th", "5h")]
        prices = [0, 50, 5000, 19900]

        for size in (1, 2, 3):
            for kinds in itertools.combinations(("fold", "check", "call", "raise_to"), size):
                if "fold" not in kinds:
                    continue

                raises = "raise_to" in kinds
                bounds = (200, 19950) if raises else (0, 0)

                for hole_cards in hands:
                    for to_call in prices:
                        with self.subTest(kinds=kinds, hole_cards=hole_cards, to_call=to_call):
                            kind, amount = bot.choose_action(
                                observation(kinds, bounds[0], bounds[1], to_call, hole_cards)
                            )

                            self.assertIn(kind, kinds)

                            if kind == "raise_to":
                                self.assertGreaterEqual(amount, bounds[0])
                                self.assertLessEqual(amount, bounds[1])
                            else:
                                self.assertIsNone(amount)

    def test_a_raise_stays_inside_a_band_of_one(self) -> None:
        kind, amount = bot.choose_action(
            observation(("fold", "check", "raise_to"), 4000, 4000, 0, ("As", "Ah"))
        )

        self.assertEqual(("raise_to", 4000), (kind, amount))

    def test_it_never_raises_when_the_band_is_the_illegal_zero_zero(self) -> None:
        kind, _ = bot.choose_action(
            observation(("fold", "check", "raise_to"), 0, 0, 0, ("As", "Ah"))
        )

        self.assertNotEqual("raise_to", kind)

    def test_a_free_card_is_taken_rather_than_folded(self) -> None:
        kind, _ = bot.choose_action(observation(("fold", "check"), 0, 0, 0, ("7c", "2d")))

        self.assertEqual("check", kind)

    def test_a_worthless_hand_at_a_high_price_folds(self) -> None:
        kind, _ = bot.choose_action(observation(("fold", "call"), 0, 0, 19900, ("7c", "2d")))

        self.assertEqual("fold", kind)


class ActionShapeTest(unittest.TestCase):
    def test_a_raise_without_an_amount_is_refused(self) -> None:
        with self.assertRaises(bot.Refusal) as caught:
            bot.refuse_malformed_action({"type": "raise_to"})

        self.assertEqual("bot.malformed_action", caught.exception.code)

    def test_an_amount_on_anything_else_is_refused(self) -> None:
        for kind in ("fold", "check", "call"):
            with self.subTest(kind=kind), self.assertRaises(bot.Refusal):
                bot.refuse_malformed_action({"type": kind, "amount": 0})


class IsolatedModeTest(unittest.TestCase):
    """The python-3.13 pack runs the entrypoint as `python3 -I <bundle>/bot.py`.

    Isolated mode implies -P, so the script's directory is not on sys.path. A
    kit that grew a second module would pass every in-process test here and
    fail on the first real execution; this test is what notices.
    """

    def test_it_answers_each_message_before_the_next_one_is_written(self) -> None:
        """The controller writes one message and waits. So must the reader.

        Feeding a whole session in at once hides this completely: a reader that
        blocks until it has a full line's worth of bytes looks fine against a
        buffer that already holds them, and deadlocks against a controller that
        is waiting for the handshake before it writes anything else. That is
        `bot.handshake_timeout`, and a local match is where it shows up.
        """
        process = subprocess.Popen(
            [sys.executable, "-I", os.path.join(KIT_DIRECTORY, "bot.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        watchdog = threading.Timer(15.0, process.kill)
        watchdog.start()

        try:
            process.stdin.write(session_start())
            process.stdin.flush()
            self.assertIn(b"session_ready", process.stdout.readline())

            process.stdin.write(action_request())
            process.stdin.flush()
            self.assertIn(b"action_response", process.stdout.readline())

            process.stdin.close()
            self.assertEqual(0, process.wait(timeout=15))
        finally:
            watchdog.cancel()

            if process.poll() is None:
                process.kill()

            for stream in (process.stdin, process.stdout, process.stderr):
                if not stream.closed:
                    stream.close()

    def test_it_waits_on_a_stdin_pipe_left_in_non_blocking_mode(self) -> None:
        """An empty non-blocking pipe is not the end of the stream.

        BufferedReader.read1() returns None on EAGAIN, and `not None` is True,
        so a reader that only tests falsiness reads a momentarily-empty pipe as
        EOF: it exits 0 having written nothing at all, and the controller can
        only report bot.exited_before_ready with no diagnostic to explain it.
        Every in-process test misses this — an io.BytesIO cannot raise EAGAIN —
        so the pipe is created here and put in non-blocking mode deliberately.
        """
        read_end, write_end = os.pipe()
        os.set_blocking(read_end, False)

        process = subprocess.Popen(
            [sys.executable, "-I", os.path.join(KIT_DIRECTORY, "bot.py")],
            stdin=read_end,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        os.close(read_end)
        watchdog = threading.Timer(15.0, process.kill)
        watchdog.start()

        try:
            # Nothing to read yet. A bot that mistakes EAGAIN for EOF is already
            # gone by the time the first message is written.
            time.sleep(0.5)
            self.assertIsNone(process.poll(), "the bot exited before the first message")

            os.write(write_end, session_start())
            os.close(write_end)

            stdout, stderr = process.communicate(timeout=15)

            self.assertEqual(0, process.returncode, stderr.decode("utf-8"))
            self.assertIn(b"session_ready", stdout)
        finally:
            watchdog.cancel()

            if process.poll() is None:
                process.kill()

    def test_it_plays_a_session_as_the_runtime_pack_would_start_it(self) -> None:
        completed = subprocess.run(
            [sys.executable, "-I", os.path.join(KIT_DIRECTORY, "bot.py")],
            input=session_start() + action_request() + session_end(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
        )

        self.assertEqual(0, completed.returncode, completed.stderr.decode("utf-8"))
        self.assertEqual(2, len(completed.stdout.splitlines()))
        self.assertEqual(bot.ACTION_RESPONSE, responses(completed.stdout)[0]["schema"])


if __name__ == "__main__":
    unittest.main()
