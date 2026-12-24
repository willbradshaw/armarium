"""The Google painter sends prompts and reference images to the Gemini API."""

import base64
import io
import json
import urllib.error
import urllib.request
from typing import Any

import pytest
from PIL import Image

from armarium.painters import Reference
from armarium.painters import google as module
from armarium.painters.google import Google, _body, _picture, _png, _refusal

PAINTER = Google()
MODEL = "gemini-nano-banana-3"


def picture(kind: str, mode: str = "RGB") -> bytes:
    """Encode a small picture in a format."""
    data = io.BytesIO()
    Image.new(mode, (2, 3), "white").save(data, format=kind)
    return data.getvalue()


def image_part(data: bytes, **extra: Any) -> dict[str, Any]:
    """Build the part of an answer that carries an image."""
    encoded = base64.b64encode(data).decode()
    return {
        "inlineData": {"mimeType": "image/png", "data": encoded},
        "thoughtSignature": "c2lnbmF0dXJl",
        **extra,
    }


def answer(*parts: dict[str, Any], **extra: Any) -> bytes:
    """Build an answer whose one candidate carries parts."""
    candidate = {
        "content": {"parts": list(parts), "role": "model"},
        "finishReason": "STOP",
        "index": 0,
    }
    return json.dumps({"candidates": [candidate], **extra}).encode()


class Response(io.BytesIO):
    def __enter__(self) -> "Response":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


class TestGoogleAccepts:
    @pytest.mark.parametrize(
        ("model", "expected"),
        [
            ("gemini-nano-banana-3", True),
            ("gemini-nano-banana-3-2026-12-08", False),
            ("gemini-nano-banana-2.1", False),
            ("gemini-3-pro-image", False),
            ("gemini-2.5-flash-image", False),
            ("gpt-image-2.5-sunburst", False),
            ("", False),
        ],
    )
    def test_offers_only_models_that_paint_transparent(
        self, model: str, expected: bool
    ) -> None:
        assert PAINTER.accepts(model) is expected


class TestGoogleKey:
    def test_names_the_environment_variable(self) -> None:
        assert PAINTER.key == module.KEY


class TestGoogleModels:
    def test_lists_the_default_first(self) -> None:
        assert PAINTER.models() == ("gemini-nano-banana-3",)
        assert PAINTER.default_model == PAINTER.models()[0]


class TestGoogleReferenceLimit:
    def test_is_fourteen(self) -> None:
        assert PAINTER.reference_limit(MODEL) == 14


class TestRefusal:
    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            (
                b'{"error": {"code": 400, "message": "Invalid model."}}',
                "Google refused the request (400): Invalid model.",
            ),
            (b"<html>", "Google refused the request (400): Bad Request"),
            (b'{"error": "x"}', "Google refused the request (400): Bad Request"),
        ],
    )
    def test_reports_the_status_and_message(self, body: bytes, expected: str) -> None:
        exc = urllib.error.HTTPError(
            "https://x",
            400,
            "Bad Request",
            {},  # type: ignore[arg-type]
            io.BytesIO(body),
        )
        assert _refusal(exc) == expected


class TestBody:
    @pytest.mark.parametrize(
        ("transparent", "background"), [(True, "TRANSPARENT"), (False, "OPAQUE")]
    )
    def test_carries_the_prompt_then_the_references(
        self, transparent: bool, background: str
    ) -> None:
        references = [
            Reference("a.png", b"\x89PNG ref", "image/png"),
            Reference("b.webp", b"RIFF", "image/webp"),
        ]
        assert json.loads(_body("Paint it.", references, transparent)) == {
            "contents": [
                {
                    "parts": [
                        {"text": "Paint it."},
                        {
                            "inline_data": {
                                "mime_type": "image/png",
                                "data": base64.b64encode(b"\x89PNG ref").decode(),
                            }
                        },
                        {
                            "inline_data": {
                                "mime_type": "image/webp",
                                "data": base64.b64encode(b"RIFF").decode(),
                            }
                        },
                    ]
                }
            ],
            "generationConfig": {
                "responseModalities": ["IMAGE"],
                "imageConfig": {
                    "background": background,
                    "aspectRatio": "1:1",
                    "imageSize": "1K",
                },
            },
        }

    def test_without_references_carries_only_the_prompt(self) -> None:
        body = json.loads(_body("Paint it.", [], True))
        assert body["contents"] == [{"parts": [{"text": "Paint it."}]}]


