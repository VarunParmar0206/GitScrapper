import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  CircleAlert,
  Clock3,
  FileCode2,
  FolderTree,
  Layers3,
  Loader2,
  Package,
  ServerCog,
  ShieldAlert,
  Sparkles,
  Workflow,
  XCircle,
} from "lucide-react";
import {
  getRepositoryAIAnalysis,
  startRepositoryAIAnalysis,
} from "../services/repositoryService";

const POLL_INTERVAL = 1500;

const isTerminalStatus = (status) => {
  return [
    "completed",
    "completed_with_errors",
    "failed",
  ].includes(status);
};

const Section = ({ icon: Icon, title, subtitle, children }) => (
  <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
    <div className="flex items-start gap-3">
      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-purple-50 text-purple-600">
        <Icon size={19} />
      </div>
      <div>
        <h2 className="text-lg font-bold text-slate-900">{title}</h2>
        {subtitle ? (
          <p className="mt-1 text-sm text-slate-500">{subtitle}</p>
        ) : null}
      </div>
    </div>

    <div className="mt-5">{children}</div>
  </section>
);

const EmptyState = ({ text }) => (
  <p className="text-sm leading-6 text-slate-500">
    {text || "No information available."}
  </p>
);

const StatusIcon = ({ status }) => {
  if (status === "completed") {
    return <CheckCircle2 size={18} className="text-emerald-600" />;
  }

  if (status === "failed") {
    return <XCircle size={18} className="text-red-500" />;
  }

  if (status === "running") {
    return <Loader2 size={18} className="animate-spin text-purple-600" />;
  }

  return <Clock3 size={18} className="text-slate-400" />;
};

const stageTextFallback = (status) =>
  (
    {
      preparing: "Preparing analysis batches…",
      waiting_for_ai: "Waiting for Groq token capacity…",
      sending_to_groq: "Sending to Groq…",
      completed: "Chunk completed.",
      failed: "Chunk failed.",
    }
  )[status] || "Working…";

