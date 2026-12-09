"""Validated campaign settings and matrix construction."""

from pydantic import BaseModel, ConfigDict, Field, model_validator

from evolution.application.campaign.conditions import (
    MatrixCondition,
    NoiseConditionConfig,
    ProblemTarget,
    SynthesisModeConfig,
)
from evolution.application.synthesis.settings import SynthesisSettings
from evolution.domain.enums import PromptStrategy


class CampaignSettings(BaseModel):
    """Validated matrix and scheduling settings for one campaign invocation."""

    # 1. Search Space Matrix
    problem_targets: list[ProblemTarget] = Field(default_factory=list)
    noise_conditions: list[NoiseConditionConfig] = Field(default_factory=list)
    synthesis_modes: list[SynthesisModeConfig] = Field(default_factory=list)
    matrix_conditions: list[MatrixCondition] = Field(default_factory=list)

    # 2. Execution & Evolutionary Hyperparameters
    budget: int = Field(default=100_000, gt=0)
    timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    iterations: int = Field(default=10, gt=0)
    stagnation_threshold: int = 3
    convergence_threshold: float = 1e-6
    runs_per_config: int = Field(default=1, gt=0)
    auto_resume: bool = True
    skip_completed: bool = True
    retry_failed_synthesis: bool = True
    only_incomplete: bool = False

    model_config = ConfigDict(frozen=True)

    @model_validator(mode="after")
    def resolve_matrix(self) -> "CampaignSettings":
        """Resolve the public matrix once, preserving declared iteration order."""
        if self.matrix_conditions or not self.problem_targets:
            return self
        conditions = [
            MatrixCondition(
                problem_id=target.id,
                dim=dim,
                mode=mode.mode,
                noise_std=noise.std,
                noise_model=noise.noise_model,
                strategy=strategy,
            )
            for target in self.problem_targets
            for dim in target.dimensions
            for noise in self.noise_conditions
            for mode in self.synthesis_modes
            for strategy in mode.strategies
        ]
        object.__setattr__(self, "matrix_conditions", conditions)
        return self

    # Derived dot-access properties:
    @property
    def problem_ids(self) -> list[int]:
        if self.problem_targets:
            return [target.id for target in self.problem_targets]
        return sorted({condition.problem_id for condition in self.matrix_conditions})

    @property
    def dimensions(self) -> list[int]:
        if self.problem_targets:
            return sorted({dim for target in self.problem_targets for dim in target.dimensions})
        return sorted({condition.dim for condition in self.matrix_conditions})

    @property
    def noise_stds(self) -> list[float]:
        if self.noise_conditions:
            return [condition.std for condition in self.noise_conditions]
        return list(dict.fromkeys(condition.noise_std for condition in self.matrix_conditions))

    @property
    def synthesis_mode_names(self) -> list[str]:
        if self.synthesis_modes:
            return [mode.mode.value for mode in self.synthesis_modes]
        return list(dict.fromkeys(condition.mode.value for condition in self.matrix_conditions))

    @property
    def prompt_strategies(self) -> list[PromptStrategy]:
        all_s = (
            {strategy for mode in self.synthesis_modes for strategy in mode.strategies}
            if self.synthesis_modes
            else {condition.strategy for condition in self.matrix_conditions}
        )
        return sorted(all_s, key=lambda strategy: strategy.value)

    def synthesis_settings(self, *, iterations: int) -> SynthesisSettings:
        """Pass typed synthesis settings directly to the synthesis workflow."""
        return SynthesisSettings(
            budget=self.budget,
            timeout_seconds=self.timeout_seconds,
            iterations=iterations,
            stagnation_threshold=self.stagnation_threshold,
            convergence_threshold=self.convergence_threshold,
        )
