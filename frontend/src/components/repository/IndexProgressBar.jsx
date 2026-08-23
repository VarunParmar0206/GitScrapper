import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Loader2,
  RefreshCw,
} from "lucide-react";

import { getIndexStatus, reindexRepository } from "../../services/repositoryService";

const TERMINAL_STATUSES = new Set(["ready", "failed", "not_started"]);
const POLL_INTERVAL = 2000;

const indexErrorMessage = (err) =>
  err?.response?.data?.detail || "Could not load index status.";

const IndexProgressBar = ({ repositoryId, onReady, compact = false }) => {
  const [index, setIndex] = useState(null);
  const [error, setError] = useState("");
  const [reindexing, setReindexing] = useState(false);
  const timerRef = useRef(null);
  const mountedRef = useRef(true);

  // Pure data access (no setState): safe to call from any wrapper.
  const requestIndexStatus = useCallback(async () => {
    const data = await getIndexStatus(repositoryId);
    return data.index || { status: "unknown" };
  }, [repositoryId]);

  // Thin setState wrapper shared by the polling timer and re-index handler.
  const refreshStatus = useCallback(async () => {
    try {
      const nextIndex = await requestIndexStatus();
      if (!mountedRef.current) return;
      setIndex(nextIndex);
      setError("");
    } catch (err) {
      if (!mountedRef.current) return;
      setError(indexErrorMessage(err));
    }
  }, [requestIndexStatus]);

  useEffect(() => {
    if (!repositoryId) return;

    mountedRef.current = true;

    // Initial status load. Every setState happens after the awaited
    // request, so the effect body never sets state synchronously.
    const loadInitialStatus = async () => {
      try {
        const nextIndex = await requestIndexStatus();
        if (!mountedRef.current) return;
        setIndex(nextIndex);
        setError("");
      } catch (err) {
        if (!mountedRef.current) return;
        setError(indexErrorMessage(err));
      }
    };

    loadInitialStatus();

    return () => {
      mountedRef.current = false;
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, [repositoryId, requestIndexStatus]);

  useEffect(() => {
    const status = index?.status;
    if (timerRef.current) clearTimeout(timerRef.current);

    if (status && !TERMINAL_STATUSES.has(status)) {
      timerRef.current = setTimeout(refreshStatus, POLL_INTERVAL);
    }

    if (status === "ready" && onReady) {
      onReady();
    }

    return () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, [index, refreshStatus, onReady]);

  const handleReindex = async () => {
    setReindexing(true);
    try {
      await reindexRepository(repositoryId, true);
      await refreshStatus();
    } catch (err) {
      setError(err.response?.data?.detail || "Re-index failed to start.");
    } finally {
      setReindexing(false);
    }
  };

  if (!repositoryId) {
    return null;
  }

  const status = index?.status || "loading";
  const progress = Math.min(100, Math.max(0, index?.progress ?? 0));
  const isWorking = ["queued", "indexing"].includes(status);
  const isReady = status === "ready";
  const isFailed = status === "failed";

  const barColor = isFailed
    ? "bg-red-500"
    : isReady
      ? "bg-emerald-500"
      : "bg-purple-600";

  if (compact && isReady) {
    return (
      <div className="flex items-center gap-2 text-xs text-emerald-600">
        <CheckCircle2 size={14} />
        <span>
          Indexed · {index?.file_count ?? 0} files ·{" "}
          {index?.symbol_count ?? 0} symbols
        </span>
      </div>
    );
  }

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="mb-2 flex items-center justify-between gap-3">
        <div className="flex items-center gap-2 text-sm font-medium text-slate-800">
          {isWorking && (
            <Loader2 size={16} className="animate-spin text-purple-600" />
          )}
          {isReady && <CheckCircle2 size={16} className="text-emerald-600" />}
          {isFailed && (
            <AlertTriangle size={16} className="text-red-500" />
          )}
          <span>
            {isWorking && "Indexing repository"}
            {isReady && "Index ready"}
            {isFailed && "Indexing failed"}
            {status === "loading" && "Checking index status…"}
          </span>
        </div>

        {(isFailed || isReady) && (
          <button
            onClick={handleReindex}
            disabled={reindexing}
            className="flex items-center gap-1.5 rounded-lg border border-slate-200 px-2.5 py-1 text-xs text-slate-600 transition hover:bg-slate-50 hover:text-slate-900 disabled:opacity-50"
          >
            <RefreshCw size={12} className={reindexing ? "animate-spin" : ""} />
            Re-index
          </button>
        )}
      </div>

      {isWorking && (
        <>
          <div className="h-2 w-full overflow-hidden rounded-full bg-slate-100">
            <div
              className={`h-full rounded-full transition-all duration-500 ${barColor}`}
              style={{ width: `${Math.max(4, progress)}%` }}
            />
          </div>
          <div className="mt-2 flex items-center justify-between text-xs text-slate-500">
            <span className="capitalize">
              {index?.phase || "working"}
              {index?.current_operation ? ` · ${index.current_operation}` : ""}
            </span>
            <span>{Math.round(progress)}%</span>
          </div>
        </>
      )}

      {isReady && (
        <div className="grid grid-cols-2 gap-2 text-xs text-slate-500 sm:grid-cols-4">
          <span>{index?.file_count ?? 0} files</span>
          <span>{index?.symbol_count ?? 0} symbols</span>
          <span>{index?.chunk_count ?? 0} chunks</span>
          <span>{index?.edge_count ?? 0} edges</span>
        </div>
      )}

      {isFailed && (
        <p className="mt-1 text-xs text-red-600">
          {index?.error || "Unknown indexing error."}
        </p>
      )}

      {error && !isFailed && (
        <p className="mt-1 text-xs text-amber-600">{error}</p>
      )}
    </div>
  );
};

export default IndexProgressBar;
