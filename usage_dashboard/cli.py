"""Terminal view and local dashboard server."""

from __future__ import annotations

import argparse
import json
import sys

from usage_dashboard.collect import collect
from usage_dashboard.model import ProviderStatus, Snapshot, format_duration, format_percent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show remaining Grok, Codex, and Antigravity usage.")
    parser.add_argument("--json", action="store_true", help="Print the snapshot as JSON.")
    parser.add_argument("--fresh", action="store_true", help="Skip the few-second cache.")
    sub = parser.add_subparsers(dest="command")
    serve = sub.add_parser("serve", help="Serve the local dashboard on 127.0.0.1.")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--open", action="store_true", help="Open the dashboard in a browser.")
    sub.add_parser("account", help="Create the private Google-account file.")
    args = parser.parse_args(argv)
    if args.command == "account":
        from usage_dashboard.google_login import parse_account_text, prepare_account_file

        path = prepare_account_file()
        saved = parse_account_text(path.read_text())
        print(f"Write the Google address in {path}")
        print("One address on its own line. The file is mode 600 and is not printed here.")
        print("An address is already saved." if saved else "The file is ready for the address.")
        print("Then run: python -m usage_dashboard")
        return 0
    if args.command == "serve":
        from usage_dashboard.server import serve

        serve(port=args.port, open_browser=args.open)
        return 0
    snapshot = collect(force=True)
    if args.json:
        json.dump(snapshot.to_dict(), sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0
    sys.stdout.write(render_text(snapshot))
    return 0


def render_text(snapshot: Snapshot) -> str:
    lines = [f"Available usage    {snapshot.fetched_at}", ""]
    for provider in snapshot.providers:
        lines.extend(_provider_lines(provider))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _provider_lines(provider: ProviderStatus) -> list[str]:
    title = provider.name
    if provider.plan:
        title += f"  ·  {provider.plan}"
    lines = [title]
    if provider.account:
        lines.append(provider.account)
    if not provider.ok:
        lines.append(provider.error or "Usage is unavailable.")
        return lines
    width = 24
    label_width = max((len(window.label) for window in provider.windows), default=12)
    for window in provider.windows:
        reset = format_duration(window.reset_in_seconds)
        reset_text = f"resets in {reset}" if reset else "no reset time"
        lines.append(
            f"  {window.label:<{label_width}} {format_percent(window.remaining_percent):>6} left   {reset_text}"
        )
        lines.append(f"  {_bar(window.remaining_percent, width)}")
        if window.detail:
            lines.append(f"  {window.detail}")
    for note in provider.notes:
        lines.append(f"  {note}")
    return lines


def _bar(remaining: float | None, width: int) -> str:
    if remaining is None:
        return "░" * width
    filled = round(width * max(0.0, min(100.0, remaining)) / 100)
    return "█" * filled + "░" * (width - filled)