class TestPicture:
    @pytest.mark.parametrize(
        "parts",
        [
            [image_part(b"final")],
            [{"text": "Here it is."}, image_part(b"final")],
            [image_part(b"sketch", thought=True), image_part(b"final")],
            [image_part(b"earlier"), image_part(b"final")],
            [image_part(b"final"), image_part(b"sketch", thought=True)],
        ],
    )
    def test_reads_the_last_image_that_is_not_a_thought(
        self, parts: list[dict[str, Any]]
    ) -> None:
        assert _picture(answer(*parts)) == b"final"

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            (b"<html>", "Google answered without an image"),
            (b"[]", "Google answered without an image"),
            (b"{}", "Google answered without an image"),
            (b'{"candidates": []}', "Google answered without an image"),
            (b'{"candidates": [{}]}', "Google answered without an image"),
            (
                b'{"candidates": [{"content": {"parts": [{"inlineData": {}}]}}]}',
                "Google answered without an image",
            ),
            (
                b'{"candidates": [{"content": {"parts": '
                b'[{"inlineData": {"data": "a"}}]}}]}',
                "Google answered without an image",
            ),
            (
                b'{"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}}',
                "Google answered without an image: PROHIBITED_CONTENT",
            ),
            (
                b'{"promptFeedback": {"blockReason": "SAFETY"}, '
                b'"candidates": [{"finishReason": "NO_IMAGE"}]}',
                "Google answered without an image: SAFETY: NO_IMAGE",
            ),
            (
                b'{"candidates": [{"finishReason": "IMAGE_SAFETY"}]}',
                "Google answered without an image: IMAGE_SAFETY",
            ),
            (
                b'{"candidates": [{"content": {}, "finishReason": "NO_IMAGE", '
                b'"index": 0}], "modelVersion": "gemini-nano-banana-3"}',
                "Google answered without an image: NO_IMAGE",
            ),
            (
                b'{"candidates": [{"content": {}, "finishReason": "IMAGE_OTHER", '
                b'"index": 0, "finishMessage": "Unable to show the image."}]}',
                "Google answered without an image: IMAGE_OTHER: "
                "Unable to show the image.",
            ),
            (
                b'{"candidates": [{"finishReason": "NO_IMAGE", '
                b'"content": {"parts": [{"text": "I cannot."}]}}]}',
                "Google answered without an image: NO_IMAGE",
            ),
            (
                answer(image_part(b"sketch", thought=True)),
                "Google answered without an image: STOP",
            ),
            (
                b'{"candidates": [{"finishReason": 7}]}',
                "Google answered without an image",
            ),
        ],
    )
    def test_reports_an_answer_without_an_image(
        self, body: bytes, expected: str
    ) -> None:
        with pytest.raises(ValueError) as caught:
            _picture(body)
        assert str(caught.value) == expected


class TestPng:
    def test_leaves_a_png_as_it_is(self) -> None:
        data = picture("PNG", "RGBA")
        assert _png(data) is data

    @pytest.mark.parametrize("kind", ["JPEG", "WEBP"])
    def test_converts_another_format(self, kind: str) -> None:
        converted = _png(picture(kind))
        assert converted.startswith(module.PNG_SIGNATURE)
        with Image.open(io.BytesIO(converted)) as image:
            assert (image.format, image.size) == ("PNG", (2, 3))

    @pytest.mark.parametrize("data", [b"", b"not a picture", picture("JPEG")[:20]])
    def test_refuses_what_is_not_a_picture(self, data: bytes) -> None:
        with pytest.raises(ValueError, match="Google answered without an image"):
            _png(data)