const UnitCard = ({ unit }) => {
  const result = unit?.result || {};
  const completed = unit?.status === "completed";
  const running = unit?.status === "running";

  const issues = Array.isArray(result.issues) ? result.issues : [];
  const currentFile = unit?.current_file || null;
  const total = Number(unit?.subchunks_total || 0);
  const done = Number(unit?.subchunks_completed || 0);
  const subProgress = Number(unit?.subchunk_progress || 0);
  const chars = Number(unit?.current_chars || 0);
  const subStatus = unit?.subchunk_status || "queued";

  const fileLabel =
    currentFile?.split(" · part ")[0] || currentFile || null;

  const stageText = {
    preparing: "Preparing analysis batches…",
    waiting_for_ai: "Waiting for the next Groq token slot…",
    sending_to_groq: "Sending to Groq…",
    completed: "Chunk completed. Moving to the next chunk…",
    failed: "Chunk failed.",
  };

  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <StatusIcon status={unit?.status} />
            <h3 className="truncate font-semibold text-slate-900">
              {unit?.display_name || unit?.path || "Repository unit"}
            </h3>
          </div>

          <p className="mt-1 text-xs text-slate-400">
            {unit?.path || "Unknown path"}
          </p>
        </div>

        <span className="shrink-0 rounded-lg bg-slate-100 px-2.5 py-1 text-xs font-semibold capitalize text-slate-600">
          {unit?.status || "queued"}
        </span>
      </div>

      {running ? (
        <div className="mt-5 rounded-xl bg-purple-50 p-4">
          <div className="flex items-start justify-between gap-4">
            <div className="min-w-0">
              <p className="text-xs font-bold uppercase tracking-wide text-purple-500">
                Current
              </p>

              <p className="mt-1 truncate font-semibold text-slate-900">
                {fileLabel || "Preparing repository files"}
              </p>

              <p className="mt-1 text-sm text-slate-600">
                Chunk {Math.max(1, Number(unit?.current_subchunk || 1))} /{" "}
                {total || "…"}
                {chars ? ` · ~${chars.toLocaleString()} chars` : ""}
              </p>
            </div>

            <span className="shrink-0 rounded-lg bg-white px-2.5 py-1 text-xs font-semibold text-purple-700 shadow-sm">
              {stageText[subStatus] || "Working…"}
            </span>
          </div>

          <div className="mt-4 h-2 overflow-hidden rounded-full bg-white">
            <div
              className="h-full rounded-full bg-purple-600 transition-all duration-500"
              style={{
                width: `${Math.min(100, Math.max(0, subProgress))}%`,
              }}
            />
          </div>

          <div className="mt-2 flex items-center justify-between text-xs text-slate-500">
            <span>
              {done} / {total || "…"} chunks complete
            </span>

            <span>{Math.round(subProgress)}%</span>
          </div>

          <div className="mt-3 flex flex-wrap gap-2 text-xs">
            <span className="rounded-lg bg-white px-2.5 py-1 font-medium text-slate-600">
              Unit progress {Math.round(subProgress)}%
            </span>

            {unit?.last_completed_file ? (
              <span className="rounded-lg bg-emerald-50 px-2.5 py-1 font-medium text-emerald-700">
                Last completed: {unit.last_completed_file}
              </span>
            ) : null}
          </div>
        </div>
      ) : null}

      {unit?.status === "failed" ? (
        <div className="mt-4 rounded-xl bg-red-50 p-4 text-sm text-red-700">
          {unit?.error || "This unit failed to analyze."}
        </div>
      ) : null}

      {completed ? (
        <div className="mt-4 space-y-4">
          <p className="text-sm leading-6 text-slate-700">
            {result.summary ||
              result.unit_summary ||
              "Analysis completed."}
          </p>

          {unit?.files?.length || result.file_count || total || issues.length ? (
            <div className="grid gap-3 md:grid-cols-3">
              <div className="rounded-xl bg-slate-50 p-4">
                <p className="text-xs font-bold uppercase tracking-wide text-slate-400">
                  Files
                </p>

                <p className="mt-1 text-lg font-bold text-slate-900">
                  {unit?.files?.length ?? result.file_count ?? 0}
                </p>
              </div>

              <div className="rounded-xl bg-slate-50 p-4">
                <p className="text-xs font-bold uppercase tracking-wide text-slate-400">
                  Chunks
                </p>

                <p className="mt-1 text-lg font-bold text-slate-900">
                  {total || result.subchunks_total || 0}
                </p>
              </div>

              <div className="rounded-xl bg-slate-50 p-4">
                <p className="text-xs font-bold uppercase tracking-wide text-slate-400">
                  Issues
                </p>

                <p className="mt-1 text-lg font-bold text-slate-900">
                  {issues.length}
                </p>
              </div>
            </div>
          ) : null}

          {Array.isArray(result.important_points) &&
          result.important_points.length > 0 ? (
            <div>
              <p className="mb-2 text-xs font-bold uppercase tracking-wide text-slate-400">
                Important points
              </p>

              <div className="space-y-2">
                {result.important_points.slice(0, 6).map((item, index) => (
                  <div
                    key={index}
                    className="rounded-xl border border-slate-200 p-3 text-sm text-slate-600"
                  >
                    {typeof item === "string"
                      ? item
                      : item?.description ||
                        item?.name ||
                        JSON.stringify(item)}
                  </div>
                ))}
              </div>
            </div>
          ) : null}
        </div>
      ) : null}

      {!running && !completed && unit?.status !== "failed" ? (
        <div className="mt-4 flex items-center gap-2 text-sm text-slate-500">
          <Clock3 size={16} />
          Waiting for the next available AI slot…
        </div>
      ) : null}
    </div>
  );
};

