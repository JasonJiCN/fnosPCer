"""传输引擎：分段下载、分片上传、断点续传、暂停/取消/重试。"""

from .engine import TransferManager

__all__ = ["TransferManager"]
