"""Fixtures shared by the AI suggestion and choice memory API tests."""

from rifferr.ai.tasks.choice_suggest import ChoiceSuggestTask
from rifferr.ai.testing import FakeAIProvider
from rifferr.appdb import AppChoiceReviews, AppDB
from rifferr.core.choices import (
    ChoiceOffer,
    ChoiceReview,
    ChoiceSuggestInput,
    CustomField,
    SuggestOption,
    SuggestRule,
)
from rifferr.profile_store import config_root, profile_dir
from tests.api.conftest import T0, Api, waiting_run

AI_SECTION = """
ai:
  providers:
    - name: fake
      type: fake
      model: m1
      settings: {price_per_mtok: {input: 1, output: 5}}
"""


def configure(api: Api) -> FakeAIProvider:
    path = profile_dir(config_root(), "main") / "profile.yaml"
    path.write_text(path.read_text(encoding="utf-8") + AI_SECTION, encoding="utf-8")
    fake = FakeAIProvider()
    service = api.state.ai
    assert service is not None
    service.providers = {"fake": fake}
    service.tasks = {"choice.suggest": ChoiceSuggestTask()}
    return fake


def ai_input(album: str = "GBH - City Baby Attacked by Rats") -> ChoiceSuggestInput:
    return ChoiceSuggestInput(
        album=album,
        options=[SuggestOption(key="f0", label="Oi", fallback=True, rule=True, matched=1)],
        rules=[
            SuggestRule(label="Punk", actions=[{"set": {"genres": ["Punk"]}}]),
            SuggestRule(label="Alt／Indie", actions=[{"set": {"genres": ["Alt／Indie"]}}]),  # noqa: RUF001
        ],
        custom=["genres"],
        context={"albumartist": "GBH"},
    )


def seed(db: AppDB, review_id: str = "c1", *, ai: bool = True) -> ChoiceReview:
    job = waiting_run(db, holds=[])
    review = ChoiceReview(
        id=review_id,
        profile="main",
        run_id=job.run,
        step_id="bucket",
        album_id=f"album-{review_id}",
        label="GBH - City Baby Attacked by Rats",
        options=[ChoiceOffer(key="f0", label="Oi", actions=[{"set": {"genres": ["Oi"]}}])],
        custom=[CustomField(field="genres", kind="list", value=[])],
        created_at=T0,
        ai_input=ai_input(f"GBH - Album {review_id}") if ai else None,
    )
    AppChoiceReviews(db).add(review)
    return review
