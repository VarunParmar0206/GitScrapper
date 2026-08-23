import { useCallback, useEffect, useMemo, useState } from "react";

import api from "../services/api";
import AuthContext from "./auth-context";

const readStoredUser = () => {
  try {
    const storedUser = localStorage.getItem("user");

    return storedUser ? JSON.parse(storedUser) : null;
  } catch {
    localStorage.removeItem("user");
    return null;
  }
};

const getUserInitials = (name = "") => {
  const words = name
    .trim()
    .split(/\s+/)
    .filter(Boolean);

  if (!words.length) {
    return "U";
  }

  return words
    .slice(0, 2)
    .map((word) => word[0]?.toUpperCase() || "")
    .join("");
};

export const AuthProvider = ({ children }) => {
  const [user, setUser] = useState(readStoredUser);
  // A stored token means a session check is in progress; without one the
  // user is immediately unauthenticated (no effect needed to discover it).
  const [loading, setLoading] = useState(() =>
    Boolean(localStorage.getItem("access_token"))
  );

  const persistUser = useCallback((nextUser) => {
    if (!nextUser) {
      localStorage.removeItem("user");
      setUser(null);
      return;
    }

    localStorage.setItem("user", JSON.stringify(nextUser));
    setUser(nextUser);
  }, []);

  const login = useCallback(
    async (email, password) => {
      const response = await api.post("/auth/login", {
        email,
        password,
      });

      const { access_token, user: authenticatedUser } = response.data;

      localStorage.setItem("access_token", access_token);
      persistUser(authenticatedUser);

      return response.data;
    },
    [persistUser]
  );

  const register = useCallback(async (name, email, password) => {
    const response = await api.post("/auth/register", {
      name,
      email,
      password,
    });

    return response.data;
  }, []);

  const logout = useCallback(() => {
    localStorage.removeItem("access_token");
    localStorage.removeItem("user");
    setUser(null);
  }, []);

  const loadCurrentUser = useCallback(async () => {
    const token = localStorage.getItem("access_token");

    // Without a token there is nothing to verify; `loading` is already
    // false via its lazy initializer.
    if (!token) {
      return;
    }

    try {
      const response = await api.get("/auth/me");
      persistUser(response.data);
    } catch (error) {
      console.error("Authentication check failed:", error);
      logout();
    } finally {
      setLoading(false);
    }
  }, [logout, persistUser]);

  useEffect(() => {
    // Inline async wrapper: every setState inside loadCurrentUser runs
    // after its awaited request, keeping the effect body free of
    // synchronous state updates.
    const verifySession = async () => {
      await loadCurrentUser();
    };

    verifySession();
  }, [loadCurrentUser]);

  const value = useMemo(
    () => ({
      user,
      loading,
      login,
      register,
      logout,
      refreshUser: loadCurrentUser,
      userInitials: getUserInitials(user?.name || ""),
      userPlan: user?.plan || "Free Plan",
    }),
    [user, loading, login, register, logout, loadCurrentUser]
  );

  return (
    <AuthContext.Provider value={value}>
      {children}
    </AuthContext.Provider>
  );
};
