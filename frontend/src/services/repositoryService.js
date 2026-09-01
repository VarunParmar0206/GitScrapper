import api from "./api";

// Analyze GitHub repository metadata and save it to the user's repository list.
export const analyzeRepository = async (repoUrl) => {
  const response = await api.post("/repositories/analyze", {
    repo_url: repoUrl,
  });
  return response.data;
};

// Get repository file/folder tree.
export const getRepositoryTree = async (repoUrl) => {
  const response = await api.get("/repositories/tree", {
    params: { repo_url: repoUrl },
  });
  return response.data;
};

// Analyze repository structure without AI.
export const analyzeRepositoryTree = async (repoUrl) => {
  const response = await api.post("/repositories/analyze-tree", null, {
    params: { repo_url: repoUrl },
  });
  return response.data;
};

// Get content of a specific file. `config` may carry an AbortSignal so
// rapid file switching can cancel stale requests instead of racing them.
export const getFileContent = async (repoUrl, filePath, config = {}) => {
  const response = await api.get("/repositories/file", {
    params: {
      repo_url: repoUrl,
      file_path: filePath,
    },
    ...config,
  });
  return response.data;
};

// Analyze one indexed file through the persistent, revision-aware
// file-analysis pipeline. Idempotent: existing results are reused without a
// new Groq call; running units return their job instead of duplicating it;
// failed/stale units may safely be retried (force=true re-runs even when a
// current result exists).
export const analyzeRepositoryFile = async (
  repositoryId,
  path,
  { force = false } = {}
) => {
  const response = await api.post(
    `/repositories/${repositoryId}/files/analyze`,
    { path, force }
  );
  return response.data;
};

// Explicit per-file analysis state:
// { state: "available" | "running" | "missing" | "failed" | "stale",
//   analysis?, error?, reason?, job_id? }.
// The backend resolves this from persisted provenance — the frontend never
// derives it from repository-global state.
export const getFileAnalysisState = async (repositoryId, path) => {
  const response = await api.get(
    `/repositories/${repositoryId}/files/analysis`,
    { params: { path } }
  );
  return response.data;
};

// Start or reuse the asynchronous whole-repository AI analysis job.
// force=true bypasses analysis-cache reuse: the index stays cached but the
// AI interpretation/synthesis stages re-run and a NEW job/result identity
// is produced.
export const startRepositoryAIAnalysis = async (repoUrl, { force = false } = {}) => {
  const response = await api.post("/repositories/analyze-ai/start", null, {
    params: { repo_url: repoUrl, ...(force ? { force: true } : {}) },
  });
  return response.data;
};

// Poll the persistent analysis job.
export const getRepositoryAIAnalysis = async (jobId) => {
  const response = await api.get(`/repositories/analyze-ai/${jobId}`);
  return response.data;
};

// ============================================================
// REPOSITORY INTELLIGENCE API (id-keyed)
// ============================================================

// Live indexing status: { status, phase, progress, error, counts... }.
export const getIndexStatus = async (repositoryId) => {
  const response = await api.get(
    `/repositories/${repositoryId}/index-status`
  );
  return response.data;
};

// Trigger (re-)indexing of a registered repository.
export const reindexRepository = async (repositoryId, force = false) => {
  const response = await api.post(
    `/repositories/${repositoryId}/reindex`,
    null,
    { params: { force } }
  );
  return response.data;
};

// Ask the indexed repository a question (hybrid retrieval + LLM).
export const askRepository = async (repositoryId, question) => {
  const response = await api.post(`/repositories/${repositoryId}/ask`, {
    question,
  });
  return response.data;
};

// Full intelligence report: repository meta, tech stack, analysis, modules.
export const getIntelligence = async (repositoryId) => {
  const response = await api.get(
    `/repositories/${repositoryId}/intelligence`
  );
  return response.data;
};

// Dependency graph nodes/edges. scope: "files" | "modules".
export const getGraph = async (
  repositoryId,
  scope = "files",
  maxNodes = 220
) => {
  const response = await api.get(`/repositories/${repositoryId}/graph`, {
    params: { scope, max_nodes: maxNodes },
  });
  return response.data;
};

// Indexed files ranked by importance. Optional role filter.
export const getIndexedFiles = async (
  repositoryId,
  { sort = "importance", limit = 300, role = undefined } = {}
) => {
  const response = await api.get(`/repositories/${repositoryId}/files`, {
    params: { sort, limit, ...(role ? { role } : {}) },
  });
  return response.data;
};

// Symbol search across the index.
export const getSymbols = async (
  repositoryId,
  q = "",
  type = undefined,
  limit = 60
) => {
  const response = await api.get(`/repositories/${repositoryId}/symbols`, {
    params: { q, limit, ...(type ? { type } : {}) },
  });
  return response.data;
};

// Traced execution flows + frontend routes.
export const getFlows = async (repositoryId) => {
  const response = await api.get(`/repositories/${repositoryId}/flows`);
  return response.data;
};

// Semantic chunks for one file (path-keyed).
export const getFileChunks = async (repositoryId, path) => {
  const response = await api.get(`/repositories/${repositoryId}/chunks`, {
    params: { path },
  });
  return response.data;
};
