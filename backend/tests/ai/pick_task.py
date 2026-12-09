"""Small AI task shared by the runner and API tests."""

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, Field

from rifferr.ai.base import TaskContext, TaskOutcome
from rifferr.core.ai_validate import Vocabulary, match_vocabulary


class PickIn(BaseModel):
    album: str
    rules: str | None = None


class Pick(BaseModel):
    value: str = Field(max_length=100)
    confidence: float = Field(ge=0, le=1)


class PickOut(BaseModel):
    picks: list[Pick]


class PickTask:
    """A toy task: pick genres from a vocabulary."""

    id = "test.pick"
    prompt_version = 1
    input_model = PickIn
    output_model = PickOut

    def __init__(self) -> None:
        self.validated: list[Any] = []

    def sends(self, inp: PickIn) -> list[str]:
        return ["album", *(["rules"] if inp.rules else [])]

    def files(self, inp: PickIn) -> Mapping[str, str]:
        return {"rules": inp.rules} if inp.rules else {}

    def build(self, inp: PickIn, ctx: TaskContext) -> tuple[str, str]:
        system = "Pick genres." + (
            f"\n{ctx.lookalikes.prompt_line()}" if ctx.lookalikes.groups else ""
        )
        return system, f"Album: {inp.album}\n{ctx.files.get('rules', '')}"

    def validate(self, answer: Any, inp: PickIn, ctx: TaskContext) -> TaskOutcome[list[str]]:
        self.validated.append(answer)
        assert isinstance(answer, PickOut)
        vocab = Vocabulary(["Alt／Indie", "Punk"], ctx.lookalikes)  # noqa: RUF001
        got, rejected = match_vocabulary([p.value for p in answer.picks], vocab, "strict")
        return TaskOutcome[list[str]](value=[m.value for m in got], rejected=rejected)


ANSWER = {
    "picks": [{"value": "alt/indie", "confidence": 0.9}, {"value": "Polka", "confidence": 0.2}]
}
