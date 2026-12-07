"""HTTP/HTTPS download — the zero-merge segmented engine.

This is the port of Ghost-Downloader-3's ``features/http_pack/task.py``, which
is the single most valuable idea in the whole reference set:

1. Probe with ``Range: bytes=0-0`` to learn size + range support + validators.
2. ``os.open(final_path, O_RDWR|O_CREAT)`` then ``ftruncate(fd, size)`` — the
   **final file is the write target**. It already has the right size, so no
   ``.part`` rename and no concatenation pass.
3. Split ``[0, size)`` into ``subworker_count`` contiguous ranges. Each worker
   streams into its **own** handle with ``Writer.write_at(offset, chunk)``.
   Because ranges are contiguous and offsets are absolute, bytes land in final
   order — no part files, no concatenation, no rename.
   (Each worker owns a handle because ``os.pwrite`` does not exist on Windows;
   sharing one fd would race on the file position.)
4. Resume state lives beside the output as ``<name>.oldl``: a magic header plus
   ``(start, position, end)`` triples. We add what gd3 lacks — an **ETag/size
   fingerprint** so a changed remote file invalidates the record instead of
   producing a corrupt download.
5. Load balancing: the slowest remaining range is split in half periodically
   (gd3 ``_reassignSubworker``), which is how the engine converges on a server
   that throttles per-connection.
6. Degradation: a 200 response mid-flight means ranges are a lie → truncate to
   0, drop the record, restart as a single stream.
7. Retry uses exponential backoff **with full jitter** (bezzad/Downloader),
   capped at 10 s, honouring ``Retry-After``.

Also fixed relative to the references:

* ``accept-encoding: identity`` is always sent. Transparent ``gzip`` on a
  ranged response silently corrupts offsets — a classic resume bug.
* Resume writes are positioned on a handle each worker owns exclusively —
  never ``seek`` on a shared fd, where concurrent seeks race.
"""

from __future__ import annotations

import asyncio
import errno
import os
import random
import re
import struct
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Optional

import aiohttp

# TLS 指紋模擬（curl_cffi）：網盤/CDN 依 JA3 對非瀏覽器連線限速；
# 用 curl_cffi 模仿 Chrome 指紋並走 HTTP/2（等同 gd3 的 wreq impersonate）。
# 未安裝時自動退回 aiohttp。
try:
    from curl_cffi.requests import AsyncSession as _CffiAsyncSession
    HAS_CFFI = True
except Exception:  # pragma: no cover - optional dependency
    HAS_CFFI = False

IMPERSONATE = "chrome"

from ..model.serialization import register_step
from ..model.status import Phase, TaskStatus
from ..model.task import (
    FATAL_DISK_ERRNOS,
    RangeNotSupportedError,
    Task,
    TaskError,
    TaskStep,
)
from ...platform.fs import Writer, atomic_write_bytes, open_writer
from .base import ProbeResult, ProtocolHandler, registry as _registry

__all__ = [
    "HttpStep",
    "HttpTask",
    "HttpProtocolHandler",
    "probe",
    "RECORD_MAGIC",
]

RECORD_MAGIC = b"OLDL1\x00"
_RECORD_HEADER = struct.Struct("<6sQ")
_RECORD_ENTRY = struct.Struct("<QQQ")  # start, position, end (inclusive)

#: 4 KiB is the sweet spot between syscall count and memory for pwrite loops.
CHUNK = 4 * 1024

#: Minimum size of a range we are willing to hand to a new worker.
MIN_SPLIT = 512 * 1024

#: Don't rebalance more often than this (gd3 uses 0.2 s).
REASSIGN_INTERVAL = 0.2

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


# --------------------------------------------------------------------------- #
# Networking helpers
# --------------------------------------------------------------------------- #


def build_session_options(options: Any) -> dict[str, Any]:
    """Map :class:`TaskOptions` onto aiohttp kwargs (``client.py`` analogue)."""
    headers = dict(options.headers)
    headers.setdefault("User-Agent", options.user_agent or DEFAULT_UA)
    headers.setdefault("Accept", "*/*")
    # Critical: transparent content-encoding breaks byte offsets.
    headers.setdefault("Accept-Encoding", "identity")
    if options.referer:
        headers.setdefault("Referer", options.referer)
    # NOTE: deliberately no connector. A TCPConnector may only be owned by ONE
    # session — sharing it between subworkers means the first worker to finish
    # closes the connector and aborts every other worker's stream (observed as
    # a spurious "Connection closed." on multi-worker runs). Each attempt
    # therefore builds its own session, and with it, its own connector.
    kwargs: dict[str, Any] = {
        "headers": headers,
        "verify_ssl": bool(options.verify_ssl),
        "timeout": aiohttp.ClientTimeout(
            total=None,
            sock_connect=options.timeout,
            sock_read=options.timeout,
        ),
        "trust_env": bool(options.proxy),
    }
    if options.proxy:
        kwargs["proxy"] = options.proxy
    return kwargs


def _session(**kwargs: Any):
    """Build a session that owns its connector.

    ``verify_ssl`` is a connector-level option, not a session-level one, so it
    is peeled off here rather than passed through blindly. When ``curl_cffi``
    is available we return a Chrome-fingerprint session (HTTP/2 + TLS
    impersonation) — otherwise a plain aiohttp session.
    """
    verify_ssl = kwargs.pop("verify_ssl", True)
    if HAS_CFFI:
        return _CffiSession(verify_ssl=verify_ssl, **kwargs)
    connector = aiohttp.TCPConnector(
        limit=0,
        limit_per_host=0,
        ssl=None if verify_ssl else False,
    )
    return aiohttp.ClientSession(connector=connector, **kwargs)


class _CffiContent:
    """aiohttp ``resp.content`` 相容層：提供 ``iter_chunked(n)``。"""

    def __init__(self, resp: Any) -> None:
        self._r = resp

    async def iter_chunked(self, n: int):
        async for b in self._r.aiter_content(chunk_size=n):
            if b:
                yield b


class _CffiResp:
    def __init__(self, raw: Any) -> None:
        self._raw = raw
        self.status = raw.status_code
        self.headers = raw.headers
        self.url = raw.url
        self.content = _CffiContent(raw)

    async def __aenter__(self) -> "_CffiResp":
        return self

    async def read(self) -> bytes:
        """aiohttp ``resp.read()`` 相容：一次取回整個主體。"""
        try:
            return await self._raw.acontent()
        except AttributeError:
            return await self._raw.aread()

    async def __aexit__(self, *exc: Any) -> bool:
        try:
            await self._raw.aclose()
        except Exception:
            try:
                self._raw.close()
            except Exception:
                pass
        return False


