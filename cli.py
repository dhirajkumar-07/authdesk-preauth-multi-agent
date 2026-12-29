"""Command-line runner for AuthDesk pre-authorisation pipeline."""
import asyncio
import json
import sys

from app.orchestrator import run_case


async def main():
    if len(sys.argv) > 1:
        raw = " ".join(sys.argv[1:]).strip()
    else:
        print("Enter pre-authorisation request (Ctrl+D / Enter on empty line to finish):")
        raw = sys.stdin.read().strip()
    if not raw:
        print("No request text provided.", file=sys.stderr)
        sys.exit(1)
    result = await run_case(raw, persist=False)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())

