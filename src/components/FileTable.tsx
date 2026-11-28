import { useMemo, useRef, useState } from "react";
import {
  ChevronRight,
  Download,
  File as FileIcon,
  FileArchive,
  FileAudio,
  FileImage,
  FileText,
  FileVideo,
  Folder,
  FolderPlus,
  Home,
  Loader2,
  Pencil,
  RefreshCw,
  Search,
  Trash2,
  Upload,
  UploadCloud,
} from "lucide-react";
import type { Connection, Entry } from "@/lib/api";
import { formatBytes, formatTime } from "@/lib/utils";
import { Button, ContextMenu, Input, type MenuItemDef } from "@/components/ui";
import { cn } from "@/lib/utils";

interface FileTableProps {
  connection: Connection | null;
  path: string;
  entries: Entry[];
  loading: boolean;
  selected: Set<string>;
  onSelectionChange: (ids: Set<string>) => void;
  onNavigate: (path: string) => void;
  onOpen: (entry: Entry) => void;
  onDownload: (entries: Entry[]) => void;
  onUploadFiles: () => void;
  onUploadFolder: () => void;
  onNewFolder: () => void;
  onRename: (entry: Entry) => void;
  onDelete: (entries: Entry[]) => void;
  onMove: (paths: string[], dest: string) => void;
  onRefresh: () => void;
}

function iconFor(entry: Entry) {
  if (entry.isDir) return <Folder className="h-[18px] w-[18px] text-[#f0b429]" fill="#fde68a" />;
  const ext = entry.name.split(".").pop()?.toLowerCase() ?? "";
  if (["png", "jpg", "jpeg", "gif", "webp", "heic", "bmp", "svg"].includes(ext))
    return <FileImage className="h-[18px] w-[18px] text-violet-500" />;
  if (["mp4", "mkv", "mov", "avi", "webm", "flv"].includes(ext))
    return <FileVideo className="h-[18px] w-[18px] text-rose-500" />;
  if (["mp3", "flac", "wav", "aac", "m4a", "ogg"].includes(ext))
    return <FileAudio className="h-[18px] w-[18px] text-teal-500" />;
  if (["zip", "rar", "7z", "tar", "gz", "bz2"].includes(ext))
    return <FileArchive className="h-[18px] w-[18px] text-amber-600" />;
  if (["pdf", "doc", "docx", "txt", "md", "xls", "xlsx", "ppt", "pptx"].includes(ext))
    return <FileText className="h-[18px] w-[18px] text-sky-600" />;
  return <FileIcon className="h-[18px] w-[18px] text-slate-400" />;
}

