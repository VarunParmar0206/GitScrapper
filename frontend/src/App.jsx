import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";

import { AuthProvider } from "./context/AuthContext";
import { RepositoryProvider } from "./context/RepositoryContext";
import { useRepository } from "./context/repository-context";

import ProtectedRoute from "./components/ProtectedRoute";

import Login from "./pages/auth/Login";
import Register from "./pages/auth/Register";
import Dashboard from "./pages/Dashboard";
import RepositoryWorkspace from "./pages/RepositoryWorkspace";
import AnalysisDetails from "./pages/AnalysisDetails";
import RepositoryAnalysis from "./pages/RepositoryAnalysis";

function ProtectedPage({ children }) {
  return <ProtectedRoute>{children}</ProtectedRoute>;
}

// /chat lives inside the workspace as a tab; route here for convenience and
// for links that were built before the workspace tabs existed.
function ChatRedirect() {
  const { repository } = useRepository();

  if (repository?.id) {
    return (
      <Navigate
        to="/repositories/workspace"
        state={{ repository, initialTab: "chat" }}
        replace
      />
    );
  }

  return <Navigate to="/dashboard" replace />;
}

function App() {
  return (
    <BrowserRouter>
      <AuthProvider>
        <RepositoryProvider>
          <Routes>
            <Route
              path="/"
              element={<Navigate to="/dashboard" replace />}
            />

            <Route path="/login" element={<Login />} />

            <Route path="/register" element={<Register />} />

            <Route
              path="/dashboard"
              element={
                <ProtectedPage>
                  <Dashboard />
                </ProtectedPage>
              }
            />

            <Route
              path="/repositories/workspace"
              element={
                <ProtectedPage>
                  <RepositoryWorkspace />
                </ProtectedPage>
              }
            />

            <Route
              path="/chat"
              element={
                <ProtectedPage>
                  <ChatRedirect />
                </ProtectedPage>
              }
            />

            <Route
              path="/analyses/file"
              element={
                <ProtectedPage>
                  <AnalysisDetails />
                </ProtectedPage>
              }
            />

            <Route
              path="/analyses/repository"
              element={
                <ProtectedPage>
                  <RepositoryAnalysis />
                </ProtectedPage>
              }
            />

            {/* Legacy/dead links land somewhere useful instead of bouncing
                through the wildcard back to the dashboard silently. */}
            <Route
              path="/repositories"
              element={<Navigate to="/dashboard" replace />}
            />

            <Route
              path="/analyses"
              element={<Navigate to="/analyses/repository" replace />}
            />

            <Route
              path="*"
              element={<Navigate to="/dashboard" replace />}
            />
          </Routes>
        </RepositoryProvider>
      </AuthProvider>
    </BrowserRouter>
  );
}

export default App;
