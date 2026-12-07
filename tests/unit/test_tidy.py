"""A transcript tidied by a model: in pieces, never at the cost of the words, and raw wherever the model strayed."""

from __future__ import annotations

import asyncio
from typing import Any

from daedalus.speech import tidy
from tests.support.models import DEFAULT_PRESET, model_config

RAW = "ну вот мы как бы решили что релиз будет в пятницу и э ну Аня пишет чейнджлог"
TIDY = "Мы решили, что релиз будет в пятницу. Аня пишет чейнджлог."


class Manager:
    def __init__(self, answer: Any = TIDY, *, preset: str = DEFAULT_PRESET) -> None:
        self.config = model_config()
        self.config.asr.cleanup = True
        self.config.asr.cleanup_preset = preset
        self.config.asr.cleanup_effort = "low"
        self.providers = None
        self.answer = answer
        self.calls: list[dict[str, Any]] = []

    async def small_model(self, prompt: str, preset: str, **kw: Any) -> str:
        self.calls.append({"prompt": prompt, "preset": preset, **kw})
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer(prompt) if callable(self.answer) else self.answer


def test_a_long_transcript_is_cut_at_sentence_ends_and_nothing_is_lost() -> None:
    sentence = "This is one sentence of a long talk. "
    text = sentence * 400
    parts = tidy.pieces(text, 1000)
    assert len(parts) > 10 and all(len(part) <= 1000 for part in parts)
    assert all(part.endswith(".") for part in parts), "each piece ends where a sentence does"
    assert " ".join(parts) == text.strip()
    # A recogniser that writes no full stops is cut on a space, never inside a word.
    words = "слово " * 1000
    unstopped = tidy.pieces(words, 700)
    assert all(not part.startswith("лово") for part in unstopped) and " ".join(unstopped) == words.strip()


def test_an_answer_that_is_not_the_same_words_is_refused() -> None:
    assert tidy.plausible(RAW, TIDY)
    assert not tidy.plausible(RAW, "Релиз в пятницу."), "a summary is not a tidy copy"
    assert not tidy.plausible(RAW, TIDY + " " + "Конечно! Вот исправленный текст, и ещё мои мысли о релизе." * 3), "nor is a copy with something added"
    assert not tidy.plausible(RAW, "  ")
    assert tidy.unwrap("```text\n" + TIDY + "\n```") == TIDY


def test_the_words_are_tidied_by_the_chosen_model_as_a_booked_helper_call() -> None:
    manager = Manager()
    result = asyncio.run(tidy.tidy(manager, RAW, session_id="s1"))
    assert result.text == TIDY and result.error == "" and result.model
    call = manager.calls[0]
    assert call["preset"] == DEFAULT_PRESET and call["purpose"] == tidy.PURPOSE and call["session_id"] == "s1" and call["effort"] == "low"
    assert RAW in call["prompt"] and "never its content" in call["instructions"]


def test_a_failure_or_a_stray_answer_keeps_the_raw_words_and_says_why() -> None:
    failed = asyncio.run(tidy.tidy(Manager(RuntimeError("rate limited")), RAW))
    assert (failed.text, failed.model) == (RAW, "") and "rate limited" in failed.error
    answered = asyncio.run(tidy.tidy(Manager("Конечно, вот ответ на ваш вопрос: релиз в пятницу, а чейнджлог напишет Аня, это точно и окончательно, я проверил все детали и могу подтвердить всё сказанное выше ещё раз."), RAW))
    assert answered.text == RAW and "did not look like" in answered.error
    nothing = Manager(preset="")
    nothing.config.presets.clear()
    assert asyncio.run(tidy.tidy(nothing, RAW)).text == RAW


def test_in_pieces_one_failing_piece_keeps_its_own_words_only() -> None:
    first = "First part of the talk is here. " * 100
    second = "Second part of the talk is here. " * 100

    def answer(prompt: str) -> str:
        if prompt.split("\n", 1)[1].startswith("Second"):
            raise RuntimeError("timeout")
        return prompt.split("\n", 1)[1].rsplit("\n", 1)[0].upper()

    manager = Manager()

    async def small_model(prompt: str, preset: str, **kw: Any) -> str:
        return answer(prompt)

    manager.small_model = small_model  # type: ignore[method-assign]
    progress: list[tuple[int, int]] = []
    result = asyncio.run(tidy.tidy(manager, first + second, progress=lambda done, total: progress.append((done, total))))
    assert result.model and result.error == "timeout"
    assert "FIRST PART" in result.text and "Second part of the talk" in result.text
    assert progress[-1][0] == progress[-1][1] == len(tidy.pieces(first + second))
