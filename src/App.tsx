import { useEffect, useMemo, useRef, useState } from "react";
import { getCurrentWebview } from "@tauri-apps/api/webview";
import { Loader2, RefreshCw, Server, UploadCloud, Wifi } from "lucide-react";
import {
  api,
  baseName,
  errorText,
  onTaskChanged,
  onTaskList,
  onToast,
  type Conflict,
  type Connection,
  type ConnectionInput,
  type Entry,
  type Settings,
  type Stats,
  type Task,
} from "@/lib/api";
import { Sidebar } from "@/components/Sidebar";
import { FileTable } from "@/components/FileTable";
import { Transfers } from "@/components/Transfers";
import {
  ConfirmDialog,
  ConflictDialog,
  ConnectionDialog,
  PromptDialog,
  SettingsDialog,
} from "@/components/dialogs";
import { Badge, Button } from "@/components/ui";
import { cn } from "@/lib/utils";

type DialogState =
  | { type: "connection"; connection: Connection | null }
  | { type: "settings" }
  | { type: "new-folder" }
  | { type: "rename"; entry: Entry }
  | { type: "delete"; entries: Entry[] }
  | { type: "delete-connection"; connection: Connection }
  | { type: "conflict"; conflicts: Conflict[]; files: string[]; folders: string[] }
  | null;

interface Toast {
  id: number;
  title: string;
  message: string;
  tone: "success" | "error" | "info";
}

/** 用任务列表实时推导统计，避免后端事件缺失时侧栏数字滞后。 */
function deriveStats(tasks: Task[]): Stats {
  let running = 0;
  let queued = 0;
  let paused = 0;
  let speed = 0;
  for (const task of tasks) {
    if (task.state === "running") {
      running += 1;
      speed += task.speed;
    } else if (task.state === "queued") {
      queued += 1;
    } else if (task.state === "paused") {
      paused += 1;
    }
  }
  return { speed, running, queued, paused, total: tasks.length };
}

