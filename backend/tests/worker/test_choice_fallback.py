"""Fallback options limited to rule labels, and learning a chosen fallback bucket
(S-TAGS-CHOOSE TAGS-CHOOSE-9, -10; F-CHOICE-GROUPS CHOICE-GROUPS-8; B-234)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from rifferr.appdb import AppLanes
from rifferr.choice_rules import append_rule, load_rules, unlearn_rules
from rifferr.core.choices import LearnedRule
from rifferr.core.selection import Selection
from tests.conftest import wf
from tests.worker import test_ai_suggest as ai_tests
from tests.worker.test_gates import RUN, serving
from tests.worker.test_tags_choose import AFTER, BUCKET, RULES, ChooseHarness, bucket, waiting

ONLY = RULES.replace(
    "fallback:\n",
    "  - label: Oi!\n    actions: [{ set: { genres: [Oi!] } }]\nfallback:\n  only_labels: true\n",
)


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[ChooseHarness]:
    harness = ChooseHarness(tmp_path)
    async with serving(harness):
        yield harness
    harness.db.close()


def albums(
    h: ChooseHarness, *subgenres: list[str], rules: str = ONLY, genres: list[str] | None = None,
    **fields: object,
) -> None:  # fmt: skip
    h.backend.field_types["subgenres"] = list
    for n, values in enumerate(subgenres):
        h.album_with(f"G{n}", [{"title": "a"}], subgenres=values, genres=genres or [], **fields)
    h.rules.mkdir(exist_ok=True)
    (h.rules / "genres.yaml").write_text(rules)


def learned(h: ChooseHarness) -> list[tuple[str, str | None]]:
    rules = load_rules(h.rules / "genres.yaml").rules
    return [(r.label, r.when) for r in rules[3:]]  # after Rock, Electronic, Oi!


# -- TAGS-CHOOSE-9: only_labels ------------------------------------------------------


async def test_TAGS_CHOOSE_9_only_labels_defaults_to_false(h: ChooseHarness) -> None:
    albums(h, ["Shoegaze"], rules=RULES)
    fallback = load_rules(h.rules / "genres.yaml").fallback
    assert fallback is not None
    assert not fallback.only_labels
    review = await waiting(h, bucket())
    assert [o.label for o in review.options] == ["Shoegaze"]


async def test_TAGS_CHOOSE_9_only_labels_offers_exact_rule_labels(h: ChooseHarness) -> None:
    # "Electronic" names a rule, "Oi!" a rule without when; "electronic" differs in case.
    albums(h, ["Shoegaze", "Electronic", "electronic", "Oi!"])
    review = await waiting(h, bucket())
    assert [(o.label, o.key[0]) for o in review.options] == [("Electronic", "f"), ("Oi!", "f")]


async def test_TAGS_CHOOSE_9_only_labels_with_no_options_reviews_custom(h: ChooseHarness) -> None:
    albums(h, ["Shoegaze"])
    review = await waiting(h, bucket())
    assert review.options == []
    (genres,) = review.custom
    assert genres.suggestions == ["Rock", "Electronic", "Oi!"]


async def test_TAGS_CHOOSE_14_only_labels_with_when_none_skip_continues(h: ChooseHarness) -> None:
    albums(h, ["Shoegaze"])
    h.submit(bucket(", when_none: skip"))
    await h.until(lambda: h.state() == "succeeded")
    assert h.reviews.pending(run_id=RUN) == []


async def test_TAGS_CHOOSE_7_only_labels_single_allowed_fallback_applies(h: ChooseHarness) -> None:
    albums(h, ["Shoegaze", "Electronic"])
    step = BUCKET.replace("custom: [genres]%s", "when_single: auto")
    h.submit(wf(step, AFTER))
    await h.until(lambda: h.state() == "succeeded")
    assert h.fields("G0")["genres"] == ["Electronic"]


async def test_TAGS_CHOOSE_9_only_labels_keeps_offer_unchanged(h: ChooseHarness) -> None:
    albums(h, ["Electronic"], genres=["Electronic"])
    review = await waiting(h, bucket(", offer_unchanged: true"))
    (offer,) = review.options
    assert (offer.label, offer.current) == ("Electronic", True)


async def test_TAGS_CHOOSE_9_only_labels_keeps_remembered_choices(h: ChooseHarness) -> None:
    albums(h, ["Shoegaze"], albumartist="Slowdive")
    (h.rules / "artist-genres.yaml").write_text("remembered:\n  Slowdive: {Dreamgaze: 2}\n")
    review = await waiting(h, bucket(", remember: {file: artist-genres.yaml, by: albumartist}"))
    (offer,) = review.options
    assert (offer.label, offer.remembered) == ("Dreamgaze", 2)


# -- TAGS-CHOOSE-10: learning a chosen fallback --------------------------------------


async def test_TAGS_CHOOSE_10_a_chosen_fallback_learns_exact_values(h: ChooseHarness) -> None:
    albums(h, ["Electro Swing", "Electronic", "Punk"])
    review = await waiting(h, bucket(", learn: true"))
    (offer,) = [o for o in review.options if o.label == "Electronic"]
    await h.supervisor.decide_choice(review.id, "choose", option=offer.key)
    await h.until(lambda: h.state() == "succeeded")
    when = "'subgenres::^Electro Swing$|^Electronic$'"
    assert learned(h) == [("Electronic", when)]
    assert load_rules(h.rules / "genres.yaml").rules[-1].actions[0].model_dump(
        exclude_defaults=True
    ) == {"set": {"genres": ["Electronic"]}}
    (album,) = h.backend.query(Selection())

    def matches(*values: str) -> bool:
        fields = {**album.fields, "subgenres": list(values)}
        return h.backend.matches(when, album.model_copy(update={"fields": fields}))

    assert matches("Electro Swing")
    assert not matches("Electro Swing Revival")
    stored = h.reviews.get(review.id)
    assert stored is not None
    assert stored.learned_rules == [
        LearnedRule(label="Electronic", when=when, value=["Electronic"])
    ]
    assert stored.learned == f"genres.yaml: added rule 'Electronic' for {when!r}"
    assert h.fields("G0")["genres"] == ["Electronic"]


async def test_TAGS_CHOOSE_10_without_learn_a_fallback_learns_nothing(h: ChooseHarness) -> None:
    albums(h, ["Electronic"])
    review = await waiting(h, bucket())
    await h.supervisor.decide_choice(review.id, "choose", option=review.options[0].key)
    await h.until(lambda: h.state() == "succeeded")
    assert learned(h) == []


async def test_TAGS_CHOOSE_10_a_chosen_rule_learns_nothing(h: ChooseHarness) -> None:
    albums(h, ["Punk", "Shoegaze"])
    review = await waiting(h, bucket(", learn: true"))
    assert [o.label for o in review.options] == ["Rock"]
    await h.supervisor.decide_choice(review.id, "choose", option=review.options[0].key)
    await h.until(lambda: h.state() == "succeeded")
    assert learned(h) == []


async def test_TAGS_CHOOSE_10_undoing_the_run_removes_learned_rules(h: ChooseHarness) -> None:
    albums(h, ["Electronic"], ["Shoegaze"])
    h.submit(bucket(", learn: true"))
    await h.until(lambda: len(h.reviews.pending(run_id=RUN)) == 2)
    first, second = sorted(h.reviews.pending(run_id=RUN), key=lambda r: r.album or "")
    await h.supervisor.decide_choice(first.id, "choose", option=first.options[0].key)
    await h.supervisor.decide_choice(
        second.id, "choose", option="custom", values={"genres": ["Dreamgaze"]}
    )
    await h.until(lambda: h.state() == "succeeded")
    assert [label for label, _ in learned(h)] == ["Electronic", "Dreamgaze"]
    await h.supervisor.undo(run_id=RUN)
    await h.until(lambda: learned(h) == [])
    assert (h.rules / "genres.yaml").read_text().startswith("# genre buckets")
    await h.until(lambda: h.fields("G0")["genres"] == [])
    for review_id in (first.id, second.id):
        stored = h.reviews.get(review_id)
        assert stored is not None
        assert stored.learned_rules == []


async def test_TAGS_CHOOSE_10_undo_from_here_removes_learned_rules(h: ChooseHarness) -> None:
    albums(h, ["Electronic"])
    review = await waiting(h, bucket(", learn: true"))
    await h.supervisor.decide_choice(review.id, "choose", option=review.options[0].key)
    await h.until(lambda: h.state() == "succeeded")
    assert len(learned(h)) == 1
    (lane,) = AppLanes(h.db).load(RUN)
    await h.supervisor.reopen(RUN, lane, "bucket", ["bucket"], by="ui")
    await h.until(lambda: h.state() == "waiting_review")
    assert learned(h) == []


# -- rules-file helpers: once only, and hand edits survive undo ------------------------


def test_TAGS_CHOOSE_10_the_same_rule_is_appended_once(tmp_path: Path) -> None:
    path = tmp_path / "genres.yaml"
    path.write_text(ONLY)
    when = "'subgenres::^Electronic$'"
    assert append_rule(path, "Electronic", when, "genres", ["Electronic"]) is not None
    assert append_rule(path, "Electronic", when, "genres", ["Electronic"]) is None
    assert sum(r.label == "Electronic" for r in load_rules(path).rules) == 2


def test_TAGS_CHOOSE_10_undo_leaves_a_hand_edited_rule(tmp_path: Path) -> None:
    path = tmp_path / "genres.yaml"
    path.write_text(ONLY)
    when = "'subgenres::^Electronic$'"
    kept = LearnedRule(label="Oi!", value=["Oi!"])  # in the file, but not as learned
    append_rule(path, "Electronic", when, "genres", ["Electronic"])
    path.write_text(path.read_text().replace("^Electronic$'", "^Electronic$|^Dance$'"))
    rule = LearnedRule(label="Electronic", when=when, value=["Electronic"])
    assert unlearn_rules(path, "genres", [rule, kept]) == [
        "genres.yaml: removed learned rule 'Oi!'"
    ]
    labels = [r.label for r in load_rules(path).rules]
    assert labels == ["Rock", "Electronic", "Electronic"]


async def test_TAGS_CHOOSE_8_rules_sharing_a_label_make_one_option(h: ChooseHarness) -> None:
    # A learned rule repeats its bucket's label: one option, counting both rules' values.
    learned_rule = "  - label: Electronic\n    when: 'subgenres::^Shoegaze$'\n"
    learned_rule += "    actions: [{ set: { genres: [Electronic] } }]\n"
    albums(
        h,
        ["House", "Shoegaze", "Punk"],
        rules=ONLY.replace("fallback:", learned_rule + "fallback:"),
    )
    review = await waiting(h, bucket())
    assert [(o.label, o.matched) for o in review.options] == [("Electronic", 2), ("Rock", 1)]


# -- CHOICE-GROUPS-8: a grouped fallback decision learns once ------------------------


async def test_CHOICE_GROUPS_8_grouped_fallback_learns_once_and_undo_removes_it(
    h: ChooseHarness,
) -> None:
    albums(h, ["Electronic"], ["Electro Swing"])  # the second has no option of its own
    h.submit(bucket(", learn: true"))
    await h.until(lambda: len(h.reviews.pending(run_id=RUN)) == 2)
    a, b = sorted(h.reviews.pending(run_id=RUN), key=lambda r: r.album or "")
    assert b.options == []
    offer = a.options[0]
    await h.supervisor.decide_choice(
        a.id, "choose", option=offer.key, learn_unmatched=["Electronic", "Electro Swing"]
    )
    await h.supervisor.decide_choice(
        b.id, "choose", option="Electronic", borrowed=(offer.label, offer.actions), learn=False
    )
    await h.until(lambda: h.state() == "succeeded")
    assert learned(h) == [("Electronic", "'subgenres::^Electronic$|^Electro Swing$'")]
    assert h.fields("G1")["genres"] == ["Electronic"]
    await h.supervisor.undo(run_id=RUN)
    await h.until(lambda: learned(h) == [])


# -- AI-SUGGEST-7: only fallback options, or none, still count as unsure ---------------

ai = ai_tests.make()


@pytest.mark.parametrize(
    ("subgenres", "offered"), [(["Shoegaze"], []), (["Electronic"], ["Electronic"])]
)
async def test_TAGS_CHOOSE_9_only_labels_keeps_ai_unsure(
    ai: ai_tests.AIHarness, subgenres: list[str], offered: list[str]
) -> None:
    rules = ai_tests.RULES.replace("fallback:\n", "fallback:\n  only_labels: true\n")
    (ai.rules / "genres.yaml").write_text(rules, encoding="utf-8")
    ai.genre_album(*subgenres)
    ai.fake.script(ai_tests.answer(("Punk", 0.6)))
    review = await ai_tests.waiting(ai, ai_tests.bucket())
    assert [o.label for o in review.options if not o.from_ai] == offered
    assert review.ai is not None
    assert len(ai.fake.requests) == 1
