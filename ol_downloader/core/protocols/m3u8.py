"""HLS (``.m3u8``) download — playlist resolution + concurrent segment fetch.

Design notes and *why* they differ from ``http.py``:

* **Routing.** ``priority = 50`` beats the HTTP handler's 10, so ``.m3u8``
  URLs land here even though both claim the ``http``/``https`` schemes (the
  registry sorts by priority and takes the first ``match()``). The sync
  matcher can only look at the URL (``…/playlist.m3u8`` / ``…m3u8?token=…``);
  the content-type half of the contract (``application/vnd.apple.mpegurl``)
  needs the network, so ``probe()`` enforces it on the fetched response —
  that is the only place where a response exists.
* **Variant choice.** A master playlist is resolved to *one* variant: highest
  ``BANDWIDTH``, overridable with ``?bandwidth=<n>`` or ``#<n>`` on the URL —
  a hand-edited address bar is the cheapest quality selector there is.
* **Write strategy.** ``http.py`` pre-allocates the final file and has each
  worker ``write_at`` an absolute offset — zero merge. HLS cannot do that in
  the common case: segment sizes are unknown until they are downloaded (no
  ``Content-Length`` guarantee) and AES-128 makes the *decrypted* size
  unknowable even when the ciphertext length is known (PKCS#7 padding). So
  this handler has two modes:

  1. ``preallocate`` — every segment carries a byte range and nothing is
     encrypted: total size is computable, so the HTTP zero-merge trick works
     verbatim (offsets accumulated in playlist order).
  2. ``buffer`` — the usual TS playlist: each segment is downloaded into its
     own file under ``<output>.hls/`` and the parts are concatenated **once**,
     in playlist order, after the last segment lands. One extra sequential
     pass is the price of unknown sizes; buffering on disk rather than in RAM
     keeps memory bounded for thousand-segment playlists.

  Buffers are renamed atomically (``.part`` → final) so a crash can never be
  mistaken for a finished segment. ``close()`` — which the service calls on
  *pause* and *delete* — drops the buffer directory: a paused HLS task
  re-fetches its (small, short-lived) segments rather than carrying files
  around that ``delete --remove-files`` would then orphan.
* **Encryption.** AES-128-CBC from ``#EXT-X-KEY`` with the IV from the tag or,
  when absent, the RFC 8216 default (big-endian media sequence number).
  Decryption uses the optional ``cryptography`` package; without it the task
  fails fast with ``TaskError(retryable=False, code="no_aes")`` instead of
  writing scrambled bytes. No pure-stdlib AES is shipped on purpose: a
  hand-rolled cipher in a downloader is a correctness liability, and the core
  may only depend on stdlib + aiohttp anyway.
"""

from __future__ import annotations

import asyncio
import errno
import os
import shutil
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import aiohttp

from ..model.naming import guess_file_name
from ..model.serialization import register_step
from ..model.status import Phase, TaskStatus
from ..model.task import FATAL_DISK_ERRNOS, Task, TaskError, TaskStep
from ...platform.fs import open_writer, unique_path
from .base import (
    Capabilities,
    ProbeResult,
    ProtocolHandler,
    Segment,
    registry as _registry,
)
from .hls_parser import Playlist, looks_like_playlist, parse, select_variant
from .http import _session, backoff_delay, build_session_options

__all__ = [
    "M3U8Step",
    "M3U8Task",
    "M3U8ProtocolHandler",
    "probe",
    "HLS_CONCURRENCY",
    "aes_available",
]

#: Bounded segment fan-out. Six is enough to keep a CDN pipe full without
#: turning a polite origin server into a stampede (yt-dlp defaults to 4–8).
HLS_CONCURRENCY = 6

#: Read size for segment bodies and the final concatenation pass.
CHUNK = 64 * 1024

#: Directory holding per-segment buffers (mode 2), named after the output.
BUFFER_DIR_SUFFIX = ".hls"

_AES_BACKEND: Any = None
_AES_PROBED = False


# --------------------------------------------------------------------------- #
# AES-128-CBC (optional dependency)
# --------------------------------------------------------------------------- #


