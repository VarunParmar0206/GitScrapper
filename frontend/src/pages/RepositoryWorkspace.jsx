import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import {
  ArrowLeft,
  Bell,
  Bookmark,
  ChartNoAxesCombined,
  ChevronDown,
  Code2,
  Download,
  FileCode2,
  FolderGit2,
  FolderTree,
  LayoutDashboard,
  ListTree,
  Loader2,
  LogOut,
  Search,
  Settings,
  Sparkles,
} from "lucide-react";

import { useAuth } from "../context/auth-context";
import { useRepository } from "../context/repository-context";
import {
  analyzeCodeWithAI,
  getFileContent,
  getIndexedFiles,
  getRepositoryTree,
  getSymbols,
} from "../services/repositoryService";
import FileTree from "../components/repository/FileTree";
import IndexProgressBar from "../components/repository/IndexProgressBar";
import IntelligencePanel from "../components/repository/IntelligencePanel";
import DependencyGraph from "../components/repository/DependencyGraph";
import ChatPanel from "../components/repository/ChatPanel";

const LANGUAGE_META = {
  ".py": { name: "Python", color: "bg-emerald-500" },
  ".js": { name: "JavaScript", color: "bg-amber-400" },
  ".jsx": { name: "JavaScript", color: "bg-amber-400" },
  ".mjs": { name: "JavaScript", color: "bg-amber-400" },
  ".cjs": { name: "JavaScript", color: "bg-amber-400" },
  ".ts": { name: "TypeScript", color: "bg-blue-500" },
  ".tsx": { name: "TypeScript", color: "bg-blue-500" },
  ".java": { name: "Java", color: "bg-orange-500" },
  ".go": { name: "Go", color: "bg-cyan-500" },
  ".rs": { name: "Rust", color: "bg-orange-600" },
  ".cpp": { name: "C++", color: "bg-indigo-500" },
  ".c": { name: "C", color: "bg-slate-500" },
  ".cs": { name: "C#", color: "bg-violet-500" },
  ".php": { name: "PHP", color: "bg-indigo-400" },
  ".rb": { name: "Ruby", color: "bg-red-500" },
  ".html": { name: "HTML", color: "bg-orange-500" },
  ".css": { name: "CSS", color: "bg-sky-500" },
  ".scss": { name: "SCSS", color: "bg-pink-500" },
  ".vue": { name: "Vue", color: "bg-green-500" },
  ".svelte": { name: "Svelte", color: "bg-orange-500" },
  ".json": { name: "JSON", color: "bg-yellow-500" },
  ".md": { name: "Markdown", color: "bg-slate-500" },
};

const getFileExtension = (path = "") => {
  const fileName = path.split("/").pop() || "";
  const dotIndex = fileName.lastIndexOf(".");

  return dotIndex >= 0
    ? fileName.slice(dotIndex).toLowerCase()
    : "";
};

const getRepositoryUrl = (repository) => {
  return (
    repository?.html_url ||
    repository?.repo_url ||
    (repository?.full_name
      ? `https://github.com/${repository.full_name}`
      : "")
  );
};

const getRepositoryZipUrl = (repository) => {
  const repositoryUrl = getRepositoryUrl(repository);

  if (!repositoryUrl) {
    return "";
  }

  const branch = repository?.default_branch || "main";

  return `${repositoryUrl.replace(/\/$/, "")}/archive/refs/heads/${branch}.zip`;
};

const FILENAME_FORBIDDEN_CHARS = new Set([
  "<",
  ">",
  ":",
  '"',
  "/",
  "\\",
  "|",
  "?",
  "*",
]);

const safeFileName = (value = "file") =>
  Array.from(String(value))
    .map((ch) => {
      const code = ch.codePointAt(0);
      // Control characters (C0 range) are replaced just like the forbidden
      // punctuation, without embedding raw escapes in a regex literal.
      if (code <= 0x1f || FILENAME_FORBIDDEN_CHARS.has(ch)) {
        return "-";
      }
      return ch;
    })
    .join("");

