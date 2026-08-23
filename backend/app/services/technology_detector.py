import json
import re
import os
from collections import defaultdict
from typing import Dict, List, Any, Optional

# Extension to language mapping
LANGUAGE_EXTENSIONS = {
    '.py': 'Python',
    '.js': 'JavaScript',
    '.jsx': 'JavaScript',
    '.ts': 'TypeScript',
    '.tsx': 'TypeScript',
    '.java': 'Java',
    '.go': 'Go',
    '.rs': 'Rust',
    '.rb': 'Ruby',
    '.php': 'PHP',
    '.cs': 'C#',
    '.cpp': 'C/C++',
    '.c': 'C/C++',
    '.h': 'C/C++',
    '.hpp': 'C/C++',
    '.swift': 'Swift',
    '.kt': 'Kotlin',
    '.scala': 'Scala',
    '.r': 'R',
    '.dart': 'Dart',
    '.lua': 'Lua',
    '.ex': 'Elixir',
    '.exs': 'Elixir',
    '.hs': 'Haskell',
    '.sql': 'SQL',
}

def _parse_json_safely(content: str) -> dict:
    try:
        return json.loads(content)
    except Exception:
        return {}

def _detect_languages(paths: List[str]) -> Dict[str, float]:
    lang_counts = defaultdict(int)
    total_code_files = 0
    for p in paths:
        ext = os.path.splitext(p)[1].lower()
        if ext in LANGUAGE_EXTENSIONS:
            lang_counts[LANGUAGE_EXTENSIONS[ext]] += 1
            total_code_files += 1
            
    if total_code_files == 0:
        return {}
        
    return {lang: round((count / total_code_files) * 100, 2) for lang, count in lang_counts.items()}

def _extract_dependencies(file_contents: Dict[str, str], paths: List[str]) -> Dict[str, set]:
    """Extract declared dependencies with provenance: {dep_name: {source_files}}."""
    deps: Dict[str, set] = {}
    for path, content in file_contents.items():
        filename = os.path.basename(path).lower()
        found_in_file: List[str] = []
        if filename == 'package.json':
            data = _parse_json_safely(content)
            found_in_file = list(data.get('dependencies', {}).keys()) + list(
                data.get('devDependencies', {}).keys())
        elif filename == 'requirements.txt':
            for line in content.split('\n'):
                line = line.strip()
                if line and not line.startswith('#'):
                    # Basic split on common operators
                    dep = re.split(r'[=><~]+', line)[0].strip().lower()
                    if dep:
                        found_in_file.append(dep)
        elif filename == 'pom.xml' or filename == 'build.gradle':
            # Simple text matching for java deps
            for match in re.finditer(r'<artifactId>([^<]+)</artifactId>', content):
                found_in_file.append(match.group(1).lower())
            for match in re.finditer(r'implementation [\'"]([^\'"]+)', content):
                found_in_file.append(match.group(1).lower())
        elif filename == 'cargo.toml':
            in_deps = False
            for line in content.split('\n'):
                line = line.strip()
                if line.startswith('[dependencies]') or line.startswith('[dev-dependencies]'):
                    in_deps = True
                elif line.startswith('['):
                    in_deps = False
                elif in_deps and '=' in line:
                    dep = line.split('=')[0].strip().lower()
                    if dep:
                        found_in_file.append(dep)
        elif filename == 'go.mod':
            for line in content.split('\n'):
                line = line.strip()
                if not line.startswith('module') and not line.startswith('go ') and line:
                    parts = line.split()
                    if parts and not parts[0].startswith('//') and not parts[0].startswith('require'):
                        # rudimentary extraction
                        found_in_file.append(parts[0].lower())

        for dep in found_in_file:
            deps.setdefault(dep.lower(), set()).add(path)
    return deps

