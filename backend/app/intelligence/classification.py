"""Central file classification.

Single authoritative classifier for EVERY consumer: ingestion, indexer,
AI file selection, the file viewer, metrics and analysis. Scattered
extension checks elsewhere must delegate here.

Categories (exclusive):
    source, config, documentation, test, generated, vendor,
    minified, lockfile, image, binary, archive, unsupported

The category answers "what IS this file"; parse/view dispositions answer
"what do we DO with it". Both live together so a caller can never mix
them up:

    classify_path(path)          -> category / language / role flags
    parse_disposition(category…) -> (eligible, skip_reason)
    view_kind(path, size)        -> text | large_text | image | binary
"""

import re

from app.intelligence.parsing.languages import (
    DOCUMENTATION_EXTENSIONS,
    detect_language,
    get_extension,
    get_filename,
    is_generated_path,
    is_test_path,
)

# =====================================================
# EXTENSION TAXONOMY (single source of truth)
# =====================================================

IMAGE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".ico", ".svgz",
    ".tif", ".tiff", ".avif", ".heic",
}

ARCHIVE_EXTENSIONS = {
    ".zip", ".gz", ".bz2", ".xz", ".7z", ".rar", ".tar", ".jar", ".war",
    ".apk", ".ipa", ".deb", ".rpm",
}

BINARY_EXTENSIONS = {
    # Compiled / native
    ".wasm", ".exe", ".dll", ".so", ".dylib", ".bin", ".o", ".a", ".lib",
    ".obj", ".pyc", ".pyo", ".class",
    # Documents / design
    ".pdf", ".psd", ".ai", ".sketch", ".blend",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    # Media
    ".mp3", ".mp4", ".mov", ".avi", ".mkv", ".wav", ".ogg", ".flac", ".webm",
    # Fonts
    ".ttf", ".otf", ".woff", ".woff2", ".eot",
    # Data stores
    ".db", ".sqlite", ".sqlite3",
    ".DS_Store",
}

# Everything that is never text and never parsed as source.
ALL_NON_TEXT_EXTENSIONS = (
    IMAGE_EXTENSIONS | ARCHIVE_EXTENSIONS | BINARY_EXTENSIONS
)

LOCKFILE_NAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "npm-shrinkwrap.json",
    "poetry.lock", "Pipfile.lock", "cargo.lock", "composer.lock",
    "gemfile.lock", "packages.lock.json", "go.sum",
}

MINIFIED_MARKER = re.compile(r"\.(min|mjs\.min)\.[cm]?js$")

VENDOR_DIRECTORY_NAMES = {
    "node_modules", "vendor", "bower_components", "packages",
    "third_party", "thirdparty", ".venv", "venv", "env",
}
BUILD_DIRECTORY_NAMES = {
    "dist", "build", "out", "target", ".next", ".nuxt",
    "__pycache__", ".tox", ".mypy_cache", ".pytest_cache",
}

CONFIG_DATA_EXTENSIONS = {
    ".json", ".yml", ".yaml", ".toml", ".xml", ".ini", ".conf", ".cfg"
}

CONFIG_FILENAME_MARKERS = (
    "package.json", "requirements.txt", "pyproject.toml", "setup.py",
    "setup.cfg", "pipfile", "poetry.lock", "go.mod", "pom.xml",
    "build.gradle", "build.gradle.kts", "cargo.toml", "composer.json",
    "gemfile", "dockerfile", ".dockerignore",
    "docker-compose.yml", "docker-compose.yaml",
    "makefile", "cmakelists.txt",
    "tsconfig.json", "jsconfig.json", "babel.config.js", "webpack.config.js",
    "vite.config.js", "vite.config.ts", "next.config.js", "next.config.mjs",
    "nuxt.config.ts", "tailwind.config.js", "tailwind.config.ts",
    "postcss.config.js", "eslint.config.js", ".eslintrc", ".prettierrc",
    ".env.example", ".gitignore", ".gitattributes", ".editorconfig",
)

DOCUMENTATION_FILENAMES = {"changelog", "authors", "contributors"}

# =====================================================
# INVENTORY RELEVANCE FILTERS (single source of truth)
# =====================================================
# Directories whose entire contents stay out of the inventory. Files under
# them are still COUNTED in the ingestion exclusion ledger so coverage
# reporting never pretends they do not exist.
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

# Junk filenames excluded unless they are lockfiles (dependency evidence).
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

