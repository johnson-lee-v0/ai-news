"""Refresh the local personal wall; publication is a separate explicit export."""
from argparse import ArgumentParser
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from pulse import wall


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--data-file", type=Path, default=ROOT / "data" / "wall.json")
    parser.add_argument("--public-output", type=Path, help="Reviewed staging preview outside this checkout; use prepare_public.py for the paired snapshots")
    parser.add_argument("--export-only", action="store_true", help="Export the existing validated wall without fetching again")
    parser.add_argument("--source", action="append", dest="source_ids", help="Refresh only this configured source ID; repeat for an explicit subset. Other sources and items are retained.")
    args = parser.parse_args()
    if args.export_only and not args.public_output:
        parser.error("--export-only requires --public-output")
    if args.export_only and args.source_ids:
        parser.error("--source cannot be combined with --export-only")
    try:
        if args.public_output:
            wall.staging_output(args.public_output)
        if args.public_output and args.public_output.resolve() == args.data_file.resolve():
            raise ValueError("Staging export cannot replace its input wall store")
        if args.export_only and not args.data_file.exists():
            raise ValueError("No collected wall exists to export")
        result = {"refresh_skipped": True} if args.export_only else wall.refresh_file(args.data_file, source_ids=args.source_ids, hold_if_pending=True)
        if args.public_output:
            result["public_export"] = wall.write_public(args.public_output, wall.load_file(args.data_file, strict=True))
            result["public_written"] = True
        print(json.dumps(result, indent=2))
        return 2 if result.get("error_count") or result.get("skipped_count") else 0
    except (ValueError, OSError, RuntimeError) as exc:
        print("Wall update failed: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
