import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  Mail,
  Lock,
  Eye,
  EyeOff,
  ArrowRight,
  BarChart3,
  ShieldCheck,
  Zap,
  Users,
} from "lucide-react";

import { useAuth } from "../../context/auth-context";

const Login = () => {
  const navigate = useNavigate();
  const { login } = useAuth();

  const [showPassword, setShowPassword] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const [formData, setFormData] = useState({
    email: "",
    password: "",
  });

  const handleChange = (e) => {
    setFormData({ ...formData, [e.target.name]: e.target.value });
    setError("");
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError("");
    setLoading(true);

    try {
      await login(formData.email, formData.password);
      navigate("/dashboard");
    } catch (error) {
      console.error("Login error:", error);
      setError(
        error.response?.data?.detail ||
          "Invalid email or password. Please try again."
      );
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="h-screen w-full overflow-hidden bg-white">
      <div className="grid h-full w-full lg:grid-cols-[42%_58%]">

        {/* ================= LEFT SIDE ================= */}
        <section className="relative hidden h-screen overflow-hidden bg-gradient-to-br from-violet-50 via-white to-purple-50 px-10 py-8 lg:flex lg:flex-col xl:px-14">

          {/* Background glow */}
          <div className="pointer-events-none absolute -left-28 -top-28 h-72 w-72 rounded-full bg-violet-200/40 blur-3xl" />
          <div className="pointer-events-none absolute -bottom-32 -right-24 h-80 w-80 rounded-full bg-purple-200/40 blur-3xl" />

          {/* Brand */}
          <div className="relative z-10 flex items-center gap-3">
            <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-violet-200 bg-violet-100 text-violet-600 shadow-sm">
              <BarChart3 size={22} strokeWidth={2.3} />
            </div>

            <div>
              <h2 className="text-xl font-extrabold tracking-tight text-slate-950">
                GitScrapper
              </h2>

              <p className="text-xs font-medium text-slate-500">
                AI Code Intelligence
              </p>
            </div>
          </div>

          {/* Hero */}
          <div className="relative z-10 mt-14 xl:mt-16">
            <h1 className="max-w-xl text-[44px] font-extrabold leading-[1.02] tracking-[-2.5px] text-slate-950 xl:text-[52px]">
              Understand any
              <br />
              <span className="text-violet-600">GitHub repository</span>
              <br />
              in minutes
            </h1>

            <p className="mt-5 max-w-lg text-[14px] leading-6 text-slate-500 xl:text-[15px]">
              AI-powered repository intelligence that helps developers
              understand complex codebases, dependencies, architecture,
              and code quality.
            </p>
          </div>

          {/* Features */}
          <div className="relative z-10 mt-8 space-y-4 xl:mt-9">
            <Feature
              icon={<BarChart3 size={18} />}
              title="Deep Code Insights"
              description="Analyze your codebase and uncover architecture, complexity, and patterns."
            />

            <Feature
              icon={<ShieldCheck size={18} />}
              title="Private & Secure"
              description="Your repository analysis stays protected and isolated to your account."
            />

            <Feature
              icon={<Zap size={18} />}
              title="AI-Powered Analysis"
              description="Turn thousands of files into understandable developer insights."
            />

            <Feature
              icon={<Users size={18} />}
              title="Built for Developers"
              description="Designed for developers, teams, and engineering workflows."
            />
          </div>
        </section>

  {/* ================= RIGHT SIDE ================= */}
<section className="relative flex h-screen items-center justify-center overflow-hidden bg-white px-5 pt-20 pb-6 sm:px-8 lg:px-12 xl:px-16">

  {/* Sign up */}
  <div className="absolute right-6 top-6 z-20 flex items-center gap-2 text-sm sm:right-10 xl:right-14">
    <span className="text-slate-500">
      Don't have an account?
    </span>

    <Link
      to="/register"
      className="font-semibold text-violet-600 transition-colors hover:text-violet-700"
    >
      Sign up
    </Link>
  </div>

  {/* Login wrapper */}
  <div className="mt-8 w-full max-w-[560px]">

    {/* Card */}
    <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-[0_20px_70px_rgba(15,23,42,0.08)] sm:p-7 xl:p-8">

              {/* Heading */}
              <div className="mb-6">
                <h1 className="text-[30px] font-extrabold tracking-[-1px] text-slate-950">
                  Welcome back
                </h1>

                <p className="mt-1.5 text-sm text-slate-500">
                  Sign in to your GitScrapper account
                </p>
              </div>

              {/* Error */}
              {error && (
                <div className="mb-4 rounded-lg border border-red-200 bg-red-50 px-3.5 py-3 text-sm text-red-600">
                  {error}
                </div>
              )}

              {/* Form */}
              <form onSubmit={handleSubmit}>

                {/* Email */}
                <div>
                  <label
                    htmlFor="email"
                    className="mb-2 block text-sm font-semibold text-slate-700"
                  >
                    Email address
                  </label>

                  <div className="flex h-12 items-center gap-3 rounded-xl border border-slate-300 bg-white px-3.5 transition-all focus-within:border-violet-500 focus-within:ring-4 focus-within:ring-violet-100">
                    <Mail size={18} className="shrink-0 text-slate-400" />

                    <input
                      id="email"
                      name="email"
                      type="email"
                      placeholder="you@example.com"
                      value={formData.email}
                      onChange={handleChange}
                      required
                      autoComplete="email"
                      className="h-full w-full bg-transparent text-sm text-slate-900 outline-none placeholder:text-slate-400"
                    />
                  </div>
                </div>

                {/* Password */}
                <div className="mt-5">
                  <label
                    htmlFor="password"
                    className="mb-2 block text-sm font-semibold text-slate-700"
                  >
                    Password
                  </label>

                  <div className="flex h-12 items-center gap-3 rounded-xl border border-slate-300 bg-white px-3.5 transition-all focus-within:border-violet-500 focus-within:ring-4 focus-within:ring-violet-100">
                    <Lock size={18} className="shrink-0 text-slate-400" />

                    <input
                      id="password"
                      name="password"
                      type={showPassword ? "text" : "password"}
                      placeholder="Enter your password"
                      value={formData.password}
                      onChange={handleChange}
                      required
                      autoComplete="current-password"
                      className="h-full w-full bg-transparent text-sm text-slate-900 outline-none placeholder:text-slate-400"
                    />

                    <button
                      type="button"
                      onClick={() => setShowPassword(!showPassword)}
                      className="flex shrink-0 items-center justify-center text-slate-400 transition-colors hover:text-slate-600"
                    >
                      {showPassword ? (
                        <EyeOff size={18} />
                      ) : (
                        <Eye size={18} />
                      )}
                    </button>
                  </div>
                </div>

                {/* Sign in */}
                <div className="mt-6">
                  <button
                    type="submit"
                    disabled={loading}
                    className="flex h-12 w-full items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-purple-600 text-sm font-bold text-white shadow-[0_8px_25px_rgba(124,58,237,0.25)] transition-all hover:from-violet-700 hover:to-purple-700 hover:shadow-[0_10px_30px_rgba(124,58,237,0.32)] disabled:cursor-not-allowed disabled:opacity-60"
                  >
                    {loading ? "Signing in..." : "Sign in"}

                    {!loading && <ArrowRight size={18} />}
                  </button>
                </div>
              </form>

              {/* Divider */}
              <div className="my-5 flex items-center gap-4">
                <div className="h-px flex-1 bg-slate-200" />

                <span className="text-xs font-medium text-slate-400">
                  or
                </span>

                <div className="h-px flex-1 bg-slate-200" />
              </div>

              {/* Google + GitHub */}
              <div className="space-y-3">

                {/* Google */}
                <button
                  type="button"
                  className="flex h-12 w-full items-center justify-center gap-3 rounded-xl border border-slate-300 bg-white text-sm font-semibold text-slate-800 transition-all hover:border-slate-400 hover:bg-slate-50 hover:shadow-sm"
                >
                  <svg
                    viewBox="0 0 24 24"
                    className="h-5 w-5"
                    aria-hidden="true"
                  >
                    <path
                      fill="#4285F4"
                      d="M21.35 12.23c0-.79-.07-1.55-.23-2.27H12v4.3h5.23a4.47 4.47 0 0 1-1.94 2.93v2.43h3.14c1.84-1.69 2.92-4.18 2.92-7.39Z"
                    />
                    <path
                      fill="#34A853"
                      d="M12 21.5c2.63 0 4.84-.87 6.45-2.35l-3.14-2.43c-.87.58-1.98.92-3.31.92-2.54 0-4.7-1.72-5.47-4.03H3.29v2.51A9.74 9.74 0 0 0 12 21.5Z"
                    />
                    <path
                      fill="#FBBC05"
                      d="M6.53 13.61A5.85 5.85 0 0 1 6.23 12c0-.56.1-1.1.3-1.61V7.88H3.29A9.75 9.75 0 0 0 2.25 12c0 1.57.38 3.05 1.04 4.37l3.24-2.76Z"
                    />
                    <path
                      fill="#EA4335"
                      d="M12 6.36c1.43 0 2.71.49 3.72 1.45l2.79-2.79C16.84 3.45 14.63 2.5 12 2.5a9.74 9.74 0 0 0-8.71 5.38l3.24 2.51C7.3 8.08 9.46 6.36 12 6.36Z"
                    />
                  </svg>

                  Continue with Google
                </button>

                {/* GitHub */}
                <button
                  type="button"
                  className="flex h-12 w-full items-center justify-center gap-3 rounded-xl border border-slate-300 bg-white text-sm font-semibold text-slate-800 transition-all hover:border-slate-400 hover:bg-slate-50 hover:shadow-sm"
                >
                  <svg
                    viewBox="0 0 24 24"
                    className="h-5 w-5 fill-current"
                    aria-hidden="true"
                  >
                    <path d="M12 2C6.477 2 2 6.477 2 12c0 4.418 2.865 8.166 6.839 9.489.5.092.682-.217.682-.482 0-.237-.009-.866-.013-1.7-2.782.604-3.369-1.342-3.369-1.342-.455-1.157-1.11-1.466-1.11-1.466-.908-.621.069-.608.069-.608 1.004.071 1.532 1.032 1.532 1.032.892 1.53 2.341 1.088 2.91.832.091-.647.349-1.088.635-1.339-2.22-.253-4.555-1.11-4.555-4.943 0-1.091.39-1.984 1.029-2.682-.103-.253-.446-1.27.098-2.647 0 0 .84-.269 2.75 1.025A9.564 9.564 0 0 1 12 6.844c.85.004 1.705.115 2.504.337 1.909-1.294 2.748-1.025 2.748-1.025.546 1.377.203 2.394.1 2.647.64.698 1.028 1.591 1.028 2.682 0 3.842-2.339 4.687-4.566 4.935.359.309.678.919.678 1.852 0 1.336-.012 2.415-.012 2.744 0 .267.18.578.688.48A10.001 10.001 0 0 0 22 12C22 6.477 17.523 2 12 2Z" />
                  </svg>

                  Continue with GitHub
                </button>
              </div>

              {/* Security */}
              <div className="mt-4 flex items-center justify-center gap-2 text-xs text-slate-400">
                <ShieldCheck size={15} className="text-violet-500" />
                Your account is securely protected
              </div>
            </div>

            {/* Terms */}
            <p className="mt-4 px-4 text-center text-[11px] leading-5 text-slate-400">
              By continuing, you agree to our{" "}
              <span className="font-semibold text-violet-600">
                Terms of Service
              </span>{" "}
              and{" "}
              <span className="font-semibold text-violet-600">
                Privacy Policy
              </span>
              .
            </p>
          </div>
        </section>
      </div>
    </div>
  );
};

/* ================= FEATURE COMPONENT ================= */

const Feature = ({ icon, title, description }) => {
  return (
    <div className="flex items-start gap-3.5">
      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-violet-200 bg-violet-100 text-violet-600">
        {icon}
      </div>

      <div className="pt-0.5">
        <h3 className="text-sm font-bold text-slate-900">
          {title}
        </h3>

        <p className="mt-0.5 max-w-sm text-xs leading-5 text-slate-500">
          {description}
        </p>
      </div>
    </div>
  );
};

export default Login;