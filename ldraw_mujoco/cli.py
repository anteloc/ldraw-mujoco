"""Inspect an LDraw model's instances, list its interpenetrating parts, check it stage by stage,
or serve the debugger (a REST API and a web viewer; needs the ``debugger`` extra)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .checks import check
from .importer import SOLVERS, inspect_ldraw
from .interference import TOLERANCE, interference

PORT = 9876  # The debugger's REST API.
VIEWER_PORT = 8080  # Its web viewer: MuJoCo Studio's usual port.

def write_json(path, report):
    text = json.dumps(report, indent=2, allow_nan=False) + "\n"
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text)


def plural(count, noun):
    return f"{count} {noun}{'' if count == 1 else 's'}"


def describe(pair):
    """One line per interpenetrating pair: depth, then each part's line and comment."""
    parts = "  x  ".join(
        f"line {part['line']} {part['comment'] or part['reference']}" for part in pair["parts"]
    )
    return f"{pair['depth_ldu']:5.2f} LDU  {parts}"


def describe_fix(fix):
    """One line per hint: the action, the line to edit and the change to its position."""
    edit = fix["edit"]
    where = f"line {edit['line']} {edit['comment'] or edit['reference']} ({edit['section']})"
    times = f" x{fix['instances']}" if fix["instances"] > 1 else ""
    if fix.get("placed_at"):
        times += f" (placed at lines {', '.join(map(str, sorted(fix['placed_at'])))})"
    if fix["action"] == "move":
        why = f"seats {fix['seats']} on line {fix['seat_on']['line']}"
    elif fix["action"] == "drop":
        why = f"falls {fix['drop_ldu']} LDU" + (
            f" onto line {fix['onto']['line']}" if fix["onto"] else " to the ground"
        )
    else:
        why = f"clears a {fix['depth_ldu']} LDU clash"
    return f"{fix['action']} {where} by {fix['move_ldu']} LDU{times}: {why}"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check LDraw models and say how to fix them")
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect", help="List part/submodel instance IDs as JSON")
    inspect.add_argument("input", type=Path)
    overlap = commands.add_parser(
        "interference", help="List placed parts that interpenetrate, deepest first"
    )
    overlap.add_argument("input", type=Path)
    overlap.add_argument("--library", type=Path)
    overlap.add_argument("--section", action="append", metavar="SECTION[:ID]")
    overlap.add_argument(
        "--tolerance", type=float, default=TOLERANCE, help="LDU of overlap that is CAD rounding"
    )
    overlap.add_argument("--report", type=Path, help="Default: output/INPUT_STEM/interference.json")
    staged = commands.add_parser(
        "check", help="Check an LDraw model stage by stage: interference, support, hold"
    )
    staged.add_argument("input", type=Path)
    staged.add_argument("--library", type=Path)
    shadow = staged.add_mutually_exclusive_group()
    shadow.add_argument(
        "--shadow", action="append", type=Path, help="Repeat for multiple shadow sources"
    )
    shadow.add_argument("--no-shadow", action="store_true")
    staged.add_argument("--section", action="append", metavar="SECTION[:ID]")
    staged.add_argument(
        "--tolerance", type=float, default=TOLERANCE, help="LDU of overlap that is CAD rounding"
    )
    staged.add_argument("--seconds", type=float, default=5, help="How long it must hold")
    staged.add_argument("--solver", choices=SOLVERS, default="newton")
    staged.add_argument("--all", action="store_true", help="Run every stage after a failure too")
    staged.add_argument("--output-dir", type=Path, help="Default: output/INPUT_STEM/check")
    serving = commands.add_parser(
        "serve", help="Serve the debugger: the Python API over REST (needs the debugger extra)"
    )
    serving.add_argument(
        "--host", default="127.0.0.1", help="Default: this machine only; 0.0.0.0 for remote"
    )
    serving.add_argument("--port", type=int, default=PORT, help=f"REST API port (default {PORT})")
    serving.add_argument(
        "--viewer-port",
        type=int,
        default=VIEWER_PORT,
        help=f"Web viewer port (default {VIEWER_PORT})",
    )
    serving.add_argument("--open", action="store_true", help="Open the viewer in a browser")
    args = parser.parse_args(argv)
    try:
        if args.command == "inspect":
            print(json.dumps(inspect_ldraw(args.input), indent=2, allow_nan=False))
        elif args.command == "interference":
            report = interference(
                args.input, library=args.library, sections=args.section, tolerance=args.tolerance
            )
            report_path = args.report or Path("output") / args.input.stem / "interference.json"
            write_json(report_path, report)
            pairs = report["pairs"]
            print(
                f"{args.input.name}: {plural(len(pairs), 'interpenetrating pair')} "
                f"deeper than {args.tolerance} LDU. Wrote {report_path}"
            )
            for pair in pairs[:10]:
                print("  " + describe(pair))
            return 1 if pairs else 0
        elif args.command == "check":
            output = args.output_dir or Path("output") / args.input.stem / "check"
            report = check(
                args.input,
                library=args.library,
                shadows=[] if args.no_shadow else args.shadow,
                sections=args.section,
                tolerance=args.tolerance,
                seconds=args.seconds,
                solver=args.solver,
                all_stages=args.all,
                output_dir=output,
            )
            verdict = "passed" if report["passed"] else f"failed at {report['failed_stage']}"
            print(f"{args.input.name} {verdict}. Wrote {output}")
            stages = report["stages"]
            pairs = stages["interference"]["pairs"]
            print(f"  interference: {plural(len(pairs), 'interpenetrating pair')}")
            for pair in pairs[:10]:
                print("    " + describe(pair))
            statuses = stages["support"]["statuses"]
            print(
                f"  support: {plural(len(stages['support']['clusters']), 'cluster')} ("
                + ", ".join(f"{count} {status}" for status, count in sorted(statuses.items()))
                + ")"
            )
            if "hold" in stages:
                held = stages["hold"]
                moved = held["moved_parts"]
                verdict = "holds" if held["holds"] else f"crumbles ({len(moved)} parts moved)"
                print(f"  hold: {verdict} after {held['held_s']:.2f} s")
                for part in moved[:10]:
                    print(
                        f"    {part['displacement_m'] * 1000:6.1f} mm  line {part['line']} "
                        f"{part['comment'] or part['reference']}"
                    )
            if report["fixes"]:
                print(f"  fixes ({len(report['fixes'])}, likeliest first):")
                for fix in report["fixes"][:15]:
                    print("    " + describe_fix(fix))
            return 0 if report["passed"] else 1
        elif args.command == "serve":
            try:
                from . import server
            except ImportError as exc:
                print(
                    f"ldraw-mujoco: serve needs the debugger extra ({exc}): install "
                    "ldraw-mujoco[debugger], or run uv sync --extra debugger in this repository",
                    file=sys.stderr,
                )
                return 1
            server.serve(
                host=args.host,
                port=args.port,
                viewer_port=args.viewer_port,
                open_browser=args.open,
            )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"ldraw-mujoco: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
