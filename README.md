# Agent paper-trading sandbox

> **Disclaimer:** This is a free tool for educational use only. It includes no market data; the demo runs on
> computer-generated prices for a made-up instrument. It places no real trades, connects to no broker and is not
> investment advice. All results are hypothetical. If you load your own market data, you are responsible for your
> right to use it. AI model providers may charge for use of their models.

A blueprint for paper trading with agents that see historical prices only as a simulated clock reaches them. A fixed
program, the gatekeeper, owns the data. A manager agent divides capital and risk limits each day, and trader agents
decide every 5 minutes. Any program that reads and writes JSON lines can take either role.

The gatekeeper never sends a bar before it has closed. That holds for its messages. It cannot stop an agent that
reads the data some other way (see [Limits](#limits)).

## How it fits together

```
 price file, or generated prices
              |
              v
   +---------------------+   one JSON line each way    +----------------------+
   |     Gatekeeper      | <-------------------------> | manager agent        |  once a day
   | data, clock, limits |                             +----------------------+
   |     fills, logs     | <-------------------------> | trader agents        |  every 5 minutes
   +---------------------+                             +----------------------+
              |
              v
   runs/<time>/events.jsonl  --->  viewer in your browser (read-only, this computer only)
```

## Run the demo

Needs Python 3.11 or later and nothing else: no packages, API key or data. Tested with Python
3.13.18 and 3.15.2, on macOS only. On Windows, Python's time zone support may need the `tzdata` package.

```
python3 -m sandbox demo --out runs/demo
```

Output, after the disclaimer:

```
Hypothetical results over 5 sessions (trader notes on, awareness check: skipped)
trader                     net $  fills  max drawdown $  rejected  expired  status
fast-trend             -1,595.00     95        2,395.00         0        0  ok
slow-trend              3,745.00     41        1,337.50         0        0  ok
listener                 -277.50    118        2,037.50         0        0  ok
all traders             1,872.50    254        3,647.50
Largest daily-loss limit overshoot: $0.00
Logs: runs/demo
```

The prices are a random walk with no built-in trend, so these numbers say nothing about any strategy. `--out` must
be a new or empty directory; without it, logs go to `runs/<time>`.

## Watch it live

```
python3 -m sandbox demo --ui
```

Open the link it prints. The page shows released prices with fills, each trader's result, position and limits, and
the latest notes, messages between the gatekeeper and the agents, fills, rejections and allocations. The awareness
quiz is not shown. `run <config> --ui` does the same for your own config, `watch <run dir>` opens a finished or
running one, and `--pace` sets the pause in seconds per 5-minute step.

This is your view, with real prices and dates and everything every agent said. Keep the link away from agents. The
viewer only reads the log, listens on 127.0.0.1, requires the random token in the link and shows agent text as plain
text.

## Compare with and without agent interaction

With `"interaction": true`, a trader may attach a note of up to 280 characters to a reply. The other traders receive
it at the next step, so the order in which they are asked gives no advantage. Positions and equity are not shared.
`compare` runs the same data, funds and agents both ways:

```
python3 -m sandbox compare --out runs/compare
```

```
Hypothetical results, trader notes off against on, 1 run(s) each; awareness check: skipped
trader                           net $ off              net $ on     fills off      fills on  disabled runs
fast-trend                       -1,595.00             -1,595.00            95            95              0
slow-trend                        3,745.00              3,745.00            41            41              0
listener                              0.00               -277.50             0           118              0
all traders                       2,150.00              1,872.50           136           254              0
These agents are scripted, so repeats are identical. One price path says nothing about future results.
Logs: runs/compare
```

The scripted `listener` trades only on other traders' notes, which shows the switch working. No run with live AI
models has been made, so this project claims nothing about what strategies they would come up with. With AI agents,
use `--repeats` and several periods before reading anything into a difference.

## How a run works

- Each session (default 09:30 to 16:00, America/New_York) opens with the manager's allocation. Traders are then asked
  every 5 minutes, from 5 minutes after the start to 5 minutes before the end.
- A trader receives the 1-minute bars that closed since its previous message and replies with the position it wants,
  in whole contracts (negative is short). The simulated clock moves on only after every trader has replied.
- The order fills at the open of the first bar in the next 5 minutes, plus slippage and commission. With no bar it
  expires. All positions close at the end of the session.
- A target above the trader's contract limit is rejected, not trimmed. When the day's loss at a bar close passes the
  trader's limit, the position is closed at the next open and the trader stops until the next day.
- An agent that times out, exits or sends a bad reply is disabled for the rest of the run and its position is closed.
  If that is the manager, the previous allocation stays while it still passes the checks; otherwise the pool and
  limits are split equally.

## Plug in your own agent

An agent is a program that reads one JSON object per line on standard input and writes one JSON reply per line on
standard output, repeating the request's `id`. Write anything else to standard error. This trader stays flat:

```python
import json
import sys

for line in sys.stdin:
    message = json.loads(line)
    if message["type"] == "end":
        break
    reply = {"id": message["id"]}
    if message["type"] == "init":
        reply["ready"] = True
    elif message["type"] == "tick":
        reply["target_position"] = 0  # your decision goes here
    print(json.dumps(reply), flush=True)
```

Python agents in `agents/` can use `_protocol.serve` instead of writing that loop.

| `type` | Sent to | Main fields | Reply |
|---|---|---|---|
| `init` | everyone, first | `role`, `agent_id`, `instructions`, `instrument`, `costs`, `rules`; traders also `notes_enabled` | `{"ready": true}` |
| `allocate` | manager, daily | `day`, `pool`, `caps`, `traders` (id, strategy, active, results so far) | `allocations`: for each trader id, `capital`, `max_contracts`, `max_daily_loss` |
| `tick` | trader, every step | `day`, `time`, `bars`, `position`, `entry_price`, `equity`, `day_pnl`, `limits`, `halted`, `notices`; `notes` when interaction is on; `date` and `symbol` when masking is off | `target_position`; optional `note`, `reasoning` |
| `probe` | AI agent in a new process, before the run, with no `init` | `date`, `symbol`, `question` | `answer`: `up`, `down` or `unknown` |
| `end` | everyone, last | nothing else | none |

An allocation is accepted only if capital adds up to no more than the pool, each trader's contracts are covered by
its capital at the configured margin, each daily loss limit is no more than that trader's capital, and the totals of
contracts and daily loss stay within the caps. A rejected allocation keeps the previous one, or an equal split. A
reply line may be at most 64 KB. The manager may add `reasoning`.

Inside those fields:

- each bar: `day`, `time`, `open`, `high`, `low`, `close`, and `date` when masking is off
- `limits`: `max_contracts`, `max_daily_loss`
- `caps`: `max_total_contracts`, `max_total_daily_loss`, `margin_per_contract`
- each entry of the manager's `traders`: `id`, `strategy`, `active`, `net_result`, `daily_results`
- each entry of `notes`: `from`, `text`

### Config

`examples/demo.json` is a complete file. Paths in it are relative to the file.

| Key | Meaning |
|---|---|
| `data` | `{"synthetic": {"seed": 7, "days": 5}}`, or `{"path": ..., "bar_label": "open" or "close", "symbol": ...}` |
| `instrument` | `multiplier` and `tick`, needed for a symbol the program does not know |
| `session` | `timezone`, `start`, `end` (same day) |
| `window` | optional first and last date to run, `from` and `to`; without it, every date in the data is run |
| `funds` | `pool`, `margin_per_contract` (your own assumption), `max_total_contracts`, `max_total_daily_loss`, `slippage_ticks` (1), `commission` per contract per side (2.5) |
| `interaction`, `mask`, `mask_seed` | notes between traders (off); hide date and symbol (on); fix the price offset (random) |
| `awareness`, `reply_timeout` | `{"enabled": true}`; seconds allowed for a reply (120) |
| `manager`, each of `traders` | `id`, `command`, `strategy` (shown to agents), `training_cutoff` (`"YYYY-MM"`, or `"none"` for scripted), `env` |

Keys the program does not know are ignored, so check spelling. In `command`, `{python}` means the Python running the
gatekeeper. An agent starts in an empty temporary directory and receives only the environment variables named in
`env`, so name `PATH` or `HOME` there if your agent needs them.

### Your own data

A CSV of 1-minute bars with `ts_event` or `timestamp`, `open`, `high`, `low`, `close` and optionally
`instrument_id` or `symbol`; one symbol per file, decimal prices, and no contract change inside a session. Column
names are lowercase and timestamps are ISO-8601 text; a timestamp without a time zone is read as UTC. You must say
whether timestamps mark each bar's open or close. **If they mark the open and you answer `"close"`, agents see one
minute of the future, and the program cannot detect it.** Missing minutes are left missing. The built-in contract sizes
and ticks were carried over from an earlier project and have not been checked against current exchange specifications.

## Keeping agents in the dark

- The gatekeeper's own wording never tells a trading agent that this is a test or a simulation, and never claims the
  money is real. Agent ids, strategies and notes that use words such as test, simulation, backtest, replay or sandbox
  are blocked; other wording, such as paper or demo, is not. An agent may still work it out.
- Masking (on by default) sends a day number instead of the date, "instrument A" instead of the symbol, no volume,
  and prices shifted by a per-run amount. Price differences, and so dollar results, are unchanged. With masking off,
  dates and the symbol (`DEMO` for generated prices) are sent.
- **Awareness check.** On real data, a run must start after the last declared training cutoff month. Each AI agent is
  then asked, in a separate process, whether the market closed above or below its open on 20 dates after its cutoff
  and outside the run window. In a finished quiz, 15 or more correct fails and stops the run unless you pass
  `--allow-contaminated`; otherwise more than 5 `unknown` answers is inconclusive. A quiz that cannot finish, for
  lack of usable dates or because a reply breaks, is inconclusive even after 15 correct answers. An inconclusive
  result does not stop the run. The quiz needs at least 10 up and 10 down days after the cutoff and outside the window,
  so set `window` to leave some. A pass means no knowledge was detected, never that the agent has none.
  Generated data and scripted agents skip the check. Every run records the result.

## Claude example

`agents/claude_agent.py` puts a Claude model in either role. **It has never been run against the live API**; its tests
use a stand-in client. It needs the `anthropic` package (a recent version) and an API key:

```
python3 -m venv .venv
.venv/bin/python -m pip install anthropic
export ANTHROPIC_API_KEY=...
.venv/bin/python -m sandbox run examples/claude.json --ui
```

- Calls are billed by the provider. This one-day, two-trader example makes about 155 of them, plus any retries.
- Every message is a new model call with no tools. The model keeps its own short memo and the last 120 bars.
- The API's server-side fallback is on: if the model declines a request for safety reasons, another model may answer.
  The adapter names it in the run log, or for a quiz answer in that agent's quiz error log, and the awareness check
  did not necessarily cover it. To turn this off, remove the `betas` and `fallbacks` arguments in the adapter.
- Keep `reply_timeout` at 180 or more. A temporary API error, a declined request or a call that times out twice
  (50 seconds each, more likely at high effort) leaves the position as it was. A failed allocation keeps the previous
  one, or an equal split on the first day.
- The example's `training_cutoff` is a declaration. Check the provider's documentation for the model you use.

## Logs

Each run directory has `config.json`, `events.jsonl` (every message of the run except the awareness quiz, plus every
bar, fill and limit action, in order),
`trades.csv` (each row labelled `HYPOTHETICAL_PAPER_SIMULATION`), `summary.json` and, in `agents/`, each agent's
standard error. When an agent is disabled, for example because a package it needs is missing, look there.

## What is tested

```
python3 -m unittest
```

| Behavior | Test (in `tests/`) |
|---|---|
| No bar is sent before it closes, and none is skipped | `test_engine`: `test_no_bar_is_sent_before_it_closed_and_none_is_skipped` |
| Changing later data changes nothing earlier | `test_engine`: `test_changing_later_data_changes_nothing_earlier` |
| Orders fill at the first open in their window, with costs, or expire | `test_engine`: `Fills` |
| Allocation rules, position limits and the daily loss halt, which lifts the next day | `test_engine`: `Limits` |
| Notes are absent when off and arrive one step later when on | `test_engine`: `Notes` |
| A failing agent is disabled and flattened, and a child it leaves behind cannot stall the run | `test_engine`: `Failures` |
| Request ids reveal nothing about other agents | `test_engine`: `test_request_ids_say_nothing_about_other_agents` |
| An agent gets an empty directory and only the named variables | `test_engine`: `test_agent_gets_empty_directory_and_only_named_variables` |
| Masked messages carry no date, symbol, volume or unshifted price | `test_engine`: `Masking` |
| Bad data is rejected | `test_data` |
| Cutoff rejection and the awareness quiz | `test_awareness` |
| The viewer needs its token, serves whole lines, and its page avoids the common HTML-parsing calls | `test_ui` |
| The demo and the comparison run end to end | `test_cli` |
| The Claude adapter, against a stand-in client | `test_claude_agent` |

## Limits

- **An agent process with file access on the same computer can read the price data and earlier logs.** An empty
  working directory is not isolation, and an agent can also see the path of its own script. Run agents you do not
  trust in a container, with the data not mounted. For a scripted agent, a `command` like this should work; it has
  **not been tested**, and ending the Docker client may leave a stuck container running:

  ```json
  ["docker", "run", "--rm", "-i", "--network", "none", "-v", "/absolute/path/to/agents:/agent:ro",
   "python:3.12-slim", "python", "/agent/sma_trader.py", "5", "20"]
  ```

- Ending an agent ends its process group. A process the agent moved out of that group keeps running.
- A model agent needs network access for its API. Give it no web, file or code tools.
- An agent that stores anything outside its process, including provider-side memory, could carry quiz dates into
  trading.
- Masking slows identification and does not prevent it: price level, tick size, contract size, time of day and
  calendar rhythm remain.
- Fills assume no delay between decision and order, and ignore queue position, liquidity and market impact. Real
  results would differ.
- The daily loss limit triggers a halt. Gaps and slippage can take the loss past it; the summary reports by how much.
- One instrument per run, target positions only (no stop or limit orders), sessions within one day, nothing held
  overnight.

## Credits

Builds on the author's earlier rules-based CME futures backtester. Built with Claude (Anthropic) as an AI coding
assistant.

## License

MIT. See [LICENSE](LICENSE).
