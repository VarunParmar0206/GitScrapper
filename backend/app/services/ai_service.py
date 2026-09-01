import asyncio
import json
import math
import time
from collections import deque
from typing import Any

from groq import AsyncGroq

from app.config.settings import settings
from app.core.logging import get_logger


logger = get_logger("services.ai")

client = AsyncGroq(
    api_key=settings.groq_api_key,
    timeout=settings.groq_timeout_seconds,
    max_retries=0,  # retries live in _ask_groq (bounded + classified)
)

MAX_SOURCE_CHARS = 12000
CHUNK_SIZE_CHARS = 4500

SYSTEM_PROMPT = """
You are GitScrapper AI, a senior software engineer and codebase analyst.
Analyze only the evidence supplied in the prompt. Never invent dependencies,
APIs, repository relationships, bugs, vulnerabilities, or behavior. Be concise,
practical, and evidence-based. Return only valid JSON.
"""

ANALYSIS_SCHEMA = """
Return JSON with exactly these top-level keys:

"overview": {
  "summary": "",
  "purpose": "",
  "responsibility": "",
  "file_type": "",
  "runtime_relevance": ""
},
"code_explanation": {
  "how_it_works": "",
  "important_logic": [],
  "data_flow": [],
  "control_flow": ""
},
"components": {
  "functions": [],
  "classes": [],
  "types": [],
  "constants": [],
  "exports": []
},
"connections": {
  "imports": [],
  "external_services": [],
  "apis": [],
  "frameworks": [],
  "related_concepts": [],
  "repository_connections": []
},
"bugs_and_issues": {
  "critical": [],
  "high": [],
  "medium": [],
  "low": []
},
"code_quality": {
  "readability": "",
  "maintainability": "",
  "naming": "",
  "structure": "",
  "duplication": "",
  "error_handling": ""
},
"security": {
  "summary": "",
  "vulnerabilities": [],
  "sensitive_data": [],
  "injection_risks": [],
  "authentication": [],
  "authorization": [],
  "recommendations": []
},
"performance": {
  "summary": "",
  "time_complexity": "",
  "space_complexity": "",
  "bottlenecks": [],
  "optimization_opportunities": []
},
"testing": {
  "summary": "",
  "existing_test_considerations": [],
  "missing_test_cases": [],
  "edge_cases": [],
  "suggested_tests": []
},
"improvements": {
  "immediate": [],
  "recommended_refactoring": [],
  "best_practices": [],
  "long_term": []
},
"suggested_refactor": {
  "summary": "",
  "changes": [],
  "before": "",
  "after": "",
  "reasoning": ""
},
"developer_insights": {
  "important_things_to_know": [],
  "hidden_assumptions": [],
  "common_mistakes": [],
  "what_to_read_next": [],
  "beginner_explanation": ""
}
"""


def _safe_json_loads(content: str) -> dict[str, Any]:
    text = content.strip()

    if text.startswith("```"):
        lines = text.splitlines()

        if lines and lines[0].startswith("```"):
            lines = lines[1:]

        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]

        text = "\n".join(lines).strip()

    candidates = [
        text,
        text.replace("\\'", "'"),
    ]

    for candidate in candidates:
        try:
            result = json.loads(candidate)

            if isinstance(result, dict):
                return result
        except json.JSONDecodeError:
            pass

    start = text.find("{")
    end = text.rfind("}")

    if start >= 0 and end > start:
        candidate = text[start : end + 1].replace("\\'", "'")

        try:
            result = json.loads(candidate)

            if isinstance(result, dict):
                return result
        except json.JSONDecodeError:
            pass

    raise ValueError("AI returned malformed or incomplete JSON.")


def estimate_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / 2.25))


