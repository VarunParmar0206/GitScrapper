import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Background,
  Controls,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
  useEdgesState,
  useNodesState,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { FileCode2, Loader2 } from "lucide-react";

import { getGraph } from "../../services/repositoryService";

const ROLE_COLORS = {
  entry_point: "#22d3ee",
  route: "#34d399",
  controller: "#34d399",
  service: "#60a5fa",
  model: "#a78bfa",
  middleware: "#f472b6",
  component: "#fbbf24",
  config: "#94a3b8",
  cicd: "#64748b",
  documentation: "#475569",
  util: "#6b7280",
  source: "#7c8ba1",
};

const ROLE_BORDER = {
  route: "border-emerald-400",
  controller: "border-emerald-400",
  service: "border-blue-400",
  model: "border-violet-400",
  component: "border-amber-400",
  entry_point: "border-cyan-500",
};

function FileNode({ data }) {
  const color = ROLE_COLORS[data.role] || ROLE_COLORS.source;

  return (
    <div
      className={`rounded-lg border-2 bg-white px-3 py-2 shadow-md ${
        ROLE_BORDER[data.role] || "border-slate-200"
      }`}
      style={{ width: 190 }}
      title={data.path}
    >
      <Handle type="target" position={Position.Left} className="!bg-slate-300" />
      <div className="flex items-center gap-2">
        <span
          className="h-2 w-2 shrink-0 rounded-full"
          style={{ backgroundColor: color }}
        />
        <span className="truncate text-xs font-medium text-slate-800">
          {data.label}
        </span>
      </div>
      {data.subtitle && (
        <p className="mt-0.5 truncate pl-4 text-[10px] text-slate-400">
          {data.subtitle}
        </p>
      )}
      <Handle type="source" position={Position.Right} className="!bg-slate-300" />
    </div>
  );
}

function ModuleNode({ data }) {
  return (
    <div
      className="rounded-xl border-2 border-purple-300 bg-white px-4 py-3 text-center shadow-md"
      style={{ width: 160 }}
    >
      <Handle type="target" position={Position.Left} className="!bg-slate-300" />
      <p className="truncate font-mono text-sm font-semibold text-purple-600">
        {data.label}
      </p>
      <p className="text-[10px] text-slate-400">{data.fileCount} files</p>
      <Handle type="source" position={Position.Right} className="!bg-slate-300" />
    </div>
  );
}

const nodeTypes = { file: FileNode, module: ModuleNode };

const buildFileLayout = (nodes) => {
  const NODE_W = 206;
  const NODE_H = 58;
  const COLS = 3;
  const GAP_X = 26;
  const GAP_Y = 18;
  const GROUP_GAP = 90;

  const groups = new Map();
  nodes.forEach((node) => {
    const parts = (node.data.path || "").split("/");
    const group = parts.length > 1 ? parts[0] : "__root__";
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push(node);
  });

  let offsetX = 0;
  let maxRowsOverall = 0;

  const positioned = [];
  for (const [, groupNodes] of groups) {
    const rows = Math.ceil(groupNodes.length / COLS);
    maxRowsOverall = Math.max(maxRowsOverall, rows);

    groupNodes.forEach((node, index) => {
      const col = index % COLS;
      const row = Math.floor(index / COLS);
      positioned.push({
        ...node,
        position: {
          x: offsetX + col * (NODE_W + GAP_X),
          y: row * (NODE_H + GAP_Y),
        },
      });
    });

    offsetX += COLS * (NODE_W + GAP_X) + GROUP_GAP;
  }

  void maxRowsOverall;
  return positioned;
};

const buildModuleLayout = (nodes) => {
  const NODE_W = 176;
  const NODE_H = 74;
  const COLS = 4;
  const GAP_X = 70;
  const GAP_Y = 60;

  return nodes.map((node, index) => ({
    ...node,
    position: {
      x: (index % COLS) * (NODE_W + GAP_X),
      y: Math.floor(index / COLS) * (NODE_H + GAP_Y),
    },
  }));
};