def _aes_backend() -> Any:
    """Return ``cryptography``'s ``(Cipher, algorithms, modes)`` or ``None``.

    Imported lazily: the package is optional and most streams are clear-text,
    so requiring it at import time would tax every download for one stream's
    benefit.
    """
    global _AES_BACKEND, _AES_PROBED
    if not _AES_PROBED:
        _AES_PROBED = True
        try:
            from cryptography.hazmat.primitives.ciphers import (  # type: ignore[import-not-found]
                Cipher,
                algorithms,
                modes,
            )
        except Exception:  # noqa: BLE001 - ImportError or a broken install
            _AES_BACKEND = None
        else:
            _AES_BACKEND = (Cipher, algorithms, modes)
    return _AES_BACKEND


def aes_available() -> bool:
    return _aes_backend() is not None


def _no_aes_error(url: str) -> TaskError:
    return TaskError(
        "This stream uses AES-128 encryption; install the optional "
        f"'cryptography' package to download it (pip install cryptography): {url}",
        retryable=False,
        code="no_aes",
        params={"url": url},
    )


def _pkcs7_unpad(data: bytes) -> bytes:
    """Strip PKCS#7 padding leniently.

    RFC 8216 mandates it, but real encoders occasionally ship clear-text
    blocks; stripping only when the trailer is well-formed keeps those
    streams downloadable instead of truncating a valid final byte.
    """
    if not data:
        return data
    pad = data[-1]
    if 1 <= pad <= 16 and data.endswith(bytes([pad]) * pad):
        return data[:-pad]
    return data


def _decrypt_segment(data: bytes, key: bytes, iv: bytes, url: str) -> bytes:
    backend = _aes_backend()
    if backend is None:
        raise _no_aes_error(url)
    cipher, algorithms, modes = backend  # type: ignore[misc]
    try:
        decryptor = cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        plain = decryptor.update(data) + decryptor.finalize()
    except ValueError as exc:
        raise TaskError(
            f"Malformed AES-128 ciphertext for {url}: {exc}",
            retryable=True,
            code="bad_ciphertext",
            params={"url": url},
        ) from exc
    return _pkcs7_unpad(plain)


def _key_iv(tag_iv: str, sequence: int) -> bytes:
    """IV from ``#EXT-X-KEY IV=…`` or the RFC 8216 default (the sequence)."""
    text = (tag_iv or "").strip()
    if not text:
        return int(sequence).to_bytes(16, "big")
    if text.lower().startswith("0x"):
        text = text[2:]
    try:
        raw = bytes.fromhex(text)
    except ValueError as exc:
        raise TaskError(
            f"Invalid EXT-X-KEY IV: {tag_iv!r}", retryable=False, code="bad_iv"
        ) from exc
    if len(raw) > 16:
        raw = raw[-16:]
    return raw.rjust(16, b"\x00")


# --------------------------------------------------------------------------- #
# Playlist fetching
# --------------------------------------------------------------------------- #


async def _fetch_text(url: str, options: Any) -> tuple[str, str, str]:
    """GET a playlist → ``(text, final_url, content_type)``."""
    kwargs = build_session_options(options)
    async with _session(**kwargs) as session:
        async with session.get(url, allow_redirects=True) as resp:
            if resp.status >= 400:
                raise TaskError.from_http_status(resp.status, url)
            raw = await resp.read()
            return raw.decode("utf-8", "replace"), str(resp.url), resp.headers.get(
                "Content-Type", ""
            )


def _bandwidth_hint(url: str) -> int | None:
    """Quality pin from ``?bandwidth=`` or ``#<n>`` on the master URL."""
    parsed = urlparse(url)
    for key in ("bandwidth", "bw"):
        values = parse_qs(parsed.query).get(key)
        if values and values[0].isdigit():
            return int(values[0])
    fragment = (parsed.fragment or "").strip()
    if fragment.isdigit():
        return int(fragment)
    if fragment.lower().startswith("bandwidth="):
        tail = fragment.split("=", 1)[1].strip()
        if tail.isdigit():
            return int(tail)
    return None


