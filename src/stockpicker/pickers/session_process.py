"""Signal a CLI's process group, including descendants that still own its pipes."""

import contextlib
import os
import signal


def signal_group(group: int, number: signal.Signals) -> None:
    """Signal before reaping the leader. macOS can return EPERM for a dead group."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(group, number)
