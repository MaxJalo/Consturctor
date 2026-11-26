import assert from "node:assert/strict";
import { createServer, type Server } from "node:http";
import test from "node:test";

import { Agent } from "./agent.ts";
import { completionsUrl, openaiModel, parseServerSentEvents } from "./openai.ts";

test("completions url accepts a host, a /v1 base, and a full path", () => {
  assert.equal(completionsUrl("http://host:1239/"), "http://host:1239/v1/chat/completions");
  assert.equal(completionsUrl("http://host:1239/v1"), "http://host:1239/v1/chat/completions");
  assert.equal(
    completionsUrl("https://api.example/v1/chat/completions"),
    "https://api.example/v1/chat/completions",
  );
});

test("sse parser joins split tool-call arguments", async () => {
  const encoder = new TextEncoder();
  const chunks = [
    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1","function":{"name":"read","arguments":"{\\"path\\":"}}]}}]}\n\n',
    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"a.txt\\"}"}}]}}]}\n\n',
    "data: [DONE]\n\n",
  ];
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  const deltas = [];
  for await (const delta of parseServerSentEvents(body)) deltas.push(delta);
  assert.deepEqual(deltas, [
    { type: "tool_call", index: 0, id: "call_1", name: "read", argumentsDelta: '{"path":' },
    { type: "tool_call", index: 0, id: undefined, name: undefined, argumentsDelta: '"a.txt"}' },
    { type: "done" },
  ]);
});

test("openai model talks to a local chat completions server", async () => {
  let requests = 0;
  const server = await listen((request, response) => {
    requests += 1;
    const body: { messages?: unknown[]; tools?: unknown[] } = JSON.parse(request.body);
    const sawTool = requests === 1 && Array.isArray(body.tools) && body.tools.length > 0;
    const payload = sawTool
      ? {
          choices: [
            {
              message: {
                content: "",
                tool_calls: [{ id: "call_1", type: "function", function: { name: "echo", arguments: '{"text":"ping"}' } }],
              },
            },
          ],
        }
      : { choices: [{ message: { content: "pong" } }], usage: { prompt_tokens: 3, completion_tokens: 1 } };
    response.writeHead(200, { "Content-Type": "application/json" });
    response.end(JSON.stringify(payload));
  });

  try {
    const agent = Agent.create({
      model: openaiModel({ baseUrl: server.url, model: "any-model" }),
      tools: [
        {
          name: "echo",
          description: "Echo text",
          parameters: { type: "object", properties: { text: { type: "string" } } },
          execute: (args) => args.text,
        },
      ],
    });
    const result = await agent.send("ping").wait();
    assert.equal(result.status, "finished");
    assert.equal(result.result, "pong");
    assert.equal(result.usage?.inputTokens, 3);
    agent.close();
  } finally {
    await new Promise<void>((resolve, reject) => server.close((error) => (error ? reject(error) : resolve())));
  }
});

function listen(
  onRequest: (request: { body: string }, response: import("node:http").ServerResponse) => void,
): Promise<{ url: string; close: Server["close"] }> {
  const server = createServer((request, response) => {
    const chunks: Buffer[] = [];
    request.on("data", (chunk: Buffer) => chunks.push(chunk));
    request.on("end", () => onRequest({ body: Buffer.concat(chunks).toString("utf8") }, response));
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      if (!address || typeof address === "string") throw new Error("no port");
      resolve({ url: `http://127.0.0.1:${address.port}`, close: server.close.bind(server) });
    });
  });
}
