import { Agent } from "@cursor/sdk";
import { readFileSync, writeSync } from "node:fs";
import * as readline from "node:readline";
import { stdin, stdout } from "node:process";
import { randomUUID } from "node:crypto";

type ModelParam = { id: string; value: string };

type RunCommand = {
  type: "run" | "send";
  id?: string;
  prompt: string;
  model?: string;
  modelParams?: ModelParam[];
  cwd?: string;
  readFiles?: boolean;
  images?: Array<{ path: string; mimeType?: string }>;
};

type SessionCommand = {
  type: "session";
  model?: string;
  modelParams?: ModelParam[];
  cwd?: string;
  readFiles?: boolean;
};

function loadImages(command: RunCommand): Array<{ data: string; mimeType: string }> {
  const images: Array<{ data: string; mimeType: string }> = [];
  for (const item of command.images || []) {
    if (!item?.path) continue;
    const data = readFileSync(item.path).toString("base64");
    const mimeType = item.mimeType || (item.path.toLowerCase().endsWith(".png") ? "image/png" : "image/jpeg");
    images.push({ data, mimeType });
  }
  return images;
}

function emit(payload: Record<string, unknown>): void {
  // writeSync: stdout.write may keep the last line buffered when the process exits.
  writeSync(stdout.fd, `${JSON.stringify(payload)}\n`);
}

function safeError(error: unknown): string {
  if (error instanceof Error) return error.message;
  return String(error || "Unknown error");
}