class GroqTokenScheduler:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._reservations: deque[tuple[float, int]] = deque()
        self.effective_tpm = max(
            1000,
            int(settings.groq_tpm_limit * settings.groq_tpm_safety_ratio),
        )

    def _prune(self, now: float) -> None:
        cutoff = now - 60.0

        while self._reservations and self._reservations[0][0] <= cutoff:
            self._reservations.popleft()

    def _used(self) -> int:
        return sum(tokens for _, tokens in self._reservations)

    async def reserve(self, tokens: int) -> None:
        if tokens > self.effective_tpm:
            raise ValueError(
                f"One AI request needs about {tokens} tokens, but the configured "
                f"safe Groq TPM budget is {self.effective_tpm}. "
                "The request must be split before sending."
            )

        while True:
            async with self._lock:
                now = time.monotonic()
                self._prune(now)

                used = self._used()

                if used + tokens <= self.effective_tpm:
                    self._reservations.append((now, tokens))
                    return

                # self._reservations[0] is a tuple: (reserved_at, token_count)
                oldest_reservation_time = self._reservations[0][0]

                wait_for = max(
                    0.25,
                    60.0 - (now - oldest_reservation_time),
                )

            await asyncio.sleep(min(wait_for, 5.0))


groq_scheduler = GroqTokenScheduler()


def _looks_like_incomplete_json(error: Exception) -> bool:
    message = str(error).lower()

    indicators = (
        "malformed",
        "incomplete",
        "expecting ',' delimiter",
        "expecting ':' delimiter",
        "unterminated string",
        "unterminated",
        "expecting value",
    )

    return any(indicator in message for indicator in indicators)


async def _ask_groq(
    prompt: str,
    max_completion_tokens: int = 1000,
    retry_on_truncation: bool = True,
) -> dict[str, Any]:
    if len(prompt) > settings.groq_max_prompt_chars:
        raise ValueError(
            f"AI prompt is {len(prompt)} characters, above the configured maximum of "
            f"{settings.groq_max_prompt_chars}. Split the analysis unit before calling Groq."
        )

    output_token_limit = max_completion_tokens
    maximum_retry_output_tokens = 2200
    last_error: Exception | None = None

    for attempt in range(4):
        reserved_tokens = (
            estimate_tokens(SYSTEM_PROMPT + prompt)
            + output_token_limit
        )

        await groq_scheduler.reserve(reserved_tokens)

        try:
            response = await client.chat.completions.create(
                model=settings.groq_model,
                messages=[
                    {
                        "role": "system",
                        "content": SYSTEM_PROMPT,
                    },
                    {
                        "role": "user",
                        "content": prompt,
                    },
                ],
                temperature=0.1,
                max_completion_tokens=output_token_limit,
            )

            if not response.choices:
                raise ValueError("AI returned no completion choices.")

            choice = response.choices[0]
            content = (choice.message.content or "").strip()
            finish_reason = getattr(choice, "finish_reason", None)

            if not content:
                raise ValueError("AI returned an empty response.")

            if finish_reason == "length":
                if (
                    retry_on_truncation
                    and output_token_limit < maximum_retry_output_tokens
                ):
                    output_token_limit = min(
                        output_token_limit * 2,
                        maximum_retry_output_tokens,
                    )
                    continue

                raise ValueError(
                    "AI response was truncated because it reached the output-token "
                    "limit. Reduce the prompt size or use a more compact response schema."
                )

            return _safe_json_loads(content)

        except ValueError as error:
            last_error = error

            if (
                retry_on_truncation
                and _looks_like_incomplete_json(error)
                and output_token_limit < maximum_retry_output_tokens
            ):
                output_token_limit = min(
                    output_token_limit * 2,
                    maximum_retry_output_tokens,
                )
                continue

            raise

        except Exception as error:
            last_error = error

            status_code = getattr(error, "status_code", None)
            message = str(error).lower()

            transient = status_code in {429, 500, 502, 503, 504}
            provider_tpm_error = status_code == 413 and "tpm" in message

            if attempt >= 3 or not (transient or provider_tpm_error):
                raise

            await asyncio.sleep(2**attempt)

    raise last_error or RuntimeError("Groq request failed.")


