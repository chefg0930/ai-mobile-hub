import argparse
import asyncio
import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from config import load_config


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except Exception:
        pass
    finally:
        try:
            if writer.can_write_eof():
                writer.write_eof()
        except Exception:
            pass


async def _bridge(
    server_host: str,
    ctrl_port: int,
    local_port: int,
    token: str,
    conn_id: str,
) -> None:
    r_srv = w_srv = r_loc = w_loc = None
    try:
        r_srv, w_srv = await asyncio.wait_for(
            asyncio.open_connection(server_host, ctrl_port), timeout=10.0
        )
        w_srv.write(f"DATA {token} {conn_id}\n".encode("utf-8"))
        await w_srv.drain()
        ack = await asyncio.wait_for(r_srv.readline(), timeout=10.0)
        if ack.strip() != b"OK":
            return

        r_loc, w_loc = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", local_port), timeout=5.0
        )
        await asyncio.gather(
            _pipe(r_srv, w_loc),
            _pipe(r_loc, w_srv),
            return_exceptions=True,
        )
    except Exception:
        pass
    finally:
        for w in (w_srv, w_loc):
            if w is not None:
                try:
                    w.close()
                except Exception:
                    pass


async def _heartbeat(writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            await asyncio.sleep(25)
            writer.write(b"PING\n")
            await writer.drain()
    except Exception:
        pass


async def run_tunnel(
    server_host: str,
    ctrl_port: int,
    local_port: int,
    token: str,
) -> None:
    while True:
        writer = None
        hb_task = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(server_host, ctrl_port), timeout=10.0
            )
            writer.write(f"CTRL {token}\n".encode("utf-8"))
            await writer.drain()
            ack = await asyncio.wait_for(reader.readline(), timeout=10.0)
            if ack.strip() != b"OK":
                raise RuntimeError(f"control auth rejected: {ack!r}")

            print(
                f"[tunnel] connected to {server_host}:{ctrl_port} -> 127.0.0.1:{local_port}",
                flush=True,
            )
            hb_task = asyncio.create_task(_heartbeat(writer))

            while True:
                line = await reader.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if text.startswith("OPEN "):
                    conn_id = text.split(" ", 1)[1].strip()
                    if conn_id:
                        asyncio.create_task(
                            _bridge(server_host, ctrl_port, local_port, token, conn_id)
                        )
        except Exception as exc:
            print(f"[tunnel] waiting/reconnecting: {exc}", flush=True)
        finally:
            if hb_task is not None:
                hb_task.cancel()
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass
        await asyncio.sleep(3)


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Mobile Hub reverse TCP tunnel client")
    parser.add_argument("--server", default="")
    parser.add_argument("--ctrl-port", type=int, default=0)
    parser.add_argument("--local-port", type=int, default=0)
    parser.add_argument("--token", default="")
    args = parser.parse_args()

    cfg = load_config()
    tcfg = cfg.get("tunnel") or {}
    server_host = args.server or str(tcfg.get("server_host") or "").strip()
    ctrl_port = args.ctrl_port or int(tcfg.get("control_port") or 7000)
    local_port = args.local_port or int(cfg.get("port") or 8787)
    token = args.token or str(tcfg.get("token") or "").strip()

    if not server_host or not token:
        print("[tunnel] missing server_host or token in config.json", file=sys.stderr)
        sys.exit(1)

    asyncio.run(run_tunnel(server_host, ctrl_port, local_port, token))


if __name__ == "__main__":
    main()
