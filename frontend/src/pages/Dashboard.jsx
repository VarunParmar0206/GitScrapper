import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  ArrowRight,
  Bell,
  Bookmark,
  ChartNoAxesCombined,
  ChevronDown,
  Code2,
  Crown,
  Folder,
  FolderGit2,
  LayoutDashboard,
  Lightbulb,
  Link as LinkIcon,
  LogOut,
  Menu,
  Settings,
  ShieldCheck,
  Sparkles,
  TrendingUp,
  X,
} from "lucide-react";

import { useAuth } from "../context/AuthContext";
import { useRepository } from "../context/RepositoryContext";
import {
  analyzeRepository,
  getRepositoryTree,
} from "../services/repositoryService";

const SESSION_REPOSITORIES_KEY = "gitScrapperRecentRepositories";

const LANGUAGE_META = {
  ".py": { name: "Python", color: "#5fbe78" },
  ".js": { name: "JavaScript", color: "#f5c451" },
  ".jsx": { name: "JavaScript", color: "#f5c451" },
  ".mjs": { name: "JavaScript", color: "#f5c451" },
  ".cjs": { name: "JavaScript", color: "#f5c451" },
  ".ts": { name: "TypeScript", color: "#4f83f1" },
  ".tsx": { name: "TypeScript", color: "#4f83f1" },
  ".java": { name: "Java", color: "#f97316" },
  ".go": { name: "Go", color: "#06b6d4" },
  ".rs": { name: "Rust", color: "#ea580c" },
  ".cpp": { name: "C++", color: "#6366f1" },
  ".c": { name: "C", color: "#64748b" },
  ".cs": { name: "C#", color: "#8b5cf6" },
  ".php": { name: "PHP", color: "#6366f1" },
  ".rb": { name: "Ruby", color: "#ef4444" },
  ".html": { name: "HTML", color: "#f97316" },
  ".css": { name: "CSS", color: "#38bdf8" },
  ".scss": { name: "SCSS", color: "#ec4899" },
  ".vue": { name: "Vue", color: "#22c55e" },
  ".svelte": { name: "Svelte", color: "#f97316" },
};

const getFileExtension = (path = "") => {
  const fileName = path.split("/").pop() || "";
  const dotIndex = fileName.lastIndexOf(".");

  return dotIndex >= 0
    ? fileName.slice(dotIndex).toLowerCase()
    : "";
};

const formatRelativeTime = (dateValue) => {
  if (!dateValue) {
    return "Just now";
  }

  const time = new Date(dateValue).getTime();

  if (Number.isNaN(time)) {
    return "Recently";
  }

  const differenceMs = Date.now() - time;
  const minutes = Math.max(1, Math.floor(differenceMs / 60000));

  if (minutes < 60) {
    return `${minutes}m ago`;
  }

  const hours = Math.floor(minutes / 60);

  if (hours < 24) {
    return `${hours}h ago`;
  }

  const days = Math.floor(hours / 24);

  return `${days}d ago`;
};

const readRecentRepositories = () => {
  try {
    const stored = sessionStorage.getItem(SESSION_REPOSITORIES_KEY);
    const parsed = stored ? JSON.parse(stored) : [];

    return Array.isArray(parsed) ? parsed : [];
  } catch {
    sessionStorage.removeItem(SESSION_REPOSITORIES_KEY);
    return [];
  }
};

const saveRecentRepository = (repository, fileCount) => {
  const current = readRecentRepositories();

  const nextItem = {
    ...repository,
    fileCount,
    openedAt: new Date().toISOString(),
  };

  const withoutDuplicate = current.filter(
    (item) => item.id !== repository.id
  );

  const next = [nextItem, ...withoutDuplicate].slice(0, 8);

  sessionStorage.setItem(
    SESSION_REPOSITORIES_KEY,
    JSON.stringify(next)
  );

  return next;
};

