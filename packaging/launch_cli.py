"""Entry point of the packaged command line (`tonearm-cli`, next to the desktop app)."""

import sys

# A console that can't show a character (✓, accented names on an old Windows code page) shouldn't stop a job.
for stream in (sys.stdout, sys.stderr):
    if stream is not None and hasattr(stream, "reconfigure"):
        stream.reconfigure(errors="replace")

from tonearm.cli import main  # noqa: E402

raise SystemExit(main())
