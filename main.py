"""Interactive entry point for GPU provisioning."""

import argparse
import asyncio

from skill import run_skill


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Preview the selection without provisioning")
    parser.add_argument("--hours", type=int, default=2, metavar="1..72", help="Requested lifetime (default: 2)")
    args = parser.parse_args(argv)
    if not 1 <= args.hours <= 72:
        parser.error("--hours must be between 1 and 72")

    try:
        result = await run_skill(max_deployment_hours=args.hours, dry_run=args.dry_run)
    except EOFError:
        print("Input closed. Provisioning cancelled.")
        return 1

    print(result.message)
    if result.instance:
        print(f"Instance: {result.instance.provider.value}/{result.instance.id}")
        print(f"Readiness: {result.readiness_state}")
        if result.instance.endpoint_url:
            print(f"Endpoint: {result.instance.endpoint_url}")
    return 0 if result.success else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