def _derive_ts_name(url: str) -> str:
    """Playlist URL → ``<stem>.ts`` (the output of a TS concatenation)."""
    name = guess_file_name(url)
    root, ext = os.path.splitext(name)
    if ext.lower() in {".ts", ".m2ts", ".mts", ".mpeg", ".mpg", ".mp4", ".mov"}:
        return name
    return f"{root or name}.ts"


async def probe(url: str, options: Any) -> ProbeResult:
    """Fetch, validate and resolve a playlist to one variant's segment list.

    Raises ``TaskError(code="not_hls")`` when the URL does not speak HLS —
    that check combines the response ``Content-Type`` and the ``#EXTM3U``
    body prefix, because plenty of CDNs mislabel playlists as
    ``application/octet-stream`` while others serve ``.m3u8`` URLs that are
    really error pages.
    """
    text, final_url, content_type = await _fetch_text(url, options)
    if not looks_like_playlist(text, content_type):
        raise TaskError(
            f"URL did not return an HLS playlist (content-type {content_type!r}): {url}",
            retryable=False,
            code="not_hls",
            params={"url": url, "content_type": content_type},
        )

    playlist = parse(text, final_url)
    hint = _bandwidth_hint(url)
    bandwidth = 0
    if playlist.is_master:
        variant = select_variant(playlist, bandwidth=hint)
        if variant is None or not variant.uri:
            raise TaskError(
                "Master playlist contains no playable variants",
                retryable=False,
                code="no_variants",
                params={"url": url},
            )
        bandwidth = variant.bandwidth
        text, final_url, content_type = await _fetch_text(variant.uri, options)
        if not looks_like_playlist(text, content_type):
            raise TaskError(
                f"Variant playlist did not return HLS content ({content_type!r})",
                retryable=False,
                code="not_hls",
                params={"url": variant.uri, "content_type": content_type},
            )
        playlist = parse(text, final_url)
        if playlist.is_master:
            raise TaskError(
                "Nested master playlists are not supported",
                retryable=False,
                code="nested_master",
                params={"url": variant.uri},
            )

    if not playlist.segments:
        raise TaskError(
            "Media playlist contains no segments",
            retryable=False,
            code="no_segments",
            params={"url": final_url},
        )

    return _build_probe_result(url, final_url, content_type, playlist, bandwidth)


def _build_probe_result(
    url: str, final_url: str, content_type: str, playlist: Playlist, bandwidth: int
) -> ProbeResult:
    init = playlist.init
    segments: list[Segment] = []
    metas: list[dict[str, Any]] = []
    encrypted = False

    for index, seg in enumerate(playlist.segments):
        if seg.byte_range is not None:
            start = seg.byte_range.offset or 0
            end = start + seg.byte_range.length - 1
            headers = {"Range": f"bytes={start}-{end}"}
        else:
            start, end, headers = 0, -1, {}
        key_meta = None
        if seg.key is not None:
            encrypted = True
            key_meta = {"method": seg.key.method, "uri": seg.key.uri, "iv": seg.key.iv}
        segments.append(Segment(index=index, start=start, end=end, url=seg.uri, headers=headers))
        metas.append(
            {
                "index": index,
                "url": seg.uri,
                "start": start,
                "end": end,
                "duration": seg.duration,
                "sequence": seg.sequence,
                "key": key_meta,
            }
        )

    init_meta = None
    if init is not None:
        if init.byterange is not None:
            init_start = init.byterange.offset or 0
            init_end = init_start + init.byterange.length - 1
        else:
            init_start, init_end = 0, -1
        init_meta = {"url": init.uri, "start": init_start, "end": init_end}

    ranged = all(seg.byte_range is not None for seg in playlist.segments)
    init_ranged = init_meta is None or init_meta["end"] >= 0
    size = 0
    if ranged and init_ranged and not encrypted:
        size = sum(seg.byte_range.length for seg in playlist.segments if seg.byte_range)
        if init is not None and init.byterange is not None:
            size += init.byterange.length

    return ProbeResult(
        url=url,
        final_url=final_url,
        file_name=_derive_ts_name(final_url),
        size=size,
        supports_range=ranged,
        content_type=content_type,
        segments=segments,
        extra={
            "hls": {
                "playlist_url": final_url,
                "duration": playlist.total_duration,
                "bandwidth": bandwidth,
                "media_sequence": playlist.media_sequence,
                "encrypted": encrypted,
                "total_known": bool(size),
                "init": init_meta,
                "segments": metas,
            }
        },
    )


