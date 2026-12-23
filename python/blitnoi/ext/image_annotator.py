# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Annotating an image with boxes, polygons, lines and points, a Blitnoï
extension (docs/specs/speci_issue_875.md): `bn.ext.image_annotator`, and
the conversions to and from COCO and YOLO.

The widget is a component of `blitnoi.components.v2`, whose module and styles
ship with Blitnoï and are served from it: nothing is loaded from the network,
and nothing is registered for a script that never calls it. The image goes
through the media store, as `st.image` sends it, at its own resolution, and
the component's `data` carries its URL, the annotations and the options.

Every coordinate is in the source image's pixels (FR-2). The viewer's edits
are the widget's state, which the browser sends once per completed
operation; the script reads them as an `ImageAnnotationState`. A value the
script gives through `st.session_state[key]` goes under a new revision,
which the browser takes in place of its own shapes: the state it still holds
for an older revision is left aside.
"""

from __future__ import annotations

import hashlib
import io
import json  # to refuse a `meta` with NaN or infinity
import logging
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from blitnoi import _blitnoi, _form_rules, _json
from blitnoi._array_hash import update_array_bytes
from blitnoi._state import (
    STREAMLIT_INTERNAL_KEY_PREFIX,
    current,
    element_id,
    session_state,
    user_key,
)
from blitnoi._vega_charts import ReadOnlyAttributeDictionary
from blitnoi.errors import StreamlitAPIException

if TYPE_CHECKING:
    from collections.abc import Callable

    from blitnoi._delta_generator import DeltaGenerator

__all__ = [
    "ImageAnnotationState",
    "from_coco",
    "from_yolo",
    "image_annotator",
    "to_coco",
    "to_yolo",
]

_LOGGER = logging.getLogger(__name__)

COMPONENT = "blitnoi.image_annotator"
_ASSETS = Path(__file__).parent / "_annotator"
ShapeType = Literal["box", "polygon", "line", "point"]
SHAPE_TYPES: tuple[ShapeType, ...] = ("box", "polygon", "line", "point")
# Streamlit's named colors, which the component takes from the theme.
NAMED_COLORS = ("red", "orange", "yellow", "green", "blue", "violet", "gray", "primary")
_HEX = re.compile(r"#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})")
# The number of points each type takes, as its error says it.
_POINTS = {"box": "2", "polygon": "3 or more", "line": "2 or more", "point": "1"}
_MINIMUM = {"box": 2, "polygon": 3, "line": 2, "point": 1}
# What a keyed widget remembers between runs, hidden from st.session_state
# as Streamlit's own entries are: the revision of the value the script last
# set, that value, and the image it was set for.
_STATE_PREFIX = f"{STREAMLIT_INTERNAL_KEY_PREFIX}_BLITNOI_ANNOTATOR_"
# The name of the component's state that holds the widget's value.
_STATE = "value"
_HASH_STRIP_PIXELS = 64 * 1024


def _error(message: str, error_id: str) -> StreamlitAPIException:
    return StreamlitAPIException(message, error_id=error_id)


# -- The value ----------------------------------------------------------------


class ImageAnnotationState(ReadOnlyAttributeDictionary):
    """What `bn.ext.image_annotator` returns (Blitnoï extension): a read-only
    dict, also read by attribute, as `PlotlyState` is.

    - `annotations`: the annotations, each a dict with `type`, `points`,
      `bbox`, `label`, `id` and `meta`, in the image's pixels;
    - `image_width` and `image_height`: the image's size in pixels; None for
      an image given by URL until the browser has reported it.
    """

    def __init__(
        self,
        annotations: list[dict[str, Any]],
        image_width: int | None,
        image_height: int | None,
        labels: Sequence[str] = (),
    ) -> None:
        super().__init__(
            annotations=annotations,
            image_width=image_width,
            image_height=image_height,
        )
        # The widget's labels, the default classes of the conversions.
        object.__setattr__(self, "_labels", tuple(labels))

    def __getitem__(self, key: Any) -> Any:
        # The annotations are plain dicts, as the script gave them.
        return dict.__getitem__(self, key)

    def __reduce__(self) -> tuple[Any, ...]:
        return (
            type(self),
            (
                self["annotations"],
                self["image_width"],
                self["image_height"],
                self._labels,
            ),
        )

    def __deepcopy__(self, memo: dict[int, Any]) -> ImageAnnotationState:
        import copy  # noqa: PLC0415

        return type(self)(
            copy.deepcopy(self["annotations"], memo),
            self["image_width"],
            self["image_height"],
            self._labels,
        )

    def __repr__(self) -> str:
        return f"ImageAnnotationState({dict.__repr__(self)})"


def _number(value: Any) -> float | None:
    """A finite number, or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        try:
            import numpy as np  # noqa: PLC0415

            if not isinstance(value, (np.integer, np.floating)):
                return None
        except ImportError:  # pragma: no cover
            return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _pairs(points: Any) -> list[list[float]] | None:
    """Points as [x, y] pairs of finite numbers, or None."""
    if isinstance(points, (str, bytes, Mapping)) or not isinstance(points, Sequence):
        try:
            points = list(points)
        except TypeError:
            return None
    pairs = []
    for point in points:
        if isinstance(point, (str, bytes, Mapping)):
            return None
        try:
            x, y = point
        except (TypeError, ValueError):
            return None
        x, y = _number(x), _number(y)
        if x is None or y is None:
            return None
        pairs.append([x, y])
    return pairs


