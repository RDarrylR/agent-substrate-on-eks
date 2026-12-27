"""Talk to the case desk from your laptop. Standard library only.

  python3 scripts/desk.py open "My tent from order NW-1042 has a broken pole."
  python3 scripts/desk.py say case-1a2b3c "Any news?"
  python3 scripts/desk.py approve case-1a2b3c
  python3 scripts/desk.py state case-1a2b3c    wakes the agent to read its memory
  python3 scripts/desk.py list                 does not wake anyone
  python3 scripts/desk.py close case-1a2b3c
  python3 scripts/desk.py fleet 12             opens 12 cases at once

Needs `make forward` running in another terminal.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

URL = os.environ.get("DESK_URL", "http://127.0.0.1:8080")


def call(method: str, path: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(
        URL + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=900) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        sys.exit(f"{e.code}: {e.read().decode()}")
    except urllib.error.URLError as e:
        sys.exit(f"cannot reach the desk at {URL} ({e.reason}). Is `make forward` running?")


def show(turn: dict) -> None:
    t = turn["timings"]
    print(f"\n{turn['case']} on {turn['worker']}")
    if "reply" in turn:
        print(f"  {turn['reply']}")
    else:
        print(json.dumps({k: v for k, v in turn.items() if k != "timings"}, indent=2))
    print(
        f"  queued {t['queued_ms']} ms, woke in {t['wake_ms']} ms, "
        f"worked {t['turn_ms']} ms, asleep in {t['sleep_ms']} ms"
    )


def show_list(fleet: dict) -> None:
    for case in fleet["cases"]:
        print(f"{case['case']}  {case['state']:<10}  {case['worker'] or '-'}")
    awake = sum(case["state"] != "suspended" for case in fleet["cases"])
    print(f"{len(fleet['cases'])} cases, {awake} awake")


def open_case(text: str) -> dict | str:
    """The turn, or the error, so that one failed case doesn't hide the others."""
    try:
        return call("POST", "/cases", {"text": text})
    except SystemExit as e:
        return str(e)


def open_fleet(count: int) -> None:
    """Open many cases at once and watch them share the workers."""
    text = "My tent from order NW-1042 arrived with a broken pole. I want a refund."
    started = time.time()
    with ThreadPoolExecutor(count) as pool:
        results = list(pool.map(lambda _: open_case(text), range(count)))
    turns = [result for result in results if isinstance(result, dict)]
    errors = [result for result in results if isinstance(result, str)]
    for turn in turns:
        show(turn)
    workers = {turn["worker"] for turn in turns}
    tokens = {turn["state"]["memory_token"] for turn in turns}
    print(
        f"\n{len(turns)} cases on {len(workers)} workers in {time.time() - started:.0f}s, "
        f"{len(tokens)} separate memories"
    )
    if errors:
        sys.exit("\n".join([f"{len(errors)} of {count} cases failed", *errors]))


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("open").add_argument("text")
    say = commands.add_parser("say")
    say.add_argument("case")
    say.add_argument("text")
    for name in ("approve", "state", "close"):
        commands.add_parser(name).add_argument("case")
    commands.add_parser("list")
    commands.add_parser("fleet").add_argument("count", type=int)
    args = parser.parse_args()

    if args.command == "open":
        show(call("POST", "/cases", {"text": args.text}))
    elif args.command == "say":
        show(call("POST", f"/cases/{args.case}/messages", {"text": args.text}))
    elif args.command == "approve":
        show(call("POST", f"/cases/{args.case}/approval"))
    elif args.command == "state":
        show(call("GET", f"/cases/{args.case}/state"))
    elif args.command == "close":
        print(call("DELETE", f"/cases/{args.case}"))
    elif args.command == "list":
        show_list(call("GET", "/cases"))
    elif args.command == "fleet":
        open_fleet(args.count)


if __name__ == "__main__":
    main()
