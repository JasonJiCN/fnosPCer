"""端到端自测：本地启动 WebDAV / SFTP 服务，验证浏览、分段下载、断点续传、上传。

运行： .venv\\Scripts\\python.exe tests\\selftest.py
"""

from __future__ import annotations

import hashlib
import os
import shutil
import socket
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import paramiko
from cheroot import wsgi
from PySide6.QtCore import QCoreApplication
from wsgidav.wsgidav_app import WsgiDAVApp

from fnos_client.backends import create_backend
from fnos_client.config import AppConfig, ConnectionStore
from fnos_client.db import TaskStore
from fnos_client.models import Connection, Protocol, RemoteEntry, TaskState
from fnos_client.transfer.engine import TransferManager

USER, PASSWORD = "fnos", "test123"
FAILURES: list[str] = []
INVOCATIONS: list[tuple] = []


def check(condition: bool, label: str, detail: str = "") -> None:
    status = "PASS" if condition else "FAIL"
    print(f"  [{status}] {label}" + (f" — {detail}" if detail else ""))
    if not condition:
        FAILURES.append(label)


def md5(path: str) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def make_file(path: str, size: int) -> str:
    with open(path, "wb") as handle:
        remaining = size
        seed = 0
        while remaining > 0:
            block = os.urandom(min(1024 * 1024, remaining))
            block = bytes([seed % 251]) + block[1:]  # 保证内容可区分
            handle.write(block)
            remaining -= len(block)
            seed += 1
    return md5(path)


# ----------------------------------------------------------------------
# WebDAV 服务
# ----------------------------------------------------------------------
def start_webdav(root: str, port: int):
    app = WsgiDAVApp(
        {
            "host": "127.0.0.1",
            "port": port,
            "provider_mapping": {"/": root},
            "simple_dc": {"user_mapping": {"*": {USER: {"password": PASSWORD}}}},
            "http_authenticator": {
                "domain_controller": None,
                "accept_basic": True,
                "accept_digest": False,
                "default_to_digest": False,
            },
            "verbose": 0,
            "logging": {"enable_loggers": []},
        }
    )
    server = wsgi.Server(("127.0.0.1", port), app)
    thread = threading.Thread(target=server.start, daemon=True)
    thread.start()
    return server


# ----------------------------------------------------------------------
# 极简 SFTP 服务（基于 paramiko，仅用于本地自测）
# ----------------------------------------------------------------------
class _AuthServer(paramiko.ServerInterface):
    def check_auth_password(self, username, password):
        if username == USER and password == PASSWORD:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return "password"

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED


class _SFTPServer(paramiko.SFTPServerInterface):
    ROOT = ""

    def __init__(self, server, *args, **kwargs):
        super().__init__(server, *args, **kwargs)
        self.root = _SFTPServer.ROOT

    def _real(self, path: str) -> str:
        return os.path.join(self.root, path.lstrip("/").replace("..", ""))

    def list_folder(self, path):
        real = self._real(path)
        try:
            result = []
            for name in os.listdir(real):
                attr = paramiko.SFTPAttributes.from_stat(os.stat(os.path.join(real, name)))
                attr.filename = name
                result.append(attr)
            return result
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def lstat(self, path):
        try:
            attr = paramiko.SFTPAttributes.from_stat(os.lstat(self._real(path)))
            attr.filename = os.path.basename(path)
            return attr
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    stat = lstat

    def open(self, path, flags, attr):
        real = self._real(path)
        try:
            mode = "r+b" if os.path.exists(real) else "wb"
            handle = open(real, mode)
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)
        fobj = paramiko.SFTPHandle(flags)
        fobj.filename = real
        fobj.readfile = handle
        fobj.writefile = handle
        return fobj

    def remove(self, path):
        try:
            os.remove(self._real(path))
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)
        return paramiko.SFTP_OK

    def rename(self, oldpath, newpath):
        try:
            os.replace(self._real(oldpath), self._real(newpath))
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)
        return paramiko.SFTP_OK

    def posix_rename(self, oldpath, newpath):
        return self.rename(oldpath, newpath)

    def mkdir(self, path, attr):
        try:
            os.mkdir(self._real(path))
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)
        return paramiko.SFTP_OK


