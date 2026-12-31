import { useEffect, useState } from "react";
import { FolderOpen, ShieldAlert } from "lucide-react";
import type { Connection, ConnectionInput, Protocol, Settings } from "@/lib/api";
import { api } from "@/lib/api";
import { Button, Field, Input, Modal, Select, Switch } from "@/components/ui";

// ---------------------------------------------------------------------------
// 连接编辑
// ---------------------------------------------------------------------------

const PROTOCOL_DEFAULT_PORT: Record<Protocol, number> = {
  webdav: 5005,
  sftp: 22,
  ftp: 21,
  ftps: 21,
};

const DEFAULT_PORTS = [...Object.values(PROTOCOL_DEFAULT_PORT), 5006, 990];

const emptyConnection: ConnectionInput = {
  id: null,
  name: "",
  protocol: "webdav",
  host: "",
  port: 5005,
  username: "",
  password: "",
  root: "/",
  secure: false,
  insecure: false,
};

export function ConnectionDialog({
  open,
  initial,
  busy,
  onClose,
  onSave,
  onTest,
}: {
  open: boolean;
  initial: Connection | null;
  busy: boolean;
  onClose: () => void;
  onSave: (input: ConnectionInput) => Promise<void>;
  onTest: (input: ConnectionInput) => Promise<void>;
}) {
  const [form, setForm] = useState<ConnectionInput>(emptyConnection);

  useEffect(() => {
    if (!open) return;
    setForm(
      initial
        ? {
            id: initial.id,
            name: initial.name,
            protocol: initial.protocol,
            host: initial.host,
            port: initial.port,
            username: initial.username,
            password: initial.password,
            root: initial.root,
            secure: initial.secure,
            insecure: initial.insecure,
          }
        : { ...emptyConnection },
    );
  }, [open, initial]);

  const patch = (value: Partial<ConnectionInput>) =>
    setForm((previous) => ({ ...previous, ...value }));

  const submit = async () => {
    if (!form.host.trim()) return;
    await onSave(form);
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={initial ? "编辑服务器" : "添加服务器"}
      description="支持 WebDAV、SFTP、FTP 与 FTPS 服务器"
      width={560}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>
            取消
          </Button>
          <Button variant="secondary" onClick={() => onTest(form)} disabled={busy || !form.host}>
            测试连接
          </Button>
          <Button variant="primary" onClick={submit} disabled={busy || !form.host}>
            {busy ? "保存中…" : "保存"}
          </Button>
        </>
      }
    >
      <div className="grid grid-cols-2 gap-3.5">
        <Field label="名称" className="col-span-2">
          <Input
            value={form.name}
            placeholder="例如：家里的飞牛 NAS"
            onChange={(event) => patch({ name: event.target.value })}
          />
        </Field>

        <Field label="协议">
          <Select
            value={form.protocol}
            onChange={(event) => {
              const protocol = event.target.value as Protocol;
              patch({
                protocol,
                port: DEFAULT_PORTS.includes(form.port)
                  ? PROTOCOL_DEFAULT_PORT[protocol]
                  : form.port,
              });
            }}
          >
            <option value="webdav">WebDAV</option>
            <option value="sftp">SFTP</option>
            <option value="ftp">FTP</option>
            <option value="ftps">FTPS（TLS 加密）</option>
          </Select>
        </Field>

        <Field label="端口">
          <Input
            type="number"
            value={form.port}
            onChange={(event) => patch({ port: Number(event.target.value) || 0 })}
          />
        </Field>

        <Field label="服务器地址" className="col-span-2">
          <Input
            value={form.host}
            placeholder="例如：192.168.1.10 或 nas.example.com"
            onChange={(event) => patch({ host: event.target.value })}
          />
        </Field>

        <Field label="用户名">
          <Input
            value={form.username}
            autoComplete="off"
            onChange={(event) => patch({ username: event.target.value })}
          />
        </Field>

        <Field label="密码">
          <Input
            type="password"
            value={form.password}
            placeholder={initial ? "留空则不修改" : ""}
            autoComplete="new-password"
            onChange={(event) => patch({ password: event.target.value })}
          />
        </Field>

        <Field label="根目录" className="col-span-2" hint="留空则使用服务器默认目录">
          <Input
            value={form.root}
            placeholder="/"
            onChange={(event) => patch({ root: event.target.value })}
          />
        </Field>

        {form.protocol === "webdav" || form.protocol === "ftps" ? (
          <>
            <div className="col-span-2 grid grid-cols-2 gap-3 rounded-lg border border-border bg-[hsl(220_33%_98%)] px-3.5 py-3">
              {form.protocol === "webdav" ? (
                <Switch
                  checked={form.secure}
                  onChange={(secure) =>
                    patch({
                      secure,
                      port:
                        form.port === 5005 || form.port === 5006
                          ? secure
                            ? 5006
                            : 5005
                          : form.port,
                    })
                  }
                  label="使用 HTTPS"
                />
              ) : (
                <div className="flex items-center text-[13px] text-muted-foreground">
                  FTPS 已启用 TLS（990 端口为隐式 TLS）
                </div>
              )}
              <Switch
                checked={form.insecure}
                onChange={(insecure) => patch({ insecure })}
                label="忽略证书错误"
              />
            </div>
            {form.insecure ? (
              <div className="col-span-2 flex items-start gap-2 rounded-lg bg-amber-50 px-3 py-2 text-[12.5px] text-amber-700">
                <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
                忽略证书错误会降低连接安全性，仅建议在自签名证书的内网环境使用。
              </div>
            ) : null}
          </>
        ) : null}
      </div>
    </Modal>
  );
}

