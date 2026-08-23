import { useMemo } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import {
    LayoutDashboard,
    FolderGit2,
    ChartNoAxesCombined,
    Sparkles,
    Bookmark,
    Settings,
    LogOut,
    Bell,
    ChevronDown,
    ArrowLeft,
} from "lucide-react";

import { useAuth } from "../context/auth-context";

const AnalysisDetails = () => {
    const location = useLocation();
    const navigate = useNavigate();

    const { user, userInitials, userPlan } = useAuth();

    const { repository, file, code, analysis } = location.state || {};
    const data = useMemo(
      () => analysis?.analysis || analysis || {},
      [analysis]
    );

    const issueGroups = useMemo(() => {
        const groups = data?.bugs_and_issues || {};
        return ["critical", "high", "medium", "low"]
            .map((severity) => ({
                severity,
                items: Array.isArray(groups[severity]) ? groups[severity] : [],
            }))
            .filter((group) => group.items.length > 0);
    }, [data]);

    const list = (items) =>
        Array.isArray(items) && items.length ? items : [];

    const countIssues = issueGroups.reduce(
        (sum, group) => sum + group.items.length,
        0
    );

    const goBackToRepository = () => {
        navigate("/repositories/workspace", {
            state: {
                repository,
                files: location.state?.files || [],
                file,
            },
        });
    };

    const openAskAI = () => {
        navigate("/chat", {
            state: {
                filePath: file.path,
                code,
                analysis,
                repository,
            },
        });
    };

    const handleLogout = () => {
        // Keep this navigation compatible with the current app.
        navigate("/login");
    };

    if (!file || !analysis) {
        return (
            <div className="flex min-h-screen items-center justify-center bg-slate-50 p-6">
                <div className="max-w-md rounded-2xl border border-slate-200 bg-white p-8 text-center shadow-sm">
                    <Sparkles className="mx-auto text-purple-600" size={36} />
                    <h1 className="mt-4 text-xl font-bold text-slate-900">
                        Analysis not available
                    </h1>
                    <p className="mt-2 text-sm leading-6 text-slate-500">
                        Open an analyzed file from a repository workspace to view
                        its full AI analysis.
                    </p>
                    <button
                        onClick={() => navigate("/dashboard")}
                        className="mt-5 rounded-xl bg-purple-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-purple-700"
                    >
                        Back to Dashboard
                    </button>
                </div>
            </div>
        );
    }

    return (
        <div className="min-h-screen bg-slate-50 text-slate-900">
            {/* Same application sidebar used by the Repository section */}
            <aside className="fixed inset-y-0 left-0 z-30 hidden w-[270px] border-r border-slate-200 bg-white lg:block">
                <div className="flex h-full flex-col p-5">
                    <button
                        onClick={() => navigate("/dashboard")}
                        className="flex items-center gap-3 text-left"
                    >
                        <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-purple-50 text-purple-600">
                            <ChartNoAxesCombined size={23} />
                        </div>
                        <div>
                            <p className="text-lg font-bold text-slate-900">
                                GitScrapper
                            </p>
                            <p className="text-xs text-slate-500">
                                AI Code Intelligence
                            </p>
                        </div>
                    </button>

                    <nav className="mt-10 space-y-2">
                        <button
                            onClick={() => navigate("/dashboard")}
                            className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 hover:bg-slate-50"
                        >
                            <LayoutDashboard size={19} />
                            Dashboard
                        </button>

                        <button
                            onClick={() => navigate("/repositories")}
                            className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 hover:bg-slate-50"
                        >
                            <FolderGit2 size={19} />
                            Repositories
                        </button>

                        <button
                            onClick={() => navigate("/analyses")}
                            className="flex w-full items-center gap-3 rounded-xl bg-purple-50 px-4 py-3 text-sm font-semibold text-purple-600"
                        >
                            <ChartNoAxesCombined size={19} />
                            Analyses
                        </button>

                        <button
                            onClick={() => navigate("/insights")}
                            className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 hover:bg-slate-50"
                        >
                            <Sparkles size={19} />
                            Insights
                        </button>

                        <button
                            onClick={openAskAI}
                            className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 hover:bg-slate-50"
                        >
                            <Sparkles size={19} />
                            Ask AI
                        </button>

                        <button
                            className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 hover:bg-slate-50"
                        >
                            <Bookmark size={19} />
                            Bookmarks
                        </button>

                        <button
                            className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 hover:bg-slate-50"
                        >
                            <Settings size={19} />
                            Settings
                        </button>
                    </nav>

                    <div className="mt-auto">
                        <div className="mb-6 rounded-2xl border border-purple-100 bg-purple-50 p-5 text-center">
                            <p className="text-sm font-bold text-slate-900">
                                Upgrade to Pro
                            </p>
                            <p className="mt-2 text-xs leading-5 text-slate-500">
                                Unlock advanced repository insights and more AI power.
                            </p>
                            <button className="mt-4 w-full rounded-xl bg-purple-600 py-2.5 text-sm font-semibold text-white hover:bg-purple-700">
                                Upgrade Now
                            </button>
                        </div>

                        <button
                            onClick={handleLogout}
                            className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-slate-600 hover:bg-red-50 hover:text-red-600"
                        >
                            <LogOut size={19} />
                            Logout
                        </button>
                    </div>
                </div>
            </aside>

            <main className="min-h-screen lg:ml-[270px]">
                {/* Existing GitScrapper top header */}
                <header className="hidden h-[76px] items-center justify-end border-b border-slate-200 bg-white px-8 lg:flex">
                    <div className="flex items-center gap-5">
                        <Bell size={21} className="text-slate-500" />
                        <div className="h-8 w-px bg-slate-200" />
                        <div className="flex items-center gap-3">
                            <div className="flex h-10 w-10 items-center justify-center rounded-full bg-gradient-to-br from-purple-500 to-violet-700 text-sm font-bold text-white">
                                {userInitials}
                            </div>
                            <div>
                                <p className="text-sm font-semibold">
                                    {user?.name?.trim() || "Developer"}
                                </p>
                                <p className="text-xs font-medium text-purple-600">
                                    {userPlan}
                                </p>
                            </div>
                            <ChevronDown size={17} className="text-slate-400" />
                        </div>
                    </div>
                </header>

                <div className="px-5 pb-12 pt-24 sm:px-8 lg:px-10 lg:pt-8">
                    
                    <div className="mx-auto max-w-6xl space-y-6">
                        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
                            <div>
                                <button
                                    onClick={goBackToRepository}
                                    className="mb-3 inline-flex items-center gap-2 text-sm font-semibold text-slate-500 hover:text-purple-600"
                                >
                                    <ArrowLeft size={17} />
                                    Back to Repository
                                </button>
                                <div className="flex items-center gap-3">
                                    <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-purple-50 text-purple-600">
                                        <Sparkles size={21} />
                                    </div>
                                    <div>
                                        <h1 className="text-2xl font-bold text-slate-900">
                                            AI Code Analysis
                                        </h1>
                                        <p className="mt-1 text-sm text-slate-500">
                                            {file.path || "Selected file"}
                                        </p>
                                    </div>
                                </div>
                            </div>

                            <button
                                onClick={openAskAI}
                                className="inline-flex items-center justify-center gap-2 rounded-xl bg-purple-600 px-5 py-3 text-sm font-semibold text-white shadow-sm hover:bg-purple-700"
                            >
                                <Sparkles size={17} />
                                Ask AI
                            </button>
                        </div>

                        <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
                            <SectionTitle
                                icon={Sparkles}
                                title="Overview"
                                subtitle="The most important things to understand about this file."
                            />

                            <div className="mt-5 grid gap-4 md:grid-cols-2">
                                <InfoCard
                                    title="What this file does"
                                    value={data?.overview?.summary}
                                />
                                <InfoCard
                                    title="Purpose"
                                    value={data?.overview?.purpose}
                                />
                                <InfoCard
                                    title="Responsibility"
                                    value={data?.overview?.responsibility}
                                />
                                <InfoCard
                                    title="Runtime"
                                    value={data?.overview?.runtime_relevance}
                                />
                            </div>
                        </section>

                        <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
                            <SectionTitle
                                icon={ChartNoAxesCombined}
                                title="How the Code Works"
                                subtitle="Understand the workflow, important logic, and data flow."
                            />

                            <div className="mt-5 space-y-4">
                                <InfoCard
                                    title="How it works"
                                    value={data?.code_explanation?.how_it_works}
                                />

                                <div className="grid gap-4 md:grid-cols-2">
                                    <ListCard
                                        title="Important Logic"
                                        items={list(data?.code_explanation?.important_logic)}
                                    />
                                    <ListCard
                                        title="Data Flow"
                                        items={list(data?.code_explanation?.data_flow)}
                                    />
                                </div>

                                <InfoCard
                                    title="Control Flow"
                                    value={data?.code_explanation?.control_flow}
                                />
                            </div>
                        </section>

                        <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
                            <SectionTitle
                                icon={FolderGit2}
                                title="Code Components"
                                subtitle="Functions, classes, types, constants, and exports found in the file."
                            />

                            <div className="mt-5 grid gap-4 md:grid-cols-2">
                                <ListCard title="Functions" items={list(data?.components?.functions)} />
                                <ListCard title="Classes" items={list(data?.components?.classes)} />
                                <ListCard title="Types" items={list(data?.components?.types)} />
                                <ListCard title="Constants" items={list(data?.components?.constants)} />
                                <ListCard title="Exports" items={list(data?.components?.exports)} />
                            </div>
                        </section>

                        <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
                            <SectionTitle
                                icon={FolderGit2}
                                title="Dependencies & Connections"
                                subtitle="Important libraries, APIs, services, frameworks, and repository relationships."
                            />

                            <div className="mt-5 grid gap-4 md:grid-cols-2">
                                <ListCard title="Imports" items={list(data?.connections?.imports)} />
                                <ListCard title="APIs" items={list(data?.connections?.apis)} />
                                <ListCard title="External Services" items={list(data?.connections?.external_services)} />
                                <ListCard title="Frameworks" items={list(data?.connections?.frameworks)} />
                                <ListCard title="Related Concepts" items={list(data?.connections?.related_concepts)} />
                                <ListCard
                                    title="Repository Connections"
                                    items={list(data?.connections?.repository_connections)}
                                />
                            </div>
                        </section>

                        <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
                            <SectionTitle
                                icon={Sparkles}
                                title="Issues & Security"
                                subtitle="Important bugs and security concerns that deserve attention."
                            />

                            <div className="mt-5 grid gap-4 md:grid-cols-2">
                                <div className="rounded-xl border border-slate-200 p-4">
                                    <div className="flex items-center justify-between">
                                        <p className="text-sm font-bold text-slate-900">
                                            Issues Found
                                        </p>
                                        <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-bold text-slate-600">
                                            {countIssues}
                                        </span>
                                    </div>

                                    <div className="mt-4 space-y-3">
                                        {issueGroups.length ? (
                                            issueGroups.map((group) => (
                                                <div key={group.severity}>
                                                    <p className="mb-2 text-xs font-bold uppercase tracking-wide text-slate-400">
                                                        {group.severity}
                                                    </p>
                                                    <div className="space-y-2">
                                                        {group.items.map((item, index) => (
                                                            <div
                                                                key={index}
                                                                className="rounded-lg bg-slate-50 px-3 py-2 text-sm leading-6 text-slate-600"
                                                            >
                                                                {typeof item === "string"
                                                                    ? item
                                                                    : item?.title ||
                                                                      item?.description ||
                                                                      JSON.stringify(item)}
                                                            </div>
                                                        ))}
                                                    </div>
                                                </div>
                                            ))
                                        ) : (
                                            <p className="text-sm text-slate-400">
                                                No issues identified.
                                            </p>
                                        )}
                                    </div>
                                </div>

                                <div className="rounded-xl border border-slate-200 p-4">
                                    <p className="text-sm font-bold text-slate-900">
                                        Security
                                    </p>
                                    <p className="mt-3 text-sm leading-6 text-slate-600">
                                        {data?.security?.summary || "No security summary provided."}
                                    </p>

                                    <div className="mt-4 space-y-3">
                                        <ListCard
                                            title="Vulnerabilities"
                                            items={list(data?.security?.vulnerabilities)}
                                        />
                                        <ListCard
                                            title="Recommendations"
                                            items={list(data?.security?.recommendations)}
                                        />
                                    </div>
                                </div>
                            </div>
                        </section>

                        <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
                            <SectionTitle
                                icon={ChartNoAxesCombined}
                                title="Performance & Testing"
                                subtitle="Complexity, bottlenecks, missing tests, and useful test cases."
                            />

                            <div className="mt-5 grid gap-4 md:grid-cols-2">
                                <div className="rounded-xl border border-slate-200 p-4">
                                    <p className="text-sm font-bold text-slate-900">
                                        Performance
                                    </p>
                                    <p className="mt-3 text-sm leading-6 text-slate-600">
                                        {data?.performance?.summary || "No performance summary provided."}
                                    </p>

                                    <div className="mt-4 grid grid-cols-2 gap-3">
                                        <Metric
                                            label="Time"
                                            value={data?.performance?.time_complexity || "N/A"}
                                        />
                                        <Metric
                                            label="Space"
                                            value={data?.performance?.space_complexity || "N/A"}
                                        />
                                    </div>

                                    <div className="mt-4">
                                        <ListCard
                                            title="Optimization Opportunities"
                                            items={list(data?.performance?.optimization_opportunities)}
                                        />
                                    </div>
                                </div>

                                <div className="rounded-xl border border-slate-200 p-4">
                                    <p className="text-sm font-bold text-slate-900">
                                        Testing
                                    </p>
                                    <p className="mt-3 text-sm leading-6 text-slate-600">
                                        {data?.testing?.summary || "No testing summary provided."}
                                    </p>

                                    <div className="mt-4 space-y-4">
                                        <ListCard
                                            title="Missing Test Cases"
                                            items={list(data?.testing?.missing_test_cases)}
                                        />
                                        <ListCard
                                            title="Suggested Tests"
                                            items={list(data?.testing?.suggested_tests)}
                                        />
                                    </div>
                                </div>
                            </div>
                        </section>

                        <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
                            <SectionTitle
                                icon={Sparkles}
                                title="Recommended Improvements"
                                subtitle="What should be fixed or improved next."
                            />

                            <div className="mt-5 grid gap-4 md:grid-cols-2">
                                <ListCard
                                    title="Immediate Fixes"
                                    items={list(data?.improvements?.immediate)}
                                />
                                <ListCard
                                    title="Recommended Refactoring"
                                    items={list(data?.improvements?.recommended_refactoring)}
                                />
                                <ListCard
                                    title="Best Practices"
                                    items={list(data?.improvements?.best_practices)}
                                />
                                <ListCard
                                    title="Long Term"
                                    items={list(data?.improvements?.long_term)}
                                />
                            </div>
                        </section>

                        <section className="rounded-2xl border border-purple-100 bg-purple-50/50 p-6 shadow-sm">
                            <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
                                <div>
                                    <p className="text-lg font-bold text-slate-900">
                                        Want to understand or modify this code?
                                    </p>
                                    <p className="mt-1 text-sm leading-6 text-slate-600">
                                        Ask AI questions about the file, understand workflows,
                                        or discuss possible code changes.
                                    </p>
                                </div>

                                <button
                                    onClick={openAskAI}
                                    className="inline-flex shrink-0 items-center justify-center gap-2 rounded-xl bg-purple-600 px-5 py-3 text-sm font-semibold text-white hover:bg-purple-700"
                                >
                                    <Sparkles size={17} />
                                    Ask AI
                                </button>
                            </div>
                        </section>
                    </div>

                </div>
            </main>
        </div>
    );
};