def _split_source(code: str) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_size = 0

    for line in code.splitlines(keepends=True):
        if len(line) > CHUNK_SIZE_CHARS:
            if current:
                chunks.append("".join(current))
                current = []
                current_size = 0

            for start in range(0, len(line), CHUNK_SIZE_CHARS):
                chunks.append(line[start : start + CHUNK_SIZE_CHARS])

            continue

        if current and current_size + len(line) > CHUNK_SIZE_CHARS:
            chunks.append("".join(current))
            current = []
            current_size = 0

        current.append(line)
        current_size += len(line)

    if current:
        chunks.append("".join(current))

    return chunks


async def _analyze_small_file(
    code: str,
    file_path: str,
) -> dict[str, Any]:
    prompt = f"""Analyze this source file for GitScrapper.

FILE PATH:
{file_path}

SOURCE CODE:
```text
{code}
```

{ANALYSIS_SCHEMA}

Rules:
- Analyze actual evidence only.
- Identify real bugs separately from possible concerns.
- Explain important workflow and data flow.
- State uncertainty when evidence is insufficient.
- Return valid JSON only.
"""

    return await _ask_groq(
        prompt,
        max_completion_tokens=1400,
    )


async def _analyze_large_file(
    code: str,
    file_path: str,
) -> dict[str, Any]:
    chunks = _split_source(code)
    chunk_results: list[dict[str, Any]] = []

    for index, chunk in enumerate(chunks, start=1):
        prompt = f"""Analyze PART {index} OF {len(chunks)} of this source file.

FILE PATH:
{file_path}

SOURCE:
```text
{chunk}
```

Return valid JSON only, with exactly this structure:

{{
  "summary": "",
  "important_logic": [],
  "components": [],
  "imports": [],
  "apis": [],
  "issues": [],
  "security_concerns": []
}}

Rules:
- Use only evidence visible in this source part.
- Keep every array to at most 5 short items.
- Do not include markdown or prose outside JSON.
- Do not invent dependencies, APIs, bugs, security issues, or behavior.
"""

        result = await _ask_groq(
            prompt,
            max_completion_tokens=1200,
        )

        chunk_results.append(result)

    summaries = [
        json.dumps(item, ensure_ascii=False)
        for item in chunk_results
    ]

    while len(summaries) > 6:
        next_round: list[str] = []

        for start in range(0, len(summaries), 6):
            group = summaries[start : start + 6]

            prompt = (
                f"Reduce these source-part findings for {file_path} into one compact JSON "
                "summary. Preserve concrete functions, imports, APIs, bugs, and security "
                "facts. Do not invent anything. Return JSON only.\n\nFINDINGS:\n"
                + "\n".join(group)
            )

            reduced = await _ask_groq(
                prompt,
                max_completion_tokens=900,
            )

            next_round.append(
                json.dumps(reduced, ensure_ascii=False)
            )

        summaries = next_round

    synthesis_prompt = f"""Create the final analysis for file {file_path}.

The file was analyzed in multiple source chunks.

CHUNK FINDINGS:
{chr(10).join(summaries)}

{ANALYSIS_SCHEMA}

Rules:
- Combine duplicates.
- Preserve concrete evidence.
- Do not invent details.
- Return valid JSON only.
"""

    return await _ask_groq(
        synthesis_prompt,
        max_completion_tokens=1800,
    )


async def analyze_code(
    code: str,
    file_path: str,
) -> dict[str, Any]:
    if not code or not code.strip():
        raise ValueError("Source code cannot be empty.")

    if not file_path or not file_path.strip():
        raise ValueError("File path cannot be empty.")

    if len(code) <= MAX_SOURCE_CHARS:
        return await _analyze_small_file(
            code,
            file_path,
        )

    # Operational event only: path and size, never source content.
    logger.info(
        "large_file_chunked_analysis",
        extra={"file_path": file_path, "chars": len(code)},
    )

    return await _analyze_large_file(
        code,
        file_path,
    )