const DependencyGraph = ({ repositoryId, onOpenFile }) => {
  const [scope, setScope] = useState("modules");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [selectedNode, setSelectedNode] = useState(null);
  const [nodes, setNodes, onNodesChange] = useNodesState([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState([]);

  useEffect(() => {
    let mounted = true;

    const load = async () => {
      if (!repositoryId) return;
      setLoading(true);
      setError("");
      try {
        const result = await getGraph(repositoryId, scope, 220);

        if (!mounted) return;

        const nodeIds = new Set(result.nodes.map((n) => n.id));

        if (scope === "modules") {
          const flowNodes = buildModuleLayout(
            result.nodes.map((node) => ({
              id: node.id,
              type: "module",
              data: {
                label: node.id === "__root__" ? "/" : node.id,
                fileCount: node.size || 0,
              },
              position: { x: 0, y: 0 },
            }))
          );
          const flowEdges = result.edges
            .filter((e) => nodeIds.has(e.source) && nodeIds.has(e.target))
            .map((edge, i) => ({
              id: `e${i}`,
              source: edge.source === "__root__" ? "__root__" : edge.source,
              target: edge.target === "__root__" ? "__root__" : edge.target,
              animated: false,
              style: { stroke: "#94a3b8", strokeWidth: 1.5 },
            }));

          setNodes(flowNodes);
          setEdges(flowEdges);
        } else {
          const flowNodes = buildFileLayout(
            result.nodes.map((node) => ({
              id: node.id,
              type: "file",
              data: {
                label: node.label,
                path: node.path,
                role: node.role,
                score: node.score,
                subtitle: `${node.language || ""}${
                  node.score ? ` · ${node.score}` : ""
                }`,
              },
              position: { x: 0, y: 0 },
            }))
          );
          const flowEdges = result.edges
            .filter((e) => nodeIds.has(e.source) && nodeIds.has(e.target))
            .map((edge, i) => ({
              id: `e${i}`,
              source: edge.source,
              target: edge.target,
              animated: false,
              style: { stroke: "#cbd5e1", strokeWidth: 1 },
            }));

          setNodes(flowNodes);
          setEdges(flowEdges);
        }
      } catch (err) {
        if (mounted) {
          setError(err.response?.data?.detail || "Failed to load graph.");
        }
      } finally {
        if (mounted) setLoading(false);
      }
    };

    load();
    return () => {
      mounted = false;
    };
  }, [repositoryId, scope, setNodes, setEdges]);

  const onNodeClick = useCallback((_, node) => {
    setSelectedNode(node);
  }, []);

  const legendRoles = useMemo(
    () =>
      Object.entries({
        Entry: "entry_point",
        Route: "route",
        Service: "service",
        Model: "model",
        Component: "component",
        Config: "config",
      }),
    []
  );

  if (!repositoryId) {
    return (
      <p className="text-sm text-slate-400">
        Index a repository first to explore its dependency graph.
      </p>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="inline-flex rounded-lg border border-slate-800 p-0.5">
          {["modules", "files"].map((option) => (
            <button
              key={option}
              onClick={() => {
                setScope(option);
                setSelectedNode(null);
              }}
              className={`rounded-md px-3 py-1 text-xs capitalize transition ${
                scope === option
                  ? "bg-blue-600 text-white"
                  : "text-slate-400 hover:text-white"
              }`}
            >
              {option}
            </button>
          ))}
        </div>

        {scope === "files" && (
          <div className="flex flex-wrap items-center gap-3 text-[10px] text-slate-500">
            {legendRoles.map(([label, role]) => (
              <span key={role} className="flex items-center gap-1">
                <span
                  className="h-2 w-2 rounded-full"
                  style={{ backgroundColor: ROLE_COLORS[role] }}
                />
                {label}
              </span>
            ))}
          </div>
        )}
      </div>

      {loading ? (
        <div className="flex h-72 items-center justify-center gap-2 text-sm text-slate-400">
          <Loader2 size={16} className="animate-spin" />
          Building graph…
        </div>
      ) : error ? (
        <div className="rounded-xl border border-red-500/30 bg-red-500/10 p-4 text-sm text-red-300">
          {error}
        </div>
      ) : (
        <div className="h-[520px] overflow-hidden rounded-2xl border border-slate-200 bg-slate-50">
          <ReactFlow
            nodes={nodes}
            edges={edges}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            onNodeClick={onNodeClick}
            nodeTypes={nodeTypes}
            fitView
            minZoom={0.15}
            proOptions={{ hideAttribution: true }}
          >
            <Background color="#dbe3ee" gap={18} />
            <Controls className="!bg-white !border-slate-200" />
            <MiniMap
              pannable
              zoomable
              maskColor="rgb(241, 245, 249, 0.7)"
              style={{ backgroundColor: "#f8fafc" }}
              nodeColor={(node) =>
                ROLE_COLORS[node?.data?.role] || "#cbd5e1"
              }
            />
          </ReactFlow>
        </div>
      )}

      {selectedNode && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white px-4 py-3 shadow-sm">
          <div className="min-w-0">
            <p className="truncate font-mono text-xs text-slate-800">
              {selectedNode.data.path || selectedNode.id}
            </p>
            <p className="text-[11px] capitalize text-slate-500">
              {selectedNode.data.role || "module"}
              {selectedNode.data.fileCount != null &&
                ` · ${selectedNode.data.fileCount} files`}
              {selectedNode.data.score != null &&
                ` · importance ${selectedNode.data.score}`}
            </p>
          </div>
          {selectedNode.data.path && (
            <button
              onClick={() => {
                onOpenFile?.(selectedNode.data.path);
                setSelectedNode(null);
              }}
              className="flex items-center gap-1.5 rounded-lg border border-slate-700 px-2.5 py-1 text-xs text-slate-300 transition hover:border-blue-500/60 hover:text-blue-300"
            >
              <FileCode2 size={12} />
              View code
            </button>
          )}
        </div>
      )}
    </div>
  );
};

export default DependencyGraph;
