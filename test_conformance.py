"""Holds this kit's parser to the shared fixture corpus.

The kit carries its own parser (CS-03 assumption 8), so the only thing that
makes it a *conformant* parser rather than a second opinion is being judged
against the same bytes the Go, PHP and Python reference implementations are
judged against. Every expectation below is read out of
``packages/protocol/fixtures`` and ``packages/source-intake`` — none of it is
written down twice.

These tests need the repository. A participant who downloaded the kit on its
own has ``test_bot.py``, which needs nothing; this module skips itself when the
corpus is not on disk. Point ``RIVALBYTE_PROTOCOL`` at
``packages/protocol`` to run it from elsewhere.

    python3 -m unittest discover -v
"""

from __future__ import annotations

import json
import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bot  # noqa: E402
from test_bot import play, responses  # noqa: E402

KIT_DIRECTORY = Path(__file__).resolve().parent


def _find_protocol() -> Path | None:
    override = os.environ.get("RIVALBYTE_PROTOCOL")

    if override:
        return Path(override)

    for candidate in KIT_DIRECTORY.parents:
        protocol = candidate / "packages" / "protocol"

        if (protocol / "fixtures" / "bot-protocol" / "manifest.json").is_file():
            return protocol

    return None


PROTOCOL = _find_protocol()
HAS_CORPUS = PROTOCOL is not None
WHY_SKIPPED = "the shared fixture corpus is not on disk; set RIVALBYTE_PROTOCOL"

if HAS_CORPUS:
    FIXTURES = PROTOCOL / "fixtures"
    DOCUMENTS = json.loads((FIXTURES / "manifest.json").read_bytes())
    BOT_PROTOCOL = json.loads((FIXTURES / "bot-protocol" / "manifest.json").read_bytes())
    REGISTRY = json.loads((PROTOCOL / "schemas" / "registry.json").read_bytes())
    COMMON = json.loads((PROTOCOL / "schemas" / "common.schema.json").read_bytes())
    RUNTIME_PACKS = json.loads(
        (PROTOCOL.parent / "source-intake" / "runtime-packs.json").read_bytes()
    )

METADATA = json.loads((KIT_DIRECTORY / "starter.json").read_bytes())

# The kit reads these three; the rest of the corpus is the other direction.
INBOUND_FAMILIES = ("session_start", "action_request", "session_end")


def fixture_line(relative: str) -> bytes:
    """One fixture as one framed line. Fixtures are byte-exact and compact."""
    return (FIXTURES / relative).read_bytes().rstrip(b"\n") + b"\n"


def valid_session_start() -> bytes:
    return fixture_line("valid/session-start-v2-heads-up.json")


def inbound_cases():
    for case in DOCUMENTS["cases"]:
        family = case["schema"].split(".")[1]

        if family in INBOUND_FAMILIES:
            yield case


@unittest.skipUnless(HAS_CORPUS, WHY_SKIPPED)
class DocumentCorpusTest(unittest.TestCase):
    """Every inbound document in the corpus, at the position it belongs to.

    ``outcome: reject`` names the exact code, because agreeing that something
    is bad is not the same as agreeing why — that is the whole point of the
    manifest, and a kit that reported one code for everything would pass a
    weaker test and still mislead the author reading its stderr.
    """

    def test_the_corpus_covers_every_inbound_family(self) -> None:
        families = {case["schema"].split(".")[1] for case in inbound_cases()}

        self.assertEqual(set(INBOUND_FAMILIES), families)

    def test_each_case_lands_on_its_declared_outcome(self) -> None:
        for case in inbound_cases():
            with self.subTest(case=case["name"], error=case.get("error")):
                first = case["schema"].startswith("codesports.session_start.")
                line = fixture_line(case["file"])
                stdin = line if first else valid_session_start() + line

                code, stdout, stderr = play(stdin)

                if case["outcome"] == "accept":
                    self.assertEqual(bot.EXIT_OK, code, stderr)
                    continue

                self.assertEqual(bot.EXIT_REFUSED, code, stderr)
                self.assertIn(case["error"], stderr)

                # Refusing means refusing: no action ever reaches the engine.
                self.assertEqual([], responses(stdout))

    def test_an_accepted_request_is_answered_and_an_accepted_end_is_not(self) -> None:
        for case in inbound_cases():
            if case["outcome"] != "accept":
                continue

            if case["schema"].startswith("codesports.session_start."):
                continue

            with self.subTest(case=case["name"]):
                _, stdout, _ = play(valid_session_start() + fixture_line(case["file"]))
                answered = len(responses(stdout))

                self.assertEqual(
                    1 if case["schema"].startswith("codesports.action_request.") else 0,
                    answered,
                )

    def test_an_accepted_start_produces_the_handshake_and_nothing_else(self) -> None:
        for case in inbound_cases():
            if case["outcome"] != "accept":
                continue

            if not case["schema"].startswith("codesports.session_start."):
                continue

            with self.subTest(case=case["name"]):
                code, stdout, _ = play(fixture_line(case["file"]))

                self.assertEqual(bot.EXIT_OK, code)
                self.assertEqual(1, len(stdout.splitlines()))
                self.assertEqual(bot.SESSION_READY, json.loads(stdout)["schema"])


