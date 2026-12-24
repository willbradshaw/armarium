"""Painters are found by the models they offer."""

import pytest

from armarium.painters import PAINTERS, Reference, find_painter
from armarium.painters.google import Google
from armarium.painters.openai import OpenAI


class TestReference:
    def test_holds_an_image(self) -> None:
        reference = Reference("a.png", b"png", "image/png")
        assert (reference.name, reference.data, reference.media) == (
            "a.png",
            b"png",
            "image/png",
        )


class TestFindPainter:
    @pytest.mark.parametrize(
        ("model", "kind", "expected"),
        [
            (None, OpenAI, "gpt-image-2.5-sunburst"),
            ("gpt-image-2.5-flare", OpenAI, "gpt-image-2.5-flare"),
            (
                "gpt-image-2.5-flare-2026-09-08",
                OpenAI,
                "gpt-image-2.5-flare-2026-09-08",
            ),
            ("gemini-nano-banana-3", Google, "gemini-nano-banana-3"),
        ],
    )
    def test_finds_the_painter_that_offers_the_model(
        self, model: str | None, kind: type, expected: str
    ) -> None:
        painter, chosen = find_painter(model)
        assert (type(painter), chosen) == (kind, expected)

    @pytest.mark.parametrize(
        "model", ["gpt-image-2", "gpt-image-1", "dall-e-3", "gemini-3-pro-image", ""]
    )
    def test_refuses_a_model_no_painter_offers(self, model: str) -> None:
        with pytest.raises(
            ValueError,
            match=(
                f"no painter offers model {model}; choose one of "
                "gpt-image-2.5-sunburst, gpt-image-2.5-flare, gemini-nano-banana-3"
            ),
        ):
            find_painter(model)


class TestPainters:
    def test_the_first_painter_supplies_the_default(self) -> None:
        assert PAINTERS[0].default_model == "gpt-image-2.5-sunburst"

    def test_each_model_is_offered_by_one_painter(self) -> None:
        names = [name for painter in PAINTERS for name in painter.models()]
        assert len(names) == len(set(names))
        assert [type(painter) for painter in PAINTERS] == [OpenAI, Google]