def detect_technologies(
    tree_items: List[Dict[str, Any]],
    file_contents: Optional[Dict[str, str]] = None,
    import_signals: Optional[Dict[str, Any]] = None,
    platform_hints: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Multi-signal technology detection.

    Signals, in descending trust order:
      1. manifest/lockfile dependencies (file_contents)
      2. direct source imports (import_signals["external_ids"] / ["raw_imports"])
      3. configuration file presence (paths)
      4. structural manifests (e.g. browser extension manifest.json)

    Every detection records WHERE it came from so the report can show the
    evidence and confidence instead of a bare name.
    """
    file_contents = file_contents or {}
    import_signals = import_signals or {}
    paths = [item['path'] for item in tree_items if item.get('type') in ('blob', None) or 'type' not in item]
    paths_set = set(paths)
    path_names = {os.path.basename(p).lower() for p in paths}

    external_imports: set[str] = {
        str(value).removeprefix("external:").lower()
        for value in (import_signals.get("external_ids") or [])
    }
    raw_imports: set[str] = {
        str(value).strip(".").lower()
        for value in (import_signals.get("raw_imports") or [])
    }

    def import_hit(dep_name: str) -> bool:
        lowered = dep_name.lower()
        return (
            lowered in external_imports
            or lowered.split("/")[-1] in {value.split("/")[-1] for value in external_imports}
            or any(lowered == raw or raw.startswith(lowered + ".") for raw in raw_imports)
        )

    languages = _detect_languages(paths)
    deps = _extract_dependencies(file_contents, paths)

    frameworks = []
    databases = []
    build_systems = set()
    package_managers = set()
    ci_cd = []
    containerization = []
    cloud_services = []
    testing_frameworks = []
    auth_systems = []
    message_queues = []
    ml_frameworks = []
    api_protocols = []
    runtime_platforms = []

    # Helper functions for detection
    def add_tech(collection, name, conf, ev, category=None):
        item = {"name": name, "confidence": conf, "evidence": [ev]}
        if category:
            item["category"] = category

        for existing in collection:
            if existing["name"] == name:
                existing["evidence"].append(ev)
                existing["confidence"] = max(existing["confidence"], conf)
                return
        collection.append(item)

    # ---------------------------------------------------------------
    # Client-side / runtime platform detection (deterministic evidence:
    # file extensions + bounded source scan). This is what correctly
    # identifies e.g. WebAssembly/Worker/engine stacks in browser
    # extensions WITHOUT relying on the LLM to guess.
    # ---------------------------------------------------------------
    platform_hints = platform_hints or {}
    # Fall back to the full inventory when no explicit hints are supplied.
    hint_paths: List[str] = (
        platform_hints.get("paths")
        or [item["path"] for item in tree_items]
    )
    content_blob: str = platform_hints.get("content_sample") or ""

    if any(p.lower().endswith((".wasm", ".wat")) for p in hint_paths):
        wasm_files = [p for p in hint_paths if p.lower().endswith((".wasm", ".wat"))][:3]
        add_tech(runtime_platforms, "WebAssembly", 0.95,
                 f"WASM binaries present: {', '.join(wasm_files)}")

    worker_files = [
        p for p in hint_paths
        if ".worker." in os.path.basename(p).lower()
        or "service-worker" in os.path.basename(p).lower()
        or os.path.basename(p).lower() == "sw.js"
    ]
    if worker_files or "new Worker(" in content_blob:
        add_tech(
            runtime_platforms, "Web Workers", 0.9,
            f"Worker usage in '{worker_files[0]}'" if worker_files
            else "'new Worker(' found in source",
        )

    # Generic open-source engines (signature → display). Evidence-based only.
    ENGINE_SIGNATURES = {
        "stockfish": "Stockfish",
        "fairy-stockfish": "Fairy-Stockfish",
        "leelachess": "Leela Chess Zero",
        "crafty": "Crafty",
    }
    lowered_blob = content_blob.lower()
    for signature, display in ENGINE_SIGNATURES.items():
        evidence_path = next(
            (p for p in hint_paths if signature in p.lower()), None
        )
        if evidence_path or signature in lowered_blob:
            add_tech(
                runtime_platforms, display, 0.9,
                f"Engine reference in '{evidence_path}'"
                if evidence_path else f"'{signature}' referenced in source",
            )

    # Framework Detection
    framework_rules = {
        'fastapi': ('FastAPI', 'backend_framework'),
        'django': ('Django', 'backend_framework'),
        'flask': ('Flask', 'backend_framework'),
        'tornado': ('Tornado', 'backend_framework'),
        'celery': ('Celery', 'task_queue'),
        'sqlalchemy': ('SQLAlchemy', 'orm'),
        'pydantic': ('Pydantic', 'validation'),
        'react': ('React', 'frontend_framework'),
        'next': ('Next.js', 'frontend_framework'),
        'vue': ('Vue', 'frontend_framework'),
        '@angular/core': ('Angular', 'frontend_framework'),
        'express': ('Express', 'backend_framework'),
        '@nestjs/core': ('NestJS', 'backend_framework'),
        'svelte': ('Svelte', 'frontend_framework'),
        'nuxt': ('Nuxt', 'frontend_framework'),
        'gatsby': ('Gatsby', 'frontend_framework'),
        'spring-boot': ('Spring Boot', 'backend_framework'),
        'hibernate': ('Hibernate', 'orm'),
        'github.com/gin-gonic/gin': ('Gin', 'backend_framework'),
        'actix-web': ('Actix-web', 'backend_framework'),
        'rocket': ('Rocket', 'backend_framework'),
        'axum': ('Axum', 'backend_framework'),
        'rails': ('Rails', 'backend_framework'),
        'sinatra': ('Sinatra', 'backend_framework'),
        'laravel/framework': ('Laravel', 'backend_framework'),
        'symfony': ('Symfony', 'backend_framework'),
        'microsoft.aspnetcore': ('ASP.NET', 'backend_framework')
    }
    for dep, sources in deps.items():
        if dep in framework_rules:
            name, cat = framework_rules[dep]
            add_tech(
                frameworks, name, 0.95,
                f"Dependency '{dep}' declared in {', '.join(sorted(sources))}",
                cat,
            )

    # Signal 2: direct source imports (works even without manifests).
    for dep, (name, cat) in framework_rules.items():
        if dep in deps:
            continue  # already added at higher confidence via manifest
        if import_hit(dep):
            add_tech(frameworks, name, 0.8, f"Imported in source code ('{dep}')", cat)

    # Signal 3: configuration file presence.
    config_presence_rules = {
        'tailwind.config.js': ('Tailwind CSS', 'styling'),
        'tailwind.config.ts': ('Tailwind CSS', 'styling'),
        'tailwind.config.cjs': ('Tailwind CSS', 'styling'),
        'postcss.config.js': ('PostCSS', 'styling'),
        'graphql.config.js': ('GraphQL', 'api_protocol'),
        'graphql.config.json': ('GraphQL', 'api_protocol'),
    }
    for path in paths:
        basename = os.path.basename(path).lower()
        rule = config_presence_rules.get(basename)
        if rule:
            add_tech(frameworks, rule[0], 0.85, f"Found '{path}'", rule[1])

    # API protocol detection: schemas and IDLs are strong evidence.
    if any(p.endswith(('.graphql', '.gql')) for p in paths) or any(
        basename in {'graphql.config.js', 'graphql.config.json'} for basename in path_names
    ):
        add_tech(api_protocols, 'GraphQL', 0.9, "GraphQL schema/config files present")
    if any(p.endswith('.proto') for p in paths):
        add_tech(api_protocols, 'gRPC / Protocol Buffers', 0.9, "'.proto' definition files present")
    if any('websocket' in p.lower() for p in paths) or import_hit('ws') or import_hit('socket.io'):
        add_tech(api_protocols, 'WebSockets', 0.8, "WebSocket references in paths or imports")

    # ML framework detection via dependencies and imports.
    ml_rules = {
        'torch': 'PyTorch', 'pytorch': 'PyTorch', 'torchvision': 'PyTorch',
        'tensorflow': 'TensorFlow', 'keras': 'Keras',
        'scikit-learn': 'scikit-learn', 'sklearn': 'scikit-learn',
        'transformers': 'Hugging Face Transformers', 'opencv-python': 'OpenCV',
        'opencv': 'OpenCV', 'xgboost': 'XGBoost', 'lightgbm': 'LightGBM',
        'onnxruntime': 'ONNX Runtime',
    }
    for dep, name in ml_rules.items():
        if dep in deps:
            add_tech(ml_frameworks, name, 0.95, f"Dependency '{dep}' found")
        elif import_hit(dep):
            add_tech(ml_frameworks, name, 0.8, f"Imported in source code ('{dep}')")

    # Browser extension manifests carry no dependency lists — detect via
    # manifest.json structure instead.
    for path, content in file_contents.items():
        filename = os.path.basename(path).lower()
        if filename != 'manifest.json':
            continue
        data = _parse_json_safely(content)
        if not data:
            continue
        if data.get('manifest_version') and (
            data.get('content_scripts')
            or data.get('background')
            or data.get('action')
        ):
            mv = int(data.get('manifest_version') or 0)
            add_tech(
                frameworks,
                f"Chrome Extension (MV{mv})" if mv else "Browser Extension",
                0.95,
                f"Parsed '{path}'",
                'browser_extension',
            )

    # Database Detection
    db_rules = {
        'pymongo': 'MongoDB', 'mongoose': 'MongoDB', 'mongodb': 'MongoDB',
        'psycopg2': 'PostgreSQL', 'pg': 'PostgreSQL',
        'mysql': 'MySQL', 'mysql2': 'MySQL',
        'redis': 'Redis', 'ioredis': 'Redis',
        'sqlite3': 'SQLite',
        'elasticsearch': 'Elasticsearch',
        'aws-sdk dynamodb': 'DynamoDB',
        'firebase': 'Firebase',
        'prisma': 'Prisma',
        'supabase': 'Supabase'
    }
    for dep in deps:
        if dep in db_rules:
            add_tech(databases, db_rules[dep], 0.9, f"Dependency '{dep}' found")

    # Build Systems & Package Managers
    build_rules = {
        'Makefile': 'Make',
        'webpack.config.js': 'Webpack',
        'vite.config.js': 'Vite',
        'vite.config.ts': 'Vite',
        'rollup.config.js': 'Rollup',
        'tsconfig.json': 'TypeScript Compiler',
        'CMakeLists.txt': 'CMake',
        'build.gradle': 'Gradle',
        'pom.xml': 'Maven',
        'Cargo.toml': 'Cargo'
    }
    for path in paths:
        basename = os.path.basename(path)
        if basename in build_rules:
            build_systems.add(build_rules[basename])
        if basename == 'package.json':
            package_managers.add('npm')
        elif basename == 'yarn.lock':
            package_managers.add('yarn')
        elif basename == 'pnpm-lock.yaml':
            package_managers.add('pnpm')
        elif basename == 'requirements.txt' or basename == 'Pipfile':
            package_managers.add('pip')

    # CI/CD Detection
    for path in paths:
        if '.github/workflows/' in path:
            add_tech(ci_cd, 'GitHub Actions', 1.0, f"Found '{path}'")
        elif path.endswith('.gitlab-ci.yml'):
            add_tech(ci_cd, 'GitLab CI', 1.0, f"Found '{path}'")
        elif path.endswith('Jenkinsfile'):
            add_tech(ci_cd, 'Jenkins', 1.0, f"Found '{path}'")
        elif '.circleci/' in path:
            add_tech(ci_cd, 'CircleCI', 1.0, f"Found '{path}'")
        elif path.endswith('.travis.yml'):
            add_tech(ci_cd, 'Travis CI', 1.0, f"Found '{path}'")
        elif path.endswith('bitbucket-pipelines.yml'):
            add_tech(ci_cd, 'Bitbucket Pipelines', 1.0, f"Found '{path}'")

    # Containerization Detection
    for path in paths:
        basename = os.path.basename(path)
        if basename == 'Dockerfile':
            add_tech(containerization, 'Docker', 1.0, f"Found '{path}'")
        elif basename == 'docker-compose.yml' or basename == 'docker-compose.yaml':
            add_tech(containerization, 'Docker Compose', 1.0, f"Found '{path}'")
        elif 'kubernetes/' in path or 'k8s/' in path:
            add_tech(containerization, 'Kubernetes', 1.0, f"Found manifest in '{path}'")
        elif 'helm/' in path:
            add_tech(containerization, 'Helm', 1.0, f"Found helm chart in '{path}'")

    # Cloud Services Detection
    cloud_deps = {
        'aws-sdk': 'AWS', 'boto3': 'AWS',
        'google-cloud': 'GCP',
        'azure': 'Azure'
    }
    for dep in deps:
        if dep in cloud_deps:
            add_tech(cloud_services, cloud_deps[dep], 0.9, f"Dependency '{dep}' found")
    for path in paths:
        basename = os.path.basename(path)
        if basename == 'serverless.yml':
            content = file_contents.get(path, '')
            if 'aws' in content.lower():
                add_tech(cloud_services, 'AWS', 0.9, f"Found AWS in '{path}'")
        elif basename == 'vercel.json':
            add_tech(cloud_services, 'Vercel', 1.0, f"Found '{path}'")
        elif basename == 'netlify.toml':
            add_tech(cloud_services, 'Netlify', 1.0, f"Found '{path}'")
        elif basename == 'Procfile':
            add_tech(cloud_services, 'Heroku', 0.8, f"Found '{path}'")

    # Testing Detection
    test_deps = {
        'pytest': 'pytest', 'unittest': 'unittest', 'jest': 'jest',
        'mocha': 'mocha', 'vitest': 'vitest', 'cypress': 'cypress',
        'playwright': 'playwright', 'selenium': 'selenium', 'junit': 'junit',
        '@testing-library/react': 'testing-library', 'testing-library': 'testing-library'
    }
    for dep in deps:
        if dep in test_deps:
            add_tech(testing_frameworks, test_deps[dep], 0.9, f"Dependency '{dep}' found")

    # Auth Detection
    auth_deps = {
        'jsonwebtoken': 'JWT', 'pyjwt': 'JWT',
        'passport': 'OAuth', 'oauth': 'OAuth',
        'auth0': 'Auth0',
        'firebase-admin': 'Firebase Auth',
        '@clerk/clerk-react': 'Clerk', '@clerk/nextjs': 'Clerk',
        'next-auth': 'NextAuth'
    }
    for dep in deps:
        if dep in auth_deps:
            add_tech(auth_systems, auth_deps[dep], 0.9, f"Dependency '{dep}' found")

    # Message Queues Detection
    mq_deps = {
        'amqplib': 'RabbitMQ', 'pika': 'RabbitMQ',
        'kafka-node': 'Kafka', 'confluent-kafka': 'Kafka',
        'bull': 'Bull/BullMQ', 'bullmq': 'Bull/BullMQ',
        'celery': 'Celery'
    }
    for dep in deps:
        if dep in mq_deps:
            add_tech(message_queues, mq_deps[dep], 0.9, f"Dependency '{dep}' found")

    # Architecture & Monorepo Detection — every conclusion records WHY.
    architecture_evidence: List[str] = []
    is_monorepo = False
    pkg_json_count = sum(1 for p in paths if os.path.basename(p) == 'package.json')
    if pkg_json_count > 1:
        is_monorepo = True
        architecture_evidence.append(f"{pkg_json_count} package.json files found (workspace layout)")
    for p in paths:
        basename = os.path.basename(p)
        if basename in ('lerna.json', 'nx.json', 'turbo.json', 'pnpm-workspace.yaml'):
            is_monorepo = True
            architecture_evidence.append(f"Workspace config '{basename}' found")

    framework_names = {item["name"] for item in frameworks}
    backend_framework_present = any(
        item.get("category") == "backend_framework" or item["name"] in {
            "Express", "FastAPI", "Flask", "Django", "NestJS", "Spring Boot",
            "Gin", "Rails", "Laravel", "ASP.NET", "Actix-web", "Axum", "Tornado",
        }
        for item in frameworks
    )

    extension_manifests = [
        path for path, content in file_contents.items()
        if os.path.basename(path).lower() == 'manifest.json'
        and (_parse_json_safely(content).get('manifest_version'))
    ]

    serverless_markers = {'vercel.json', 'netlify.toml', 'serverless.yml', 'sam-template.yaml', 'template.yaml'}
    has_serverless = any(os.path.basename(p).lower() in serverless_markers for p in paths)
    if has_serverless:
        architecture_evidence.append("Serverless platform configuration file present")

    html_entries = [p for p in paths if os.path.basename(p).lower() in {'index.html', 'popup.html'}]
    frontend_dirs = any(
        part in {"components", "pages", "views", "screens"}
        for p in paths
        for part in p.replace("\\", "/").split("/")[:-1]
        if p.endswith((".jsx", ".tsx", ".vue", ".svelte"))
    )

    architecture_type = 'monolith'
    if extension_manifests:
        architecture_type = 'browser_extension'
        architecture_evidence.append(
            f"Browser extension manifest(s): {extension_manifests[0]}"
        )

    # Compute container counts once (used by several branches below).
    docker_compose_count = sum(1 for p in paths if os.path.basename(p) in ('docker-compose.yml', 'docker-compose.yaml'))
    dockerfile_count = sum(1 for p in paths if os.path.basename(p).lower() == 'dockerfile')

    if architecture_type == 'monolith':
        if is_monorepo:
            architecture_type = 'monorepo'
        elif has_serverless:
            architecture_type = 'serverless'
        elif docker_compose_count > 0 and dockerfile_count > 1:
            architecture_type = 'microservices'
            architecture_evidence.append(
                f"{dockerfile_count} Dockerfiles + docker-compose suggest multiple services"
            )
        elif any('kubernetes/' in p or 'k8s/' in p for p in paths):
            architecture_type = 'microservices'
            architecture_evidence.append("Kubernetes manifests present")
        elif 'setup.py' in paths_set and not any(p.endswith(('app.py', 'main.py', 'server.py')) for p in paths):
            architecture_type = 'library'
            architecture_evidence.append("setup.py without runnable entry scripts")
            if 'setup.py' in file_contents:
                if 'console_scripts' in file_contents['setup.py'] or '[project.scripts]' in file_contents.get('pyproject.toml', ''):
                    architecture_type = 'cli'
                    architecture_evidence.append("console_scripts entry points declared")
        elif 'cargo.toml' in {os.path.basename(p).lower() for p in paths} and 'src/main.rs' in paths_set:
            architecture_type = 'cli'
            architecture_evidence.append("Cargo project with src/main.rs binary target")
        elif 'package.json' in paths_set:
            if 'package.json' in file_contents:
                pkg_data = _parse_json_safely(file_contents['package.json'])
                if pkg_data.get('bin'):
                    architecture_type = 'cli'
                    architecture_evidence.append("'bin' field declared in package.json")
                elif pkg_data.get('main') and not any(p.endswith(('app.js', 'server.js', 'index.js')) for p in paths):
                    architecture_type = 'library'
                    architecture_evidence.append(f"'main' entry '{pkg_data.get('main')}' with no server entry file")
        if architecture_type == 'monolith':
            if extension_manifests == [] and html_entries and not backend_framework_present and frontend_dirs:
                architecture_type = 'frontend_application'
                architecture_evidence.append("HTML entries + UI components, no backend framework detected")
            elif backend_framework_present:
                architecture_evidence.append("Backend web framework dependency/import detected")
            if ml_frameworks and architecture_type == 'monolith' and not backend_framework_present:
                architecture_type = 'ml_pipeline'
                architecture_evidence.append("ML framework imports dominate; no serving framework")

    # Entry Point Detection
    entry_points = []
    entry_patterns = {
        'main.py', 'app.py', 'manage.py', 'wsgi.py', 'asgi.py', 'server.py', 'run.py', '__main__.py',
        'index.js', 'index.ts', 'app.js', 'app.ts', 'server.js', 'server.ts', 'main.js', 'main.ts',
        'main.go', 'main.rs'
    }
    for p in paths:
        basename = os.path.basename(p)
        if basename in entry_patterns:
            entry_points.append(p)
        elif basename.endswith('.java') and p in file_contents:
            if 'public static void main' in file_contents[p]:
                entry_points.append(p)

    return {
        "languages": languages,
        "frameworks": frameworks,
        "databases": databases,
        "build_systems": list(build_systems),
        "package_managers": list(package_managers),
        "ci_cd": ci_cd,
        "containerization": containerization,
        "cloud_services": cloud_services,
        "testing_frameworks": testing_frameworks,
        "auth_systems": auth_systems,
        "message_queues": message_queues,
        "ml_frameworks": ml_frameworks,
        "api_protocols": api_protocols,
        "runtime_platforms": runtime_platforms,
        "is_monorepo": is_monorepo,
        "architecture_type": architecture_type,
        "architecture_evidence": architecture_evidence,
        "entry_points": entry_points
    }
