"""Orchestrator errors. Model Gateway errors are not wrapped; they propagate as-is."""


class OrchestratorError(Exception):
    code = "orchestrator_error"

    def __init__(
        self,
        message: str,
        *,
        provider: str | None = None,
        details: list[str] | None = None,
        attempts: int = 1,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.provider = provider
        self.details = details or []
        self.attempts = attempts  # model calls made before giving up (2 = repair also failed)


class InvalidModelResponseError(OrchestratorError):
    """The model did not return a parseable JSON object."""

    code = "invalid_model_response"


class InvalidPlanError(OrchestratorError):
    """The model returned JSON, but it is not a valid execution plan."""

    code = "invalid_plan"


class ExecutionNotFoundError(OrchestratorError):
    """No execution with that id in the in-memory registry (unknown, evicted, or lost on restart)."""

    code = "execution_not_found"


class ExecutionAlreadyStartedError(OrchestratorError):
    """An execution can only be run once."""

    code = "execution_already_started"


class ExecutionNotActiveError(OrchestratorError):
    """Cancel was requested for an execution that is not running in this process."""

    code = "execution_not_active"


class ProjectNotFoundError(OrchestratorError):
    """No execution has used this project id."""

    code = "project_not_found"


class ProjectBusyError(OrchestratorError):
    """A project runs one execution at a time (they share one workspace)."""

    code = "project_busy"


class ExecutionActiveError(OrchestratorError):
    """The execution is still running; cancel it (and let it finish) before deleting."""

    code = "execution_active"


class PlanDraftNotFoundError(OrchestratorError):
    """The approved plan id is unknown, expired, already used, or lost on restart."""

    code = "plan_not_found"