def start_sftp(root: str, port: int):
    _SFTPServer.ROOT = root
    key_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_test_host_key")
    host_key = paramiko.RSAKey.generate(2048) if not os.path.exists(key_path) else paramiko.RSAKey(filename=key_path)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", port))
    listener.listen(20)

    def serve() -> None:
        while True:
            try:
                client, _addr = listener.accept()
            except OSError:
                return
            transport = paramiko.Transport(client)
            transport.add_server_key(host_key)
            transport.set_subsystem_handler("sftp", paramiko.SFTPServer, _SFTPServer)
            try:
                transport.start_server(server=_AuthServer())
                channel = transport.accept(20)
                if channel is not None:
                    channel.get_pty = lambda *a, **k: None
            except Exception:
                transport.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return listener


# ----------------------------------------------------------------------
# 工具
# ----------------------------------------------------------------------
def wait_state(manager: TransferManager, task_id: str, states: set[TaskState], timeout: float = 180) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        task = manager.task(task_id)
        if task is not None and task.state in states:
            return True
        time.sleep(0.05)
    return False


def wait_progress(manager: TransferManager, task_id: str, minimum: int, timeout: float = 120) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        task = manager.task(task_id)
        if task is None:
            return False
        if task.state in (TaskState.FAILED, TaskState.COMPLETED):
            return task.transferred >= minimum
        if task.transferred >= minimum:
            return True
        time.sleep(0.03)
    return False


def make_manager(tmp: str, protocol: Protocol, port: int, tag: str | None = None, recreate: bool = True):
    tag = tag or f"{protocol.value}-{time.time_ns()}"
    connection = Connection(
        id=f"conn-{tag}",
        name="本地测试",
        protocol=protocol,
        host="127.0.0.1",
        port=port,
        username=USER,
        password=PASSWORD,
        root="/",
    )
    store = ConnectionStore(os.path.join(tmp, f"conns-{tag}.json"))
    if recreate:
        store.upsert(connection)
    else:
        connection = store.get(f"conn-{tag}") or connection
    task_db = TaskStore(os.path.join(tmp, f"tasks-{tag}.db"))
    config = AppConfig(max_concurrent=2, segments_per_task=4, auto_resume=True)
    manager = TransferManager(store, task_db, config)
    return manager, connection, store, task_db


def install_recorders() -> None:
    from fnos_client.backends import sftp as sftp_module
    from fnos_client.backends import webdav as webdav_module

    original = {
        "webdav.iter_range": webdav_module.WebDavBackend.iter_range,
        "webdav.open_upload": webdav_module.WebDavBackend.open_upload,
        "sftp.iter_range": sftp_module.SftpBackend.iter_range,
        "sftp.open_upload": sftp_module.SftpBackend.open_upload,
    }

    def make_iter(key):
        def generator(self, path, start, end):
            INVOCATIONS.append(("range", int(start), int(end)))
            yield from original[key](self, path, start, end)

        return generator

    def make_upload(class_name, key):
        def opener(self, tmp, final, total):
            handle = original[key](self, tmp, final, total)
            INVOCATIONS.append((f"upload-open-{class_name}", int(handle.offset)))
            return handle

        return opener

    webdav_module.WebDavBackend.iter_range = make_iter("webdav.iter_range")
    sftp_module.SftpBackend.iter_range = make_iter("sftp.iter_range")
    webdav_module.WebDavBackend.open_upload = make_upload("webdav", "webdav.open_upload")
    sftp_module.SftpBackend.open_upload = make_upload("sftp", "sftp.open_upload")