def _round(value: float) -> float:
    return round(float(value), 2) + 0.0


def _bbox_of(points: list[list[float]]) -> list[float]:
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    return [
        _round(min(xs)),
        _round(min(ys)),
        _round(max(xs) - min(xs)),
        _round(max(ys) - min(ys)),
    ]


def _normalized(
    index: int, annotation: Any, *, strict: bool = True
) -> dict[str, Any] | None:
    """An annotation in the form the widget returns (FR-3); with `strict`,
    one it cannot take raises the error of FR-23, else it is None."""

    def fail(message: str, error_id: str) -> None:
        if strict:
            raise _error(message, error_id)

    if not isinstance(annotation, Mapping):
        fail(
            f"`value` must be a list of annotations (dicts), not "
            f"{type(annotation).__name__}.",
            "image-annotator-invalid-value",
        )
        return None
    kind = annotation.get("type")
    if kind not in SHAPE_TYPES:
        fail(
            f'Annotation {index} has type {kind!r}: expected "box", "polygon", '
            f'"line" or "point".',
            "image-annotator-invalid-annotation-type",
        )
        return None
    points_error = (
        f"Annotation {index} ({kind}) needs {_POINTS[kind]} points as [x, y] "
        "pairs of finite numbers."
    )
    points = None
    if annotation.get("points") is not None:
        points = _pairs(annotation["points"])
        if points is None:
            fail(points_error, "image-annotator-invalid-points")
            return None
        count = len(points)
        if (kind in {"box", "point"} and count != _MINIMUM[kind]) or count < _MINIMUM[
            kind
        ]:
            fail(points_error, "image-annotator-invalid-points")
            return None
    if kind == "box" and annotation.get("bbox") is not None:
        bbox = annotation["bbox"]
        numbers = (
            [_number(n) for n in bbox]
            if isinstance(bbox, Sequence) and not isinstance(bbox, (str, bytes))
            else []
        )
        if len(numbers) != 4 or any(n is None for n in numbers):  # noqa: PLR2004
            fail(points_error, "image-annotator-invalid-points")
            return None
        x, y, w, h = cast("list[float]", numbers)
        if not math.isfinite(x + w) or not math.isfinite(y + h):
            fail(points_error, "image-annotator-invalid-points")
            return None
        from_bbox = [[x, y], [x + w, y + h]]
        if points is None:
            points = from_bbox
        elif not _same_box(points, from_bbox):
            fail(
                f"Annotation {index} (box) has both `points` and `bbox`, and they "
                "describe different boxes. Give one of them.",
                "image-annotator-conflicting-box",
            )
            return None
    if points is None:
        fail(points_error, "image-annotator-invalid-points")
        return None
    count = len(points)
    if (kind in {"box", "point"} and count != _MINIMUM[kind]) or count < _MINIMUM[kind]:
        fail(points_error, "image-annotator-invalid-points")
        return None
    if kind == "box":
        points = _corners(points)
    points = [[_round(x), _round(y)] for x, y in points]
    bbox = _bbox_of(points)
    if not all(math.isfinite(n) for n in bbox):
        fail(points_error, "image-annotator-invalid-points")
        return None
    meta = annotation.get("meta")
    if meta is not None:
        try:
            json.dumps(meta, allow_nan=False)
            # And what orjson, which writes the widget where it is installed,
            # cannot: an integer beyond 64 bits, which no browser holds
            # exactly anyway. Checked here, for the standard library writes it.
            serializable = not _has_wide_integer(meta)
        except (TypeError, ValueError):
            serializable = False
        if not serializable:
            fail(
                f"The `meta` of annotation {index} must be JSON-serializable.",
                "image-annotator-invalid-meta",
            )
            return None
    label = annotation.get("label")
    shape_id = annotation.get("id")
    return {
        "type": kind,
        "points": points,
        "bbox": bbox,
        "label": None if label is None else str(label),
        "id": str(index) if shape_id is None else str(shape_id),
        "meta": meta,
    }