# --------------------------------------------------------------------------- #
# Step
# --------------------------------------------------------------------------- #


@register_step
class M3U8Step(TaskStep):
    """Downloads exactly one segment (or the init section) into its slot.

    Slot semantics: in ``buffer`` mode the step owns ``<output>.hls/<n>.buf``
    and writes it atomically; in ``preallocate`` mode ``out_offset`` points
    straight into the final file and no buffer is used.
    """

    def __init__(
        self,
        *,
        index: int,
        url: str,
        path: str,
        buffer_path: str = "",
        fetch_start: int = 0,
        fetch_end: int = -1,
        out_offset: int = -1,
        headers: dict[str, str] | None = None,
        session_kwargs: dict[str, Any] | None = None,
        key_method: str = "",
        key_uri: str = "",
        key_iv: str = "",
        sequence: int = 0,
        total: int = 0,
        options: Any = None,
        meter: Any = None,
        shared_state: dict[str, Any] | None = None,
        step_id: str = "",
        step_index: int = 0,
        file_index: int = 0,
    ) -> None:
        super().__init__(step_id=step_id, step_index=step_index, file_index=file_index)
        #: Concat order: ``-1`` is the init section, segments follow.
        self.index = index
        self.url = url
        self.path = path
        self.buffer_path = buffer_path
        self.fetch_start = fetch_start
        self.fetch_end = fetch_end
        self.out_offset = out_offset
        self.headers = headers or {}
        self.session_kwargs = session_kwargs or {}
        self.key_method = key_method
        self.key_uri = key_uri
        self.key_iv = key_iv
        self.sequence = sequence
        self.total = total
        self.options = options
        self.meter = meter
        self.shared = shared_state if shared_state is not None else {}

        self._written = 0
        self._writer: Any = None
        self._task: asyncio.Task[Any] | None = None
        self._cancelled = False
        self._speed_bytes = 0
        self._speed_window = time.monotonic()

    # -- lifecycle ---------------------------------------------------------- #

    def cancel(self) -> None:
        self._cancelled = True
        task = self._task
        if task is not None and not task.done():
            task.cancel()

    async def run(self) -> None:
        # An atomically renamed buffer *is* the completion marker, so a crash
        # between rename and persistence still resumes correctly.
        if self.buffer_path and os.path.exists(self.buffer_path):
            self._mark_completed(os.path.getsize(self.buffer_path))
            return

        self.set_status(TaskStatus.RUNNING)
        self.phase = Phase.DOWNLOADING
        self._task = asyncio.current_task()
        self._written = 0
        attempts = 0
        try:
            while True:
                try:
                    await self._download_once()
                    break
                except asyncio.CancelledError:
                    raise
                except TaskError as exc:
                    if not exc.retryable:
                        raise
                    attempts += 1
                    limit = self.options.max_retries if self.options else 8
                    if attempts > limit:
                        raise TaskError(
                            f"Segment failed after {limit} retries: {exc}",
                            retryable=True,
                            code="network",
                            params={"url": self.url},
                        ) from exc
                    await asyncio.sleep(backoff_delay(attempts))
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
                            f"Segment failed after {limit} retries: {exc}",
                            retryable=True,
                            code="network",
                            params={"url": self.url},
                        ) from exc
                    await asyncio.sleep(backoff_delay(attempts))
        except asyncio.CancelledError:
            self.set_status(TaskStatus.PAUSED)
            raise
        except TaskError as exc:
            self.error = exc
            self.set_status(TaskStatus.FAILED)
            raise
        except Exception as exc:  # noqa: BLE001 - last-resort boundary
            self.error = TaskError(str(exc), retryable=False, code="unexpected")
            self.set_status(TaskStatus.FAILED)
            raise
        else:
            self._mark_completed(self._written)
        finally:
            self._close_writer()

    def _mark_completed(self, written: int) -> None:
        self._written = written or self._written
        self.received = self.total if self.total else self._written
        self.progress = 100.0
        self.set_status(TaskStatus.COMPLETED)

    # -- one attempt -------------------------------------------------------- #

    async def _download_once(self) -> None:
        headers = dict(self.headers)
        ranged = self.fetch_end >= 0
        if ranged:
            headers["Range"] = f"bytes={self.fetch_start}-{self.fetch_end}"

        kwargs = dict(self.session_kwargs)
        async with _session(**kwargs) as session:
            key_bytes = await self._fetch_key(session) if self.key_uri else None
            async with session.get(
                self.url, headers=headers, allow_redirects=True
            ) as resp:
                if resp.status >= 400:
                    raise TaskError.from_http_status(resp.status, self.url)
                if ranged and resp.status != 206:
                    # A 200 here means the Range was ignored: the body would
                    # start at byte 0 and land at our offset — silent garbage.
                    raise TaskError(
                        f"Server ignored Range for {self.url}",
                        retryable=False,
                        code="no_range",
                        params={"url": self.url},
                    )

                if self.out_offset >= 0:
                    await self._stream_to_output(resp)
                elif key_bytes is None:
                    await self._stream_to_buffer(resp)
                else:
                    body = await resp.read()
                    plain = _decrypt_segment(
                        body, key_bytes, _key_iv(self.key_iv, self.sequence), self.url
                    )
                    self._write_buffer(plain)

    async def _fetch_key(self, session: aiohttp.ClientSession) -> bytes:
        """Fetch (and per-task cache) the 16-byte AES key."""
        cache: dict[str, bytes] = self.shared.setdefault("key_cache", {})
        cached = cache.get(self.key_uri)
        if cached is not None:
            return cached
        lock: asyncio.Lock = self.shared.setdefault("key_lock", asyncio.Lock())
        async with lock:
            cached = cache.get(self.key_uri)
            if cached is not None:
                return cached
            async with session.get(
                self.key_uri, headers=dict(self.headers), allow_redirects=True
            ) as resp:
                if resp.status >= 400:
                    raise TaskError.from_http_status(resp.status, self.key_uri)
                data = await resp.read()
            if len(data) != 16:
                raise TaskError(
                    f"AES-128 key must be exactly 16 bytes, got {len(data)}",
                    retryable=False,
                    code="bad_key",
                    params={"url": self.key_uri},
                )
            cache[self.key_uri] = data
            return data

    async def _stream_to_output(self, resp: aiohttp.ClientResponse) -> None:
        """Zero-merge path: positioned writes into the pre-allocated file."""
        if self._writer is None or self._writer.closed:
            self._writer = open_writer(self.path)
        offset = self.out_offset
        position = 0
        async for chunk in resp.content.iter_chunked(CHUNK):
            if self._cancelled:
                raise asyncio.CancelledError()
            if not chunk:
                continue
            self._writer.write_at(offset + position, chunk)
            position += len(chunk)
            self._written = position
            self.received = position
            if self.total:
                self.progress = min(99.9, position * 100.0 / self.total)
            await self._account(len(chunk))
        self._check_extent(position)

    async def _stream_to_buffer(self, resp: aiohttp.ClientResponse) -> None:
        """Clear-text segment → its own file, renamed atomically when whole."""
        directory = os.path.dirname(self.buffer_path) or "."
        os.makedirs(directory, exist_ok=True)
        temp_path = self.buffer_path + ".part"
        position = 0
        with open(temp_path, "wb") as fh:
            async for chunk in resp.content.iter_chunked(CHUNK):
                if self._cancelled:
                    raise asyncio.CancelledError()
                if not chunk:
                    continue
                try:
                    fh.write(chunk)
                except OSError as exc:
                    if exc.errno and errno.errorcode.get(exc.errno) in FATAL_DISK_ERRNOS:
                        raise TaskError(
                            f"Disk error: {exc.strerror}",
                            retryable=False,
                            code="disk",
                        ) from exc
                    raise
                position += len(chunk)
                self._written = position
                self.received = position
                if self.total:
                    self.progress = min(99.9, position * 100.0 / self.total)
                await self._account(len(chunk))
        self._check_extent(position)
        os.replace(temp_path, self.buffer_path)

    def _write_buffer(self, data: bytes) -> None:
        directory = os.path.dirname(self.buffer_path) or "."
        os.makedirs(directory, exist_ok=True)
        temp_path = self.buffer_path + ".part"
        with open(temp_path, "wb") as fh:
            fh.write(data)
        os.replace(temp_path, self.buffer_path)
        self._written = len(data)
        self.received = len(data) if not self.total else self.total

    async def _account(self, length: int) -> None:
        if self.meter is not None:
            self.meter.add(length)
            await self.meter.wait_for_limit()
        self._speed_bytes += length
        now = time.monotonic()
        elapsed = now - self._speed_window
        if elapsed >= 1.0:
            self.speed = self._speed_bytes / elapsed
            self._speed_bytes = 0
            self._speed_window = now

    def _check_extent(self, written: int) -> None:
        """Refuse a segment shorter than its playlist byte range.

        HLS byte ranges (``#EXT-X-BYTERANGE``) are an exact contract, and in
        preallocate mode the slot was pre-filled with zeros — so a body cut
        short by a proxy produces a *valid-looking* file with a hole in the
        audio instead of an error. Only checked when the range is known: an
        unbounded segment (``fetch_end < 0``) legitimately ends at EOF.
        """
        if self.fetch_end < self.fetch_start:
            return
        expected = self.fetch_end - self.fetch_start + 1
        if written >= expected:
            return
        raise TaskError(
            "Segment ended before its byte range completed",
            retryable=True,
            code="short_read",
            params={"expected": expected, "received": written, "url": self.url},
        )

    def _close_writer(self) -> None:
        writer = self._writer
        self._writer = None
        if writer is not None:
            writer.close()

    # -- persistence -------------------------------------------------------- #

    _PERSIST_FIELDS = (
        "index", "url", "path", "buffer_path", "fetch_start", "fetch_end",
        "out_offset", "headers", "key_method", "key_uri", "key_iv", "sequence",
        "total",
    )

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        for name in self._PERSIST_FIELDS:
            data[name] = getattr(self, name)
        return data

    @classmethod
    def _from_dict(cls, step: "M3U8Step", data: dict[str, Any]) -> None:
        # ``step`` comes from ``cls.__new__`` (no ``__init__`` ran), so every
        # field needs an explicit default — ``getattr`` would raise.
        step.index = int(data.get("index", -1))
        step.url = str(data.get("url", ""))
        step.path = str(data.get("path", ""))
        step.buffer_path = str(data.get("buffer_path", ""))
        step.fetch_start = int(data.get("fetch_start", 0))
        step.fetch_end = int(data.get("fetch_end", -1))
        step.out_offset = int(data.get("out_offset", -1))
        step.headers = dict(data.get("headers") or {})
        step.key_method = str(data.get("key_method", ""))
        step.key_uri = str(data.get("key_uri", ""))
        step.key_iv = str(data.get("key_iv", ""))
        step.sequence = int(data.get("sequence", 0))
        step.total = int(data.get("total", 0))
        step.session_kwargs = {}
        step.options = None
        step.meter = None
        step.shared = {}
        step._writer = None
        step._task = None
        step._cancelled = False
        step._written = 0
        step._speed_bytes = 0
        step._speed_window = time.monotonic()


