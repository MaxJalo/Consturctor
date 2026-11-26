import { randomUUID } from "node:crypto";

import { AgentBusyError } from "./errors.ts";
import { assembleToolCalls } from "./openai.ts";
import type {
  ChatMessage,
  Model,
  ModelDelta,
  RunResult,
  RunStatus,
  SDKMessage,
  TokenUsage,
  ToolCall,
  ToolDefinition,
} from "./types.ts";

export type AgentOptions = {
  model: Model;
  systemPrompt?: string;
  tools?: ToolDefinition[];
  /** Model round-trips, including the turns that follow tool results. */
  maxTurns?: number;
};

const DEFAULT_MAX_TURNS = 8;

export class Agent {
  readonly agentId: string;
  readonly model: Model;
  private readonly systemPrompt: string;
  private readonly tools: ToolDefinition[];
  private readonly maxTurns: number;
  private readonly messages: ChatMessage[] = [];
  private active: Run | null = null;
  private closed = false;

  private constructor(options: AgentOptions) {
    if (!options.model) throw new Error("model is required");
    this.agentId = `agent-${randomUUID()}`;
    this.model = options.model;
    this.systemPrompt = options.systemPrompt?.trim() ?? "";
    this.tools = options.tools ?? [];
    this.maxTurns = options.maxTurns ?? DEFAULT_MAX_TURNS;
    if (this.systemPrompt) this.messages.push({ role: "system", content: this.systemPrompt });
  }

  static create(options: AgentOptions): Agent {
    return new Agent(options);
  }

  /** Snapshot of the conversation this agent will send on the next turn. */
  history(): ChatMessage[] {
    return this.messages.map((message) => ({ ...message }));
  }

  send(prompt: string): Run {
    const text = prompt.trim();
    if (!text) throw new Error("prompt is empty");
    if (this.closed) throw new Error("Agent is closed");
    if (this.active && !this.active.settled) throw new AgentBusyError();
    this.messages.push({ role: "user", content: text });
    const run = new Run(`run-${randomUUID()}`);
    this.active = run;
    void this.execute(run).finally(() => {
      if (this.active === run) this.active = null;
    });
    return run;
  }

  close(): void {
    this.closed = true;
    this.active?.cancel();
  }

  private async execute(run: Run): Promise<void> {
    run.push({ type: "status", status: "running" });
    let answer = "";
    const usage: TokenUsage = {};
    try {
      for (let turn = 0; turn < this.maxTurns; turn += 1) {
        if (run.signal.aborted) {
          run.finish({ id: run.id, status: "cancelled", result: answer, usage });
          return;
        }
        const parts: Array<Extract<ModelDelta, { type: "tool_call" }>> = [];
        let turnText = "";
        for await (const delta of this.model.complete(
          {
            messages: this.messages,
            tools: this.tools.map(({ name, description, parameters }) => ({ name, description, parameters })),
          },
          run.signal,
        )) {
          if (run.signal.aborted) {
            run.finish({ id: run.id, status: "cancelled", result: answer, usage });
            return;
          }
          if (delta.type === "text") {
            turnText += delta.text;
            answer += delta.text;
            run.push({ type: "assistant", text: delta.text });
          } else if (delta.type === "tool_call") {
            parts.push(delta);
          } else if (delta.usage) {
            usage.inputTokens = (usage.inputTokens ?? 0) + (delta.usage.inputTokens ?? 0);
            usage.outputTokens = (usage.outputTokens ?? 0) + (delta.usage.outputTokens ?? 0);
          }
        }

        const toolCalls = assembleToolCalls(parts).filter((call) => call.name);
        this.messages.push({ role: "assistant", content: turnText, ...(toolCalls.length ? { toolCalls } : {}) });
        if (!toolCalls.length) {
          run.finish({ id: run.id, status: "finished", result: answer, usage });
          return;
        }
        for (const call of toolCalls) {
          const result = await this.executeTool(call, run);
          if (run.signal.aborted) {
            run.finish({ id: run.id, status: "cancelled", result: answer, usage });
            return;
          }
          this.messages.push({
            role: "tool",
            toolCallId: call.id,
            name: call.name,
            content: typeof result === "string" ? result : JSON.stringify(result),
          });
        }
      }
      run.finish({
        id: run.id,
        status: "error",
        result: answer,
        error: `Stopped after ${this.maxTurns} model turns`,
        usage,
      });
    } catch (error) {
      if (run.signal.aborted) {
        run.finish({ id: run.id, status: "cancelled", result: answer, usage });
        return;
      }
      const message = error instanceof Error ? error.message : String(error);
      run.push({ type: "status", status: "error", message });
      run.finish({ id: run.id, status: "error", result: answer, error: message, usage });
    }
  }

  private async executeTool(call: ToolCall, run: Run): Promise<unknown> {
    let args: Record<string, unknown> = {};
    try {
      const parsed = call.arguments ? JSON.parse(call.arguments) : {};
      args = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : {};
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      run.push({ type: "tool_call", callId: call.id, name: call.name, args: call.arguments, status: "completed", result: message });
      return `Invalid tool arguments: ${message}`;
    }
    run.push({ type: "tool_call", callId: call.id, name: call.name, args, status: "running" });
    const tool = this.tools.find((item) => item.name === call.name);
    if (!tool) {
      const message = `Unknown tool: ${call.name}`;
      run.push({ type: "tool_call", callId: call.id, name: call.name, args, status: "completed", result: message });
      return message;
    }
    try {
      const result = await tool.execute(args);
      run.push({ type: "tool_call", callId: call.id, name: call.name, args, status: "completed", result });
      return result ?? "";
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      run.push({ type: "tool_call", callId: call.id, name: call.name, args, status: "completed", result: message });
      return message;
    }
  }
}

export class Run {
  readonly id: string;
  private readonly events: SDKMessage[] = [];
  private readonly eventWaiters: Array<() => void> = [];
  private readonly resultWaiters: Array<(result: RunResult) => void> = [];
  private result: RunResult | null = null;
  private readonly abort = new AbortController();

  constructor(id: string) {
    this.id = id;
  }

  get signal(): AbortSignal {
    return this.abort.signal;
  }

  get settled(): boolean {
    return this.result !== null;
  }

  push(event: SDKMessage): void {
    if (this.result) return;
    this.events.push(event);
    this.wake();
  }

  finish(result: RunResult): void {
    if (this.result) return;
    this.result = result;
    const last = this.events.at(-1);
    const alreadyTerminal = last?.type === "status" && last.status !== "running";
    if (!alreadyTerminal) {
      this.events.push({ type: "status", status: result.status, message: result.error });
    }
    this.wake();
    const waiters = this.resultWaiters.splice(0);
    for (const waiter of waiters) waiter(result);
  }

  async *stream(): AsyncIterable<SDKMessage> {
    let index = 0;
    while (true) {
      if (index < this.events.length) {
        yield this.events[index];
        index += 1;
        continue;
      }
      if (this.result) return;
      await new Promise<void>((resolve) => this.eventWaiters.push(resolve));
    }
  }

  wait(): Promise<RunResult> {
    if (this.result) return Promise.resolve(this.result);
    return new Promise((resolve) => this.resultWaiters.push(resolve));
  }

  cancel(): void {
    if (this.result) return;
    this.abort.abort();
  }

  private wake(): void {
    const waiters = this.eventWaiters.splice(0);
    for (const waiter of waiters) waiter();
  }
}

export type { RunStatus };