# How far `points` and `bbox` may be apart and describe the same box: both
# are rounded to a hundredth of a pixel, the browser's too, so that `x + w`
# can miss the right edge by that much, and by a float's error.
_BOX_TOLERANCE = 0.01 + 1e-9


def _same_box(points: list[list[float]], from_bbox: list[list[float]]) -> bool:
    """Whether a box's corners and its bbox describe the same box, to the
    rounding of their coordinates."""
    return all(
        abs(a - b) <= _BOX_TOLERANCE
        for corner, other in zip(_corners(points), _corners(from_bbox), strict=True)
        for a, b in zip(corner, other, strict=True)
    )


def _has_wide_integer(value: object) -> bool:
    """Whether a JSON value holds an integer orjson cannot write: below
    -2**63 or above 2**64 - 1."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, int) and not isinstance(item, bool):
            if not -(2**63) <= item < 2**64:
                return True
        elif isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
    return False


def _corners(points: list[list[float]]) -> list[list[float]]:
    """A box's top-left and bottom-right corners, whichever way it is given."""
    (x1, y1), (x2, y2) = points
    return [[min(x1, x2), min(y1, y2)], [max(x1, x2), max(y1, y2)]]


def _checked_value(value: Any) -> list[dict[str, Any]]:
    """The annotations of `value` (or of an assignment to
    `st.session_state[key]`), checked as FR-23 says."""
    if value is None:
        return []
    if isinstance(value, ImageAnnotationState):
        value = value["annotations"]
    if isinstance(value, (str, bytes, Mapping)) or not isinstance(value, Sequence):
        raise _error(
            "`value` must be a list of annotations (dicts), not "
            f"{type(value).__name__}.",
            "image-annotator-invalid-value",
        )
    annotations = [_normalized(index, item) for index, item in enumerate(value)]
    seen: dict[str, int] = {}
    for index, annotation in enumerate(annotations):
        assert annotation is not None  # noqa: S101 (validated above)
        first = seen.setdefault(annotation["id"], index)
        if first != index:
            raise _error(
                f'Annotations {first} and {index} have the same id "{annotation["id"]}".',
                "image-annotator-duplicate-id",
            )
    return annotations  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]


def _browser_value(annotations: Any) -> list[dict[str, Any]]:
    """The annotations a browser sent: what the widget returns, with the
    shapes it cannot take left out and their ids kept."""
    if not isinstance(annotations, list):
        return []
    shapes = []
    seen = set()
    for index, annotation in enumerate(annotations):
        shape = _normalized(index, annotation, strict=False)
        if shape is None or shape["id"] in seen:
            continue
        seen.add(shape["id"])
        shapes.append(shape)
    return shapes


# -- The options --------------------------------------------------------------


def _checked_shape_types(shape_types: Any) -> list[str]:
    given = [shape_types] if isinstance(shape_types, str) else shape_types
    try:
        kinds = list(given)
    except TypeError:
        kinds = []
    if not kinds or any(kind not in SHAPE_TYPES for kind in kinds):
        raise _error(
            '`shape_types` must be one or more of "box", "polygon", "line" and '
            f'"point", not {shape_types!r}.',
            "image-annotator-invalid-shape-types",
        )
    return [kind for kind in SHAPE_TYPES if kind in kinds]


def _checked_labels(labels: Any) -> list[tuple[str, str | None]]:
    """The labels, in order, each with the color it asks for, None for the
    theme's next."""
    if labels is None:
        return []
    invalid = _error(
        "`labels` must be a non-empty sequence of non-empty strings, or None.",
        "image-annotator-invalid-labels",
    )
    if isinstance(labels, Mapping):
        entries = list(labels.items())
    elif isinstance(labels, (str, bytes)) or not isinstance(labels, Sequence):
        raise invalid
    else:
        entries = [(label, None) for label in labels]
    if not entries or any(not isinstance(name, str) or not name for name, _ in entries):
        raise invalid
    seen = set()
    for name, color in entries:
        if name in seen:
            raise _error(
                f'`labels` contains "{name}" more than once.',
                "image-annotator-duplicate-labels",
            )
        seen.add(name)
        if color is not None and not (
            isinstance(color, str) and (_HEX.fullmatch(color) or color in NAMED_COLORS)
        ):
            raise _error(
                f'The color of label "{name}" must be a CSS hex color or one of '
                f'{", ".join(NAMED_COLORS)}, not "{color}".',
                "image-annotator-invalid-label-color",
            )
    return entries


