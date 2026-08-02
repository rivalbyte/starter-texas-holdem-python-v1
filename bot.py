#!/usr/bin/env python3
"""RivalByte Texas Hold'em starter bot — Python, standard library only.

Read this file top to bottom once and you know the whole protocol:

  1. the controller writes one ``codesports.session_start.v2`` line to stdin;
  2. this bot answers with exactly one ``codesports.session_ready.v2`` line;
  3. the controller writes one ``codesports.action_request.v2`` line and waits;
  4. this bot answers with exactly one ``codesports.action_response.v2`` line;
  5. steps 3 and 4 repeat until a ``codesports.session_end.v2`` line arrives or
     the controller closes stdin, at which point this bot exits 0 in silence.

===============================================================================
 STDOUT IS THE PROTOCOL. IT IS NOT A LOG.
===============================================================================
Every byte this process writes to stdout is read as a protocol message. A
greeting, a ``print()`` left over from debugging, a stray blank line, or a
second answer to one request all forfeit the match — the controller reports
``bot.unsolicited_output``, ``bot.duplicate_response`` or
``bot.unexpected_message`` and the game is over before the cards matter.

Put diagnostics on **stderr**, which is captured, bounded and never parsed.
There is a ``log()`` helper below; use it. The one place stdout is written is
``write_line()``, and nothing else in this file may touch it.
===============================================================================

Assumption 8 of CS-03 restricts a starter kit to its language's standard
library, so this file carries its own parser rather than importing the
reference implementation in ``packages/protocol/python``. That is deliberate:
two independent parsers that agree on the shared fixture corpus are evidence;
one parser used twice is not. ``test_conformance.py`` holds this parser to
``packages/protocol/fixtures``.

Single file, on purpose. The ``python-3.13`` runtime pack runs this entrypoint
under ``python3 -I``, and isolated mode implies ``-P``: the script's own
directory is NOT on ``sys.path``, so a sibling ``protocol.py`` next to this
file would not be importable in production.
"""

from __future__ import annotations

import json
import os
import re
import sys
import traceback

# Identity, reported in session.ready for diagnostics only. Nothing in a match
# may branch on it. Kept in step with starter.json by a test.
CLIENT_NAME = "rivalbyte-python-starter"
CLIENT_VERSION = "1.0.0"

SESSION_START = "codesports.session_start.v2"
SESSION_READY = "codesports.session_ready.v2"
ACTION_REQUEST = "codesports.action_request.v2"
ACTION_RESPONSE = "codesports.action_response.v2"
SESSION_END = "codesports.session_end.v2"

# The schema id carries the protocol version, so a message this kit cannot
# speak is refused by its id before any of its body is read.
KNOWN_SCHEMA_IDS = frozenset(
    {SESSION_START, SESSION_READY, ACTION_REQUEST, ACTION_RESPONSE, SESSION_END}
)
KNOWN_FAMILIES = frozenset(
    {"session_start", "session_ready", "action_request", "action_response", "session_end"}
)
SCHEMA_ID_PATTERN = re.compile(r"^codesports\.([a-z][a-z_]*)\.v[1-9][0-9]*$")

# Transport bounds, one per schema id. The authoritative copy is
# packages/protocol/schemas/registry.json; a test asserts these agree with it.
MAX_BYTES = {
    SESSION_START: 4096,
    SESSION_READY: 1024,
    ACTION_REQUEST: 8192,
    ACTION_RESPONSE: 1024,
    SESSION_END: 4096,
}

# poker.MaxChips, poker.MaxSeatCount and the int64 range, restated from
# packages/protocol/schemas/common.schema.json.
MAX_CHIPS = 4503599627370496
MAX_SEAT = 9
MAX_HAND_NUMBER = 1000000
MAX_TIMEOUT_MILLIS = 3600000
INT64_MIN = -9223372036854775808
INT64_MAX = 9223372036854775807

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_INTERNAL = 2

# stderr is bounded by the runtime entrypoint's ring buffer (65536 bytes, 8192
# per line — packages/protocol/fixtures/bot-protocol/manifest.json). A
# diagnostic longer than a line bound would be truncated mid-word, so this kit
# truncates its own detail instead and keeps the code readable.
MAX_DIAGNOSTIC_DETAIL = 512


