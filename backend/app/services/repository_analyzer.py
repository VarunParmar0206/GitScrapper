from collections import Counter


LANGUAGE_MAP = {
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",

    ".ts": "TypeScript",
    ".tsx": "TypeScript",

    ".py": "Python",

    ".java": "Java",

    ".cpp": "C++",
    ".cc": "C++",
    ".cxx": "C++",
    ".c": "C",
    ".h": "C/C++",
    ".hpp": "C++",

    ".cs": "C#",

    ".go": "Go",

    ".rs": "Rust",

    ".rb": "Ruby",

    ".php": "PHP",

    ".swift": "Swift",

    ".kt": "Kotlin",
    ".kts": "Kotlin",

    ".html": "HTML",

    ".css": "CSS",
    ".scss": "SCSS",
    ".sass": "Sass",
    ".less": "Less",

    ".vue": "Vue",
    ".svelte": "Svelte",

    ".sql": "SQL",

    ".sh": "Shell",
    ".bash": "Shell",

    ".yml": "YAML",
    ".yaml": "YAML",

    ".json": "JSON",

    ".xml": "XML",

    ".md": "Markdown",
    ".mdx": "MDX",
}


# =====================================================
# FILE CATEGORIES
# =====================================================

SOURCE_EXTENSIONS = {
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".py",
    ".java",
    ".cpp",
    ".cc",
    ".cxx",
    ".c",
    ".h",
    ".hpp",
    ".cs",
    ".go",
    ".rs",
    ".rb",
    ".php",
    ".swift",
    ".kt",
    ".kts",
    ".vue",
    ".svelte",
    ".sql",
}


CONFIG_EXTENSIONS = {
    ".json",
    ".yml",
    ".yaml",
    ".xml",
    ".toml",
    ".ini",
    ".conf",
}


DOCUMENTATION_EXTENSIONS = {
    ".md",
    ".mdx",
    ".txt",
}


ASSET_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".ico",
    ".mp4",
    ".mp3",
    ".wav",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".wasm",
}


GENERATED_EXTENSIONS = {
    ".map",
    ".lock",
    ".snap",
}


SPECIAL_CONFIG_FILES = {
    ".env",
    ".env.example",
    ".gitignore",
    ".gitattributes",
    ".editorconfig",
    ".prettierignore",
    ".eslintignore",
    ".npmrc",
    ".nvmrc",
    ".yarnrc",
}


# =====================================================
# HELPERS
# =====================================================

def get_extension(path: str) -> str:

    filename = path.rsplit("/", 1)[-1]

    if "." not in filename:
        return ""

    return "." + filename.rsplit(
        ".",
        1
    )[-1].lower()


def get_filename(path: str) -> str:

    return path.rsplit(
        "/",
        1
    )[-1].lower()


def classify_file(path: str) -> str:

    extension = get_extension(path)

    filename = get_filename(path)

    # Special configuration files
    if filename in SPECIAL_CONFIG_FILES:
        return "config"

    # Generated files
    if extension in GENERATED_EXTENSIONS:
        return "generated"

    # Assets
    if extension in ASSET_EXTENSIONS:
        return "asset"

    # Documentation
    if extension in DOCUMENTATION_EXTENSIONS:
        return "documentation"

    # Source code
    if extension in SOURCE_EXTENSIONS:
        return "source"

    # Configuration
    if extension in CONFIG_EXTENSIONS:
        return "config"

    return "other"


# =====================================================
# ANALYZE REPOSITORY TREE
# =====================================================

def analyze_repository_tree(
    tree: list
) -> dict:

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

        item_type = item.get(
            "type"
        )

        path = item.get(
            "path",
            ""
        )

        # =============================================
        # FOLDER
        # =============================================

        if item_type == "tree":

            total_folders += 1

            continue

        # =============================================
        # FILE
        # =============================================

        if item_type != "blob":
            continue

        total_files += 1

        extension = get_extension(
            path
        )

        category = classify_file(
            path
        )

        category_counter[
            category
        ] += 1

        if extension:

            extension_counter[
                extension
            ] += 1

            language = LANGUAGE_MAP.get(
                extension
            )

            if language:

                language_counter[
                    language
                ] += 1

        # =============================================
        # FILE OBJECT
        # =============================================

        file_info = {
            "path": path,
            "size": item.get(
                "size",
                0
            ),
            "sha": item.get(
                "sha"
            ),
            "extension": extension,
            "category": category,
        }

        # =============================================
        # CATEGORY LISTS
        # =============================================

        if category == "source":

            source_files.append(
                file_info
            )

        elif category == "config":

            config_files.append(
                file_info
            )

        elif category == "documentation":

            documentation_files.append(
                file_info
            )

        elif category == "asset":

            asset_files.append(
                file_info
            )

        elif category == "generated":

            generated_files.append(
                file_info
            )

        else:

            other_files.append(
                file_info
            )

        # =============================================
        # LARGEST FILES
        # =============================================

        largest_files.append(
            {
                "path": path,
                "size": item.get(
                    "size",
                    0
                ),
                "category": category,
            }
        )

    # =============================================
    # SORT
    # =============================================

    largest_files.sort(
        key=lambda x: x["size"],
        reverse=True
    )

    # Keep top 10
    largest_files = (
        largest_files[:10]
    )

    # =============================================
    # RETURN
    # =============================================

    return {

        "total_files": total_files,

        "total_folders": total_folders,

        "categories": dict(
            category_counter.most_common()
        ),

        "languages": dict(
            language_counter.most_common()
        ),

        "extensions": dict(
            extension_counter.most_common()
        ),

        "source_files": source_files,

        "config_files": config_files,

        "documentation_files": (
            documentation_files
        ),

        "asset_files": asset_files,

        "generated_files": generated_files,

        "other_files": other_files,

        "largest_files": largest_files,
    }