def _checked_image(image: Any) -> None:
    if isinstance(image, (list, tuple)):
        raise _error(
            "`image_annotator` takes a single image, not a list. Call it once "
            "per image.",
            "image-annotator-multiple-images",
        )
    svg = _error(
        "`image_annotator` cannot annotate SVG images: pass a raster image "
        "(PNG, JPEG, WebP, NumPy array or PIL image).",
        "image-annotator-svg-image",
    )
    text = image
    if isinstance(image, Path):
        text = str(image)
    if isinstance(text, str):
        if text.lower().split("?")[0].endswith(".svg"):
            raise svg
        if re.match(r"\s*(<\?xml[\s\S]*<svg\b|<svg\b)", text):
            raise svg
    if isinstance(image, (bytes, bytearray)) and re.match(
        rb"\s*(<\?xml[\s\S]*<svg\b|<svg\b)", bytes(image[:4096])
    ):
        raise svg


def _is_url(image: Any) -> bool:
    return isinstance(image, str) and re.match(r"(https?:)?//", image) is not None


def _image_hash(image: Any) -> str:
    """The same content identity (FR-15), without assembling a large buffer."""
    hasher = hashlib.sha256()
    if _is_url(image):
        hasher.update(image.encode())
    elif hasattr(image, "shape") and hasattr(image, "tobytes"):
        import numpy as np  # noqa: PLC0415

        hasher.update(f"{image.shape}{image.dtype}".encode())
        if type(image) is np.ndarray:
            update_array_bytes(hasher.update, image)
        else:
            hasher.update(image.tobytes())
    elif (
        hasattr(image, "size") and hasattr(image, "mode") and hasattr(image, "tobytes")
    ):
        from PIL import Image  # noqa: PLC0415

        hasher.update(f"{image.size}{image.mode}".encode())
        if (
            type(image) is Image.Image
            and image.width * image.height > _HASH_STRIP_PIXELS
            and "tobytes" not in vars(image)
        ):
            # A full-width strip retains Pillow's scanline packing, including
            # the padding bits at the end of each row of a bilevel image.
            rows = max(1, _HASH_STRIP_PIXELS // image.width)
            for top in range(0, image.height, rows):
                box = (0, top, image.width, min(top + rows, image.height))
                hasher.update(image.crop(box).tobytes())
        else:
            hasher.update(image.tobytes())
    elif isinstance(image, (bytes, bytearray)):
        hasher.update(bytes(image))
    elif isinstance(image, io.BytesIO):
        hasher.update(image.getvalue())
    elif isinstance(image, (str, Path)) and Path(image).is_file():
        # A single bounded buffer, reused even for very large image files.
        with Path(image).open("rb") as source:
            buffer = bytearray(1024 * 1024)
            view = memoryview(buffer)
            while size := source.readinto(buffer):
                hasher.update(view[:size])
    elif hasattr(image, "getvalue"):
        hasher.update(bytes(image.getvalue()))
    else:
        hasher.update(repr(image).encode())
    return hasher.hexdigest()


def _size(image: Any) -> tuple[int | None, int | None]:
    """The image's size in pixels, which the shapes are placed in; None for
    an image the browser loads from a URL (FR-6)."""
    from PIL import Image  # noqa: PLC0415

    if _is_url(image):
        return None, None
    if hasattr(image, "size") and hasattr(image, "mode"):
        return int(image.size[0]), int(image.size[1])
    if hasattr(image, "shape") and len(getattr(image, "shape", ())) >= 2:  # noqa: PLR2004
        return int(image.shape[1]), int(image.shape[0])
    data: Any = image
    if isinstance(data, (bytes, bytearray)):
        data = io.BytesIO(bytes(data))
    elif hasattr(data, "getvalue") and not isinstance(data, io.BytesIO):
        data = io.BytesIO(bytes(data.getvalue()))
    elif isinstance(data, Path):
        data = str(data)
    position = data.tell() if hasattr(data, "tell") else None  # ty: ignore[not-callable]
    with Image.open(data) as opened:
        size = opened.size
    if position is not None:
        data.seek(position)  # ty: ignore[missing-union-attribute]
    return int(size[0]), int(size[1])


# -- The component ------------------------------------------------------------


def _component() -> Any:
    """The component's definition, registered the first time the widget is
    drawn, and again if the registry was cleared since."""
    import blitnoi as bn  # noqa: PLC0415 (import cycle)
    from blitnoi.components.v2.component_manager import (  # noqa: PLC0415
        get_bidi_component_manager,
    )

    manager = get_bidi_component_manager()
    definition = manager.get(COMPONENT)
    if definition is None:
        bn.components.v2.component(
            COMPONENT,
            css=(_ASSETS / "annotator.css").read_text(encoding="utf-8"),
            js=(_ASSETS / "annotator.js").read_text(encoding="utf-8"),
            isolate_styles=True,
        )
        definition = manager.get(COMPONENT)
    return definition


def _record(key: str) -> dict[str, Any]:
    """What the script last set a keyed widget to: the revision, the value,
    and the image it was for."""
    try:
        record: dict[str, Any] = session_state()[f"{_STATE_PREFIX}{key}"]
    except KeyError:
        return {"rev": 0, "value": None, "image": None}
    return record


def _set_record(key: str, record: dict[str, Any]) -> None:
    session_state()[f"{_STATE_PREFIX}{key}"] = record


def _browser_state(ui_value: Any) -> Mapping[str, Any] | None:
    """The widget's value a browser holds: `{"rev", "annotations", "size"}`."""
    state = ui_value
    if isinstance(state, str):
        try:
            state = _json.loads(state)
        except (_json.JSONDecodeError, TypeError):
            return None
    if not isinstance(state, Mapping):
        return None
    value = state.get(_STATE)
    return value if isinstance(value, Mapping) else None


def image_annotator(
    label: str,
    image: Any,
    value: Sequence[Mapping[str, Any]] | None = None,
    *,
    labels: Sequence[str] | Mapping[str, str | None] | None = None,
    shape_types: Sequence[ShapeType] | ShapeType = SHAPE_TYPES,
    key: str | int | None = None,
    help: str | None = None,  # noqa: A002
    on_change: Callable[..., Any] | None = None,
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    disabled: bool = False,
    label_visibility: Literal["visible", "hidden", "collapsed"] = "visible",
    width: int | Literal["stretch", "content"] = "stretch",
    height: int | Literal["content"] = "content",
    channels: Literal["RGB", "BGR"] = "RGB",
) -> ImageAnnotationState:
    """Display an image the viewer draws boxes, polygons, lines and points
    on (Blitnoï extension).

    Every coordinate is in the source image's own pixels, whatever size the
    image is shown at: the origin is the top-left corner of the top-left
    pixel, x grows to the right and y down, and the pixel (i, j) covers
    [i, i+1) × [j, j+1)::

        (0, 0) ───────► x
          │  ┌─────┐
          │  │ box │  points [[x1, y1], [x2, y2]], bbox [x, y, w, h]
          ▼  └─────┘
          y

    Parameters
    ----------
    label : str
        What the widget is for, shown above it, and its accessible name.
    image : numpy.ndarray, PIL.Image, bytes, BytesIO, str or Path
        One image, as ``st.image`` takes it: an array, a PIL image, encoded
        bytes, a path, or a URL, which the browser loads. SVG is refused.
    value : list of dict or None
        The annotations shown first. Each is a dict with ``type`` ("box",
        "polygon", "line" or "point"), ``points``, a list of ``[x, y]`` (a
        box's two corners, 3 or more for a polygon, 2 or more for a line,
        one for a point), or, for a box, ``bbox`` ``[x, y, width, height]``
        instead; and optionally ``label``, ``id`` and ``meta``, any
        JSON-serializable value the widget passes through.
    labels : list of str, dict or None
        The labels a shape can take, in order: the first is the active one.
        A dict gives each its color, a CSS hex color or one of red, orange,
        yellow, green, blue, violet, gray and primary; None, or a list,
        takes the theme's chart colors.
    shape_types : str or list of str
        The drawing tools: "box", "polygon", "line" and "point". Shapes of
        the others in ``value`` are shown, and can be edited and deleted.
    key : str or int
        The widget's key. With one, the widget keeps the viewer's edits
        while its image stays the same, and ``st.session_state[key] = [...]``
        before the call gives it new shapes. A new image starts again from
        ``value``.
    help : str or None
        A tooltip next to the label, and the drawing area's description.
    on_change : callable
        Called once per completed edit, before the rerun.
    args, kwargs
        What ``on_change`` is called with.
    disabled : bool
        Shows the shapes, which can be selected, zoomed and panned, but not
        changed.
    label_visibility : "visible", "hidden" or "collapsed"
        As for Streamlit's widgets.
    width : "stretch", "content" or int
        The widget's width: its container's, the image's own, capped at the
        container's, or pixels.
    height : "content" or int
        The drawing area's height: the image's aspect ratio at that width,
        or pixels, the image fitted inside and centered.
    channels : "RGB" or "BGR"
        As in ``st.image``, for OpenCV's arrays.

    Returns
    -------
    ImageAnnotationState
        ``annotations``, the shapes as the viewer left them, each with
        ``type``, ``points``, ``bbox``, ``label``, ``id`` and ``meta``, in
        the order they were made; ``image_width`` and ``image_height``. The
        app reruns once per completed edit.

    Examples
    --------
    Correct a model's detections, and save them:

    >>> state = bn.ext.image_annotator(
    ...     "Correct the detections", frame, value=predictions,
    ...     labels={"car": "blue", "person": "red"}, key=f"frame-{index}",
    ... )
    >>> if bn.button("Save"):
    ...     save(bn.ext.to_coco(state, image_id=index))

    Show annotations only:

    >>> bn.ext.image_annotator("Ground truth", frame, truth, disabled=True)
    """
    from blitnoi._commands import _check_height, _check_width  # noqa: PLC0415
    from blitnoi._delta_generator import main_dg  # noqa: PLC0415 (import cycle)
    from blitnoi._extra_widgets import checked_label  # noqa: PLC0415
    from blitnoi._media import _image_to_url  # noqa: PLC0415
    from blitnoi._widgets import (  # noqa: PLC0415
        _callback,
        _label_visibility,
        _register,
    )

    # Where `bn.foo` writes: the innermost `with` container.
    self: DeltaGenerator = main_dg
    key = user_key(key)
    callback, _ = _callback(self, on_change)
    label = checked_label(label)
    _label_visibility(label_visibility)
    _check_width(width, allow_content=True)
    _check_height(height, allow_content=True)
    _checked_image(image)
    kinds = _checked_shape_types(shape_types)
    label_colors = _checked_labels(labels)
    names = [name for name, _ in label_colors]
    initial = _checked_value(value)
    channel_order = str(channels).upper()
    image_width, image_height = _size(image)
    image_hash = _image_hash(image)

    widget_id = element_id(
        "blitnoi_image_annotator",
        user_key=key,
        dg=self,
        key_as_main_identity=frozenset({"image"}),
        image=image_hash,
        # With a key these options do not contribute to identity. Avoid
        # serializing all the geometry a second time just to discard it.
        value=_json.dumps(initial, sort_keys=True) if key is None else "",
        labels=_json.dumps(label_colors) if key is None else "",
        shape_types=",".join(kinds),
    )
    # A keyed widget's record is under its key; any other's, under its ID,
    # which only a form's clear gives one.
    record_key = key if key is not None else widget_id
    found = _record(record_key)
    record: dict[str, Any] | None = None if key is None and found["rev"] == 0 else found
    if record is not None and record["image"] != image_hash:
        # A new image starts again from `value` (FR-15).
        record = {"rev": record["rev"], "value": None, "image": image_hash}

    def state_of(
        annotations: list[dict[str, Any]], size: Any = None
    ) -> ImageAnnotationState:
        width_, height_ = image_width, image_height
        if width_ is None and isinstance(size, list) and len(size) == 2:  # noqa: PLR2004
            dimensions = [_number(n) for n in size]
            if all(n is not None and n > 0 and n.is_integer() for n in dimensions):  # ty: ignore[missing-union-attribute]
                width_, height_ = (int(n) for n in cast("list[float]", dimensions))
        return ImageAnnotationState(annotations, width_, height_, names)

    def base() -> ImageAnnotationState:
        """The value before any edit: the script's, set or given."""
        if record is not None and record["value"] is not None:
            return state_of(record["value"])
        return state_of(initial)

    def deserialize(ui_value: Any) -> ImageAnnotationState:
        held = _browser_state(ui_value) if ui_value is not None else None
        revision = 0 if record is None else record["rev"]
        if held is None or held.get("rev") != revision:
            # Nothing yet, or edits of a value the script has replaced since.
            return base()
        return state_of(_browser_value(held.get("annotations")), held.get("size"))

    def serialize(state: Any) -> str:
        annotations = (
            state["annotations"] if isinstance(state, ImageAnnotationState) else []
        )
        revision = 0 if record is None else record["rev"]
        return _json.dumps(
            {_STATE: {"rev": revision, "annotations": annotations, "size": None}}
        )

    shown, set_by_script = _register(
        widget_id,
        key,
        deserialize,
        "json_value",
        callback,
        args,
        kwargs,
        bool(disabled),
        serialize,
        form_id=self._current_form_id(),
    )
    if key is not None:
        record = record or {"rev": 0, "value": None, "image": image_hash}
        if set_by_script:
            # `st.session_state[key] = [...]` (FR-16): a new revision, which
            # the browser takes in place of its shapes and its undo history.
            annotations = _checked_value(shown)
            record = {
                "rev": record["rev"] + 1,
                "value": annotations,
                "image": image_hash,
            }
            shown = state_of(annotations)
            session_state().reset_state_value(key, shown)
    if not isinstance(shown, ImageAnnotationState):
        shown = base()
    shapes_shown = shown["annotations"]
    form_id = self._current_form_id()
    context = current()
    block = context.form_blocks.get(form_id) if form_id and context else None
    if (
        block is not None
        and block.clear_on_submit
        and session_state().form_submitted(form_id)
    ):
        # `clear_on_submit=True` (FR-17): the run sees what was submitted,
        # and the browser goes back to `value` under a new revision.
        revision = 0 if record is None else record["rev"]
        record = {"rev": revision + 1, "value": None, "image": image_hash}
        shapes_shown = initial
    if record is not None and record != _record(record_key):
        _set_record(record_key, record)

    # The image, at its own resolution, lives as long as the widget does.
    url = _image_to_url(
        image, 0, False, channel_order, "auto", self._get_delta_path_str()
    )
    definition = _component()
    data = {
        "id": widget_id,
        "url": url,
        "width": image_width,
        "height": image_height,
        "value": shapes_shown,
        "rev": 0 if record is None else record["rev"],
        "labels": [[name, color] for name, color in label_colors],
        "shapeTypes": kinds,
        "disabled": bool(disabled),
        "label": label,
        "labelVisibility": label_visibility,
        "help": "" if help is None else str(help),
        "displayWidth": width,
        "displayHeight": height,
        "validationError": session_state().validation_error(widget_id),
    }
    self._enqueue(
        _blitnoi.bidi_component(
            id=widget_id,
            component_name=COMPONENT,
            js_content=definition.js_content or "",
            js_source_path=definition.js_url or "",
            html_content="",
            css_content=definition.css_content or "",
            css_source_path=definition.css_url or "",
            form_id=self._current_form_id(),
            isolate_styles=True,
            data=_json.dumps(data),
            width=width,
            height="content",
        )
    )
    _form_rules.error_after(self, widget_id)
    return shown


# -- Conversions --------------------------------------------------------------


def _annotations_of(state: Any) -> list[dict[str, Any]]:
    if isinstance(state, Mapping):
        return list(state.get("annotations") or [])
    return list(state)


def _classes_of(state: Any, classes: Sequence[str] | None) -> list[str]:
    if classes is not None:
        return [str(name) for name in classes]
    return list(getattr(state, "_labels", ()))


def _unknown_label(annotation: Mapping[str, Any]) -> StreamlitAPIException:
    return _error(
        f'Annotation "{annotation.get("id")}" has label {annotation.get("label")!r}, '
        "which is not in `classes`.",
        "annotation-export-unknown-label",
    )


def _left_out(count: int, kinds: str, format_name: str) -> None:
    if count:
        _LOGGER.warning(
            "%d %s left out of the %s export, which has no such shapes.",
            count,
            kinds,
            format_name,
        )


def _polygon_area(points: list[list[float]]) -> float:
    total = 0.0
    for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1], strict=True):
        total += x1 * y2 - x2 * y1
    return abs(total) / 2