class Refusal(Exception):
    """A message this bot will not act on.

    Edge Cases row 8: a starter kit that receives something it does not
    understand exits non-zero with a clear diagnostic. It never guesses and
    never continues, because a guess reaches the engine as a real action.

    ``code`` is drawn from ``protocol_error_code`` in common.schema.json for a
    document this bot could not decode, and from ``bot_protocol_failure_code``
    for an action shape the controller would refuse. Two vocabularies, kept
    apart because they describe different faults.
    """

    def __init__(self, code: str, detail: str) -> None:
        super().__init__("%s: %s" % (code, detail))
        self.code = code
        self.detail = detail


# ---------------------------------------------------------------------------
# Framing
# ---------------------------------------------------------------------------


class LineReader:
    """One message is one line: UTF-8 JSON, no embedded newline, one 0x0A.

    The bound is checked while looking for the terminator, never after: a
    controller that never wrote 0x0A would otherwise be able to make this bot
    buffer without limit.
    """

    def __init__(self, stream) -> None:
        self._stream = stream
        self._buffer = bytearray()
        _require_blocking(stream)

    def read_line(self, max_bytes: int) -> bytes | None:
        """The next line without its terminator, or None at a clean end of stream."""
        while True:
            terminator = self._buffer.find(b"\n")

            if terminator >= 0:
                if terminator > max_bytes:
                    raise Refusal(
                        "bot.line_too_large",
                        "a line of %d bytes exceeds the %d-byte bound"
                        % (terminator, max_bytes),
                    )

                line = bytes(self._buffer[:terminator])
                del self._buffer[: terminator + 1]
                require_exact_framing(line)

                return line

            if len(self._buffer) > max_bytes:
                raise Refusal(
                    "bot.line_too_large",
                    "no terminator within the %d-byte bound" % max_bytes,
                )

            # read1(), never read(): read() blocks until it has the whole count
            # or the stream ends, so asking for a line's worth of bytes would
            # hang until the controller — which wrote one message and is
            # waiting for the answer — gave up. That is bot.handshake_timeout
            # on the very first message, and it is invisible to any test that
            # feeds a whole session in at once.
            chunk = self._stream.read1(max_bytes + 2 - len(self._buffer))

            # Empty means end of stream ONLY because __init__ forced the
            # descriptor into blocking mode; on a non-blocking one this same
            # branch is reached the instant the pipe is momentarily empty.
            if not chunk:
                if self._buffer:
                    # The bytes so far are not a message: a line the writer
                    # never finished is a line this bot never received.
                    raise Refusal(
                        "bot.line_unterminated",
                        "the stream ended in the middle of a line",
                    )

                return None

            self._buffer.extend(chunk)


def _require_blocking(stream) -> None:
    """Undo a stdin pipe left in non-blocking mode by whatever spawned this bot.

    A non-blocking read of an empty pipe does not wait — depending on the Python
    build it hands back ``b""`` or ``None``, and both are indistinguishable from
    a real end of stream at the call site. The bot then exits 0 having written
    nothing, and the controller can only report ``bot.exited_before_ready`` with
    no diagnostic to explain it. The controller writes one message and waits for
    the answer, so blocking is the correct behaviour at an empty pipe; asserting
    it here is cheaper and more certain than trying to tell EAGAIN from EOF.
    """
    try:
        os.set_blocking(stream.fileno(), True)
    except (AttributeError, OSError, ValueError):
        # An in-memory stream — the tests use one — has no descriptor and
        # cannot be non-blocking either.
        pass


def require_exact_framing(line: bytes) -> None:
    """A protocol line is the message and nothing else.

    CR is not a terminator, so a CRLF writer leaves 0x0D inside the JSON; and
    padding a line with spaces makes two writers of the same message produce
    different bytes. Both are refused rather than trimmed, as
    ``bot.malformed_line`` — the framing vocabulary of
    ``fixtures/bot-protocol/manifest.json``, which is what the controller and the
    other two kits report for the same bytes.

    0x0D is refused ANYWHERE rather than only at the ends: between two tokens a
    JSON scanner reads it as insignificant whitespace, so an ends-only check
    accepts a line the framing rules say carries an ordinary byte mid-message.
    """
    if b"\r" in line:
        raise Refusal("bot.malformed_line", "0x0D inside a line; CR is not a terminator")

    if line[:1] in (b" ", b"\t") or line[-1:] in (b" ", b"\t"):
        raise Refusal("bot.malformed_line", "the line is padded with whitespace")


# ---------------------------------------------------------------------------
# Strict JSON
# ---------------------------------------------------------------------------


