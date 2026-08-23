import { useEffect, useRef, useState } from "react";
import { CornerDownLeft, Loader2, Send, User } from "lucide-react";

import { askRepository } from "../../services/repositoryService";

const SUGGESTED_QUESTIONS = [
  "How does this repository work?",
  "Where is authentication implemented?",
  "What happens when a user logs in?",
  "What database does it use and how?",
  "Show me the execution flow of the main API.",
];

const MessageSources = ({ sources = [], onOpenFile }) => {
  if (!sources.length) return null;

  return (
    <div className="mt-2 space-y-1">
      <p className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
        Sources
      </p>
      {sources.map((source, i) => (
        <button
          key={`${source.path}-${source.start_line}-${i}`}
          onClick={() => onOpenFile?.(source.path)}
          className="block max-w-full truncate rounded-md border border-slate-200 bg-white px-2 py-1 text-left font-mono text-[11px] text-slate-500 transition hover:border-purple-300 hover:text-purple-600"
        >
          {source.path}
          {source.end_line > source.start_line
            ? `:${source.start_line}-${source.end_line}`
            : `:${source.start_line}`}
          {source.reason ? ` — ${source.reason}` : ""}
        </button>
      ))}
    </div>
  );
};

const SparkleIcon = () => (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="#9333ea">
    <path d="M12 2l2.4 7.6L22 12l-7.6 2.4L12 22l-2.4-7.6L2 12l7.6-2.4z" />
  </svg>
);

const AssistantMessage = ({ message, onOpenFile }) => (
  <div className="flex gap-3">
    <div className="mt-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-purple-50">
      <SparkleIcon />
    </div>
    <div className="min-w-0 flex-1 rounded-2xl rounded-tl-md border border-slate-200 bg-white px-4 py-3 shadow-sm">
      <p className="whitespace-pre-wrap text-sm leading-relaxed text-slate-800">
        {message.text}
      </p>

      {message.flow?.length > 0 && (
        <ol className="mt-3 space-y-1 border-l-2 border-purple-200 pl-3">
          {message.flow.map((step, i) => (
            <li key={i} className="text-xs leading-relaxed text-slate-600">
              <span className="mr-1.5 font-mono text-purple-600">{i + 1}.</span>
              {step}
            </li>
          ))}
        </ol>
      )}

      <MessageSources sources={message.sources} onOpenFile={onOpenFile} />
    </div>
  </div>
);

const ChatPanel = ({ repositoryId, repoName, onOpenFile }) => {
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const bottomRef = useRef(null);

  // NOTE: state resets per repository via the `key` prop used by the parent.

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, sending]);

  const sendQuestion = async (rawQuestion) => {
    const question = (rawQuestion ?? input).trim();
    if (!question || sending || !repositoryId) return;

    setInput("");
    setError("");
    setMessages((prev) => [...prev, { role: "user", text: question }]);
    setSending(true);

    try {
      const response = await askRepository(repositoryId, question);
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          text: response.answer,
          flow: response.flow || [],
          sources: response.sources || [],
          followUps: response.follow_up_questions || [],
        },
      ]);
    } catch (err) {
      const detail =
        err.response?.data?.detail || "Failed to get an answer. Try again.";
      setError(detail);
    } finally {
      setSending(false);
    }
  };

  if (!repositoryId) {
    return (
      <p className="text-sm text-slate-500">
        Index a repository first, then ask questions about how it works.
      </p>
    );
  }

  const lastAssistant = [...messages]
    .reverse()
    .find((m) => m.role === "assistant");

  return (
    <div className="flex h-[560px] flex-col rounded-2xl border border-slate-200 bg-white shadow-sm">
      {/* Thread */}
      <div className="flex-1 space-y-5 overflow-y-auto p-4">
        {messages.length === 0 && !sending && (
          <div className="py-8 text-center">
            <p className="mb-1 text-sm font-medium text-slate-700">
              Ask anything about{" "}
              <span className="text-purple-600">
                {repoName || "this repository"}
              </span>
            </p>
            <p className="mb-4 text-xs text-slate-500">
              Answers are grounded in the indexed source code with citations.
            </p>
            <div className="mx-auto flex max-w-md flex-wrap justify-center gap-2">
              {SUGGESTED_QUESTIONS.map((question) => (
                <button
                  key={question}
                  onClick={() => sendQuestion(question)}
                  className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs text-slate-600 transition hover:border-purple-300 hover:text-purple-600"
                >
                  {question}
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.map((message, i) =>
          message.role === "user" ? (
            <div key={i} className="flex justify-end gap-3">
              <div className="max-w-[80%] rounded-2xl rounded-tr-md bg-gradient-to-r from-violet-600 to-purple-600 px-4 py-2.5 text-sm text-white shadow-sm">
                {message.text}
              </div>
              <div className="mt-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-slate-100">
                <User size={13} className="text-slate-500" />
              </div>
            </div>
          ) : (
            <AssistantMessage
              key={i}
              message={message}
              onOpenFile={onOpenFile}
            />
          )
        )}

        {sending && (
          <div className="flex gap-3">
            <div className="mt-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-purple-50">
              <Loader2 size={13} className="animate-spin text-purple-600" />
            </div>
            <div className="rounded-2xl rounded-tl-md border border-slate-200 bg-white px-4 py-3">
              <p className="text-xs text-slate-500">
                Retrieving relevant code and reasoning…
              </p>
            </div>
          </div>
        )}

        <div ref={bottomRef} />
      </div>

      {/* Follow-ups */}
      {lastAssistant?.followUps?.length > 0 && !sending && (
        <div className="flex flex-wrap gap-1.5 border-t border-slate-100 px-4 pt-2">
          {lastAssistant.followUps.map((question, i) => (
            <button
              key={i}
              onClick={() => sendQuestion(question)}
              className="rounded-full border border-slate-200 px-2.5 py-1 text-[11px] text-slate-500 transition hover:border-purple-300 hover:text-purple-600"
            >
              {question}
            </button>
          ))}
        </div>
      )}

      {error && (
        <p className="px-4 pt-2 text-xs text-red-600">{error}</p>
      )}

      {/* Input */}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          sendQuestion();
        }}
        className="flex items-center gap-2 p-3"
      >
        <div className="relative flex-1">
          <input
            value={input}
            onChange={(event) => setInput(event.target.value)}
            placeholder="e.g. How does payment processing work?"
            disabled={sending}
            className="w-full rounded-xl border border-slate-200 bg-white px-4 py-2.5 pr-10 text-sm text-slate-800 placeholder:text-slate-400 focus:border-purple-400 focus:outline-none focus:ring-4 focus:ring-purple-100 disabled:opacity-60"
          />
          <CornerDownLeft
            size={14}
            className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-300"
          />
        </div>
        <button
          type="submit"
          disabled={sending || !input.trim()}
          className="flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-r from-violet-600 to-purple-600 text-white shadow-sm transition hover:from-violet-700 hover:to-purple-700 disabled:opacity-40"
        >
          <Send size={15} />
        </button>
      </form>
    </div>
  );
};

export default ChatPanel;
