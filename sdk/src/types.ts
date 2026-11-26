export type TokenUsage = {
  inputTokens?: number;
  outputTokens?: number;
};

export type ToolCall = {
  id: string;
  name: string;
  arguments: string;
};

export type ChatMessage =
  | { role: "system" | "user"; content: string }
  | { role: "assistant"; content: string; toolCalls?: ToolCall[] }
  | { role: "tool"; toolCallId: string; name: string; content: string };

export type ToolSpec = {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
};

export type ToolHandler = (args: Record<string, unknown>) => Promise<unknown> | unknown;

export type ToolDefinition = ToolSpec & {
  execute: ToolHandler;
};

export type ModelRequest = {
  messages: ChatMessage[];
  tools: ToolSpec[];
};

export type ModelDelta =
  | { type: "text"; text: string }
  | { type: "tool_call"; index: number; id?: string; name?: string; argumentsDelta?: string }
  | { type: "done"; usage?: TokenUsage };

/** One model call. Any provider implements this and the agent loop stays the same. */
export interface Model {
  readonly id: string;
  complete(request: ModelRequest, signal: AbortSignal): AsyncIterable<ModelDelta>;
}

export type SDKMessage =
  | { type: "assistant"; text: string }
  | {
      type: "tool_call";
      callId: string;
      name: string;
      args: unknown;
      status: "running" | "completed";
      result?: unknown;
    }
  | { type: "status"; status: RunStatus; message?: string };

export type RunStatus = "running" | "finished" | "error" | "cancelled";

export type RunResult = {
  id: string;
  status: Exclude<RunStatus, "running">;
  result: string;
  error?: string;
  usage?: TokenUsage;
};