def _reject_duplicate_keys(pairs):
    document = {}

    for key, value in pairs:
        if key in document:
            # Last-one-wins would let two readers of the same bytes disagree
            # about what the controller said.
            raise Refusal("json.duplicate_key", "member [%s] appears twice" % key)

        document[key] = value

    return document


def _reject_non_numbers(literal: str):
    raise Refusal("json.syntax", "[%s] is not a JSON number" % literal)


def _bounded_int(literal: str) -> int:
    value = int(literal)

    if value < INT64_MIN or value > INT64_MAX:
        raise Refusal("json.number_out_of_range", "[%s] does not fit in an int64" % literal)

    return value


_DECODER = json.JSONDecoder(
    object_pairs_hook=_reject_duplicate_keys,
    parse_constant=_reject_non_numbers,
    parse_int=_bounded_int,
)


def parse_document(line: bytes) -> dict:
    """Turn one framed line into a JSON object, refusing anything ambiguous."""
    require_exact_framing(line)

    try:
        text = line.decode("utf-8")
    except UnicodeDecodeError as error:
        raise Refusal("json.invalid_utf8", str(error)) from error

    try:
        value, consumed = _DECODER.raw_decode(text)
    except ValueError as error:
        raise Refusal("json.syntax", str(error)) from error

    if consumed != len(text):
        raise Refusal(
            "json.trailing_data", "%d bytes follow the document" % (len(text) - consumed)
        )

    if not isinstance(value, dict):
        raise Refusal("schema.type_mismatch", "a protocol message is a JSON object")

    return value


# ---------------------------------------------------------------------------
# Schema validation
#
# A shrunk-down validator over the members these three messages actually
# declare. It reports the same error codes the reference implementations do,
# because ``test_conformance.py`` holds it to the same fixture corpus and
# agreeing that something is bad is not the same as agreeing why.
# ---------------------------------------------------------------------------


def _string(pattern: str, max_length: int | None = None) -> dict:
    return {"kind": "string", "pattern": re.compile(pattern), "max_length": max_length}


def _integer(minimum: int, maximum: int) -> dict:
    return {"kind": "integer", "minimum": minimum, "maximum": maximum}


def _enum(*values: str) -> dict:
    return {"kind": "enum", "values": frozenset(values)}


def _const(value: str) -> dict:
    return {"kind": "const", "value": value}


def _array(items: dict, min_items: int, max_items: int) -> dict:
    return {"kind": "array", "items": items, "min_items": min_items, "max_items": max_items}


def _object(properties: dict, optional: tuple = ()) -> dict:
    return {"kind": "object", "properties": properties, "optional": frozenset(optional)}


_ULID = _string(r"^[0-9A-HJKMNP-TV-Z]{26}$")
_SLUG = _string(r"^[a-z0-9]+(-[a-z0-9]+)*$", 64)
_PLAYER_ID = _string(r"^[A-Za-z0-9_-]{1,64}$")
_CARD = _string(r"^[23456789TJQKA][cdhs]$")
_CHIPS = _integer(0, MAX_CHIPS)
_SEAT = _integer(0, MAX_SEAT)
_POSITIVE_INT64 = _integer(1, INT64_MAX)

_FAILURE_CODES = _enum(
    "bot.unsolicited_output",
    "bot.unexpected_message",
    "bot.duplicate_response",
    "bot.request_id_mismatch",
    "bot.session_id_mismatch",
    "bot.malformed_line",
    "bot.malformed_action",
    "bot.line_too_large",
    "bot.line_unterminated",
    "bot.handshake_timeout",
    "bot.response_timeout",
    "bot.startup_failed",
    "bot.exited_before_ready",
    "bot.exited_during_request",
    "bot.exited_nonzero",
    "bot.stream_closed",
)

SESSION_START_SCHEMA = _object(
    {
        "schema": _const(SESSION_START),
        "session_id": _ULID,
        "game": _SLUG,
        "competitive_ruleset": _object({"key": _SLUG, "revision": _POSITIVE_INT64}),
        "seat": _SEAT,
        "player_id": _PLAYER_ID,
        "table": _array(_object({"seat": _SEAT, "player_id": _PLAYER_ID}), 2, 10),
        "configuration": _object(
            {
                "starting_stack": _CHIPS,
                "small_blind": _CHIPS,
                "big_blind": _CHIPS,
                "hand_cap": _integer(1, MAX_HAND_NUMBER),
            }
        ),
        "action_timeout_millis": _integer(1, MAX_TIMEOUT_MILLIS),
    }
)

