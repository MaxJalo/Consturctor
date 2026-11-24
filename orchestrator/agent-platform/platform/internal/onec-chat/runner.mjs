// Чат-бот 1С вкладки «1С Чат-бот» Оркестратора (служебная конфигурация: в списке конфигураций её нет).
//
// Алгоритм одного хода:
//   1. Платформа пишет в stdin одну JSON-строку запроса: prompt (первым ходом — правила чат-бота
//      и сообщение пользователя), attachments, cwd (папка диалога), model, resumeAgentId, title, storeDir.
//   2. Создаём (или продолжаем) локального агента Cursor SDK без плана и без терминала, веба и подагентов:
//      только инструменты 1С и файлы папки диалога — читать вложения и сохранять результаты.
//   3. Сами запускаем mcp_server.py и отдаём его инструменты агенту как customTools: onec_metadata,
//      onec_describe, onec_query, onec_export. Подключение к erp_pm занимает до полутора минут,
//      а у customTools SDK не ограничивает длительность вызова (у mcpServers — ограничивает).
//   4. Транслируем поток SDK в stdout построчным JSON: agent, status, thinking, assistant, tool_call,
//      usage, done. Строка {"type":"cancel"} в stdin отменяет ход. Каждое обращение к SDK
//      и событие его потока дублируется строкой trace для панели «Взаимодействие».

import { spawn } from "node:child_process";
import { readFileSync, writeSync } from "node:fs";
import { dirname, join } from "node:path";
import * as readline from "node:readline";
import { fileURLToPath } from "node:url";
import { guardTreeSitter } from "../../tree_sitter_guard.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const treeSitterBlocked = guardTreeSitter(HERE);
if (treeSitterBlocked) process.stderr.write(`tree-sitter отключён: ${treeSitterBlocked}\n`);
const { Agent, CursorAgentError, JsonlLocalAgentStore } = await import("@cursor/sdk");
const DEFAULT_MODEL = "grok-4.7";
// Не сохраняется в агенте: передаётся и при Agent.resume, потому что options общие.
const TOOLS = ["mcp", "read", "edit", "glob", "ls"];
const PREVIEW_STRING_CHARS = 12000;
const PREVIEW_ITEMS = 200;

function emit(payload) {
  writeSync(1, `${JSON.stringify(payload)}\n`);
}

function trace(dir, kind, data, extra = {}) {
  emit({ type: "trace", dir, kind, data, ...extra });
}

function asText(value) {
  if (value === undefined || value === null) return "";
  return typeof value === "string" ? value : JSON.stringify(value);
}

function message(error) {
  return error instanceof Error ? error.message : String(error ?? "Неизвестная ошибка");
}

// model_params из config.json: у grok-4.7 это reasoning_effort, fast и context.
function modelSelection(request) {
  const params = Array.isArray(request.modelParams)
    ? request.modelParams.flatMap((item) =>
        item && typeof item.id === "string" && typeof item.value === "string"
          ? [{ id: item.id, value: item.value }]
          : [],
      )
    : [];
  const id = request.model || DEFAULT_MODEL;
  return params.length ? { id, params } : { id };
}

// Обрезаем каждую строку и массив по отдельности: JSON остаётся разбираемым,
// и карточка инструмента в чате видит структуру даже у огромного ответа.
function compact(value, stringLimit) {
  if (typeof value === "string") {
    return value.length > stringLimit ? `${value.slice(0, stringLimit)}…` : value;
  }
  if (Array.isArray(value)) {
    const items = value.slice(0, PREVIEW_ITEMS).map((item) => compact(item, stringLimit));
    if (value.length > PREVIEW_ITEMS) items.push(`… ещё ${value.length - PREVIEW_ITEMS}`);
    return items;
  }
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, compact(item, stringLimit)]));
  }
  return value;
}

function preview(value, stringLimit = PREVIEW_STRING_CHARS) {
  if (value === undefined || value === null) return undefined;
  return typeof value === "string" ? compact(value, stringLimit) : JSON.stringify(compact(value, stringLimit));
}

function stringEnv(source) {
  const env = {};
  for (const [key, value] of Object.entries(source)) {
    if (typeof value === "string") env[key] = value;
  }
  return env;
}

function onecServer(request) {
  return {
    command: request.python || "python",
    args: [join(HERE, "mcp_server.py")],
    cwd: request.cwd,
    env: stringEnv({
      ...process.env,
      PYTHONIOENCODING: "utf-8",
      PYTHONUTF8: "1",
      TURBOTESTER_SESSION_DIR: request.cwd,
    }),
  };
}

