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
