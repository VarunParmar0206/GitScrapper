# app/services/repository_filter.py
"""Legacy tree-filtering endpoint adapter.

This module once maintained its own ignore lists, source/config extension
sets and classification rules — a parallel source of truth that could
drift from the inventory classifier. It now DELEGATES every semantic
decision to app.intelligence.classification and only keeps the response
shape of POST /repositories/filter-tree stable.

The ignore sets are re-exported from the canonical home; ingestion imports
them from here only for backwards compatibility.
"""

from app.intelligence.classification import (
    IGNORED_DIRECTORIES,
    IGNORED_EXTENSIONS,
    IGNORED_FILES,
    classify_path,
    get_extension,
)


# =====================================================
# CHECK IGNORED DIRECTORY
# =====================================================

def is_ignored_path(path: str) -> bool:
    parts = path.replace("\\", "/").split("/")
    return any(part in IGNORED_DIRECTORIES for part in parts)


# =====================================================
# CHECK IGNORED FILE
# =====================================================

def is_ignored_file(path: str) -> bool:
    filename = path.replace("\\", "/").split("/")[-1]
    return filename in IGNORED_FILES


# =====================================================
# SEMANTIC PREDICATES (central classifier decides)
# =====================================================

def is_source_file(path: str) -> bool:
    return classify_path(path) == "source"


def is_config_file(path: str) -> bool:
    return classify_path(path) == "config"


# =====================================================
# MAIN FILTER
# =====================================================

def filter_repository_tree(tree: list):
    """Bucket raw tree items using ONE classification authority.

    Response shape is unchanged: {total_files, source_files, config_files,
    ignored_files}. Buckets now follow the same category vocabulary as the
    indexed inventory instead of a private rule set.
    """
    filtered_files = []
    ignored_files = []
    config_files = []
    source_files = []

    for item in tree:
        if item.get("type") != "blob":
            continue

        path = item.get("path", "")

        if is_ignored_path(path):
            ignored_files.append({"path": path, "reason": "ignored_directory"})
            continue

        if is_ignored_file(path):
            ignored_files.append({"path": path, "reason": "ignored_file"})
            continue

        # Central category decides where the file belongs. Binary/asset,
        # generated, vendored, minified and lockfile content stays visible
        # in the ignored bucket with an honest reason.
        category = classify_path(path)

        if category == "config":
            entry = {
                "path": path,
                "size": item.get("size", 0),
                "sha": item.get("sha"),
                "category": "config",
            }
            config_files.append(entry)
            filtered_files.append(entry)
            continue

        if category == "source":
            entry = {
                "path": path,
                "size": item.get("size", 0),
                "sha": item.get("sha"),
                "category": "source",
            }
            source_files.append(entry)
            filtered_files.append(entry)
            continue

        reason = {
            "image": "binary_extension",
            "binary": "binary_extension",
            "archive": "binary_extension",
            "generated": "generated_extension",
            "vendor": "vendored_dependency",
            "minified": "minified_bundle",
            "lockfile": "lockfile",
            "documentation": "documentation_file",
            "test": "test_file",
        }.get(category, "unsupported_file_type")

        ignored_files.append({"path": path, "reason": reason})

    return {
        "total_files": len(filtered_files),
        "source_files": source_files,
        "config_files": config_files,
        "ignored_files": ignored_files,
    }