# Extensions never worth inventorying as candidates: everything that is
# not text, plus SVG (treated as an asset by the legacy relevance filter)
# and .map source-map bundles. Derived from the taxonomy above so the two
# can never drift apart.
IGNORED_EXTENSIONS = ALL_NON_TEXT_EXTENSIONS | {".svg", ".map"}

# Files larger than this are never parsed or summarized.
MAX_PARSE_FILE_BYTES = 300_000


def _parts(path: str) -> list[str]:
    return path.replace("\\", "/").lower().split("/")


def is_image_path(path: str) -> bool:
    return get_extension(path) in IMAGE_EXTENSIONS


def is_archive_path(path: str) -> bool:
    return get_extension(path) in ARCHIVE_EXTENSIONS


def is_binary_path(path: str) -> bool:
    return get_extension(path) in ALL_NON_TEXT_EXTENSIONS


def is_lockfile(path: str) -> bool:
    return get_filename(path).lower() in LOCKFILE_NAMES


def is_minified_path(path: str) -> bool:
    return bool(MINIFIED_MARKER.search(path.lower()))


def is_vendor_path(path: str) -> bool:
    return any(part in VENDOR_DIRECTORY_NAMES for part in _parts(path))


def is_build_output_path(path: str) -> bool:
    return any(part in BUILD_DIRECTORY_NAMES for part in _parts(path))


# =====================================================
# CATEGORY
# =====================================================

def classify_path(path: str) -> str:
    """Authoritative category for one path.

    Order matters: binary/asset truth beats everything (a README.png is an
    image, not documentation), then generated/vendor provenance, then
    lockfile, then documentation/config/test, then source.
    """
    extension = get_extension(path)
    filename = get_filename(path).lower()

    if extension in IMAGE_EXTENSIONS:
        return "image"
    if extension in ARCHIVE_EXTENSIONS:
        return "archive"
    if extension in BINARY_EXTENSIONS:
        return "binary"
    if is_minified_path(path):
        # Checked BEFORE generated markers: ".min.js" also matches the
        # generic generated list, but "minified" is the more precise truth.
        return "minified"
    if is_generated_path(path):
        return "generated"
    if is_vendor_path(path):
        return "vendor"
    if is_build_output_path(path):
        return "generated"
    if is_lockfile(path):
        return "lockfile"
    if extension in DOCUMENTATION_EXTENSIONS or filename in DOCUMENTATION_FILENAMES:
        return "documentation"
    if filename in CONFIG_FILENAME_MARKERS or filename.startswith(".env"):
        return "config"
    if extension in CONFIG_DATA_EXTENSIONS:
        return "config"
    if is_test_path(path):
        return "test"
    if detect_language(path) != "Other":
        return "source"
    return "unsupported"


# Legacy alias — ingestion.py re-exports this name; keep stable for tests.
def category_for(path: str) -> str:
    return classify_path(path)


# =====================================================
# DISPOSITIONS
# =====================================================

def parse_disposition(
    category: str,
    size: int,
    path: str,
    sniffed_binary: bool = False,
) -> tuple[bool, str | None]:
    """Should this file enter the parse pipeline? Reason when not.

    Every exclusion is explicit so coverage reporting can account for it.
    `sniffed_binary` overrides any text-ish classification when content
    inspection found null bytes.
    """
    if sniffed_binary:
        return False, "binary_asset"
    if category in {"image", "binary", "archive", "asset"}:  # "asset" = legacy alias
        return False, "binary_asset"
    if category in {"generated", "vendor"}:
        return False, "generated_code" if category == "generated" else "vendor_code"
    if category == "minified":
        return False, "minified"
    if category == "lockfile":
        # Dependency evidence lives in the inventory record; parsing a
        # lockfile's text adds nothing and wastes pipeline budget.
        return False, "lockfile"
    if size > MAX_PARSE_FILE_BYTES:
        return False, "too_large"
    return True, None


def view_kind(path: str, size: int = 0) -> str:
    """How the file VIEWER should treat this file.

    text        normal syntax-highlightable text
    large_text  text too big to render whole — bounded/partial viewing
    image       raster/vector preview
    binary      non-textual: metadata + notice + download only
    """
    category = classify_path(path)
    if category == "image":
        return "image"
    if category in {"binary", "archive"}:
        return "binary"
    # Text-ish: decide by size so huge legitimate sources stay usable.
    if size > MAX_PARSE_FILE_BYTES:
        return "large_text"
    return "text"