def to_coco(
    state: ImageAnnotationState | Sequence[Mapping[str, Any]],
    image_id: int | str = 0,
    categories: Sequence[str] | None = None,
) -> dict[str, Any]:
    """The annotations in COCO's format (Blitnoï extension): a dict with
    ``images``, ``annotations`` and ``categories``.

    Boxes give ``bbox``, polygons ``segmentation`` with their ``bbox`` and
    ``area``, and points ``keypoints`` ``[x, y, 2]``. COCO has no lines,
    which are left out with a warning. ``categories`` names the classes, in
    order, from id 1; by default, the widget's labels.
    """
    names = _classes_of(state, categories)
    ids = {name: index + 1 for index, name in enumerate(names)}
    width = state.get("image_width") if isinstance(state, Mapping) else None
    height = state.get("image_height") if isinstance(state, Mapping) else None
    annotations: list[dict[str, Any]] = []
    lines = 0
    for annotation in _annotations_of(state):
        kind = annotation["type"]
        if kind == "line":
            lines += 1
            continue
        if annotation.get("label") not in ids:
            raise _unknown_label(annotation)
        points = [list(point) for point in annotation["points"]]
        entry: dict[str, Any] = {
            "id": len(annotations) + 1,
            "image_id": image_id,
            "category_id": ids[annotation["label"]],
            "iscrowd": 0,
        }
        if kind == "box":
            x, y, w, h = _bbox_of(points)
            entry.update(bbox=[x, y, w, h], area=_round(w * h), segmentation=[])
        elif kind == "polygon":
            entry.update(
                segmentation=[[coordinate for point in points for coordinate in point]],
                bbox=_bbox_of(points),
                area=_round(_polygon_area(points)),
            )
        else:
            x, y = points[0]
            entry.update(
                keypoints=[x, y, 2], num_keypoints=1, bbox=[x, y, 0.0, 0.0], area=0.0
            )
        annotations.append(entry)
    _left_out(lines, "lines", "COCO")
    image: dict[str, Any] = {"id": image_id}
    if width is not None:
        image.update(width=width, height=height)
    return {
        "images": [image],
        "annotations": annotations,
        "categories": [{"id": ids[name], "name": name} for name in names],
    }


