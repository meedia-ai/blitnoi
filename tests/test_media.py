# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Media elements, run in-process, against Streamlit's own helpers."""

import io
import struct
import unittest.mock
import warnings

import pytest

import blitnoi as bn
from blitnoi import _blitnoi, _media

np = pytest.importorskip("numpy")
streamlit_media = pytest.importorskip("streamlit.elements.media")
streamlit_storage = pytest.importorskip("streamlit.runtime.memory_media_file_storage")
streamlit_subtitles = pytest.importorskip("streamlit.elements.lib.subtitle_utils")


@pytest.mark.parametrize("size", [10, 3_000_000])
def test_file_ids_are_streamlits(size):
    data = bytes(range(256)) * (size // 256)

    for filename in (None, "a.vtt"):
        assert _media._calculate_file_id(
            data, "image/png", filename
        ) == streamlit_storage._calculate_file_id(data, "image/png", filename)


@pytest.mark.parametrize(
    "mimetype", ["audio/wav", "text/vtt", "image/jpeg", "video/mp4", "x/y"]
)
def test_extensions_are_streamlits(mimetype):
    assert _media._extension_for_mimetype(
        mimetype
    ) == streamlit_storage.get_extension_for_mimetype(mimetype)


def test_wav_files_are_streamlits():
    samples = np.sin(np.linspace(0, 10, 100))

    for data in (samples, np.stack([samples, -samples]), np.array([])):
        assert _media._make_wav(data, 8000) == streamlit_media._make_wav(data, 8000)


def test_srt_subtitles_become_vtt():
    srt = "1\n00:00:00,500 --> 00:00:01,000\nHello"

    assert _media._subtitle_bytes(srt) == streamlit_subtitles._srt_to_vtt(srt)
    assert _media._subtitle_bytes(srt.encode()).startswith(b"WEBVTT")


def test_youtube_urls_become_embeds():
    for url in (
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://youtu.be/dQw4w9WgXcQ",
        "https://example.com/video.mp4",
    ):
        assert _media._reshape_youtube_url(url) == streamlit_media._reshape_youtube_url(
            url
        )


def test_images_have_no_url_outside_a_run(monkeypatch):
    built = []
    build = _blitnoi.image_list
    monkeypatch.setattr(
        _blitnoi,
        "image_list",
        lambda images, **fields: (
            built.append((images, fields)),
            build(images, **fields),
        )[1],
    )

    bn.image(np.zeros((2, 2)), caption="x")
    bn.image("https://example.com/x.png")

    assert built[0] == ([("", "x", None)], {"link": "", "width": "content"})
    assert built[1][0] == [("https://example.com/x.png", "", None)]


def test_large_files_with_the_same_sample_are_served_apart():
    from blitnoi.testing.v1 import AppTest

    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "first = bytearray(3_000_000)\n"
        "second = bytearray(first)\n"
        "second[500_000] = 1\n"
        "bn.video(bytes(first), format='video/mp4')\n"
        "bn.video(bytes(second), format='video/mp4')\n"
        "bn.download_button('Get', bytes(second), mime='video/mp4')\n"
    ).run()
    assert not at.exception
    first, second = (video.proto.url for video in at.get("video"))
    download = at.get("download_button")[0].proto.url

    # The second's sample is the first's: Streamlit's ID would be the same.
    assert first != second
    for url, changed in ((first, 0), (second, 1), (download, 1)):
        content, _ = _blitnoi.media_file(url.rsplit("/", 1)[1].split(".", 1)[0])
        assert len(content) == 3_000_000
        assert content[500_000] == changed


@pytest.mark.parametrize(
    "data",
    [
        np.array([0, 1, 65535], dtype=">u2"),
        np.array([-(2**63), 2**63 - 1, 0], dtype=np.int64),
        np.array([0, 2**63, 2**64 - 1], dtype=np.uint64),
        np.array([False, True, True]),
        np.array([-1, 0.125, 0.5], dtype=np.float16),
        np.array([1, "3.5", -2], dtype=object),
        np.arange(100_011, dtype="float32").reshape(3, -1)[:, ::-2],
        np.asfortranarray(np.arange(99_999, dtype=">f8").reshape(3, -1)),
        np.broadcast_to(np.array([[-1.0], [0.5], [0.75]]), (3, 50_000)),
        np.empty((3, 0)),
    ],
)
def test_wav_matches_streamlit_for_dtypes_and_channel_layouts(data):
    data.setflags(write=False)
    assert _media._make_wav(data, 44_100) == streamlit_media._make_wav(data, 44_100)