export function FileTable({
  connection,
  path,
  entries,
  loading,
  selected,
  onSelectionChange,
  onNavigate,
  onOpen,
  onDownload,
  onUploadFiles,
  onUploadFolder,
  onNewFolder,
  onRename,
  onDelete,
  onMove,
  onRefresh,
}: FileTableProps) {
  const [query, setQuery] = useState("");
  const [menu, setMenu] = useState<{ x: number; y: number; entry?: Entry } | null>(null);
  const [dropTarget, setDropTarget] = useState<string | null>(null);
  const anchor = useRef<number>(-1);

  const visible = useMemo(() => {
    const keyword = query.trim().toLowerCase();
    if (!keyword) return entries;
    return entries.filter((entry) => entry.name.toLowerCase().includes(keyword));
  }, [entries, query]);

  const segments = path.split("/").filter(Boolean);

  const selectedEntries = (): Entry[] => {
    const picked = entries.filter((entry) => selected.has(entry.path));
    if (picked.length) return picked;
    return [];
  };

  const rowMenuItems = (entry: Entry): MenuItemDef[] => [
    {
      label: "下载",
      icon: <Download className="h-3.5 w-3.5" />,
      onClick: () => {
        const picked = selected.has(entry.path) ? selectedEntries() : [entry];
        onDownload(picked.length ? picked : [entry]);
      },
    },
    { label: "", separator: true },
    {
      label: "重命名",
      icon: <Pencil className="h-3.5 w-3.5" />,
      onClick: () => onRename(entry),
    },
    {
      label: "删除",
      icon: <Trash2 className="h-3.5 w-3.5" />,
      danger: true,
      onClick: () => {
        const picked = selected.has(entry.path) ? selectedEntries() : [entry];
        onDelete(picked.length ? picked : [entry]);
      },
    },
  ];

  const blankMenuItems: MenuItemDef[] = [
    {
      label: "新建文件夹",
      icon: <FolderPlus className="h-3.5 w-3.5" />,
      onClick: onNewFolder,
    },
    {
      label: "上传文件",
      icon: <Upload className="h-3.5 w-3.5" />,
      onClick: onUploadFiles,
    },
    {
      label: "上传文件夹",
      icon: <UploadCloud className="h-3.5 w-3.5" />,
      onClick: onUploadFolder,
    },
    { label: "", separator: true },
    {
      label: "刷新",
      icon: <RefreshCw className="h-3.5 w-3.5" />,
      onClick: onRefresh,
    },
  ];

  const handleRowClick = (
    event: React.MouseEvent,
    entry: Entry,
    index: number,
  ) => {
    const next = new Set(selected);
    if (event.shiftKey && anchor.current >= 0) {
      const [from, to] = [anchor.current, index].sort((a, b) => a - b);
      for (let i = from; i <= to; i += 1) next.add(visible[i].path);
    } else if (event.metaKey || event.ctrlKey) {
      if (next.has(entry.path)) next.delete(entry.path);
      else next.add(entry.path);
      anchor.current = index;
    } else {
      next.clear();
      next.add(entry.path);
      anchor.current = index;
    }
    onSelectionChange(next);
  };

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="flex items-center gap-1.5 border-b border-border bg-white/60 px-4 py-2.5">
        <button
          onClick={() => onNavigate("/")}
          className="rounded-md p-1.5 text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground"
          title="根目录"
        >
          <Home className="h-4 w-4" />
        </button>
        <div className="flex min-w-0 flex-1 items-center gap-0.5 overflow-hidden text-[13.5px]">
          <button
            onClick={() => onNavigate("/")}
            className="shrink-0 rounded px-1.5 py-0.5 text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground"
          >
            根目录
          </button>
          {segments.map((segment, index) => {
            const target = `/${segments.slice(0, index + 1).join("/")}`;
            const last = index === segments.length - 1;
            return (
              <span key={target} className="flex min-w-0 items-center">
                <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground/50" />
                <button
                  onClick={() => onNavigate(target)}
                  className={cn(
                    "max-w-[200px] truncate rounded px-1.5 py-0.5 transition-colors hover:bg-secondary",
                    last ? "font-medium text-foreground" : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  {segment}
                </button>
              </span>
            );
          })}
        </div>

        <div className="relative w-[190px]">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground/70" />
          <Input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="搜索当前目录"
            className="h-8 pl-8 text-[13px]"
          />
        </div>
        <button
          onClick={onRefresh}
          className="rounded-md p-1.5 text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground"
          title="刷新"
        >
          <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
        </button>
      </div>

      <div className="flex items-center gap-2 border-b border-border bg-white px-4 py-2">
        <Button size="sm" variant="primary" onClick={onUploadFiles} disabled={!connection}>
          <Upload className="h-3.5 w-3.5" />
          上传文件
        </Button>
        <Button size="sm" onClick={onUploadFolder} disabled={!connection}>
          <UploadCloud className="h-3.5 w-3.5" />
          上传文件夹
        </Button>
        <Button size="sm" onClick={onNewFolder} disabled={!connection}>
          <FolderPlus className="h-3.5 w-3.5" />
          新建文件夹
        </Button>
        <div className="flex-1" />
        <Button
          size="sm"
          onClick={() => onDownload(selectedEntries())}
          disabled={!selected.size}
        >
          <Download className="h-3.5 w-3.5" />
          下载{selected.size ? ` (${selected.size})` : ""}
        </Button>
      </div>

      <div className="flex min-h-0 flex-1 flex-col bg-white">
        <div className="grid grid-cols-[minmax(0,1fr)_110px_170px_110px] items-center gap-3 border-b border-border bg-[hsl(220_33%_98%)] px-4 py-2 text-[12px] font-medium uppercase tracking-wide text-muted-foreground">
          <span>名称</span>
          <span className="text-right">大小</span>
          <span>修改时间</span>
          <span>类型</span>
        </div>

        <div
          className="min-h-0 flex-1 overflow-y-auto"
          onContextMenu={(event) => {
            event.preventDefault();
            setMenu({ x: event.clientX, y: event.clientY });
          }}
        >
          {!connection ? (
            <div className="flex h-full flex-col items-center justify-center pb-16 text-muted-foreground">
              <Folder className="h-10 w-10 text-muted-foreground/30" />
              <p className="mt-3 text-[14px]">请选择或添加一个服务器</p>
            </div>
          ) : loading && entries.length === 0 ? (
            <div className="flex h-full items-center justify-center gap-2 pb-16 text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />
              正在读取目录…
            </div>
          ) : visible.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center pb-16 text-muted-foreground">
              <Folder className="h-10 w-10 text-muted-foreground/30" />
              <p className="mt-3 text-[14px]">{query ? "没有匹配的文件" : "这个文件夹是空的"}</p>
            </div>
          ) : (
            visible.map((entry, index) => {
              const active = selected.has(entry.path);
              return (
                <div
                  key={entry.path}
                  draggable
                  onClick={(event) => handleRowClick(event, entry, index)}
                  onDoubleClick={() => onOpen(entry)}
                  onDragStart={(event) => {
                    const picked = selected.has(entry.path) ? selectedEntries() : [entry];
                    if (!selected.has(entry.path)) onSelectionChange(new Set([entry.path]));
                    event.dataTransfer.effectAllowed = "move";
                    event.dataTransfer.setData(
                      "application/x-fnos-paths",
                      JSON.stringify(picked.map((item) => item.path)),
                    );
                  }}
                  onDragEnd={() => setDropTarget(null)}
                  onDragOver={(event) => {
                    if (!entry.isDir) return;
                    if (!event.dataTransfer.types.includes("application/x-fnos-paths")) return;
                    event.preventDefault();
                    event.dataTransfer.dropEffect = "move";
                    if (dropTarget !== entry.path) setDropTarget(entry.path);
                  }}
                  onDragLeave={() => {
                    if (dropTarget === entry.path) setDropTarget(null);
                  }}
                  onDrop={(event) => {
                    if (!entry.isDir) return;
                    event.preventDefault();
                    event.stopPropagation();
                    setDropTarget(null);
                    try {
                      const raw = event.dataTransfer.getData("application/x-fnos-paths");
                      const paths: string[] = JSON.parse(raw || "[]");
                      const valid = paths.filter(
                        (item) => item !== entry.path && !entry.path.startsWith(`${item}/`),
                      );
                      if (valid.length) onMove(valid, entry.path);
                    } catch {
                      // 忽略非本应用产生的拖拽数据
                    }
                  }}
                  onContextMenu={(event) => {
                    event.preventDefault();
                    event.stopPropagation();
                    if (!selected.has(entry.path)) onSelectionChange(new Set([entry.path]));
                    setMenu({ x: event.clientX, y: event.clientY, entry });
                  }}
                  className={cn(
                    "grid cursor-default grid-cols-[minmax(0,1fr)_110px_170px_110px] items-center gap-3 border-b border-border/50 px-4 py-[9px] text-[14px] transition-colors",
                    active ? "bg-accent" : "hover:bg-secondary/50",
                    dropTarget === entry.path && "bg-accent ring-2 ring-inset ring-primary/60",
                  )}
                >
                  <div className="flex min-w-0 items-center gap-2.5">
                    {iconFor(entry)}
                    <span
                      className={cn(
                        "truncate",
                        entry.isDir ? "font-medium text-foreground" : "text-foreground/90",
                      )}
                    >
                      {entry.name}
                    </span>
                  </div>
                  <span className="text-right font-mono text-[12.5px] text-muted-foreground">
                    {entry.isDir ? "—" : formatBytes(entry.size)}
                  </span>
                  <span className="text-[12.5px] text-muted-foreground">
                    {formatTime(entry.mtime)}
                  </span>
                  <span className="text-[12.5px] text-muted-foreground">{entry.kind}</span>
                </div>
              );
            })
          )}
        </div>

        <div className="flex items-center justify-between border-t border-border bg-[hsl(220_33%_98%)] px-4 py-1.5 text-[12px] text-muted-foreground">
          <span>
            {entries.length} 项
            {selected.size ? ` · 已选 ${selected.size} 项` : ""}
            <span className="ml-2 text-muted-foreground/70">拖拽文件到窗口可上传</span>
          </span>
          <span>{connection ? connection.describe : "未连接"}</span>
        </div>
      </div>

      {menu ? (
        <ContextMenu
          x={menu.x}
          y={menu.y}
          onClose={() => setMenu(null)}
          items={menu.entry ? rowMenuItems(menu.entry) : blankMenuItems}
        />
      ) : null}
    </div>
  );
}