def to_yolo(
    state: ImageAnnotationState, classes: Sequence[str] | None = None
) -> list[str]:
    """The annotations in YOLO's format (Blitnoï extension): one line per box,
    ``"<class> <xc> <yc> <w> <h>"``, and per polygon,
    ``"<class> x1 y1 x2 y2 ..."``, normalized to [0, 1] with 6 decimals.
    Points and lines are left out, with a warning. ``classes`` numbers the
    classes from 0; by default, the widget's labels."""
    names = _classes_of(state, classes)
    ids = {name: index for index, name in enumerate(names)}
    width, height = state.get("image_width"), state.get("image_height")
    if not width or not height:
        raise _error(
            "YOLO coordinates need the image's size, which the browser has not "
            "reported yet for an image given by URL.",
            "annotation-export-unknown-size",
        )
    lines = []
    left_out = 0
    for annotation in _annotations_of(state):
        kind = annotation["type"]
        if kind in {"line", "point"}:
            left_out += 1
            continue
        if annotation.get("label") not in ids:
            raise _unknown_label(annotation)
        number = ids[annotation["label"]]
        if kind == "box":
            x, y, w, h = _bbox_of([list(p) for p in annotation["points"]])
            values = [(x + w / 2) / width, (y + h / 2) / height, w / width, h / height]
        else:
            values = [
                coordinate / size
                for point in annotation["points"]
                for coordinate, size in zip(point, (width, height), strict=True)
            ]
        lines.append(" ".join([str(number), *(f"{v:.6f}" for v in values)]))
    _left_out(left_out, "points and lines", "YOLO")
    return lines