# --------------------------------------------------------------------------- #
# Task
# --------------------------------------------------------------------------- #


class M3U8Task(Task):
    """Resolve a playlist, fan out segment steps, concatenate once."""

    #: Overridable per instance (tests lower it; operators may raise it).
    concurrency = HLS_CONCURRENCY

    def __init__(self, name: str, options: Any, *, task_id: str = "") -> None:
        super().__init__(name, options, task_id=task_id)
        self.probe_result: ProbeResult | None = None
        self.output_path: str = ""
        self.buffer_dir: str = ""
        self.mode: str = "buffer"
        self._shared: dict[str, Any] = {}

    # -- persistence -------------------------------------------------------- #

    def _extra_state(self) -> dict[str, Any]:
        return {"output_path": self.output_path, "buffer_dir": self.buffer_dir}

    def _post_load_hook(self, data: dict[str, Any]) -> None:
        self.output_path = str(data.get("output_path") or "")
        self.buffer_dir = str(data.get("buffer_dir") or "")

    # -- setup -------------------------------------------------------------- #

    async def prepare(self, meter: Any = None) -> None:
        from ..engine.speed import global_meter

        options = self.options
        result = await probe(options.url, options)
        self.probe_result = result
        hls = dict(result.extra.get("hls") or {})
        if hls.get("encrypted") and not aes_available():
            raise _no_aes_error(options.url)

        folder = options.output_folder
        os.makedirs(folder, exist_ok=True)
        name = options.file_name or result.file_name or self.name or "download"
        path = unique_path(os.path.join(folder, name))
        self.output_path = path
        self.name = os.path.basename(path)
        self.buffer_dir = path + BUFFER_DIR_SUFFIX
        self.mode = "preallocate" if hls.get("total_known") else "buffer"
        self._shared = {}

        if self.mode == "preallocate":
            with open_writer(path) as writer:
                writer.truncate(result.size)
        else:
            # A fresh prepare means "no steps survived": anything under the
            # buffer dir is stale (a crashed run of a task that no longer
            # exists) and must not be mistaken for this run's segments.
            shutil.rmtree(self.buffer_dir, ignore_errors=True)
            os.makedirs(self.buffer_dir, exist_ok=True)

        self.clear_steps()
        kwargs = build_session_options(options)
        base_headers = kwargs.pop("headers", {})
        session_kwargs = {**kwargs, "headers": dict(base_headers)}
        meter = meter or global_meter
        prealloc = self.mode == "preallocate"

        cursor = 0
        init = hls.get("init")
        if init:
            start = int(init.get("start", 0))
            end = int(init.get("end", -1))
            total = end - start + 1 if end >= 0 else 0
            step = M3U8Step(
                index=-1,
                url=str(init.get("url", "")),
                path=path,
                buffer_path=self._buffer_path(-1) if not prealloc else "",
                fetch_start=start,
                fetch_end=end,
                out_offset=cursor if prealloc else -1,
                headers=dict(base_headers),
                session_kwargs=session_kwargs,
                total=total,
                options=options,
                meter=meter,
                shared_state=self._shared,
                step_id=f"{self.task_id}-init",
                file_index=0,
            )
            self.add_step(step)
            if prealloc:
                cursor += total

        for meta in hls.get("segments") or []:
            start = int(meta.get("start", 0))
            end = int(meta.get("end", -1))
            total = end - start + 1 if end >= 0 else 0
            key = meta.get("key") or {}
            index = int(meta.get("index", 0))
            step = M3U8Step(
                index=index,
                url=str(meta.get("url", "")),
                path=path,
                buffer_path=self._buffer_path(index) if not prealloc else "",
                fetch_start=start,
                fetch_end=end,
                out_offset=cursor if prealloc else -1,
                headers=dict(base_headers),
                session_kwargs=session_kwargs,
                key_method=str(key.get("method") or ""),
                key_uri=str(key.get("uri") or ""),
                key_iv=str(key.get("iv") or ""),
                sequence=int(meta.get("sequence", 0)),
                total=total,
                options=options,
                meter=meter,
                shared_state=self._shared,
                step_id=f"{self.task_id}-s{index}",
                file_index=0,
            )
            self.add_step(step)
            if prealloc:
                cursor += total

    def _buffer_path(self, index: int) -> str:
        # index -1 (init) becomes slot 0; segments occupy 1..N.
        return os.path.join(self.buffer_dir, f"{index + 1:05d}.buf")

    def close(self) -> None:
        """Release handles and transient buffers (pause/delete both land here)."""
        for step in self.steps:
            closer = getattr(step, "_close_writer", None)
            if callable(closer):
                closer()
        self._remove_buffers()

    # -- run ---------------------------------------------------------------- #

    def _step_done(self, step: M3U8Step) -> bool:
        """Is this step's output still on disk?

        ``close()`` (pause/delete) drops the buffer directory, so a persisted
        ``COMPLETED`` status alone does not prove the bytes exist in buffer
        mode — the missing ones must be fetched again before concatenating.
        Pre-allocated output is never dropped by ``close()``, so status is
        authoritative there.
        """
        if step.status is not TaskStatus.COMPLETED:
            return False
        if self.mode == "buffer" and step.buffer_path:
            return os.path.exists(step.buffer_path)
        return True

    async def run(self) -> None:
        if not self.steps:
            await self.prepare()
        self.mark_running()

        semaphore = asyncio.Semaphore(max(1, int(self.concurrency)))

        async def _bounded(step: M3U8Step) -> None:
            async with semaphore:
                await step.run()

        pending = [s for s in self.steps if not self._step_done(s)]
        if pending:
            tasks = [
                asyncio.create_task(_bounded(step), name=step.step_id)
                for step in pending
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException) and not isinstance(
                    result, asyncio.CancelledError
                ):
                    raise result

        if self.mode == "buffer":
            await asyncio.to_thread(self._concat_blocking)
        self._remove_buffers()
        self._verify_extent()
        for f in self.files:
            f.complete = True
        self.update_status()

    def _verify_extent(self) -> None:
        """Compare the finished file against the size the playlist promised.

        Preallocation zero-fills the target, so a run that silently skipped a
        segment still yields a file of the *expected* length full of holes.
        Only the step cursors can tell them apart, and only when the playlist
        gave byte ranges for every segment (otherwise ``size`` is 0 and there
        is nothing to compare against).
        """
        expected = int(getattr(self.probe_result, "size", 0) or 0)
        if expected <= 0:
            return
        got = sum(max(0, step._written) for step in self.steps)
        if got < expected:
            for step in self.steps:
                if step.status is TaskStatus.COMPLETED:
                    step.set_status(TaskStatus.FAILED)
            raise TaskError(
                "HLS download is incomplete",
                retryable=True,
                code="short_read",
                params={"expected": expected, "received": got},
            )

    def _concat_blocking(self) -> None:
        """Single in-order pass: buffers → final output file.

        Runs on a worker thread (``asyncio.to_thread``) so a large playlist
        cannot stall the engine's event loop while other tasks make progress.
        Idempotent: it rewrites the output from scratch, so a crashed concat
        simply runs again on the next attempt — the buffers are only deleted
        after this returns successfully.
        """
        directory = os.path.dirname(self.output_path) or "."
        os.makedirs(directory, exist_ok=True)
        with open(self.output_path, "wb") as out:
            for step in sorted(self.steps, key=lambda s: s.index):
                if not step.buffer_path:
                    continue
                with open(step.buffer_path, "rb") as src:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
            out.flush()
            os.fsync(out.fileno())

    def _remove_buffers(self) -> None:
        if self.buffer_dir:
            shutil.rmtree(self.buffer_dir, ignore_errors=True)


