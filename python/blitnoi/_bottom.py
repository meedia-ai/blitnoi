"""`st.bottom`: the container pinned to the bottom of the main area, which
Streamlit 1.66 refuses inside the sidebar, dialogs and event containers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from blitnoi._state import current
from blitnoi.errors import StreamlitInvalidLayoutContextError

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator


class BottomContainerProxy:
    """The bottom container, checked where it is used."""

    _bottom_dg: DeltaGenerator

    def __init__(self, bottom_dg: DeltaGenerator) -> None:
        object.__setattr__(self, "_bottom_dg", bottom_dg)

    def _check_context(self) -> None:
        from blitnoi._delta_generator import EVENT, SIDEBAR  # noqa: PLC0415

        context = current()
        if context is None or not context.dg_stack:
            return
        current_dg = context.dg_stack[-1]
        root_container = current_dg._root_container
        if root_container == SIDEBAR:
            raise StreamlitInvalidLayoutContextError(
                "`st.bottom` cannot be used inside `st.sidebar`. The bottom container "
                "is only available in the main app area."
            )
        dg: Any = current_dg
        while dg is not None:
            if dg._block_type == "dialog":
                raise StreamlitInvalidLayoutContextError(
                    "`st.bottom` cannot be used inside a dialog. The bottom container "
                    "is only available in the main app area."
                )
            dg = dg._parent
        if root_container == EVENT:
            raise StreamlitInvalidLayoutContextError(
                "`st.bottom` cannot be used inside event containers. The bottom "
                "container is only available in the main app area."
            )

    def __getattr__(self, name: str) -> Any:
        self._check_context()
        return getattr(self._bottom_dg, name)

    def __dir__(self) -> list[str]:
        return dir(self._bottom_dg)

    def __enter__(self) -> None:
        self._check_context()
        self._bottom_dg.__enter__()

    def __exit__(self, *exc_info: object) -> bool:
        return self._bottom_dg.__exit__(*exc_info)
