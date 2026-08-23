"""Language classification shared across the intelligence package."""

# Canonical display name per file extension.
EXTENSION_LANGUAGE: dict[str, str] = {
    ".py": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".vue": "Vue",
    ".svelte": "Svelte",
    ".java": "Java",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".go": "Go",
    ".rs": "Rust",
    ".rb": "Ruby",
    ".php": "PHP",
    ".swift": "Swift",
    ".cs": "C#",
    ".c": "C",
    ".h": "C/C++ Header",
    ".cpp": "C++",
    ".cc": "C++",
    ".cxx": "C++",
    ".hpp": "C++ Header",
    ".scala": "Scala",
    ".dart": "Dart",
    ".lua": "Lua",
    ".ex": "Elixir",
    ".exs": "Elixir",
    ".hs": "Haskell",
    ".sql": "SQL",
    ".sh": "Shell",
    ".bash": "Shell",
    ".html": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
    ".sass": "Sass",
    ".less": "Less",
}

# Which parser family handles each language.
PARSER_FAMILY: dict[str, str] = {
    "Python": "python",
    "JavaScript": "javascript",
    "JSX": "javascript",
    "TypeScript": "typescript",
    "TSX": "tsx",
    "Java": "java",
    "Go": "go",
}

# Languages with first-class structural support. Everything else that is
# still source code falls back to the regex parser.
STRUCTURAL_LANGUAGES = {"Python", "JavaScript", "TypeScript", "Java", "Go"}

CONFIG_LANGUAGES: dict[str, str] = {
    ".json": "JSON",
    ".yml": "YAML",
    ".yaml": "YAML",
    ".toml": "TOML",
    ".xml": "XML",
    ".ini": "INI",
    ".md": "Markdown",
    ".mdx": "Markdown",
}


def get_extension(path: str) -> str:
    filename = path.replace("\\", "/").rsplit("/", 1)[-1]
    if "." not in filename:
        return ""
    return "." + filename.rsplit(".", 1)[-1].lower()


def get_filename(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def detect_language(path: str) -> str:
    extension = get_extension(path)
    if extension in EXTENSION_LANGUAGE:
        return EXTENSION_LANGUAGE[extension]
    if extension in CONFIG_LANGUAGES:
        return CONFIG_LANGUAGES[extension]
    return "Other"


def parser_family_for(language: str) -> str:
    family = PARSER_FAMILY.get(language)
    if family == "typescript":
        # .tsx needs the TSX grammar; plain .ts uses TypeScript.
        return "tsx" if path_is_tsx(language) else "typescript"
    return family or "regex"


def _path_is_tsx(extension: str) -> bool:
    return extension == ".tsx"


def path_is_tsx(path: str) -> bool:
    return get_extension(path) == ".tsx"


TEST_DIR_MARKERS = {"test", "tests", "__tests__", "spec", "specs", "e2e", "testing"}


def is_test_path(path: str) -> bool:
    normalized = path.replace("\\", "/").lower()
    parts = normalized.split("/")
    if any(part in TEST_DIR_MARKERS for part in parts[:-1]):
        return True
    filename = parts[-1]
    return (
        filename.startswith("test_")
        or filename.endswith("_test.py")
        or filename.endswith("_test.go")
        or ".spec." in filename
        or ".test." in filename
        or filename.endswith(".spec.ts")
        or "_test.go" in filename
    )


GENERATED_MARKERS = (
    ".min.js",
    ".min.css",
    ".min.ts",
    "_pb2.py",
    "_pb2_grpc.py",
    ".pb.go",
    "_pb.go",
    ".generated.",
    ".gen.ts",
    ".snap",
    ".map",
)


def is_generated_path(path: str) -> bool:
    normalized = path.replace("\\", "/").lower()
    filename = normalized.rsplit("/", 1)[-1]
    for marker in GENERATED_MARKERS:
        if filename.endswith(marker):
            return True
    if "/__generated__/" in normalized or "/generated/" in normalized:
        return True
    return False


DOCUMENTATION_EXTENSIONS = {".md", ".mdx", ".txt", ".rst"}