def from_yolo(
    lines: str | Sequence[str],
    classes: Sequence[str],
    image_width: int,
    image_height: int,
) -> list[dict[str, Any]]:
    """Annotations from YOLO's lines (Blitnoï extension), for the widget's
    ``value``: a box from ``"<class> <xc> <yc> <w> <h>"``, a polygon from
    ``"<class> x1 y1 x2 y2 ..."``, in the image's pixels."""
    if isinstance(lines, str):
        lines = lines.splitlines()
    annotations = []
    for line in lines:
        tokens = line.split()
        if not tokens:
            continue
        number, *values = tokens
        label = classes[int(number)]
        coordinates = [float(v) for v in values]
        if len(coordinates) == 4:  # noqa: PLR2004
            xc, yc, w, h = coordinates
            x, y = (xc - w / 2) * image_width, (yc - h / 2) * image_height
            annotations.append(
                {
                    "type": "box",
                    "bbox": [
                        _round(x),
                        _round(y),
                        _round(w * image_width),
                        _round(h * image_height),
                    ],
                    "label": label,
                }
            )
        else:
            points = [
                [_round(x * image_width), _round(y * image_height)]
                for x, y in zip(coordinates[::2], coordinates[1::2], strict=True)
            ]
            annotations.append({"type": "polygon", "points": points, "label": label})
    return annotations


