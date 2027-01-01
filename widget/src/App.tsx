import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from "react";
import { type Api, ApiError, type Result } from "./api";
import { ChartView } from "./ChartView";
import { pickChart } from "./pickChart";

type Message = { id: string; role: "user" | "assistant"; text: string; results: Result[] };
type Props = { api: Api; project: string; title: string; onClose?: () => void };

const text = (error: unknown) => (error instanceof Error ? error.message : "Something went wrong.");

export function App({ api, project, title, onClose }: Props) {
  // sessionStorage: the login ends when the tab is closed.
  const key = `dbchat:${project}`;
  const [saved, setSaved] = useState<{ token: string; conversation: string | null } | null>(() =>
    JSON.parse(sessionStorage.getItem(key) ?? "null"),
  );
  const [notice, setNotice] = useState("");
  api.token = saved?.token ?? "";

  function save(next: typeof saved, message = "") {
    if (next) sessionStorage.setItem(key, JSON.stringify(next));
    else sessionStorage.removeItem(key);
    setSaved(next);
    setNotice(message);
  }

  return (
    <section className="panel" aria-label={title}>
      <header>
        <h1>{title}</h1>
        {saved && (
          <>
            <button onClick={() => save({ ...saved, conversation: null })}>New chat</button>
            <button
              onClick={() => {
                api.logout().catch(() => {});
                save(null);
              }}
            >
              Log out
            </button>
          </>
        )}
        {onClose && (
          <button aria-label="Close chat" onClick={onClose}>
            ✕
          </button>
        )}
      </header>
      {saved ? (
        <Chat
          api={api}
          conversation={saved.conversation}
          onConversation={(conversation) => save({ ...saved, conversation })}
          onLoggedOut={() => save(null, "Your login has ended. Log in again.")}
        />
      ) : (
        <Login
          api={api}
          project={project}
          notice={notice}
          onLogin={(token) => save({ token, conversation: null })}
        />
      )}
    </section>
  );
}

type LoginProps = {
  api: Api;
  project: string;
  notice: string;
  onLogin: (token: string) => void;
};

function Login({ api, project, notice, onLogin }: LoginProps) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const value = (name: string) => String(data.get(name) ?? "");
    setBusy(true);
    setError("");
    try {
      const { token } = await api.login(
        project || value("project").trim(),
        value("username").trim(),
        value("password"),
      );
      onLogin(token);
    } catch (failure) {
      setError(text(failure));
      setBusy(false);
    }
  }

  return (
    <form className="login" onSubmit={submit}>
      {notice && <p role="status">{notice}</p>}
      {!project && (
        <label>
          Project
          <input name="project" required autoComplete="organization" />
        </label>
      )}
      <label>
        User name
        <input name="username" required autoComplete="username" />
      </label>
      <label>
        Password
        <input name="password" type="password" required autoComplete="current-password" />
      </label>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <button className="primary" disabled={busy}>
        {busy ? "Logging in…" : "Log in"}
      </button>
    </form>
  );
}

type ChatProps = {
  api: Api;
  conversation: string | null;
  onConversation: (id: string | null) => void;
  onLoggedOut: () => void;
};

function Chat({ api, conversation, onConversation, onLoggedOut }: ChatProps) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [draft, setDraft] = useState("");
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState("");
  const shown = useRef<string | null>(null); // the conversation that `messages` belongs to
  const input = useRef<HTMLTextAreaElement>(null);
  const list = useRef<HTMLDivElement>(null);

  function fail(failure: unknown) {
    if (failure instanceof ApiError && failure.status === 401) onLoggedOut();
    else setError(text(failure));
  }

  useEffect(() => {
    if (shown.current === conversation) return;
    shown.current = conversation;
    setMessages([]);
    setError("");
    setWaiting(false);
    if (!conversation) return;
    api.conversation(conversation).then(
      (loaded) => {
        if (shown.current !== conversation) return;
        setMessages(
          loaded.messages.map((m) => ({ id: m.id, role: m.role, text: m.content, results: m.queries })),
        );
      },
      (failure) => {
        if (failure instanceof ApiError && failure.status === 404) onConversation(null);
        else fail(failure);
      },
    );
  }, [conversation]);

  useEffect(() => {
    // Not scrollIntoView, which would also move the website around the widget.
    if (list.current) list.current.scrollTop = list.current.scrollHeight;
  }, [messages, waiting, error]);
  useEffect(() => {
    if (!waiting) input.current?.focus();
  }, [waiting]);

  async function ask() {
    const question = draft.trim();
    if (!question || waiting) return;
    const asked: Message = { id: crypto.randomUUID?.() ?? String(Math.random()), role: "user", text: question, results: [] };
    const before = conversation;
    setMessages((all) => [...all, asked]);
    setDraft("");
    setError("");
    setWaiting(true);
    try {
      const reply = await api.chat(question, before);
      if (shown.current !== before) return; // "New chat" was pressed meanwhile
      shown.current = reply.conversation_id;
      setMessages((all) => [
        ...all,
        { id: reply.message_id, role: "assistant", text: reply.answer, results: reply.results },
      ]);
      if (reply.conversation_id !== before) onConversation(reply.conversation_id);
    } catch (failure) {
      if (shown.current !== before) return;
      setMessages((all) => all.filter((message) => message !== asked));
      setDraft(question);
      fail(failure);
    }
    setWaiting(false);
  }

  function onKeyDown(event: KeyboardEvent) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void ask();
    }
  }

  return (
    <>
      <div className="messages" role="log" ref={list}>
        {messages.length === 0 && !waiting && <p className="hint">Ask a question about your data.</p>}
        {messages.map((message) => (
          <article key={message.id} className={message.role}>
            <Text value={message.text} />
            {message.results.map((result, index) => (
              <ResultView key={index} result={result} open={index === message.results.length - 1} />
            ))}
            {message.role === "assistant" && <Feedback api={api} id={message.id} />}
          </article>
        ))}
        {waiting && <Waiting />}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
      </div>
      <form
        className="ask"
        onSubmit={(event) => {
          event.preventDefault();
          void ask();
        }}
      >
        <textarea
          ref={input}
          aria-label="Your question"
          placeholder="Your question"
          rows={2}
          maxLength={4000}
          value={draft}
          disabled={waiting}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={onKeyDown}
        />
        <button className="primary" disabled={waiting || !draft.trim()}>
          Send
        </button>
      </form>
    </>
  );
}

