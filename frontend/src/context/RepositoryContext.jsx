import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
} from "react";

const STORAGE_KEY = "gitscrapper_repository";

const RepositoryContext = createContext(null);

const readStoredRepository = () => {
  try {
    const stored = sessionStorage.getItem(STORAGE_KEY);
    return stored ? JSON.parse(stored) : null;
  } catch {
    sessionStorage.removeItem(STORAGE_KEY);
    return null;
  }
};

export const RepositoryProvider = ({ children }) => {
  const [repository, setRepository] = useState(readStoredRepository);

  const selectRepository = useCallback((repo) => {
    if (!repo) {
      sessionStorage.removeItem(STORAGE_KEY);
      setRepository(null);
      return;
    }

    const normalized = {
      id: repo.id || repo._id || null,
      repo_url:
        repo.repo_url ||
        (repo.full_name
          ? `https://github.com/${repo.full_name}`
          : ""),
      full_name: repo.full_name || "",
      name: repo.name || "",
      owner: repo.owner || "",
      default_branch: repo.default_branch || "main",
      html_url: repo.html_url || null,
      description: repo.description ?? null,
      language: repo.language ?? null,
      index_status: repo.index_status || null,
    };

    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(normalized));
    setRepository(normalized);
  }, []);

  const clearRepository = useCallback(() => {
    sessionStorage.removeItem(STORAGE_KEY);
    setRepository(null);
  }, []);

  const value = useMemo(
    () => ({
      repository,
      selectRepository,
      clearRepository,
      hasRepository: Boolean(repository?.id),
    }),
    [repository, selectRepository, clearRepository]
  );

  return (
    <RepositoryContext.Provider value={value}>
      {children}
    </RepositoryContext.Provider>
  );
};

export const useRepository = () => useContext(RepositoryContext);