# --------------------------------------------------------------------------- #
# Handler
# --------------------------------------------------------------------------- #


class M3U8ProtocolHandler(ProtocolHandler):
    """HLS handler — wins over ``http`` for ``.m3u8`` URLs (priority 50 > 10).

    ``match()`` implements the *cheap* half of the spec ("URLs ending in
    ``.m3u8`` / ``.m3u8?…``"). The other half — a response whose
    ``Content-Type`` is ``application/vnd.apple.mpegurl`` /
    ``application/x-mpegURL`` — cannot be evaluated without I/O, so it is
    enforced by :func:`probe`, which rejects anything that is not a playlist
    with ``TaskError(code="not_hls")``.
    """

    scheme = ("http", "https")
    priority = 50
    name = "m3u8"
    #: One output file assembled from segments: ranges are meaningless at the
    #: task level (each segment may have its own), pausing is cheap, and no
    #: runtime (FFmpeg) is needed because a TS concatenation is byte-legal.
    capabilities = Capabilities(
        supports_range=False, supports_pause=True, supports_seed=False, multi_file=False
    )
    passive_patterns = (r"\.m3u8([?#]|$)",)

    def match(self, url: str) -> bool:
        path = urlparse(url).path.lower()
        return path.endswith(".m3u8")

    async def probe(self, url: str, options: Any) -> ProbeResult:
        return await probe(url, options)

    def build_steps(self, probe_result: ProbeResult, task: Any) -> list[Any]:
        # M3U8Task.prepare() builds its own steps (mirrors HttpTask).
        return list(task.steps)


_registry.register(M3U8ProtocolHandler())
