/**
 * Страницы документа из office.read_file → картинки для локального Cursor SDK.
 * Снимки экрана и разбор видео сюда не входят: у них нет vision_pages.
 */
import { existsSync, readFileSync } from "node:fs";
import { isAbsolute, join, relative, resolve } from "node:path";

function inside(root, target) {
  const rel = relative(resolve(root), resolve(target));
  return Boolean(rel) && !rel.startsWith("..") && !isAbsolute(rel);
}

function loadPage(page, options) {
  if (!page || typeof page !== "object") return null;
  const raw = String(page.path || "").replace(/\\/g, "/").trim();
  if (!raw || raw.split("/").includes("..")) return null;
  const roots = [];
  const workspaces = String(options.workspacesRoot || "").trim();
  const sessionId = String(options.sessionId || "").trim();
  if (workspaces && sessionId) roots.push(join(workspaces, sessionId));
  if (options.cwd) roots.push(options.cwd);
  const candidates = isAbsolute(raw) ? [raw] : roots.map((root) => join(root, ...raw.split("/")));
  for (const file of candidates) {
    if (!roots.some((root) => inside(root, file)) || !existsSync(file)) continue;
    const data = readFileSync(file).toString("base64");
    if (!data) continue;
    const mime = String(page.mimeType || "");
    return {
      type: "image",
      data,
      mimeType: mime.startsWith("image/") ? mime : file.toLowerCase().endsWith(".png") ? "image/png" : "image/jpeg",
    };
  }
  return null;
}

export function withDocumentImages(content, options = {}) {
  const blocks = Array.isArray(content) ? content : [];
  const images = [];
  for (const block of blocks) {
    if (!block || block.type !== "text" || typeof block.text !== "string") continue;
    let parsed;
    try {
      parsed = JSON.parse(block.text);
    } catch {
      continue;
    }
    if (!parsed || parsed.vision !== true || parsed.vision_source !== "cursor_sdk") continue;
    const pages = Array.isArray(parsed.vision_pages) ? parsed.vision_pages : [];
    for (const page of pages) {
      if (images.length >= 1) break;
      const image = loadPage(page, options);
      if (image) images.push(image);
    }
  }
  return images.length ? [...blocks, ...images] : blocks;
}