def skip_reason_label(skip_reason: str | None) -> str:
    """Human-facing explanation for an inventory skip reason."""
    return {
        "binary_asset": "Binary or asset file — not parsed as source.",
        "generated_code": "Generated code — excluded from analysis.",
        "vendor_code": "Vendored dependency code — excluded from analysis.",
        "minified": "Minified bundle — excluded from analysis.",
        "lockfile": "Lockfile — kept as dependency evidence, not parsed.",
        "too_large": "Too large to parse — metadata retained.",
        None: "",
    }.get(skip_reason, skip_reason or "")


# =====================================================
# ROLE (semantic job of the file — independent of language)
# =====================================================
# Role answers "what job does this file do"; language answers "what is it
# written in". A vendored JS bundle is language=JavaScript, role=vendor.
# Category provenance (vendor/generated/minified/binary/...) always wins
# over directory-name guesses so a vendor file can never be ranked as
# ordinary source just because of where its directory sits.

ENTRY_POINT_FILENAMES = {
    "main.py", "app.py", "manage.py", "wsgi.py", "asgi.py", "server.py",
    "run.py", "__main__.py", "cli.py",
    "index.js", "index.ts", "index.jsx", "index.tsx",
    "app.js", "app.ts", "app.jsx", "app.tsx",
    "server.js", "server.ts", "main.js", "main.ts", "main.jsx", "main.tsx",
    "main.go", "main.rs", "program.cs",
}

ROLE_DIR_HINTS = [
    ("route", {"routes", "routers", "api", "apis", "endpoints", "urls", "views"}),
    ("controller", {"controllers", "handlers", "resources"}),
    ("service", {"services", "usecases", "use_cases", "domain", "business", "core"}),
    ("model", {"models", "entities", "schemas", "repositories", "dao", "store"}),
    ("middleware", {"middleware", "middlewares", "guards", "interceptors", "filters"}),
    ("component", {"components", "ui", "widgets", "pages", "views", "screens", "layouts"}),
    ("config", {"config", "configuration", "settings", "conf"}),
    ("util", {"utils", "helpers", "lib", "common", "shared"}),
]

CI_CD_MARKERS = (
    ".github/workflows/", ".gitlab-ci.yml", "jenkinsfile", ".circleci/",
    ".travis.yml", "bitbucket-pipelines.yml", "azure-pipelines.yml",
)

# Config-ish filenames that map to role=config. Documentation filenames are
# deliberately absent — README.md is documentation, not config.
ROLE_CONFIG_FILENAME_MARKERS = (
    "package.json", "requirements.txt", "pyproject.toml", "setup.py",
    "setup.cfg", "pipfile", "go.mod", "pom.xml",
    "build.gradle", "build.gradle.kts", "cargo.toml", "composer.json",
    "gemfile", "dockerfile", ".dockerignore",
    "docker-compose.yml", "docker-compose.yaml",
    "makefile", "cmakelists.txt",
    "tsconfig.json", "jsconfig.json",
    ".env.example", ".gitignore", ".gitattributes", ".editorconfig",
)

CATEGORY_ROLE = {
    "documentation": "documentation",
    "vendor": "vendor",
    "generated": "generated",
    "minified": "minified",
    "binary": "binary",
    "image": "image",
    "archive": "archive",
    "lockfile": "lockfile",
    "unsupported": "unsupported",
}


def role_for(path: str, category: str | None = None) -> str:
    """Authoritative role for one path.

    Order matters: CI/CD location beats everything, then category-derived
    roles (a vendored file can never be 'source'), then explicit config
    filenames, then directory-hint roles, then entry points.
    """
    normalized = path.replace("\\", "/").lower()
    filename = get_filename(path).lower()

    if normalized.startswith(".github/workflows/") or any(
        marker in normalized for marker in CI_CD_MARKERS
    ):
        return "cicd"

    resolved_category = category or classify_path(path)
    mapped = CATEGORY_ROLE.get(resolved_category)
    if mapped:
        return mapped

    if filename in ROLE_CONFIG_FILENAME_MARKERS or filename.startswith(".env"):
        return "config"

    parts = normalized.split("/")[:-1]
    part_set = set(parts)
    for role, hints in ROLE_DIR_HINTS:
        if part_set & hints:
            return role

    if filename in ENTRY_POINT_FILENAMES:
        return "entry_point"

    if resolved_category == "test":
        return "test"
    return "source"


def classify_role(path: str, extension: str = "") -> str:
    """Backwards-compatible wrapper around role_for()."""
    return role_for(path)