async function connectOnecMcp(server) {
  const child = spawn(server.command, server.args, { cwd: server.cwd, env: server.env, windowsHide: true });
  const pending = new Map();
  let lastId = 0;
  let failure = null;
  const fail = (error) => {
    failure ??= error;
    for (const waiter of pending.values()) waiter.reject(failure);
    pending.clear();
  };
  child.on("error", fail);
  child.on("exit", (code) => fail(new Error(`MCP-сервер 1С завершился (код ${code})`)));
  child.stdin.on("error", () => undefined);
  child.stderr.setEncoding("utf8");
  child.stderr.on("data", (text) => trace("mcp→runner", "stderr", undefined, { text }));
  readline.createInterface({ input: child.stdout, crlfDelay: Infinity }).on("line", (line) => {
    let reply;
    try {
      reply = JSON.parse(line);
    } catch {
      return;
    }
    const waiter = pending.get(reply.id);
    if (!waiter) return;
    pending.delete(reply.id);
    if (reply.error) waiter.reject(new Error(reply.error.message || "Ошибка MCP-сервера"));
    else waiter.resolve(reply.result ?? {});
  });
  const send = (payload) => child.stdin.write(`${JSON.stringify({ jsonrpc: "2.0", ...payload })}\n`);
  const call = (method, params) =>
    new Promise((resolve, reject) => {
      if (failure) return reject(failure);
      const id = ++lastId;
      pending.set(id, { resolve, reject });
      send({ id, method, params });
    });
  const close = () => {
    child.stdin.end();
    child.kill();
  };

  try {
    await call("initialize", {
      protocolVersion: "2024-11-05",
      capabilities: {},
      clientInfo: { name: "onec-chat-runner", version: "1.0.0" },
    });
    send({ method: "notifications/initialized" });
    const { tools = [] } = await call("tools/list", {});
    const customTools = Object.fromEntries(
      tools.map((tool) => [
        tool.name,
        {
          description: tool.description,
          inputSchema: tool.inputSchema,
          execute: async (args) => {
            try {
              const result = await call("tools/call", { name: tool.name, arguments: args ?? {} });
              return { content: result.content ?? [], isError: Boolean(result.isError) };
            } catch (error) {
              return { content: [{ type: "text", text: message(error) }], isError: true };
            }
          },
        },
      ]),
    );
    return { tools: customTools, close };
  } catch (error) {
    close();
    throw error;
  }
}

// SDKUserMessage: текст плюс фотографии; без вложений — просто строка промпта.
function userMessage(request) {
  const prompt = String(request.prompt || "").trim();
  const attachments = Array.isArray(request.attachments) ? request.attachments : [];
  if (!attachments.length) return { message: prompt, shown: { prompt } };
  const listing = attachments
    .map((item) => `- ${item.path}${item.image ? " (изображение, приложено к сообщению)" : ""}`)
    .join("\n");
  const text = [prompt, `Вложения пользователя:\n${listing}`].filter(Boolean).join("\n\n");
  const images = attachments
    .filter((item) => item.image)
    .map((item) => ({ data: readFileSync(item.path).toString("base64"), mimeType: item.mime }));
  return {
    message: images.length ? { text, images } : text,
    shown: {
      prompt: text,
      images: attachments
        .filter((item) => item.image)
        .map((item, index) => ({ name: item.name, mimeType: item.mime, base64Chars: images[index].data.length })),
    },
  };
}

async function readRequest(lines) {
  for await (const line of lines) {
    if (line.trim()) return JSON.parse(line);
  }
  throw new Error("Платформа не передала запрос запуска");
}