const RepositoryWorkspace = () => {
  const location = useLocation();
  const navigate = useNavigate();

  const {
    logout,
    user,
    userInitials,
    userPlan,
  } = useAuth();

  const { repository: contextRepository } = useRepository();

  const locationState = location.state;

  // Navigation/context inputs are memoized so effect dependency arrays stay
  // referentially stable between renders.
  const repository = useMemo(
    () => locationState?.repository || contextRepository || null,
    [locationState, contextRepository]
  );
  const initialFiles = useMemo(
    () => locationState?.files || [],
    [locationState]
  );
  const repositoryId = repository?.id || null;

  const repositoryUrl = useMemo(
    () => getRepositoryUrl(repository),
    [repository]
  );

  const [files, setFiles] = useState(initialFiles);
  const [loadingTree, setLoadingTree] = useState(
    initialFiles.length === 0
  );
  const [treeError, setTreeError] = useState("");
  // Tracks which URL the currently displayed tree belongs to so "loading"
  // can be derived synchronously during render (no setState in effects).
  const [loadedTreeUrl, setLoadedTreeUrl] = useState(
    initialFiles.length > 0 ? repositoryUrl : null
  );

  // Indexed-files explorer state (Structure tab, "Index" view).
  const [treeViewMode, setTreeViewMode] = useState("tree");
  const [indexedFiles, setIndexedFiles] = useState([]);
  const [loadingIndexed, setLoadingIndexed] = useState(false);
  const [indexedListError, setIndexedListError] = useState("");
  const [symbolQuery, setSymbolQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [symbolResults, setSymbolResults] = useState([]);
  const [roleFilter, setRoleFilter] = useState("");
  // Tracks the last completed indexed-list request so the spinner can be
  // derived during render instead of being switched on inside an effect.
  const [loadedIndexedKey, setLoadedIndexedKey] = useState(null);

  const [selectedFile, setSelectedFile] = useState(null);
  const [fileContent, setFileContent] = useState("");
  const [fileBinaryUrl, setFileBinaryUrl] = useState("");
  const [fileMediaType, setFileMediaType] = useState("");
  const [loadingFile, setLoadingFile] = useState(false);
  const fileRequestRef = useRef(null);
  const [fileError, setFileError] = useState("");

  const [analyzingCode, setAnalyzingCode] = useState(false);
  const [aiError, setAiError] = useState("");

  const [activeTab, setActiveTab] = useState(
    locationState?.initialTab || "overview"
  );
  const [notice, setNotice] = useState("");

  // Derived loading/error signals (render-time): keep spinner and error
  // semantics identical to the previous effect-driven implementation
  // without any synchronous setState inside effects.
  // `loadingTree` can only resolve through a fetch, which requires a
  // repository URL; without one the error banner must take over instead
  // of spinning forever.
  const treeLoading =
    (loadingTree && Boolean(repositoryUrl)) ||
    Boolean(
      repository &&
        !initialFiles.length &&
        repositoryUrl &&
        loadedTreeUrl !== repositoryUrl &&
        !treeError
    );

  const treeLoadError =
    treeError ||
    (repository && !repositoryUrl
      ? "The repository URL is unavailable, so its file tree cannot be loaded."
      : "");

  const indexedRequestKey = `${repositoryId || ""}:${roleFilter || ""}`;

  const indexedLoading =
    loadingIndexed ||
    (treeViewMode === "index" &&
      Boolean(repositoryId) &&
      loadedIndexedKey !== indexedRequestKey);

  const languageStats = useMemo(() => {
    const counts = {};

    files.forEach((file) => {
      const extension = getFileExtension(file.path);
      const language = LANGUAGE_META[extension];

      if (!language) {
        return;
      }

      counts[language.name] = {
        name: language.name,
        count: (counts[language.name]?.count || 0) + 1,
        color: language.color,
      };
    });

    const totalRecognized = Object.values(counts).reduce(
      (sum, language) => sum + language.count,
      0
    );

    return Object.values(counts)
      .sort((a, b) => b.count - a.count)
      .map((language) => ({
        ...language,
        percentage: totalRecognized
          ? Number(
              ((language.count / totalRecognized) * 100).toFixed(1)
            )
          : 0,
      }));
  }, [files]);

  const topLevelDirectories = useMemo(() => {
    const directories = new Set();

    files.forEach((file) => {
      const [firstPart] = file.path.split("/");

      if (file.path.includes("/") && firstPart) {
        directories.add(firstPart);
      }
    });

    return Array.from(directories).sort();
  }, [files]);

  const displayName = user?.name?.trim() || "Developer";

  const handleLogout = () => {
    logout();
    navigate("/login", { replace: true });
  };

  const showComingSoon = (feature) => {
    setNotice(`${feature} is coming soon.`);
  };

  // Manual refresh handler (event context — may setState synchronously).
  const loadRepositoryTree = useCallback(async () => {
    if (!repositoryUrl) {
      return;
    }

    setLoadingTree(true);
    setTreeError("");

    try {
      const response = await getRepositoryTree(repositoryUrl);
      const tree = response?.tree || [];
      setFiles(tree.filter((item) => item.type === "blob"));
      setLoadedTreeUrl(repositoryUrl);
    } catch (error) {
      console.error("Failed to fetch repository tree:", error);

      setTreeError(
        error?.response?.data?.detail ||
          error?.message ||
          "Unable to load the repository file tree."
      );
      setLoadedTreeUrl(repositoryUrl);
    } finally {
      setLoadingTree(false);
    }
  }, [repositoryUrl]);

  useEffect(() => {
    if (!repository || !repositoryUrl || initialFiles.length > 0) {
      return;
    }

    let mounted = true;

    // Inline async wrapper: every setState happens after the awaited
    // request, keeping the effect body free of synchronous state updates.
    const fetchTree = async () => {
      try {
        const response = await getRepositoryTree(repositoryUrl);

        if (!mounted) return;

        const tree = response?.tree || [];
        setFiles(tree.filter((item) => item.type === "blob"));
        setLoadedTreeUrl(repositoryUrl);
        setTreeError("");
      } catch (error) {
        console.error("Failed to fetch repository tree:", error);

        if (!mounted) return;

        setTreeError(
          error?.response?.data?.detail ||
            error?.message ||
            "Unable to load the repository file tree."
        );
        // Terminal state: stops the derived spinner.
        setLoadedTreeUrl(repositoryUrl);
      } finally {
        // The boolean `loadingTree` state starts true when no files were
        // passed in; it MUST be cleared here or the spinner shows forever
        // even after a successful fetch.
        if (mounted) {
          setLoadingTree(false);
        }
      }
    };

    fetchTree();

    return () => {
      mounted = false;
    };
  }, [repository, repositoryUrl, initialFiles]);

  // Load indexed files whenever the Index view is opened or filters change.
  useEffect(() => {
    if (treeViewMode !== "index" || !repositoryId) {
      return;
    }

    let mounted = true;
    const requestKey = `${repositoryId}:${roleFilter || ""}`;

    const loadIndexedFiles = async () => {
      try {
        const data = await getIndexedFiles(repositoryId, {
          sort: "importance",
          limit: 300,
          role: roleFilter || undefined,
        });

        if (!mounted) return;

        setIndexedFiles(data.files || []);
        setIndexedListError("");
        setLoadedIndexedKey(requestKey);
      } catch (error) {
        if (!mounted) return;

        setIndexedListError(
          error?.response?.data?.detail ||
            "Unable to load the indexed file list."
        );
        // Terminal state: stops the derived spinner.
        setLoadedIndexedKey(requestKey);
      } finally {
        if (mounted) setLoadingIndexed(false);
      }
    };

    loadIndexedFiles();

    return () => {
      mounted = false;
    };
  }, [treeViewMode, repositoryId, roleFilter]);

  // Debounce the symbol search box.
  useEffect(() => {
    const timer = setTimeout(
      () => setDebouncedQuery(symbolQuery.trim()),
      350
    );
    return () => clearTimeout(timer);
  }, [symbolQuery]);

  useEffect(() => {
    if (!debouncedQuery || !repositoryId) {
      return;
    }

    let mounted = true;

    const searchSymbols = async () => {
      try {
        const data = await getSymbols(repositoryId, debouncedQuery);
        if (mounted) setSymbolResults(data.symbols || []);
      } catch {
        if (mounted) setSymbolResults([]);
      }
    };

    searchSymbols();

    return () => {
      mounted = false;
    };
  }, [debouncedQuery, repositoryId]);

  // Empty queries hide stored results without clearing them via an effect.
  const visibleSymbols =
    debouncedQuery && repositoryId ? symbolResults : [];

  const handleFileSelect = async (file) => {
    if (!repositoryUrl || !file?.path) {
      return;
    }

    // Cancel any in-flight file request: rapid clicking must never let an
    // older response overwrite the newer selection.
    if (fileRequestRef.current) {
      fileRequestRef.current.abort();
    }
    const controller = new AbortController();
    fileRequestRef.current = controller;

    setSelectedFile(file);
    setFileContent("");
    setFileBinaryUrl("");
    setFileMediaType("");
    setFileError("");
    setAiError("");
    setLoadingFile(true);

    try {
      const response = await getFileContent(
        repositoryUrl,
        file.path,
        { signal: controller.signal }
      );

      if (controller.signal.aborted) {
        return;
      }

      const fileData = response?.file || {};

      if (fileData.is_binary) {
        const mediaType =
          fileData.media_type || "application/octet-stream";

        setFileMediaType(mediaType);
        setFileBinaryUrl(
          `data:${mediaType};base64,${fileData.content_base64 || ""}`
        );
        return;
      }

      const content = fileData.content || "";

      setFileContent(content);

      if (!content) {
        setFileError("GitHub returned no file content.");
      }
    } catch (error) {
      console.error("Failed to fetch file:", error);

      if (
        controller.signal.aborted ||
        error?.code === "ERR_CANCELED" ||
        error?.name === "CanceledError" ||
        error?.name === "AbortError"
      ) {
        return;
      }

      setFileError(
        error?.response?.data?.detail ||
          error?.message ||
          "Unable to load file content."
      );
    } finally {
      if (fileRequestRef.current === controller) {
        fileRequestRef.current = null;
        setLoadingFile(false);
      }
    }
  };

  const handleAnalyzeCode = async () => {
    if (!selectedFile || !fileContent || analyzingCode) {
      return;
    }

    setAnalyzingCode(true);
    setAiError("");

    try {
      const response = await analyzeCodeWithAI(
        fileContent,
        selectedFile.path
      );

      const analysisResult = response?.analysis || null;

      if (!analysisResult) {
        throw new Error("AI returned an empty analysis.");
      }

      navigate("/analyses/file", {
        state: {
          repository,
          files,
          file: selectedFile,
          code: fileContent,
          analysis: analysisResult,
        },
      });
    } catch (error) {
      console.error("AI analysis failed:", error);

      setAiError(
        error?.response?.data?.detail ||
          error?.message ||
          "Unable to analyze this file with AI."
      );
    } finally {
      setAnalyzingCode(false);
    }
  };

  const downloadTextFile = (content, fileName) => {
    const blob = new Blob([content], {
      type: "text/plain;charset=utf-8",
    });

    const downloadUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");

    link.href = downloadUrl;
    link.download = safeFileName(fileName);

    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);

    URL.revokeObjectURL(downloadUrl);
  };

  const handleDownloadCurrentFile = () => {
    if (!selectedFile || loadingFile) {
      return;
    }

    if (fileBinaryUrl) {
      const link = document.createElement("a");

      link.href = fileBinaryUrl;
      link.download = safeFileName(
        selectedFile.path.split("/").pop() || "download"
      );

      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      return;
    }

    if (!fileContent) {
      return;
    }

    downloadTextFile(
      fileContent,
      selectedFile.path.split("/").pop() || "source-file.txt"
    );
  };

  const handleDownloadRepository = () => {
    const zipUrl = getRepositoryZipUrl(repository);

    if (!zipUrl) {
      setNotice("The repository ZIP download URL is unavailable.");
      return;
    }

    window.open(zipUrl, "_blank", "noopener,noreferrer");
  };

  const handleAskRepository = () => {
    setActiveTab("chat");
  };

  // Open a file by path from any intelligence surface (chat citations,
  // flows, graph nodes, important files). Falls back to constructing a
  // minimal file object when the path is not in the loaded GitHub tree.
  const handleOpenFileByPath = useCallback(
    async (path) => {
      if (!path) return;

      const known = files.find((file) => file.path === path);

      await handleFileSelect(
        known || { path, name: path.split("/").pop(), size: 0 }
      );
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [files, repositoryUrl]
  );

  if (!repository) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 p-6">
        <div className="max-w-md rounded-2xl border border-slate-200 bg-white p-8 text-center shadow-sm">
          <FolderGit2
            className="mx-auto text-purple-600"
            size={36}
          />

          <h1 className="mt-4 text-xl font-bold text-slate-900">
            No repository selected
          </h1>

          <p className="mt-2 text-sm leading-6 text-slate-500">
            Add a repository from the dashboard first, then open its
            workspace.
          </p>

          <button
            onClick={() => navigate("/dashboard")}
            className="mt-5 rounded-xl bg-purple-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-purple-700"
          >
            Back to Dashboard
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-[270px] border-r border-slate-200 bg-white lg:block">
        <div className="flex h-full flex-col p-5">
          <button
            onClick={() => navigate("/dashboard")}
            className="flex items-center gap-3 text-left"
          >
            <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-purple-50 text-purple-600">
              <ChartNoAxesCombined size={23} />
            </div>

            <div>
              <p className="text-lg font-bold text-slate-900">
                GitScrapper
              </p>

              <p className="text-xs text-slate-500">
                AI Code Intelligence
              </p>
            </div>
          </button>

          <nav className="mt-10 space-y-2">
            <button
              onClick={() => navigate("/dashboard")}
              className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 hover:bg-slate-50"
            >
              <LayoutDashboard size={19} />
              Dashboard
            </button>

            <button className="flex w-full items-center gap-3 rounded-xl bg-purple-50 px-4 py-3 text-sm font-semibold text-purple-600">
              <FolderGit2 size={19} />
              Workspace
            </button>

            <button
              onClick={handleAskRepository}
              className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 hover:bg-slate-50"
            >
              <Sparkles size={19} />
              Ask Repository
            </button>

            <button
              onClick={() => showComingSoon("Bookmarks")}
              className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 hover:bg-slate-50"
            >
              <Bookmark size={19} />
              Bookmarks
            </button>

            <button
              onClick={() => showComingSoon("Settings")}
              className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 hover:bg-slate-50"
            >
              <Settings size={19} />
              Settings
            </button>
          </nav>

          <div className="mt-auto">
            <div className="mb-6 rounded-2xl border border-purple-100 bg-purple-50 p-5 text-center">
              <p className="text-sm font-bold text-slate-900">
                {userPlan}
              </p>

              <p className="mt-2 text-xs leading-5 text-slate-500">
                Your repository workspace is ready for file browsing and
                focused code inspection.
              </p>
            </div>

            <button
              onClick={handleLogout}
              className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 hover:bg-red-50 hover:text-red-600"
            >
              <LogOut size={19} />
              Logout
            </button>
          </div>
        </div>
      </aside>

      <main className="min-h-screen lg:ml-[270px]">
        <header className="hidden h-[76px] items-center justify-end border-b border-slate-200 bg-white px-8 lg:flex">
          <div className="flex items-center gap-5">
            <button
              onClick={() => showComingSoon("Notifications")}
              className="rounded-xl p-2.5 text-slate-500 hover:bg-slate-50"
              aria-label="Notifications"
            >
              <Bell size={21} />
            </button>

            <div className="h-8 w-px bg-slate-200" />

            <button
              onClick={() => showComingSoon("Profile settings")}
              className="flex items-center gap-3 rounded-xl px-2 py-1.5 hover:bg-slate-50"
            >
              {user?.avatar ? (
                <img
                  src={user.avatar}
                  alt={displayName}
                  className="h-10 w-10 rounded-full object-cover"
                />
              ) : (
                <div className="flex h-10 w-10 items-center justify-center rounded-full bg-gradient-to-br from-purple-500 to-violet-700 text-sm font-bold text-white">
                  {userInitials}
                </div>
              )}

              <div className="text-left">
                <p className="text-sm font-semibold text-slate-900">
                  {displayName}
                </p>

                <p className="text-xs font-medium text-purple-600">
                  {userPlan}
                </p>
              </div>

              <ChevronDown
                size={17}
                className="text-slate-400"
              />
            </button>
          </div>
        </header>

        <div className="px-5 pb-12 pt-24 sm:px-8 lg:px-10 lg:pt-8">
          <button
            onClick={() => navigate("/dashboard")}
            className="mb-5 flex items-center gap-2 text-sm font-semibold text-slate-500 hover:text-purple-600"
          >
            <ArrowLeft size={16} />
            Back to Dashboard
          </button>

          {notice ? (
            <div className="mb-5 flex items-start justify-between gap-3 rounded-xl border border-purple-100 bg-purple-50 px-4 py-3 text-sm text-purple-700">
              <span>{notice}</span>

              <button
                onClick={() => setNotice("")}
                className="text-xs font-semibold text-purple-700 hover:text-purple-900"
              >
                Dismiss
              </button>
            </div>
          ) : null}

          <div className="mb-6 flex flex-col gap-4 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:flex-row sm:items-center sm:justify-between">
            <div className="min-w-0">
              <p className="text-xs font-semibold uppercase tracking-wider text-purple-600">
                Repository Workspace
              </p>

              <h1 className="mt-1 truncate text-2xl font-bold text-slate-950">
                {repository.full_name}
              </h1>

              <p className="mt-1 text-sm text-slate-500">
                {repository.description ||
                  "Explore the codebase and inspect files from the repository tree."}
              </p>
            </div>

            <div className="flex shrink-0 flex-wrap gap-2">
              <a
                href={repositoryUrl}
                target="_blank"
                rel="noreferrer"
                className="rounded-xl border border-slate-200 px-4 py-2.5 text-sm font-semibold text-slate-700 hover:bg-slate-50"
              >
                View on GitHub
              </a>

              <button
                onClick={handleDownloadRepository}
                className="inline-flex items-center gap-2 rounded-xl bg-purple-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-purple-700"
              >
                <Download size={16} />
                Download ZIP
              </button>
            </div>
          </div>

          <div className="mb-4 flex flex-wrap gap-2 rounded-xl border border-slate-200 bg-white p-2">
            {[
              {
                id: "overview",
                label: "Overview",
              },
              {
                id: "structure",
                label: "Structure",
              },
              {
                id: "metrics",
                label: "Metrics",
              },
              {
                id: "intelligence",
                label: "Intelligence",
              },
              {
                id: "graph",
                label: "Graph",
              },
              {
                id: "chat",
                label: "Chat",
              },
            ].map((tab) => (
              <button
                key={tab.id}
                onClick={() => setActiveTab(tab.id)}
                className={`rounded-lg px-3 py-2 text-xs font-semibold transition ${
                  activeTab === tab.id
                    ? "bg-purple-50 text-purple-700"
                    : "text-slate-500 hover:bg-slate-50 hover:text-slate-800"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          {activeTab === "overview" ? (
            <div className="mb-4 grid gap-4 sm:grid-cols-3">
              <div className="rounded-xl border border-slate-200 bg-white p-4">
                <p className="text-xs font-semibold uppercase tracking-wide text-slate-400">
                  Files
                </p>

                <p className="mt-2 text-2xl font-bold text-slate-900">
                  {files.length.toLocaleString()}
                </p>
              </div>

              <div className="rounded-xl border border-slate-200 bg-white p-4">
                <p className="text-xs font-semibold uppercase tracking-wide text-slate-400">
                  Main language
                </p>

                <p className="mt-2 text-lg font-bold text-slate-900">
                  {repository.language ||
                    languageStats[0]?.name ||
                    "Not detected"}
                </p>
              </div>

              <div className="rounded-xl border border-slate-200 bg-white p-4">
                <p className="text-xs font-semibold uppercase tracking-wide text-slate-400">
                  Repository index
                </p>

                <p className="mt-2 text-lg font-bold text-slate-900">
                  {repository?.index_status || "Preparing"}
                </p>
              </div>
            </div>
          ) : null}

          {activeTab === "overview" ? (
            <div className="mb-4">
              <IndexProgressBar repositoryId={repositoryId} />
            </div>
          ) : null}

          {activeTab === "structure" ? (
            <div className="mb-4 rounded-xl border border-slate-200 bg-white p-5">
              <div className="flex items-center gap-2">
                <FolderTree
                  size={18}
                  className="text-purple-600"
                />

                <h2 className="font-bold text-slate-900">
                  Top-level folders
                </h2>
              </div>

              {topLevelDirectories.length ? (
                <div className="mt-4 flex flex-wrap gap-2">
                  {topLevelDirectories.map((directory) => (
                    <span
                      key={directory}
                      className="rounded-lg bg-slate-100 px-3 py-1.5 text-xs font-semibold text-slate-700"
                    >
                      {directory}/
                    </span>
                  ))}
                </div>
              ) : (
                <p className="mt-3 text-sm text-slate-500">
                  This repository has no nested top-level folders in the
                  loaded tree.
                </p>
              )}
            </div>
          ) : null}

          {activeTab === "metrics" ? (
            <div className="mb-4 rounded-xl border border-slate-200 bg-white p-5">
              <h2 className="font-bold text-slate-900">
                Detected languages
              </h2>

              {languageStats.length ? (
                <div className="mt-4 space-y-3">
                  {languageStats.map((language) => (
                    <div key={language.name}>
                      <div className="mb-1 flex items-center justify-between text-xs">
                        <span className="font-medium text-slate-700">
                          {language.name}
                        </span>

                        <span className="text-slate-500">
                          {language.count} files Â· {language.percentage}%
                        </span>
                      </div>

                      <div className="h-2 overflow-hidden rounded-full bg-slate-100">
                        <div
                          className={`h-full rounded-full ${language.color}`}
                          style={{
                            width: `${language.percentage}%`,
                          }}
                        />
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="mt-3 text-sm text-slate-500">
                  No supported source extensions were detected in the loaded
                  tree.
                </p>
              )}
            </div>
          ) : null}

          {activeTab === "intelligence" ? (
            <section className="mb-4">
              <IntelligencePanel
                repositoryId={repositoryId}
                onSelectFile={handleOpenFileByPath}
              />
            </section>
          ) : null}

          {activeTab === "graph" ? (
            <section className="mb-4 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
              <DependencyGraph
                repositoryId={repositoryId}
                onOpenFile={handleOpenFileByPath}
              />
            </section>
          ) : null}

          {activeTab === "chat" ? (
            <section className="mb-4">
              <ChatPanel
                key={repositoryId || "none"}
                repositoryId={repositoryId}
                repoName={repository.full_name}
                onOpenFile={handleOpenFileByPath}
              />
            </section>
          ) : null}

          <section className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
            <div className="flex flex-col gap-3 border-b border-slate-200 px-5 py-4 sm:flex-row sm:items-center sm:justify-between">
              <div>
                <h2 className="text-lg font-bold">
                  Repository Structure
                </h2>

                <p className="mt-1 text-xs text-slate-500">
                  {treeLoading
                    ? "Loading repository file tree…"
                    : `${files.length.toLocaleString()} files · Select a file to inspect its source code.`}
                </p>
              </div>

              <div className="flex items-center gap-2">
                {selectedFile ? (
                  <span className="max-w-full truncate rounded-lg bg-slate-50 px-3 py-2 text-xs font-medium text-slate-600">
                    {selectedFile.path}
                  </span>
                ) : null}

                <button
                  onClick={loadRepositoryTree}
                  disabled={treeLoading}
                  className="rounded-lg border border-slate-200 px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-60"
                >
                  {treeLoading ? "Loading…" : "Refresh tree"}
                </button>
              </div>
            </div>

            {treeLoadError ? (
              <div className="border-b border-red-200 bg-red-50 p-4">
                <p className="text-sm text-red-700">{treeLoadError}</p>

                <button
                  onClick={loadRepositoryTree}
                  className="mt-3 rounded-lg bg-red-600 px-3 py-2 text-xs font-semibold text-white hover:bg-red-700"
                >
                  Retry loading files
                </button>
              </div>
            ) : null}

            <div className="grid h-[680px] min-h-0 grid-cols-1 lg:grid-cols-[320px_1fr]">
              <div className="min-h-0 overflow-y-auto border-b border-slate-200 lg:border-b-0 lg:border-r">
                <div className="p-3">
                  <div className="mb-2 flex items-center justify-between gap-2 px-2">
                    <p className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
                      Explorer
                    </p>

                    <div className="inline-flex rounded-md border border-slate-200 p-0.5">
                      {[
                        { id: "tree", label: "Tree", icon: FolderTree },
                        { id: "index", label: "Index", icon: ListTree },
                      ].map((option) => (
                        <button
                          key={option.id}
                          onClick={() => setTreeViewMode(option.id)}
                          className={`flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-semibold transition ${
                            treeViewMode === option.id
                              ? "bg-purple-50 text-purple-700"
                              : "text-slate-500 hover:text-slate-800"
                          }`}
                        >
                          <option.icon size={11} />
                          {option.label}
                        </button>
                      ))}
                    </div>
                  </div>

                  {treeViewMode === "index" ? (
                    <div className="space-y-2">
                      <div className="relative">
                        <Search
                          size={13}
                          className="absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400"
                        />
                        <input
                          value={symbolQuery}
                          onChange={(event) =>
                            setSymbolQuery(event.target.value)
                          }
                          placeholder="Search symbolsâ€¦"
                          className="w-full rounded-lg border border-slate-200 bg-white py-1.5 pl-8 pr-3 text-xs text-slate-800 placeholder:text-slate-400 focus:border-purple-400 focus:outline-none"
                        />
                      </div>

                      <select
                        value={roleFilter}
                        onChange={(event) => setRoleFilter(event.target.value)}
                        className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs capitalize text-slate-700 focus:border-purple-400 focus:outline-none"
                      >
                        <option value="">All roles</option>
                        {[
                          "entry_point",
                          "route",
                          "controller",
                          "service",
                          "model",
                          "middleware",
                          "component",
                          "config",
                          "documentation",
                          "util",
                          "source",
                        ].map((role) => (
                          <option key={role} value={role}>
                            {role.replace("_", " ")}
                          </option>
                        ))}
                      </select>

                      {indexedLoading ? (
                        <div className="flex items-center gap-2 rounded-xl bg-slate-50 p-4 text-sm text-slate-500">
                          <Loader2
                            size={16}
                            className="animate-spin text-purple-600"
                          />
                          Loading index…
                        </div>
                      ) : indexedListError ? (
                        <div className="rounded-xl bg-red-50 p-3 text-xs text-red-600">
                          {indexedListError}
                        </div>
                      ) : debouncedQuery ? (
                        visibleSymbols.length ? (
                          <div className="space-y-1">
                            {visibleSymbols.map((symbol) => (
                              <button
                                key={`${symbol.path}-${symbol.name}-${symbol.line_start}`}
                                onClick={() =>
                                  handleFileSelect({
                                    path: symbol.path,
                                    name: symbol.name,
                                    size: 0,
                                  })
                                }
                                className="block w-full rounded-lg border border-slate-100 bg-slate-50 px-2.5 py-1.5 text-left transition hover:border-purple-300"
                              >
                                <span className="flex items-center gap-1.5">
                                  <span className="rounded bg-purple-50 px-1 py-0.5 font-mono text-[9px] uppercase text-purple-600">
                                    {symbol.type}
                                  </span>
                                  <span className="truncate font-mono text-[11px] font-semibold text-slate-800">
                                    {symbol.name}
                                  </span>
                                </span>
                                <span className="mt-0.5 block truncate text-[10px] text-slate-500">
                                  {symbol.path}:{symbol.line_start}
                                </span>
                              </button>
                            ))}
                          </div>
                        ) : (
                          <div className="rounded-xl bg-slate-50 p-3 text-xs text-slate-500">
                            No symbols matched â€œ{debouncedQuery}â€.
                          </div>
                        )
                      ) : indexedFiles.length ? (
                        <div className="space-y-1">
                          {indexedFiles.map((file) => (
                            <button
                              key={file.path}
                              onClick={() => handleFileSelect(file)}
                              className={`block w-full rounded-lg border px-2.5 py-1.5 text-left transition ${
                                selectedFile?.path === file.path
                                  ? "border-purple-300 bg-purple-50/60"
                                  : "border-slate-100 bg-slate-50 hover:border-purple-300"
                              }`}
                            >
                              <span className="flex items-center justify-between gap-2">
                                <span className="truncate font-mono text-[11px] font-medium text-slate-800">
                                  {file.filename || file.path.split("/").pop()}
                                </span>
                                <span
                                  className="h-1.5 w-9 shrink-0 overflow-hidden rounded-full bg-slate-200"
                                  title={`Importance ${file.importance_score ?? 0}`}
                                >
                                  <span
                                    className="block h-full rounded-full bg-purple-500"
                                    style={{
                                      width: `${Math.round(
                                        Math.min(
                                          100,
                                          (file.importance_score || 0) * 100
                                        )
                                      )}%`,
                                    }}
                                  />
                                </span>
                              </span>
                              <span className="mt-0.5 flex items-center gap-1.5">
                                <span className="rounded bg-slate-200/70 px-1 py-0.5 text-[9px] uppercase tracking-wide text-slate-600">
                                  {(file.role || "source").replace("_", " ")}
                                </span>
                                <span className="truncate text-[10px] text-slate-400">
                                  {file.path}
                                </span>
                              </span>
                            </button>
                          ))}
                        </div>
                      ) : (
                        <div className="rounded-xl bg-slate-50 p-3 text-xs text-slate-500">
                          {repositoryId
                            ? "No indexed files yet â€” wait for indexing to finish."
                            : "Index this repository from the Overview tab first."}
                        </div>
                      )}
                    </div>
                  ) : treeLoading ? (
                    <div className="flex items-center gap-2 rounded-xl bg-slate-50 p-4 text-sm text-slate-500">
                      <Loader2
                        size={17}
                        className="animate-spin text-purple-600"
                      />
                      Loading file tree…
                    </div>
                  ) : files.length ? (
                    <FileTree
                      files={files}
                      onFileSelect={handleFileSelect}
                      selectedFile={selectedFile}
                    />
                  ) : (
                    <div className="rounded-xl bg-slate-50 p-4 text-sm text-slate-500">
                      No files were returned for this repository.
                    </div>
                  )}
                </div>
              </div>

              <div className="min-h-0 min-w-0 bg-slate-950">
                {!selectedFile ? (
                  <div className="flex h-full items-center justify-center p-8 text-center">
                    <div>
                      <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-slate-800 text-purple-400">
                        <Code2 size={26} />
                      </div>

                      <h3 className="mt-4 font-bold text-white">
                        Select a file
                      </h3>

                      <p className="mt-2 max-w-sm text-xs leading-5 text-slate-400">
                        Choose a file from the repository tree to inspect its
                        source code, download it, or run file-level AI
                        analysis.
                      </p>
                    </div>
                  </div>
                ) : (
                  <div className="flex h-full min-h-0 flex-col">
                    <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-slate-900 px-4 py-3">
                      <div className="flex min-w-0 items-center gap-2">
                        <FileCode2
                          size={16}
                          className="shrink-0 text-purple-400"
                        />

                        <span className="truncate text-xs font-semibold text-slate-200">
                          {selectedFile.path}
                        </span>
                      </div>

                      <div className="flex shrink-0 flex-wrap items-center gap-2">
                        <span className="hidden text-[10px] text-slate-500 sm:block">
                          {selectedFile.size
                            ? `${Number(
                                selectedFile.size
                              ).toLocaleString()} bytes`
                            : ""}
                        </span>

                        <button
                          onClick={handleDownloadCurrentFile}
                          disabled={(!fileContent && !fileBinaryUrl) || loadingFile}
                          className="inline-flex items-center gap-2 rounded-lg border border-slate-700 px-3 py-2 text-xs font-semibold text-slate-200 hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          <Download size={14} />
                          Download file
                        </button>

                        <button
                          onClick={handleAnalyzeCode}
                          disabled={
                            analyzingCode ||
                            loadingFile ||
                            !fileContent
                          }
                          className="inline-flex items-center gap-2 rounded-lg bg-purple-600 px-3 py-2 text-xs font-semibold text-white hover:bg-purple-700 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          {analyzingCode ? (
                            <Loader2
                              size={14}
                              className="animate-spin"
                            />
                          ) : (
                            <Sparkles size={14} />
                          )}

                          {analyzingCode
                            ? "Analyzing..."
                            : "Analyze file"}
                        </button>
                      </div>
                    </div>

                    {aiError ? (
                      <div className="border-b border-red-900 bg-red-950/40 px-4 py-3 text-sm text-red-300">
                        {aiError}
                      </div>
                    ) : null}

                    <div className="min-h-0 flex-1 overflow-auto">
                      {loadingFile ? (
                        <div className="flex h-full items-center justify-center">
                          <div className="text-center">
                            <div className="mx-auto h-7 w-7 animate-spin rounded-full border-2 border-slate-700 border-t-purple-500" />

                            <p className="mt-3 text-xs text-slate-400">
                              Loading source code...
                            </p>
                          </div>
                        </div>
                      ) : null}

                      {!loadingFile && fileError ? (
                        <div className="p-6">
                          <div className="rounded-xl border border-red-900 bg-red-950/40 p-4 text-sm text-red-300">
                            {fileError}
                          </div>
                        </div>
                      ) : null}

                      {!loadingFile &&
                      !fileError &&
                      fileBinaryUrl &&
                      fileMediaType.startsWith("image/") ? (
                        <div className="flex h-full items-center justify-center p-6">
                          <img
                            src={fileBinaryUrl}
                            alt={selectedFile.path}
                            className="max-h-full max-w-full rounded-lg border border-slate-800 object-contain"
                          />
                        </div>
                      ) : null}

                      {!loadingFile &&
                      !fileError &&
                      fileBinaryUrl &&
                      !fileMediaType.startsWith("image/") ? (
                        <div className="flex h-full items-center justify-center p-8 text-center">
                          <div>
                            <h3 className="text-sm font-semibold text-white">
                              Binary file
                            </h3>

                            <p className="mt-2 max-w-sm text-xs leading-5 text-slate-400">
                              {selectedFile.path} is not readable text (
                              {fileMediaType}). Download it to view the raw
                              contents.
                            </p>
                          </div>
                        </div>
                      ) : null}

                      {!loadingFile &&
                      !fileError &&
                      !fileBinaryUrl &&
                      fileContent ? (
                        <pre className="min-w-max p-5 text-[13px] leading-6 text-slate-300">
                          {fileContent.split("\n").map((line, index) => (
                            <div key={index} className="flex">
                              <span className="mr-5 inline-block w-10 select-none text-right text-slate-600">
                                {index + 1}
                              </span>

                              <code>{line || " "}</code>
                            </div>
                          ))}
                        </pre>
                      ) : null}

                      {!loadingFile &&
                      !fileError &&
                      !fileBinaryUrl &&
                      !fileContent ? (
                        <div className="flex h-full items-center justify-center p-8 text-center text-sm text-slate-400">
                          No readable source content was returned for this
                          file.
                        </div>
                      ) : null}
                    </div>
                  </div>
                )}
              </div>
            </div>
          </section>
        </div>
      </main>
    </div>
  );
};

export default RepositoryWorkspace;