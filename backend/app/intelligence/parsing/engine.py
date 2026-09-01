"""Parser dispatcher.

Every language ends up with the same normalized result shape so downstream
stages (resolution, graph, chunking, ranking) never care which parser ran:

{
  "language": str,
  "parser": "python_ast" | "tree_sitter" | "regex",
  "parse_ok": bool,
  "symbols":    [{name, type, line_start, line_end, parent, decorators,
                  docstring, signature, is_exported}],
  "imports":    [{source, names, alias, is_relative, line}],
  "exports":    [{name, type, line}],
  "endpoints":  [{method, path, handler, framework, line}],
  "env_variables": [str],
  "db_models":  [str],
  "calls":      [{caller, callee, line}],
  "line_count": int,
}

Failure isolation: a parser crash degrades to the regex parser, and if even
that fails we return an empty-but-valid result. One bad file can never
crash repository analysis.
"""

from app.intelligence.parsing import fallback, python_parser
from app.intelligence.parsing.languages import (
    PARSER_FAMILY,
    STRUCTURAL_LANGUAGES as _STRUCTURAL_LANGUAGES,
    detect_language,
    get_extension,
)

STRUCTURAL_LANGUAGE_SET = set(_STRUCTURAL_LANGUAGES)

try:
    from app.intelligence.parsing import tree_sitter_parser

    TREE_SITTER_READY = tree_sitter_parser.AVAILABLE
except Exception:
    tree_sitter_parser = None
    TREE_SITTER_READY = False


def _empty_result(language: str) -> dict:
    return {
        "language": language,
        "parser": "none",
        "parse_ok": False,
        "parse_degraded": False,
        "degrade_reason": None,
        "structural_error": None,
        "symbols": [],
        "imports": [],
        "exports": [],
        "endpoints": [],
        "env_variables": [],
        "db_models": [],
        "calls": [],
        "line_count": 0,
    }


def parse_file(content: str, language: str | None, file_path: str) -> dict:
    """Parse one file and report HOW MUCH structure was really extracted.

    Truthfulness contract (fields consumed by the indexer):
      parse_ok       True ONLY for clean structural (AST/tree-sitter)
                     success with no degradation.
      parse_degraded True when usable evidence was produced through a
                     fallback path (structural crash, zero-symbol AST, or
                     an unsupported language served by the regex parser).
      degrade_reason machine-readable cause:
                       structural_failed_regex_fallback
                       zero_symbols_structural
                       zero_symbols_regex_fallback
                       unsupported_language_fallback
                       unparseable
      structural_error  short reason the structural parser failed, if any.
    """
    if not content or not content.strip():
        return _empty_result(detect_language(file_path))

    resolved_language = language if language and language != "Other" else (
        detect_language(file_path)
    )
    family = PARSER_FAMILY.get(resolved_language, "regex")
    if family == "typescript" and get_extension(file_path) == ".tsx":
        family = "tsx"

    result = _empty_result(resolved_language)
    result["line_count"] = content.count("\n") + 1

    parsed: dict | None = None
    structural_error: str | None = None

    try:
        if family == "python":
            parsed = python_parser.parse(content, file_path)
        elif TREE_SITTER_READY and family in {"javascript", "typescript", "tsx", "go", "java"}:
            parsed = tree_sitter_parser.parse(family, content, file_path)
    except Exception as error:  # noqa: BLE001 — degradation is recorded, not hidden
        parsed = None
        structural_error = f"{type(error).__name__}: {error}"[:200]

    def _has_evidence(candidate: dict | None) -> bool:
        return bool(candidate and (candidate.get("symbols") or candidate.get("imports")))

    degraded = False
    degrade_reason: str | None = None

    if parsed is not None and not _has_evidence(parsed):
        # Structural parser ran fine but extracted nothing: try to enrich
        # via regex; either way this file did NOT get full semantic success.
        degraded = True
        degrade_reason = "zero_symbols_structural"
        regex_result = None
        try:
            regex_result = fallback.parse(content, file_path)
        except Exception:  # noqa: BLE001
            regex_result = None
        if _has_evidence(regex_result):
            parsed = regex_result
            degrade_reason = "zero_symbols_regex_fallback"
    elif parsed is None:
        # Structural parser crashed or the language has none.
        regex_result = None
        try:
            regex_result = fallback.parse(content, file_path)
        except Exception:  # noqa: BLE001
            regex_result = None
        if _has_evidence(regex_result) or regex_result is not None:
            parsed = regex_result
        degraded = True
        if structural_error:
            degrade_reason = (
                "structural_failed_regex_fallback"
                if parsed
                else "unparseable"
            )
        else:
            degrade_reason = (
                "unsupported_language_fallback"
                if resolved_language not in STRUCTURAL_LANGUAGE_SET
                else "unparseable"
            )

    if isinstance(parsed, dict) and parsed is not result:
        result.update(parsed)

    # Strict success: clean structural run, no degradation, real evidence.
    result["parse_ok"] = bool(
        parsed
        and not degraded
        and result.get("parser") in {"python_ast", "tree_sitter"}
    )
    result["parse_degraded"] = bool(degraded)
    result["degrade_reason"] = degrade_reason if degraded else None
    result["structural_error"] = structural_error

    # Framework-agnostic env var extraction as a safety net for all parsers.
    if not result["env_variables"]:
        result["env_variables"] = fallback.extract_env_variables(content)

    return result
