"""Central LLM context-budget allocator.

Single source of truth dividing the model's prompt budget into explicit
reserves so retrieval can never overflow the real context window:

    system instructions + user question + repository metadata
    + summaries + source evidence + output requirements <= prompt budget

Every caller (QA, synthesis) must take its evidence budget from here
instead of hardcoding character counts.
"""

from dataclasses import dataclass

from app.config.settings import settings

# Reserves, in characters, for non-evidence prompt sections.
RESERVE_SYSTEM = 1_200
RESERVE_QUESTION = 1_000
RESERVE_METADATA = 1_200
RESERVE_SUMMARIES = 1_500
RESERVE_OUTPUT_RULES = 800

MIN_EVIDENCE_BUDGET = 2_000


@dataclass(frozen=True)
class ContextBudget:
    total_prompt_chars: int
    system: int
    question: int
    metadata: int
    summaries: int
    evidence: int
    output_rules: int


def allocate_context_budget(
    model_max_prompt_chars: int | None = None,
) -> ContextBudget:
    total = (
        model_max_prompt_chars
        or settings.groq_max_prompt_chars
    )
    reserved = (
        RESERVE_SYSTEM
        + RESERVE_QUESTION
        + RESERVE_METADATA
        + RESERVE_SUMMARIES
        + RESERVE_OUTPUT_RULES
    )
    evidence = max(MIN_EVIDENCE_BUDGET, total - reserved)

    return ContextBudget(
        total_prompt_chars=total,
        system=RESERVE_SYSTEM,
        question=RESERVE_QUESTION,
        metadata=RESERVE_METADATA,
        summaries=RESERVE_SUMMARIES,
        evidence=evidence,
        output_rules=RESERVE_OUTPUT_RULES,
    )
