import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Boxes,
  ChevronDown,
  Database,
  FileCode2,
  Globe,
  Layers,
  Loader2,
  Network,
  RefreshCw,
  Server,
  ShieldCheck,
  Sparkles,
} from "lucide-react";

import {
  getIntelligence,
  getRepositoryAIAnalysis,
  startRepositoryAIAnalysis,
} from "../../services/repositoryService";
import FlowChain from "./FlowChain";

const JOB_POLL_INTERVAL = 2500;
const TERMINAL_JOB_STATUSES = new Set(["completed", "failed"]);

const AiAnalysisCard = ({ data, onRefreshed }) => {
  const repository = data?.repository || {};
  const repoUrl =
    repository.html_url ||
    (repository.full_name
      ? `https://github.com/${repository.full_name}`
      : "");

  const [job, setJob] = useState(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState("");
  const pollRef = useRef(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (pollRef.current) clearTimeout(pollRef.current);
    };
  }, []);

  const stopPolling = () => {
    if (pollRef.current) clearTimeout(pollRef.current);
    pollRef.current = null;
  };

  const startPolling = useCallback(
    (jobId) => {
      stopPolling();
      const poll = async () => {
        try {
          const payload = await getRepositoryAIAnalysis(jobId);
          if (!mountedRef.current) return;

          const nextJob = payload.job || null;
          setJob(nextJob);

          if (
            nextJob &&
            TERMINAL_JOB_STATUSES.has(nextJob.status)
          ) {
            stopPolling();
            // A finished run changes what /intelligence reports — reload it.
            onRefreshed?.();
            return;
          }
        } catch {
          // Transient polling errors are non-fatal; keep trying.
        }
        if (mountedRef.current) {
          pollRef.current = setTimeout(poll, JOB_POLL_INTERVAL);
        }
      };
      pollRef.current = setTimeout(poll, JOB_POLL_INTERVAL);
    },
    [onRefreshed]
  );

  const handleStart = async (force = false) => {
    if (!repoUrl || starting) return;

    setStarting(true);
    setError("");

    try {
      const payload = await startRepositoryAIAnalysis(repoUrl, { force });
      if (!mountedRef.current) return;

      const nextJob = payload.job || null;
      setJob(nextJob);
      if (
        nextJob &&
        !TERMINAL_JOB_STATUSES.has(nextJob.status)
      ) {
        startPolling(nextJob.job_id);
      } else {
        onRefreshed?.();
      }
    } catch (err) {
      if (mountedRef.current) {
        setError(
          err?.response?.data?.detail ||
            err?.message ||
            "Unable to start the AI analysis."
        );
      }
    } finally {
      if (mountedRef.current) setStarting(false);
    }
  };

  const analysisStatus = data?.status || data?.quality?.status || null;
  const isStale = Boolean(data?.analysis && !data.analysis_current);
  const fileEvidence = data?.file_analyses || null;
  const runningJob =
    job && !TERMINAL_JOB_STATUSES.has(job.status) ? job : null;

  return (
    <section className="rounded-2xl border border-slate-800 bg-slate-900/50 p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="flex items-center gap-2 text-sm font-semibold tracking-wide text-slate-200">
            <Sparkles size={15} className="text-purple-400" />
            Repository AI Analysis
          </h3>
          <p className="mt-1 text-[11px] leading-4 text-slate-500">
            Staged interpretation of the indexed evidence. Browsing never
            waits for it.
          </p>
        </div>

        {!runningJob && (
          <button
            onClick={() =>
              handleStart(Boolean(data?.analysis))
            }
            disabled={starting || !repoUrl}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-purple-600 px-3 py-2 text-xs font-semibold text-white transition hover:bg-purple-700 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {starting ? (
              <Loader2 size={13} className="animate-spin" />
            ) : (
              <RefreshCw size={13} />
            )}
            {!data?.analysis
              ? "Generate AI analysis"
              : isStale
                ? "Refresh for current revision"
                : "Re-run AI analysis"}
          </button>
        )}
      </div>

      {/* Explicit staleness: old reports are never presented as current */}
      {data?.analysis && (
        <div className="mt-3 flex flex-wrap items-center gap-2 text-[11px]">
          <span
            className={`rounded-md px-2 py-1 font-semibold ${
              isStale
                ? "bg-amber-500/10 text-amber-300"
                : "bg-emerald-500/10 text-emerald-300"
            }`}
          >
            {isStale
              ? "Report predates current revision"
              : "Report matches current revision"}
          </span>
          {analysisStatus && (
            <span className="rounded-md bg-slate-800 px-2 py-1 capitalize text-slate-400">
              quality: {analysisStatus}
            </span>
          )}
        </div>
      )}

      {runningJob && (
        <div className="mt-3 rounded-xl border border-purple-800/50 bg-purple-950/30 p-3">
          <div className="flex items-center justify-between gap-2 text-[11px] text-slate-400">
            <span className="flex items-center gap-1.5">
              <Loader2 size={12} className="animate-spin text-purple-300" />
              {runningJob.phase || "working"}
            </span>
            <span>{Math.round(runningJob.progress || 0)}%</span>
          </div>
          <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-slate-800">
            <div
              className="h-full rounded-full bg-purple-500 transition-all duration-500"
              style={{
                width: `${Math.min(100, Math.max(3, runningJob.progress || 0))}%`,
              }}
            />
          </div>
        </div>
      )}

      {error ? (
        <p className="mt-3 text-[11px] text-red-400">{error}</p>
      ) : null}

      {/* Progressive per-file evidence */}
      {fileEvidence && (
        <p className="mt-3 text-[11px] text-slate-500">
          Per-file intelligence so far:{" "}
          <span className="text-emerald-300">{fileEvidence.available}</span>{" "}
          available
          {fileEvidence.running > 0 && `, ${fileEvidence.running} running`}
          {fileEvidence.failed > 0 && `, ${fileEvidence.failed} failed`} —
          open any file in the workspace to analyze it individually.
        </p>
      )}
    </section>
  );
};

