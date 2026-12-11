# SPDX-License-Identifier: Apache-2.0
"""A comparison, `comparisons/<name>.yaml` (decision 0046): agents and models, each agent run
with each model on the same scenarios, so their results can be set side by side. Or teams
(decision 0049): each a set of members, each member an agent with a model, run on the same
team scenarios.

The developer brings the keys and pays for the calls. Prices are theirs to enter, because a
list shipped with the mirror would go stale.
"""

from __future__ import annotations

from typing import Self

from pydantic import Field, model_validator

from mirrordimensions.config.common import EnvName, Id, StrictModel, duplicates_ignoring_case


class Price(StrictModel):
    """US dollars per million tokens, as the developer's provider charges them."""

    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cached_input: float | None = Field(
        default=None, ge=0, description="Tokens read from the provider's cache; left out, input"
    )
    cache_write: float | None = Field(
        default=None,
        ge=0,
        description="Tokens written to the provider's cache; left out, 1.25 times input "
        "(Anthropic's rate for its five-minute cache)",
    )


class ModelChoice(StrictModel):
    id: Id = Field(description="A short name for the model in this comparison, such as opus")
    route: Id = Field(description="A model route of this world (mirror model routes)")
    model: str = Field(min_length=1, max_length=200, description="The model's name at that route")
    env: dict[EnvName, str] = Field(
        default_factory=dict[str, str],
        description="More variables for the agent with this model, such as a reasoning setting",
    )
    price: Price | None = None


class Budget(StrictModel):
    runs: int | None = Field(default=None, ge=1, description="Stop after this many runs")
    usd: float | None = Field(
        default=None, gt=0, description="Stop once the recorded calls cost this much"
    )


class MemberChoice(StrictModel):
    """One member of a team in a comparison: the agent it runs and the model it calls."""

    agent: Id | None = Field(
        default=None,
        description="An agent of this world; left out, the one the scenario names for the member",
    )
    model: Id = Field(description="A model of this comparison, by its id")


class TeamChoice(StrictModel):
    """A team compared as one thing (decision 0049): listed, never made from every
    combination of agents and models."""

    id: Id = Field(description="A short name for the team in this comparison, such as mixed")
    members: dict[Id, MemberChoice] = Field(
        min_length=2,
        max_length=5,
        description="By the names the team scenarios give their members, such as ada and ben",
    )


class Comparison(StrictModel):
    title: str = Field(default="", max_length=200)
    agents: list[Id] = Field(
        default_factory=list[str],
        description="Agents of this world (mirror agent list), each run with each model",
    )
    teams: list[TeamChoice] = Field(
        default_factory=list[TeamChoice],
        description="Teams, in place of agents, run on team scenarios",
    )
    models: list[ModelChoice] = Field(min_length=1)
    scenarios: list[Id] = Field(
        min_length=1, description="Scenario ids, or a suite's name; for teams, team scenarios"
    )
    runs: int = Field(
        default=3, ge=1, le=100, description="Runs of each pair, or each team, on each scenario"
    )
    seed: int = Field(default=1, description="Sets the order the runs are shuffled into")
    model_variable: EnvName = Field(
        default="ASSIST_MODEL",
        description="The variable the agent reads its model's name from; agent programs use "
        "ASSIST_MODEL",
    )
    budget: Budget = Field(default_factory=Budget)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if bool(self.agents) == bool(self.teams):
            raise ValueError(
                "a comparison lists agents or teams, one of them: "
                + ("both are listed" if self.agents else "neither is listed")
            )
        model_ids = {m.id for m in self.models}
        for team in self.teams:
            unknown = sorted({c.model for c in team.members.values()} - model_ids)
            if unknown:
                raise ValueError(
                    f"the team {team.id} names models that are not listed under models: "
                    + ", ".join(unknown)
                )
        for what, names in (
            ("agents", self.agents),
            ("teams", [t.id for t in self.teams]),
            ("models", [m.id for m in self.models]),
            ("scenarios", self.scenarios),
        ):
            dupes = duplicates_ignoring_case(names)
            if dupes:
                raise ValueError(f"{what} are listed twice: {', '.join(dupes)}")
        if self.budget.usd is not None:
            unpriced = [m.id for m in self.models if m.price is None]
            if unpriced:
                raise ValueError(
                    "a budget in dollars needs a price for every model; none for "
                    + ", ".join(unpriced)
                )
        return self