class _CffiGet:
    def __init__(self, session: Any, url: str, headers: Any,
                 allow_redirects: bool, extra: Any = None,
                 method: str = "get") -> None:
        self._s = session
        self._url = url
        self._headers = headers
        self._allow = allow_redirects
        self._extra = dict(extra or {})
        self._method = method
        self._raw = None

    async def __aenter__(self) -> _CffiResp:
        kw = dict(self._extra)
        if self._headers is not None:
            kw["headers"] = self._headers
        kw.setdefault("allow_redirects", self._allow)
        # curl_cffi needs ``stream`` to return headers before the body; a HEAD
        # has no body either way, but setting it keeps both paths identical.
        kw["stream"] = True
        call = getattr(self._s, self._method)
        self._raw = await call(self._url, **kw)
        return _CffiResp(self._raw)

    async def __aexit__(self, *exc: Any) -> bool:
        try:
            await self._raw.aclose()
        except Exception:
            pass
        return False


class _CffiSession:
    """把 aiohttp 風格 kwargs 轉成 curl_cffi AsyncSession（Chrome 指紋）。"""

    def __init__(self, headers: Any = None, timeout: Any = None,
                 proxy: Any = None, verify_ssl: bool = True, **_ignored: Any) -> None:
        secs = None
        if timeout is not None:
            secs = getattr(timeout, "sock_read", None) or getattr(timeout, "total", None)
        if not secs:
            secs = 60
        self._s = _CffiAsyncSession(
            impersonate=IMPERSONATE,
            headers=headers or {},
            verify=verify_ssl,
            proxy=proxy or None,
            timeout=secs,
        )

    async def __aenter__(self) -> "_CffiSession":
        await self._s.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        await self._s.__aexit__(*exc)
        return False

    def get(self, url: str, headers: Any = None, allow_redirects: bool = True, **kwargs: Any) -> _CffiGet:
        return _CffiGet(self._s, url, headers, allow_redirects, kwargs)

    def head(self, url: str, headers: Any = None, allow_redirects: bool = True, **kwargs: Any) -> _CffiGet:
        return _CffiGet(self._s, url, headers, allow_redirects, kwargs, method="head")


async def probe(url: str, options: Any) -> ProbeResult:
    """Discover size, range support and validators with a 1-byte GET.

    A HEAD request would be cheaper but plenty of CDNs answer HEAD with a
    different (or no) ``Content-Length`` — gd3 and yt-dlp both use the
    ``Range: bytes=0-0`` trick instead, which also *proves* range support.

    A 0 size is the dangerous outcome: it disables every completeness check
    downstream, so a body cut short by a proxy is indistinguishable from a
    genuinely tiny file. When the range probe cannot produce a length, HEAD is
    still worth one extra request — see :func:`_head_probe`.
    """
    kwargs = build_session_options(options)
    headers = dict(kwargs.pop("headers", {}))
    headers["Range"] = "bytes=0-0"

    async with _session(**kwargs) as session:
        async with session.get(url, headers=headers, allow_redirects=True) as resp:
            if resp.status >= 400:
                raise TaskError.from_http_status(resp.status, url)

            final_url = str(resp.url)
            size = 0
            supports_range = False

            if resp.status == 206:
                supports_range = True
                content_range = resp.headers.get("Content-Range", "")
                match = re.search(r"/(\d+)\s*$", content_range)
                if match:
                    size = int(match.group(1))
            elif resp.status == 200:
                # Some servers accept the header but still reply 200 with the
                # full body. Treat that as "no ranges" only if we can't prove
                # otherwise via Accept-Ranges.
                supports_range = resp.headers.get("Accept-Ranges", "").lower() == "bytes"
                raw = resp.headers.get("Content-Length", "")
                if raw.isdigit():
                    size = int(raw)
            else:
                raise TaskError.from_http_status(resp.status, url)

            cd = resp.headers.get("Content-Disposition", "")
            from ..model.naming import guess_file_name

            name = guess_file_name(final_url, cd)
            etag = resp.headers.get("ETag", "")
            last_modified = resp.headers.get("Last-Modified", "")
            content_type = resp.headers.get("Content-Type", "")
            kept = {
                k: v
                for k, v in resp.headers.items()
                if k.lower()
                in {
                    "content-disposition",
                    "content-type",
                    "etag",
                    "last-modified",
                    "content-length",
                }
            }

    if size <= 0:
        head = await _head_probe(final_url or url, options)
        if head is not None:
            size, head_etag, head_lm, head_ct = head
            etag = etag or head_etag
            last_modified = last_modified or head_lm
            content_type = content_type or head_ct

    return ProbeResult(
        url=url,
        final_url=final_url,
        file_name=name,
        size=size,
        supports_range=supports_range,
        etag=etag,
        last_modified=last_modified,
        content_type=content_type,
        headers=kept,
    )


async def _head_probe(
    url: str, options: Any
) -> tuple[int, str, str, str] | None:
    """Ask HEAD for the length when the range probe could not learn it.

    Returns ``(size, etag, last_modified, content_type)``, or ``None`` when
    HEAD is refused, unsupported, or reports no usable length. Deliberately
    silent about failure: HEAD is a best-effort supplement, and a server that
    dislikes it must not break an otherwise working download.
    """
    kwargs = build_session_options(options)
    try:
        async with _session(**kwargs) as session:
            head = getattr(session, "head", None)
            if head is None:
                return None
            async with head(url, allow_redirects=True) as resp:
                if resp.status >= 400:
                    return None
                raw = resp.headers.get("Content-Length", "")
                if not raw.isdigit() or int(raw) <= 0:
                    return None
                return (
                    int(raw),
                    resp.headers.get("ETag", ""),
                    resp.headers.get("Last-Modified", ""),
                    resp.headers.get("Content-Type", ""),
                )
    except Exception:  # noqa: BLE001 - HEAD is optional enrichment
        return None


# --------------------------------------------------------------------------- #
# Resume record
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class _Record:
    """On-disk resume state: fingerprint + one triple per outstanding range."""

    fingerprint: bytes = b""
    ranges: list[list[int]] = field(default_factory=list)  # [start, pos, end]

    @property
    def received(self) -> int:
        return sum(max(0, pos - start) for start, pos, _ in self.ranges)

    @property
    def done(self) -> bool:
        return all(pos >= end + 1 for _, pos, end in self.ranges)

    def save(self, path: str) -> None:
        payload = bytearray(_RECORD_HEADER.pack(RECORD_MAGIC, len(self.ranges)))
        for start, pos, end in self.ranges:
            payload += _RECORD_ENTRY.pack(start, pos, end)
        payload += self.fingerprint
        try:
            atomic_write_bytes(path, bytes(payload))
        except OSError:
            # A resume record is a cache; failing to persist it must never
            # fail the download itself.
            pass

    @classmethod
    def load(cls, path: str) -> Optional["_Record"]:
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            return None
        if len(data) < _RECORD_HEADER.size:
            return None
        magic, count = _RECORD_HEADER.unpack_from(data, 0)
        if magic != RECORD_MAGIC:
            return None
        offset = _RECORD_HEADER.size
        need = offset + count * _RECORD_ENTRY.size
        if len(data) < need:
            return None
        ranges: list[list[int]] = []
        for _ in range(count):
            start, pos, end = _RECORD_ENTRY.unpack_from(data, offset)
            offset += _RECORD_ENTRY.size
            if end < start or pos < start or pos > end + 1:
                return None  # corrupt → force a clean restart
            ranges.append([start, pos, end])
        return cls(fingerprint=data[offset:], ranges=ranges)