const SectionTitle = ({ icon: Icon, title, subtitle }) => (
    <div className="flex items-start gap-3">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-purple-50 text-purple-600">
            <Icon size={18} />
        </div>
        <div>
            <h2 className="text-lg font-bold">{title}</h2>
            <p className="mt-1 text-xs text-slate-500">{subtitle}</p>
        </div>
    </div>
);

const InfoCard = ({ title, value }) => (
    <div className="rounded-xl border border-slate-200 bg-slate-50 p-4">
        <p className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
            {title}
        </p>
        <p className="mt-2 text-sm leading-6 text-slate-700">
            {value || "Not provided."}
        </p>
    </div>
);

const Metric = ({ label, value }) => (
    <div className="rounded-xl border border-slate-200 bg-slate-50 p-4">
        <p className="text-xs text-slate-500">{label}</p>
        <p className="mt-1 text-lg font-bold text-slate-900">{value}</p>
    </div>
);

const ListCard = ({ title, items, empty = "None identified." }) => (
    <div className="rounded-xl border border-slate-200 p-4">
        <p className="text-xs font-bold text-slate-800">{title}</p>
        {items?.length ? (
            <div className="mt-3 space-y-2">
                {items.map((item, i) => (
                    <div
                        key={i}
                        className="rounded-lg bg-slate-50 px-3 py-2 text-sm leading-6 text-slate-600"
                    >
                        {typeof item === "string"
                            ? item
                            : item?.name ||
                              item?.title ||
                              item?.description ||
                              JSON.stringify(item)}
                    </div>
                ))}
            </div>
        ) : (
            <p className="mt-3 text-sm text-slate-400">{empty}</p>
        )}
    </div>
);

export default AnalysisDetails;
