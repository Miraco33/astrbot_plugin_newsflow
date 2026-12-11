import importlib.util
import logging
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


def _load_renderer():
    path = Path(__file__).resolve().parents[1] / "rendering" / "playwright.py"
    spec = importlib.util.spec_from_file_location("newsflow_playwright_for_test", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(
        "sys.modules",
        {"astrbot.api": SimpleNamespace(logger=logging.getLogger(__name__))},
    ):
        spec.loader.exec_module(module)
    return module


renderer_module = _load_renderer()
_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PIXELS = b"\0\xff\0\0"
_COMPRESSED = zlib.compress(_PIXELS)


def _chunk(kind: bytes, payload: bytes = b"") -> bytes:
    return (
        struct.pack(">I4s", len(payload), kind)
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload))
    )


_HEADER = _SIGNATURE + _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
_FOOTER = _chunk(b"tEXt", b"Comment\0keep this chunk") + _chunk(b"IEND")
_SINGLE = _HEADER + _chunk(b"IDAT", _COMPRESSED) + _FOOTER
_SPLIT = (
    _HEADER
    + _chunk(b"IDAT", _COMPRESSED[:3])
    + _chunk(b"IDAT")
    + _chunk(b"IDAT", _COMPRESSED[3:])
    + _FOOTER
)


class PngNormalizationTests(unittest.TestCase):
    def test_merges_consecutive_chunks_without_changing_pixels_or_other_chunks(self):
        normalized = renderer_module._normalize_png_idat(_SPLIT)
        self.assertEqual(normalized, _SINGLE)
        self.assertEqual(renderer_module._normalize_png_idat(_SPLIT), normalized)
        self.assertIs(renderer_module._normalize_png_idat(normalized), normalized)
        length, kind = struct.unpack_from(">I4s", normalized, len(_HEADER))
        start = len(_HEADER) + 8
        payload = normalized[start : start + length]
        crc = struct.unpack_from(">I", normalized, start + length)[0]
        self.assertEqual(kind, b"IDAT")
        self.assertEqual(payload, _COMPRESSED)
        self.assertEqual(crc, zlib.crc32(kind + payload))
        self.assertEqual(zlib.decompress(payload), _PIXELS)

    def test_rejects_bad_crc_truncation_trailing_data_and_nonconsecutive_idat(self):
        bad_crc = bytearray(_SPLIT)
        bad_crc[len(_HEADER) + 11] ^= 1
        disjoint = (
            _HEADER
            + _chunk(b"IDAT", _COMPRESSED[:3])
            + _chunk(b"tEXt", b"Comment\0separate IDAT chunks")
            + _chunk(b"IDAT", _COMPRESSED[3:])
            + _FOOTER
        )
        for data in (
            bytes(bad_crc),
            _SPLIT[:-1],
            _SPLIT + b"junk",
            disjoint,
            _HEADER + _FOOTER,
        ):
            with self.subTest(data=data), self.assertRaisesRegex(RuntimeError, "PNG"):
                renderer_module._normalize_png_idat(data)


class NewsletterPngWriteTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_renderer_writes_normalized_png_and_preserves_it_on_error(
        self,
    ):
        renderer = renderer_module.NewsletterRenderer()
        renderer._init_renderer()
        page = SimpleNamespace(
            set_content=AsyncMock(),
            evaluate=AsyncMock(),
            screenshot=AsyncMock(side_effect=[_SPLIT, _SPLIT[:-1]]),
            close=AsyncMock(),
        )
        renderer._ensure_render_browser = AsyncMock(
            return_value=SimpleNamespace(new_page=AsyncMock(return_value=page)),
        )
        with tempfile.TemporaryDirectory() as directory:
            renderer.data_dir = Path(directory)
            output = await renderer._render_newsletter_to_file(
                "<p>News</p>", "2026-12-11"
            )
            self.assertEqual(output.read_bytes(), _SINGLE)
            with self.assertRaisesRegex(RuntimeError, "PNG"):
                await renderer._render_newsletter_to_file("<p>News</p>", "2026-12-11")
            self.assertEqual(output.read_bytes(), _SINGLE)
            self.assertEqual(list(output.parent.iterdir()), [output])
            self.assertEqual(page.close.await_count, 2)
