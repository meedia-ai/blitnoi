# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Feed a NumPy array's C-order bytes to a content hash."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable


_BLOCK_BYTES = 128 * 1024


def update_array_bytes(
    update: Callable[[bytes | memoryview], None], array: Any
) -> None:
    """Equivalent to update(array.tobytes()) for a plain ndarray."""
    if array.flags.c_contiguous:
        # datetime64 and timedelta64 do not export a Python buffer.
        buffer = array.view("i8") if array.dtype.kind in "mM" else array
        try:
            view = memoryview(buffer)
        except (TypeError, ValueError):
            pass
        else:
            update(view)
            return
    if array.nbytes <= _BLOCK_BYTES or array.dtype.kind not in "biufcmMSU":
        update(array.tobytes())
        return

    import numpy as np

    # Iterate in bounded chunks, keeping the logical C order of tobytes().
    with np.nditer(
        array,
        flags=["external_loop", "buffered"],
        order="C",
        buffersize=max(1, _BLOCK_BYTES // array.itemsize),
    ) as blocks:
        for block in blocks:
            update(memoryview(np.ascontiguousarray(block).view("u1")))