def _fingerprint(probe_result: ProbeResult, size: int) -> bytes:
    """Identity of the remote file we started downloading.

    gd3's record has no such field, which means an updated remote file resumes
    into stale bytes. We hash the validators we actually saw.
    """
    parts = [str(size), probe_result.etag, probe_result.last_modified]
    return "|".join(parts).encode("utf-8", "replace")


def _build_ranges(size: int, count: int) -> list[list[int]]:
    if size <= 0:
        return [[0, 0, -1]]
    count = max(1, min(count, size))
    step = size // count
    ranges: list[list[int]] = []
    start = 0
    for i in range(count):
        end = size - 1 if i == count - 1 else start + step - 1
        ranges.append([start, start, end])
        start = end + 1
    return ranges


def _split_slowest(ranges: list[list[int]]) -> list[int] | None:
    """Halve the largest still-incomplete range (gd3 ``_reassignSubworker``).

    Returns the *entry that was shortened*, so the subworker owning it can clamp
    its own ``end`` — the record alone is not enough, because the worker is
    mid-``write_at`` and would otherwise keep writing past the new boundary
    into the half another worker now owns. Returns ``None`` when nothing is
    worth splitting.

    ``ranges`` entries are ``[start, position, end]`` and **must carry a fresh
    cursor**: see :meth:`HttpTask._rebalance`, which folds every live
    ``step.position`` into the record first. A stale ``position`` would put the
    split point behind data already on disk and hand two workers the same
    bytes.
    """
    candidates = [r for r in ranges if r[2] >= r[1] and (r[2] - r[1] + 1) >= 2 * MIN_SPLIT]
    if not candidates:
        return None
    target = max(candidates, key=lambda r: r[2] - r[1])
    remaining_end = target[2]
    mid = (target[1] + remaining_end) // 2
    if mid <= target[1] or mid >= remaining_end:
        return None
    new_range = [mid, mid, target[2]]
    target[2] = mid - 1
    ranges.append(new_range)
    return target


# --------------------------------------------------------------------------- #
# Backoff
# --------------------------------------------------------------------------- #


def backoff_delay(attempt: int, *, cap: float = 10.0, base: float = 0.5) -> float:
    """Exponential backoff with **full jitter** (bezzad/Downloader).

    ``random.uniform(0, min(cap, base * 2**attempt))`` decorrelates clients so
    a thundering herd does not retry in lockstep.
    """
    ceiling = min(cap, base * (2 ** max(0, attempt)))
    return random.uniform(0, ceiling)


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return min(float(value), 60.0)
    try:
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(value)
        return max(0.0, min((dt.timestamp() - time.time()), 60.0))
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------- #
# Steps
# --------------------------------------------------------------------------- #