ACTION_REQUEST_SCHEMA = _object(
    {
        "schema": _const(ACTION_REQUEST),
        "session_id": _ULID,
        "request_id": _POSITIVE_INT64,
        "deadline_millis": _integer(1, MAX_TIMEOUT_MILLIS),
        "observation": _object(
            {
                "hand_number": _integer(1, MAX_HAND_NUMBER),
                "betting_round": _enum("preflop", "flop", "turn", "river"),
                "button_seat": _SEAT,
                "acting_seat": _SEAT,
                "board": _array(_CARD, 0, 5),
                "hole_cards": _array(_CARD, 2, 2),
                "seats": _array(
                    _object(
                        {
                            "seat": _SEAT,
                            "player_id": _PLAYER_ID,
                            "stack": _CHIPS,
                            "committed_this_round": _CHIPS,
                            "committed_this_hand": _CHIPS,
                            "status": _enum("active", "folded", "all_in"),
                        }
                    ),
                    2,
                    10,
                ),
                "pot": _object(
                    {
                        "total": _CHIPS,
                        "layers": _array(
                            _object(
                                {
                                    "amount": _CHIPS,
                                    "eligible_seats": _array(_SEAT, 1, 10),
                                }
                            ),
                            0,
                            10,
                        ),
                    }
                ),
                "to_call": _CHIPS,
                "legal_actions": _object(
                    {
                        "kinds": _array(
                            _enum("fold", "check", "call", "raise_to"), 1, 3
                        ),
                        "min_raise_to": _CHIPS,
                        "max_raise_to": _CHIPS,
                    }
                ),
            }
        ),
    }
)

SESSION_END_SCHEMA = _object(
    {
        "schema": _const(SESSION_END),
        "session_id": _ULID,
        "reason": _enum("completed", "forfeit", "aborted"),
        "standings": _array(
            _object({"seat": _SEAT, "player_id": _PLAYER_ID, "final_stack": _CHIPS}), 2, 10
        ),
        "failure": _object({"code": _FAILURE_CODES, "seat": _SEAT}),
    },
    optional=("failure",),
)

SCHEMAS = {
    SESSION_START: SESSION_START_SCHEMA,
    ACTION_REQUEST: ACTION_REQUEST_SCHEMA,
    SESSION_END: SESSION_END_SCHEMA,
}


def validate(value, node: dict, path: str = "") -> None:
    kind = node["kind"]

    if kind == "const":
        if value != node["value"]:
            raise Refusal(
                "schema.const_mismatch", "%s is not [%s]" % (path, node["value"])
            )

        return

    if kind == "enum":
        if not isinstance(value, str):
            raise Refusal("schema.type_mismatch", "%s is not a string" % path)

        if value not in node["values"]:
            raise Refusal("schema.enum_mismatch", "%s holds an unknown value" % path)

        return

    if kind == "string":
        if not isinstance(value, str):
            raise Refusal("schema.type_mismatch", "%s is not a string" % path)

        if node["max_length"] is not None and len(value) > node["max_length"]:
            raise Refusal("schema.length_out_of_range", "%s is too long" % path)

        if node["pattern"].match(value) is None:
            raise Refusal("schema.pattern_mismatch", "%s does not match its pattern" % path)

        return

    if kind == "integer":
        # A JSON boolean is a Python bool, and a bool is an int. Left unchecked,
        # `"seat": true` would validate as seat 1.
        if isinstance(value, bool) or not isinstance(value, int):
            raise Refusal("schema.type_mismatch", "%s is not an integer" % path)

        if value < node["minimum"] or value > node["maximum"]:
            raise Refusal("schema.value_out_of_range", "%s is out of range" % path)

        return

    if kind == "array":
        if not isinstance(value, list):
            raise Refusal("schema.type_mismatch", "%s is not an array" % path)

        if len(value) < node["min_items"] or len(value) > node["max_items"]:
            raise Refusal(
                "schema.item_count_out_of_range", "%s holds %d items" % (path, len(value))
            )

        for index, item in enumerate(value):
            validate(item, node["items"], "%s[%d]" % (path, index))

        return

    if not isinstance(value, dict):
        raise Refusal("schema.type_mismatch", "%s is not an object" % path)

    for name in node["properties"]:
        if name not in value and name not in node["optional"]:
            raise Refusal("schema.missing_field", "%s/%s is absent" % (path, name))

    for name in value:
        if name not in node["properties"]:
            # additionalProperties: false everywhere. A member this kit does not
            # know is a member it cannot honour.
            raise Refusal("schema.unknown_field", "%s/%s is not a member" % (path, name))

    for name, child in node["properties"].items():
        if name in value:
            validate(value[name], child, "%s/%s" % (path, name))


