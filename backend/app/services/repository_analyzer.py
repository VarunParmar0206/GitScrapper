"""Legacy tree-statistics endpoint adapter.

Once held its own LANGUAGE_MAP, extension sets and classify_file rules —
a parallel classification implementation. All semantic decisions now come
from app.intelligence.classification / parsing.languages; only the
response shape of POST /repositories/analyze-tree is preserved.
"""

from collections import Counter

from app.intelligence.classification import classify_path
from app.intelligence.parsing.languages import (
    detect_language,
    get_extension as _central_get_extension,
    get_filename as _central_get_filename,
)

# Central category -> this endpoint's display bucket. The endpoint predates
# the richer vocabulary, so several central categories fold together:
#   image/binary/archive      -> "asset"
#   generated/vendor/minified/lockfile -> "generated"
#   test                      -> "source"  (tests are code for tree stats)
#   unsupported               -> "other"
_CATEGORY_BUCKET = {
    "source": "source",
    "test": "source",
    "config": "config",
    "documentation": "documentation",
    "image": "asset",
    "binary": "asset",
    "archive": "asset",
    "generated": "generated",
    "vendor": "generated",
    "minified": "generated",
    "lockfile": "config",
    "unsupported": "other",
}


def get_extension(path: str) -> str:
    return _central_get_extension(path)


def get_filename(path: str) -> str:
    return _central_get_filename(path)


def classify_file(path: str) -> str:
    """Display bucket for one path — delegated to the central classifier."""
    category = classify_path(path)
    return _CATEGORY_BUCKET.get(category, "other")


# =====================================================
# ANALYZE REPOSITORY TREE
# =====================================================

def analyze_repository_tree(tree: list) -> dict:
    total_files = 0
    total_folders = 0

    language_counter = Counter()
    extension_counter = Counter()
    category_counter = Counter()

    source_files = []
    config_files = []
    documentation_files = []
    asset_files = []
    generated_files = []
    other_files = []

    largest_files = []

    for item in tree:
        item_type = item.get("type")
        path = item.get("path", "")

        if item_type == "tree":
            total_folders += 1
            continue

        if item_type != "blob":
            continue

        total_files += 1

        extension = get_extension(path)
        category = classify_file(path)

        category_counter[category] += 1

        if extension:
            extension_counter[extension] += 1

            # Language comes from the single canonical extension map;
            # unrecognized extensions contribute no language count.
            language = detect_language(path)
            if language != "Other":
                language_counter[language] += 1

        file_info = {
            "path": path,
            "size": item.get("size", 0),
            "sha": item.get("sha"),
            "extension": extension,
            "category": category,
        }

        if category == "source":
            source_files.append(file_info)
        elif category == "config":
            config_files.append(file_info)
        elif category == "documentation":
            documentation_files.append(file_info)
        elif category == "asset":
            asset_files.append(file_info)
        elif category == "generated":
            generated_files.append(file_info)
        else:
            other_files.append(file_info)

        largest_files.append(
            {
                "path": path,
                "size": item.get("size", 0),
                "category": category,
            }
        )

    largest_files.sort(key=lambda x: x["size"], reverse=True)
    largest_files = largest_files[:10]

    return {
        "total_files": total_files,
        "total_folders": total_folders,
        "categories": dict(category_counter.most_common()),
        "languages": dict(language_counter.most_common()),
        "extensions": dict(extension_counter.most_common()),
        "source_files": source_files,
        "config_files": config_files,
        "documentation_files": documentation_files,
        "asset_files": asset_files,
        "generated_files": generated_files,
        "other_files": other_files,
        "largest_files": largest_files,
    }