// ---------------------------------------------------------------------------
// 设置
// ---------------------------------------------------------------------------

export function SettingsDialog({
  open,
  settings,
  onClose,
  onSave,
}: {
  open: boolean;
  settings: Settings | null;
  onClose: () => void;
  onSave: (settings: Settings) => Promise<void>;
}) {
  const [draft, setDraft] = useState<Settings | null>(settings);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (open) setDraft(settings);
  }, [open, settings]);

  if (!draft) return null;

  const patch = (value: Partial<Settings>) =>
    setDraft((previous) => (previous ? { ...previous, ...value } : previous));

  const chooseDir = async () => {
    const dir = await api.pickDirectory();
    if (dir) patch({ downloadDir: dir, downloadDirEffective: dir });
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="设置"
      width={540}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>
            取消
          </Button>
          <Button
            variant="primary"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              try {
                await onSave(draft);
              } finally {
                setBusy(false);
              }
            }}
          >
            保存
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-3.5">
          <Field label="同时传输任务数" hint="1 - 16">
            <Input
              type="number"
              min={1}
              max={16}
              value={draft.maxConcurrent}
              onChange={(event) => patch({ maxConcurrent: Number(event.target.value) || 1 })}
            />
          </Field>
          <Field label="单任务分段数" hint="1 - 16">
            <Input
              type="number"
              min={1}
              max={16}
              value={draft.segmentsPerTask}
              onChange={(event) => patch({ segmentsPerTask: Number(event.target.value) || 1 })}
            />
          </Field>
        </div>

        <Field label="默认下载目录">
          <div className="flex gap-2">
            <Input value={draft.downloadDirEffective} readOnly className="font-mono text-[12.5px]" />
            <Button onClick={chooseDir} className="shrink-0">
              <FolderOpen className="h-4 w-4" />
              选择
            </Button>
          </div>
        </Field>

        <Field label="文件夹上传时同名文件处理">
          <Select
            value={draft.uploadConflict}
            onChange={(event) =>
              patch({ uploadConflict: event.target.value as Settings["uploadConflict"] })
            }
          >
            <option value="rename">自动重命名（推荐）</option>
            <option value="overwrite">覆盖已有文件</option>
            <option value="skip">跳过已有文件</option>
          </Select>
        </Field>

        <div className="space-y-3 rounded-lg border border-border bg-[hsl(220_33%_98%)] px-4 py-3">
          <Switch
            checked={draft.autoResume}
            onChange={(autoResume) => patch({ autoResume })}
            label="启动时自动继续未完成的传输"
          />
          <Switch
            checked={draft.closeToTray}
            onChange={(closeToTray) => patch({ closeToTray })}
            label="关闭窗口时收起到托盘"
          />
          <Switch
            checked={draft.autostart}
            onChange={(autostart) => patch({ autostart })}
            label="开机自动启动"
          />
        </div>
      </div>
    </Modal>
  );
}

// ---------------------------------------------------------------------------
// 通用输入 / 确认
// ---------------------------------------------------------------------------

export function PromptDialog({
  open,
  title,
  label,
  initial,
  confirmText = "确定",
  onClose,
  onConfirm,
}: {
  open: boolean;
  title: string;
  label: string;
  initial?: string;
  confirmText?: string;
  onClose: () => void;
  onConfirm: (value: string) => Promise<void>;
}) {
  const [value, setValue] = useState(initial ?? "");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (open) setValue(initial ?? "");
  }, [open, initial]);

  const submit = async () => {
    if (!value.trim()) return;
    setBusy(true);
    try {
      await onConfirm(value.trim());
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={title}
      width={420}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>
            取消
          </Button>
          <Button variant="primary" onClick={submit} disabled={busy || !value.trim()}>
            {confirmText}
          </Button>
        </>
      }
    >
      <Field label={label}>
        <Input
          autoFocus
          value={value}
          onChange={(event) => setValue(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") submit();
          }}
        />
      </Field>
    </Modal>
  );
}

export function ConfirmDialog({
  open,
  title,
  message,
  confirmText = "确定",
  danger,
  onClose,
  onConfirm,
}: {
  open: boolean;
  title: string;
  message: string;
  confirmText?: string;
  danger?: boolean;
  onClose: () => void;
  onConfirm: () => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={title}
      width={420}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>
            取消
          </Button>
          <Button
            variant={danger ? "danger" : "primary"}
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              try {
                await onConfirm();
              } finally {
                setBusy(false);
              }
            }}
          >
            {confirmText}
          </Button>
        </>
      }
    >
      <p className="whitespace-pre-wrap text-[14px] leading-relaxed text-muted-foreground">
        {message}
      </p>
    </Modal>
  );
}