def read_message(line: bytes, accepted: frozenset, expected: str) -> dict:
    """Decode one line and hold it to the schema this position expects."""
    document = parse_document(line)

    if "schema" not in document:
        raise Refusal("schema.missing_field", "the line has no `schema` member")

    claimed = document["schema"]

    if not isinstance(claimed, str):
        raise Refusal("schema.type_mismatch", "`schema` is not a string")

    if claimed not in accepted:
        match = SCHEMA_ID_PATTERN.match(claimed)

        # Version skew is decided by the id and nothing else, because the
        # protocol version lives in the id. A family this kit speaks at a
        # version it does not is "I cannot read you"; anything else is held to
        # the schema this position promised, and fails its `schema` const.
        if match is not None and match.group(1) in KNOWN_FAMILIES and claimed not in KNOWN_SCHEMA_IDS:
            raise Refusal("schema.unknown_schema", "unknown schema id [%s]" % claimed)

        raise Refusal(
            "schema.const_mismatch",
            "expected [%s] here, the line claims [%s]" % (expected, claimed),
        )

    if len(line) > MAX_BYTES[claimed]:
        raise Refusal(
            "payload.too_large",
            "a %d-byte [%s] exceeds its %d-byte bound"
            % (len(line), claimed, MAX_BYTES[claimed]),
        )

    validate(document, SCHEMAS[claimed])

    return document


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def refuse_malformed_action(action: dict) -> None:
    """`amount` is present if and only if `type` is raise_to.

    The schema cannot say that — if/then is outside the validated keyword
    subset — so it is enforced here, exactly as the controller enforces it.
    A call carrying an amount is not a harmless extra: it is a second source of
    truth about how many chips moved.
    """
    kind = action.get("type")

    if kind not in ("fold", "check", "call", "raise_to"):
        raise Refusal("bot.malformed_action", "[%s] is not an action type" % kind)

    has_amount = "amount" in action

    if kind == "raise_to" and not has_amount:
        raise Refusal("bot.malformed_action", "a raise_to must name the total to raise to")

    if kind != "raise_to" and has_amount:
        raise Refusal("bot.malformed_action", "a %s cannot carry an amount" % kind)

    if has_amount:
        amount = action["amount"]

        if isinstance(amount, bool) or not isinstance(amount, int):
            raise Refusal("bot.malformed_action", "amount is not an integer")

        if amount < 0 or amount > MAX_CHIPS:
            raise Refusal("bot.malformed_action", "amount is outside the chip bound")


def encode_line(message: dict, schema_id: str) -> bytes:
    """One message, compact, UTF-8, one trailing 0x0A and nothing else."""
    line = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    if len(line) > MAX_BYTES[schema_id]:
        raise Refusal(
            "payload.too_large",
            "a %d-byte [%s] exceeds its %d-byte bound"
            % (len(line), schema_id, MAX_BYTES[schema_id]),
        )

    return line + b"\n"


def ready_message(session_id: str) -> dict:
    return {
        "schema": SESSION_READY,
        "session_id": session_id,
        "client": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
    }


def response_message(request: dict, kind: str, amount: int | None) -> dict:
    action = {"type": kind} if amount is None else {"type": kind, "amount": amount}
    refuse_malformed_action(action)

    return {
        "schema": ACTION_RESPONSE,
        "session_id": request["session_id"],
        "request_id": request["request_id"],
        "action": action,
    }


def write_line(stdout, line: bytes) -> None:
    """The only function in this file that may write to stdout."""
    stdout.write(line)
    stdout.flush()


def log(stderr, message: str) -> None:
    """Diagnostics go here. Never to stdout."""
    stderr.write("[%s] %s\n" % (CLIENT_NAME, message[:MAX_DIAGNOSTIC_DETAIL]))
    stderr.flush()


# ---------------------------------------------------------------------------
# Strategy
#
# This is the part to replace. It is a starting point, not a good poker
# player: it ranks its two cards, raises small with a strong one, takes a free
# card when it can, calls when the price is low, and folds otherwise.
# ---------------------------------------------------------------------------

RANKS = "23456789TJQKA"
RAISE_THRESHOLD = 0.75
CALL_THRESHOLD = 0.45
CHEAP_CALL_FRACTION = 20


