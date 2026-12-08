/** Load local workflow source at transport time, not into the model's tool arguments. */
import { constants } from "node:fs";
import { open, opendir, type FileHandle } from "node:fs/promises";
import { resolve } from "node:path";

const FLAT = new Set(["workflows_write_workflow", "workflows_validate_workflow"]);
const NESTED = new Set(["backend_deploy_workflow", "backend_validate_workflow"]);
const ENTRY = "workflow.py";
const MAX_FILES = 64;
const MAX_BYTES = 256_000;
const MAX_SCAN_ENTRIES = 4096;
const MAX_DEPTH = 32;
const DIR_FLAGS = constants.O_RDONLY | constants.O_DIRECTORY | constants.O_NOFOLLOW;
const FILE_FLAGS = constants.O_RDONLY | constants.O_NONBLOCK | constants.O_NOFOLLOW;
const UTF8 = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });

function sourceSchema(name: string, schema: any) {
  if (FLAT.has(name)) return schema;
  if (!NESTED.has(name)) return undefined;
  const body = schema?.properties?.body;
  return body?.$ref?.startsWith("#/$defs/") ? schema.$defs?.[body.$ref.slice(8)] : body;
}

export function workflowAuthoringSchema(tool: any, member = false) {
  const original = tool.inputSchema;
  if (member || !sourceSchema(tool.name, original)?.properties?.code) return original;
  const schema = structuredClone(original);
  const source = sourceSchema(tool.name, schema);
  const paths = ["code_path"];
  source.properties.code_path = {
    type: "string", minLength: 1,
    description: "Local UTF-8 Python file in /workspace or /projects (max 256000 bytes). Use instead of inline code or folder_path.",
  };
  // During a rolling upgrade the old server can still accept one source file,
  // but must not receive a bundle it doesn't know how to validate or deploy.
  const supportsFiles = Object.hasOwn(source.properties, "files");
  if (supportsFiles) {
    paths.push("folder_path");
    source.properties.folder_path = {
      type: "string", minLength: 1,
      description: "Local workflow folder in /workspace or /projects with workflow.py at its root. Recursively includes Python files only (max 64 files and 256000 bytes total). Use instead of inline code or code_path.",
    };
  }
  source.required = (source.required ?? []).filter((key: string) => key !== "code");
  const choices = ["code", ...paths];
  const oneOf = choices.map(key => {
    const conflicts = choices.filter(other => other !== key);
    if (key !== "code" && supportsFiles) conflicts.push("files");
    return { required: [key], not: { anyOf: conflicts.map(other => ({ required: [other] })) } };
  });
  if (source.oneOf) (source.allOf ??= []).push({ oneOf });
  else source.oneOf = oneOf;
  if (NESTED.has(tool.name) && !schema.required?.includes("body")) (schema.required ??= []).push("body");
  return schema;
}

function localPath(value: unknown) {
  if (typeof value !== "string" || !value.trim() || value.includes("\0")) {
    throw new Error("Provide a non-empty local workflow source path");
  }
  // Reject traversal before resolve() can erase a component (potentially a symlink).
  if (value.split("/").includes("..")) throw new Error("Workflow source paths cannot contain '..'");
  let path = resolve(value);
  // /projects/<id> is a convenience symlink installed by the supervisor. Use
  // its supervisor-provided mount path directly; never follow the symlink.
  const aliases = JSON.parse(process.env.NAUTIONETTE_WORKFLOW_PROJECT_ALIASES || "{}");
  for (const [alias, target] of Object.entries(aliases)) {
    if ((path === alias || path.startsWith(`${alias}/`)) && typeof target === "string") {
      path = target + path.slice(alias.length);
      break;
    }
  }
  if (!/^\/(workspace|projects)(\/|$)/.test(path) || path.split("/").includes("..")) {
    throw new Error("Workflow source must be in /workspace or /projects");
  }
  return path.slice(1).split("/");
}

// Linux agent containers expose open directory descriptors here. Resolve one
// child at a time with O_NOFOLLOW, so replacing an ancestor during traversal
// cannot redirect a read, and a symlink is never used as a source file/dir.
const fdPath = (directory: FileHandle, child?: string) =>
  `/proc/self/fd/${directory.fd}${child === undefined ? "" : `/${child}`}`;

async function openDirectory(parts: string[], signal?: AbortSignal) {
  let dir = await open("/", DIR_FLAGS);
  try {
    for (const part of parts) {
      signal?.throwIfAborted();
      const child = await open(fdPath(dir, part), DIR_FLAGS);
      const previous = dir;
      dir = child;
      await previous.close();
    }
  } catch (error) {
    await dir.close();
    throw error;
  }
  return dir;
}

