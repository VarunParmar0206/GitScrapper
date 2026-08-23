import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  Mail,
  Lock,
  Eye,
  EyeOff,
  ArrowRight,
  User,
  BarChart3,
  ShieldCheck,
  Zap,
  GitBranch,
  Check,
  X,
} from "lucide-react";

import { useAuth } from "../../context/auth-context";

/* ================= PASSWORD CHECK COMPONENT ================= */

const PasswordCheck = ({ valid, children }) => (
  <div
    className={`flex items-center gap-1.5 text-[11px] ${
      valid ? "text-emerald-600" : "text-slate-400"
    }`}
  >
    {valid ? (
      <Check size={13} strokeWidth={2.5} />
    ) : (
      <X size={13} />
    )}

    <span>{children}</span>
  </div>
);

const Register = () => {
  const navigate = useNavigate();
  const { register } = useAuth();

  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);

  const [formData, setFormData] = useState({
    name: "",
    email: "",
    password: "",
    confirmPassword: "",
  });

  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const handleChange = (e) => {
    setFormData({
      ...formData,
      [e.target.name]: e.target.value,
    });

    setError("");
  };

  /* ================= PASSWORD VALIDATION ================= */

  const passwordChecks = {
    length: formData.password.length >= 8,
    uppercase: /[A-Z]/.test(formData.password),
    lowercase: /[a-z]/.test(formData.password),
    number: /[0-9]/.test(formData.password),
    special: /[^A-Za-z0-9]/.test(formData.password),
  };

  const passwordValid = Object.values(passwordChecks).every(Boolean);

  const confirmPasswordFilled =
    formData.confirmPassword.length > 0;

  const passwordsMatch =
    confirmPasswordFilled &&
    formData.password === formData.confirmPassword;

  /* ================= SUBMIT ================= */

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError("");

    if (!passwordValid) {
      setError(
        "Password must contain at least 8 characters, uppercase, lowercase, number, and special character."
      );
      return;
    }

    if (formData.password !== formData.confirmPassword) {
      setError("Passwords do not match.");
      return;
    }

    setLoading(true);

    try {
      await register(
        formData.name,
        formData.email,
        formData.password
      );

      navigate("/login", {
        state: {
          message:
            "Account created successfully. Please sign in.",
        },
      });
    } catch (error) {
      console.error(error);

      setError(
        error.response?.data?.detail ||
          "Unable to create your account."
      );
    } finally {
      setLoading(false);
    }
  };

  /* ================= PASSWORD CHECK COMPONENT ================= */

  return (
    <div className="h-screen overflow-hidden bg-white flex">

      {/* ====================================================== */}
      {/* LEFT SECTION */}
      {/* ====================================================== */}

      <section className="hidden lg:flex lg:w-[43%] xl:w-[42%] h-screen bg-gradient-to-br from-[#faf8ff] via-[#f7f3ff] to-[#eee7ff] px-10 xl:px-14 py-7 flex-col">

        {/* BRAND */}

        <div className="flex items-center gap-3">
          <div className="w-11 h-11 rounded-xl bg-white border border-violet-200 shadow-sm flex items-center justify-center text-violet-600">
            <BarChart3 size={23} />
          </div>

          <div>
            <h2 className="text-xl font-bold text-slate-950 tracking-tight">
              GitScrapper
            </h2>

            <p className="text-sm text-slate-500">
              AI Code Intelligence
            </p>
          </div>
        </div>

        {/* HERO */}

        <div className="mt-16 xl:mt-[14vh] max-w-xl">

          <h1 className="text-[43px] xl:text-[49px] font-extrabold leading-[1.02] tracking-[-2px] text-slate-950">
            Start understanding

            <span className="block text-violet-600">
              GitHub repositories
            </span>

            <span className="block">
              in minutes
            </span>
          </h1>

          <p className="mt-6 text-[15px] leading-6 text-slate-500 max-w-lg">
            Create your GitScrapper account and use
            AI-powered repository intelligence to
            understand complex codebases, architecture,
            dependencies, and code quality.
          </p>

          {/* FEATURES */}

          <div className="mt-8 space-y-4">

            {/* FEATURE 1 */}

            <div className="flex items-start gap-3">
              <div className="w-10 h-10 shrink-0 rounded-xl bg-violet-100 border border-violet-200 flex items-center justify-center text-violet-600">
                <GitBranch size={19} />
              </div>

              <div>
                <h3 className="font-semibold text-sm text-slate-950">
                  Repository Intelligence
                </h3>

                <p className="mt-0.5 text-[13px] leading-5 text-slate-500 max-w-sm">
                  Explore structure, technologies,
                  dependencies, and architecture.
                </p>
              </div>
            </div>

            {/* FEATURE 2 */}

            <div className="flex items-start gap-3">
              <div className="w-10 h-10 shrink-0 rounded-xl bg-violet-100 border border-violet-200 flex items-center justify-center text-violet-600">
                <BarChart3 size={19} />
              </div>

              <div>
                <h3 className="font-semibold text-sm text-slate-950">
                  Deep Analysis
                </h3>

                <p className="mt-0.5 text-[13px] leading-5 text-slate-500 max-w-sm">
                  Understand complexity and code quality
                  across your entire repository.
                </p>
              </div>
            </div>

            {/* FEATURE 3 */}

            <div className="flex items-start gap-3">
              <div className="w-10 h-10 shrink-0 rounded-xl bg-violet-100 border border-violet-200 flex items-center justify-center text-violet-600">
                <Zap size={19} />
              </div>

              <div>
                <h3 className="font-semibold text-sm text-slate-950">
                  AI-Powered Analysis
                </h3>

                <p className="mt-0.5 text-[13px] leading-5 text-slate-500 max-w-sm">
                  Turn thousands of files into understandable
                  developer insights.
                </p>
              </div>
            </div>

            {/* FEATURE 4 */}

            <div className="flex items-start gap-3">
              <div className="w-10 h-10 shrink-0 rounded-xl bg-violet-100 border border-violet-200 flex items-center justify-center text-violet-600">
                <ShieldCheck size={19} />
              </div>

              <div>
                <h3 className="font-semibold text-sm text-slate-950">
                  Secure Workspace
                </h3>

                <p className="mt-0.5 text-[13px] leading-5 text-slate-500 max-w-sm">
                  Keep your analysis history organized
                  under your own account.
                </p>
              </div>
            </div>

          </div>
        </div>
      </section>


      {/* ====================================================== */}
      {/* RIGHT SECTION */}
      {/* ====================================================== */}

      <section className="flex-1 h-screen flex flex-col px-5 sm:px-8 lg:px-10 py-6">

        {/* TOP RIGHT LINK */}

        <div className="flex justify-end shrink-0">
          <p className="text-sm text-slate-500">
            Already have an account?

            <Link
              to="/login"
              className="ml-2 font-semibold text-violet-600 hover:text-violet-700 transition-colors"
            >
              Sign in
            </Link>
          </p>
        </div>


        {/* FORM AREA */}

        <div className="flex-1 flex items-center justify-center">

          <div className="w-full max-w-[600px]">

            {/* REGISTER CARD */}

            <div className="bg-white border border-slate-200 rounded-2xl shadow-[0_18px_50px_rgba(15,23,42,0.07)] px-7 sm:px-9 py-5">

              {/* HEADING */}

              <div className="mb-4">

                <h1 className="text-[28px] font-bold tracking-tight text-slate-950">
                  Create your account
                </h1>

                <p className="mt-1.5 text-sm text-slate-500">
                  Start exploring GitHub repositories
                  with GitScrapper
                </p>

              </div>


              {/* ERROR */}

              {error && (
                <div className="mb-4 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-600">
                  {error}
                </div>
              )}


              {/* FORM */}

              <form
                onSubmit={handleSubmit}
                className="space-y-2.5"
              >

                {/* NAME */}

                <div>
                  <label
                    htmlFor="name"
                    className="block mb-1.5 text-sm font-semibold text-slate-800"
                  >
                    Full name
                  </label>

                  <div className="flex h-11 rounded-xl border border-slate-300 bg-white overflow-hidden focus-within:border-violet-500 focus-within:ring-2 focus-within:ring-violet-100 transition">

                    <div className="w-12 shrink-0 flex items-center justify-center border-r border-slate-200 text-slate-400">
                      <User size={18} />
                    </div>

                    <input
                      id="name"
                      name="name"
                      type="text"
                      placeholder="John Doe"
                      value={formData.name}
                      onChange={handleChange}
                      required
                      className="flex-1 px-4 outline-none text-sm text-slate-900 placeholder:text-slate-400"
                    />

                  </div>
                </div>


                {/* EMAIL */}

                <div>
                  <label
                    htmlFor="email"
                    className="block mb-1.5 text-sm font-semibold text-slate-800"
                  >
                    Email address
                  </label>

                  <div className="flex h-11 rounded-xl border border-slate-300 bg-white overflow-hidden focus-within:border-violet-500 focus-within:ring-2 focus-within:ring-violet-100 transition">

                    <div className="w-12 shrink-0 flex items-center justify-center border-r border-slate-200 text-slate-400">
                      <Mail size={18} />
                    </div>

                    <input
                      id="email"
                      name="email"
                      type="email"
                      placeholder="you@example.com"
                      value={formData.email}
                      onChange={handleChange}
                      required
                      className="flex-1 px-4 outline-none text-sm text-slate-900 placeholder:text-slate-400"
                    />

                  </div>
                </div>


                {/* PASSWORD */}

                <div>
                  <label
                    htmlFor="password"
                    className="block mb-1.5 text-sm font-semibold text-slate-800"
                  >
                    Password
                  </label>

                  <div className="flex h-11 rounded-xl border border-slate-300 bg-white overflow-hidden focus-within:border-violet-500 focus-within:ring-2 focus-within:ring-violet-100 transition">

                    <div className="w-12 shrink-0 flex items-center justify-center border-r border-slate-200 text-slate-400">
                      <Lock size={18} />
                    </div>

                    <input
                      id="password"
                      name="password"
                      type={
                        showPassword
                          ? "text"
                          : "password"
                      }
                      placeholder="Create a password"
                      value={formData.password}
                      onChange={handleChange}
                      required
                      className="flex-1 px-4 outline-none text-sm text-slate-900 placeholder:text-slate-400"
                    />

                    <button
                      type="button"
                      onClick={() =>
                        setShowPassword(!showPassword)
                      }
                      className="w-11 flex items-center justify-center text-slate-400 hover:text-slate-600"
                    >
                      {showPassword ? (
                        <EyeOff size={18} />
                      ) : (
                        <Eye size={18} />
                      )}
                    </button>

                  </div>


                  {/* PASSWORD REQUIREMENTS */}

                  {formData.password.length > 0 && (
                    <div className="mt-2 grid grid-cols-2 sm:grid-cols-3 gap-x-3 gap-y-1">

                      <PasswordCheck valid={passwordChecks.length}>
                        8+ characters
                      </PasswordCheck>

                      <PasswordCheck valid={passwordChecks.uppercase}>
                        Uppercase
                      </PasswordCheck>

                      <PasswordCheck valid={passwordChecks.lowercase}>
                        Lowercase
                      </PasswordCheck>

                      <PasswordCheck valid={passwordChecks.number}>
                        Number
                      </PasswordCheck>

                      <PasswordCheck valid={passwordChecks.special}>
                        Special character
                      </PasswordCheck>

                    </div>
                  )}

                </div>


                {/* CONFIRM PASSWORD */}

                <div>
                  <label
                    htmlFor="confirmPassword"
                    className="block mb-1.5 text-sm font-semibold text-slate-800"
                  >
                    Confirm password
                  </label>

                  <div
                    className={`flex h-11 rounded-xl border bg-white overflow-hidden transition ${
                      passwordsMatch
                        ? "border-emerald-500 ring-2 ring-emerald-100"
                        : confirmPasswordFilled &&
                          !passwordsMatch
                        ? "border-red-400 ring-2 ring-red-100"
                        : "border-slate-300 focus-within:border-violet-500 focus-within:ring-2 focus-within:ring-violet-100"
                    }`}
                  >

                    <div
                      className={`w-12 shrink-0 flex items-center justify-center border-r ${
                        passwordsMatch
                          ? "border-emerald-200 text-emerald-500"
                          : "border-slate-200 text-slate-400"
                      }`}
                    >
                      <Lock size={18} />
                    </div>

                    <input
                      id="confirmPassword"
                      name="confirmPassword"
                      type={
                        showConfirmPassword
                          ? "text"
                          : "password"
                      }
                      placeholder="Confirm your password"
                      value={formData.confirmPassword}
                      onChange={handleChange}
                      required
                      className="flex-1 px-4 outline-none text-sm text-slate-900 placeholder:text-slate-400"
                    />

                    {/* MATCH CHECK */}

                    {passwordsMatch && (
                      <div className="w-10 flex items-center justify-center text-emerald-500">
                        <Check size={19} strokeWidth={2.5} />
                      </div>
                    )}

                    <button
                      type="button"
                      onClick={() =>
                        setShowConfirmPassword(
                          !showConfirmPassword
                        )
                      }
                      className="w-11 flex items-center justify-center text-slate-400 hover:text-slate-600"
                    >
                      {showConfirmPassword ? (
                        <EyeOff size={18} />
                      ) : (
                        <Eye size={18} />
                      )}
                    </button>

                  </div>

                  {/* MATCH MESSAGE */}

                  {passwordsMatch && (
                    <p className="mt-1 text-[11px] text-emerald-600 flex items-center gap-1">
                      <Check size={12} />
                      Passwords match
                    </p>
                  )}

                  {confirmPasswordFilled &&
                    !passwordsMatch && (
                      <p className="mt-1 text-[11px] text-red-500 flex items-center gap-1">
                        <X size={12} />
                        Passwords do not match
                      </p>
                    )}

                </div>


                {/* CREATE ACCOUNT */}

                <button
                  type="submit"
                  disabled={loading}
                  className="w-full h-11 mt-2 rounded-xl bg-gradient-to-r from-violet-600 to-purple-600 text-white font-semibold text-sm flex items-center justify-center gap-2 shadow-lg shadow-violet-200 hover:from-violet-700 hover:to-purple-700 transition-all disabled:opacity-60 disabled:cursor-not-allowed"
                >
                  {loading
                    ? "Creating account..."
                    : "Create account"}

                  {!loading && (
                    <ArrowRight size={18} />
                  )}
                </button>

              </form>


              {/* DIVIDER */}

              <div className="flex items-center gap-4 my-3">

                <div className="h-px flex-1 bg-slate-200" />

                <span className="text-xs text-slate-400">
                  or
                </span>

                <div className="h-px flex-1 bg-slate-200" />

              </div>


              {/* GOOGLE */}

              <button
                type="button"
                className="w-full h-11 rounded-xl border border-slate-300 bg-white flex items-center justify-center gap-3 text-sm font-semibold text-slate-800 hover:bg-slate-50 transition"
              >

                {/* GOOGLE SVG */}

                <svg
                  width="18"
                  height="18"
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                >
                  <path
                    fill="#4285F4"
                    d="M21.35 12.27c0-.71-.06-1.39-.18-2.04H12v3.86h5.22a4.46 4.46 0 0 1-1.94 2.93v2.43h3.14c1.84-1.69 2.93-4.18 2.93-7.18Z"
                  />

                  <path
                    fill="#34A853"
                    d="M12 21.8c2.63 0 4.84-.87 6.45-2.35l-3.14-2.43c-.87.58-1.98.92-3.31.92-2.54 0-4.69-1.72-5.46-4.03H3.3v2.51A9.74 9.74 0 0 0 12 21.8Z"
                  />

                  <path
                    fill="#FBBC05"
                    d="M6.54 13.91A5.86 5.86 0 0 1 6.23 12c0-.66.11-1.3.31-1.91V7.58H3.3A9.75 9.75 0 0 0 2.25 12c0 1.57.38 3.05 1.05 4.42l3.24-2.51Z"
                  />

                  <path
                    fill="#EA4335"
                    d="M12 6.06c1.43 0 2.71.49 3.72 1.46l2.79-2.79C16.84 3.18 14.63 2.2 12 2.2a9.74 9.74 0 0 0-8.7 5.38l3.24 2.51C7.31 7.78 9.46 6.06 12 6.06Z"
                  />
                </svg>

                Continue with Google

              </button>


              {/* GITHUB */}

              <button
                type="button"
                className="w-full h-11 mt-2 rounded-xl border border-slate-300 bg-white flex items-center justify-center gap-3 text-sm font-semibold text-slate-800 hover:bg-slate-50 transition"
              >

                {/* GITHUB SVG */}

                <svg
                  width="19"
                  height="19"
                  viewBox="0 0 24 24"
                  fill="currentColor"
                  className="text-slate-900"
                  aria-hidden="true"
                >
                  <path d="M12 .5a12 12 0 0 0-3.79 23.39c.6.11.82-.26.82-.58v-2.25c-3.34.73-4.04-1.61-4.04-1.61-.55-1.39-1.34-1.76-1.34-1.76-1.09-.75.08-.73.08-.73 1.2.08 1.84 1.23 1.84 1.23 1.07 1.83 2.8 1.3 3.49.99.11-.77.42-1.3.76-1.6-2.67-.3-5.47-1.34-5.47-5.94 0-1.31.47-2.38 1.23-3.22-.12-.3-.53-1.52.12-3.18 0 0 1-.32 3.3 1.23a11.47 11.47 0 0 1 6 0c2.29-1.55 3.29-1.23 3.29-1.23.65 1.66.24 2.88.12 3.18.77.84 1.23 1.91 1.23 3.22 0 4.61-2.81 5.63-5.49 5.93.43.37.81 1.1.81 2.22v3.29c0 .32.22.69.83.57A12 12 0 0 0 12 .5Z" />
                </svg>

                Continue with GitHub

              </button>


              {/* SECURITY */}

              <div className="flex items-center justify-center gap-2 mt-3 text-[11px] text-slate-400">

                <ShieldCheck
                  size={15}
                  className="text-violet-500"
                />

                <span>
                  Your data is securely protected
                </span>

              </div>

            </div>


            {/* TERMS */}

            <p className="text-center text-[11px] text-slate-400 mt-3">

              By creating an account, you agree to our

              <span className="text-violet-600 font-medium">
                {" "}Terms of Service
              </span>

              {" "}and

              <span className="text-violet-600 font-medium">
                {" "}Privacy Policy
              </span>

              .

            </p>

          </div>

        </div>

      </section>

    </div>
  );
};

export default Register;