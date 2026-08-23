# app/services/repository_filter.py


# =====================================================
# DIRECTORIES WE DON'T WANT TO ANALYZE
# =====================================================

IGNORED_DIRECTORIES = {
    "node_modules",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "coverage",
    "__pycache__",
    ".git",
    ".cache",
    "vendor",
    "target",
}


# =====================================================
# FILES WE DON'T WANT TO ANALYZE
# =====================================================

IGNORED_FILES = {
    ".env",
    ".env.local",
    ".env.development",
    ".env.production",

    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",

    ".DS_Store",
}


# =====================================================
# GENERATED / BINARY EXTENSIONS
# =====================================================

IGNORED_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".ico",
    ".webp",
    ".mp4",
    ".mp3",
    ".wav",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
    ".wasm",
    ".map",
}


# =====================================================
# SOURCE EXTENSIONS
# =====================================================

SOURCE_EXTENSIONS = {
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".mjs",
    ".cjs",

    ".py",
    ".java",
    ".cpp",
    ".c",
    ".h",
    ".hpp",

    ".cs",
    ".go",
    ".rs",
    ".php",
    ".rb",
    ".swift",
    ".kt",
    ".kts",

    ".vue",
    ".svelte",

    ".html",
    ".css",
    ".scss",
    ".sass",
    ".less",

    ".sql",
    ".sh",
    ".bash",
}


# =====================================================
# IMPORTANT CONFIG FILES
# =====================================================

IMPORTANT_CONFIG_FILES = {
    "package.json",
    "vite.config.js",
    "vite.config.ts",
    "next.config.js",
    "next.config.mjs",
    "tsconfig.json",
    "jsconfig.json",
    "tailwind.config.js",
    "tailwind.config.ts",
    "postcss.config.js",
    "postcss.config.cjs",

    "requirements.txt",
    "pyproject.toml",
    "dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",

    ".gitignore",
    ".prettierrc",
    ".eslintrc",
}


# =====================================================
# CHECK IGNORED DIRECTORY
# =====================================================

def is_ignored_path(path: str) -> bool:

    parts = path.replace("\\", "/").split("/")

    for part in parts:

        if part in IGNORED_DIRECTORIES:

            return True

    return False


# =====================================================
# CHECK IGNORED FILE
# =====================================================

def is_ignored_file(path: str) -> bool:

    filename = path.replace("\\", "/").split("/")[-1]

    if filename in IGNORED_FILES:

        return True

    return False


# =====================================================
# GET FILE EXTENSION
# =====================================================

def get_extension(path: str) -> str:

    filename = path.replace("\\", "/").split("/")[-1]

    if "." not in filename:

        return ""

    return "." + filename.split(".")[-1].lower()


# =====================================================
# CHECK SOURCE FILE
# =====================================================

def is_source_file(path: str) -> bool:

    extension = get_extension(path)

    return extension in SOURCE_EXTENSIONS


# =====================================================
# CHECK CONFIG FILE
# =====================================================

def is_config_file(path: str) -> bool:

    filename = path.replace("\\", "/").split("/")[-1].lower()

    return filename in {
        filename.lower()
        for filename in IMPORTANT_CONFIG_FILES
    }


# =====================================================
# MAIN FILTER
# =====================================================

def filter_repository_tree(tree: list):

    filtered_files = []

    ignored_files = []

    config_files = []

    source_files = []

    for item in tree:

        # Only analyze files
        if item.get("type") != "blob":
            continue

        path = item.get("path", "")

        # ---------------------------------------------
        # Ignore directories
        # ---------------------------------------------

        if is_ignored_path(path):

            ignored_files.append({
                "path": path,
                "reason": "ignored_directory",
            })

            continue

        # ---------------------------------------------
        # Ignore specific files
        # ---------------------------------------------

        if is_ignored_file(path):

            ignored_files.append({
                "path": path,
                "reason": "ignored_file",
            })

            continue

        extension = get_extension(path)

        # ---------------------------------------------
        # Ignore binary/generated extensions
        # ---------------------------------------------

        if extension in IGNORED_EXTENSIONS:

            ignored_files.append({
                "path": path,
                "reason": "ignored_extension",
            })

            continue

        # ---------------------------------------------
        # Configuration files
        # ---------------------------------------------

        if is_config_file(path):

            config_files.append({
                "path": path,
                "size": item.get("size", 0),
                "sha": item.get("sha"),
                "category": "config",
            })

            filtered_files.append({
                "path": path,
                "size": item.get("size", 0),
                "sha": item.get("sha"),
                "category": "config",
            })

            continue

        # ---------------------------------------------
        # Source files
        # ---------------------------------------------

        if is_source_file(path):

            source_files.append({
                "path": path,
                "size": item.get("size", 0),
                "sha": item.get("sha"),
                "category": "source",
            })

            filtered_files.append({
                "path": path,
                "size": item.get("size", 0),
                "sha": item.get("sha"),
                "category": "source",
            })

            continue

        # ---------------------------------------------
        # Everything else
        # ---------------------------------------------

        ignored_files.append({
            "path": path,
            "reason": "unsupported_file_type",
        })


    return {
        "total_files": len(filtered_files),
        "source_files": source_files,
        "config_files": config_files,
        "ignored_files": ignored_files,
    }