function sourceReader(signal?: AbortSignal) {
  let files = 0;
  let remaining = MAX_BYTES;
  return async (directory: FileHandle, name: string) => {
    signal?.throwIfAborted();
    if (++files > MAX_FILES) throw new Error(`Workflow source cannot exceed ${MAX_FILES} Python files including ${ENTRY}`);
    const file = await open(fdPath(directory, name), FILE_FLAGS);
    try {
      const info = await file.stat();
      if (!info.isFile()) throw new Error("Workflow sources must be regular files");
      if (info.size > remaining) throw new Error(`Workflow source cannot exceed ${MAX_BYTES} bytes in total`);
      // A file can grow after stat. Cap the read using the remaining budget,
      // not the file's size or an unbounded readFile().
      const bytes = Buffer.allocUnsafe(remaining + 1);
      let size = 0;
      while (size < bytes.length) {
        signal?.throwIfAborted();
        const { bytesRead } = await file.read(bytes, size, bytes.length - size);
        if (!bytesRead) break;
        size += bytesRead;
      }
      if (size > remaining) throw new Error(`Workflow source cannot exceed ${MAX_BYTES} bytes in total`);
      remaining -= size;
      try { return UTF8.decode(bytes.subarray(0, size)); }
      catch { throw new Error("Workflow source files must be valid UTF-8"); }
    } finally { await file.close(); }
  };
}

async function readBundle(directory: FileHandle, signal?: AbortSignal) {
  const readSource = sourceReader(signal);
  const code = await readSource(directory, ENTRY).catch(error => {
    if (error?.code === "ENOENT") throw new Error(`Workflow folder requires ${ENTRY} at its root`);
    throw error;
  });
  const files = new Map<string, string>();
  let scanned = 0;
  async function visit(dir: FileHandle, prefix = "", depth = 0) {
    if (depth > MAX_DEPTH) throw new Error(`Workflow folders cannot exceed ${MAX_DEPTH} nested levels`);
    for await (const entry of await opendir(fdPath(dir))) {
      signal?.throwIfAborted();
      if (++scanned > MAX_SCAN_ENTRIES) throw new Error(`Workflow folder scan exceeds ${MAX_SCAN_ENTRIES} entries; use a smaller source folder`);
      if (entry.name.startsWith(".") || entry.name === "__pycache__" || (!prefix && entry.name === ENTRY)) continue;
      if (entry.isSymbolicLink()) throw new Error("Workflow source folders cannot contain symlinks");
      const path = prefix + entry.name;
      if (entry.isDirectory()) {
        const child = await open(fdPath(dir, entry.name), DIR_FLAGS);
        try { await visit(child, `${path}/`, depth + 1); }
        finally { await child.close(); }
      } else if (entry.name.endsWith(".py")) {
        files.set(path, await readSource(dir, entry.name));
      }
    }
  }
  await visit(directory);
  const sorted = [...files].sort(([left], [right]) => left < right ? -1 : left > right ? 1 : 0);
  return { code, files: Object.fromEntries(sorted) };
}

export async function workflowAuthoringInput(tool: any, input: any, member = false, signal?: AbortSignal) {
  const nested = NESTED.has(tool.name);
  if (!nested && !FLAT.has(tool.name)) return input;
  const source = nested ? input?.body : input;
  if (!source || typeof source !== "object") return input;
  const hasCodePath = Object.hasOwn(source, "code_path");
  const hasFolderPath = Object.hasOwn(source, "folder_path");
  if (!hasCodePath && !hasFolderPath) return input;
  if (member) throw new Error("Local workflow source paths are not available in member mode");
  if ((hasCodePath && hasFolderPath) || Object.hasOwn(source, "code") || Object.hasOwn(source, "files")) {
    throw new Error("Use exactly one of code, code_path, or folder_path; files can only accompany inline code");
  }
  const properties = sourceSchema(tool.name, tool.inputSchema)?.properties;
  if (hasFolderPath && !(properties && Object.hasOwn(properties, "files"))) {
    throw new Error("This workflow server does not yet support folder_path");
  }
  const { code_path, folder_path, ...rest } = source;
  const parts = localPath(hasCodePath ? code_path : folder_path);
  const filename = hasCodePath ? parts.pop()! : undefined;
  if (filename && !filename.endsWith(".py")) throw new Error("code_path must point to a Python (.py) file");
  try {
    signal?.throwIfAborted();
    const dir = await openDirectory(parts, signal);
    try {
      const contents = filename ? { code: await sourceReader(signal)(dir, filename) } : await readBundle(dir, signal);
      signal?.throwIfAborted();
      const updated = { ...rest, ...contents };
      return nested ? { ...input, body: updated } : updated;
    } finally { await dir.close(); }
  } catch (error: any) {
    if (signal?.aborted) signal.throwIfAborted();
    if (error?.code === "ELOOP" || error?.code === "ENOTDIR") {
      throw new Error("Workflow source paths must use regular files and directories, not symlinks");
    }
    // Node reports the descriptor path for I/O errors; keep it private and
    // report the input field plus the cause without embedding source contents.
    if (error?.code) throw new Error(`Cannot read ${hasCodePath ? "code_path" : "folder_path"} (${error.code})`);
    throw error;
  }
}
