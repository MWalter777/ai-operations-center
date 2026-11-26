"""Specialist agents. They act only through allowlisted tools; no shell, no secrets."""

from .base import (
    MAX_TOOL_CALLS,
    AgentContext,
    AgentError,
    AgentResponseError,
    AgentResult,
    AgentTask,
    AgentTrace,
    BaseAgent,
    DependencyResult,
    ModelSettings,
    ToolCallLimitError,
)
from .specialists import AnalystAgent, DeveloperAgent, QAAgent, ResearcherAgent, ReviewerAgent

__all__ = [
    "MAX_TOOL_CALLS",
    "AgentContext",
    "AgentError",
    "AgentResponseError",
    "AgentResult",
    "AgentTask",
    "AgentTrace",
    "AnalystAgent",
    "BaseAgent",
    "DependencyResult",
    "DeveloperAgent",
    "ModelSettings",
    "QAAgent",
    "ResearcherAgent",
    "ReviewerAgent",
    "ToolCallLimitError",
    "default_agents",
]


def default_agents() -> dict[str, BaseAgent]:
    """agent_type -> agent. The execution engine selects agents from this mapping."""
    agents: list[BaseAgent] = [
        ResearcherAgent(),
        AnalystAgent(),
        DeveloperAgent(),
        QAAgent(),
        ReviewerAgent(),
    ]
    return {agent.agent_type: agent for agent in agents}