@pytest.mark.parametrize("value", [0.0, np.nan, np.inf, -np.inf])
def test_wav_nonfinite_normalization_preserves_numpy_warnings(value):
    samples = np.zeros(100_000)
    samples[-1] = value

    def encode(function):
        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always")
            wav = function(samples, 8_000)
        return wav, [(w.category, str(w.message)) for w in seen]

    assert encode(_media._make_wav) == encode(streamlit_media._make_wav)


@pytest.mark.parametrize(
    ("mode", "file_format"),
    [("L", "PNG"), ("RGBA", "PNG"), ("RGB", "PNG"), ("RGBA", "JPEG"), ("P", "PNG")],
)
def test_resized_pillow_image_matches_encoded_source(monkeypatch, mode, file_format):
    from PIL import Image

    source = np.random.default_rng(73).integers(0, 256, (75, 150, 4), dtype=np.uint8)
    image = Image.fromarray(source).convert(mode)
    monkeypatch.setattr(_media, "add_media", lambda data, *_: data)
    original = _media._pil_to_bytes(image, file_format)
    assert _media._image_to_url(image, 47, False, "RGB", file_format, "id") == (
        _media._image_to_url(original, 47, False, "RGB", file_format, "id")
    )


@pytest.mark.parametrize("channels", ["RGB", "BGR"])
@pytest.mark.parametrize("clamp", [False, True])
def test_numpy_image_keeps_encoded_pixels_and_input(monkeypatch, channels, clamp):
    from PIL import Image

    rng = np.random.default_rng(887)
    image = rng.integers(0, 256, (23, 61, 4), dtype=np.uint8)[:, ::-2]
    original = image.copy()
    image.setflags(write=False)
    monkeypatch.setattr(_media, "add_media", lambda data, *_: data)
    expected = image[:, :, [2, 1, 0]] if channels == "BGR" else image
    encoded = _media._pil_to_bytes(Image.fromarray(expected.astype(np.uint8)), "PNG")
    for width in (17, 100):
        assert _media._image_to_url(image, width, clamp, channels, "PNG", "id") == (
            _media._image_to_url(encoded, width, clamp, "RGB", "PNG", "id")
        )
    np.testing.assert_array_equal(image, original)


def test_resized_png_keeps_transparency_and_decoder_limit(monkeypatch):
    from PIL import Image

    image = Image.new("RGB", (60, 40), "red")
    monkeypatch.setattr(_media, "add_media", lambda data, *_: data)
    image.info["transparency"] = (255, 0, 0)
    encoded = _media._pil_to_bytes(image, "PNG")
    assert _media._image_to_url(image, 30, False, "RGB", "PNG", "id") == (
        _media._image_to_url(encoded, 30, False, "RGB", "PNG", "id")
    )
    image.info.clear()
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    with pytest.raises(bn.errors.StreamlitAPIException) as raised:
        _media._image_to_url(image, 30, False, "RGB", "PNG", "id")
    assert raised.value.error_id == "image-too-large"


# Streamlit 1.68 (#17868): images that would not convert the same everywhere.
_EPS_BYTES = (
    b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\n%%EndComments\n%%EOF\n"
)
# A placeable WMF header, which Pillow identifies without rendering anything.
_WMF_BYTES = (
    struct.pack("<IHhhhhHIH", 0x9AC6CDD7, 0, 0, 0, 1000, 1000, 1440, 0, 0)
    + b"\x01\x00\x09\x00"
    + b"\x00" * 32
)


def _encoded(size, image_format):
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", size, "red").save(buffer, format=image_format)
    return buffer.getvalue()


def _streamlit_image_to_url(image, output_format="auto"):
    from streamlit.elements.lib.image_utils import image_to_url
    from streamlit.elements.lib.layout_utils import LayoutConfig

    return image_to_url(
        image, LayoutConfig(width="stretch"), False, "RGB", output_format, "id"
    )


def _error_of(function):
    try:
        function()
    except Exception as error:  # noqa: BLE001 (the error is the result)
        return type(error).__name__, str(error), getattr(error, "error_id", None)
    return None


@pytest.mark.parametrize("output_format", ["auto", "PNG"])
@pytest.mark.parametrize(
    "to_input",
    [
        bytes,
        io.BytesIO,
        lambda data: __import__("PIL.Image").Image.open(io.BytesIO(data)),
    ],
    ids=["bytes", "BytesIO", "PIL"],
)
def test_eps_images_are_refused_without_rendering(output_format, to_input):
    with unittest.mock.patch("PIL.EpsImagePlugin.Ghostscript") as ghostscript:
        got = _error_of(
            lambda: _media._image_to_url(
                to_input(_EPS_BYTES), "stretch", False, "RGB", output_format, "id"
            )
        )
        want = _error_of(
            lambda: _streamlit_image_to_url(to_input(_EPS_BYTES), output_format)
        )
    ghostscript.assert_not_called()
    assert got == want
    assert got[2] == "image-format-not-supported"