def from_coco(
    annotations: Sequence[Mapping[str, Any]],
    categories: Sequence[Mapping[str, Any]] | Mapping[int, str],
) -> list[dict[str, Any]]:
    """Annotations from COCO's annotation dicts (Blitnoï extension), for the
    widget's ``value``: a polygon from a ``segmentation``, a point from a
    single ``keypoints`` triple, and a box from a ``bbox`` otherwise.
    ``categories`` is COCO's list of ``{"id", "name"}``, or a dict from id
    to name."""
    if isinstance(categories, Mapping):
        names = {int(k): str(v) for k, v in categories.items()}
    else:
        names = {int(c["id"]): str(c["name"]) for c in categories}
    result = []
    for annotation in annotations:
        category = annotation.get("category_id")
        shape: dict[str, Any] = {
            "label": names.get(category) if category is not None else None
        }
        if annotation.get("id") is not None:
            shape["id"] = str(annotation["id"])
        segmentation = annotation.get("segmentation")
        keypoints = annotation.get("keypoints")
        if isinstance(segmentation, list) and segmentation and segmentation[0]:
            flat = segmentation[0]
            shape.update(
                type="polygon",
                points=[list(p) for p in zip(flat[::2], flat[1::2], strict=False)],
            )
        elif keypoints and len(keypoints) == 3:  # noqa: PLR2004
            shape.update(type="point", points=[[keypoints[0], keypoints[1]]])
        else:
            shape.update(type="box", bbox=list(annotation["bbox"]))
        result.append(shape)
    return result