# ----------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------
def main() -> int:
    _app = QCoreApplication(sys.argv)
    install_recorders()

    work = tempfile.mkdtemp(prefix="fnos-selftest-")
    remote_root = os.path.join(work, "remote")
    local_root = os.path.join(work, "local")
    os.makedirs(remote_root, exist_ok=True)
    os.makedirs(local_root, exist_ok=True)

    big_size = 42 * 1024 * 1024
    big_md5 = make_file(os.path.join(remote_root, "big.bin"), big_size)
    small_md5 = make_file(os.path.join(remote_root, "small.txt"), 1024 * 512)
    os.makedirs(os.path.join(remote_root, "子目录"), exist_ok=True)

    webdav_port, sftp_port = 18080, 18022
    webdav_server = start_webdav(remote_root, webdav_port)
    sftp_listener = start_sftp(remote_root, sftp_port)
    time.sleep(0.8)
    print(f"测试目录: {work}\n")

    try:
        # ---------------- 1. 直接后端检查 ----------------
        print("== 1. WebDAV 后端基础能力 ==")
        conn = Connection(
            name="wd", protocol=Protocol.WEBDAV, host="127.0.0.1", port=webdav_port,
            username=USER, password=PASSWORD, root="/",
        )
        backend = create_backend(conn)
        backend.connect()
        entries = backend.list_dir("/")
        names = {e.name for e in entries}
        check("big.bin" in names and "子目录" in names, "列目录", f"{sorted(names)}")
        check(any(e.is_dir and e.name == "子目录" for e in entries), "识别文件夹")
        check(backend.size("/big.bin") == big_size, "读取文件大小", str(backend.size("/big.bin")))
        check(backend.probe_range("/big.bin"), "支持 Range 请求")
        chunk = b"".join(backend.iter_range("/big.bin", 1024, 2048))
        with open(os.path.join(remote_root, "big.bin"), "rb") as fh:
            fh.seek(1024)
            expected = fh.read(1024)
        check(chunk == expected, "区间读取内容正确")
        backend.close()

        # ---------------- 2. WebDAV 分片下载 ----------------
        print("\n== 2. WebDAV 分段并发生成下载 ==")
        manager, conn, store, task_db = make_manager(work, Protocol.WEBDAV, webdav_port, tag="wd")
        INVOCATIONS.clear()
        entry = RemoteEntry(name="big.bin", path="/big.bin", is_dir=False, size=big_size)
        task = manager.add_download(conn, entry, local_root)
        ok = wait_state(manager, task.id, {TaskState.COMPLETED, TaskState.FAILED}, 240)
        check(ok and task.state is TaskState.COMPLETED, "下载完成", task.error)
        check(md5(task.local_path) == big_md5, "文件校验一致")
        check(not os.path.exists(task.local_path + ".fnpart"), "临时文件已清理")
        ranges = [i for i in INVOCATIONS if i[0] == "range"]
        check(len(ranges) >= 4, "产生多个并发区间请求", f"{len(ranges)} 次")

        # ---------------- 3. WebDAV 断点续传 ----------------
        print("\n== 3. WebDAV 暂停后断点续传 ==")
        target_dir = os.path.join(local_root, "resume")
        os.makedirs(target_dir, exist_ok=True)
        task2 = manager.add_download(conn, RemoteEntry("big2.bin", "/big.bin", False, big_size), target_dir)
        check(wait_progress(manager, task2.id, 8 * 1024 * 1024), "已开始下载")
        manager.pause(task2.id)
        check(wait_state(manager, task2.id, {TaskState.PAUSED}), "进入暂停状态")
        before = manager.task(task2.id).transferred
        saved = [dict(s) for s in manager.task(task2.id).segments]
        check(before > 0 and any(s["pos"] > s["start"] for s in saved), "已记录分段进度",
              f"{before // 1024 // 1024}MB")
        INVOCATIONS.clear()
        manager.resume(task2.id)
        ok = wait_state(manager, task2.id, {TaskState.COMPLETED, TaskState.FAILED}, 240)
        after = manager.task(task2.id)
        check(ok and after.state is TaskState.COMPLETED, "续传完成", after.error)
        check(md5(after.local_path) == big_md5, "续传后文件校验一致")
        resumed = [i for i in INVOCATIONS if i[0] == "range"]
        resumed_bytes = sum(i[2] - i[1] for i in resumed)
        check(resumed_bytes < big_size * 0.95, "未从头重新下载",
              f"续传请求 {resumed_bytes // 1024 // 1024}MB / {big_size // 1024 // 1024}MB")
        check(all(i[1] > 0 for i in resumed[:1]) or resumed_bytes < big_size, "起始偏移已前进")

        # ---------------- 4. WebDAV 上传 ----------------
        print("\n== 4. WebDAV 上传（含服务器兼容性降级） ==")
        upload_src = os.path.join(work, "upload.bin")
        upload_md5 = make_file(upload_src, 18 * 1024 * 1024)
        INVOCATIONS.clear()
        up = manager.add_upload(conn, upload_src, "/")
        ok = wait_state(manager, up.id, {TaskState.COMPLETED, TaskState.FAILED}, 240)
        check(ok and up.state is TaskState.COMPLETED, "上传完成", up.error)
        remote_copy = os.path.join(remote_root, "upload.bin")
        check(os.path.exists(remote_copy) and md5(remote_copy) == upload_md5, "远程文件校验一致")
        check(not os.path.exists(remote_copy + ".fnpart"), "临时文件已清理")
        opens = [i for i in INVOCATIONS if i[0] == "upload-open-webdav"]
        print(f"  [INFO] 上传起始偏移记录: {opens}")

        # ---------------- 5. SFTP 下载 + 续传 ----------------
        print("\n== 5. SFTP 下载与断点续传 ==")
        manager_s, conn_s, store_s, db_s = make_manager(work, Protocol.SFTP, sftp_port, tag="sftp")
        sftp_dir = os.path.join(local_root, "sftp")
        os.makedirs(sftp_dir, exist_ok=True)
        task3 = manager_s.add_download(conn_s, RemoteEntry("big.bin", "/big.bin", False, big_size), sftp_dir)
        check(wait_progress(manager_s, task3.id, 6 * 1024 * 1024), "SFTP 下载已开始")
        manager_s.pause(task3.id)
        check(wait_state(manager_s, task3.id, {TaskState.PAUSED}), "SFTP 下载暂停")
        manager_s.resume(task3.id)
        ok = wait_state(manager_s, task3.id, {TaskState.COMPLETED, TaskState.FAILED}, 240)
        check(ok and task3.state is TaskState.COMPLETED, "SFTP 续传完成", task3.error)
        check(md5(task3.local_path) == big_md5, "SFTP 下载校验一致")

        # ---------------- 6. SFTP 上传 + 续传 ----------------
        print("\n== 6. SFTP 上传与断点续传 ==")
        sftp_src = os.path.join(work, "sftp-up.bin")
        sftp_md5 = make_file(sftp_src, 30 * 1024 * 1024)
        INVOCATIONS.clear()
        up2 = manager_s.add_upload(conn_s, sftp_src, "/")
        check(wait_progress(manager_s, up2.id, 8 * 1024 * 1024), "SFTP 上传已开始")
        manager_s.pause(up2.id)
        check(wait_state(manager_s, up2.id, {TaskState.PAUSED}), "SFTP 上传暂停")
        paused_bytes = manager_s.task(up2.id).transferred
        manager_s.resume(up2.id)
        ok = wait_state(manager_s, up2.id, {TaskState.COMPLETED, TaskState.FAILED}, 240)
        check(ok and up2.state is TaskState.COMPLETED, "SFTP 上传续传完成", up2.error)
        remote_sftp_copy = os.path.join(remote_root, "sftp-up.bin")
        check(os.path.exists(remote_sftp_copy) and md5(remote_sftp_copy) == sftp_md5, "SFTP 远程文件校验一致")
        opens = [i for i in INVOCATIONS if i[0] == "upload-open-sftp"]
        resumed_offset = max((i[1] for i in opens), default=0)
        check(resumed_offset > 0, "续传时从已上传位置继续",
              f"暂停 {paused_bytes // 1024 // 1024}MB，续传起点 {resumed_offset // 1024 // 1024}MB")

        # ---------------- 7. 进程重启恢复 ----------------
        print("\n== 7. 模拟应用重启后的任务恢复 ==")
        restart_dir = os.path.join(local_root, "restart")
        os.makedirs(restart_dir, exist_ok=True)
        task4 = manager_s.add_download(conn_s, RemoteEntry("big3.bin", "/big.bin", False, big_size), restart_dir)
        check(wait_progress(manager_s, task4.id, 5 * 1024 * 1024), "下载进行中")
        manager_s.pause(task4.id)
        wait_state(manager_s, task4.id, {TaskState.PAUSED})
        saved_task = manager_s.task(task4.id)
        local_path = saved_task.local_path
        manager_s.shutdown()

        manager_s2, conn_s2, store_s2, db_s2 = make_manager(
            work, Protocol.SFTP, sftp_port, tag="sftp", recreate=False
        )
        manager_s2.load_existing()
        time.sleep(0.3)
        restored = manager_s2.task(task4.id)
        check(restored is not None, "任务从数据库恢复")
        if restored is not None:
            manager_s2.resume(restored.id)
            ok = wait_state(manager_s2, restored.id, {TaskState.COMPLETED, TaskState.FAILED}, 240)
            check(ok and restored.state is TaskState.COMPLETED, "重启后继续传输完成", restored.error)
            check(os.path.exists(local_path) and md5(local_path) == big_md5, "重启续传文件校验一致")
        manager_s2.shutdown()

        manager.shutdown()
    finally:
        try:
            webdav_server.stop()
        except Exception:
            pass
        try:
            sftp_listener.close()
        except Exception:
            pass

    print()
    if FAILURES:
        print(f"失败 {len(FAILURES)} 项: {FAILURES}")
        return 1
    print("全部自测通过")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
