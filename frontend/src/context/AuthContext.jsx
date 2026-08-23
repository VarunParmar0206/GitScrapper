import { useCallback, useEffect, useMemo, useState } from "react";

import api from "../services/api";
import AuthContext from "./auth-context";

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
  // Session truth lives in the HttpOnly `gitscrapper_at` cookie, which is
  // invisible to JavaScript. Nothing about the session can be known until
  // /auth/me answers, so every mount starts in the verifying state.
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(true);

  // Login succeeds server-side when the response arrives: the backend has
  // already set the HttpOnly session cookie. No token is (or may be)
  // stored client-side.
  const login = useCallback(async (email, password) => {
    const response = await api.post("/auth/login", {
      email,
      password,
    });

    setUser(response.data.user);

    return response.data;
  }, []);

  const register = useCallback(async (name, email, password) => {
    const response = await api.post("/auth/register", {
      name,
      email,
      password,
    });

    return response.data;
  }, []);

  const logout = useCallback(() => {
    // Local state clears synchronously so navigation never races the
    // network call. The server call clears the HttpOnly cookie (which JS
    // cannot do itself); it is idempotent and safe when already logged
    // out, and a failed request must not trap the user in a session.
    setUser(null);
    api.post("/auth/logout").catch(() => {
      // Intentionally swallowed — see above.
    });
  }, []);

  const loadCurrentUser = useCallback(async () => {
    try {
      const response = await api.get("/auth/me");
      setUser(response.data);
    } catch {
      // No valid session cookie (or expired): unauthenticated. The 401
      // interceptor also handles global redirects; this only settles UI
      // state for protected routes.
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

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