def hand_strength(hole_cards: list) -> float:
    """A crude 0..1 score for two hole cards. Ignores the board entirely."""
    high, low = sorted((RANKS.index(card[0]) for card in hole_cards), reverse=True)
    score = 0.5 * (high / 12.0) + 0.2 * (low / 12.0)

    if hole_cards[0][0] == hole_cards[1][0]:
        score += 0.35

    if hole_cards[0][1] == hole_cards[1][1]:
        score += 0.1

    return min(score, 1.0)


def raise_target(min_raise_to: int, max_raise_to: int) -> int:
    """A quarter of the way up the legal band, clamped into it.

    A raise outside ``[min_raise_to, max_raise_to]`` is illegal and is never
    clamped by the engine — it forfeits — so it is clamped here instead.
    """
    target = min_raise_to + (max_raise_to - min_raise_to) // 4

    return max(min_raise_to, min(target, max_raise_to))


def choose_action(observation: dict) -> tuple:
    """Pick one action that the observation itself declares legal."""
    legal = observation["legal_actions"]
    kinds = legal["kinds"]
    min_raise_to = legal["min_raise_to"]
    max_raise_to = legal["max_raise_to"]
    to_call = observation["to_call"]
    strength = hand_strength(observation["hole_cards"])
    stack = _acting_stack(observation)

    preferences = []

    # Both bounds are zero when raising is illegal, so a raise is only ever
    # considered when the band is real.
    if strength >= RAISE_THRESHOLD and 0 < min_raise_to <= max_raise_to:
        preferences.append(("raise_to", raise_target(min_raise_to, max_raise_to)))

    preferences.append(("check", None))

    if to_call == 0 or strength >= CALL_THRESHOLD or to_call * CHEAP_CALL_FRACTION <= stack:
        preferences.append(("call", None))

    preferences.append(("fold", None))

    for kind, amount in preferences:
        if kind in kinds:
            return kind, amount

    # The engine always offers fold (CS-02 assumption 5), so this is
    # unreachable in a real match. Refusing beats guessing if it ever is not.
    raise Refusal("bot.malformed_action", "no preferred action is legal here")


def _acting_stack(observation: dict) -> int:
    for seat in observation["seats"]:
        if seat["seat"] == observation["acting_seat"]:
            return seat["stack"]

    return 0


# ---------------------------------------------------------------------------
# The session loop
# ---------------------------------------------------------------------------


def run(stdin, stdout, stderr) -> int:
    reader = LineReader(stdin)

    try:
        line = reader.read_line(MAX_BYTES[SESSION_START])

        if line is None:
            # Nothing was ever asked, so nothing is owed. Exit quietly: writing
            # a complaint to stdout here is the classic way to forfeit.
            return EXIT_OK

        start = read_message(line, frozenset({SESSION_START}), SESSION_START)
        session_id = start["session_id"]

        write_line(stdout, encode_line(ready_message(session_id), SESSION_READY))
        log(stderr, "seat %d in session %s" % (start["seat"], session_id))

        accepted = frozenset({ACTION_REQUEST, SESSION_END})

        while True:
            line = reader.read_line(MAX_BYTES[ACTION_REQUEST])

            if line is None:
                # Clean shutdown: the controller closed stdin between messages.
                # Nothing further goes to stdout.
                log(stderr, "stdin closed; shutting down")

                return EXIT_OK

            message = read_message(line, accepted, ACTION_REQUEST)

            if message["session_id"] != session_id:
                # session_id is a constant for the rest of the stream. A line
                # naming another session is a line meant for another process.
                raise Refusal(
                    "schema.const_mismatch",
                    "session %s is not this session" % message["session_id"],
                )

            if message["schema"] == SESSION_END:
                _report_end(stderr, message)

                return EXIT_OK

            kind, amount = choose_action(message["observation"])
            write_line(stdout, encode_line(response_message(message, kind, amount), ACTION_RESPONSE))
    except Refusal as refusal:
        log(stderr, "refused: %s" % refusal)

        return EXIT_REFUSED
    except Exception:  # noqa: BLE001 - a crash must still explain itself on stderr
        log(stderr, "internal error")
        stderr.write(traceback.format_exc())
        stderr.flush()

        return EXIT_INTERNAL


def _report_end(stderr, message: dict) -> None:
    failure = message.get("failure")
    detail = "" if failure is None else " (%s, seat %d)" % (failure["code"], failure["seat"])
    log(stderr, "session ended: %s%s" % (message["reason"], detail))


if __name__ == "__main__":
    sys.exit(run(sys.stdin.buffer, sys.stdout.buffer, sys.stderr))
