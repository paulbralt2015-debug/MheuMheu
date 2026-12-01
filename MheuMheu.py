"""Frozen-app entry point for the MheuMheu Windows build."""
import os
import sys

if getattr(sys, "frozen", False):
    # FFmpeg is shipped beside the executable; FFprobe is not used.
    app_dir = os.path.dirname(sys.executable)
    os.environ["PATH"] = app_dir + os.pathsep + os.environ.get("PATH", "")

# Keep the original command-line interface; double-clicking opens the player.
if len(sys.argv) == 1:
    sys.argv.append("play")

from mmtv_app import main  # noqa: E402

if __name__ == "__main__":
    main()
