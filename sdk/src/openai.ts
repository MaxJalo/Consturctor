import { ModelError } from "./errors.ts";
import type { ChatMessage, Model, ModelDelta, ModelRequest, TokenUsage, ToolCall } from "./types.ts";

export type OpenAIModelOptions = {
  /** Server root (`http://host:1239`), `/v1`, or a full `/chat/completions` URL. */
  baseUrl: string;
  model: string;
  apiKey?: string;
  temperature?: number;
  timeoutMs?: number;
  headers?: Record<string, string>;
};

export function openaiModel(options: OpenAIModelOptions): Model {
  return new OpenAICompatibleModel(options);
}

class OpenAICompatibleModel implements Model {
  readonly id: string;
  private readonly options: OpenAIModelOptions;

  constructor(options: OpenAIModelOptions) {
    if (!options.baseUrl.trim()) throw new ModelError("baseUrl is required");
    if (!options.model.trim()) throw new ModelError("model is required");
    this.id = options.model;
    this.options = options;
  }

  async *complete(request: ModelRequest, signal: AbortSignal): AsyncIterable<ModelDelta> {
    const timeout = this.options.timeoutMs;
    const signals = timeout ? [signal, AbortSignal.timeout(timeout)] : [signal];
    const response = await fetch(completionsUrl(this.options.baseUrl), {
      method: "POST",
      signal: AbortSignal.any(signals),
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream, application/json",
        ...(this.options.apiKey ? { Authorization: `Bearer ${this.options.apiKey}` } : {}),
        ...this.options.headers,
      },
      body: JSON.stringify({
        model: this.options.model,
        messages: request.messages.map(toOpenAIMessage),
        temperature: this.options.temperature ?? 0,
        stream: true,
        ...(request.tools.length
          ? {
              tools: request.tools.map((tool) => ({
                type: "function",
                function: {
                  name: tool.name,
                  description: tool.description,
                  parameters: tool.parameters,
                },
              })),
            }
          : {}),
      }),
    });

    if (!response.ok) {
      const body = await response.text();
      throw new ModelError(`HTTP ${response.status}: ${body.slice(0, 400)}`, response.status);
    }

    const contentType = response.headers.get("content-type") ?? "";
    if (!contentType.includes("text/event-stream")) {
      yield* deltasFromCompletion(await response.json());
      return;
    }
    if (!response.body) throw new ModelError("Model response has no body");
    yield* parseServerSentEvents(response.body);
  }
}

export function completionsUrl(baseUrl: string): string {
  const trimmed = baseUrl.trim().replace(/\/$/, "");
  if (trimmed.endsWith("/chat/completions")) return trimmed;
  if (trimmed.endsWith("/v1")) return `${trimmed}/chat/completions`;
  return `${trimmed}/v1/chat/completions`;
}

function toOpenAIMessage(message: ChatMessage): Record<string, unknown> {
  if (message.role === "tool") {
    return { role: "tool", tool_call_id: message.toolCallId, content: message.content };
  }
  if (message.role === "assistant" && message.toolCalls?.length) {
    return {
      role: "assistant",
      content: message.content || null,
      tool_calls: message.toolCalls.map((call) => ({
        id: call.id,
        type: "function",
        function: { name: call.name, arguments: call.arguments },
      })),
    };
  }
  return { role: message.role, content: message.content };
}

type CompletionPayload = {
  choices?: Array<{
    message?: { content?: string | null; tool_calls?: OpenAIToolCall[] };
    delta?: { content?: string | null; tool_calls?: OpenAIToolCall[] };
    finish_reason?: string | null;
  }>;
  usage?: { prompt_tokens?: number; completion_tokens?: number };
};

type OpenAIToolCall = {
  index?: number;
  id?: string;
  function?: { name?: string; arguments?: string };
};

function usageFrom(payload: CompletionPayload): TokenUsage | undefined {
  if (!payload.usage) return undefined;
  return {
    inputTokens: payload.usage.prompt_tokens,
    outputTokens: payload.usage.completion_tokens,
  };
}

function* deltasFromCompletion(payload: CompletionPayload): Iterable<ModelDelta> {
  const message = payload.choices?.[0]?.message;
  if (typeof message?.content === "string" && message.content) {
    yield { type: "text", text: message.content };
  }
  for (const [index, call] of (message?.tool_calls ?? []).entries()) {
    yield {
      type: "tool_call",
      index: call.index ?? index,
      id: call.id,
      name: call.function?.name,
      argumentsDelta: call.function?.arguments,
    };
  }
  yield { type: "done", usage: usageFrom(payload) };
}

export async function* parseServerSentEvents(body: ReadableStream<Uint8Array>): AsyncIterable<ModelDelta> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split(/\r?\n/);
      buffer = lines.pop() ?? "";
      for (const line of lines) {
        for (const delta of deltasFromSseLine(line)) yield delta;
      }
    }
    for (const delta of deltasFromSseLine(buffer)) yield delta;
  } finally {
    reader.releaseLock();
  }
}

function deltasFromSseLine(line: string): ModelDelta[] {
  const trimmed = line.trim();
  if (!trimmed.startsWith("data:")) return [];
  const data = trimmed.slice(5).trim();
  if (!data) return [];
  if (data === "[DONE]") return [{ type: "done" }];
  let payload: CompletionPayload;
  try {
    payload = JSON.parse(data) as CompletionPayload;
  } catch {
    return [];
  }
  const choice = payload.choices?.[0];
  const delta = choice?.delta;
  const events: ModelDelta[] = [];
  if (typeof delta?.content === "string" && delta.content) events.push({ type: "text", text: delta.content });
  for (const [position, call] of (delta?.tool_calls ?? []).entries()) {
    events.push({
      type: "tool_call",
      index: call.index ?? position,
      id: call.id,
      name: call.function?.name,
      argumentsDelta: call.function?.arguments,
    });
  }
  if (choice?.finish_reason || payload.usage) events.push({ type: "done", usage: usageFrom(payload) });
  return events;
}

export function assembleToolCalls(parts: Array<Extract<ModelDelta, { type: "tool_call" }>>): ToolCall[] {
  const byIndex = new Map<number, ToolCall>();
  for (const part of parts) {
    const current = byIndex.get(part.index) ?? { id: "", name: "", arguments: "" };
    if (part.id) current.id = part.id;
    if (part.name) current.name += part.name;
    if (part.argumentsDelta) current.arguments += part.argumentsDelta;
    byIndex.set(part.index, current);
  }
  return [...byIndex.entries()]
    .sort((left, right) => left[0] - right[0])
    .map(([, call], index) => ({
      id: call.id || `call_${index + 1}`,
      name: call.name,
      arguments: call.arguments || "{}",
    }));
}