def test_wmf_images_are_refused():
    got = _error_of(
        lambda: _media._image_to_url(_WMF_BYTES, "stretch", False, "RGB", "auto", "id")
    )
    assert got == _error_of(lambda: _streamlit_image_to_url(_WMF_BYTES))
    assert "WMF and EMF images are not supported" in got[1]


@pytest.mark.parametrize("limit", [49, 99])
def test_images_over_the_pixel_limit_are_refused(monkeypatch, limit):
    from PIL import Image

    data = _encoded((10, 10), "PNG")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", limit)
    with warnings.catch_warnings():
        # Pillow warns about the images under twice its limit as it opens them.
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        got = _error_of(
            lambda: _media._image_to_url(data, "stretch", False, "RGB", "auto", "id")
        )
        want = _error_of(lambda: _streamlit_image_to_url(data))
    assert got == want
    assert got[2] == "image-too-large"
    # Under twice the limit, Pillow opens the image, whose size is named.
    assert ("(10x10 pixels)" in got[1]) == (limit == 99)


@pytest.mark.parametrize(
    "image",
    [
        lambda: np.zeros((10, 11, 3), dtype=np.uint8),
        lambda: __import__("PIL.Image").Image.new("RGB", (11, 10)),
    ],
    ids=["numpy", "PIL"],
)
def test_arrays_and_pillow_images_over_the_pixel_limit_are_refused(monkeypatch, image):
    from PIL import Image

    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    got = _error_of(
        lambda: _media._image_to_url(image(), "stretch", False, "RGB", "auto", "id")
    )
    with warnings.catch_warnings():
        # Streamlit checks an array's image as it reopens its encoding.
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        assert got == _error_of(lambda: _streamlit_image_to_url(image()))
    assert got[2] == "image-too-large"


def test_images_at_the_pixel_limit_are_accepted(monkeypatch):
    from PIL import Image

    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    monkeypatch.setattr(_media, "add_media", lambda data, *_: data)
    data = _encoded((10, 10), "PNG")
    # An opaque PNG becomes a JPEG.
    assert _media._image_to_url(data, "stretch", False, "RGB", "auto", "id")[:2] == (
        b"\xff\xd8"
    )


@pytest.mark.parametrize("path", [r"\\host\share\image.png", "//host/share/image.png"])
def test_windows_network_paths_are_refused_before_any_file_access(monkeypatch, path):
    monkeypatch.setattr(_media.os, "name", "nt")
    with (
        unittest.mock.patch.object(_media.os.path, "isfile") as isfile,
        pytest.raises(bn.errors.StreamlitAPIException) as raised,
    ):
        _media._image_to_url(path, "stretch", False, "RGB", "auto", "id")
    isfile.assert_not_called()
    assert raised.value.error_id == "image-network-path-not-supported"
    assert str(raised.value) == (
        "Network paths and device paths are not supported for images. "
        "Use a local path, a URL, or the image data instead."
    )


def test_downscaled_jpegs_are_decoded_at_a_reduced_size_as_streamlit_does():
    from PIL import Image, JpegImagePlugin
    from streamlit.elements.lib import image_utils
    from streamlit.elements.lib.layout_utils import LayoutConfig

    data = _encoded((1200, 800), "JPEG")
    with unittest.mock.patch.object(
        JpegImagePlugin.JpegImageFile,
        "draft",
        autospec=True,
        side_effect=JpegImagePlugin.JpegImageFile.draft,
    ) as draft:
        result = _media._ensure_image_size_and_format(data, 300, "JPEG")
    draft.assert_called_once_with(unittest.mock.ANY, None, (300, 200))
    assert Image.open(io.BytesIO(result)).size == (300, 200)
    assert result == image_utils._ensure_image_size_and_format(
        data, LayoutConfig(width=300), "JPEG"
    )


def test_very_wide_images_stay_one_pixel_tall():
    from PIL import Image

    result = _media._ensure_image_size_and_format(
        _encoded((60000, 10), "JPEG"), "stretch", "JPEG"
    )
    assert Image.open(io.BytesIO(result)).size == (1460, 1)


def test_a_favicon_streamlit_refuses_raises_instead_of_being_a_url(tmp_path):
    from blitnoi import _page_config

    eps = tmp_path / "icon.eps"
    eps.write_bytes(_EPS_BYTES)
    with pytest.raises(bn.errors.StreamlitAPIException) as raised:
        _page_config._get_favicon_string(str(eps))
    assert raised.value.error_id == "image-format-not-supported"
    # A string that is no image is still the favicon's URL.
    assert _page_config._get_favicon_string("https://example.com/i.png") == (
        "https://example.com/i.png"
    )
