import { ArrowRight, GitBranch } from "lucide-react";

const FlowChain = ({ flows = [], maxFlows = 8, onSelectFile }) => {
  if (!flows.length) {
    return (
      <p className="text-sm text-slate-500">
        No execution flows were traced. Flows appear once API endpoints are
        detected during indexing.
      </p>
    );
  }

  const visible = flows.slice(0, maxFlows);

  return (
    <div className="space-y-3">
      {visible.map((flow, flowIndex) => (
        <div
          key={`${flow.method}-${flow.path}-${flowIndex}`}
          className="rounded-xl border border-slate-200 bg-slate-50/60 p-4"
        >
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <span className="rounded-md bg-purple-100 px-2 py-0.5 font-mono text-xs font-bold text-purple-700">
              {flow.method || "ANY"}
            </span>
            <span className="font-mono text-sm text-slate-800">
              {flow.path || "/"}
            </span>
            {flow.framework && (
              <span className="rounded-md bg-slate-200/70 px-2 py-0.5 text-[10px] uppercase tracking-wide text-slate-500">
                {flow.framework}
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {(flow.steps || []).map((step, stepIndex) => {
              const [filePath, symbol] = step.split("::");
              const isLast = stepIndex === (flow.steps?.length || 0) - 1;

              return (
                <span key={stepIndex} className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => onSelectFile?.(filePath, symbol)}
                    title={filePath}
                    className="max-w-[240px] truncate rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-left text-xs text-slate-700 transition hover:border-purple-400 hover:text-purple-600"
                  >
                    <span className="font-medium">{symbol || filePath}</span>
                    {symbol && (
                      <span className="ml-1.5 text-[10px] text-slate-400">
                        {String(filePath || "").split("/").pop()}
                      </span>
                    )}
                  </button>
                  {!isLast && (
                    <ArrowRight size={12} className="shrink-0 text-slate-400" />
                  )}
                </span>
              );
            })}
          </div>

          {flow.touches_models?.length > 0 && (
            <div className="mt-2 flex items-center gap-1.5 text-[11px] text-slate-500">
              <GitBranch size={11} />
              touches models: {flow.touches_models.join(", ")}
            </div>
          )}
        </div>
      ))}
    </div>
  );
};

export default FlowChain;
