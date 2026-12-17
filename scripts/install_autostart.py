import base64
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def main() -> None:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    startup_dir = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    startup_dir.mkdir(parents=True, exist_ok=True)
    target = startup_dir / "ai-mobile-hub-autostart.bat"

    d_escaped = str(BASE_DIR).replace("'", "''")
    ps_script = (
        f"$d = '{d_escaped}'; "
        "$py = Join-Path $d '.venv\\Scripts\\python.exe'; "
        "if (-not (Test-Path $py)) { $py = 'python' }; "
        "$log = Join-Path $d 'data\\server.log'; "
        "$err = Join-Path $d 'data\\server.err.log'; "
        "New-Item -ItemType Directory -Force -Path (Join-Path $d 'data') | Out-Null; "
        "Start-Process -WindowStyle Hidden -WorkingDirectory $d -FilePath $py "
        "-ArgumentList '-m uvicorn server:app --host 0.0.0.0 --port 8787' "
        "-RedirectStandardOutput $log -RedirectStandardError $err; "
        "$tc = Join-Path $d 'services\\tunnel_client.py'; "
        "if (Test-Path $tc) { "
        "$tlog = Join-Path $d 'data\\tunnel.log'; "
        "$terr = Join-Path $d 'data\\tunnel.err.log'; "
        "Start-Process -WindowStyle Hidden -WorkingDirectory $d -FilePath $py "
        "-ArgumentList 'services\\tunnel_client.py' "
        "-RedirectStandardOutput $tlog -RedirectStandardError $terr }"
    )
    encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    bat_text = (
        "@echo off\r\n"
        f"powershell -NoProfile -WindowStyle Hidden -EncodedCommand {encoded}\r\n"
    )
    target.write_text(bat_text, encoding="ascii")
    print(f"Autostart installed to: {target}")


if __name__ == "__main__":
    main()
