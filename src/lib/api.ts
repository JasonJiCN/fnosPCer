import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

export type Protocol = "webdav" | "sftp" | "ftp" | "ftps";

export interface Connection {
  id: string;
  name: string;
  protocol: Protocol;
  host: string;
  port: number;
  username: string;
  password: string;
  root: string;
  secure: boolean;
  insecure: boolean;
  uploadResumable: boolean;
  describe: string;
  baseUrl: string;
}

export interface ConnectionInput {
  id?: string | null;
  name: string;
  protocol: Protocol;
  host: string;
  port: number;
  username: string;
  password: string;
  root: string;
  secure: boolean;
  insecure: boolean;
}

export interface Entry {
  name: string;
  path: string;
  isDir: boolean;
  size: number;
  mtime: number;
  kind: string;
}

export interface BrowseResult {
  path: string;
  entries: Entry[];
}

export type TaskKind = "download" | "upload";
export type TaskState =
  | "queued"
  | "running"
  | "paused"
  | "completed"
  | "failed"
  | "canceled";

export interface Task {
  id: string;
  kind: TaskKind;
  connectionId: string;
  connectionName: string;
  remotePath: string;
  localPath: string;
  name: string;
  size: number;
  transferred: number;
  progress: number;
  state: TaskState;
  stateLabel: string;
  error: string;
  speed: number;
  resumable: boolean;
  createdAt: number;
}

export interface Stats {
  speed: number;
  running: number;
  queued: number;
  paused: number;
  total: number;
}

export interface TasksPayload {
  tasks: Task[];
  stats: Stats;
}

export interface Settings {
  maxConcurrent: number;
  segmentsPerTask: number;
  autoResume: boolean;
  downloadDir: string;
  downloadDirEffective: string;
  closeToTray: boolean;
  autostart: boolean;
  uploadConflict: "skip" | "overwrite" | "rename";
}

export interface Bootstrap {
  connections: Connection[];
  settings: Settings;
}

export interface TaskProgress {
  id: string;
  transferred: number;
  progress: number;
  speed: number;
  state: TaskState;
}

export interface Conflict {
  name: string;
  suggestion: string;
}

export interface ClassifiedPaths {
  files: string[];
  folders: string[];
}

export interface DownloadItem {
  path: string;
  name: string;
  size: number;
  isDir: boolean;
}

export const api = {
  bootstrap: () => invoke<Bootstrap>("bootstrap"),

  connectionSave: (input: ConnectionInput) =>
    invoke<Connection>("connection_save", { input }),
  connectionDelete: (id: string) => invoke<void>("connection_delete", { id }),
  connectionTest: (id: string) => invoke<string>("connection_test", { id }),

  browse: (id: string, path: string) =>
    invoke<BrowseResult>("browse", { id, path }),
  mkdir: (id: string, parent: string, name: string) =>
    invoke<void>("mkdir", { id, parent, name }),
  rename: (id: string, path: string, newName: string) =>
    invoke<void>("rename", { id, path, newName }),
  deleteEntries: (id: string, paths: string[]) =>
    invoke<void>("delete_entries", { id, paths }),
  moveEntries: (id: string, paths: string[], dest: string) =>
    invoke<void>("move_entries", { id, paths, dest }),

  download: (id: string, items: DownloadItem[], targetDir?: string) =>
    invoke<number>("download", { id, items, targetDir: targetDir ?? null }),
  uploadCheck: (id: string, remoteDir: string, files: string[]) =>
    invoke<Conflict[]>("upload_check", { id, remoteDir, files }),
  uploadStart: (
    id: string,
    remoteDir: string,
    files: { local: string; name: string }[],
    folders: string[],
    mode: string,
  ) => invoke<number>("upload_start", { id, remoteDir, files, folders, mode }),

  tasksList: () => invoke<TasksPayload>("tasks_list"),
  taskAction: (id: string, action: string) =>
    invoke<void>("task_action", { id, action }),
  tasksGlobal: (action: string) => invoke<void>("tasks_global", { action }),

  settingsGet: () => invoke<Settings>("settings_get"),
  settingsSet: (settings: Settings) =>
    invoke<Settings>("settings_set", {
      config: {
        max_concurrent: settings.maxConcurrent,
        segments_per_task: settings.segmentsPerTask,
        auto_resume: settings.autoResume,
        download_dir: settings.downloadDir,
        close_to_tray: settings.closeToTray,
        autostart: settings.autostart,
        upload_conflict: settings.uploadConflict,
      },
    }),

  pickFiles: () => invoke<string[]>("pick_files"),
  pickFolder: () => invoke<string[]>("pick_folder"),
  pickDirectory: () => invoke<string | null>("pick_directory"),
  classifyPaths: (paths: string[]) =>
    invoke<ClassifiedPaths>("classify_paths", { paths }),
  openPath: (path: string) => invoke<void>("open_path", { path }),
};

export function onTaskList(handler: (payload: TasksPayload) => void): Promise<UnlistenFn> {
  return listen<TasksPayload>("tasks", (event) => handler(event.payload));
}

export function onTaskChanged(handler: (task: Task) => void): Promise<UnlistenFn> {
  return listen<Task>("task", (event) => handler(event.payload));
}

export function onTaskBatch(handler: (tasks: Task[]) => void): Promise<UnlistenFn> {
  return listen<Task[]>("task-batch", (event) => handler(event.payload));
}

export function onProgress(
  handler: (items: TaskProgress[]) => void,
): Promise<UnlistenFn> {
  return listen<TaskProgress[]>("progress", (event) => handler(event.payload));
}

export function onToast(
  handler: (payload: { title: string; message: string }) => void,
): Promise<UnlistenFn> {
  return listen<{ title: string; message: string }>("toast", (event) =>
    handler(event.payload),
  );
}

export function errorText(error: unknown): string {
  if (typeof error === "string") return error;
  if (error && typeof error === "object" && "message" in error) {
    return String((error as { message: unknown }).message);
  }
  return String(error ?? "未知错误");
}

export function baseName(path: string): string {
  const trimmed = path.replace(/\/+$/, "");
  return trimmed.split("/").pop() || trimmed;
}
