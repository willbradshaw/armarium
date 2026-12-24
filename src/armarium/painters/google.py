"""Paint with Google's image models, through the Gemini HTTP API."""

import base64
import io
import json
import os
import urllib.error
import urllib.request
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from PIL import Image, UnidentifiedImageError

if TYPE_CHECKING:
    from armarium.painters import Reference

# The beta version of the API: the only one that takes a background.
API = "https://generativelanguage.googleapis.com/v1beta/models"
KEY = "GEMINI_API_KEY"
# Models that paint on a transparent ground, the default first.
MODELS = ("gemini-nano-banana-3",)
# Input images one request may carry.
REFERENCE_LIMIT = 14
ASPECT_RATIO = "1:1"
# 1024 by 1024 pixels at a square aspect ratio.
SIZE = "1K"
# Seconds to wait for a response: one request paints one candidate.
TIMEOUT = 600
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _refusal(exc: urllib.error.HTTPError) -> str:
    """Read why the API refused a request.

    Args:
        exc: The error response.

    Returns:
        str: The status and the API's message, when it sent one.
    """
    try:
        message = json.loads(exc.read())["error"]["message"]
    except ValueError, KeyError, TypeError, OSError:
        message = exc.reason
    return f"Google refused the request ({exc.code}): {message}"


def _body(prompt: str, references: Sequence["Reference"], transparent: bool) -> bytes:
    """Encode the request for one candidate.

    Args:
        prompt: What to paint.
        references: Images showing the style, sent after the prompt.
        transparent: Ask for a transparent ground; otherwise an opaque one.

    Returns:
        bytes: The JSON body.
    """
    parts: list[dict[str, Any]] = [{"text": prompt}]
    for reference in references:
        data = base64.b64encode(reference.data).decode()
        parts.append({"inline_data": {"mime_type": reference.media, "data": data}})
    return json.dumps(
        {
            "contents": [{"parts": parts}],
            "generationConfig": {
                "responseModalities": ["IMAGE"],
                "imageConfig": {
                    "background": "TRANSPARENT" if transparent else "OPAQUE",
                    "aspectRatio": ASPECT_RATIO,
                    "imageSize": SIZE,
                },
            },
        }
    ).encode()


def _picture(answer: bytes) -> bytes:
    """Read the picture from the API's answer to one request.

    The model may send sketches made while thinking before the picture; the
    last image that is not one of those is the picture.

    Args:
        answer: The response body.

    Returns:
        bytes: The picture's bytes, in the format the API chose.

    Raises:
        ValueError: The answer holds no picture; the message gives the API's
            reason and explanation, when it sent them.
    """
    reasons: list[object] = []
    try:
        reply = json.loads(answer)
        reasons.append((reply.get("promptFeedback") or {}).get("blockReason"))
        candidate = reply["candidates"][0]
        reasons.append(candidate.get("finishReason"))
        reasons.append(candidate.get("finishMessage"))
        images = [
            part["inlineData"]["data"]
            for part in candidate["content"]["parts"]
            if "inlineData" in part and not part.get("thought")
        ]
        return base64.b64decode(images[-1])
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        said = [reason for reason in reasons if reason and isinstance(reason, str)]
        raise ValueError(
            ": ".join(["Google answered without an image", *said])
        ) from exc


def _png(data: bytes) -> bytes:
    """Give a picture as PNG, converting it when it is in another format.

    The API sends an opaque picture as JPEG.

    Args:
        data: The picture's bytes.

    Returns:
        bytes: The picture's PNG bytes; the same bytes when already PNG.

    Raises:
        ValueError: The bytes are not a picture.
    """
    if data.startswith(PNG_SIGNATURE):
        return data
    try:
        with Image.open(io.BytesIO(data)) as image:
            converted = io.BytesIO()
            image.save(converted, format="PNG")
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Google answered without an image") from exc
    return converted.getvalue()


class Google:
    """Google's Nano Banana models."""

    key = KEY
    default_model = MODELS[0]

    def accepts(self, model: str) -> bool:
        """Say whether a model is one of MODELS.

        Args:
            model: The model's name.

        Returns:
            bool: Whether the painter can paint with it.
        """
        return model in MODELS

    def models(self) -> tuple[str, ...]:
        """List the models offered.

        Returns:
            tuple[str, ...]: MODELS.
        """
        return MODELS

    def reference_limit(self, model: str) -> int:
        """Say how many reference images one request may carry.

        Args:
            model: A model the painter accepts.

        Returns:
            int: REFERENCE_LIMIT, for every model.
        """
        return REFERENCE_LIMIT

    def paint(
        self,
        prompt: str,
        references: Sequence["Reference"],
        *,
        model: str,
        count: int,
        transparent: bool,
    ) -> list[bytes]:
        """Paint candidates, one request each.

        Args:
            prompt: What to paint.
            references: Images showing the style, at most REFERENCE_LIMIT.
            model: A model the painter accepts.
            count: How many candidates to paint.
            transparent: Paint on a transparent ground; otherwise on an
                opaque one, as the prompt describes.

        Returns:
            list[bytes]: Each candidate's PNG bytes.

        Raises:
            ValueError: GEMINI_API_KEY is not set, or the API refused a
                request or answered with something other than an image.
            OSError: The API cannot be reached.
        """
        key = os.environ.get(KEY)
        if not key:
            raise ValueError(f"{KEY} is not set")
        request = urllib.request.Request(
            f"{API}/{model}:generateContent",
            data=_body(prompt, references, transparent),
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            method="POST",
        )
        painted: list[bytes] = []
        for _ in range(count):
            try:
                with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                    answer = response.read()
            except urllib.error.HTTPError as exc:
                raise ValueError(_refusal(exc)) from exc
            painted.append(_png(_picture(answer)))
        return painted
