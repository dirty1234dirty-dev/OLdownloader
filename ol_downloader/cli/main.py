"""``oldl`` — the headless command-line front-end.

Contract:

* ``main(argv) -> int`` is callable **in-process** (tests, embedding), which is
  why every command returns an exit code instead of calling ``sys.exit`` and
  why argparse's ``SystemExit`` is translated here: 0 = success, 1 = error,
  2 = usage.
* Only ``add``/``start``/``resume`` boot the engine (``TaskService``); read-only
  commands touch the store directly, so ``oldl list`` starts no threads and
  no sockets. ``oldl serve`` is the one exception: it boots the engine *and*
  binds a loopback socket, then blocks until interrupted.
* Everything respects ``--data-dir`` before reading any state — the flag is
  applied first, in one place, because ``platform.paths`` computes the task
  and config file locations at import time.

No Qt, no UI imports: this module must run on a bare Python 3.14 install.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from typing import Any, Callable

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2

#: Seconds without any status/byte change before the watcher gives up. Long
#: enough for a probe on a slow CDN, short enough that a dead loop never looks
#: like a hung download.
STALL_TIMEOUT = 120.0

_BAR_WIDTH = 24


# --------------------------------------------------------------------------- #
# Setup helpers
# --------------------------------------------------------------------------- #


def _apply_paths(args: argparse.Namespace) -> Any:
    """Honour ``--data-dir`` first, then load config; return ``paths``."""
    from ..platform import paths

    data_dir = getattr(args, "data_dir", None)
    if data_dir:
        paths.set_data_dir(data_dir)
    from ..core.config.cfg import config

    config.path = str(paths.CONFIG_FILE)
    config.load()
    return paths


def _parse_headers(values: list[str] | None) -> dict[str, str]:
    """``--header K:V`` entries → dict. Malformed input is a usage error."""
    out: dict[str, str] = {}
    for raw in values or []:
        key, sep, value = raw.partition(":")
        if not sep or not key.strip():
            raise _UsageError(f"--header expects 'Key:Value', got {raw!r}")
        out[key.strip()] = value.strip()
    return out


class _UsageError(Exception):
    """Raised for caller mistakes that argparse cannot express."""


def _load_tasks(store: Any) -> list[Any]:
    """Read ``tasks.jsonl``.

    Delegates to :meth:`TaskStore.load`, which rebuilds each record as its
    *concrete* class via ``Task.from_dict``'s type dispatch. That dispatch used
    to live here; keeping it in the core means the UI, the CLI and any future
    host all load the same records the same way.
    """
    return store.load()


def _boot_service(store: Any, *, keep_running: str | None = None) -> Any:
    """Bring a ``TaskService`` online without waking the rest of the queue.

    ``TaskService.startup()`` loads *and pumps* — every persisted WAITING task
    would start downloading, which is wrong for ``oldl start <id>`` (a
    one-shot CLI must run the task you asked for, not the backlog). So we run
    the lifecycle pieces in this order instead:

    1. start the loop thread and speed meter;
    2. load the store into the queue (mirroring ``load()``'s RUNNING→WAITING
       repair) **without** calling ``_pump``;
    3. dequeue every task except ``keep_running``, so a later ``_pump`` can
       only ever dispatch the one task this invocation is about.

    ``service.close()`` then persists *all* queued tasks — nothing is lost.
    """
    from ..core.engine.service import TaskService
    from ..core.model.status import TaskStatus

    from ..core.config.cfg import config as _config
    from ..platform.license import LicenseGate

    # Same gate the GUI uses; the CLI is a first-class consumer of the card key
    # too, so `oldl add` is refused once a build ships with licensing on.
    gate = LicenseGate(_config)
    service = TaskService(store, max_task_num=int(_config.max_task_num.value),
                          guard=gate.admit)
    service.runner.start()
    service.meter.set_limit(float(_config.speed_limit.value or 0.0))
    service.meter.start()
    for task in _load_tasks(store):
        if task.status is TaskStatus.RUNNING:
            for step in task.steps:
                if step.status is TaskStatus.RUNNING:
                    step.set_status(TaskStatus.WAITING)
            task.update_status()
        service.queue.add(task)
        if keep_running is not None and task.task_id != keep_running:
            service.queue.pause(task.task_id)
    return service


def _find_task(service: Any, token: str) -> tuple[Any | None, str]:
    """Resolve an exact id, then a unique id prefix (CLI ergonomics)."""
    task = service.get(token)
    if task is not None:
        return task, ""
    matches = [t for t in service.tasks() if t.task_id.startswith(token)]
    if len(matches) == 1:
        return matches[0], ""
    if not matches:
        return None, f"no task matching {token!r}"
    return None, f"task id {token!r} is ambiguous ({len(matches)} matches)"


# --------------------------------------------------------------------------- #
# Progress rendering
# --------------------------------------------------------------------------- #


def _human_bytes(count: float) -> str:
    value = float(count)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"  # pragma: no cover - unreachable


def _human_eta(seconds: float) -> str:
    seconds = int(max(0, seconds))
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _render_bar(task: Any, elapsed: float) -> str:
    """One line: ``name [####----] 55.3% 12.1 MB/22.0 MB 2.0 MB/s ETA 00:05``."""
    progress = float(task.progress)
    filled = int(_BAR_WIDTH * progress / 100.0)
    bar = "#" * filled + "-" * (_BAR_WIDTH - filled)
    parts = [task.name[:40], f"[{bar}]", f"{progress:5.1f}%", _human_bytes(task.received)]
    total = task.file_size
    if total:
        parts.append("/ " + _human_bytes(total))
    speed = float(task.speed)
    parts.append(_human_bytes(speed) + "/s")
    if speed > 0 and total > task.received:
        parts.append("ETA " + _human_eta((total - task.received) / speed))
    elif elapsed > 0 and speed <= 0 and progress < 100:
        parts.append("ETA --:--")
    return "  ".join(parts)


def _final_line(task: Any, elapsed: float) -> str:
    """Non-TTY output: exactly one line, printed once the task is terminal."""
    status = task.status
    size = task.file_size or task.received
    return (
        f"{status.name.lower():9s} {task.name}  "
        f"{task.progress:5.1f}%  {_human_bytes(task.received)}"
        + (f"/{_human_bytes(size)}" if size else "")
        + f"  {_human_bytes(task.speed)}/s  {elapsed:.1f}s"
    )


def _outcome(task: Any) -> str:
    """``""`` while the task is live, else ``"completed"`` / ``"failed"``.

    ``Task.status`` is *derived from the steps*, so a task that dies before it
    owns a single step — ``prepare()`` failing on a 404 or an unreachable host
    — never reaches ``FAILED``: with zero steps the derivation yields
    ``WAITING``. The recorded error is the only signal left, which is exactly
    why the engine emits ``taskFailed`` for the same case.
    """
    from ..core.model.status import TaskStatus

    status = task.status
    if status is TaskStatus.COMPLETED:
        return "completed"
    if status is TaskStatus.FAILED:
        return "failed"
    if task.error is not None and status is not TaskStatus.RUNNING:
        return "failed"
    return ""


def _watch(service: Any, task: Any, *, tty: bool | None = None) -> int:
    """Poll ``task`` until it is terminal, drawing a progress bar on a TTY."""
    if tty is None:
        tty = bool(sys.stdout.isatty())
    started = time.monotonic()
    stall_since = started
    snapshot = _snapshot(task)
    outcome = _outcome(task)
    try:
        while not outcome:
            now = time.monotonic()
            current = _snapshot(task)
            if current != snapshot:
                snapshot, stall_since = current, now
            elif now - stall_since > STALL_TIMEOUT:
                service.pause(task.task_id)
                print("error: task stalled", file=sys.stderr)
                return EXIT_ERROR
            if tty:
                sys.stdout.write("\r" + _render_bar(task, now - started))
                sys.stdout.flush()
            time.sleep(0.1)
            outcome = _outcome(task)
    except KeyboardInterrupt:
        service.pause(task.task_id)
        if tty:
            sys.stdout.write("\n")
            sys.stdout.flush()
        print("error: interrupted", file=sys.stderr)
        return EXIT_ERROR

    if tty:
        sys.stdout.write("\r" + _render_bar(task, time.monotonic() - started) + "\n")
        sys.stdout.flush()
    if outcome == "failed":
        error = task.error
        message = error.message if error is not None else "download failed"
        print(f"error: {message}", file=sys.stderr)
        return EXIT_ERROR
    if not tty:
        print(_final_line(task, time.monotonic() - started))
    return EXIT_OK


def _snapshot(task: Any) -> tuple[Any, ...]:
    return (task.status, task.received, round(float(task.progress), 1))


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #


def cmd_add(args: argparse.Namespace) -> int:
    paths = _apply_paths(args)
    from ..core.config.cfg import config
    from ..core.protocols import create_task
    from ..core.engine.store import TaskStore

    user_headers = _parse_headers(getattr(args, "header", None))
    headers = dict(config.headers())
    headers.update(user_headers)
    # A watch page has to become a media URL here too, or `oldl add <bilibili>`
    # would save the HTML. Direct media links skip the round trip entirely.
    from ..core.extract import resolve_plan

    plan = asyncio.run(resolve_plan(args.url))
    headers.update(plan.headers)
    name = args.name or plan.filename or ""
    options = config.task_options(
        url=plan.url,
        output_folder=args.output or config.resolved_folder(),
        file_name=name,
        headers=tuple(headers.items()),
        subworker_count=int(args.concurrent or config.subworker_count.value),
        # The CLI used to hard-code TaskService()'s default and never touch
        # the meter, so ``oldl config set max_task_num=8`` and
        # ``oldl config set speed_limit=1048576`` both did nothing on the CLI.
        start_immediately=True,
        merge_audio_url=plan.audio_url,
    )
    task = create_task(plan.url, options, name=name)

    store = TaskStore(str(paths.TASKS_FILE), debounce=0)
    service = _boot_service(store, keep_running=task.task_id)
    try:
        service.add(task)
        return _watch(service, task)
    finally:
        service.close()


def _cmd_run_existing(args: argparse.Namespace, *, verb: str) -> int:
    """``start`` / ``resume`` — re-run a persisted task in this process."""
    paths = _apply_paths(args)
    from ..core.engine.store import TaskStore

    store = TaskStore(str(paths.TASKS_FILE), debounce=0)
    service = _boot_service(store, keep_running=args.id)
    try:
        task, problem = _find_task(service, args.id)
        if task is None:
            print(f"error: {problem}", file=sys.stderr)
            return EXIT_ERROR
        # ``TaskService.start`` only revives FAILED/WAITING steps; a PAUSED
        # task would stay PAUSED and the queue would refuse to dispatch it.
        from ..core.model.status import TaskStatus

        for step in task.steps:
            if step.status is TaskStatus.PAUSED:
                step.set_status(TaskStatus.WAITING)
        task.update_status()
        service.start(task.task_id)
        return _watch(service, task)
    finally:
        service.close()


def cmd_start(args: argparse.Namespace) -> int:
    return _cmd_run_existing(args, verb="start")


def cmd_resume(args: argparse.Namespace) -> int:
    return _cmd_run_existing(args, verb="resume")


def cmd_pause(args: argparse.Namespace) -> int:
    paths = _apply_paths(args)
    from ..core.engine.store import TaskStore

    store = TaskStore(str(paths.TASKS_FILE), debounce=0)
    service = _boot_service(store)
    try:
        task, problem = _find_task(service, args.id)
        if task is None:
            print(f"error: {problem}", file=sys.stderr)
            return EXIT_ERROR
        # Nothing is running in this process, so the verb only has to record
        # the state and run the task's ``close()`` (releases HLS buffers).
        from ..core.model.status import TaskStatus

        for step in task.steps:
            if step.status in (TaskStatus.RUNNING, TaskStatus.WAITING):
                step.set_status(TaskStatus.PAUSED)
        task.update_status()
        closer = getattr(task, "close", None)
        if callable(closer):
            closer()
        service.store.save(service.queue.all(), immediate=True)
        print(f"paused {task.task_id}  {task.name}")
        return EXIT_OK
    finally:
        service.close()


def _restore_output_path(task: Any) -> None:
    """Best-effort recovery of ``task.output_path`` for legacy records.

    Current records persist ``output_path`` in ``_extra_state``. Older ones
    (written before that hook existed) carry only ``name`` and
    ``options.output_folder``, so reconstruct the path from those — ``name`` is
    assigned from the *final* path in ``prepare()``, which keeps the
    reconstruction correct even after filename deduplication.
    """
    if getattr(task, "output_path", ""):
        return
    name = task.name
    if not name:
        return
    candidate = os.path.join(task.options.output_folder, name)
    if os.path.exists(candidate):
        task.output_path = candidate


def cmd_delete(args: argparse.Namespace) -> int:
    paths = _apply_paths(args)
    from ..core.engine.store import TaskStore

    store = TaskStore(str(paths.TASKS_FILE), debounce=0)
    service = _boot_service(store)
    try:
        task, problem = _find_task(service, args.id)
        if task is None:
            print(f"error: {problem}", file=sys.stderr)
            return EXIT_ERROR
        if args.remove_files:
            _restore_output_path(task)
        service.delete(task.task_id, remove_files=bool(args.remove_files))
        service.store.save(service.queue.all(), immediate=True)
        print(f"deleted {task.task_id}  {task.name}")
        return EXIT_OK
    finally:
        service.close()


def cmd_clear_completed(args: argparse.Namespace) -> int:
    paths = _apply_paths(args)
    from ..core.engine.store import TaskStore

    store = TaskStore(str(paths.TASKS_FILE), debounce=0)
    service = _boot_service(store)
    try:
        removed = service.clear_completed()
        service.store.save(service.queue.all(), immediate=True)
        print(f"removed {removed} completed task(s)")
        return EXIT_OK
    finally:
        service.close()


def cmd_list(args: argparse.Namespace) -> int:
    paths = _apply_paths(args)
    from ..core.engine.store import TaskStore

    tasks = _load_tasks(TaskStore(str(paths.TASKS_FILE)))
    if getattr(args, "json", False):
        print(json.dumps([t.to_dict() for t in tasks], ensure_ascii=False, indent=2))
        return EXIT_OK
    if not tasks:
        print("No tasks.")
        return EXIT_OK
    print(f"{'ID':8s}  {'STATUS':9s}  {'PROGRESS':>8s}  {'RECEIVED':>10s}  {'SPEED':>10s}  NAME")
    for task in tasks:
        print(
            f"{task.task_id[:8]:8s}  {task.status.name:9s}  {task.progress:7.1f}%  "
            f"{_human_bytes(task.received):>10s}  {_human_bytes(task.speed):>10s}  {task.name}"
        )
    return EXIT_OK


def cmd_config(args: argparse.Namespace) -> int:
    _apply_paths(args)
    from ..core.config.cfg import config

    if getattr(args, "set", None):
        return _config_set(args.set)
    if getattr(args, "get", None):
        sentinel = object()
        value = config.get(args.get, sentinel)
        if value is sentinel:
            print(f"error: unknown config key {args.get!r}", file=sys.stderr)
            return EXIT_ERROR
        print(_format_config_value(value))
        return EXIT_OK
    for key in config.keys():
        print(f"{key} = {_format_config_value(config.get(key))}")
    return EXIT_OK


def _format_config_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _config_set(assignment: str) -> int:
    from ..core.config.cfg import config

    key, sep, raw = assignment.partition("=")
    key = key.strip()
    if not sep or not key:
        print(f"error: --set expects 'key=value', got {assignment!r}", file=sys.stderr)
        return EXIT_USAGE
    sentinel = object()
    current = config.get(key, sentinel)
    if current is sentinel:
        print(f"error: unknown config key {key!r}", file=sys.stderr)
        return EXIT_ERROR
    try:
        value = _coerce_value(current, raw)
        config.set(key, value)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    print(f"{key} = {_format_config_value(config.get(key))}")
    return EXIT_OK


def _coerce_value(current: Any, raw: str) -> Any:
    """Type the string the way the *current* value says it should be typed."""
    text = raw.strip()
    if isinstance(current, bool):
        lowered = text.lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
        raise ValueError(f"expected a boolean, got {raw!r}")
    if isinstance(current, int):
        try:
            return int(text, 10)
        except ValueError as exc:
            raise ValueError(f"expected an integer, got {raw!r}") from exc
    if isinstance(current, float):
        try:
            return float(text)
        except ValueError as exc:
            raise ValueError(f"expected a number, got {raw!r}") from exc
    if isinstance(current, dict):
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError(f"expected a JSON object, got {raw!r}")
        return parsed
    if isinstance(current, list):
        parsed = json.loads(text)
        if not isinstance(parsed, list):
            raise ValueError(f"expected a JSON array, got {raw!r}")
        return parsed
    return raw


def cmd_parse(args: argparse.Namespace) -> int:
    _apply_paths(args)
    from ..core.extract import registry as extractors

    info = asyncio.run(extractors.extract(args.url))
    print(json.dumps(info.to_dict(), ensure_ascii=False, indent=2))
    if not info.formats and not info.entries:
        print("error: no media found", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK


def cmd_license(args: argparse.Namespace) -> int:
    """``oldl license`` — show card-key status, or ``--key`` to activate."""
    _apply_paths(args)
    from ..core.config.cfg import config as _config
    from ..platform.license import LicenseError, LicenseGate

    gate = LicenseGate(_config)
    if getattr(args, "key", None):
        try:
            status = gate.activate(args.key)
        except LicenseError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_ERROR
    else:
        status = gate.refresh()
    limit = status.max_devices or "∞"
    print(f"server   {gate.server or '(unset)'}")
    print(f"key      {gate.token or '(none)'}")
    print(f"product  {status.product or '-'}")
    print(f"valid    {status.valid}")
    print(f"device   {status.device_ok}  ({status.bound_devices}/{limit})")
    print(f"message  {status.message}")
    return EXIT_OK if status.unlocked else EXIT_ERROR


def cmd_serve(args: argparse.Namespace) -> int:
    """Run the bridge headless: the web console and the extension, no GUI.

    This is the shape the desktop app has when there is no desktop — a NAS, a
    container, a box where Qt is not installed. Unlike ``_boot_service`` (which
    deliberately drains the queue down to one task) a server keeps the whole
    backlog live, so the lifecycle here is plain ``TaskService.startup()``.
    """
    paths = _apply_paths(args)
    from ..core.config.cfg import config as _config
    from ..core.engine.service import TaskService
    from ..core.engine.store import TaskStore
    from ..core.server import BridgeHost
    from ..platform.license import LicenseGate

    if getattr(args, "port", None) is not None:
        _config.bridge_port.value = int(args.port)
    _config.bridge_enabled.value = True

    gate = LicenseGate(_config)
    gate.refresh()
    service = TaskService(
        TaskStore(str(paths.TASKS_FILE)),
        max_task_num=int(_config.max_task_num.value),
        guard=gate.admit,
    )
    service.startup()
    host = BridgeHost(service.runner, service=service, config=_config)

    try:
        port = host.start_blocking()
    except BaseException:
        service.close()
        raise
    if not port:
        print(f"error: {host.error or 'bridge disabled'}", file=sys.stderr)
        service.close()
        return EXIT_ERROR

    print(f"console  {host.url}/")
    print(f"pairing  {host.pair_code}")
    if getattr(args, "open", False):
        import webbrowser

        webbrowser.open(host.url + "/")
    print("press Ctrl-C to stop", file=sys.stderr)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("stopping...", file=sys.stderr)
    finally:
        host.stop(wait=3.0)
        service.close()
    return EXIT_OK


# --------------------------------------------------------------------------- #
# Parser
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--data-dir",
        metavar="PATH",
        default=argparse.SUPPRESS,
        help="override the profile directory (tasks.jsonl / config.json live there)",
    )

    parser = argparse.ArgumentParser(
        prog="oldl",
        parents=[common],
        description="Multi-Function Downloader command line client",
        epilog="exit codes: 0 success, 1 error, 2 usage",
    )
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    p_add = sub.add_parser("add", parents=[common], help="queue a URL and download it now")
    p_add.add_argument("url")
    p_add.add_argument("-o", "--output", metavar="DIR", help="output directory")
    p_add.add_argument("-n", "--name", metavar="NAME", help="output file name")
    p_add.add_argument(
        "--header", action="append", metavar="K:V", help="extra request header (repeatable)"
    )
    p_add.add_argument(
        "--concurrent", type=int, metavar="N", help="connections per HTTP task"
    )
    p_add.set_defaults(func=cmd_add)

    p_list = sub.add_parser("list", parents=[common], help="list persisted tasks")
    p_list.add_argument("--json", action="store_true", help="machine-readable output")
    p_list.set_defaults(func=cmd_list)

    p_start = sub.add_parser("start", parents=[common], help="start/refresh a task")
    p_start.add_argument("id", help="task id (or unique prefix)")
    p_start.set_defaults(func=cmd_start)

    p_pause = sub.add_parser("pause", parents=[common], help="mark a task paused")
    p_pause.add_argument("id")
    p_pause.set_defaults(func=cmd_pause)

    p_resume = sub.add_parser("resume", parents=[common], help="resume a paused task")
    p_resume.add_argument("id")
    p_resume.set_defaults(func=cmd_resume)

    p_delete = sub.add_parser("delete", parents=[common], help="remove a task record")
    p_delete.add_argument("id")
    p_delete.add_argument(
        "--remove-files", action="store_true", help="also delete downloaded output"
    )
    p_delete.set_defaults(func=cmd_delete)

    p_clear = sub.add_parser(
        "clear-completed", parents=[common], help="drop completed records"
    )
    p_clear.set_defaults(func=cmd_clear_completed)

    p_config = sub.add_parser("config", parents=[common], help="read or write settings")
    p_config.add_argument("--get", metavar="K", help="print one key")
    p_config.add_argument("--set", metavar="K=V", help="write one key")
    p_config.set_defaults(func=cmd_config)

    p_parse = sub.add_parser("parse", parents=[common], help="resolve a URL to media JSON")
    p_parse.add_argument("url")
    p_parse.set_defaults(func=cmd_parse)

    p_license = sub.add_parser("license", parents=[common], help="show or set the card key")
    p_license.add_argument("--key", metavar="CARD", help="activate this device with a card key")
    p_license.set_defaults(func=cmd_license)

    p_serve = sub.add_parser(
        "serve",
        parents=[common],
        help="run the loopback bridge (web console + browser extension)",
    )
    p_serve.add_argument("--port", type=int, metavar="N", help="preferred port (default 9876)")
    p_serve.add_argument("--open", action="store_true", help="open the console in a browser")
    p_serve.set_defaults(func=cmd_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Entry point. Returns an exit code; never calls ``sys.exit`` itself."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # --help (0) or argparse usage errors (2)
        code = exc.code
        if code is None:
            return EXIT_OK
        if isinstance(code, int):
            return code
        print(code, file=sys.stderr)
        return EXIT_ERROR

    handler: Callable[[argparse.Namespace], int] | None = getattr(args, "func", None)
    if handler is None:
        parser.print_help(sys.stderr)
        return EXIT_USAGE
    try:
        return int(handler(args))
    except _UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return EXIT_ERROR
    except SystemExit as exc:  # a subcommand using print_help/usage
        code = exc.code
        return code if isinstance(code, int) else (EXIT_OK if code is None else EXIT_ERROR)
    except BaseException as exc:  # noqa: BLE001 - CLI boundary: report, don't traceback
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_ERROR
