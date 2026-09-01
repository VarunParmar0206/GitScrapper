import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  FileSearch,
  Loader2,
  RefreshCw,
  Sparkles,
  XCircle,
} from "lucide-react";

import {
  analyzeRepositoryFile,
  getFileAnalysisState,
} from "../../services/repositoryService";

const POLL_INTERVAL = 2500;

const STATE_META = {
  available: {
    icon: CheckCircle2,
    label: "Analysis available",
    cls: "text-emerald-300",
    box: "border-emerald-800/60 bg-emerald-950/30",
  },
  running: {
    icon: Loader2,
    label: "Analyzing file…",
    cls: "text-purple-300",
    box: "border-purple-800/60 bg-purple-950/30",
    spin: true,
  },
  missing: {
    icon: FileSearch,
    label: "No analysis yet",
    cls: "text-slate-400",
    box: "border-slate-700/60 bg-slate-900/40",
  },
  failed: {
    icon: XCircle,
    label: "Analysis failed",
    cls: "text-red-300",
    box: "border-red-900/60 bg-red-950/30",
  },
  stale: {
    icon: AlertTriangle,
    label: "Analysis out of date",
    cls: "text-amber-300",
    box: "border-amber-900/60 bg-amber-950/30",
  },
};

/**
 * Localized per-file AI intelligence.
 *
 * States come from the backend's persisted, revision-aware contract
 * (available | running | missing | failed | stale) — never derived from
 * repository-global state. A failed or missing analysis here affects only
 * this panel; browsing and the rest of the workspace stay fully usable.
 */
const FileAnalysisPanel = ({
  repositoryId,
  path,
  hasContent,
  onViewFullReport,
}) => {
  const [state, setState] = useState(null);
  const [actionBusy, setActionBusy] = useState(false);
  const [error, setError] = useState("");
  const pollRef = useRef(null);

  useEffect(() => {
    // The parent remounts this panel per file (key prop), so state starts
    // fresh here; every setState happens after awaited requests.
    let cancelled = false;

    const run = async () => {
      try {
        const data = await getFileAnalysisState(repositoryId, path);
        if (!cancelled) {
          setState(data);
          setError("");
        }
        if (data?.state === "running" && !cancelled) {
          pollRef.current = setTimeout(run, POLL_INTERVAL);
        }
      } catch (err) {
        if (!cancelled && err?.response?.status !== 404) {
          setError(
            err?.response?.data?.detail ||
              "Could not load the analysis state for this file."
          );
        }
      }
    };

    run();

    return () => {
      cancelled = true;
      if (pollRef.current) clearTimeout(pollRef.current);
    };
  }, [repositoryId, path]);

  const handleAnalyze = async (force = false) => {
    if (!repositoryId || !path || actionBusy) return;

    setActionBusy(true);
    setError("");

    try {
      const result = await analyzeRepositoryFile(repositoryId, path, { force });

      // The enqueue response IS the new localized state.
      setState((previous) => ({ ...(previous || {}), ...result }));

      if (result.state === "running") {
        if (pollRef.current) clearTimeout(pollRef.current);
        const poll = async () => {
          try {
            const data = await getFileAnalysisState(repositoryId, path);
            setState(data);
            if (data?.state === "running") {
              pollRef.current = setTimeout(poll, POLL_INTERVAL);
            }
          } catch {
            // Transient polling errors are non-fatal.
          }
        };
        pollRef.current = setTimeout(poll, POLL_INTERVAL);
      }
    } catch (err) {
      setError(
        err?.response?.data?.detail ||
          err?.message ||
          "Unable to start the analysis."
      );
    } finally {
      setActionBusy(false);
    }
  };

  if (!repositoryId || !path) {
    return null;
  }

  const currentState = state?.state || null;
  const checking = !currentState && !error;
  const meta = currentState ? STATE_META[currentState] : null;
  const StateIcon = meta?.icon || Sparkles;
  const analysis = state?.analysis || null;

  const buttonLabel =
    currentState === "running"
      ? "Analyzing…"
      : currentState === "failed"
        ? "Retry analysis"
        : currentState === "stale"
          ? "Analyze current version"
          : currentState === "available"
            ? "Re-analyze"
            : "Analyze file";

  return (
    <div className="border-b border-slate-800 bg-slate-900/70 px-4 py-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Sparkles size={14} className="text-purple-400" />
          <span className="text-xs font-semibold text-slate-200">
            File intelligence
          </span>

          {meta ? (
            <span
              className={`flex items-center gap-1.5 rounded-lg border px-2 py-1 text-[11px] font-medium ${meta.box} ${meta.cls}`}
            >
              <StateIcon
                size={12}
                className={meta.spin ? "animate-spin" : ""}
              />
              {meta.label}
            </span>
          ) : checking ? (
            <span className="flex items-center gap-1.5 text-[11px] text-slate-500">
              <Loader2 size={12} className="animate-spin" />
              Checking…
            </span>
          ) : null}
        </div>

        {currentState !== "running" && (
          <button
            onClick={() =>
              handleAnalyze(currentState === "available")
            }
            disabled={actionBusy}
            title={
              hasContent
                ? ""
                : "Load the file first to enable AI analysis."
            }
            className="inline-flex items-center gap-1.5 rounded-lg bg-purple-600 px-3 py-1.5 text-[11px] font-semibold text-white transition hover:bg-purple-700 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {actionBusy ? (
              <Loader2 size={12} className="animate-spin" />
            ) : (
              <RefreshCw size={12} />
            )}
            {buttonLabel}
          </button>
        )}
      </div>

      {error ? (
        <p className="mt-2 text-[11px] text-red-400">{error}</p>
      ) : null}

      {currentState === "failed" && state?.error ? (
        <p className="mt-2 text-[11px] leading-4 text-red-300">
          {state.error}
        </p>
      ) : null}

      {currentState === "stale" ? (
        <p className="mt-2 text-[11px] leading-4 text-amber-300">
          {state?.reason ||
            "Stored analysis was generated from an older version of this file."}
        </p>
      ) : null}

      {currentState === "available" && analysis ? (
        <div className="mt-2 space-y-2">
          <p className="text-[11px] leading-5 text-slate-300">
            {analysis.overview?.summary ||
              analysis.code_explanation?.how_it_works ||
              "Analysis ready."}
          </p>
          {onViewFullReport ? (
            <button
              onClick={() => onViewFullReport(analysis)}
              className="text-[11px] font-semibold text-purple-400 transition hover:text-purple-300"
            >
              View full report →
            </button>
          ) : null}
        </div>
      ) : null}

      {currentState === "missing" && state?.reason ? (
        <p className="mt-2 text-[11px] leading-4 text-slate-500">
          {state.reason}
        </p>
      ) : null}
    </div>
  );
};

export default FileAnalysisPanel;
