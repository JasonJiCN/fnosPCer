import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function formatBytes(bytes: number): string {
  if (!bytes) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value >= 100 || index === 0 ? Math.round(value) : value.toFixed(1)} ${units[index]}`;
}

export function formatSpeed(bytesPerSecond: number): string {
  if (!bytesPerSecond || bytesPerSecond < 1024) return "0 KB/s";
  return `${formatBytes(bytesPerSecond)}/s`;
}

export function formatTime(seconds: number): string {
  if (!seconds) return "—";
  const date = new Date(seconds * 1000);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
    date.getHours(),
  )}:${pad(date.getMinutes())}`;
}

export function joinRemote(parent: string, name: string): string {
  const clean = parent.replace(/\/+$/, "");
  return `${clean}/${name}`.replace(/\/{2,}/g, "/");
}

export function parentRemote(path: string): string {
  const clean = path.replace(/\/+$/, "");
  const index = clean.lastIndexOf("/");
  if (index <= 0) return "/";
  return clean.slice(0, index);
}

export function stateColor(state: string): string {
  switch (state) {
    case "running":
      return "text-primary";
    case "completed":
      return "text-emerald-600";
    case "failed":
      return "text-red-600";
    case "paused":
      return "text-amber-600";
    default:
      return "text-muted-foreground";
  }
}

export function progressClass(state: string): string {
  switch (state) {
    case "completed":
      return "bg-emerald-500";
    case "failed":
      return "bg-red-500";
    case "paused":
      return "bg-amber-500";
    case "canceled":
      return "bg-slate-400";
    default:
      return "bg-primary";
  }
}
