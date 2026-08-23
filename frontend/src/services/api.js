import axios from "axios";

// API base URL comes from build-time configuration so production
// deployments never talk to localhost. Set VITE_API_BASE_URL in
// frontend/.env.production (e.g. https://api.example.com/api).
//
// The development default deliberately uses the SAME HOST NAME as the
// Vite dev server ("localhost", not "127.0.0.1"): browsers treat those
// two hosts as different SITES, and a SameSite=Lax session cookie set
// for one is never attached to requests aimed at the other.
const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL || "http://localhost:8000/api";

const api = axios.create({
  baseURL: API_BASE_URL,
  // Session authentication rides on the HttpOnly `gitscrapper_at` cookie
  // (set by POST /auth/login). Credentials must travel on every request
  // or the cookie silently drops out.
  withCredentials: true,
  headers: {
    "Content-Type": "application/json",
  },
});

// A 401 means the session cookie is missing/expired/invalid — send the
// user to login deterministically instead of string-matching error
// messages. Auth endpoints themselves are exempt so a wrong password on
// /login can never bounce someone around, and the server-side logout
// endpoint stays reachable in every state.
const AUTH_ENDPOINTS = ["/auth/login", "/auth/register"];

api.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error.response?.status;
    const url = error.config?.url || "";
    const isAuthCall = AUTH_ENDPOINTS.some((endpoint) => url.includes(endpoint));

    if (status === 401 && !isAuthCall && window.location.pathname !== "/login") {
      window.location.href = "/login";
    }

    return Promise.reject(error);
  }
);

export default api;
