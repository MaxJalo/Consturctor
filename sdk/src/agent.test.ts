import assert from "node:assert/strict";
import test from "node:test";

import { Agent } from "./agent.ts";
import { AgentBusyError } from "./errors.ts";
import type { Model, ModelDelta, ModelRequest } from "./types.ts";

function scripted(turns: ModelDelta[][]): Model {
  let cursor = 0;
  return {
    id: "scripted",
    async *complete(_request: ModelRequest, signal: AbortSignal) {
      if (signal.aborted) throw new DOMException("aborted", "AbortError");
      const turn = turns[cursor] ?? [];
      cursor += 1;
      for (const delta of turn) {
        if (signal.aborted) throw new DOMException("aborted", "AbortError");
        yield delta;
      }
    },
  };
}

test("text turn finishes with the assistant text and keeps it for the next send", async () => {
  const seen: string[][] = [];
  const model: Model = {
    id: "scripted",
    async *complete(request: ModelRequest) {
      seen.push(request.messages.map((message) => message.role));
      yield { type: "text", text: request.messages.length === 2 ? "first" : "second" };
      yield { type: "done" };
    },
  };
  const agent = Agent.create({ model, systemPrompt: "be brief" });
  const first = await agent.send("hello").wait();
  const second = await agent.send("again").wait();

  assert.equal(first.status, "finished");
  assert.equal(first.result, "first");
  assert.equal(second.result, "second");
  assert.deepEqual(seen[1], ["system", "user", "assistant", "user"]);
  agent.close();
});

test("tool call runs the handler and feeds the result back to the model", async () => {
  const model = scripted([
    [
      { type: "tool_call", index: 0, id: "call_1", name: "read", argumentsDelta: '{"path":' },
      { type: "tool_call", index: 0, argumentsDelta: '"notes.txt"}' },
      { type: "done" },
    ],
    [{ type: "text", text: "notes say hello" }, { type: "done" }],
  ]);
  const calls: string[] = [];
  const agent = Agent.create({
    model,
    tools: [
      {
        name: "read",
        description: "Read a file",
        parameters: { type: "object", properties: { path: { type: "string" } } },
        execute(args) {
          calls.push(String(args.path));
          return "hello";
        },
      },
    ],
  });

  const events = [];
  const run = agent.send("what is in the notes");
  for await (const event of run.stream()) events.push(event);
  const result = await run.wait();

  assert.deepEqual(calls, ["notes.txt"]);
  assert.equal(result.status, "finished");
  assert.equal(result.result, "notes say hello");
  assert.equal(events.filter((event) => event.type === "tool_call").length, 2);
  agent.close();
});

test("a second send while a run is active is rejected", async () => {
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const model: Model = {
    id: "slow",
    async *complete() {
      await gate;
      yield { type: "text", text: "done" };
    },
  };
  const agent = Agent.create({ model });
  const run = agent.send("wait");
  assert.throws(() => agent.send("next"), AgentBusyError);
  release();
  assert.equal((await run.wait()).status, "finished");
  agent.close();
});

test("cancel stops the run", async () => {
  const model: Model = {
    id: "blocked",
    async *complete(_request: ModelRequest, signal: AbortSignal) {
      await new Promise<void>((_resolve, reject) => {
        signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")), { once: true });
      });
      yield { type: "text", text: "never" };
    },
  };
  const agent = Agent.create({ model });
  const run = agent.send("stop me");
  run.cancel();
  const result = await run.wait();
  assert.equal(result.status, "cancelled");
  agent.close();
});
