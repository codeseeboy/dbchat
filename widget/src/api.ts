export type Result = {
  database: string;
  query: string;
  columns?: string[];
  rows?: unknown[][];
  truncated?: boolean;
};
export type ChatReply = {
  conversation_id: string;
  message_id: string;
  answer: string;
  results: Result[];
};
type SavedMessage = { id: string; role: "user" | "assistant"; content: string; queries: Result[] };

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

export class Api {
  token = "";

  constructor(private readonly base: string) {}

  login = (project: string, username: string, password: string) =>
    this.send<{ token: string }>("POST", "/v1/login", { project, username, password });
  logout = () => this.send<void>("POST", "/v1/logout");
  chat = (message: string, conversation_id: string | null) =>
    this.send<ChatReply>("POST", "/v1/chat", { message, conversation_id });
  conversation = (id: string) =>
    this.send<{ messages: SavedMessage[] }>("GET", `/v1/conversations/${encodeURIComponent(id)}`);
  feedback = (message_id: string, rating: "up" | "down") =>
    this.send<void>("POST", "/v1/feedback", { message_id, rating });

  private async send<T>(method: string, path: string, body?: unknown): Promise<T> {
    let response: Response;
    try {
      response = await fetch(this.base + path, {
        method,
        headers: {
          ...(body !== undefined && { "Content-Type": "application/json" }),
          ...(this.token && { Authorization: `Bearer ${this.token}` }),
        },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch {
      throw new ApiError(0, "The service cannot be reached.");
    }
    const data = response.status === 204 ? undefined : await response.json().catch(() => null);
    if (!response.ok) {
      const detail = data?.detail;
      throw new ApiError(response.status, typeof detail === "string" ? detail : "The request failed.");
    }
    return data as T;
  }
}