function recordFrom(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

const PREVIEW_LIMIT = 4000;

function preview(value: unknown): string {
  if (value === undefined || value === null) return "";
  let text: string;
  if (typeof value === "string") {
    text = value;
  } else {
    try {
      text = JSON.stringify(value, null, 1);
    } catch {
      text = String(value);
    }
  }
  return text.length > PREVIEW_LIMIT ? `${text.slice(0, PREVIEW_LIMIT)}\n… (ещё ${text.length - PREVIEW_LIMIT} симв.)` : text;
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * The local SDK keeps agent state in a shared SQLite database. Parallel runs
 * can hit SQLITE_BUSY; it is transient, so retry with backoff.
 */
async function withDbLockRetry<T>(op: () => Promise<T>, attempts = 6): Promise<T> {
  let lastError: unknown;
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    try {
      return await op();
    } catch (error) {
      const message = safeError(error).toLowerCase();
      const locked =
        message.includes("database is locked") ||
        message.includes("sqlite_busy") ||
        message.includes("unable to open database file");
      if (!locked || attempt === attempts) throw error;
      lastError = error;
      await delay(Math.min(250 * 2 ** (attempt - 1), 3000));
    }
  }
  throw lastError;
}

type SdkAgent = Awaited<ReturnType<typeof Agent.create>>;

function modelSelection(model: string, params: ModelParam[]) {
  const usable = params.filter((item) => item && item.id);
  return usable.length ? { id: model, params: usable } : { id: model };
}

type ActiveRun = { id: string; run: { cancel(): Promise<void> } | null; cancelled: boolean };
let activeRun: ActiveRun | null = null;

function cancelActive(id?: string): void {
  const current = activeRun;
  if (!current || (id && current.id !== id)) return;
  current.cancelled = true;
  void current.run?.cancel().catch(() => undefined);
}

async function runTurn(agent: SdkAgent, command: RunCommand): Promise<void> {
  const id = command.id || randomUUID();
  if (!command.prompt?.trim()) {
    emit({ type: "done", id, status: "error", answer: "Пустой запрос" });
    return;
  }
  let answer = "";
  // Only the text after the last tool call is the answer; earlier text is narration.
  let lastAssistant = "";
  // Text between two thinking/tool events: one complete version of the answer.
  let segment = "";
  const closeSegment = () => {
    if (segment.trim()) emit({ type: "segment_end", id, text: segment });
    segment = "";
  };
  const active: ActiveRun = { id, run: null, cancelled: false };
  activeRun = active;
  try {
    const images = loadImages(command);
    const message = images.length ? { text: command.prompt, images } : command.prompt;
    const run = await withDbLockRetry(() =>
      agent.send(message as never, { mode: "agent", local: { force: true } } as never),
    );
    active.run = run;
    if (active.cancelled) void run.cancel().catch(() => undefined);
    for await (const event of run.stream()) {
      if (event.type === "assistant") {
        for (const block of event.message.content) {
          if (block.type === "text" && block.text) {
            answer += block.text;
            lastAssistant += block.text;
            segment += block.text;
            emit({ type: "text", id, text: block.text });
          }
        }
      } else if (event.type === "system") {
        const model = event.model && typeof event.model === "object" ? String(event.model.id || "") : "";
        emit({ type: "system", id, tools: event.tools || [], model });
      } else if (event.type === "user") {
        const text = event.message.content.map((block) => (block.type === "text" ? block.text : "")).join("");
        if (text) emit({ type: "user", id, text });
      } else if (event.type === "tool_call") {
        closeSegment();
        lastAssistant = "";
        const rec = event as unknown as Record<string, unknown>;
        emit({
          type: "tool_call",
          id,
          callId: String(rec.call_id || ""),
          tool: String(rec.name || rec.type || ""),
          status: String(rec.status || ""),
          args: recordFrom(rec.args || rec.arguments),
          result: preview(rec.result),
        });
      } else if (event.type === "thinking") {
        closeSegment();
        const rec = event as unknown as Record<string, unknown>;
        emit({
          type: "thinking",
          id,
          text: String(rec.text || ""),
          ms: Number(rec.thinking_duration_ms || 0) || undefined,
        });
      }
    }
    closeSegment();
    const result = await run.wait();
    const status = String(result.status || "").toLowerCase();
    const finalAnswer = lastAssistant.trim() || answer.trim() || String(result.result || "");
    emit({
      type: "done",
      id,
      status: status === "finished" || status === "success" || !status ? "ok" : active.cancelled ? "cancelled" : status,
      answer: finalAnswer,
      error: result.error ? [result.error.code, result.error.message].filter(Boolean).join(": ") : "",
    });
  } catch (error) {
    closeSegment();
    emit({ type: "done", id, status: active.cancelled ? "cancelled" : "error", answer: lastAssistant || answer, error: safeError(error) });
  } finally {
    if (activeRun === active) activeRun = null;
  }
}

async function createAgent(command: { model?: string; modelParams?: ModelParam[]; cwd?: string; readFiles?: boolean }): Promise<SdkAgent> {
  const apiKey = process.env.CURSOR_API_KEY || "";
  if (!apiKey.trim()) throw new Error("CURSOR_API_KEY не задан");
  const model = command.model || process.env.CURSOR_SDK_MODEL || "composer-2.5";
  const options: Record<string, unknown> = {
    apiKey,
    model: modelSelection(model, command.modelParams || []),
    mode: "agent",
    local: { cwd: command.cwd || process.cwd(), settingSources: [] },
  };
  // undefined tools = the model's full default toolset, the same one the IDE agent gets.
  // An empty list is reserved for image recognition, which only looks at the attached pictures.
  if (command.readFiles === false) options.tools = [];
  return withDbLockRetry(() => Agent.create(options as never));
}

async function runAgent(command: RunCommand): Promise<void> {
  const id = command.id || randomUUID();
  let agent: SdkAgent | undefined;
  try {
    agent = await createAgent(command);
    emit({ type: "agent", id, agentId: recordFrom(agent).agentId ?? "" });
    await runTurn(agent, command);
  } catch (error) {
    emit({ type: "done", id, status: "error", answer: safeError(error) });
  } finally {
    try {
      await agent?.close();
    } catch {
      // The run already has its terminal status.
    }
  }
}

/**
 * Stdin as a queue. «cancel» lines are handled as soon as they arrive, even
 * while a turn is streaming; everything else waits for its turn.
 */
function commandQueue(): AsyncIterator<string> {
  const queued: string[] = [];
  const waiting: Array<(value: IteratorResult<string>) => void> = [];
  let ended = false;
  const rl = readline.createInterface({ input: stdin, crlfDelay: Infinity });
  rl.on("line", (line: string) => {
    const text = line.trim();
    if (!text) return;
    try {
      const parsed = JSON.parse(text) as { type?: string; id?: string };
      if (parsed.type === "cancel") {
        cancelActive(parsed.id);
        return;
      }
    } catch {
      // Malformed lines go to the consumer, which reports them.
    }
    const next = waiting.shift();
    if (next) next({ value: text, done: false });
    else queued.push(text);
  });
  rl.on("close", () => {
    // One-shot «run» closes stdin right after the command, so closing must not cancel.
    ended = true;
    while (waiting.length) (waiting.shift() as (value: IteratorResult<string>) => void)({ value: undefined, done: true });
  });
  return {
    next: () => {
      if (queued.length) return Promise.resolve({ value: queued.shift() as string, done: false });
      if (ended) return Promise.resolve({ value: undefined, done: true });
      return new Promise((resolve) => waiting.push(resolve));
    },
  };
}

async function runSession(
  command: SessionCommand,
  lines: AsyncIterator<string>,
): Promise<void> {
  let agent: SdkAgent | undefined;
  try {
    agent = await createAgent(command);
    emit({ type: "session", status: "ok", agentId: recordFrom(agent).agentId ?? "" });
  } catch (error) {
    emit({ type: "session", status: "error", answer: safeError(error) });
    return;
  }
  if (!agent) return;
  try {
    while (true) {
      const next = await lines.next();
      if (next.done) break;
      const line = String(next.value || "").trim();
      if (!line) continue;
      let follow: RunCommand & { type?: string };
      try {
        follow = JSON.parse(line) as RunCommand;
      } catch (error) {
        emit({ type: "done", status: "error", answer: `Bad JSON command: ${safeError(error)}` });
        continue;
      }
      if (follow.type === "close") break;
      if (follow.type !== "send") continue;
      await runTurn(agent, follow);
    }
  } finally {
    try {
      await agent.close();
    } catch {
      // The turns already reported their status.
    }
  }
}

async function main(): Promise<void> {
  emit({ type: "ready" });
  const lines = commandQueue();
  const first = await lines.next();
  if (first.done || !String(first.value || "").trim()) return;
  let command: RunCommand | SessionCommand;
  try {
    command = JSON.parse(String(first.value)) as RunCommand | SessionCommand;
  } catch (error) {
    emit({ type: "done", status: "error", answer: `Bad JSON command: ${safeError(error)}` });
    process.exit(1);
  }
  if (command.type === "session") await runSession(command, lines);
  else if (command.type === "run") await runAgent(command);
  else emit({ type: "done", status: "error", answer: "Неизвестная команда" });
  setTimeout(() => process.exit(0), 50);
}

void main();
