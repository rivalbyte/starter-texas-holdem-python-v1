# Python starter kit — Texas Hold'em

> **OFFICIAL TEMPLATE — READ ONLY**
>
> This repository is generated from the
> [RivalByte monorepo](https://github.com/SanderMuller/rivalbyte). Report issues and propose
> changes there. Repositories created with GitHub's **Use this template** action are yours to edit.

## Edit for free in the browser

1. Open your repository at `https://github.dev/OWNER/REPOSITORY`.
2. Change the strategy file called out below.
3. Commit and push the change from the Source Control view.
4. Return to RivalByte and validate that exact pushed commit or run a practice match.
5. Submit the exact commit only when its remote validation is ready.

`github.dev` is an editor: it has no terminal and cannot run this bot, its tests, or a practice
match. RivalByte runs those remotely. Commit and push before validating or submitting; browser
storage and uncommitted changes are invisible to RivalByte. Codespaces is optional and uses your
GitHub allowance or your organization's configured billing.

## Develop locally

1. Clone with GitHub Desktop on macOS or Windows, or use Git:
   `git clone https://github.com/OWNER/REPOSITORY.git`.
2. Open the cloned directory in desktop VS Code.
3. Run `bin/rivalbyte doctor` (Windows: `bin\rivalbyte.cmd doctor`).
4. Run `bin/rivalbyte test`, then `bin/rivalbyte match baseline` when the local
   `codesports` runner is installed.
5. Commit and push, then validate the exact commit on RivalByte.

The four `.vscode/tasks.json` tasks wrap those commands for desktop VS Code. They do not run in
`github.dev`. Local results are advisory; RivalByte's remote validation is authoritative.

**Spec:** CS-03 — Bot Protocol, Local Runner, and Starter Kits.
**Runtime pack:** `python-3.13` (`packages/source-intake/runtime-packs.json`).

A complete bot in one file. It speaks bot protocol v2, plays only actions the
observation declares legal, and folds a lot. Replace the strategy; keep the
loop.

```text
bot.py               the entrypoint — parser, session loop, strategy
bot.json             participant submission manifest consumed by RivalByte
.rivalbyte-template.json  official template identity and compatible protocols
starter.json         internal conformance metadata used while publishing
test_bot.py          the kit's own tests; need nothing but Python
test_conformance.py  the same parser against the shared fixture corpus
```

No dependencies. There is no `requirements.txt` and nothing to install:
CS-03 assumption 8 restricts a starter kit to the standard library, which is
also why the tests run with no network access.

## Run it locally

The local runner plays a real match — the production match controller, the real
engine, the real protocol — with each bot as an ordinary child process. Run it
from `services/local-runner`:

```bash
cd services/local-runner
go run ./cmd/codesports run \
  --game texas-holdem \
  --bot '["python3","-I","../../starter-kits/texas-holdem/v1/python/bot.py"]' \
  --bot '["python3","-I","../../starter-kits/texas-holdem/v1/python/bot.py"]' \
  --mirrored
```

That plays this kit against itself and then replays the same seed with the
seats swapped. Artifacts land in `codesports-run/` — `series.json`, then
`game-1/` with `accepted-actions.jsonl`, `events.jsonl`, `diagnostics.jsonl`
and `metrics.json`. The directory must not already hold a game.

`--bot` values are argv arrays, not shell strings: quotes, `$`, backticks and
`|` are ordinary bytes and no shell ever sees them. The JSON form above is
argv element for element; `--bot "python3 -I ../../starter-kits/texas-holdem/v1/python/bot.py"`
is the same thing split on whitespace.

`-I` is not decoration. It is the flag the `python-3.13` runtime pack starts
this entrypoint with, and it changes what the interpreter will import — see
[One file, on purpose](#one-file-on-purpose). Running locally without it can
make a broken kit look fine.

## Run its tests

```bash
cd starter-kits/texas-holdem/v1/python
python3 -m unittest discover -v
```

45 tests, well under a second, no network and no services.

`test_bot.py` needs nothing outside this directory — a participant who
downloaded the kit on its own gets a suite that passes.

`test_conformance.py` needs the repository, because it drives
`packages/protocol/fixtures`: every inbound document case in
`fixtures/manifest.json`, the two starter-kit cases and the five action-shape
cases in `fixtures/bot-protocol/manifest.json`, the transport bounds in
`schemas/registry.json`, and the pack definition in
`packages/source-intake/runtime-packs.json`. It skips itself when the corpus is
not on disk; point `RIVALBYTE_PROTOCOL` at `packages/protocol` to run it from
somewhere else.

```bash
python3 -m unittest test_bot -v          # the kit alone
python3 -m unittest test_conformance -v  # against the shared corpus
```

## stdout is the protocol

Every byte on stdout is read as a protocol message. A startup banner, a
leftover `print()`, an extra blank line, or a second answer to one request all
forfeit the match — the controller reports `bot.unsolicited_output`,
`bot.duplicate_response` or `bot.unexpected_message` and the game is over
before the cards matter.

Diagnostics go to **stderr**, which is captured into a bounded buffer (64 KiB,
8 KiB per line) and never parsed. `bot.py` has a `log()` helper; use it.
Truncation is not a failure — a bot that logs too much has broken no rule.

```python
print("my turn")            # forfeits the match
log(stderr, "my turn")      # fine
```

## What the bot does

| Step | Message |
|---|---|
| 1 | reads one `codesports.session_start.v2` |
| 2 | writes one `codesports.session_ready.v2` |
| 3 | reads one `codesports.action_request.v2` |
| 4 | writes one `codesports.action_response.v2` |
| 5 | 3–4 repeat until `codesports.session_end.v2` or stdin closes |

One request is outstanding at a time. A bot that has not been asked has
nothing to say.

That also constrains how you read. The controller writes one message and then
waits, so a reader that blocks until it has a whole line's worth of bytes —
`stdin.read(n)` rather than `read1(n)` — deadlocks on the very first message
and forfeits with `bot.handshake_timeout`. Feeding a whole session into the
bot at once hides this completely; `test_bot.py` writes one message and waits
for the answer, the way the controller does.

**Clean shutdown.** When the controller closes stdin, or sends a session end,
the bot exits `0` and writes nothing further. Anything else it exits non-zero:
`1` when it refused a message it could not understand, `2` on an internal
error. Both explain themselves on stderr first. It never guesses and never
continues — a guess reaches the engine as a real action.

## The strategy

`choose_action()` is the part to replace, and it is about thirty lines. It
scores the two hole cards, ignores the board entirely, raises small with a
strong hand, takes a free card when checking is legal, calls when the price is
low, and folds otherwise. It is a starting point, not a poker player.

Whatever replaces it, keep the shape of the ending:

```python
for kind, amount in preferences:
    if kind in kinds:
        return kind, amount
```

An action outside `legal_actions.kinds`, or a `raise_to` outside
`[min_raise_to, max_raise_to]`, is illegal and is **never clamped** by the
engine — it forfeits. Both bounds are zero when raising is illegal, so check
the band before you use it. `amount` is a raise *to*: the total commitment for
this betting round, not the increment. And `amount` is present if and only if
the action is a `raise_to`; a call carrying an amount is
`bot.malformed_action`, not a harmless extra.

`deadline_millis` is advisory. The controller measures the real elapsed time
outside the bot, so you cannot buy time by disagreeing with it and cannot lose
time by ignoring it.

## One file, on purpose

The pack runs this entrypoint as:

```text
/usr/local/bin/python3 -I <bundle>/bot.py
```

`-I` is isolated mode: it implies `-E`, `-s` and `-P`, and `-P` means the
script's own directory is **not** on `sys.path`. A `protocol.py` next to
`bot.py` would import fine in every local test and fail on the first real
execution. So the kit is one module, and a test asserts it stays that way.
Entrypoint extension must be `.py`, which is what the pack accepts.

## Uploading it

`bot.json` records the pack reference (`python-3.13`), the entrypoint,
and the bot protocol. Its `runtime` member names the same
`<language>-<language_version>` pair as the internal `starter.json`. The entrypoint path is the only
value a participant contributes to execution, and it enters the server-owned
argv template as a single element — never a shell string.
