"""Command line: demo, run, compare, watch."""
import argparse
import json
import statistics
import sys
import threading
from datetime import datetime
from pathlib import Path

from . import DISCLAIMER, RESULT_LABEL, awareness, engine, ui

DEMO = Path(__file__).resolve().parent.parent / "examples" / "demo.json"


def main(argv=None):
    print(DISCLAIMER + "\n")
    parser = argparse.ArgumentParser(prog="python3 -m sandbox",
                                     description="Time-gated paper trading for scripted and AI agents.")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="run scripted agents on generated prices")
    run = commands.add_parser("run", help="run a config file")
    run.add_argument("config")
    compare = commands.add_parser("compare", help="run with trader notes off and on, side by side")
    compare.add_argument("config", nargs="?", default=DEMO)
    compare.add_argument("--repeats", type=int, default=1)
    watch = commands.add_parser("watch", help="open the viewer for a run directory, finished or in progress")
    watch.add_argument("run_dir")
    for p in (demo, run, compare):
        p.add_argument("--out", help="new directory for the logs (default: runs/<time>)")
    for p in (demo, run):
        p.add_argument("--ui", action="store_true", help="watch the run in a browser")
        p.add_argument("--pace", type=float, help="seconds to pause per 5-minute step (default 0.5 with --ui, else 0)")
    for p in (run, compare):
        p.add_argument("--allow-contaminated", action="store_true", help="run even if the awareness quiz fails")
    for p in (demo, run, watch):
        p.add_argument("--port", type=int, default=0, help="viewer port (default: any free port)")
    args = parser.parse_args(argv)

    try:
        if args.command == "watch":
            if not Path(args.run_dir).is_dir():
                raise ValueError(f"no such run directory: {args.run_dir}")
            _show(ui.start(args.run_dir, args.port))
            _wait()
            return 0
        config = engine.load_config(DEMO if args.command == "demo" else args.config)
        out = Path(args.out or Path("runs") / datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
        if args.command == "compare":
            _compare(config, out, args.repeats, args.allow_contaminated)
            return 0
        pace = args.pace if args.pace is not None else 0.5 if args.ui else 0.0
        if pace < 0:
            raise ValueError("--pace cannot be negative")
        setup = engine.prepare(config)
        server = None
        if args.ui:
            if out.exists() and any(out.iterdir()):
                raise ValueError(f"output directory {out} is not empty")
            out.mkdir(parents=True, exist_ok=True)
            server = ui.start(out, args.port)
            _show(server)
        result = engine.run(config, out, pace=pace, setup=setup,
                            allow_contaminated=getattr(args, "allow_contaminated", False))
        _report(result, out)
        if server:
            _show(server)
            _wait()
        return 0
    except (ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nstopped", file=sys.stderr)
        return 130


def _show(server):
    print(f"Viewer (this computer only; keep the link away from agents): {server.url}", flush=True)


def _wait():
    print("Press Ctrl-C to close the viewer.", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        print()


def _report(result, out):
    print(f"Hypothetical results over {result['days']} sessions "
          f"(trader notes {'on' if result['interaction'] else 'off'}, awareness check: {result['awareness']['result']})")
    print(f"{'trader':<20}{'net $':>12}{'fills':>7}{'max drawdown $':>16}{'rejected':>10}{'expired':>9}  status")
    for name, t in result["traders"].items():
        status = f"disabled: {t['disabled']}" if t["disabled"] else "ok"
        print(f"{name:<20}{t['net_result']:>12,.2f}{t['fills']:>7}{t['max_drawdown']:>16,.2f}"
              f"{t['rejected_targets']:>10}{t['expired_orders']:>9}  {status}")
    print(f"{'all traders':<20}{result['net_result']:>12,.2f}{result['fills']:>7}{result['max_drawdown']:>16,.2f}")
    print(f"Largest daily-loss limit overshoot: ${result['largest_limit_overshoot']:,.2f}")
    if result["manager"]["disabled"]:
        print(f"Manager disabled: {result['manager']['disabled']}")
    if result["manager"]["rejected_allocations"]:
        print(f"Manager allocations rejected: {result['manager']['rejected_allocations']}")
    print(f"Logs: {out}")


def _compare(config, out, repeats, allow_contaminated):
    if repeats < 1:
        raise ValueError("--repeats must be at least 1")
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"output directory {out} is not empty")
    setup = engine.prepare(config)
    out.mkdir(parents=True, exist_ok=True)
    check = awareness.check(setup, out)  # once, so an AI agent is not quizzed again for every run
    results = {"off": [], "on": []}
    for n in range(1, repeats + 1):
        for notes in results:
            setup.interaction = notes == "on"
            results[notes].append(engine.run(config, out / f"notes-{notes}-{n}", setup=setup, awareness_result=check,
                                             allow_contaminated=allow_contaminated))
    (out / "compare.json").write_text(json.dumps({"label": RESULT_LABEL, "disclaimer": DISCLAIMER,
                                                  "awareness": check, "runs": results}, indent=2) + "\n",
                                      encoding="utf-8")

    def cell(values, digits):
        text = f"{statistics.mean(values):,.{digits}f}"
        return text + (f" ±{statistics.stdev(values):,.{digits}f}" if len(values) > 1 else "")

    print(f"Hypothetical results, trader notes off against on, {repeats} run(s) each"
          + (" (mean ± standard deviation)" if repeats > 1 else "") + f"; awareness check: {check['result']}")
    print(f"{'trader':<20}{'net $ off':>22}{'net $ on':>22}{'fills off':>14}{'fills on':>14}{'disabled runs':>15}")
    names = [t["id"] for t in setup.traders]
    for name in [*names, "all traders"]:
        def values(notes, key):
            return [r[key] if name == "all traders" else r["traders"][name][key] for r in results[notes]]
        disabled = sum(bool(r["traders"][t]["disabled"]) for runs in results.values() for r in runs for t in names
                       if name in (t, "all traders"))
        print(f"{name:<20}{cell(values('off', 'net_result'), 2):>22}{cell(values('on', 'net_result'), 2):>22}"
              f"{cell(values('off', 'fills'), 0):>14}{cell(values('on', 'fills'), 0):>14}{disabled:>15}")
    if all(a["training_cutoff"] == "none" for a in setup.agents):
        print("These agents are scripted, so repeats are identical. One price path says nothing about future results.")
    else:
        print("AI agents vary between runs; a difference means little without several repeats and several periods.")
    print(f"Logs: {out}")


if __name__ == "__main__":
    sys.exit(main())