const SEVERITY_STYLES = {
  critical: "border-red-500/40 bg-red-500/10 text-red-300",
  high: "border-orange-500/40 bg-orange-500/10 text-orange-300",
  medium: "border-amber-500/40 bg-amber-500/10 text-amber-300",
  low: "border-slate-600/60 bg-slate-700/20 text-slate-300",
};

const Section = ({ icon: Icon, title, children }) => (
  <section className="rounded-2xl border border-slate-800 bg-slate-900/50 p-5">
    <h3 className="mb-4 flex items-center gap-2 text-sm font-semibold tracking-wide text-slate-200">
      <Icon size={15} className="text-blue-400" />
      {title}
    </h3>
    {children}
  </section>
);

const Accordion = ({ title, badge, children, defaultOpen = false }) => {
  const [open, setOpen] = useState(defaultOpen);

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/60">
      <button
        onClick={() => setOpen(!open)}
        className="flex w-full items-center justify-between px-4 py-3 text-left"
      >
        <span className="flex items-center gap-2 text-sm font-medium text-slate-200">
          {title}
          {badge != null && (
            <span className="rounded-md bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-400">
              {badge}
            </span>
          )}
        </span>
        <ChevronDown
          size={15}
          className={`text-slate-500 transition-transform ${open ? "rotate-180" : ""}`}
        />
      </button>
      {open && <div className="px-4 pb-4">{children}</div>}
    </div>
  );
};

