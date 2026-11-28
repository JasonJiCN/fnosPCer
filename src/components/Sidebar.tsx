import { useState } from "react";
import {
  ArrowDownUp,
  MoreHorizontal,
  Pencil,
  Plus,
  RefreshCw,
  Server,
  Settings2,
  Trash2,
} from "lucide-react";
import type { Connection } from "@/lib/api";
import { formatSpeed } from "@/lib/utils";
import { Button, ContextMenu } from "@/components/ui";
import { useTaskStore } from "@/components/TaskProvider";
import { cn } from "@/lib/utils";

interface SidebarProps {
  connections: Connection[];
  activeId: string | null;
  onSelect: (id: string) => void;
  onAdd: () => void;
  onEdit: (connection: Connection) => void;
  onDelete: (connection: Connection) => void;
  onTest: (connection: Connection) => void;
  onOpenSettings: () => void;
}

export function Sidebar({
  connections,
  activeId,
  onSelect,
  onAdd,
  onEdit,
  onDelete,
  onTest,
  onOpenSettings,
}: SidebarProps) {
  const { stats } = useTaskStore();
  const [menu, setMenu] = useState<{
    x: number;
    y: number;
    connection: Connection;
  } | null>(null);

  return (
    <aside className="flex w-[286px] shrink-0 flex-col border-r border-border bg-white/75">
      <div className="flex items-center gap-3 px-5 pb-4 pt-5">
        <img
          src="/logo.png"
          alt="飞牛云盘"
          className="h-10 w-10 rounded-xl shadow-sm ring-1 ring-black/5"
        />
        <div className="min-w-0">
          <div className="text-[17px] font-semibold leading-tight text-foreground">
            飞牛云盘
          </div>
          <div className="text-[12.5px] text-muted-foreground">FnOS Cloud Drive</div>
        </div>
      </div>

      <div className="flex items-center justify-between px-5 pb-2 pt-1">
        <span className="text-[12.5px] font-semibold uppercase tracking-wide text-muted-foreground">
          服务器
        </span>
        <button
          onClick={onAdd}
          className="flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[12.5px] font-medium text-primary transition-colors hover:bg-accent"
        >
          <Plus className="h-3.5 w-3.5" />
          添加
        </button>
      </div>

      <div className="min-h-0 flex-1 space-y-1.5 overflow-y-auto px-3 pb-3">
        {connections.length === 0 ? (
          <div className="mx-2 mt-2 rounded-xl border border-dashed border-border px-4 py-6 text-center">
            <Server className="mx-auto h-6 w-6 text-muted-foreground/60" />
            <div className="mt-2 text-[13.5px] text-muted-foreground">还没有服务器</div>
            <Button size="sm" className="mt-3" onClick={onAdd}>
              <Plus className="h-3.5 w-3.5" />
              添加服务器
            </Button>
          </div>
        ) : null}

        {connections.map((connection) => {
          const active = connection.id === activeId;
          return (
            <div
              key={connection.id}
              onClick={() => onSelect(connection.id)}
              onContextMenu={(event) => {
                event.preventDefault();
                setMenu({ x: event.clientX, y: event.clientY, connection });
              }}
              className={cn(
                "group flex cursor-default items-center gap-3 rounded-xl border px-3 py-2.5 transition-colors",
                active
                  ? "border-primary/25 bg-accent"
                  : "border-transparent hover:border-border hover:bg-secondary/60",
              )}
            >
              <div
                className={cn(
                  "flex h-9 w-9 shrink-0 items-center justify-center rounded-lg",
                  active ? "bg-primary text-white shadow-sm" : "bg-secondary text-muted-foreground",
                )}
              >
                <Server className="h-[18px] w-[18px]" />
              </div>
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <span className="truncate text-[14.5px] font-medium text-foreground">
                    {connection.name || connection.host}
                  </span>
                  {active ? (
                    <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-500" />
                  ) : null}
                </div>
                <div className="truncate text-[12px] text-muted-foreground">
                  {connection.describe}
                </div>
              </div>
              <button
                onClick={(event) => {
                  event.stopPropagation();
                  const rect = event.currentTarget.getBoundingClientRect();
                  setMenu({ x: rect.left, y: rect.bottom + 4, connection });
                }}
                className="rounded-md p-1 text-muted-foreground opacity-0 transition-opacity hover:bg-white hover:text-foreground group-hover:opacity-100"
                aria-label="更多操作"
              >
                <MoreHorizontal className="h-4 w-4" />
              </button>
            </div>
          );
        })}
      </div>

      <div className="px-3 pb-3">
        <div className="rounded-xl border border-border bg-[hsl(220_33%_98%)] px-3.5 py-3">
          <div className="flex items-center justify-between text-[12.5px] font-medium text-muted-foreground">
            <span className="flex items-center gap-1.5">
              <ArrowDownUp className="h-3.5 w-3.5" />
              传输
            </span>
            <span className="font-mono text-[12.5px] text-foreground">
              {formatSpeed(stats.speed)}
            </span>
          </div>
          <div className="mt-2 grid grid-cols-3 gap-1 text-center">
            <div>
              <div className="text-[15px] font-semibold text-foreground">{stats.running}</div>
              <div className="text-[11.5px] text-muted-foreground">进行中</div>
            </div>
            <div>
              <div className="text-[15px] font-semibold text-foreground">{stats.queued}</div>
              <div className="text-[11.5px] text-muted-foreground">等待</div>
            </div>
            <div>
              <div className="text-[15px] font-semibold text-foreground">{stats.paused}</div>
              <div className="text-[11.5px] text-muted-foreground">暂停</div>
            </div>
          </div>
        </div>
      </div>

      <div className="border-t border-border px-3 py-3">
        <button
          onClick={onOpenSettings}
          className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-[14px] font-medium text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground"
        >
          <Settings2 className="h-[17px] w-[17px]" />
          设置
        </button>
      </div>

      {menu ? (
        <ContextMenu
          x={menu.x}
          y={menu.y}
          onClose={() => setMenu(null)}
          items={[
            {
              label: "编辑服务器",
              icon: <Pencil className="h-3.5 w-3.5" />,
              onClick: () => onEdit(menu.connection),
            },
            {
              label: "测试连接",
              icon: <RefreshCw className="h-3.5 w-3.5" />,
              onClick: () => onTest(menu.connection),
            },
            { label: "", separator: true },
            {
              label: "删除服务器",
              icon: <Trash2 className="h-3.5 w-3.5" />,
              danger: true,
              onClick: () => onDelete(menu.connection),
            },
          ]}
        />
      ) : null}
    </aside>
  );
}
