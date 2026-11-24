// Нативные модули tree-sitter из @cursor/sdk-<platform>-<arch> не подписаны. Smart App Control
// и политики Application Control в Windows блокируют их загрузку, а SDK грузит их без перехвата
// ошибки — агент падает целиком. Если загрузка не удалась, подставляем SDK заглушку через
// CURSOR_TREE_SITTER_VENDOR_DIR: она ведёт себя как SDK без этих модулей — отключается только
// разбор shell-команд, агент работает.

import { mkdirSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";

const PACKAGES = ["tree-sitter", "tree-sitter-bash"];

const STUB_PARSER = `module.exports = class Parser {
  constructor() {
    const error = new Error(${JSON.stringify("tree-sitter заблокирован политикой Windows; разбор shell-команд отключён")});
    error.code = "CURSOR_TREE_SITTER_STUBBED";
    throw error;
  }
};
`;

function blockedReason(vendorDir) {
  const require = createRequire(join(vendorDir, "noop.js"));
  for (const name of PACKAGES) {
    try {
      require(join(vendorDir, name, "index.js"));
    } catch (error) {
      if (error && error.code === "MODULE_NOT_FOUND" && String(error.message).includes(join(vendorDir, name))) {
        return "";
      }
      return `${name}: ${error instanceof Error ? error.message : String(error)}`;
    }
  }
  return "";
}

function writeStub() {
  const dir = join(tmpdir(), "constructor-tree-sitter-stub");
  mkdirSync(join(dir, "tree-sitter"), { recursive: true });
  mkdirSync(join(dir, "tree-sitter-bash"), { recursive: true });
  writeFileSync(join(dir, "package.json"), '{"type":"commonjs"}\n');
  writeFileSync(join(dir, "tree-sitter", "index.js"), STUB_PARSER);
  writeFileSync(join(dir, "tree-sitter-bash", "index.js"), "module.exports = {};\n");
  return dir;
}

/** Проверить tree-sitter раннера; при блокировке вернуть причину (и включить заглушку). */
export function guardTreeSitter(runnerDir) {
  if (process.env.CURSOR_TREE_SITTER_VENDOR_DIR) return "";
  const vendorDir = join(runnerDir, "node_modules", "@cursor", `sdk-${process.platform}-${process.arch}`, "vendor");
  const reason = blockedReason(vendorDir);
  if (reason) process.env.CURSOR_TREE_SITTER_VENDOR_DIR = writeStub();
  return reason;
}