const buildLanguageData = (files) => {
  const counts = {};

  files.forEach((file) => {
    const extension = getFileExtension(file.path);
    const language = LANGUAGE_META[extension];

    if (!language) {
      return;
    }

    counts[language.name] = {
      name: language.name,
      color: language.color,
      count: (counts[language.name]?.count || 0) + 1,
    };
  });

  const total = Object.values(counts).reduce(
    (sum, item) => sum + item.count,
    0
  );

  if (!total) {
    return [];
  }

  return Object.values(counts)
    .sort((a, b) => b.count - a.count)
    .slice(0, 6)
    .map((item) => ({
      ...item,
      percentage: Number(((item.count / total) * 100).toFixed(1)),
    }));
};

const buildConicGradient = (languages) => {
  if (!languages.length) {
    return "conic-gradient(#e2e8f0 0deg 360deg)";
  }

  let currentDegrees = 0;

  const segments = languages.map((language) => {
    const nextDegrees =
      currentDegrees + (language.percentage / 100) * 360;

    const segment = `${language.color} ${currentDegrees}deg ${nextDegrees}deg`;
    currentDegrees = nextDegrees;

    return segment;
  });

  if (currentDegrees < 360) {
    segments.push(`#e2e8f0 ${currentDegrees}deg 360deg`);
  }

  return `conic-gradient(${segments.join(", ")})`;
};

const ComingSoonNotice = ({ message }) => (
  <div className="rounded-xl border border-purple-100 bg-purple-50 px-4 py-3 text-sm text-purple-700">
    {message}
  </div>
);