@unittest.skipUnless(HAS_CORPUS, WHY_SKIPPED)
class StarterKitCorpusTest(unittest.TestCase):
    """Edge Cases row 8, as the bot-protocol manifest states it for a kit."""

    def test_it_exits_non_zero_in_silence_on_a_message_it_does_not_understand(self) -> None:
        for case in BOT_PROTOCOL["starter_kit_cases"]:
            with self.subTest(case=case["name"]):
                code, stdout, stderr = play(fixture_line(case["file"]))

                self.assertNotEqual(0, code)
                self.assertEqual(b"", stdout)
                self.assertIn(case["expected_stderr_names"], stderr)

    def test_the_two_cases_are_told_apart(self) -> None:
        """A version this kit cannot speak is not the same fault as a message
        that is not the one promised here, and the corpus names both."""
        codes = {case["name"]: case["expected_stderr_names"] for case in BOT_PROTOCOL["starter_kit_cases"]}

        self.assertEqual("schema.unknown_schema", codes["starter-kit-unknown-protocol-version"])
        self.assertEqual("schema.const_mismatch", codes["starter-kit-unknown-message-type"])


@unittest.skipUnless(HAS_CORPUS, WHY_SKIPPED)
class ActionShapeCorpusTest(unittest.TestCase):
    """The amount coupling, judged on the same five lines the controller uses."""

    def test_every_line_case_lands_on_its_declared_outcome(self) -> None:
        for case in BOT_PROTOCOL["line_cases"]:
            with self.subTest(case=case["name"]):
                document = json.loads((FIXTURES / "bot-protocol" / case["file"]).read_bytes())

                if case["outcome"] == "accept":
                    bot.refuse_malformed_action(document["action"])
                    continue

                with self.assertRaises(bot.Refusal) as caught:
                    bot.refuse_malformed_action(document["action"])

                self.assertEqual(case["error"], caught.exception.code)

    def test_the_kit_cannot_emit_any_of_the_rejected_shapes(self) -> None:
        """The encoder runs the same check, so a strategy change cannot smuggle
        an amount onto a call."""
        rejected = {
            json.loads((FIXTURES / "bot-protocol" / case["file"]).read_bytes())["action"]["type"]
            for case in BOT_PROTOCOL["line_cases"]
            if case["outcome"] == "reject"
        }
        request = json.loads(fixture_line("valid/action-request-v2-preflop-heads-up.json"))

        for kind in rejected - {"raise_to"}:
            with self.subTest(kind=kind), self.assertRaises(bot.Refusal):
                bot.response_message(request, kind, 400)


@unittest.skipUnless(HAS_CORPUS, WHY_SKIPPED)
class ResponseShapeTest(unittest.TestCase):
    def test_an_emitted_response_has_the_members_the_corpus_records(self) -> None:
        for name in ("preflop-heads-up", "worst-case"):
            with self.subTest(request=name):
                _, stdout, _ = play(
                    valid_session_start() + fixture_line("valid/action-request-v2-%s.json" % name)
                )
                answer = responses(stdout)[0]
                recorded = json.loads(
                    fixture_line("valid/action-response-v2-%s.json" % answer["action"]["type"])
                )

                self.assertEqual(list(recorded), list(answer))
                self.assertEqual(list(recorded["action"]), list(answer["action"]))

    def test_the_handshake_has_the_members_the_corpus_records(self) -> None:
        _, stdout, _ = play(valid_session_start())
        recorded = json.loads(fixture_line("valid/session-ready-v2-with-client.json"))
        handshake = json.loads(stdout)

        self.assertEqual(list(recorded), list(handshake))
        self.assertEqual(list(recorded["client"]), list(handshake["client"]))

    def test_it_plays_only_what_the_observation_declared_legal(self) -> None:
        for name in ("preflop-heads-up", "worst-case"):
            with self.subTest(request=name):
                request = json.loads(fixture_line("valid/action-request-v2-%s.json" % name))
                legal = request["observation"]["legal_actions"]

                _, stdout, _ = play(valid_session_start() + fixture_line(
                    "valid/action-request-v2-%s.json" % name
                ))
                action = responses(stdout)[0]["action"]

                self.assertIn(action["type"], legal["kinds"])

                if action["type"] == "raise_to":
                    self.assertGreaterEqual(action["amount"], legal["min_raise_to"])
                    self.assertLessEqual(action["amount"], legal["max_raise_to"])