const RepositoryAnalysis = () => {
  // Session bootstrap state is derived once from sessionStorage so the
  // mount effect never needs synchronous setState calls for the
  // missing-URL / recently-started branches.
  const [job, setJob] = useState(null);
  const [units, setUnits] = useState([]);
  const [analysis, setAnalysis] = useState(null);
  const [statistics, setStatistics] = useState(null);
  const [repoUrl] = useState(
    () => sessionStorage.getItem("gitScrapperRepoUrl") || ""
  );
  const [error, setError] = useState(() =>
    sessionStorage.getItem("gitScrapperRepoUrl")
      ? ""
      : "Repository information was not found."
  );
  const [starting, setStarting] = useState(() => {
    const stored = sessionStorage.getItem("gitScrapperRepoUrl");
    if (!stored) {
      return false;
    }

    // A start attempt recorded within the last 15s means another tab or a
    // remount already kicked this analysis off — do not treat it as loading.
    const existingLock = Number(
      sessionStorage.getItem(`gitScrapperAnalysisStart:${stored}`) || 0
    );
    return !(existingLock && Date.now() - existingLock < 15_000);
  });

  const pollRef = useRef(null);
  const isPollingRef = useRef(false);
  const isMountedRef = useRef(true);

  const repositoryName = useMemo(() => {
    return (
      repoUrl?.replace(/\/$/, "")?.split("/")?.slice(-2)?.join("/") ||
      "Repository"
    );
  }, [repoUrl]);

  const applyJob = useCallback((payload) => {
    if (!isMountedRef.current) {
      return;
    }

    const nextJob = payload?.job || null;

    setJob(nextJob);
    setUnits(payload?.units || []);
    // The API may embed the final report either inside the job document
    // (legacy contract) or at the payload top level.
    setAnalysis(nextJob?.analysis || payload?.analysis || null);
    setStatistics(nextJob?.statistics || payload?.statistics || null);
  }, []);

  const stopPolling = useCallback(() => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }

    isPollingRef.current = false;
  }, []);

  const pollJob = useCallback(
    async (jobId) => {
    if (!jobId || isPollingRef.current) {
      return;
    }

    isPollingRef.current = true;

    try {
      const payload = await getRepositoryAIAnalysis(jobId);

      applyJob(payload);

      const status = payload?.job?.status;

      if (isTerminalStatus(status)) {
        stopPolling();
      }
    } catch (pollError) {
      const statusCode = pollError?.response?.status;
      const detail = pollError?.response?.data?.detail || "";

      if (!isMountedRef.current) {
        return;
      }

      if (statusCode === 401) {
        stopPolling();

        setError(
          detail ||
            "Your login session expired while the analysis was running. Please log in again."
        );

        return;
      }

      console.error("Analysis polling failed:", pollError);

      setError(
        detail ||
          pollError?.message ||
          "Unable to refresh repository analysis progress."
      );
    } finally {
      isPollingRef.current = false;
    }
    },
    [applyJob, stopPolling]
  );

  const start = useCallback(
    async (url, { force = false } = {}) => {
    if (!url) {
      setError("Repository URL is missing.");
      setStarting(false);
      return;
    }

    try {
      stopPolling();

      if (isMountedRef.current) {
        setStarting(true);
        setError("");
        setJob(null);
        setUnits([]);
        setAnalysis(null);
        setStatistics(null);
      }

      const payload = await startRepositoryAIAnalysis(url, { force });

      applyJob(payload);

      const jobId = payload?.job?.job_id;

      if (!jobId) {
        throw new Error(
          "The backend did not return an analysis job ID."
        );
      }

      await pollJob(jobId);

      if (isMountedRef.current && !pollRef.current) {
        const currentStatus = payload?.job?.status;

        if (!isTerminalStatus(currentStatus)) {
          pollRef.current = setInterval(() => {
            pollJob(jobId);
          }, POLL_INTERVAL);
        }
      }
    } catch (startError) {
      console.error(
        "Repository analysis start failed:",
        startError
      );

      if (isMountedRef.current) {
        setError(
          startError?.response?.data?.detail ||
            startError?.message ||
            "Failed to start repository analysis."
        );
      }

      stopPolling();
    } finally {
      if (isMountedRef.current) {
        setStarting(false);
      }
    }
    },
    [applyJob, pollJob, stopPolling]
  );

  useEffect(() => {
    isMountedRef.current = true;

    const detach = () => {
      isMountedRef.current = false;
      stopPolling();
    };

    const storedRepoUrl = sessionStorage.getItem(
      "gitScrapperRepoUrl"
    );

    // Missing-URL and recently-started cases are handled by the lazy state
    // initializers above; the effect only detaches in those branches.
    if (!storedRepoUrl) {
      return detach;
    }

    const lockKey = `gitScrapperAnalysisStart:${storedRepoUrl}`;
    const existingLock = Number(
      sessionStorage.getItem(lockKey) || 0
    );
    const now = Date.now();

    if (existingLock && now - existingLock < 15_000) {
      return detach;
    }

    sessionStorage.setItem(lockKey, String(now));

    // Inline async boot: every setState runs after the awaited network
    // calls, so the effect body never updates state synchronously.
    const boot = async () => {
      try {
        const payload = await startRepositoryAIAnalysis(storedRepoUrl);

        applyJob(payload);

        const jobId = payload?.job?.job_id;

        if (!jobId) {
          throw new Error(
            "The backend did not return an analysis job ID."
          );
        }

        await pollJob(jobId);

        if (
          isMountedRef.current &&
          !pollRef.current &&
          !isTerminalStatus(payload?.job?.status)
        ) {
          pollRef.current = setInterval(() => {
            pollJob(jobId);
          }, POLL_INTERVAL);
        }
      } catch (bootError) {
        console.error(
          "Repository analysis start failed:",
          bootError
        );

        setError(
          bootError?.response?.data?.detail ||
            bootError?.message ||
            "Failed to start repository analysis."
        );

        stopPolling();
      } finally {
        sessionStorage.removeItem(lockKey);

        if (isMountedRef.current) {
          setStarting(false);
        }
      }
    };

    boot();

    return detach;
  }, [applyJob, pollJob, stopPolling]);

  const handleBack = () => {
    stopPolling();
    window.history.back();
  };

  const handleAskAI = () => {
    sessionStorage.setItem(
      "gitScrapperChatContext",
      JSON.stringify({
        type: "repository",
        repoUrl,
        analysis,
      })
    );

    window.location.href = "/chat";
  };

  const doneUnits = units.filter(
    (unit) => unit.status === "completed"
  ).length;

  const failedUnits = units.filter(
    (unit) => unit.status === "failed"
  ).length;

  const totalUnits = job?.total_units ?? units.length;

  const calculatedProgress = units.length
    ? units.reduce((sum, unit) => {
        if (
          unit?.status === "completed" ||
          unit?.status === "failed"
        ) {
          return sum + 100;
        }

        if (unit?.status === "running") {
          return sum + Number(unit?.subchunk_progress || 0);
        }

        return sum;
      }, 0) / units.length
    : Number(job?.progress ?? 0);

  const progress = Math.round(
    Math.min(100, Math.max(0, calculatedProgress))
  );

  const activeUnit =
    units.find((unit) => unit?.status === "running") || null;

  const completed =
    job?.status === "completed" ||
    job?.status === "completed_with_errors";

  const technologies = analysis?.technologies || [];
  const dependencies = analysis?.dependencies || [];
  const workflows = analysis?.workflows || [];
  const issues = analysis?.issues || [];
  const recommendations = analysis?.recommendations || [];

  // Truthful status mapping: job completion ≠ healthy analysis. The banner
  // must distinguish failed foundations, no-data, partial, and clean runs.
  const analysisStatus =
    job?.analysis_status || analysis?.quality?.status || null;

  const statusBanner = (() => {
    if (job?.status === "failed") {
      return {
        text: "Repository analysis failed",
        cls: "border-red-300 bg-red-50 text-red-800",
      };
    }
    if (analysisStatus === "failed") {
      return {
        text: "Analysis unavailable — repository indexing failed",
        cls: "border-red-300 bg-red-50 text-red-800",
      };
    }
    if (analysisStatus === "no_data") {
      return {
        text: "No analyzable source code was found in this repository",
        cls: "border-slate-300 bg-slate-100 text-slate-700",
      };
    }
    if (completed && analysisStatus === "partial") {
      return {
        text: "Completed with warnings — partial evidence coverage",
        cls: "border-amber-300 bg-amber-50 text-amber-800",
      };
    }
    if (completed) {
      return { text: "Repository analysis completed", cls: null };
    }
    return null;
  })();

  const jobStatusText = statusBanner?.text
    ? null
    : activeUnit?.display_name ||
      job?.phase ||
      "Preparing repository analysis…";

  return (
    <div className="min-h-screen bg-slate-50 px-4 py-6 sm:px-6 lg:px-8">
      <div className="mx-auto max-w-6xl">
        <div className="mb-6 flex flex-col gap-5 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <button
              onClick={handleBack}
              className="mb-4 inline-flex items-center gap-2 text-sm font-semibold text-slate-500 hover:text-purple-600"
            >
              <ArrowLeft size={17} />
              Back to Repository
            </button>

            <div className="flex items-center gap-3">
              <div className="flex h-12 w-12 items-center justify-center rounded-xl bg-purple-50 text-purple-600">
                <Sparkles size={22} />
              </div>

              <div>
                <p className="text-xs font-bold uppercase tracking-wider text-purple-600">
                  Repository AI Intelligence
                </p>

                <h1 className="mt-1 text-2xl font-bold text-slate-900">
                  Repository Analysis
                </h1>

                <p className="mt-1 text-sm text-slate-500">
                  {repositoryName}
                </p>
              </div>
            </div>
          </div>

          <button
            onClick={() => start(repoUrl, { force: true })}
            disabled={starting || !repoUrl}
            title="Reruns the AI interpretation stages against the cached index"
            className="inline-flex items-center justify-center gap-2 rounded-xl bg-purple-600 px-5 py-3 text-sm font-semibold text-white shadow-sm transition hover:bg-purple-700 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {starting ? (
              <Loader2 size={17} className="animate-spin" />
            ) : (
              <Sparkles size={17} />
            )}

            {starting ? "Starting…" : "Re-analyze"}
          </button>
        </div>

        {error ? (
          <div className="mb-6 rounded-2xl border border-red-200 bg-red-50 p-5 text-sm text-red-700">
            <div className="flex items-start gap-3">
              <CircleAlert
                className="mt-0.5 shrink-0"
                size={18}
              />

              <div>
                <p className="font-semibold">Analysis error</p>
                <p className="mt-1">{error}</p>

                {error.toLowerCase().includes("token") ? (
                  <button
                    onClick={() => {
                      window.location.href = "/login";
                    }}
                    className="mt-3 rounded-lg bg-red-600 px-3 py-2 text-xs font-semibold text-white hover:bg-red-700"
                  >
                    Go to Login
                  </button>
                ) : null}
              </div>
            </div>
          </div>
        ) : null}

        <div className="mb-6 rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
          <div className="flex flex-col gap-5 md:flex-row md:items-center md:justify-between">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                {job?.status === "running" ||
                job?.status === "queued" ? (
                  <Loader2
                    size={18}
                    className="animate-spin text-purple-600"
                  />
                ) : null}

                {completed && !statusBanner?.cls ? (
                  <CheckCircle2
                    size={18}
                    className="text-emerald-600"
                  />
                ) : null}

                {(job?.status === "failed" ||
                  analysisStatus === "failed") ? (
                  <XCircle
                    size={18}
                    className="text-red-500"
                  />
                ) : null}

                {completed &&
                statusBanner?.cls &&
                analysisStatus !== "failed" ? (
                  <AlertTriangle size={18} className="text-amber-500" />
                ) : null}

                <p className="font-semibold text-slate-900">
                  {jobStatusText || statusBanner.text}
                </p>
              </div>

              {statusBanner?.cls && (
                <div
                  className={`mt-3 rounded-xl border p-4 text-xs leading-5 ${statusBanner.cls}`}
                >
                  {analysisStatus === "partial" &&
                    "Some repository evidence was incomplete or AI stages degraded. Claims below are evidence-checked; unsupported sections were removed rather than guessed."}
                  {analysisStatus === "failed" &&
                    "The repository index failed, so no trustworthy analysis can be shown. Use Re-index, then Re-analyze."}
                  {analysisStatus === "no_data" &&
                    "No readable source/configuration files were found — there is nothing meaningful to analyze."}
                </div>
              )}

              {!completed && activeUnit ? (
                <div className="mt-3 rounded-xl bg-slate-50 p-4">
                  <p className="text-xs font-bold uppercase tracking-wide text-slate-400">
                    Current activity
                  </p>

                  <p className="mt-1 font-semibold text-slate-900">
                    {activeUnit.current_file?.split(" · part ")[0] ||
                      activeUnit.path ||
                      "Preparing files"}
                  </p>

                  <p className="mt-1 text-sm text-slate-600">
                    Chunk{" "}
                    {Math.max(
                      1,
                      Number(activeUnit.current_subchunk || 1)
                    )}{" "}
                    / {activeUnit.subchunks_total || "…"}
                    {activeUnit.current_chars
                      ? ` · ~${Number(
                          activeUnit.current_chars
                        ).toLocaleString()} chars`
                      : ""}
                  </p>

                  <p className="mt-1 text-xs font-medium text-purple-700">
                    {stageTextFallback(
                      activeUnit.subchunk_status
                    )}
                  </p>
                </div>
              ) : null}

              <p className="mt-3 text-sm text-slate-500">
                GitScrapper shows the active file and chunk while completed
                units remain visible as results arrive.
              </p>
            </div>

            <div className="min-w-[220px]">
              <div className="mb-2 flex items-center justify-between text-xs font-semibold text-slate-500">
                <span>
                  {doneUnits} / {totalUnits || 0} units complete
                </span>

                <span>{progress}%</span>
              </div>

              <div className="h-2 overflow-hidden rounded-full bg-slate-100">
                <div
                  className="h-full rounded-full bg-purple-600 transition-all"
                  style={{
                    width: `${Math.min(
                      100,
                      Math.max(0, progress)
                    )}%`,
                  }}
                />
              </div>

              {failedUnits > 0 ? (
                <p className="mt-2 text-xs text-red-500">
                  {failedUnits} unit
                  {failedUnits === 1 ? "" : "s"} failed. The remaining
                  analysis can still complete.
                </p>
              ) : null}
            </div>
          </div>
        </div>

        <Section
          icon={FolderTree}
          title="Live Unit Analysis"
          subtitle="Completed folders and logical chunks appear here while remaining work continues in the background."
        >
          {units.length ? (
            <div className="space-y-4">
              {units.map((unit) => (
                <UnitCard
                  key={unit.unit_id || unit._id || unit.path}
                  unit={unit}
                />
              ))}
            </div>
          ) : (
            <div className="rounded-xl bg-slate-50 p-5 text-sm text-slate-500">
              Preparing repository units…
            </div>
          )}
        </Section>

        {completed && statistics ? (
          <div className="mt-6 space-y-4">
            {job?.analysis_status === "partial" && (
              <div className="rounded-2xl border border-amber-300 bg-amber-50 p-4 text-xs leading-5 text-amber-800">
                <p className="font-semibold">PARTIAL ANALYSIS</p>
                <p>
                  Some repository evidence was incomplete when this report was
                  generated. Claims below are evidence-checked; sections without
                  support were removed rather than guessed.
                </p>
              </div>
            )}
            <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
              {[
                ["Files", statistics.total_files ?? 0],
                ["Modules", statistics.logical_units ?? totalUnits],
                [
                  "Languages",
                  Object.keys(statistics.languages || {}).length,
                ],
                [
                  "Backend APIs",
                  statistics.backend_routes_detected ?? 0,
                ],
              ].map(([label, value]) => (
                <div
                  key={label}
                  className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm"
                >
                  <p className="text-xs font-semibold uppercase tracking-wide text-slate-400">
                    {label}
                  </p>

                  <p className="mt-2 text-2xl font-bold text-slate-900">
                    {value}
                  </p>
                </div>
              ))}
            </div>
          </div>
        ) : null}

        {completed && analysis ? (
          <div className="mt-6 space-y-6">
            <Section
              icon={Sparkles}
              title="Project Overview"
              subtitle="Final repository-level synthesis after the unit analyses complete."
            >
              <div className="grid gap-4 md:grid-cols-2">
                <div className="rounded-xl bg-slate-50 p-5 md:col-span-2">
                  <p className="text-xs font-bold uppercase tracking-wide text-slate-400">
                    What is this project?
                  </p>

                  <p className="mt-2 text-sm leading-7 text-slate-700">
                    {analysis?.overview?.what_is_this_project ||
                      "No overview available."}
                  </p>
                </div>

                <div className="rounded-xl border border-slate-200 p-5">
                  <p className="text-xs font-bold uppercase tracking-wide text-slate-400">
                    Purpose
                  </p>

                  <p className="mt-2 text-sm leading-6 text-slate-600">
                    {analysis?.overview?.purpose || "Not determined."}
                  </p>
                </div>

                <div className="rounded-xl border border-slate-200 p-5">
                  <p className="text-xs font-bold uppercase tracking-wide text-slate-400">
                    Project Type
                  </p>

                  <p className="mt-2 text-sm font-semibold text-slate-800">
                    {analysis?.overview?.project_type || "Not determined."}
                  </p>
                </div>
              </div>
            </Section>

            <Section
              icon={Layers3}
              title="Architecture"
              subtitle="How major parts of the repository fit together."
            >
              <div className="grid gap-4 md:grid-cols-2">
                {[
                  ["Frontend", analysis?.architecture?.frontend],
                  ["Backend", analysis?.architecture?.backend],
                  ["Database", analysis?.architecture?.database],
                  [
                    "Authentication",
                    analysis?.architecture?.authentication,
                  ],
                ].map(([title, value]) => (
                  <div
                    key={title}
                    className="rounded-xl border border-slate-200 p-5"
                  >
                    <p className="text-xs font-bold uppercase tracking-wide text-slate-400">
                      {title}
                    </p>

                    <p className="mt-2 text-sm leading-6 text-slate-600">
                      {value ||
                        "Not determined from the available evidence."}
                    </p>
                  </div>
                ))}
              </div>

              {analysis?.architecture?.summary ? (
                <div className="mt-4 rounded-xl bg-slate-50 p-5 text-sm leading-7 text-slate-700">
                  {analysis.architecture.summary}
                </div>
              ) : null}
            </Section>

            <Section icon={Package} title="Technologies & Dependencies">
              <div className="grid gap-5 md:grid-cols-2">
                <div>
                  <p className="mb-2 text-xs font-bold uppercase tracking-wide text-slate-400">
                    Technologies
                  </p>

                  <div className="flex flex-wrap gap-2">
                    {technologies.length ? (
                      technologies.map((item, index) => (
                        <span
                          key={index}
                          className="rounded-lg bg-slate-100 px-3 py-1.5 text-xs font-semibold text-slate-700"
                        >
                          {typeof item === "string"
                            ? item
                            : item?.name || JSON.stringify(item)}
                        </span>
                      ))
                    ) : (
                      <EmptyState text="No technologies detected." />
                    )}
                  </div>
                </div>

                <div>
                  <p className="mb-2 text-xs font-bold uppercase tracking-wide text-slate-400">
                    Dependencies
                  </p>

                  <div className="flex flex-wrap gap-2">
                    {dependencies.length ? (
                      dependencies.map((item, index) => (
                        <span
                          key={index}
                          className="rounded-lg bg-slate-100 px-3 py-1.5 text-xs font-semibold text-slate-700"
                        >
                          {typeof item === "string"
                            ? item
                            : item?.name || JSON.stringify(item)}
                        </span>
                      ))
                    ) : (
                      <EmptyState text="No dependencies detected." />
                    )}
                  </div>
                </div>
              </div>
            </Section>

            <Section
              icon={ServerCog}
              title="Backend APIs"
              subtitle="Deterministic routes preserved from repository code."
            >
              {Array.isArray(analysis?.backend_apis) &&
              analysis.backend_apis.length ? (
                <div className="space-y-3">
                  {analysis.backend_apis.map((api, index) => (
                    <div
                      key={index}
                      className="rounded-xl border border-slate-200 p-4"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="rounded-lg bg-purple-50 px-2.5 py-1 font-mono text-xs font-bold text-purple-700">
                          {api.method}
                        </span>

                        <span className="font-mono text-sm text-slate-700">
                          {api.path}
                        </span>
                      </div>

                      <p className="mt-2 text-sm text-slate-600">
                        {api.purpose}
                      </p>

                      <p className="mt-2 text-xs text-slate-400">
                        {api.file}
                      </p>
                    </div>
                  ))}
                </div>
              ) : (
                <EmptyState text="No backend APIs were detected." />
              )}
            </Section>

            <Section
              icon={Workflow}
              title="Important Workflows"
              subtitle="Cross-unit workflows supported by collected evidence."
            >
              {workflows.length ? (
                <div className="space-y-4">
                  {workflows.map((workflow, index) => (
                    <div
                      key={index}
                      className="rounded-xl border border-slate-200 p-5"
                    >
                      <h3 className="font-semibold text-slate-900">
                        {workflow?.name || `Workflow ${index + 1}`}
                      </h3>

                      {workflow?.description ? (
                        <p className="mt-2 text-sm leading-6 text-slate-600">
                          {workflow.description}
                        </p>
                      ) : null}

                      {Array.isArray(workflow?.steps) &&
                      workflow.steps.length ? (
                        <ol className="mt-4 space-y-2">
                          {workflow.steps.map((step, stepIndex) => (
                            <li
                              key={stepIndex}
                              className="flex gap-3 text-sm text-slate-600"
                            >
                              <span className="font-bold text-purple-600">
                                {stepIndex + 1}.
                              </span>

                              <span>
                                {typeof step === "string"
                                  ? step
                                  : step?.description ||
                                    JSON.stringify(step)}
                              </span>
                            </li>
                          ))}
                        </ol>
                      ) : null}
                    </div>
                  ))}
                </div>
              ) : (
                <EmptyState text="No major workflows could be determined." />
              )}
            </Section>

            <Section
              icon={ShieldAlert}
              title="Issues & Security"
              subtitle="Only issues supported by collected repository evidence are shown."
            >
              {issues.length ? (
                <div className="space-y-3">
                  {issues.map((issue, index) => {
                    const severity = issue?.severity || "low";

                    const badge =
                      severity === "critical"
                        ? "bg-red-100 text-red-700"
                        : severity === "high"
                          ? "bg-orange-100 text-orange-700"
                          : severity === "medium"
                            ? "bg-yellow-100 text-yellow-700"
                            : "bg-slate-100 text-slate-600";

                    return (
                      <div
                        key={index}
                        className="rounded-xl border border-slate-200 p-5"
                      >
                        <div className="flex items-center gap-2">
                          <span
                            className={`rounded-lg px-2.5 py-1 text-xs font-bold uppercase ${badge}`}
                          >
                            {severity}
                          </span>

                          <h3 className="font-semibold text-slate-900">
                            {issue?.title || "Issue"}
                          </h3>
                        </div>

                        <p className="mt-2 text-sm leading-6 text-slate-600">
                          {issue?.description || JSON.stringify(issue)}
                        </p>

                        {issue?.location ? (
                          <p className="mt-3 font-mono text-xs text-slate-400">
                            {issue.location}
                          </p>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              ) : (
                (() => {
                  const issuesStatus =
                    analysis?.quality?.issues_status ||
                    (analysisStatus === "failed"
                      ? "no_evidence"
                      : analysisStatus === "partial"
                        ? "incomplete"
                        : "complete");

                  if (issuesStatus === "no_evidence") {
                    return (
                      <div className="rounded-xl border border-slate-300 bg-slate-100 p-5 text-sm font-medium text-slate-700">
                        No analyzable evidence available — issue assessment
                        was not performed.
                      </div>
                    );
                  }
                  if (issuesStatus === "incomplete") {
                    return (
                      <div className="rounded-xl border border-amber-300 bg-amber-50 p-5 text-sm font-semibold text-amber-800">
                        Issue assessment incomplete — indexing/evidence
                        collection had failures, so this list may be missing
                        findings.
                      </div>
                    );
                  }
                  return (
                    <div className="rounded-xl bg-emerald-50 p-5 text-sm font-semibold text-emerald-700">
                      No issues detected from the analyzed repository
                      evidence.
                    </div>
                  );
                })()
              )}
            </Section>

            <Section
              icon={FileCode2}
              title="Developer Recommendations"
            >
              {recommendations.length ? (
                <div className="space-y-3">
                  {recommendations.map((recommendation, index) => (
                    <div
                      key={index}
                      className="rounded-xl border border-slate-200 p-5"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="rounded-lg bg-purple-50 px-2.5 py-1 text-xs font-bold uppercase text-purple-700">
                          {recommendation?.priority || "low"}
                        </span>

                        <p className="font-semibold text-slate-900">
                          {recommendation?.recommendation ||
                            JSON.stringify(recommendation)}
                        </p>
                      </div>

                      {recommendation?.reason ? (
                        <p className="mt-2 text-sm leading-6 text-slate-600">
                          {recommendation.reason}
                        </p>
                      ) : null}
                    </div>
                  ))}
                </div>
              ) : (
                <EmptyState text="No recommendations were generated." />
              )}
            </Section>

            <section className="rounded-2xl border border-purple-200 bg-gradient-to-r from-purple-50 to-white p-6 shadow-sm">
              <div className="flex flex-col gap-5 sm:flex-row sm:items-center sm:justify-between">
                <div>
                  <div className="flex items-center gap-2">
                    <Sparkles
                      size={19}
                      className="text-purple-600"
                    />

                    <h2 className="text-lg font-bold text-slate-900">
                      Want to understand this repository deeper?
                    </h2>
                  </div>

                  <p className="mt-2 max-w-2xl text-sm leading-6 text-slate-600">
                    Ask AI about architecture, APIs, dependencies, workflows,
                    specific files, or possible code changes.
                  </p>
                </div>

                <button
                  onClick={handleAskAI}
                  className="inline-flex shrink-0 items-center justify-center gap-2 rounded-xl bg-purple-600 px-6 py-3 text-sm font-semibold text-white shadow-sm hover:bg-purple-700"
                >
                  <Sparkles size={17} />
                  Ask AI
                </button>
              </div>
            </section>
          </div>
        ) : null}
      </div>
    </div>
  );
};

export default RepositoryAnalysis;