"""The ``review.ask`` task on its own (F-REVIEW-ASK REVIEW-ASK-2, -3)."""

from __future__ import annotations

import textwrap

import pytest
from pydantic import ValidationError

from rifferr.ai.base import TaskContext
from rifferr.ai.registry import load_tasks
from rifferr.ai.tasks.choice_suggest import ChoiceSuggestTask
from rifferr.ai.tasks.review_ask import AskAnswer, ReviewAskInput, ReviewAskTask
from rifferr.core.choices import ChoiceSuggestInput, SuggestOption, SuggestRule
from rifferr.core.workflow import load_workflow, safety_report

TASK = ReviewAskTask()
QUESTION = "Is Bad Manners second or third wave ska?"


def review_input() -> ChoiceSuggestInput:
    return ChoiceSuggestInput(
        album="Bad Manners - Ska 'n' B",
        message="Which genre bucket?",
        shown={"genres": ["Ska"]},
        rank_by="genres",
        rank_values=["Ska"],
        options=[SuggestOption(key="r0", label="Ska", description="2 Tone and revival", matched=1)],
        rules=[SuggestRule(label="Ska"), SuggestRule(label="Punk", description="Loud")],
        custom=["genres"],
        context={"albumartist": "Bad Manners", "tracks.artist": ["Bad Manners", "Buster"]},
        remembered={"Ska": 3},
        remembered_by="albumartist",
        guidance="rules/genre-guidance.md",
    )


def ask(question: str = QUESTION) -> ReviewAskInput:
    return ReviewAskInput(**review_input().model_dump(), question=question)


def test_REVIEW_ASK_2_task_is_registered() -> None:
    assert type(load_tasks()[0]["review.ask"]) is ReviewAskTask


def test_REVIEW_ASK_2_sends_the_question_and_the_suggestion_album_data() -> None:
    ctx = TaskContext(files={"guidance": "Third wave means the 1990s US scene."})
    system, user = TASK.build(ask(), ctx)
    _, suggest_user = ChoiceSuggestTask().build(review_input(), ctx)
    album = suggest_user.rsplit("\n\nAnswer with at most", 1)[0]
    assert user.startswith(album + "\n\n")  # the same album data as Ask AI
    for part in (
        "Question: Which genre bucket?",
        "- genres: Ska",
        "- tracks.artist: Bad Manners; Buster",
        "earlier choices for albums with the same albumartist: Ska 3",
        "- Ska (matches 1 of the album's genres): 2 Tone and revival",
        "- Punk: Loud",
    ):
        assert part in user
    assert f"The person's question:\n{QUESTION}" in user
    assert "Third wave means the 1990s US scene." in system
    assert "plain text" in system


def test_REVIEW_ASK_2_declares_question_and_same_sends_as_suggestions() -> None:
    sent = TASK.sends(ask())
    assert sent[0] == "your question"
    assert sent[1:] == ChoiceSuggestTask().sends(review_input())
    assert "field tracks.artist" in sent
    assert TASK.files(ask()) == {"guidance": "rules/genre-guidance.md"}


def test_REVIEW_ASK_2_safety_report_names_questions_for_review_ai_only() -> None:
    wf, _ = load_workflow(
        textwrap.dedent(
            """
            name: t
            steps:
              - id: bucket
                uses: shell
                with: {run: "true", ai: {context: [tracks.artist]}}
              - id: tag
                uses: ai.tag
                with: {fields: [genres]}
            """
        ),
        "wf.yaml",
    )
    assert wf is not None
    details = {f.step_id: f.detail for f in safety_report(wf).findings if f.kind == "ai_request"}
    assert "questions reviewers ask" in details["bucket"]
    assert "tracks.artist" in details["bucket"]
    assert "questions" not in details["tag"]


@pytest.mark.parametrize("question", ["", "   \n", "x" * 501])
def test_REVIEW_ASK_1_question_needs_text_and_at_most_500_characters(question: str) -> None:
    with pytest.raises(ValidationError):
        ask(question)
    assert ask("x" * 500).question == "x" * 500


def test_REVIEW_ASK_3_answer_is_validated_plain_text() -> None:
    out = TASK.validate(AskAnswer(answer="  2 Tone era: second wave.\n"), ask(), TaskContext())
    assert out.value == "2 Tone era: second wave."
    with pytest.raises(ValidationError):
        AskAnswer.model_validate({"answer": ""})
    assert AskAnswer.model_validate_json('{"answer": "<b>x</b>", "use": "Ska"}').answer == (
        "<b>x</b>"  # text as given; extra keys (no actions) are dropped
    )