@unittest.skipUnless(HAS_CORPUS, WHY_SKIPPED)
class DeadlineTest(unittest.TestCase):
    """A request has to be answered inside the budget it names.

    ``deadline_millis`` is advisory — the controller measures the real elapsed
    time outside the bot — so this measures from outside too.
    """

    TIGHT_BOUND_MILLIS = 200

    def test_every_valid_request_is_answered_inside_its_own_deadline(self) -> None:
        for name in ("preflop-heads-up", "worst-case"):
            with self.subTest(request=name):
                line = fixture_line("valid/action-request-v2-%s.json" % name)
                declared = json.loads(line)["deadline_millis"]

                started = time.monotonic()
                _, stdout, _ = play(valid_session_start() + line)
                elapsed = (time.monotonic() - started) * 1000.0

                self.assertEqual(1, len(responses(stdout)))
                self.assertLess(elapsed, declared)
                self.assertLess(elapsed, self.TIGHT_BOUND_MILLIS)


@unittest.skipUnless(HAS_CORPUS, WHY_SKIPPED)
class RegistryDriftTest(unittest.TestCase):
    """The kit restates a handful of platform constants. These fail if it drifts."""

    def test_every_line_bound_is_the_registry_bound(self) -> None:
        bounds = {row["id"]: row["max_bytes"] for row in REGISTRY["schemas"]}

        for schema_id, max_bytes in bot.MAX_BYTES.items():
            with self.subTest(schema=schema_id):
                self.assertEqual(bounds[schema_id], max_bytes)

    def test_the_kit_knows_every_bot_protocol_schema_id(self) -> None:
        registered = {row["id"] for row in REGISTRY["schemas"] if row["status"] != "retired"}

        self.assertTrue(bot.KNOWN_SCHEMA_IDS.issubset(registered))
        self.assertEqual(bot.KNOWN_SCHEMA_IDS, frozenset(bot.MAX_BYTES))

    def test_the_value_bounds_are_the_shared_ones(self) -> None:
        definitions = COMMON["$defs"]

        self.assertEqual(definitions["chips"]["maximum"], bot.MAX_CHIPS)
        self.assertEqual(definitions["seat"]["maximum"], bot.MAX_SEAT)
        self.assertEqual(definitions["positive_int64"]["maximum"], bot.INT64_MAX)

    def test_the_failure_vocabulary_is_the_shared_one(self) -> None:
        declared = set(definitions_of("bot_protocol_failure_code"))

        self.assertEqual(declared, set(bot.SESSION_END_SCHEMA["properties"]["failure"]["properties"]["code"]["values"]))
        self.assertEqual(declared, set(BOT_PROTOCOL["failure_codes"]))

    def test_the_metadata_declares_the_schema_ids_the_kit_uses(self) -> None:
        self.assertEqual(sorted(bot.SCHEMAS), sorted(METADATA["protocol"]["reads"]))
        self.assertEqual(
            sorted([bot.SESSION_READY, bot.ACTION_RESPONSE]),
            sorted(METADATA["protocol"]["writes"]),
        )


def definitions_of(name: str):
    return COMMON["$defs"][name]["enum"]


@unittest.skipUnless(HAS_CORPUS, WHY_SKIPPED)
class RuntimePackTest(unittest.TestCase):
    """Task 7: version metadata compatible with the runtime pack registry."""

    def setUp(self) -> None:
        self.pack = next(
            pack
            for pack in RUNTIME_PACKS["packs"]
            if pack["reference"] == METADATA["runtime_pack"]
        )

    def test_the_pack_it_targets_is_one_the_platform_offers(self) -> None:
        self.assertEqual("available", self.pack["status"])
        self.assertEqual(self.pack["language"], METADATA["language"])
        self.assertEqual(self.pack["language_version"], METADATA["language_version"])
        self.assertEqual(
            "%s-%s" % (METADATA["language"], METADATA["language_version"]),
            METADATA["runtime_pack"],
        )

    def test_the_entrypoint_carries_an_extension_the_pack_accepts(self) -> None:
        entrypoint = METADATA["entrypoint"]
        extension = entrypoint.rsplit(".", 1)[-1]

        self.assertIn(extension, self.pack["entrypoint_extensions"])
        self.assertTrue((KIT_DIRECTORY / entrypoint).is_file())

    def test_the_entrypoint_is_one_file_because_the_pack_isolates_it(self) -> None:
        """-I implies -P: the script's directory is not on sys.path, so a
        sibling module would not be importable in production."""
        self.assertIn("-I", self.pack["argv_template"])

        modules = sorted(
            path.name
            for path in KIT_DIRECTORY.glob("*.py")
            if not path.name.startswith("test_")
        )
        self.assertEqual([METADATA["entrypoint"]], modules)

    def test_the_kit_ships_no_dependencies(self) -> None:
        self.assertEqual([], METADATA["dependencies"])
        self.assertFalse((KIT_DIRECTORY / "requirements.txt").exists())

    def test_the_identity_it_reports_is_the_identity_it_declares(self) -> None:
        self.assertEqual(METADATA["name"], bot.CLIENT_NAME)
        self.assertEqual(METADATA["version"], bot.CLIENT_VERSION)


if __name__ == "__main__":
    unittest.main()