export default function App() {
  const [booting, setBooting] = useState(true);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [path, setPath] = useState("/");
  const [entries, setEntries] = useState<Entry[]>([]);
  const [loading, setLoading] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [tasks, setTasks] = useState<Task[]>([]);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [dialog, setDialog] = useState<DialogState>(null);
  const [busy, setBusy] = useState(false);
  const [transferOpen, setTransferOpen] = useState(true);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [dragActive, setDragActive] = useState(false);
  const toastId = useRef(0);
  const taskStates = useRef<Map<string, string>>(new Map());
  const dropHandler = useRef<(paths: string[]) => void>(() => {});

  const stats = useMemo(() => deriveStats(tasks), [tasks]);

  const activeConnection = useMemo(
    () => connections.find((item) => item.id === activeId) ?? null,
    [connections, activeId],
  );

  const pushToast = (title: string, message: string, tone: Toast["tone"] = "info") => {
    const id = ++toastId.current;
    setToasts((previous) => [...previous.slice(-3), { id, title, message, tone }]);
    window.setTimeout(() => {
      setToasts((previous) => previous.filter((item) => item.id !== id));
    }, 4200);
  };

  const fail = (error: unknown, title = "操作失败") => {
    pushToast(title, errorText(error), "error");
  };

  /** 记录任务状态；上传刚完成时刷新当前目录，让新文件立刻出现。 */
  const noteTasks = (list: Task[]) => {
    let refresh = false;
    for (const task of list) {
      if (
        task.state === "completed" &&
        task.kind === "upload" &&
        taskStates.current.get(task.id) !== "completed"
      ) {
        refresh = true;
      }
      taskStates.current.set(task.id, task.state);
    }
    if (refresh) setRefreshKey((value) => value + 1);
  };

  // 启动：加载连接、设置与任务，并订阅后端事件
  useEffect(() => {
    let disposed = false;
    api
      .bootstrap()
      .then((data) => {
        if (disposed) return;
        setConnections(data.connections);
        setSettings(data.settings);
        setTasks(data.tasks);
        if (data.connections.length) setActiveId(data.connections[0].id);
      })
      .catch((error) => fail(error, "初始化失败"))
      .finally(() => {
        if (!disposed) setBooting(false);
      });

    const listeners = Promise.all([
      onTaskList((payload) => {
        setTasks(payload.tasks);
        noteTasks(payload.tasks);
      }),
      onTaskChanged((task) => {
        setTasks((previous) => {
          const index = previous.findIndex((item) => item.id === task.id);
          if (index === -1) return [...previous, task];
          const next = previous.slice();
          next[index] = task;
          return next;
        });
        noteTasks([task]);
      }),
      onToast((payload) => pushToast(payload.title, payload.message, "info")),
    ]);

    return () => {
      disposed = true;
      listeners.then((items) => items.forEach((unlisten) => unlisten()));
    };
  }, []);

  // 读取当前目录
  useEffect(() => {
    if (!activeId) {
      setEntries([]);
      return;
    }
    let cancelled = false;
    setLoading(true);
    api
      .browse(activeId, path)
      .then((result) => {
        if (cancelled) return;
        setEntries(result.entries);
        if (result.path !== path) setPath(result.path);
        setSelected(new Set());
      })
      .catch((error) => {
        if (!cancelled) fail(error, "读取目录失败");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeId, path, refreshKey]);

  // 接收从访达拖入窗口的文件/文件夹
  useEffect(() => {
    let disposed = false;
    let unlisten: (() => void) | undefined;
    getCurrentWebview()
      .onDragDropEvent((event) => {
        const payload = event.payload;
        if (payload.type === "enter" || payload.type === "over") {
          setDragActive(true);
        } else if (payload.type === "leave") {
          setDragActive(false);
        } else if (payload.type === "drop") {
          setDragActive(false);
          dropHandler.current(payload.paths);
        }
      })
      .then((fn) => {
        if (disposed) fn();
        else unlisten = fn;
      });
    return () => {
      disposed = true;
      unlisten?.();
    };
  }, []);

  const refresh = () => setRefreshKey((value) => value + 1);

  const upsertConnection = (connection: Connection) => {
    setConnections((previous) => {
      const index = previous.findIndex((item) => item.id === connection.id);
      if (index === -1) return [...previous, connection];
      const next = previous.slice();
      next[index] = connection;
      return next;
    });
  };

  const saveConnection = async (input: ConnectionInput) => {
    setBusy(true);
    try {
      const saved = await api.connectionSave(input);
      upsertConnection(saved);
      setActiveId(saved.id);
      setDialog(null);
      pushToast("已保存", saved.name || saved.host, "success");
    } catch (error) {
      fail(error, "保存失败");
    } finally {
      setBusy(false);
    }
  };

  const testConnection = async (input: ConnectionInput) => {
    setBusy(true);
    try {
      const saved = await api.connectionSave(input);
      upsertConnection(saved);
      setActiveId(saved.id);
      setDialog(null);
      const message = await api.connectionTest(saved.id);
      pushToast("连接成功", message, "success");
    } catch (error) {
      fail(error, "连接失败");
    } finally {
      setBusy(false);
    }
  };

  const deleteConnection = async (connection: Connection) => {
    try {
      await api.connectionDelete(connection.id);
      setConnections((previous) => previous.filter((item) => item.id !== connection.id));
      if (activeId === connection.id) {
        const rest = connections.filter((item) => item.id !== connection.id);
        setActiveId(rest.length ? rest[0].id : null);
        setEntries([]);
      }
      setDialog(null);
      pushToast("已删除服务器", connection.name || connection.host, "success");
    } catch (error) {
      fail(error, "删除失败");
    }
  };

  const handleDownload = async (items: Entry[]) => {
    if (!activeId || !items.length) return;
    try {
      const count = await api.download(
        activeId,
        items.map((item) => ({
          path: item.path,
          name: item.name,
          size: item.size,
          isDir: item.isDir,
        })),
      );
      pushToast("已加入下载任务", `${count} 项`, "success");
      setTransferOpen(true);
    } catch (error) {
      fail(error, "下载失败");
    }
  };

  const runUpload = async (
    files: string[],
    folders: string[],
    mode: Settings["uploadConflict"],
    renamed: Map<string, string>,
    conflicts: Conflict[] = [],
  ) => {
    if (!activeId) return;
    const skip = new Set(conflicts.map((item) => item.name));
    const payload = files
      .filter((local) => mode !== "skip" || !skip.has(baseName(local)))
      .map((local) => ({
        local,
        name: mode === "rename" ? renamed.get(baseName(local)) ?? baseName(local) : baseName(local),
      }));
    try {
      const count = await api.uploadStart(activeId, path, payload, folders, mode);
      pushToast("已加入上传任务", `${count} 项`, "success");
      setTransferOpen(true);
    } catch (error) {
      fail(error, "上传失败");
    }
  };

  const beginUpload = async (files: string[], folders: string[]) => {
    if (!activeId) return;
    try {
      const conflicts = files.length ? await api.uploadCheck(activeId, path, files) : [];
      if (conflicts.length) {
        setDialog({ type: "conflict", conflicts, files, folders });
      } else {
        await runUpload(files, folders, settings?.uploadConflict ?? "rename", new Map());
      }
    } catch (error) {
      fail(error, "检查同名文件失败");
    }
  };

  const handleExternalDrop = async (paths: string[]) => {
    if (!paths.length) return;
    if (!activeId) {
      pushToast("请先选择服务器", "拖入的文件需要上传到当前服务器目录", "error");
      return;
    }
    try {
      const { files, folders } = await api.classifyPaths(paths);
      if (!files.length && !folders.length) return;
      await beginUpload(files, folders);
    } catch (error) {
      fail(error, "拖拽上传失败");
    }
  };
  dropHandler.current = handleExternalDrop;

  const uploadFiles = async () => {
    const picked = await api.pickFiles();
    if (picked.length) await beginUpload(picked, []);
  };

  const uploadFolders = async () => {
    const picked = await api.pickFolder();
    if (picked.length) await beginUpload([], picked);
  };

  const createFolder = async (name: string) => {
    if (!activeId) return;
    try {
      await api.mkdir(activeId, path, name);
      setDialog(null);
      refresh();
      pushToast("已创建文件夹", name, "success");
    } catch (error) {
      fail(error, "新建文件夹失败");
    }
  };

  const renameEntry = async (entry: Entry, name: string) => {
    if (!activeId) return;
    try {
      await api.rename(activeId, entry.path, name);
      setDialog(null);
      refresh();
      pushToast("已重命名", name, "success");
    } catch (error) {
      fail(error, "重命名失败");
    }
  };

  const deleteEntries = async (items: Entry[]) => {
    if (!activeId) return;
    try {
      await api.deleteEntries(
        activeId,
        items.map((item) => item.path),
      );
      setDialog(null);
      refresh();
      pushToast("已删除", `${items.length} 项`, "success");
    } catch (error) {
      fail(error, "删除失败");
    }
  };

  const moveEntries = async (paths: string[], dest: string) => {
    if (!activeId) return;
    try {
      await api.moveEntries(activeId, paths, dest);
      setSelected(new Set());
      refresh();
      pushToast("已移动", `${paths.length} 项 → ${dest}`, "success");
    } catch (error) {
      fail(error, "移动失败");
    }
  };

  const saveSettings = async (next: Settings) => {
    try {
      const saved = await api.settingsSet(next);
      setSettings(saved);
      setDialog(null);
      pushToast("设置已保存", "新的配置已经生效", "success");
    } catch (error) {
      fail(error, "保存设置失败");
    }
  };

  const taskAction = async (id: string, action: string) => {
    try {
      await api.taskAction(id, action);
    } catch (error) {
      fail(error, "任务操作失败");
    }
  };

  const globalAction = async (action: string) => {
    try {
      await api.tasksGlobal(action);
    } catch (error) {
      fail(error, "操作失败");
    }
  };

  if (booting) {
    return (
      <div className="flex h-screen items-center justify-center bg-background">
        <div className="flex flex-col items-center gap-3">
          <img src="/logo.png" alt="飞牛云盘" className="h-16 w-16 rounded-2xl shadow-md" />
          <div className="flex items-center gap-2 text-[13.5px] text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            正在启动飞牛云盘…
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-screen w-screen overflow-hidden bg-background">
      <Sidebar
        connections={connections}
        activeId={activeId}
        stats={stats}
        onSelect={(id) => {
          if (id === activeId) return;
          setActiveId(id);
          setPath("/");
          setSelected(new Set());
        }}
        onAdd={() => setDialog({ type: "connection", connection: null })}
        onEdit={(connection) => setDialog({ type: "connection", connection })}
        onDelete={(connection) => setDialog({ type: "delete-connection", connection })}
        onTest={async (connection) => {
          try {
            const message = await api.connectionTest(connection.id);
            pushToast("连接成功", message, "success");
          } catch (error) {
            fail(error, "连接失败");
          }
        }}
        onOpenSettings={() => setDialog({ type: "settings" })}
      />

      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-[54px] shrink-0 items-center gap-3 border-b border-border bg-white/70 px-4">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-accent text-accent-foreground">
            <Server className="h-4 w-4" />
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <span className="truncate text-[15px] font-semibold text-foreground">
                {activeConnection ? activeConnection.name || activeConnection.host : "未选择服务器"}
              </span>
              {activeConnection ? (
                <Badge tone="primary" className="uppercase">
                  {activeConnection.protocol}
                </Badge>
              ) : null}
            </div>
            <div className="truncate text-[12px] text-muted-foreground">
              {activeConnection ? activeConnection.describe : "从左侧选择或添加一个服务器"}
            </div>
          </div>
          <div className="flex-1" />
          {activeConnection ? (
            <>
              <span className="flex items-center gap-1.5 text-[12px] text-muted-foreground">
                <Wifi className="h-3.5 w-3.5 text-emerald-500" />
                {activeConnection.secure ? "HTTPS" : "HTTP"}
              </span>
              <Button
                size="sm"
                variant="ghost"
                onClick={async () => {
                  try {
                    const message = await api.connectionTest(activeConnection.id);
                    pushToast("连接成功", message, "success");
                  } catch (error) {
                    fail(error, "连接失败");
                  }
                }}
              >
                测试连接
              </Button>
            </>
          ) : null}
          <Button
            size="sm"
            variant="ghost"
            onClick={() => setDialog({ type: "connection", connection: null })}
          >
            添加服务器
          </Button>
          <Button
            size="icon"
            variant="ghost"
            onClick={refresh}
            title="刷新"
            className={cn(loading && "text-primary")}
          >
            <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
          </Button>
        </header>

        <FileTable
          connection={activeConnection}
          path={path}
          entries={entries}
          loading={loading}
          selected={selected}
          onSelectionChange={setSelected}
          onNavigate={(target) => {
            setPath(target);
            setSelected(new Set());
          }}
          onOpen={(entry) => {
            if (entry.isDir) {
              setPath(entry.path);
              setSelected(new Set());
            } else {
              handleDownload([entry]);
            }
          }}
          onDownload={handleDownload}
          onUploadFiles={uploadFiles}
          onUploadFolder={uploadFolders}
          onNewFolder={() => setDialog({ type: "new-folder" })}
          onRename={(entry) => setDialog({ type: "rename", entry })}
          onDelete={(items) => setDialog({ type: "delete", entries: items })}
          onMove={moveEntries}
          onRefresh={refresh}
        />

        <Transfers
          tasks={tasks}
          stats={stats}
          open={transferOpen}
          onToggle={() => setTransferOpen((value) => !value)}
          onAction={taskAction}
          onGlobal={globalAction}
        />
      </main>

      <ConnectionDialog
        open={dialog?.type === "connection"}
        initial={dialog?.type === "connection" ? dialog.connection : null}
        busy={busy}
        onClose={() => setDialog(null)}
        onSave={saveConnection}
        onTest={testConnection}
      />

      <SettingsDialog
        open={dialog?.type === "settings"}
        settings={settings}
        onClose={() => setDialog(null)}
        onSave={saveSettings}
      />

      <PromptDialog
        open={dialog?.type === "new-folder"}
        title="新建文件夹"
        label="文件夹名称"
        confirmText="创建"
        onClose={() => setDialog(null)}
        onConfirm={createFolder}
      />

      <PromptDialog
        open={dialog?.type === "rename"}
        title="重命名"
        label="新的名称"
        initial={dialog?.type === "rename" ? dialog.entry.name : ""}
        confirmText="保存"
        onClose={() => setDialog(null)}
        onConfirm={async (name) => {
          if (dialog?.type === "rename") await renameEntry(dialog.entry, name);
        }}
      />

      <ConfirmDialog
        open={dialog?.type === "delete"}
        title="删除确认"
        message={
          dialog?.type === "delete"
            ? `确定要删除以下 ${dialog.entries.length} 项吗？\n${dialog.entries
                .slice(0, 6)
                .map((item) => `· ${item.name}`)
                .join("\n")}${dialog.entries.length > 6 ? "\n…" : ""}\n\n删除后无法恢复。`
            : ""
        }
        confirmText="删除"
        danger
        onClose={() => setDialog(null)}
        onConfirm={async () => {
          if (dialog?.type === "delete") await deleteEntries(dialog.entries);
        }}
      />

      <ConfirmDialog
        open={dialog?.type === "delete-connection"}
        title="删除服务器"
        message={
          dialog?.type === "delete-connection"
            ? `确定要删除服务器“${dialog.connection.name || dialog.connection.host}”吗？\n只会删除本地保存的连接信息，不会影响远程文件。`
            : ""
        }
        confirmText="删除"
        danger
        onClose={() => setDialog(null)}
        onConfirm={async () => {
          if (dialog?.type === "delete-connection") await deleteConnection(dialog.connection);
        }}
      />

      <ConflictDialog
        open={dialog?.type === "conflict"}
        conflicts={dialog?.type === "conflict" ? dialog.conflicts : []}
        defaultMode={settings?.uploadConflict ?? "rename"}
        onClose={() => setDialog(null)}
        onConfirm={async (mode) => {
          if (dialog?.type !== "conflict") return;
          const renamed = new Map(
            mode === "rename"
              ? dialog.conflicts.map((item) => [item.name, item.suggestion] as [string, string])
              : [],
          );
          setDialog(null);
          await runUpload(dialog.files, dialog.folders, mode, renamed, dialog.conflicts);
        }}
      />

      {dragActive ? (
        <div className="pointer-events-none fixed inset-0 z-40 flex items-center justify-center bg-primary/[0.04]">
          <div className="rounded-2xl border-2 border-dashed border-primary bg-white/95 px-14 py-10 text-center shadow-2xl animate-fade-in">
            <UploadCloud className="mx-auto h-11 w-11 text-primary" />
            <div className="mt-3 text-[17px] font-semibold text-foreground">
              松开即可上传
            </div>
            <div className="mt-1 text-[13px] text-muted-foreground">
              {activeConnection ? `上传到 ${path}` : "请先选择一个服务器"}
            </div>
          </div>
        </div>
      ) : null}

      <div className="pointer-events-none fixed bottom-4 right-4 z-[70] flex w-[320px] flex-col gap-2">
        {toasts.map((item) => (
          <div
            key={item.id}
            className={cn(
              "pointer-events-auto rounded-xl border bg-white/95 px-4 py-3 shadow-lg backdrop-blur animate-fade-in",
              item.tone === "error"
                ? "border-red-200"
                : item.tone === "success"
                  ? "border-emerald-200"
                  : "border-border",
            )}
          >
            <div
              className={cn(
                "text-[13.5px] font-semibold",
                item.tone === "error"
                  ? "text-red-600"
                  : item.tone === "success"
                    ? "text-emerald-600"
                    : "text-foreground",
              )}
            >
              {item.title}
            </div>
            <div className="mt-0.5 break-words text-[12.5px] leading-5 text-muted-foreground">
              {item.message}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
