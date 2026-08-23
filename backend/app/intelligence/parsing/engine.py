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
    detect_language,
    get_extension,
)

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
    try:
        if family == "python":
            parsed = python_parser.parse(content, file_path)
        elif TREE_SITTER_READY and family in {"javascript", "typescript", "tsx", "go", "java"}:
            parsed = tree_sitter_parser.parse(family, content, file_path)
    except Exception:
        parsed = None

    # If the structural parser crashed or produced nothing useful, fall back
    # to the regex parser (and prefer it whenever it finds more).
    if not parsed or not any((parsed.get("symbols"), parsed.get("imports"))):
        regex_result = None
        try:
            regex_result = fallback.parse(content, file_path)
        except Exception:
            regex_result = None

        if regex_result and (
            not parsed
            or (len(regex_result.get("symbols", [])) + len(regex_result.get("imports", [])))
            > (len(parsed.get("symbols", [])) + len(parsed.get("imports", [])))
        ):
            parsed = regex_result

    if isinstance(parsed, dict) and parsed is not result:
        result.update(parsed)

    result["parse_ok"] = bool(parsed) and parsed.get("parser") != "none"

    # Framework-agnostic env var extraction as a safety net for all parsers.
    if not result["env_variables"]:
        result["env_variables"] = fallback.extract_env_variables(content)

    return result
