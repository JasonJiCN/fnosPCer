import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDownToLine,
  ArrowUpFromLine,
  ChevronDown,
  ChevronUp,
  ExternalLink,
  Loader2,
  Pause,
  Play,
  RotateCcw,
  Trash2,
  X,
} from "lucide-react";
import { cn, formatBytes, formatSpeed, progressClass, stateColor } from "@/lib/utils";
import { Button, Badge, Progress } from "@/components/ui";
import { useTaskStore } from "@/components/TaskProvider";

interface TransfersProps {
  open: boolean;
  onToggle: () => void;
  onAction: (id: string, action: string) => void;
  onGlobal: (action: string) => void;
}

type Tab = "all" | "download" | "upload";

const MAX_ROWS = 200;

export function Transfers({ open, onToggle, onAction, onGlobal }: TransfersProps) {
  const { tasks, stats } = useTaskStore();
  const [tab, setTab] = useState<Tab>("all");

  const filtered = useMemo(
    () => (tab === "all" ? tasks : tasks.filter((task) => task.kind === tab)),
    [tasks, tab],
  );

  // 历史任务可能上万条，界面最多渲染 200 行，避免 DOM 过大导致卡顿
  const visible = useMemo(() => {
    const isActive = (task: (typeof filtered)[number]) =>
      task.state === "running" || task.state === "queued" || task.state === "paused";
    const activeTasks = filtered.filter(isActive);
    const finishedTasks = filtered.filter((task) => !isActive(task));
    if (activeTasks.length >= MAX_ROWS) return activeTasks.slice(0, MAX_ROWS);
    return [...activeTasks, ...finishedTasks.slice(-(MAX_ROWS - activeTasks.length))];
  }, [filtered]);

  const tabs: { key: Tab; label: string; count: number }[] = [
    { key: "all", label: "全部", count: tasks.length },
    { key: "download", label: "下载", count: tasks.filter((task) => task.kind === "download").length },
    { key: "upload", label: "上传", count: tasks.filter((task) => task.kind === "upload").length },
  ];

  const completedCount = tasks.filter((task) => task.state === "completed").length;
  const failedCount = tasks.filter((task) => task.state === "failed").length;
  const finishedCount = tasks.filter((task) =>
    ["completed", "failed", "canceled"].includes(task.state),
  ).length;
  const overall = tasks.length ? completedCount / tasks.length : 0;

  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!menuOpen) return;
    const close = (event: MouseEvent) => {
      if (!menuRef.current?.contains(event.target as Node)) setMenuOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [menuOpen]);

  const clearItems = [
    { action: "clear_all", label: "清理全部", count: finishedCount },
    { action: "clear_finished", label: "清理已完成", count: completedCount },
    { action: "clear_failed", label: "清理失败", count: failedCount },
  ];

  return (
    <section className="shrink-0 border-t border-border bg-white">
      <div className="flex h-11 items-center gap-3 px-4">
        <button
          onClick={onToggle}
          className="flex items-center gap-1.5 text-[14px] font-semibold text-foreground"
        >
          传输列表
          {open ? (
            <ChevronDown className="h-4 w-4 text-muted-foreground" />
          ) : (
            <ChevronUp className="h-4 w-4 text-muted-foreground" />
          )}
        </button>
        <span className="text-[12.5px] text-muted-foreground">
          {stats.running
            ? `${stats.running} 个传输中`
            : stats.queued
              ? `${stats.queued} 个等待中`
              : "暂无进行中的任务"}{" "}
          · {formatSpeed(stats.speed)}
        </span>

        <div className="ml-2 flex items-center gap-0.5 rounded-lg bg-secondary/70 p-0.5">
          {tabs.map((item) => (
            <button
              key={item.key}
              onClick={() => setTab(item.key)}
              className={cn(
                "rounded-md px-2.5 py-1 text-[12.5px] font-medium transition-colors",
                tab === item.key
                  ? "bg-white text-foreground shadow-sm"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {item.label}
              <span className="ml-1 text-[11.5px] text-muted-foreground">{item.count}</span>
            </button>
          ))}
        </div>

        <div className="flex-1" />
        <Button size="sm" variant="ghost" onClick={() => onGlobal("resume_all")}>
          全部开始
        </Button>
        <Button size="sm" variant="ghost" onClick={() => onGlobal("pause_all")}>
          全部暂停
        </Button>
        <div ref={menuRef} className="relative">
          <Button size="sm" variant="ghost" onClick={() => setMenuOpen((value) => !value)}>
            清理
            <ChevronDown
              className={cn("h-3.5 w-3.5 transition-transform", menuOpen && "rotate-180")}
            />
          </Button>
          {menuOpen ? (
            <div className="absolute bottom-full right-0 z-30 mb-1 w-44 overflow-hidden rounded-lg border border-border bg-white py-1 shadow-lg">
              {clearItems.map((item) => (
                <button
                  key={item.action}
                  disabled={item.count === 0}
                  onClick={() => {
                    setMenuOpen(false);
                    onGlobal(item.action);
                  }}
                  className="flex w-full items-center justify-between px-3 py-1.5 text-left text-[13px] text-foreground transition-colors hover:bg-secondary disabled:pointer-events-none disabled:text-muted-foreground/60"
                >
                  <span>{item.label}</span>
                  <span className="font-mono text-[11.5px] text-muted-foreground">
                    {item.count}
                  </span>
                </button>
              ))}
            </div>
          ) : null}
        </div>
      </div>

      {open ? (
        <>
          {tasks.length ? (
            <div className="flex items-center gap-3 border-t border-border/70 px-4 py-2">
              <Progress
                value={overall}
                className="h-1.5 max-w-[520px] flex-1"
                barClassName="bg-emerald-500"
              />
              <span className="shrink-0 text-[12px] text-muted-foreground">
                已完成 {completedCount} / {tasks.length}
                {failedCount ? ` · 失败 ${failedCount}` : ""}
              </span>
            </div>
          ) : null}
          <div className="h-[216px] overflow-y-auto border-t border-border/70">
          {filtered.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center text-muted-foreground">
              <ArrowDownToLine className="h-7 w-7 text-muted-foreground/30" />
              <p className="mt-2 text-[13px]">还没有传输任务</p>
            </div>
          ) : (
            <>
              {visible.map((task) => {
              const running = task.state === "running";
              const finished = ["completed", "failed", "canceled"].includes(task.state);
              return (
                <div
                  key={task.id}
                  className="flex items-center gap-3 border-b border-border/60 px-4 py-2.5 transition-colors hover:bg-secondary/40"
                >
                  <div
                    className={cn(
                      "flex h-8 w-8 shrink-0 items-center justify-center rounded-lg",
                      task.kind === "download"
                        ? "bg-accent text-accent-foreground"
                        : "bg-emerald-50 text-emerald-600",
                    )}
                  >
                    {task.kind === "download" ? (
                      <ArrowDownToLine className="h-4 w-4" />
                    ) : (
                      <ArrowUpFromLine className="h-4 w-4" />
                    )}
                  </div>

                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="truncate text-[13.5px] font-medium text-foreground">
                        {task.name}
                      </span>
                      <span className={cn("shrink-0 text-[12px] font-medium", stateColor(task.state))}>
                        {running ? (
                          <span className="flex items-center gap-1">
                            <Loader2 className="h-3 w-3 animate-spin" />
                            {task.stateLabel}
                          </span>
                        ) : (
                          task.stateLabel
                        )}
                      </span>
                      {task.state === "paused" ? (
                        task.resumable ? (
                          <Badge tone="muted" className="shrink-0">
                            可续传
                          </Badge>
                        ) : (
                          <span title="该服务器不支持文件内续传，继续会重新上传">
                            <Badge tone="warning" className="shrink-0">
                              重新上传
                            </Badge>
                          </span>
                        )
                      ) : null}
                      {task.error ? (
                        <span className="truncate text-[11.5px] text-red-500">{task.error}</span>
                      ) : null}
                    </div>
                    <div className="mt-1 flex items-center gap-2">
                      <Progress
                        value={task.progress}
                        className="h-1 max-w-[420px] flex-1"
                        barClassName={progressClass(task.state)}
                      />
                      <span className="shrink-0 font-mono text-[11.5px] text-muted-foreground">
                        {task.size
                          ? `${Math.round(task.progress * 100)}% · ${formatBytes(
                              task.transferred,
                            )} / ${formatBytes(task.size)}`
                          : formatBytes(task.transferred)}
                      </span>
                    </div>
                  </div>

                  <span className="w-[86px] shrink-0 text-right font-mono text-[12px] text-muted-foreground">
                    {running ? formatSpeed(task.speed) : ""}
                  </span>

                  <div className="flex w-[104px] shrink-0 items-center justify-end gap-0.5">
                    {running || task.state === "queued" ? (
                      <>
                        <IconAction
                          title="暂停"
                          onClick={() => onAction(task.id, "pause")}
                          icon={<Pause className="h-3.5 w-3.5" />}
                        />
                        <IconAction
                          title="取消"
                          onClick={() => onAction(task.id, "cancel")}
                          icon={<X className="h-3.5 w-3.5" />}
                        />
                      </>
                    ) : null}
                    {task.state === "paused" ? (
                      <>
                        <IconAction
                          title="继续"
                          onClick={() => onAction(task.id, "resume")}
                          icon={<Play className="h-3.5 w-3.5" />}
                        />
                        <IconAction
                          title="取消"
                          onClick={() => onAction(task.id, "cancel")}
                          icon={<X className="h-3.5 w-3.5" />}
                        />
                      </>
                    ) : null}
                    {task.state === "failed" ? (
                      <IconAction
                        title="重试"
                        onClick={() => onAction(task.id, "retry")}
                        icon={<RotateCcw className="h-3.5 w-3.5" />}
                      />
                    ) : null}
                    {task.state === "completed" ? (
                      <IconAction
                        title="打开所在位置"
                        onClick={() => onAction(task.id, "open")}
                        icon={<ExternalLink className="h-3.5 w-3.5" />}
                      />
                    ) : null}
                    {finished ? (
                      <IconAction
                        title="移除记录"
                        onClick={() => onAction(task.id, "remove")}
                        icon={<Trash2 className="h-3.5 w-3.5" />}
                      />
                    ) : null}
                  </div>
                </div>
              );
            })}
              {filtered.length > visible.length ? (
                <div className="px-4 py-2 text-center text-[12px] text-muted-foreground">
                  仅显示 {visible.length} / {filtered.length} 项
                </div>
              ) : null}
            </>
          )}
          </div>
        </>
      ) : null}
    </section>
  );
}

function IconAction({
  title,
  icon,
  onClick,
}: {
  title: string;
  icon: React.ReactNode;
  onClick: () => void;
}) {
  return (
    <button
      title={title}
      onClick={onClick}
      className="rounded-md p-1.5 text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground"
    >
      {icon}
    </button>
  );
}
