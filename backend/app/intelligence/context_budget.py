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

# Minimum evidence every QA prompt must be able to carry. This MUST stay
# comfortably above one chunk's packed size (chunk cap + citation header),
# otherwise a correct index still produces ZERO retrievable sources and
# chat reports "no indexed source code" for repositories that are indexed.
MIN_EVIDENCE_BUDGET = 3_500

# Hard floor reserved for the fixed sections even when the evidence share
# grows, so instructions can never be crowded out entirely.
HARD_FIXED_RESERVE = 3_000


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

    # Evidence gets whatever the fixed reserves leave, but never less than
    # the floor (a tiny budget cannot hold even one chunk — that exact
    # situation made chat report healthy indexes as "no indexed source").
    evidence = max(
        min(MIN_EVIDENCE_BUDGET, total // 2),
        total - reserved,
    )
    # ...and never so much that the fixed sections cannot fit at all.
    evidence = min(evidence, max(MIN_EVIDENCE_BUDGET, total - HARD_FIXED_RESERVE))

    return ContextBudget(
        total_prompt_chars=total,
        system=RESERVE_SYSTEM,
        question=RESERVE_QUESTION,
        metadata=RESERVE_METADATA,
        summaries=RESERVE_SUMMARIES,
        evidence=evidence,
        output_rules=RESERVE_OUTPUT_RULES,
    )