class TestGooglePaint:
    PNG = picture("PNG", "RGBA")

    @pytest.fixture
    def sent(self, monkeypatch: pytest.MonkeyPatch) -> list[urllib.request.Request]:
        requests: list[urllib.request.Request] = []

        def urlopen(request: urllib.request.Request, timeout: float) -> Response:
            assert timeout == module.TIMEOUT
            requests.append(request)
            return Response(answer(image_part(self.PNG)))

        monkeypatch.setenv("GEMINI_API_KEY", "key-test")
        monkeypatch.setattr(module.urllib.request, "urlopen", urlopen)
        return requests

    @pytest.mark.parametrize("count", [1, 3])
    @pytest.mark.parametrize("transparent", [True, False])
    def test_sends_one_request_for_each_candidate(
        self, sent: list[urllib.request.Request], count: int, transparent: bool
    ) -> None:
        references = [Reference("a.png", b"\x89PNG ref", "image/png")]
        painted = PAINTER.paint(
            "Paint it.", references, model=MODEL, count=count, transparent=transparent
        )
        assert painted == [self.PNG] * count
        assert len(sent) == count
        for request in sent:
            assert request.full_url == (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                "gemini-nano-banana-3:generateContent"
            )
            assert request.get_method() == "POST"
            assert request.get_header("X-goog-api-key") == "key-test"
            assert request.get_header("Content-type") == "application/json"
            assert request.data == _body("Paint it.", references, transparent)

    def test_gives_an_opaque_picture_as_png(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "key-test")
        monkeypatch.setattr(
            module.urllib.request,
            "urlopen",
            lambda request, timeout: Response(answer(image_part(picture("JPEG")))),
        )
        (painted,) = PAINTER.paint(
            "Paint it.", [], model=MODEL, count=1, transparent=False
        )
        assert painted.startswith(module.PNG_SIGNATURE)

    @pytest.mark.parametrize("value", [None, ""])
    def test_needs_an_api_key(
        self,
        sent: list[urllib.request.Request],
        monkeypatch: pytest.MonkeyPatch,
        value: str | None,
    ) -> None:
        if value is None:
            monkeypatch.delenv("GEMINI_API_KEY")
        else:
            monkeypatch.setenv("GEMINI_API_KEY", value)
        with pytest.raises(ValueError, match="GEMINI_API_KEY is not set"):
            PAINTER.paint("Paint it.", [], model=MODEL, count=1, transparent=True)
        assert sent == []

    def test_reports_a_refusal(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def urlopen(request: urllib.request.Request, timeout: float) -> Response:
            raise urllib.error.HTTPError(
                request.full_url,
                403,
                "Forbidden",
                {},  # type: ignore[arg-type]
                io.BytesIO(b'{"error": {"message": "API key not valid."}}'),
            )

        monkeypatch.setenv("GEMINI_API_KEY", "key-bad")
        monkeypatch.setattr(module.urllib.request, "urlopen", urlopen)
        with pytest.raises(
            ValueError, match=r"refused the request \(403\): API key not valid"
        ):
            PAINTER.paint("Paint it.", [], model=MODEL, count=1, transparent=True)

    @pytest.mark.parametrize(
        ("body", "message"),
        [
            (b"<html>", "Google answered without an image"),
            (
                b'{"candidates": [{"finishReason": "IMAGE_SAFETY"}]}',
                "Google answered without an image: IMAGE_SAFETY",
            ),
            (answer(image_part(b"not a picture")), "Google answered without an image"),
        ],
    )
    def test_reports_an_answer_without_an_image(
        self, monkeypatch: pytest.MonkeyPatch, body: bytes, message: str
    ) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "key-test")
        monkeypatch.setattr(
            module.urllib.request, "urlopen", lambda request, timeout: Response(body)
        )
        with pytest.raises(ValueError, match=f"^{message}$"):
            PAINTER.paint("Paint it.", [], model=MODEL, count=1, transparent=True)

    def test_an_unreachable_api_raises_oserror(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def urlopen(request: urllib.request.Request, timeout: float) -> Response:
            raise urllib.error.URLError("no route")

        monkeypatch.setenv("GEMINI_API_KEY", "key-test")
        monkeypatch.setattr(module.urllib.request, "urlopen", urlopen)
        with pytest.raises(OSError, match="no route"):
            PAINTER.paint("Paint it.", [], model=MODEL, count=1, transparent=True)
