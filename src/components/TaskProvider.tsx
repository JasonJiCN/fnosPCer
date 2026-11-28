import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { api, onProgress, onTaskBatch, onTaskList, type Stats, type Task, type TaskState } from "@/lib/api";

const emptyStats: Stats = { speed: 0, running: 0, queued: 0, paused: 0, total: 0 };

const STATE_LABEL: Record<TaskState, string> = {
  queued: "等待中",
  running: "传输中",
  paused: "已暂停",
  completed: "已完成",
  failed: "失败",
  canceled: "已取消",
};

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

interface TaskStoreValue {
  tasks: Task[];
  stats: Stats;
}

const TaskStoreContext = createContext<TaskStoreValue>({ tasks: [], stats: emptyStats });

export function useTaskStore(): TaskStoreValue {
  return useContext(TaskStoreContext);
}

/**
 * 传输任务单独放在这里：任务事件只刷新订阅者（侧栏统计、传输面板），
 * 不会连带重绘文件列表，避免传输时整页反复渲染造成卡顿。
 */
export function TaskProvider({
  children,
  onUploadsFinished,
}: {
  children: ReactNode;
  onUploadsFinished?: () => void;
}) {
  const [tasks, setTasks] = useState<Task[]>([]);
  const tasksRef = useRef<Task[]>([]);
  const statesRef = useRef<Map<string, string>>(new Map());
  const activeUploadsRef = useRef(0);
  const finishedRef = useRef(onUploadsFinished);
  finishedRef.current = onUploadsFinished;

  useEffect(() => {
    let disposed = false;
    let unlisteners: Array<() => void> = [];

    const apply = (next: Task[]) => {
      tasksRef.current = next;
      setTasks(next);

      // 统计上传完成情况：仅当这一批上传全部结束才通知刷新目录
      let completedUpload = false;
      let activeUploads = 0;
      for (const task of next) {
        if (task.kind === "upload") {
          if (task.state === "running" || task.state === "queued" || task.state === "paused") {
            activeUploads += 1;
          }
          if (
            task.state === "completed" &&
            statesRef.current.get(task.id) !== "completed"
          ) {
            completedUpload = true;
          }
        }
        statesRef.current.set(task.id, task.state);
      }
      const wasActive = activeUploadsRef.current;
      activeUploadsRef.current = activeUploads;
      if (completedUpload && wasActive > 0 && activeUploads === 0) {
        finishedRef.current?.();
      }
    };

    api
      .tasksList()
      .then((payload) => {
        if (!disposed) apply(payload.tasks);
      })
      .catch(() => {});

    Promise.all([
      onTaskList((payload) => {
        if (!disposed) apply(payload.tasks);
      }),
      onTaskBatch((updates) => {
        if (disposed || !updates.length) return;
        const byId = new Map(updates.map((item) => [item.id, item]));
        let changed = false;
        const next = tasksRef.current.map((task) => {
          const update = byId.get(task.id);
          if (!update) return task;
          byId.delete(task.id);
          changed = true;
          return update;
        });
        if (byId.size) {
          next.push(...byId.values());
          changed = true;
        }
        if (changed) apply(next);
      }),
      onProgress((items) => {
        if (disposed || !items.length) return;
        const byId = new Map(items.map((item) => [item.id, item]));
        let changed = false;
        const next = tasksRef.current.map((task) => {
          const progress = byId.get(task.id);
          if (!progress) return task;
          changed = true;
          return {
            ...task,
            transferred: progress.transferred,
            progress: progress.progress,
            speed: progress.speed,
            state: progress.state,
            stateLabel: STATE_LABEL[progress.state] ?? task.stateLabel,
          };
        });
        if (changed) apply(next);
      }),
    ]).then((unlisten) => {
      if (disposed) unlisten.forEach((fn) => fn());
      else unlisteners = unlisten;
    });

    return () => {
      disposed = true;
      unlisteners.forEach((fn) => fn());
    };
  }, []);

  const stats = useMemo(() => deriveStats(tasks), [tasks]);
  const value = useMemo(() => ({ tasks, stats }), [tasks, stats]);

  return <TaskStoreContext.Provider value={value}>{children}</TaskStoreContext.Provider>;
}
