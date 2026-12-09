from collections.abc import Callable, Sequence

from pydantic import validate_call

from evolution.application.campaign.conditions import (
    MatrixCondition,
    NoiseConditionConfig,
    ProblemTarget,
    SynthesisModeConfig,
)
from evolution.application.campaign.experiment_task import ExperimentTask
from evolution.application.campaign.planner import CampaignPlanner
from evolution.application.campaign.result import CampaignResults
from evolution.application.campaign.settings import CampaignSettings
from evolution.application.interfaces.experiment_worker_pool import ExperimentWorkerPool
from evolution.application.interfaces.logger import BaseLogger
from evolution.application.model_selection import ModelSelection
from evolution.application.synthesis.result import SynthesisResult
from evolution.domain.interfaces.synthesis_repository import SynthesisRepository
from shared.application.result import Result
from shared.domain.interfaces.problem_factory import ProblemFactory


class SynthesisCampaign:
    """Plan and dispatch synthesis experiments, then collect their results."""

    def __init__(
        self,
        sqlite_repo: SynthesisRepository,
        logger: BaseLogger,
        problem_factory: ProblemFactory,
        worker_pool: ExperimentWorkerPool[ExperimentTask, SynthesisResult],
        worker_fn: Callable[[ExperimentTask], SynthesisResult],
        worker_count: int,
    ) -> None:
        self.logger = logger
        self.worker_pool = worker_pool
        self.worker_fn = worker_fn
        self.sqlite_repo = sqlite_repo
        self.problem_factory = problem_factory
        self.worker_count = worker_count

    def _build_planner(self, config: CampaignSettings) -> CampaignPlanner:
        return CampaignPlanner(self.sqlite_repo, config, self.problem_factory)

    @validate_call(config={"strict": True})
    def run(
        self,
        *,
        model: ModelSelection,
        problem_targets: list[ProblemTarget] | None = None,
        noise_conditions: list[NoiseConditionConfig] | None = None,
        synthesis_modes: list[SynthesisModeConfig] | None = None,
        iterations: int,
        budget: int,
        timeout_seconds: float,
        runs_per_config: int,
        auto_resume: bool,
        skip_completed: bool,
        retry_failed_synthesis: bool,
        matrix_conditions: list[MatrixCondition] | None = None,
        verbose: bool = True,
        recover: bool = False,
        rerun_experiment_ids: Sequence[int] = (),
        resume_experiment_ids: Sequence[int] = (),
    ) -> Result[CampaignResults]:
        """Run an invocation-scoped request using the unchanged protocol configuration.

        No selections means full-matrix scheduling. ``recover`` discovers pending
        and failed synthesis; manual rerun IDs replace those exact records. Explicit resume
        IDs select running sessions only and cannot be combined with recovery.
        """
        try:
            with self.logger.operation("synthesis campaign"):
                self.logger.verbose = verbose
                config = CampaignSettings(
                    problem_targets=problem_targets or [],
                    noise_conditions=noise_conditions or [],
                    synthesis_modes=synthesis_modes or [],
                    matrix_conditions=matrix_conditions or [],
                    iterations=iterations,
                    budget=budget,
                    timeout_seconds=timeout_seconds,
                    runs_per_config=runs_per_config,
                    auto_resume=auto_resume,
                    skip_completed=skip_completed,
                    retry_failed_synthesis=retry_failed_synthesis,
                )
                workers = self.worker_count

                tasks = self._build_planner(config).build_tasks(
                    model=model,
                    recover=recover,
                    rerun_experiment_ids=rerun_experiment_ids,
                    resume_experiment_ids=resume_experiment_ids,
                )
                model_name = model.model_id

                if not tasks:
                    self.logger.success(
                        f"No eligible tasks for this request and active model '{model_name}'. Nothing to run."
                    )
                    return Result.success(CampaignResults())

                self.logger.header(
                    title="LLaMEA Evolutionary Algorithm Synthesis",
                    subtitle=f"Model: {model_name} | Pending Tasks: {len(tasks)} | Concurrency: {workers} workers",
                )

                raw_results = self.worker_pool.execute(
                    fn=self.worker_fn,
                    items=tasks,
                    key_fn=lambda item: item["key"],
                )
                campaign_results = CampaignResults(results=raw_results)

                self.logger.summary(
                    title="Synthesis Campaign Complete",
                    stats={
                        "Model Target": model_name,
                        "Total Tasks Executed": campaign_results.total_tasks,
                        "Valid Champions Found": campaign_results.successful_tasks,
                        "Failed / Incomplete": campaign_results.failed_tasks,
                    },
                )
                return Result.success(campaign_results)
        except Exception as error:
            return Result.failure("synthesis campaign", error)
