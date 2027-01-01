"""后台管理。用文件锁串行化操作，仅向已核验身份的服务发送停止信号。"""

import argparse
import fcntl
import http.client
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .storage import LOG_BACKUPS, LOG_FILE, home


def configure_logging(folder):
    # 由服务进程独占日志文件，运行中达到约 2 MB 时自动轮转。
    handler = RotatingFileHandler(
        folder / LOG_FILE, maxBytes=2_000_000, backupCount=LOG_BACKUPS, encoding="utf-8"
    )
    logging.basicConfig(
        handlers=[handler],
        level=logging.WARNING,
        force=True,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # 保留服务启停和清理记录，避免逐条记录网络请求及调度细节。
    logging.getLogger("reset_monitor").setLevel(logging.INFO)
    logging.captureWarnings(True)


def probe(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.8)
    try:
        conn.request("GET", "/api/health")
        data = json.loads(conn.getresponse().read(1024))
        if isinstance(data, dict) and data.get("service") == "codex-reset-monitor":
            return data.get("pid")
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        conn.close()


def locked(folder):
    # 服务进程始终持有单独的内核锁；崩溃后即使留下旧 PID 文件也不会误杀进程。
    with (folder / "running.lock").open("a") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def active(folder):
    if not locked(folder):
        return None
    try:
        pid, port = json.loads((folder / "process.json").read_text())
    except (OSError, ValueError):
        raise SystemExit("服务正在初始化，请稍后重试。")
    if probe(port) != pid:
        raise SystemExit(f"服务未响应，未发送信号。请查看 {folder / LOG_FILE}")
    return pid, port


def serve(folder, port):
    import uvicorn

    from .server import application

    with (folder / "running.lock").open("a") as file:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (folder / "process.json").write_text(json.dumps([os.getpid(), port]))
        try:
            uvicorn.run(
                application(),
                host="127.0.0.1",
                port=port,
                access_log=False,
                log_config=None,
                log_level="info",
                timeout_graceful_shutdown=5,
                proxy_headers=False,
            )
        finally:
            (folder / "process.json").unlink(missing_ok=True)


def start(folder, port):
    if not (Path(__file__).parent / "static/index.html").is_file():
        raise SystemExit("未找到面板，请在项目根目录运行 ./install.sh")
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError as exc:
            raise SystemExit(f"端口 {port} 不可用，请使用 start --port 指定其他端口。") from exc
    # 不让标准输出和错误输出长期持有轮转前的文件描述符。
    proc = subprocess.Popen(
        [sys.executable, "-m", "reset_monitor.cli", "_serve", "--port", str(port)],
        cwd=folder,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "RESET_MONITOR_HOME": str(folder)},
    )
    for _ in range(100):
        if proc.poll() is not None:
            break
        if probe(port) == proc.pid:
            (folder / "port").write_text(str(port))
            print(f"已在后台启动  http://127.0.0.1:{port}  PID {proc.pid}")
            return
        time.sleep(0.1)
    if proc.poll() is None:
        proc.terminate()
    raise SystemExit(f"启动失败，请查看 {folder / LOG_FILE}")


def main():
    parser = argparse.ArgumentParser(description="管理本机 Codex 额度监控服务")
    parser.add_argument(
        "action",
        choices=["start", "stop", "restart", "status", "_serve"],
        metavar="{start,stop,restart,status}",
    )
    parser.add_argument("--port", type=int, help="启动端口，默认 8765")
    args = parser.parse_args()
    os.umask(0o077)
    folder = home()
    port_file = folder / "port"
    port = (
        args.port
        if args.port is not None
        else int(port_file.read_text() if port_file.exists() else 8765)
    )
    if not 1 <= port <= 65535:
        parser.error("端口范围为 1 至 65535")
    if args.action == "_serve":
        configure_logging(folder)
        try:
            return serve(folder, port)
        except Exception:
            logging.getLogger(__name__).exception("后台服务异常退出")
            raise
    with (folder / "command.lock").open("a") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        service = active(folder)
        if args.action == "status" or args.action == "start" and service:
            if service:
                print(f"运行中  http://127.0.0.1:{service[1]}  PID {service[0]}")
                print(f"日志  {folder / LOG_FILE}")
            else:
                print("服务未运行")
            return
        if args.action in ("stop", "restart"):
            if service:
                os.kill(service[0], signal.SIGTERM)
                for _ in range(120):
                    if not locked(folder):
                        break
                    time.sleep(0.1)
                else:
                    raise SystemExit("停止超时，请检查服务日志")
                print("已停止")
            elif args.action == "stop":
                print("服务未运行")
        if args.action in ("start", "restart"):
            start(folder, port)


if __name__ == "__main__":
    main()