const Dashboard = () => {
  const navigate = useNavigate();
  const {
    logout,
    user,
    userInitials,
    userPlan,
  } = useAuth();

  const { selectRepository } = useRepository();

  const [repoUrl, setRepoUrl] = useState("");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [analyzing, setAnalyzing] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [repository, setRepository] = useState(null);
  const [files, setFiles] = useState([]);
  const [recentRepositories, setRecentRepositories] = useState(
    readRecentRepositories
  );

  useEffect(() => {
    setRecentRepositories(readRecentRepositories());
  }, []);

  const displayName = user?.name?.trim() || "Developer";
  const firstName = displayName.split(/\s+/)[0] || "Developer";

  const languages = useMemo(
    () => buildLanguageData(files),
    [files]
  );

  const languageGradient = useMemo(
    () => buildConicGradient(languages),
    [languages]
  );

  const stats = useMemo(
    () => [
      {
        title: "Repositories This Session",
        value: String(recentRepositories.length),
        icon: Folder,
        iconStyle: "bg-purple-100 text-purple-600",
      },
      {
        title: "Current Repository Files",
        value: repository ? files.length.toLocaleString() : "0",
        icon: Code2,
        iconStyle: "bg-blue-100 text-blue-600",
      },
      {
        title: "Current Repository Stars",
        value: repository
          ? Number(repository.stars || 0).toLocaleString()
          : "0",
        icon: TrendingUp,
        iconStyle: "bg-emerald-100 text-emerald-600",
      },
      {
        title: "Indexed Languages",
        value: String(languages.length),
        icon: Sparkles,
        iconStyle: "bg-violet-100 text-violet-600",
      },
    ],
    [files.length, languages.length, recentRepositories.length, repository]
  );

  const handleLogout = () => {
    logout();
    navigate("/login", { replace: true });
  };

  const handleComingSoon = (feature) => {
    setNotice(`${feature} is coming soon.`);
    setSidebarOpen(false);
  };

  const handleAnalyze = async (event) => {
    event.preventDefault();

    const url = repoUrl.trim();

    if (!url) {
      setError("Please enter a GitHub repository URL.");
      return;
    }

    setError("");
    setNotice("");
    setAnalyzing(true);
    setRepository(null);
    setFiles([]);

    try {
      const response = await analyzeRepository(url);
      const repositoryData = response.repository;

      const treeResponse = await getRepositoryTree(url);
      const tree = treeResponse.tree || [];
      const repositoryFiles = tree.filter(
        (item) => item.type === "blob"
      );

      setRepository(repositoryData);
      setFiles(repositoryFiles);
      selectRepository(repositoryData);
      setRecentRepositories(
        saveRecentRepository(
          repositoryData,
          repositoryFiles.length
        )
      );
      setRepoUrl("");
    } catch (requestError) {
      console.error("Repository analysis failed:", requestError);

      setError(
        requestError.response?.data?.detail ||
          requestError.message ||
          "Unable to analyze this repository."
      );
    } finally {
      setAnalyzing(false);
    }
  };

  const openRepositoryWorkspace = (targetRepository, targetFiles) => {
    if (!targetRepository) {
      return;
    }

    selectRepository(targetRepository);

    navigate("/repositories/workspace", {
      state: {
        repository: targetRepository,
        files: targetFiles || [],
      },
    });
  };

  const handleDetailedAnalysis = () => {
    if (!repository) {
      return;
    }

    sessionStorage.setItem(
      "gitScrapperRepoUrl",
      repository.html_url ||
        `https://github.com/${repository.full_name}`
    );

    navigate("/analyses/repository");
  };

  const closeSidebar = () => {
    setSidebarOpen(false);
  };

  return (
    <div className="min-h-screen bg-white text-slate-900">
      <div className="fixed left-0 right-0 top-0 z-40 flex h-16 items-center justify-between border-b border-slate-200 bg-white px-5 lg:hidden">
        <button
          onClick={() => navigate("/dashboard")}
          className="flex items-center gap-3"
        >
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-purple-50 text-purple-600">
            <ChartNoAxesCombined size={20} />
          </div>

          <span className="text-lg font-bold text-slate-900">
            GitScrapper
          </span>
        </button>

        <button
          onClick={() => setSidebarOpen((open) => !open)}
          className="rounded-lg p-2 text-slate-600 hover:bg-slate-100"
          aria-label="Toggle navigation"
        >
          {sidebarOpen ? <X size={22} /> : <Menu size={22} />}
        </button>
      </div>

      {sidebarOpen ? (
        <button
          aria-label="Close navigation"
          onClick={closeSidebar}
          className="fixed inset-0 z-40 bg-slate-950/25 lg:hidden"
        />
      ) : null}

      <aside
        className={`fixed inset-y-0 left-0 z-50 w-[270px] border-r border-slate-200 bg-white transition-transform duration-300 lg:translate-x-0 ${
          sidebarOpen ? "translate-x-0" : "-translate-x-full"
        }`}
      >
        <div className="flex h-full flex-col px-5 py-6">
          <button
            onClick={() => {
              navigate("/dashboard");
              closeSidebar();
            }}
            className="mb-10 flex items-center gap-3 px-1 text-left"
          >
            <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-purple-200 bg-purple-50 text-purple-600 shadow-sm">
              <ChartNoAxesCombined size={24} />
            </div>

            <div>
              <h1 className="text-xl font-bold tracking-tight text-slate-900">
                GitScrapper
              </h1>

              <p className="text-sm text-slate-500">
                AI Code Intelligence
              </p>
            </div>
          </button>

          <nav className="space-y-1.5">
            <button className="flex w-full items-center gap-3 rounded-xl bg-purple-50 px-4 py-3 text-sm font-semibold text-purple-600">
              <LayoutDashboard size={19} />
              Dashboard
            </button>

            <button
              onClick={() =>
                handleComingSoon("Repository library")
              }
              className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 transition hover:bg-slate-50 hover:text-slate-900"
            >
              <FolderGit2 size={19} />
              Repositories
            </button>

            <button
              onClick={() =>
                handleComingSoon("Analysis history")
              }
              className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 transition hover:bg-slate-50 hover:text-slate-900"
            >
              <ChartNoAxesCombined size={19} />
              Analyses
            </button>

            <button
              onClick={() =>
                handleComingSoon("Cross-repository insights")
              }
              className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 transition hover:bg-slate-50 hover:text-slate-900"
            >
              <Sparkles size={19} />
              Insights
            </button>

            <button
              onClick={() => handleComingSoon("Bookmarks")}
              className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 transition hover:bg-slate-50 hover:text-slate-900"
            >
              <Bookmark size={19} />
              Bookmarks
            </button>

            <button
              onClick={() => handleComingSoon("Settings")}
              className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 transition hover:bg-slate-50 hover:text-slate-900"
            >
              <Settings size={19} />
              Settings
            </button>
          </nav>

          <div className="mt-auto">
            <div className="mb-7 rounded-2xl border border-purple-100 bg-gradient-to-br from-purple-50 to-white p-5 text-center shadow-sm">
              <div className="mx-auto mb-3 flex h-11 w-11 items-center justify-center rounded-xl bg-white text-purple-600 shadow-sm">
                <Crown size={22} />
              </div>

              <h3 className="text-sm font-bold text-slate-900">
                {userPlan}
              </h3>

              <p className="mt-2 text-xs leading-5 text-slate-500">
                Repository indexing and question-driven code retrieval are
                available in your current workspace.
              </p>

              <button
                onClick={() =>
                  handleComingSoon("Plans and billing")
                }
                className="mt-4 flex w-full items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-purple-600 py-2.5 text-sm font-semibold text-white shadow-lg shadow-purple-200 transition hover:from-violet-700 hover:to-purple-700"
              >
                Plans coming soon
                <ArrowRight size={15} />
              </button>
            </div>

            <button
              onClick={handleLogout}
              className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 transition hover:bg-red-50 hover:text-red-600"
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
              onClick={() => handleComingSoon("Notifications")}
              className="rounded-xl p-2.5 text-slate-500 transition hover:bg-slate-50"
              aria-label="Notifications"
            >
              <Bell size={21} />
            </button>

            <div className="h-8 w-px bg-slate-200" />

            <button
              onClick={() => handleComingSoon("Profile settings")}
              className="flex items-center gap-3 rounded-xl px-2 py-1.5 transition hover:bg-slate-50"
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
                className="ml-1 text-slate-400"
              />
            </button>
          </div>
        </header>

        <div className="px-5 pb-10 pt-24 sm:px-8 lg:px-10 lg:pt-9">
          <div className="mb-7">
            <h1 className="text-3xl font-bold tracking-tight text-slate-950 sm:text-4xl">
              Welcome back, {firstName}!{" "}
              <span className="inline-block">👋</span>
            </h1>

            <p className="mt-2 text-sm text-slate-500 sm:text-base">
              Add a public GitHub repository, index its code, and retrieve
              grounded AI answers from relevant source files.
            </p>
          </div>

          {notice ? (
            <div className="mb-5">
              <ComingSoonNotice message={notice} />
            </div>
          ) : null}

          <section className="relative overflow-hidden rounded-2xl border border-slate-200 bg-white p-6 shadow-[0_12px_40px_rgba(15,23,42,0.05)] sm:p-7">
            <div className="relative z-10 max-w-[760px]">
              <div className="mb-5">
                <h2 className="text-lg font-bold text-slate-900 sm:text-xl">
                  Index a GitHub repository
                </h2>

                <p className="mt-1 text-sm text-slate-500">
                  GitScrapper scans the repository first, then uses
                  question-driven retrieval instead of sending the entire
                  codebase to AI.
                </p>
              </div>

              <form
                onSubmit={handleAnalyze}
                className="flex flex-col gap-3 sm:flex-row"
              >
                <div className="flex h-12 flex-1 items-center rounded-xl border border-slate-200 bg-white px-4 shadow-sm transition focus-within:border-purple-400 focus-within:ring-4 focus-within:ring-purple-100">
                  <LinkIcon
                    size={18}
                    className="mr-3 text-slate-400"
                  />

                  <input
                    type="url"
                    value={repoUrl}
                    onChange={(event) =>
                      setRepoUrl(event.target.value)
                    }
                    placeholder="https://github.com/username/repository"
                    className="w-full bg-transparent text-sm text-slate-800 outline-none placeholder:text-slate-400"
                    disabled={analyzing}
                  />
                </div>

                <button
                  type="submit"
                  disabled={analyzing}
                  className="flex h-12 items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-purple-600 px-6 text-sm font-semibold text-white shadow-lg shadow-purple-200 transition hover:from-violet-700 hover:to-purple-700 disabled:cursor-not-allowed disabled:opacity-70"
                >
                  {analyzing ? "Indexing..." : "Analyze Repository"}

                  {analyzing ? null : <ArrowRight size={17} />}
                </button>
              </form>

              {error ? (
                <div className="mt-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm font-medium text-red-600">
                  {error}
                </div>
              ) : null}

              <div className="mt-4 flex items-center gap-2 text-xs text-slate-500">
                <ShieldCheck
                  size={16}
                  className="text-slate-400"
                />

                <span>
                  Public repositories only. GitScrapper indexes relevant
                  source files and configuration, then retrieves evidence per
                  question.
                </span>
              </div>
            </div>

            <div className="pointer-events-none absolute -right-8 -top-8 hidden h-64 w-72 lg:block">
              <div className="absolute right-12 top-10 h-40 w-48 rotate-[-5deg] rounded-2xl border border-purple-100 bg-gradient-to-br from-purple-50 to-white shadow-xl shadow-purple-100/60">
                <div className="p-5">
                  <div className="mb-5 h-2 w-20 rounded-full bg-purple-200" />

                  <div className="flex items-end gap-3">
                    <div className="h-12 w-8 rounded-t-lg bg-purple-200" />
                    <div className="h-20 w-8 rounded-t-lg bg-purple-400" />
                    <div className="h-14 w-8 rounded-t-lg bg-purple-300" />
                    <div className="h-24 w-8 rounded-t-lg bg-purple-600" />
                  </div>
                </div>
              </div>

              <div className="absolute right-0 top-3 flex h-14 w-14 items-center justify-center rounded-2xl bg-purple-600 text-white shadow-xl shadow-purple-300">
                <Code2 size={25} />
              </div>
            </div>
          </section>

          {repository ? (
            <div className="mt-4 rounded-2xl border border-emerald-200 bg-emerald-50 p-4">
              <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
                <div className="min-w-0">
                  <p className="text-xs font-semibold text-emerald-600">
                    Repository added and indexing started
                  </p>

                  <h3 className="mt-1 truncate text-sm font-bold text-slate-900">
                    {repository.full_name}
                  </h3>

                  <p className="mt-1 text-xs text-slate-500">
                    {repository.language || "Language not detected"} ·{" "}
                    {Number(repository.stars || 0).toLocaleString()} stars ·{" "}
                    {Number(repository.forks || 0).toLocaleString()} forks ·{" "}
                    {files.length.toLocaleString()} files
                  </p>
                </div>

                <div className="flex shrink-0 flex-wrap gap-2">
                  <button
                    onClick={() =>
                      openRepositoryWorkspace(repository, files)
                    }
                    className="rounded-lg bg-purple-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-purple-700"
                  >
                    Open Repository
                    <ArrowRight
                      size={13}
                      className="ml-1 inline"
                    />
                  </button>

                  <button
                    onClick={handleDetailedAnalysis}
                    className="rounded-lg border border-purple-200 bg-white px-4 py-2 text-xs font-semibold text-purple-600 transition hover:bg-purple-50"
                  >
                    Legacy AI Report
                    <ArrowRight
                      size={13}
                      className="ml-1 inline"
                    />
                  </button>
                </div>
              </div>
            </div>
          ) : null}

          <section className="mt-6 grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {stats.map((stat) => {
              const Icon = stat.icon;

              return (
                <div
                  key={stat.title}
                  className="rounded-2xl border border-slate-200 bg-white p-5 shadow-[0_8px_30px_rgba(15,23,42,0.04)]"
                >
                  <div className="flex items-center gap-3">
                    <div
                      className={`flex h-11 w-11 items-center justify-center rounded-xl ${stat.iconStyle}`}
                    >
                      <Icon size={21} />
                    </div>

                    <div>
                      <p className="text-xs font-medium text-slate-500">
                        {stat.title}
                      </p>

                      <p className="mt-1 text-2xl font-bold text-slate-950">
                        {stat.value}
                      </p>
                    </div>
                  </div>

                  <p className="mt-3 text-xs text-slate-400">
                    Based on repositories analyzed in this browser session.
                  </p>
                </div>
              );
            })}
          </section>

          <section className="mt-6 grid grid-cols-1 gap-6 xl:grid-cols-[1.05fr_0.95fr]">
            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-[0_8px_30px_rgba(15,23,42,0.04)] sm:p-6">
              <div className="mb-4 flex items-center justify-between">
                <div>
                  <h2 className="text-lg font-bold text-slate-900">
                    Recent Repositories
                  </h2>

                  <p className="mt-1 text-xs text-slate-500">
                    Repositories added during this browser session.
                  </p>
                </div>
              </div>

              {recentRepositories.length ? (
                <div className="divide-y divide-slate-100">
                  {recentRepositories.map((repo) => (
                    <div
                      key={repo.id}
                      className="flex items-center gap-3 py-4 first:pt-2 last:pb-1"
                    >
                      <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-purple-50 text-purple-600">
                        <FolderGit2 size={20} />
                      </div>

                      <div className="min-w-0 flex-1">
                        <p className="truncate text-sm font-bold text-slate-900">
                          {repo.full_name}
                        </p>

                        <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-500">
                          <span>
                            {repo.language || "Unknown language"}
                          </span>
                          <span>•</span>
                          <span>
                            {Number(repo.fileCount || 0).toLocaleString()}{" "}
                            files
                          </span>
                          <span>•</span>
                          <span>
                            {formatRelativeTime(repo.openedAt)}
                          </span>
                        </div>
                      </div>

                      <button
                        onClick={() =>
                          openRepositoryWorkspace(repo, [])
                        }
                        className="hidden items-center gap-1 rounded-lg border border-slate-200 px-3 py-2 text-xs font-semibold text-slate-700 transition hover:border-purple-200 hover:bg-purple-50 hover:text-purple-600 sm:flex"
                      >
                        Open
                        <ArrowRight size={13} />
                      </button>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="rounded-xl bg-slate-50 p-5 text-sm text-slate-500">
                  No repositories have been added in this session yet. Paste a
                  public GitHub URL above to begin.
                </div>
              )}
            </div>

            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-[0_8px_30px_rgba(15,23,42,0.04)] sm:p-6">
              <div className="mb-5">
                <h2 className="text-lg font-bold text-slate-900">
                  Current Repository Languages
                </h2>

                <p className="mt-1 text-xs text-slate-500">
                  Calculated from the currently loaded repository tree.
                </p>
              </div>

              {languages.length ? (
                <>
                  <div className="flex flex-col items-center gap-7 md:flex-row">
                    <div
                      className="relative flex h-48 w-48 shrink-0 items-center justify-center rounded-full"
                      style={{
                        background: languageGradient,
                      }}
                    >
                      <div className="flex h-28 w-28 flex-col items-center justify-center rounded-full bg-white shadow-inner">
                        <span className="text-xs text-slate-400">
                          Total
                        </span>

                        <span className="mt-1 text-xl font-bold text-slate-900">
                          {files.length.toLocaleString()}
                        </span>

                        <span className="text-[10px] text-slate-400">
                          Files loaded
                        </span>
                      </div>
                    </div>

                    <div className="w-full space-y-3">
                      {languages.map((language) => (
                        <div
                          key={language.name}
                          className="flex items-center justify-between gap-3 text-sm"
                        >
                          <div className="flex items-center gap-2">
                            <span
                              className="h-2.5 w-2.5 rounded-full"
                              style={{
                                backgroundColor: language.color,
                              }}
                            />

                            <span className="text-slate-600">
                              {language.name}
                            </span>
                          </div>

                          <span className="font-medium text-slate-700">
                            {language.percentage}%
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>

                  <div className="mt-6 rounded-2xl border border-purple-100 bg-gradient-to-r from-purple-50 to-white p-4">
                    <div className="flex gap-3">
                      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-purple-100 text-purple-600">
                        <Lightbulb size={20} />
                      </div>

                      <div>
                        <p className="text-xs font-semibold text-purple-600">
                          Repository insight
                        </p>

                        <p className="mt-1 text-sm font-bold text-slate-900">
                          {languages[0].name} is the most common detected
                          language
                        </p>

                        <p className="mt-1 text-xs leading-5 text-slate-500">
                          It represents {languages[0].percentage}% of recognized
                          source files in the current repository tree.
                        </p>
                      </div>
                    </div>
                  </div>
                </>
              ) : (
                <div className="rounded-xl bg-slate-50 p-5 text-sm text-slate-500">
                  Analyze a repository to calculate real language usage from
                  its file tree.
                </div>
              )}
            </div>
          </section>
        </div>
      </main>
    </div>
  );
};

export default Dashboard;