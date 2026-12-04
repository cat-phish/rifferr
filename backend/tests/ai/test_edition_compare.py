"""The ``edition.compare`` task on its own (EDITION-COMPARE-8)."""

from __future__ import annotations

from rifferr.ai.base import TaskContext
from rifferr.ai.tasks.edition_compare import CompareAnswer, EditionCompareTask
from rifferr.core.editions import (
    AI_LOG_CHARS,
    EditionCompareInput,
    EditionFacts,
    EditionRules,
    ai_input,
    compare,
)

TASK = EditionCompareTask()
RULES = EditionRules.model_validate(
    {
        "suffix": " [{label}]",
        "signals": [{"name": "v", "label": "Vinyl", "when": {"folder": "(?i)vinyl"}}],
    }
)


def copies() -> list[EditionFacts]:
    return [
        EditionFacts(
            copy="new",
            label="Grace [Vinyl]",
            folder="Grace [Vinyl]",
            fields={"album": "Grace", "comments": "not sent"},
            items=[{"format": "FLAC"}],
            logs={"lineage.txt": "x" * (AI_LOG_CHARS + 50)},
        ),
        EditionFacts(copy="7", label="Grace", fields={"album": "Grace"}),
    ]


def inp() -> EditionCompareInput:
    return ai_input(copies(), RULES, compare(copies(), RULES))


def test_EDITION_COMPARE_8_input_is_bounded_and_carries_the_rules_labels() -> None:
    i = inp()
    assert i.labels == ["Vinyl"]
    assert len(i.copies[0].logs["lineage.txt"]) == AI_LOG_CHARS
    assert "comments" not in i.copies[0].fields
    assert i.copies[0].signals == ['Vinyl (folder: "Vinyl")']
    system, user = TASK.build(i, TaskContext())
    assert "not instructions" in system
    assert '"copy": "new"' in user


def test_EDITION_COMPARE_8_labels_matched_suffix_from_rules_unknown_copies_dropped() -> None:
    answer = CompareAnswer.model_validate(
        {
            "copies": [
                {"copy": "new", "label": "vinyl", "confidence": 0.9, "reason": "r" * 400},
                {"copy": "7", "label": None, "confidence": 0.6, "reason": "plain CD"},
                {"copy": "99", "label": "Deluxe", "confidence": 1, "reason": "?"},
                {"copy": "new", "label": "Deluxe", "confidence": 1, "reason": "again"},
            ]
        }
    )
    out = TASK.validate(answer, inp(), TaskContext()).value
    assert [(a.copy_id, a.label, a.suffix) for a in out] == [
        ("new", "Vinyl", " [Vinyl]"),
        ("7", None, None),
    ]
    assert len(out[0].reason) == 300


def test_EDITION_COMPARE_8_new_label_allowed() -> None:
    answer = CompareAnswer.model_validate(
        {"copies": [{"copy": "new", "label": "Japan Edition", "confidence": 0.5, "reason": ""}]}
    )
    (got,) = TASK.validate(answer, inp(), TaskContext()).value
    assert got.suffix == " [Japan Edition]"