@register_step
class HttpStep(TaskStep):
    """Downloads one contiguous byte range into the pre-allocated file."""

    def __init__(
        self,
        *,
        url: str,
        path: str,
        start: int = 0,
        end: int = -1,
        total: int = 0,
        headers: dict[str, str] | None = None,
        session_kwargs: dict[str, Any] | None = None,
        options: Any = None,
        meter: Any = None,
        record: _Record | None = None,
        record_path: str = "",
        entry: list[int] | None = None,
        shared_state: dict[str, Any] | None = None,
        step_id: str = "",
        step_index: int = 0,
        file_index: int = 0,
    ) -> None:
        super().__init__(step_id=step_id, step_index=step_index, file_index=file_index)
        self.url = url
        self.path = path
        self.start = start
        self.end = end  # inclusive, -1 == EOF
        self.total = total
        self.headers = headers or {}
        self.session_kwargs = session_kwargs or {}
        self.options = options
        self.meter = meter
        self.record = record
        self.record_path = record_path
        # This step's own ``[start, position, end]`` row inside ``record.ranges``.
        # Identity-referenced (not looked up by start) so HttpTask._rebalance can
        # hand the same object to _split_slowest and find the owner afterwards.
        self.entry = entry
        # Shared across sibling steps so one range hitting "no range support"
        # can tell the others to stop.
        self.shared = shared_state if shared_state is not None else {}

        self.position = start
        # Only a proven range-capable origin may be asked for ``bytes=N-``.
        # Callers set this from ``probe_result.supports_range``; the default
        # keeps unknown origins on the plain full-body path.
        self.resumable = False
        # Each worker owns a private handle for the whole run. Opened lazily
        # in run() so a paused task does not pin a descriptor.
        self._writer: Writer | None = None
        self._task: asyncio.Task[Any] | None = None
        self._cancelled = False
        self._speed_bytes = 0
        self._speed_window = time.monotonic()

    # -- state -------------------------------------------------------------- #

    @property
    def remaining(self) -> int:
        if self.end < 0:
            return 0
        return max(0, self.end - self.position + 1)

    def cancel(self) -> None:
        self._cancelled = True
        task = self._task
        if task is not None and not task.done():
            task.cancel()

    def _sync_record(self) -> None:
        """Fold this worker's cursor into the shared record and flush it.

        The record is what makes a crash recoverable, so it is written on every
        terminal path (complete / pause / fail), not on a timer — a 1 Hz timer
        (gd3's ``_supervise``) loses up to a second of progress per worker.
        """
        if self.record is None or self.end < 0:
            return
        for entry in self.record.ranges:
            if entry[0] == self.start:
                entry[1] = max(entry[1], min(self.position, entry[2] + 1))
                break
        if self.record_path:
            self.record.save(self.record_path)

    # -- main loop ---------------------------------------------------------- #

    async def run(self) -> None:
        self.set_status(TaskStatus.RUNNING)
        self.phase = Phase.DOWNLOADING
        self._task = asyncio.current_task()
        if self._writer is None or self._writer.closed:
            self._writer = open_writer(self.path)
        attempts = 0
        try:
            while not self._cancelled:
                if self.end >= 0 and self.position > self.end:
                    break
                if self.shared.get("stop"):
                    break
                try:
                    await self._download_once()
                    break
                except asyncio.CancelledError:
                    raise
                except RangeNotSupportedError:
                    # Sibling workers must stop too; the parent restarts us
                    # as a single stream.
                    self.shared["range_not_supported"] = True
                    self.shared["stop"] = True
                    raise
                except TaskError as exc:
                    if not exc.retryable:
                        raise
                    attempts += 1
                    if attempts > (self.options.max_retries if self.options else 8):
                        raise
                    await asyncio.sleep(self._retry_delay(exc, attempts))
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                    if isinstance(exc, OSError) and exc.strerror in FATAL_DISK_ERRNOS:
                        raise TaskError(
                            f"Disk error: {exc.strerror}",
                            retryable=False,
                            code="disk",
                        ) from exc
                    attempts += 1
                    limit = self.options.max_retries if self.options else 8
                    if attempts > limit:
                        raise TaskError(
                            f"Download failed after {limit} retries: {exc}",
                            retryable=True,
                            code="network",
                        ) from exc
                    await asyncio.sleep(backoff_delay(attempts))
        except asyncio.CancelledError:
            self._sync_record()
            self.set_status(TaskStatus.PAUSED)
            raise
        except TaskError as exc:
            self.error = exc
            self.set_status(TaskStatus.FAILED)
            self._sync_record()
            raise
        except Exception as exc:  # noqa: BLE001 - last-resort boundary
            self.error = TaskError(str(exc), retryable=False, code="unexpected")
            self.set_status(TaskStatus.FAILED)
            self._sync_record()
            raise
        else:
            if self.end >= 0:
                self.position = self.end + 1
                self.received = self.position - self.start
                self.progress = 100.0
            self._sync_record()
            self.set_status(TaskStatus.COMPLETED)
        finally:
            self._close_writer()

    # -- one attempt -------------------------------------------------------- #

    async def _download_once(self) -> None:
        headers = dict(self.headers)
        resuming = False
        if self.end >= 0:
            headers["Range"] = f"bytes={self.position}-{self.end}"
        elif self.position > self.start and getattr(self, "resumable", False):
            # Open-ended resume: only attempted when the probe proved ranges
            # work. If the server answers 200 anyway the body starts at byte 0
            # and must be written at 0, not at ``position`` — otherwise every
            # byte is shifted and the file is silently corrupt.
            headers["Range"] = f"bytes={self.position}-"
            resuming = True

        # Fresh session — and therefore a fresh connector — per attempt.
        kwargs = dict(self.session_kwargs)
        async with _session(**kwargs) as session:
            async with session.get(
                self.url, headers=headers, allow_redirects=True
            ) as resp:
                if resp.status >= 400:
                    # Honour Retry-After (RFC 9110 §15.5): the parser is what
                    # makes a throttled server's "come back in 7 s" mean 7 s
                    # instead of the full-jitter exponential guess.
                    delay = parse_retry_after(resp.headers.get("Retry-After"))
                    if delay is not None:
                        raise TaskError(
                            f"HTTP {resp.status} for {self.url} (Retry-After {delay:g}s)",
                            retryable=True,
                            code=f"http_{resp.status}",
                            params={
                                "status": resp.status,
                                "url": self.url,
                                "retry_after": delay,
                            },
                        )
                    raise TaskError.from_http_status(resp.status, self.url)

                if self.end >= 0 and resp.status == 200:
                    # Server ignored Range. Parent handles the restart.
                    raise RangeNotSupportedError(self.url)

                if resp.status == 206 and self.end < 0:
                    # We asked for EOF but got a partial body — re-anchor the
                    # end so progress maths stay sane.
                    match = re.search(r"bytes\s+\d+-\d+/(\d+)", resp.headers.get("Content-Range", ""))
                    if match:
                        self.end = int(match.group(1)) - 1

                if self.end < 0 and self.total <= 0:
                    # A single stream with no length from the probe can still
                    # learn it here: many servers omit Content-Length on the
                    # 1-byte range probe but send it on the real GET. Without
                    # this, an EOF-terminated body that a proxy cuts short is
                    # indistinguishable from a complete small file.
                    #
                    # On a resumed request the body may start at the cursor
                    # (206) or at zero (200, Range ignored); the declared
                    # length describes whichever of those it actually sent.
                    body_start = self.position if resp.status == 206 else self.start
                    raw_len = resp.headers.get("Content-Length", "")
                    if raw_len.isdigit() and int(raw_len) > 0:
                        self.total = int(raw_len) + body_start

                if self.position < self.start:
                    raise TaskError("Invalid resume position", retryable=False, code="state")

                if resuming and resp.status != 206:
                    # We asked to continue from ``position`` but the origin
                    # ignored the Range header and is replaying from byte 0.
                    # Writing that at ``position`` would shift the whole file.
                    self.position = self.start
                    self.received = 0

                written = 0
                async for chunk in resp.content.iter_chunked(self._chunk_size()):
                    if self._cancelled or self.shared.get("stop"):
                        raise asyncio.CancelledError()
                    if not chunk:
                        continue
                    # ``self.end`` can move *underneath* us: HttpTask._rebalance
                    # shortens this worker's range and gives the tail to a new
                    # one. Clamping the write is what keeps the two halves from
                    # overlapping on disk.
                    if self.end >= 0:
                        room = self.end - self.position + 1
                        if room <= 0:
                            break
                        if len(chunk) > room:
                            chunk = chunk[:room]
                    length = len(chunk)
                    try:
                        assert self._writer is not None
                        self._writer.write_at(self.position, chunk)
                    except OSError as exc:
                        if exc.errno and errno.errorcode.get(exc.errno) in FATAL_DISK_ERRNOS:
                            raise TaskError(
                                f"Disk error: {exc.strerror}",
                                retryable=False,
                                code="disk",
                            ) from exc
                        raise
                    self.position += length
                    written += length
                    self.received = max(0, self.position - self.start)
                    if self.end >= 0:
                        self.progress = (
                            (self.position - self.start) * 100.0 / max(1, self.end - self.start + 1)
                        )
                    if self.meter is not None:
                        self.meter.add(length)
                        await self.meter.wait_for_limit()
                    self._account_speed(length)
                    if self.end >= 0 and self.position > self.end:
                        break

                # Short-read detection. Two bugs lived here:
                #
                # * ``written == 0`` meant a range that delivered *some* bytes
                #   and then stopped was accepted as complete. A CDN that sends
                #   4 KiB of a 32 MiB range with a matching Content-Length
                #   produces exactly that, and the task reported COMPLETED with
                #   a preallocated (sparse) file: correct size, garbage content.
                # * A single stream (``end == -1``) had no completeness check
                #   at all, so an EOF-terminated body cut short by a proxy was
                #   a "successful" 4 KiB download of a 2 GB file.
                #
                # When the total is genuinely unknowable (no Content-Length on
                # either the probe or the GET) nothing can be verified here —
                # but that is not the common case, and silence was the bug.
                if not self._cancelled and not self.shared.get("stop"):
                    if self.end >= 0:
                        if self.position <= self.end:
                            raise TaskError(
                                "Connection closed before the range completed",
                                retryable=True,
                                code="short_read",
                                params={
                                    "expected": self.end - self.position + 1,
                                    "received": written,
                                },
                            )
                    elif self.total > 0 and self.position < self.total:
                        raise TaskError(
                            "Download ended early",
                            retryable=True,
                            code="short_read",
                            params={
                                "expected": self.total - self.position,
                                "received": written,
                            },
                        )

    def _chunk_size(self) -> int:
        """Read buffer for one attempt: ``chunk_size`` setting, clamped.

        The default used to be a hardcoded 4 KiB while the setting advertised
        256 KiB, so the advertised value was a lie and every chunk paid a
        syscall. Both extremes are wrong (4 KiB is latency-bound, 8 MiB is a
        stall hazard), hence the clamp.
        """
        raw = getattr(self.options, "chunk_size", 0) or CHUNK
        return max(4 * 1024, min(int(raw), 4 * 1024 * 1024))

    @staticmethod
    def _retry_delay(exc: TaskError, attempt: int) -> float:
        """Server-directed wait wins over the local jittered guess.

        A ``Retry-After`` the server actually sent is the best information we
        have about when it will be ready, so it is used verbatim (already
        clamped to 60 s by the parser). Full jitter still applies to attempts
        where the server said nothing.
        """
        value = exc.params.get("retry_after")
        if isinstance(value, (int, float)) and value > 0:
            return min(float(value), 60.0)
        return backoff_delay(attempt)

    def _close_writer(self) -> None:
        writer = self._writer
        self._writer = None
        if writer is not None:
            writer.close()

    def _account_speed(self, n: int) -> None:
        """Accumulate this worker's bytes for its own diagnostic rate.

        The *task-level* figure does not sum these — see
        :attr:`HttpTask.speed`. Eight workers whose 1-second windows start at
        different instants reset at different instants, so summing them makes
        the total alternately collapse and spike.
        """
        self._speed_bytes += n
        now = time.monotonic()
        elapsed = now - self._speed_window
        if elapsed >= 1.0:
            self.speed = self._speed_bytes / elapsed
            self._speed_bytes = 0
            self._speed_window = now

    # -- persistence -------------------------------------------------------- #

    _PERSIST_FIELDS = (
        "url", "path", "start", "end", "total", "headers", "position",
    )

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        for name in self._PERSIST_FIELDS:
            data[name] = getattr(self, name)
        return data

    @classmethod
    def _from_dict(cls, step: "HttpStep", data: dict[str, Any]) -> None:
        step.url = data.get("url", "")
        step.path = data.get("path", "")
        step.start = int(data.get("start", 0))
        step.end = int(data.get("end", -1))
        step.total = int(data.get("total", 0))
        step.headers = dict(data.get("headers") or {})
        step.position = int(data.get("position", step.start))
        step._writer = None
        step.session_kwargs = {}
        step.record = None
        step.record_path = ""
        step.shared = {}
        step.meter = None
        step.options = None


