"""Painters are found by the models they offer."""

import pytest

from armarium.painters import (
    PAINTERS,
    Reference,
    _configured,
    find_painter,
    find_painters,
)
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


BOTH = {"GEMINI_API_KEY": "g", "OPENAI_API_KEY": "o"}
GOOGLE = {"GEMINI_API_KEY": "g"}
OPENAI = {"OPENAI_API_KEY": "o"}
NANO, SUNBURST, FLARE = (
    "gemini-nano-banana-3",
    "gpt-image-2.5-sunburst",
    "gpt-image-2.5-flare",
)


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Set only the API keys a test is parametrized with."""
    for painter in PAINTERS:
        monkeypatch.delenv(painter.key, raising=False)
    for name, value in request.param.items():
        monkeypatch.setenv(name, value)


class TestConfigured:
    @pytest.mark.parametrize(
        ("keys", "expected"),
        [
            (BOTH, [Google, OpenAI]),
            (GOOGLE, [Google]),
            (OPENAI, [OpenAI]),
            ({"GEMINI_API_KEY": "", "OPENAI_API_KEY": "o"}, [OpenAI]),
        ],
        indirect=["keys"],
    )
    def test_lists_the_painters_whose_key_is_set(
        self, keys: None, expected: list[type]
    ) -> None:
        assert [type(painter) for painter in _configured()] == expected

    @pytest.mark.parametrize(
        "keys", [{}, {"GEMINI_API_KEY": "", "OPENAI_API_KEY": ""}], indirect=True
    )
    def test_needs_a_key(self, keys: None) -> None:
        with pytest.raises(
            ValueError,
            match="no image model's key is set; set GEMINI_API_KEY or OPENAI_API_KEY",
        ):
            _configured()


class TestFindPainters:
    @pytest.mark.parametrize(
        ("keys", "models", "expected"),
        [
            (BOTH, None, [NANO]),
            (BOTH, [], [NANO]),
            (OPENAI, None, [SUNBURST]),
            (BOTH, ["all"], [NANO, SUNBURST]),
            (GOOGLE, ["all"], [NANO]),
            (OPENAI, ["all"], [SUNBURST]),
            (BOTH, [SUNBURST, NANO], [SUNBURST, NANO]),
            (BOTH, [FLARE, "all"], [FLARE, NANO, SUNBURST]),
            (BOTH, ["all", FLARE, NANO, "all"], [NANO, SUNBURST, FLARE]),
            (BOTH, [FLARE, FLARE], [FLARE]),
            (OPENAI, [FLARE, SUNBURST], [FLARE, SUNBURST]),
        ],
        indirect=["keys"],
    )
    def test_finds_each_model_once_in_the_order_named(
        self, keys: None, models: list[str] | None, expected: list[str]
    ) -> None:
        found = find_painters(models)
        assert [model for _, model in found] == expected
        assert all(painter.accepts(model) for painter, model in found)

    @pytest.mark.parametrize(
        ("keys", "models", "message"),
        [
            ({}, None, "no image model's key is set"),
            ({}, ["all"], "no image model's key is set"),
            (BOTH, [NANO, "gpt-image-1"], "no painter offers model gpt-image-1"),
            (
                OPENAI,
                [SUNBURST, NANO],
                "GEMINI_API_KEY is not set, and gemini-nano-banana-3 needs it",
            ),
            (
                GOOGLE,
                ["all", FLARE],
                "OPENAI_API_KEY is not set, and gpt-image-2.5-flare needs it",
            ),
        ],
        indirect=["keys"],
    )
    def test_refuses_a_model_it_cannot_paint_with(
        self, keys: None, models: list[str] | None, message: str
    ) -> None:
        with pytest.raises(ValueError, match=message):
            find_painters(models)


class TestFindPainter:
    @pytest.mark.parametrize(
        ("model", "kind", "expected"),
        [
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
                "gemini-nano-banana-3, gpt-image-2.5-sunburst, gpt-image-2.5-flare"
            ),
        ):
            find_painter(model)

    @pytest.mark.parametrize(
        ("keys", "kind", "expected"),
        [
            (
                {"GEMINI_API_KEY": "g", "OPENAI_API_KEY": "o"},
                Google,
                "gemini-nano-banana-3",
            ),
            ({"GEMINI_API_KEY": "g"}, Google, "gemini-nano-banana-3"),
            ({"OPENAI_API_KEY": "o"}, OpenAI, "gpt-image-2.5-sunburst"),
            (
                {"GEMINI_API_KEY": "", "OPENAI_API_KEY": "o"},
                OpenAI,
                "gpt-image-2.5-sunburst",
            ),
        ],
    )
    def test_without_a_model_finds_the_first_painter_whose_key_is_set(
        self,
        monkeypatch: pytest.MonkeyPatch,
        keys: dict[str, str],
        kind: type,
        expected: str,
    ) -> None:
        for painter in PAINTERS:
            monkeypatch.delenv(painter.key, raising=False)
        for name, value in keys.items():
            monkeypatch.setenv(name, value)
        painter, chosen = find_painter()
        assert (type(painter), chosen) == (kind, expected)

    @pytest.mark.parametrize("keys", [{}, {"GEMINI_API_KEY": "", "OPENAI_API_KEY": ""}])
    def test_without_a_model_needs_a_key(
        self, monkeypatch: pytest.MonkeyPatch, keys: dict[str, str]
    ) -> None:
        for painter in PAINTERS:
            monkeypatch.delenv(painter.key, raising=False)
        for name, value in keys.items():
            monkeypatch.setenv(name, value)
        with pytest.raises(
            ValueError,
            match=("no image model's key is set; set GEMINI_API_KEY or OPENAI_API_KEY"),
        ):
            find_painter()

    def test_a_named_model_needs_no_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for painter in PAINTERS:
            monkeypatch.delenv(painter.key, raising=False)
        painter, chosen = find_painter("gpt-image-2.5-flare")
        assert (type(painter), chosen) == (OpenAI, "gpt-image-2.5-flare")


class TestPainters:
    def test_google_is_asked_before_openai(self) -> None:
        assert [type(painter) for painter in PAINTERS] == [Google, OpenAI]

    def test_each_model_is_offered_by_one_painter(self) -> None:
        names = [name for painter in PAINTERS for name in painter.models()]
        assert len(names) == len(set(names))