const IntelligencePanel = ({ repositoryId, onSelectFile }) => {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let mounted = true;

    const load = async () => {
      if (!repositoryId) return;
      setLoading(true);
      try {
        const result = await getIntelligence(repositoryId);
        if (mounted) {
          setData(result);
          setError("");
        }
      } catch (err) {
        if (mounted) {
          setError(
            err.response?.data?.detail ||
              "Failed to load the intelligence report."
          );
        }
      } finally {
        if (mounted) setLoading(false);
      }
    };

    load();
    return () => {
      mounted = false;
    };
  }, [repositoryId]);

  // Reload without flashing the loading state (used after an AI job
  // finishes so progressive evidence appears immediately). Setting state
  // after unmount is a safe no-op in modern React, so no mounted-ref is
  // needed here.
  const refreshData = useCallback(async () => {
    if (!repositoryId) return;
    try {
      const result = await getIntelligence(repositoryId);
      setData(result);
    } catch {
      // Keep showing previous data on a transient refresh failure.
    }
  }, [repositoryId]);

  if (!repositoryId) {
    return (
      <p className="text-sm text-slate-400">
        Index a repository first to see its intelligence report.
      </p>
    );
  }

  if (loading) {
    return (
      <div className="flex items-center gap-2 py-10 text-sm text-slate-400">
        <Loader2 size={16} className="animate-spin" />
        Loading intelligence report…
      </div>
    );
  }

  if (error) {
    return (
      <div className="rounded-xl border border-red-500/30 bg-red-500/10 p-4 text-sm text-red-300">
        {error}
      </div>
    );
  }

  if (!data) return null;

  const { repository, analysis, statistics, module_summaries, quality, validation_report } = data;
  const techStack = repository?.tech_stack || {};
  const overview = analysis?.overview || {};
  const architecture = analysis?.architecture || {};
  const howItWorks = analysis?.how_it_works || {};
  const securitySummary = analysis?.security_summary || {};

  const statusBadge =
    (quality?.status || data.status) === "partial"
      ? { label: "PARTIAL ANALYSIS", cls: "border-amber-500/40 bg-amber-500/10 text-amber-300" }
      : (quality?.status || data.status) === "failed"
        ? { label: "ANALYSIS FAILED", cls: "border-red-500/40 bg-red-500/10 text-red-300" }
        : null;

  return (
    <div className="space-y-5">
      {/* Repository-wide AI analysis: explicit trigger, staleness, progress */}
      <AiAnalysisCard data={data} onRefreshed={refreshData} />

      {/* Honest analysis status banner */}
      {statusBadge && (
        <div className={`rounded-2xl border p-4 text-xs leading-5 ${statusBadge.cls}`}>
          <p className="font-semibold">{statusBadge.label}</p>
          {(quality?.warnings || []).length > 0 && (
            <ul className="mt-2 list-inside list-disc space-y-1 text-[11px] opacity-90">
              {quality.warnings.slice(0, 6).map((warning, index) => (
                <li key={index}>{warning}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* Analysis Quality */}
      {quality && (
        <Section icon={ShieldCheck} title="Analysis Quality">
          <div className="grid grid-cols-2 gap-2 text-[11px] sm:grid-cols-4">
            {[
              ["Coverage", `${quality.coverage_pct ?? 0}%`],
              [
                "Parsed",
                `${quality.files?.files_parsed ?? 0}/${quality.files?.files_analyzable ?? 0}`,
              ],
              ["Failed", (quality.files?.files_parse_failed ?? 0) + (quality.files?.files_fetch_failed ?? 0)],
              ["Skipped", quality.files?.files_skipped ?? 0],
              ["Chunks", quality.chunks_created ?? 0],
              ["Symbols", quality.symbols_extracted ?? 0],
              ["Claims validated", quality.claims_validated ?? 0],
              ["Claims dropped", quality.claims_adjusted_or_dropped ?? 0],
            ].map(([label, value]) => (
              <div
                key={label}
                className="rounded-xl border border-slate-800 bg-slate-900/60 px-3 py-2"
              >
                <p className="text-slate-500">{label}</p>
                <p className="mt-0.5 text-sm font-semibold text-slate-200">
                  {value}
                </p>
              </div>
            ))}
          </div>
          {validation_report?.adjustments?.length > 0 && (
            <details className="mt-3 text-[11px] text-slate-400">
              <summary className="cursor-pointer text-slate-300">
                {validation_report.adjusted_or_dropped} AI claim(s) adjusted or
                removed for lacking evidence
              </summary>
              <ul className="mt-2 list-inside list-disc space-y-1">
                {validation_report.adjustments.slice(0, 8).map((adj, index) => (
                  <li key={index}>
                    <span className="text-slate-300">{adj.claim}</span> —{" "}
                    {adj.reason}
                  </li>
                ))}
              </ul>
            </details>
          )}
          {securitySummary?.total > 0 && (
            <p className="mt-3 text-[11px] text-slate-400">
              Static security scan:{" "}
              <span className="text-red-300">
                {securitySummary.by_severity?.critical ?? 0} critical
              </span>
              ,{" "}
              <span className="text-orange-300">
                {securitySummary.by_severity?.high ?? 0} high
              </span>
              , {securitySummary.by_severity?.medium ?? 0} medium,{" "}
              {securitySummary.by_severity?.low ?? 0} low across{" "}
              {securitySummary.files_affected} file(s).
            </p>
          )}
        </Section>
      )}

      {/* Security findings (deterministic scan, evidence-backed) */}
      {(analysis?.security_findings || []).length > 0 && (
        <Section icon={AlertTriangle} title="Security Signals">
          <p className="mb-3 text-[11px] text-slate-500">
            Heuristic static scan — signals for review, not confirmed
            vulnerabilities.
          </p>
          <div className="space-y-2">
            {analysis.security_findings.slice(0, 12).map((finding, index) => (
              <div
                key={`${finding.path}-${finding.line}-${index}`}
                className={`rounded-xl border p-3 ${SEVERITY_STYLES[finding.severity] || SEVERITY_STYLES.low}`}
              >
                <div className="flex flex-wrap items-center gap-2 text-[11px]">
                  <span className="font-semibold uppercase">
                    {finding.severity}
                  </span>
                  <span className="text-slate-300">{finding.title}</span>
                </div>
                <p className="mt-1 truncate font-mono text-[10px] text-slate-400">
                  {finding.path}:{finding.line}
                </p>
                {finding.excerpt && (
                  <pre className="mt-1 overflow-x-auto whitespace-pre-wrap rounded bg-slate-950/60 p-2 font-mono text-[10px] text-slate-400">
                    {finding.excerpt}
                  </pre>
                )}
              </div>
            ))}
          </div>
        </Section>
      )}

      {/* Overview */}
      <Section icon={Sparkles} title="Project Overview">
        <p className="text-sm leading-relaxed text-slate-300">
          {overview.what_is_this_project ||
            repository.description ||
            "No overview generated yet — run the AI analysis job first."}
        </p>
        {overview.purpose && (
          <p className="mt-3 text-xs leading-relaxed text-slate-400">
            <span className="font-semibold text-slate-300">Purpose:</span>{" "}
            {overview.purpose}
          </p>
        )}
        {(overview.main_technology || overview.project_type) && (
          <div className="mt-3 flex flex-wrap gap-2 text-[11px]">
            {overview.main_technology && (
              <span className="rounded-md bg-blue-500/10 px-2 py-1 text-blue-300">
                {overview.main_technology}
              </span>
            )}
            {overview.project_type && (
              <span className="rounded-md bg-purple-500/10 px-2 py-1 text-purple-300">
                {overview.project_type}
              </span>
            )}
            {repository.architecture_type && (
              <span className="rounded-md bg-emerald-500/10 px-2 py-1 text-emerald-300">
                {repository.architecture_type}
              </span>
            )}
          </div>
        )}
      </Section>

      {/* Architecture */}
      {(architecture.summary || architecture.frontend || architecture.backend) && (
        <Section icon={Layers} title="Architecture">
          <div className="space-y-3 text-sm leading-relaxed text-slate-300">
            {architecture.summary && <p>{architecture.summary}</p>}
            <div className="grid gap-3 sm:grid-cols-2">
              {[
                ["Frontend", architecture.frontend],
                ["Backend", architecture.backend],
                ["Database", architecture.database],
                ["Authentication", architecture.authentication],
              ]
                .filter(([, value]) => value)
                .map(([label, value]) => (
                  <div
                    key={label}
                    className="rounded-xl border border-slate-800 bg-slate-900/60 p-3"
                  >
                    <p className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                      {label}
                    </p>
                    <p className="text-xs leading-relaxed text-slate-300">
                      {value}
                    </p>
                  </div>
                ))}
            </div>
            {architecture.external_services?.length > 0 && (
              <div className="flex flex-wrap gap-1.5 pt-1">
                {architecture.external_services.map((service, i) => (
                  <span
                    key={i}
                    className="rounded-md bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300"
                  >
                    {typeof service === "string"
                      ? service
                      : service?.name || JSON.stringify(service)}
                  </span>
                ))}
              </div>
            )}
          </div>
        </Section>
      )}

      {/* Technology stack */}
      <Section icon={Boxes} title="Technology Stack">
        <div className="space-y-4">
          {Object.entries(techStack.languages || {}).length > 0 && (
            <div className="space-y-1.5">
              {Object.entries(techStack.languages)
                .sort(([, a], [, b]) => b - a)
                .slice(0, 6)
                .map(([language, share]) => (
                  <div key={language} className="flex items-center gap-2">
                    <span className="w-28 truncate text-xs text-slate-300">
                      {language}
                    </span>
                    <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-slate-800">
                      <div
                        className="h-full rounded-full bg-blue-500"
                        style={{ width: `${Math.min(100, share)}%` }}
                      />
                    </div>
                    <span className="w-10 text-right text-[10px] text-slate-500">
                      {share}%
                    </span>
                  </div>
                ))}
            </div>
          )}

          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {[
              ["Frameworks", techStack.frameworks],
              ["Databases", techStack.databases],
              ["CI/CD", techStack.ci_cd],
              ["Containers", techStack.containerization],
              ["Auth systems", techStack.auth_systems],
              ["Message queues", techStack.message_queues],
            ].map(([label, items]) =>
              items?.length ? (
                <div key={label}>
                  <p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                    {label}
                  </p>
                  <div className="flex flex-wrap gap-1">
                    {items.slice(0, 8).map((item, i) => (
                      <span
                        key={i}
                        className="rounded-md bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300"
                        title={(item.evidence || []).join(" · ")}
                      >
                        {item.name || item}
                      </span>
                    ))}
                  </div>
                </div>
              ) : null
            )}
          </div>

          {techStack.entry_points?.length > 0 && (
            <div>
              <p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                Entry points
              </p>
              <div className="flex flex-wrap gap-1">
                {techStack.entry_points.slice(0, 12).map((path) => (
                  <button
                    key={path}
                    onClick={() => onSelectFile?.(path)}
                    className="rounded-md border border-slate-700 px-2 py-0.5 font-mono text-[11px] text-slate-400 transition hover:border-blue-500/60 hover:text-blue-300"
                  >
                    {path}
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      </Section>

      {/* Backend APIs */}
      {analysis?.backend_apis?.length > 0 && (
        <Section icon={Server} title={`Backend APIs (${analysis.backend_apis.length})`}>
          <div className="max-h-72 space-y-1.5 overflow-y-auto pr-1">
            {analysis.backend_apis.map((api, i) => (
              <div
                key={`${api.method}-${api.path}-${i}`}
                className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-800 bg-slate-900/60 px-3 py-1.5"
              >
                <span
                  className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-bold ${
                    api.method === "GET"
                      ? "bg-emerald-500/15 text-emerald-300"
                      : api.method === "POST"
                        ? "bg-blue-500/15 text-blue-300"
                        : api.method === "DELETE"
                          ? "bg-red-500/15 text-red-300"
                          : "bg-slate-700/50 text-slate-300"
                  }`}
                >
                  {api.method}
                </span>
                <span className="font-mono text-xs text-slate-200">
                  {api.path}
                </span>
                {api.controller && (
                  <span className="text-[11px] text-slate-500">
                    → {api.controller}()
                  </span>
                )}
                {api.file && (
                  <button
                    onClick={() => onSelectFile?.(api.file)}
                    className="ml-auto max-w-[180px] truncate text-[11px] text-slate-500 transition hover:text-blue-300"
                    title={api.file}
                  >
                    {api.file.split("/").pop()}
                  </button>
                )}
              </div>
            ))}
          </div>
        </Section>
      )}

      {/* Execution flows */}
      <Section icon={Network} title="Execution Flows">
        <FlowChain
          flows={repository?.intelligence?.flows || []}
          onSelectFile={onSelectFile}
        />
      </Section>

      {/* Frontend routes */}
      {repository?.intelligence?.frontend_routes?.length > 0 && (
        <Section
          icon={Globe}
          title={`Frontend Routes (${repository.intelligence.frontend_routes.length})`}
        >
          <div className="flex flex-wrap gap-1.5">
            {repository.intelligence.frontend_routes.map((route, i) => (
              <span
                key={`${route.path}-${route.component}-${i}`}
                className="rounded-lg border border-slate-800 bg-slate-900/60 px-2.5 py-1 font-mono text-[11px] text-slate-300"
              >
                {route.path || "/"} →{" "}
                <span className="text-blue-300">{route.component}</span>
              </span>
            ))}
          </div>
        </Section>
      )}

      {/* Module summaries */}
      {module_summaries &&
        Object.keys(module_summaries).length > 0 && (
          <Section icon={Database} title="Modules">
            <div className="grid gap-3 sm:grid-cols-2">
              {Object.entries(module_summaries).map(([name, summary]) => (
                <div
                  key={name}
                  className="rounded-xl border border-slate-800 bg-slate-900/60 p-3"
                >
                  <p className="mb-1 font-mono text-xs font-semibold text-blue-300">
                    {name === "__root__" ? "/" : name}
                  </p>
                  <p className="text-xs leading-relaxed text-slate-400">
                    {summary?.purpose ||
                      summary?.summary ||
                      "No summary generated."}
                  </p>
                  {summary?.responsibilities?.length > 0 && (
                    <ul className="mt-2 space-y-0.5">
                      {summary.responsibilities
                        .slice(0, 4)
                        .map((item, i) => (
                          <li
                            key={i}
                            className="text-[11px] text-slate-500"
                          >
                            • {item}
                          </li>
                        ))}
                    </ul>
                  )}
                </div>
              ))}
            </div>
          </Section>
        )}

      {/* Important files */}
      {analysis?.important_files?.length > 0 && (
        <Section
          icon={FileCode2}
          title={`Important Files (${analysis.important_files.length})`}
        >
          <div className="space-y-1.5">
            {analysis.important_files.map((file, i) => (
              <button
                key={`${file.path}-${i}`}
                onClick={() => onSelectFile?.(file.path)}
                className="flex w-full items-start justify-between gap-3 rounded-lg border border-slate-800 bg-slate-900/60 px-3 py-2 text-left transition hover:border-blue-500/40"
              >
                <div className="min-w-0">
                  <p className="truncate font-mono text-xs text-slate-200">
                    {file.path}
                  </p>
                  {file.purpose && (
                    <p className="mt-0.5 line-clamp-2 text-[11px] text-slate-500">
                      {file.purpose}
                    </p>
                  )}
                </div>
                <span
                  className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                    file.importance === "High"
                      ? "bg-emerald-500/15 text-emerald-300"
                      : file.importance === "Medium"
                        ? "bg-amber-500/15 text-amber-300"
                        : "bg-slate-700/40 text-slate-400"
                  }`}
                >
                  {file.importance || "—"}
                </span>
              </button>
            ))}
          </div>
        </Section>
      )}

      {/* Workflows / How it works */}
      {(howItWorks.summary || analysis?.workflows?.length > 0) && (
        <Section icon={Network} title="How It Works">
          {howItWorks.summary && (
            <p className="mb-3 text-sm leading-relaxed text-slate-300">
              {howItWorks.summary}
            </p>
          )}
          {howItWorks.workflow?.length > 0 && (
            <ol className="mb-4 space-y-1">
              {howItWorks.workflow.map((step, i) => (
                <li key={i} className="flex gap-2 text-xs text-slate-400">
                  <span className="font-mono text-blue-400">
                    {String(i + 1).padStart(2, "0")}
                  </span>
                  {step}
                </li>
              ))}
            </ol>
          )}
          {analysis?.workflows?.length > 0 && (
            <div className="space-y-2">
              {analysis.workflows.map((workflow, i) => (
                <Accordion
                  key={`${workflow.name}-${i}`}
                  title={workflow.name || `Workflow ${i + 1}`}
                  badge={workflow.steps?.length}
                >
                  {workflow.description && (
                    <p className="mb-2 text-xs text-slate-400">
                      {workflow.description}
                    </p>
                  )}
                  <ol className="space-y-1">
                    {(workflow.steps || []).map((step, j) => (
                      <li
                        key={j}
                        className="flex gap-2 text-xs text-slate-400"
                      >
                        <span className="font-mono text-blue-400">
                          {j + 1}.
                        </span>
                        {step}
                      </li>
                    ))}
                  </ol>
                </Accordion>
              ))}
            </div>
          )}
        </Section>
      )}

      {/* Issues */}
      {analysis?.issues?.length > 0 && (
        <Section icon={AlertTriangle} title={`Issues (${analysis.issues.length})`}>
          <div className="space-y-2">
            {analysis.issues.map((issue, i) => {
              const severity = String(issue.severity || "low").toLowerCase();
              return (
                <div
                  key={i}
                  className={`rounded-xl border p-3 ${
                    SEVERITY_STYLES[severity] || SEVERITY_STYLES.low
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <p className="text-xs font-semibold">{issue.title}</p>
                    <span className="text-[10px] uppercase tracking-wider opacity-70">
                      {issue.severity}
                    </span>
                  </div>
                  {issue.description && (
                    <p className="mt-1 text-[11px] opacity-80">
                      {issue.description}
                    </p>
                  )}
                  {issue.location && (
                    <button
                      onClick={() => onSelectFile?.(issue.location)}
                      className="mt-1 block font-mono text-[10px] underline-offset-2 hover:underline"
                    >
                      {issue.location}
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        </Section>
      )}

      {/* Recommendations */}
      {analysis?.recommendations?.length > 0 && (
        <Section icon={ShieldCheck} title="Recommendations">
          <div className="space-y-2">
            {analysis.recommendations.map((rec, i) => (
              <div
                key={i}
                className="rounded-xl border border-slate-800 bg-slate-900/60 p-3"
              >
                <div className="flex items-center gap-2">
                  <span className="rounded bg-purple-500/15 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-purple-300">
                    {rec.priority || "suggested"}
                  </span>
                  <p className="text-xs font-medium text-slate-200">
                    {rec.recommendation}
                  </p>
                </div>
                {rec.reason && (
                  <p className="mt-1 text-[11px] text-slate-500">{rec.reason}</p>
                )}
              </div>
            ))}
          </div>
        </Section>
      )}

      {/* Stats footer */}
      {statistics && (
        <div className="flex flex-wrap gap-3 pb-2 text-[11px] text-slate-500">
          <span>{statistics.total_files ?? 0} files</span>
          <span>·</span>
          <span>{statistics.backend_routes_detected ?? 0} backend APIs</span>
          <span>·</span>
          <span>
            {statistics.frontend_routes_detected ?? 0} frontend routes
          </span>
          <span>·</span>
          <span>{statistics.flows_traced ?? 0} flows traced</span>
        </div>
      )}
    </div>
  );
};

export default IntelligencePanel;