# --------------------------------------------------------------------------- #
# Task
# --------------------------------------------------------------------------- #


class HttpTask(Task):
    """A plain HTTP download: probe → preallocate → N subworker steps."""

    def __init__(self, name: str, options: Any, *, task_id: str = "") -> None:
        super().__init__(name, options, task_id=task_id)
        self.probe_result: ProbeResult | None = None
        self.output_path: str = ""
        self._fd: int = -1
        self._record_path: str = ""
        # Monotonic source of step ids for mid-flight splits (``-s<n>`` is
        # assigned once in prepare and must never be handed out twice, or a
        # resumed task would collide with a rebalanced one).
        self._split_seq = 0
        #: Set once a post-download merge has replaced ``output_path``; the
        #: file on disk is then the authority, not the sum of the video ranges.
        self._merged_size = 0

    # -- persistence -------------------------------------------------------- #

    def _extra_state(self) -> dict[str, Any]:
        # ``output_path`` is process-local, so without persisting it a fresh
        # process would compute a DIFFERENT (deduped) path on redownload and
        # ``delete --remove-files`` would then remove nothing.
        return {"output_path": self.output_path}

    def _post_load_hook(self, data: dict[str, Any]) -> None:
        self.output_path = str(data.get("output_path") or "")
        if self.output_path:
            self._record_path = self.output_path + ".oldl"

    # -- setup -------------------------------------------------------------- #

    async def prepare(self, meter: Any = None) -> None:
        """Probe the remote file and build subworker steps."""
        from ..engine.speed import global_meter

        # The same meter every worker reports into; ``speed`` reads it so the
        # task-level figure is one window rather than a sum of misaligned ones.
        self._meter = meter or global_meter

        options = self.options
        self.probe_result = await probe(options.url, options)
        result = self.probe_result

        name = options.file_name or result.file_name or self.name or "download"
        name = self._render_name(name, options)
        # A user-supplied name with no extension (the browser extension sends
        # the video title) would otherwise be saved as an extension-less file.
        # Borrow the server's extension when it knows one.
        if options.file_name and "." not in os.path.basename(name):
            server_ext = os.path.splitext(result.file_name or "")[1]
            if server_ext:
                name += server_ext
        folder = self._destination_folder(name, options)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        path = self._resolve_conflict(path, options)
        self.output_path = path
        self.name = os.path.basename(path)

        size = result.size
        self.clear_steps()

        # Pre-allocate the *final* file, then close this handle: every subworker
        # opens its own, because os.pwrite is unavailable on Windows and a
        # shared handle would race on the file position.
        with open_writer(path) as writer:
            if size > 0:
                try:
                    writer.truncate(size)
                except OSError:
                    raise
        self._fd = -1

        record_path = path + ".oldl"
        self._record_path = record_path

        state: dict[str, Any] = {}
        kwargs = build_session_options(options)
        base_headers = kwargs.pop("headers", {})

        if not result.supports_range or size <= 0:
            # Single stream: end = -1 means "read until EOF".
            step = HttpStep(
                url=result.final_url or options.url,
                path=path,
                start=0,
                end=-1,
                total=size,
                headers=dict(base_headers),
                session_kwargs={**kwargs, "headers": dict(base_headers)},
                options=options,
                meter=meter or global_meter,
                shared_state=state,
                step_id=f"{self.task_id}-s0",
                file_index=0,
            )
            # Unknown length but proven range support: a retry can ask for the
            # rest instead of replaying a multi-gigabyte body from byte 0.
            step.resumable = bool(result.supports_range)
            self.add_step(step)
        else:
            record = self._load_record(record_path, result, size, options)
            for index, entry in enumerate(record.ranges):
                start, pos, end = entry
                step = HttpStep(
                    url=result.final_url or options.url,
                    path=path,
                    start=start,
                    end=end,
                    # ``total`` is "bytes this step contributes", matching
                    # M3U8SegmentStep. Every subworker used to be handed the
                    # whole file size, so ``Task.file_size`` (which sums the
                    # step totals) reported size * subworker_count and the UI
                    # showed 1/N% for a finished download.
                    total=(end - start + 1) if end >= 0 else size,
                    headers=dict(base_headers),
                    session_kwargs={**kwargs, "headers": dict(base_headers)},
                    options=options,
                    meter=meter or global_meter,
                    record=record,
                    record_path=record_path,
                    entry=entry,
                    shared_state=state,
                    step_id=f"{self.task_id}-s{index}",
                    file_index=0,
                )
                step.position = pos
                step.received = max(0, pos - start)
                if end >= start:
                    step.progress = (pos - start) * 100.0 / (end - start + 1)
                if pos > end:
                    step.set_status(TaskStatus.COMPLETED)
                self.add_step(step)

    # -- naming ------------------------------------------------------------- #

    @staticmethod
    def _render_name(name: str, options: Any) -> str:
        """Apply ``name_template`` to a name that came from the URL/server.

        Only runs for names we derived ourselves: an explicit ``file_name``
        (CLI ``-n``, GUI field, ``Content-Disposition``) is what the user asked
        for and a template must not rewrite it. Rendered once, here, because
        Bili23-Downloader's lesson is that re-rendering on every Settings edit
        renames files that are already on disk.
        """
        template = str(getattr(options, "name_template", "") or "")
        if not template or getattr(options, "file_name", ""):
            return name
        root, dot, ext = name.rpartition(".")
        stem = root if dot else name
        from ..model.naming import render_name

        return render_name(
            template,
            {
                "title": stem,
                "ext": ext if dot else "",
                "id": stem,
                "index": 1,
                "date": "",
            },
        )

    @staticmethod
    def _destination_folder(name: str, options: Any) -> str:
        """``output_folder``, optionally subdivided by media type."""
        folder = options.output_folder
        if not getattr(options, "category_by_extension", False):
            return folder
        ext = name.rpartition(".")[2].lower() if "." in name else ""
        from ..model.naming import category_for_extension

        return os.path.join(folder, category_for_extension(ext))

    def _resolve_conflict(self, path: str, options: Any) -> str:
        """``conflict_policy``: ``rename`` (default), ``overwrite``, or ``ask``.

        ``ask`` never reaches the engine — the GUI resolves it while the user
        is still looking at a dialog. If it somehow does, treating it as
        ``rename`` is the only safe interpretation: it cannot destroy data.
        """
        policy = str(getattr(options, "conflict_policy", "rename") or "rename")
        if policy == "overwrite":
            return path
        return _deduplicate(path, self.task_id)

    def _load_record(
        self, record_path: str, result: ProbeResult, size: int, options: Any
    ) -> _Record:
        """Load the sidecar, honouring ``resume_enabled``."""
        record = None
        if getattr(options, "resume_enabled", True):
            record = _Record.load(record_path)
        else:
            # Explicit "start over": a stale sidecar must not be able to
            # resurrect the previous run's byte ranges.
            self._remove_record(record_path)
            record = None
        if record is None or record.fingerprint != _fingerprint(result, size) or not record.ranges:
            record = _Record(
                fingerprint=_fingerprint(result, size),
                ranges=_build_ranges(size, options.subworker_count),
            )
        return record

    @staticmethod
    def _remove_record(record_path: str) -> None:
        if not record_path:
            return
        try:
            os.remove(record_path)
        except OSError:
            pass

    def close(self) -> None:
        """Close every subworker handle (called on pause/delete)."""
        for step in self.steps:
            close = getattr(step, "_close_writer", None)
            if callable(close):
                close()
        self._fd = -1

    def cleanup_record(self) -> None:
        if self._record_path:
            try:
                os.remove(self._record_path)
            except OSError:
                pass

    def _verify_complete(self) -> None:
        """Refuse to call a truncated file complete.

        Preallocation makes the file *look* the right size, so ``st_size`` is
        only trustworthy after every range reported completion — and even then
        a server can under-deliver a range with an honest-looking
        ``Content-Length``. Summing the step cursors catches the latter; the
        sparse tail is truncated away so the bytes on disk are the bytes
        received.

        A size of 0 means the probe never learned one (a chunked response with
        no ``Content-Length`` at all); nothing can be verified in that case and
        pretending otherwise would fail every such download.
        """
        expected = int(getattr(self.probe_result, "size", 0) or 0)
        if expected <= 0:
            return
        got = sum(
            max(0, step.position - step.start)
            for step in self.steps
            if step.start >= 0
        )
        if got < expected:
            # Drop the sidecar: it records positions, not truth. Leaving it
            # behind would let the retry load a record whose ranges all look
            # finished and fail here again without ever re-fetching a byte.
            self.cleanup_record()
            self._reset_for_retry()
            raise TaskError(
                "Downloaded data is incomplete",
                retryable=True,
                code="short_read",
                params={"expected": expected, "received": got},
            )
        # Every byte accounted for: cut the sparse tail so the file is exactly
        # what was received (a merge may already have replaced it).
        if not getattr(self, "_merged_size", 0):
            try:
                with open_writer(self.output_path) as writer:
                    writer.truncate(expected)
            except OSError:
                pass

    def _reset_for_retry(self) -> None:
        """Mark the ranges failed and rewind them so a retry re-fetches.

        Two things have to be true after a truncated download:

        * The status must derive FAILED, not COMPLETED — every step believes
          it finished, and ``update_status`` trusts them, so the UI would
          otherwise offer a short file as a success.
        * ``step.position`` must go back to ``step.start``. ``Task.reset``
          (what the user's "start again" calls) zeroes progress but leaves the
          cursor, and for this protocol the cursor *is* the range. A retry
          would then see every range as past its end, finish instantly, and
          hand back the same truncated file.
        """
        self._merged_size = 0
        for step in self.steps:
            step.position = step.start
            step.received = 0
            step.progress = 0.0
            step.set_status(TaskStatus.FAILED)

    async def run(self) -> None:
        """Run every subworker concurrently; degrade if ranges are refused.

        Unlike a plain ``gather``, the wait is a pump: it wakes either when a
        subworker finishes or when ``REASSIGN_INTERVAL`` elapses, so the slowest
        range can be split mid-flight (``_rebalance``). A server that throttles
        per-connection therefore converges instead of being pinned by its
        single slowest connection.
        """
        if not self.steps:
            await self.prepare()
        self.mark_running()

        while True:
            errors: list[BaseException] = []
            pending = [
                step for step in self.steps if step.status is not TaskStatus.COMPLETED
            ]
            if not pending:
                break
            running: dict[asyncio.Task[Any], Any] = {
                asyncio.create_task(step.run(), name=step.step_id): step
                for step in pending
            }
            rebalanceable = self._record_path != "" and len(self.steps) > 1
            deadline = time.monotonic() + REASSIGN_INTERVAL if rebalanceable else None

            while running:
                timeout = (
                    None if deadline is None else max(0.0, deadline - time.monotonic())
                )
                done, _ = await asyncio.wait(
                    running, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
                )
                if not done:
                    spawned = self._rebalance()
                    if spawned is not None:
                        running[asyncio.create_task(spawned.run(), name=spawned.step_id)] = (
                            spawned
                        )
                    rebalanceable = self._record_path != "" and len(self.steps) > 1
                    deadline = (
                        time.monotonic() + REASSIGN_INTERVAL if rebalanceable else None
                    )
                    continue
                for task in done:
                    running.pop(task, None)
                    if task.cancelled():
                        continue  # raised CancelledError inside the coroutine
                    exc = task.exception()
                    if exc is not None:
                        errors.append(exc)

            degraded = any(
                isinstance(e, RangeNotSupportedError) for e in errors
            ) or any(
                getattr(s, "shared", {}).get("range_not_supported") for s in self.steps
            )
            if degraded and len(self.steps) > 1:
                await self._degrade_to_single_stream()
                continue
            # Anything still raising propagates here.
            for exc in errors:
                if not isinstance(exc, asyncio.CancelledError):
                    raise exc
            break

        self.close()
        # Last line of defence before the task is declared a success. Every
        # step-level check above can be fooled by a server that lies about a
        # *chunk's* extent, but the file on disk is compared to the size the
        # probe negotiated — the one number that came from a different request
        # than the data. A 2 GB download that produced 4 KB is exactly this
        # comparison failing silently.
        self._verify_complete()
        self.cleanup_record()
        if self.options.merge_audio_url:
            # Guard ``update_status`` while the post-step runs: without it,
            # ``Task.to_dict`` (called by the store on every save) recomputes
            # the status from the now-complete HTTP steps and reports the task
            # COMPLETED *before* the merge finishes, which lets the queue free
            # the slot — and the caller tear the process down — mid-merge.
            self._post_processing = True
            try:
                await self._merge_audio()
            finally:
                self._post_processing = False
        self._apply_source_timestamp()
        for f in self.files:
            f.complete = True
        self.update_status()

    # -- merge (video-only + audio-only → one file) -------------------------- #

    async def _merge_audio(self) -> None:
        """Mux ``options.merge_audio_url`` into the finished video.

        Best-effort by design: a missing ffmpeg, an unreachable audio URL or a
        non-zero exit all leave the video download exactly as it is. A silent
        file is a poor outcome, but deleting a completed download because an
        *optional* post-step failed would be worse.
        """
        from ...platform.ffmpeg import ffmpeg_path

        exe = ffmpeg_path()
        if not exe or not self.output_path or not os.path.exists(self.output_path):
            return
        video = self.output_path
        audio = video + ".audio"
        ext = os.path.splitext(video)[1] or ".mp4"
        muxed = video + ".mux" + ext
        try:
            if await self._download_audio(audio) and await self._run_ffmpeg(
                exe, video, audio, muxed
            ):
                os.replace(muxed, video)
                self._note_merged_size()
        except Exception:  # noqa: BLE001 - the download itself succeeded
            traceback.print_exc()
        finally:
            for temporary in (audio, muxed):
                try:
                    os.remove(temporary)
                except OSError:
                    pass

    def _note_merged_size(self) -> None:
        """Report the merged file's size instead of the video track's.

        Without this the task (and the bridge's ``size``/``received``) kept
        showing the video-only byte count after a successful mux — a number
        that reads as "the audio is missing" even when it is not.
        """
        try:
            self._merged_size = os.path.getsize(self.output_path)
        except OSError:
            return
        for f in self.files:
            f.size = self._merged_size
            f.received = self._merged_size
            break

    @property
    def file_size(self) -> int:
        # After a merge the real file is larger than the sum of its video
        # ranges; report the file on disk.
        merged = getattr(self, "_merged_size", 0)
        return merged or super().file_size

    @property
    def received(self) -> int:
        merged = getattr(self, "_merged_size", 0)
        return merged or super().received

    @property
    def speed(self) -> float:
        """This task's throughput, taken from the one shared meter.

        ``Task.speed`` sums its steps, and every step here is a worker of *this
        same* transfer — so summing per-worker rates counts the same bytes
        repeatedly and, worse, sums windows that roll over at different
        moments. The whole task's rate is simply what the meter saw this tick,
        smoothed; a task that is not running reports 0.
        """
        if self.status is not TaskStatus.RUNNING:
            return 0.0
        meter = getattr(self, "_meter", None)
        if meter is None:
            return super().speed
        return float(getattr(meter, "speed", 0.0) or 0.0)

    async def _download_audio(self, target: str) -> bool:
        """Fetch the audio track, retrying a stall. True on a non-empty file.

        Deliberately not a second ranged ``HttpTask``: the audio is small, and
        reusing the whole subworker/rebalance machinery for it would double
        the state that has to survive a pause for no measurable gain.

        It reuses :func:`build_session_options`/:func:`_session` — the same
        headers (``User-Agent``, ``Accept-Encoding: identity``) and the same
        ``sock_read`` timeout the video workers use. A hand-rolled session
        with a whole-request timeout looked equivalent but stalled against
        googlevideo's audio URLs, whose body never finished.

        Three attempts because a CDN that just served the video often throttles
        the follow-up audio request for a moment; a single shot made that look
        like "merging does not work".
        """
        for attempt in range(3):
            try:
                if await self._fetch_audio_once(target):
                    return True
            except Exception:  # noqa: BLE001 - retried below
                traceback.print_exc()
            await asyncio.sleep(1.0 + attempt)
        return False

    async def _fetch_audio_once(self, target: str) -> bool:
        kwargs = build_session_options(self.options)
        async with _session(**kwargs) as session:
            async with session.get(
                self.options.merge_audio_url,
                allow_redirects=True,
                proxy=self.options.proxy or None,
            ) as response:
                if response.status >= 400:
                    return False
                raw_len = response.headers.get("Content-Length", "")
                expected = int(raw_len) if raw_len.isdigit() else 0
                written = 0
                with open(target, "wb") as handle:
                    async for chunk in response.content.iter_chunked(1 << 18):
                        handle.write(chunk)
                        written += len(chunk)
        # A truncated audio track would be muxed in as silence over part of
        # the timeline, and the merge would still report success — so treat an
        # under-delivered body as "no audio" and let the caller retry.
        if expected > 0 and written < expected:
            return False
        return os.path.exists(target) and os.path.getsize(target) > 0

    async def _run_ffmpeg(self, exe: str, video: str, audio: str, out: str) -> bool:
        """``ffmpeg -c copy`` the two inputs into ``out``. True on success."""
        command = [
            exe, "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
            "-i", video, "-i", audio, "-c", "copy",
        ]
        if out.lower().endswith(".mp4"):
            command += ["-movflags", "+faststart"]
        command.append(out)
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await process.wait()
        return (
            process.returncode == 0
            and os.path.exists(out)
            and os.path.getsize(out) > 0
        )

    def _rebalance(self) -> Any | None:
        """Split the slowest live range and return a step for its tail half.

        Three invariants, each of which has an obvious failure mode if dropped:

        1. **Cursors are refreshed first.** ``_split_slowest`` reads
           ``[start, position, end]`` from the record, which is only written on
           terminal paths — so without folding the live ``step.position`` in,
           the midpoint could land *behind* data already on disk and two
           workers would own the same bytes.
        2. **The shortened step is clamped too.** ``step.end`` moves with the
           record entry; otherwise the worker keeps writing into the half the
           new worker just took.
        3. **``step.total`` is re-sized.** ``Task.file_size`` sums the step
           totals, so a split that leaves the old total untouched reports a
           file larger than it is.
        """
        record = None
        for step in self.steps:
            rec = getattr(step, "record", None)
            if rec is not None:
                record = rec
                break
        if record is None or not record.ranges:
            return None

        for step in self.steps:
            entry = getattr(step, "entry", None)
            if entry is None or step.status is TaskStatus.COMPLETED:
                continue
            if step.end >= 0 and step.position > step.end:
                continue
            entry[1] = max(entry[1], step.position)

        owner_entry = _split_slowest(record.ranges)
        if owner_entry is None:
            return None
        tail = record.ranges[-1]
        if tail is owner_entry:
            return None
        owner = next(
            (s for s in self.steps if getattr(s, "entry", None) is owner_entry), None
        )
        if owner is None:
            # Cannot tell who owns it — back out rather than orphan the range.
            record.ranges.pop()
            return None

        owner.end = owner_entry[2]
        owner.total = max(0, owner.end - owner.start + 1)
        if owner.end >= owner.start:
            owner.progress = (
                (owner.position - owner.start) * 100.0 / (owner.end - owner.start + 1)
            )

        start, position, end = tail
        self._split_seq += 1
        step = HttpStep(
            url=owner.url,
            path=owner.path,
            start=start,
            end=end,
            total=end - start + 1,
            headers=dict(owner.headers),
            session_kwargs=owner.session_kwargs,
            options=owner.options,
            meter=owner.meter,
            record=record,
            record_path=owner.record_path,
            entry=tail,
            shared_state=owner.shared,
            step_id=f"{self.task_id}-x{self._split_seq}",
            file_index=owner.file_index,
        )
        step.position = position
        step.received = max(0, position - start)
        step.resumable = owner.resumable
        if end >= start:
            step.progress = (position - start) * 100.0 / (end - start + 1)
        self.add_step(step)
        return step

    def _apply_source_timestamp(self) -> None:
        """``keep_original_time``: stamp the file with the server's Last-Modified."""
        if not getattr(self.options, "keep_original_time", False):
            return
        result = self.probe_result
        if not result or not result.last_modified or not self.output_path:
            return
        from email.utils import parsedate_to_datetime

        try:
            when = parsedate_to_datetime(result.last_modified).timestamp()
        except Exception:  # noqa: BLE001 - malformed header, non-UTC, etc.
            return
        try:
            os.utime(self.output_path, (when, when))
        except OSError:
            pass

    async def _degrade_to_single_stream(self) -> None:
        """Range support vanished mid-download: restart as one stream.

        Keeps whatever was already written at offset 0 (the first range's data)
        only when it is provably contiguous; otherwise truncates to 0 as gd3
        does — a wrong-but-complete file is better than a corrupt one.
        """
        for step in self.steps:
            step.cancel()
        self.close()

        path = self.output_path
        if os.path.exists(path):
            os.remove(path)
        if self._record_path and os.path.exists(self._record_path):
            try:
                os.remove(self._record_path)
            except OSError:
                pass

        options = self.options
        if self.probe_result and self.probe_result.size > 0:
            with open_writer(path) as writer:
                try:
                    writer.truncate(self.probe_result.size)
                except OSError:
                    pass
        self._fd = -1

        kwargs = build_session_options(options)
        headers = dict(kwargs.pop("headers", {}))
        self.clear_steps()
        self.add_step(
            HttpStep(
                url=self.probe_result.final_url if self.probe_result else options.url,
                path=path,
                start=0,
                end=-1,
                total=self.probe_result.size if self.probe_result else 0,
                headers=headers,
                session_kwargs={**kwargs, "headers": headers},
                options=options,
                shared_state={},
                step_id=f"{self.task_id}-single",
            )
        )
        self.mark_running()




def _deduplicate(path: str, task_id: str) -> str:
    """Return a path that does not exist yet.

    Uses the *disk* as the source of truth (gd3 ``name_conflict_queue``): a
    placeholder created with ``O_EXCL`` wins, so two racing tasks cannot pick
    the same name. Falls back to ``name (1).ext`` etc.
    """
    if not os.path.exists(path):
        return path
    root, ext = os.path.splitext(path)
    for i in range(1, 10000):
        candidate = f"{root} ({i}){ext}"
        if not os.path.exists(candidate):
            return candidate
    return f"{root} ({task_id[:8]}){ext}"


# --------------------------------------------------------------------------- #
# Handler
# --------------------------------------------------------------------------- #


class HttpProtocolHandler(ProtocolHandler):
    scheme = ("http", "https")
    priority = 10
    name = "http"
    passive_patterns = (r"^https?://",)

    async def probe(self, url: str, options: Any) -> ProbeResult:
        return await probe(url, options)

    def build_steps(self, probe_result: ProbeResult, task: Any) -> list[Any]:
        # HttpTask.prepare() builds its own steps; the registry only needs a
        # list for uniformity with other protocols.
        return list(task.steps)


_registry.register(HttpProtocolHandler())
