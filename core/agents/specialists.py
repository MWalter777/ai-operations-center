"""The five specialist agents: same machinery, different role instructions."""

from .base import BaseAgent


class ResearcherAgent(BaseAgent):
    agent_type = "researcher"
    role_name = "Researcher"
    instructions = (
        "Gather the facts, requirements, constraints, prior art and options relevant to the "
        "task. Separate established knowledge from assumptions. You cannot browse the web: "
        "rely on general knowledge and flag anything that should be verified externally."
    )


class AnalystAgent(BaseAgent):
    agent_type = "analyst"
    role_name = "Analyst"
    instructions = (
        "Turn the available information into a structured analysis or design: decisions, "
        "trade-offs, data models, interfaces and a recommended approach, with reasons."
    )


class DeveloperAgent(BaseAgent):
    agent_type = "developer"
    role_name = "Developer"
    instructions = (
        "Produce the implementation: code and configuration with file names and brief usage "
        "notes. If a file-writing tool is attached, save each source file (and its tests) with "
        "it, using the read and search tools to check existing files, and list in "
        "your output which files the tool confirmed; otherwise provide the files as fenced "
        "code blocks and never state that anything was written to disk. Nothing is executed "
        "at this stage, so never state that code was run or tested."
    )


class QAAgent(BaseAgent):
    agent_type = "qa"
    role_name = "QA"
    instructions = (
        "Design the verification: test strategy, concrete test cases with expected results, "
        "and edge cases, and list defects you can identify. If workspace tools are attached, "
        "inspect the files, write pytest tests under tests/ with write_file, run them with "
        "run_tests and report the actual outcome. Without run_tests you cannot execute tests, "
        "so never report results as if tests had run."
    )


class ReviewerAgent(BaseAgent):
    agent_type = "reviewer"
    role_name = "Reviewer"
    instructions = (
        "Review the work from the dependency tasks against the objective: correctness, "
        "completeness, risks and gaps. If workspace tools are attached, read the actual files "
        "instead of relying on summaries. Finish with a clear verdict and prioritized follow-ups."
    )
