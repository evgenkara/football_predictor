#!/usr/bin/env python3
"""One bounded preflight/recovery step for the ORIGINAL accepted Stage 1D source.

Never renders a video, executes the old script, downloads assets or modifies Git.
No replacement renderer will be substituted if the original Python is missing.
"""

import argparse
import json
import os
from pathlib import Path
import sys

# Permit direct invocation from any working directory without Django setup.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from football.stage1d_baseline import (
    SOURCE_FILENAME, inspect_original_source, recover_source, verify_reference_mp4,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="Explicit path to original Stage 1D Python")
    parser.add_argument("--reference", type=Path, help="September approved 17.5-second MP4")
    parser.add_argument(
        "--archive",
        action="store_true",
        help="Copy verified Python source to ignored artifacts/content/stage1d/original.py",
    )
    options = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    candidates = (
        Path("/tmp/magicscore-content-design") / SOURCE_FILENAME,
        Path.home() / "downloads" / SOURCE_FILENAME,
        Path.home() / "Downloads" / SOURCE_FILENAME,
        root / "artifacts/content/stage1d" / SOURCE_FILENAME,
    )
    sources = (options.source,) if options.source else candidates
    report = {"source_found": False, "approved_reference_verified": False,
              "changes_to_tracked_git_files": 0}
    for path in sources:
        try:
            info = inspect_original_source(path)
        except (ValueError, SyntaxError, OSError, UnicodeError):
            continue
        report["source_found"] = True
        report["source_path"] = str(path.resolve())
        report.update(info)
        if options.archive:
            dest = root / "artifacts/content/stage1d/original.py"
            report.update(recover_source(path, destination=dest))
        break
    reference = options.reference
    if reference is None:
        for candidate in (
            Path.home() / "downloads/video_motion_stage1d_living_hold.mp4",
            Path.home() / "Downloads/video_motion_stage1d_living_hold.mp4",
            Path("/tmp/magicscore-content-design/video_motion_stage1d_living_hold.mp4"),
        ):
            if candidate.is_file():
                reference = candidate
                break
    if reference is not None:
        try:
            report["reference"] = verify_reference_mp4(reference)
        except (ValueError, OSError) as exc:
            report["reference_error"] = str(exc)
        else:
            report["approved_reference_verified"] = True
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report["source_found"]:
        print("STOP: оригинальный исходник Stage 1D не найден; дизайн не заменяется.", file=sys.stderr)
        return 2
    if reference is not None and not report["approved_reference_verified"]:
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