function Waiting() {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setSeconds((value) => value + 1), 1000);
    return () => clearInterval(timer);
  }, []);
  return (
    <p className="hint">
      <span role="status">Looking up the answer…</span> {seconds} s
    </p>
  );
}

/** Shows the few kinds of Markdown that LLMs often write. The rest stays plain text, never HTML. */
function Text({ value }: { value: string }) {
  const parts = value.trim().split(/```\w*\n([\s\S]*?)```|((?:^[ \t]*\|.*\|[ \t]*(?:\n|$)){2,})/m);
  return (
    <div className="text">
      {parts.map((part, i) => {
        if (!part?.trim()) return null;
        if (i % 3 === 1) return <pre key={i}>{part.trimEnd()}</pre>;
        if (i % 3 === 2) {
          const lines = part.trim().split("\n").map((line) => line.trim().slice(1, -1).split("|"));
          const rows = lines.filter((line) => !line.every((text) => /^\s*:?-+:?\s*$/.test(text)));
          const [head = [], ...body] = rows.map((row) => row.map((text) => text.trim()));
          return <Table key={i} columns={head} rows={body} />;
        }
        return (
          <p key={i}>
            {part
              .trim()
              .split(/\*\*(.+?)\*\*/)
              .map((text, t) => (t % 2 ? <strong key={t}>{text}</strong> : text))}
          </p>
        );
      })}
    </div>
  );
}

function Table({ columns, rows }: { columns: string[]; rows: unknown[][] }) {
  const isNumber = columns.map((_, c) => rows.some((row) => typeof row[c] === "number"));
  const align = (c: number) => (isNumber[c] ? "number" : undefined);
  return (
    <div className="table" tabIndex={0}>
      <table>
        <thead>
          <tr>
            {columns.map((name, c) => (
              <th key={c} scope="col" className={align(c)}>
                {name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, r) => (
            <tr key={r}>
              {row.map((value, c) => (
                <td key={c} className={align(c)}>
                  {cell(value)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function cell(value: unknown) {
  if (value === null || value === undefined) return "–";
  if (typeof value === "number") return value.toLocaleString(undefined, { maximumFractionDigits: 4, useGrouping: false });
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

function ResultView({ result, open }: { result: Result; open: boolean }) {
  const { columns, rows } = result;
  const query = (
    <>
      <p className="hint">Database: {result.database === "results" ? "earlier results, combined" : result.database}</p>
      <pre>{result.query}</pre>
    </>
  );
  if (!columns || !rows) {
    return (
      <details>
        <summary>Query used</summary>
        {query}
      </details>
    );
  }
  const chart = pickChart(result);
  return (
    <details open={open}>
      <summary>
        {rows.length} {rows.length === 1 ? "row" : "rows"}
        {result.truncated && ", more exist"}
      </summary>
      {chart && <ChartView chart={chart} />}
      <Table columns={columns} rows={rows} />
      <details>
        <summary>Query used</summary>
        {query}
      </details>
    </details>
  );
}

function Feedback({ api, id }: { api: Api; id: string }) {
  const [state, setState] = useState<"" | "up" | "down" | "failed">("");
  const send = (rating: "up" | "down") =>
    api.feedback(id, rating).then(
      () => setState(rating),
      () => setState("failed"),
    );
  return (
    <div className="feedback">
      <button aria-label="Good answer" aria-pressed={state === "up"} onClick={() => send("up")}>
        👍
      </button>
      <button aria-label="Wrong answer" aria-pressed={state === "down"} onClick={() => send("down")}>
        👎
      </button>
      <span role="status">{state === "failed" ? "Not saved" : state && "Thank you"}</span>
    </div>
  );
}