async function main() {
  const lines = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  const iterator = lines[Symbol.asyncIterator]();
  const request = await readRequest({ [Symbol.asyncIterator]: () => iterator });

  const apiKey = (process.env.CURSOR_API_KEY || "").trim();
  if (!apiKey) throw new Error("CURSOR_API_KEY не задан в backend/.env");
  const { message: sdkMessage, shown } = userMessage(request);
  if (!shown.prompt) throw new Error("Пустой промпт");

  const server = onecServer(request);
  const mcp = await connectOnecMcp(server);
  trace("mcp→runner", "инструменты", { tools: Object.keys(mcp.tools) });

  const options = {
    apiKey,
    model: modelSelection(request),
    name: request.title || undefined,
    tools: TOOLS,
    local: {
      cwd: request.cwd,
      settingSources: [],
      customTools: mcp.tools,
      // Хранилище SQLite по умолчанию на этой машине не открывает свою базу в конце хода
      // («unable to open database file»): ход не завершается, и SDK повторяет его по таймауту.
      ...(request.storeDir ? { store: new JsonlLocalAgentStore(request.storeDir) } : {}),
    },
  };
  const described = {
    apiKey: "***",
    model: options.model,
    name: options.name,
    tools: options.tools,
    local: {
      cwd: options.local.cwd,
      settingSources: options.local.settingSources,
      customTools: Object.keys(options.local.customTools),
      store: request.storeDir ? `JsonlLocalAgentStore(${request.storeDir})` : "по умолчанию",
    },
    onecMcp: { command: server.command, args: server.args, cwd: server.cwd },
  };

  emit({ type: "status", text: request.resumeAgentId ? "Продолжаю диалог…" : "Запускаю чат-бота 1С…" });
  let agent;
  try {
    if (request.resumeAgentId) {
      trace("runner→sdk", "Agent.resume", { agentId: request.resumeAgentId, options: described });
      agent = await Agent.resume(request.resumeAgentId, options);
    } else {
      trace("runner→sdk", "Agent.create", described);
      agent = await Agent.create(options);
    }
  } catch (error) {
    trace("sdk→runner", "ошибка", { message: message(error) });
    if (!request.resumeAgentId) {
      mcp.close();
      throw error;
    }
    emit({ type: "status", text: `Прежний диалог недоступен (${message(error)}). Начинаю заново.` });
    trace("runner→sdk", "Agent.create", described);
    agent = await Agent.create(options);
  }
  trace("sdk→runner", "агент", { agentId: agent.agentId });

  try {
    emit({ type: "agent", agentId: agent.agentId });
    const sendOptions = { mode: "agent", local: { force: true } };
    trace("runner→sdk", "agent.send", { ...shown, options: sendOptions }, { text: shown.prompt });
    const run = await agent.send(sdkMessage, sendOptions);
    trace("sdk→runner", "run", { runId: run.id, requestId: run.requestId, status: run.status });
    emit({ type: "status", text: "Работаю с 1С", runId: run.id });

    let cancelled = false;
    (async () => {
      for await (const line of { [Symbol.asyncIterator]: () => iterator }) {
        let command;
        try {
          command = JSON.parse(line);
        } catch {
          continue;
        }
        if (command?.type === "cancel" && !cancelled) {
          cancelled = true;
          emit({ type: "status", text: "Отменяю…" });
          if (run.supports("cancel")) {
            trace("runner→sdk", "run.cancel", { runId: run.id });
            await run.cancel().catch(() => undefined);
          }
        }
      }
    })();

    trace("runner→sdk", "run.stream", { runId: run.id });
    for await (const event of run.stream()) {
      if (event.type === "assistant") {
        const text = event.message.content.map((block) => (block.type === "text" ? block.text : "")).join("");
        const extra = event.message.content.filter((block) => block.type !== "text");
        if (text) trace("sdk→runner", "assistant", undefined, { text, merge: true });
        if (extra.length) trace("sdk→runner", "assistant: блоки", extra);
      } else if (event.type === "thinking") {
        if (event.text) trace("sdk→runner", "thinking", undefined, { text: event.text, merge: true });
      } else {
        trace("sdk→runner", event.type, event);
      }

      if (event.type === "assistant") {
        for (const block of event.message.content) {
          if (block.type === "text" && block.text) emit({ type: "assistant", text: block.text });
        }
      } else if (event.type === "thinking" && event.text) {
        emit({ type: "thinking", text: event.text });
      } else if (event.type === "tool_call") {
        const done = event.status !== "running";
        emit({
          type: "tool_call",
          callId: event.call_id,
          name: event.name,
          status: event.status,
          argsChars: asText(event.args).length,
          resultChars: done ? asText(event.result).length : 0,
          args: preview(event.args),
          result: done ? preview(event.result) : undefined,
        });
      } else if (event.type === "system" && Array.isArray(event.tools)) {
        emit({ type: "status", text: `Инструменты: ${event.tools.length}`, tools: event.tools });
      } else if (event.type === "task" && event.text) {
        emit({ type: "status", text: event.text });
      } else if (event.type === "usage") {
        emit({ type: "usage", usage: event.usage });
      } else if (event.type === "status" && event.message) {
        emit({ type: "status", text: event.message });
      }
    }

    trace("runner→sdk", "run.wait", { runId: run.id });
    const result = await run.wait();
    trace("sdk→runner", "результат хода", {
      status: result.status,
      durationMs: result.durationMs,
      model: result.model,
      usage: result.usage,
      error: result.error,
      result: result.result,
    });
    emit({
      type: "done",
      status: cancelled ? "cancelled" : result.status,
      result: typeof result.result === "string" ? result.result : undefined,
      agentId: agent.agentId,
    });
  } finally {
    trace("runner→sdk", "agent.dispose", { agentId: agent.agentId });
    await agent[Symbol.asyncDispose]().catch(() => undefined);
    mcp.close();
  }
}

main()
  .then(() => process.exit(0))
  .catch((error) => {
    const startup = error instanceof CursorAgentError;
    emit({ type: "error", text: message(error), startup });
    emit({ type: "done", status: "error" });
    process.exit(1);
  });
