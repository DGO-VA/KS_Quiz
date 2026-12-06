"""Один запуск после клонирования.

  python up.py                  этот компьютер
  python up.py --mode lan       телефоны в той же сети
  python up.py --mode internet  домен и сертификат Let's Encrypt
  python up.py --init           подготовить и выйти
  python up.py --reset-password
  python up.py --backup
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import secrets
import socket
import subprocess
import sys
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    if sys.version_info < (3, 11):
        raise SystemExit("Нужен Python 3.11 или новее.")
    os.chdir(ROOT)
    args = parse_args()
    prepare_env(args.mode)
    ensure_venv()
    if args.backup:
        make_backup()
        return
    if args.reset_password:
        reset_password(args.password)
        return
    mode = os.environ.get("MODE", "local")
    if mode == "internet":
        serve_internet(open_browser=not args.no_browser and not args.init, init_only=args.init)
    elif mode == "lan":
        serve_lan(init_only=args.init)
    else:
        serve_local(open_browser=not args.no_browser and not args.init, init_only=args.init)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Запуск KS Quiz")
    parser.add_argument("--mode", choices=["local", "lan", "internet"])
    parser.add_argument("--init", action="store_true", help="Подготовить базу и выйти")
    parser.add_argument("--reset-password", action="store_true")
    parser.add_argument("--password", help="Новый пароль ведущего вместе с --reset-password")
    parser.add_argument("--backup", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    return parser.parse_args()


def prepare_env(mode: str | None) -> None:
    path = ROOT / ".env"
    example = ROOT / ".env.example"
    if not path.exists():
        text = example.read_text(encoding="utf-8") if example.exists() else "MODE=local\nSECRET_KEY=change-me-secret\nTIMEZONE=Europe/Moscow\nBIND=127.0.0.1\nPORT=8080\nDATA_DIR=data\n"
        path.write_text(text, encoding="utf-8")
    text = path.read_text(encoding="utf-8")
    if "change-me-secret" in text:
        text = text.replace("change-me-secret", secrets.token_hex(32))
    if mode:
        text = replace_key(text, "MODE", mode)
    path.write_text(text, encoding="utf-8")
    load_env_file(path)
    if mode:
        os.environ["MODE"] = mode


def replace_key(text: str, key: str, value: str) -> str:
    lines = []
    found = False
    for line in text.splitlines():
        if line.startswith(f"{key}="):
            lines.append(f"{key}={value}")
            found = True
        else:
            lines.append(line)
    if not found:
        lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def load_env_file(path: Path) -> None:
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def venv_python() -> Path:
    if os.name == "nt":
        return ROOT / ".venv" / "Scripts" / "python.exe"
    return ROOT / ".venv" / "bin" / "python"


def ensure_venv() -> None:
    if Path(sys.prefix).resolve() == (ROOT / ".venv").resolve():
        return
    python = venv_python()
    if not python.exists():
        subprocess.check_call([sys.executable, "-m", "venv", str(ROOT / ".venv")])
    stamp = ROOT / ".venv" / ".reqstamp"
    digest = hashlib.sha256((ROOT / "requirements.txt").read_bytes()).hexdigest()
    if not stamp.exists() or stamp.read_text(encoding="utf-8") != digest:
        subprocess.check_call([str(python), "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")])
        stamp.write_text(digest, encoding="utf-8")
    os.execv(str(python), [str(python), str(Path(__file__).resolve()), *sys.argv[1:]])


def serve_local(open_browser: bool, init_only: bool) -> None:
    from app import create_app
    from waitress import serve

    app = create_app()
    host = "127.0.0.1"
    port = int(os.environ.get("PORT") or 8080)
    url = f"http://{host}:{port}/"
    print_banner(url)
    if init_only:
        return
    if open_browser:
        threading.Thread(target=lambda: open_when_ready(host, port, url), daemon=True).start()
    serve(app, host=host, port=port, threads=8, ident="KS-Quiz")


def serve_lan(init_only: bool) -> None:
    from app import create_app
    from app.certs import ensure_lan_certificate
    from waitress import serve

    ips = local_ips()
    cert, key, ca = ensure_lan_certificate(ROOT / "data" / "certs", ips)
    trust_windows_ca(ca)
    app = create_app()
    port = 8443
    print_banner("https://127.0.0.1:8443/")
    print("Телефоны в этой сети открывают один из адресов:")
    for ip in ips:
        if ip != "127.0.0.1":
            print(f"  https://{ip}:{port}/")
    print(f"Сертификат для телефонов: https://127.0.0.1:{port}/trust")
    print("Пока телефон ему не доверяет, микрофон для голосового ответа не включится.")
    if init_only:
        return
    threading.Thread(target=lambda: serve(app, host="127.0.0.1", port=8080, threads=8, ident="KS-Quiz"), daemon=True).start()
    wait_port(8080)
    try:
        serve_tls(("0.0.0.0", port), (cert, key), ("127.0.0.1", 8080))
    except KeyboardInterrupt:
        print("\nОстановлено.")


def serve_internet(open_browser: bool, init_only: bool) -> None:
    domain = os.environ.get("DOMAIN", "").strip()
    if not domain:
        raise SystemExit("Для режима internet запишите DOMAIN=quiz.example.com в файл .env и направьте DNS на этот сервер.")
    from app import create_app
    from waitress import serve

    app = create_app()
    caddy = caddy_binary()
    caddyfile = ROOT / "data" / "Caddyfile"
    email = os.environ.get("ACME_EMAIL", "").strip()
    email_line = f"\temail {email}\n" if email else ""
    caddyfile.write_text(
        "{\n"
        f"{email_line}"
        "\tadmin off\n"
        "}\n\n"
        f"{domain} {{\n"
        "\tencode gzip\n"
        '\theader Strict-Transport-Security "max-age=31536000"\n'
        "\treverse_proxy 127.0.0.1:8080\n"
        "}\n",
        encoding="utf-8",
    )
    url = f"https://{domain}/"
    print_banner(url)
    print("Caddy сам получит и будет продлевать сертификат. Нужны порты 80 и 443 и запись DNS на этот компьютер.")
    if init_only:
        return
    threading.Thread(target=lambda: serve(app, host="127.0.0.1", port=8080, threads=8, ident="KS-Quiz"), daemon=True).start()
    wait_port(8080)
    env = os.environ.copy()
    env["XDG_DATA_HOME"] = str(ROOT / "data" / "caddy-data")
    env["XDG_CONFIG_HOME"] = str(ROOT / "data" / "caddy-config")
    if open_browser:
        threading.Thread(target=lambda: open_when_ready("127.0.0.1", 8080, url), daemon=True).start()
    try:
        subprocess.call([str(caddy), "run", "--config", str(caddyfile), "--adapter", "caddyfile"], cwd=ROOT, env=env)
    except KeyboardInterrupt:
        print("\nОстановлено.")


def print_banner(url: str) -> None:
    print()
    print("KS Quiz запущен.")
    print("Кабинет ведущего:", url)
    password_file = ROOT / "data" / "admin_password.txt"
    if password_file.exists():
        print("Пароль ведущего лежит в", password_file)
    print("Остановка: Ctrl+C")
    print()


def reset_password(password: str | None) -> None:
    from app import create_app, reset_admin_password

    app = create_app()
    fresh = password or secrets.token_urlsafe(9)
    with app.app_context():
        reset_admin_password(fresh)
    print("Новый пароль ведущего:", fresh)
    print("Он записан в", Path(app.config["DATA_DIR"]) / "admin_password.txt")


def make_backup() -> None:
    source = ROOT / "data"
    if not source.exists():
        raise SystemExit("Папки data ещё нет, сохранять нечего.")
    backups = source / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    dest = backups / f"ks-quiz-{datetime.now().strftime('%Y%m%d-%H%M')}.zip"
    skip = {"backups", "caddy-data", "caddy-config"}
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in source.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(source)
            if relative.parts and relative.parts[0] in skip:
                continue
            archive.write(path, relative.as_posix())
    print("Копия записана в", dest)


def local_ips() -> list[str]:
    found = {"127.0.0.1"}
    try:
        for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(item[4][0])
    except OSError:
        pass
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("8.8.8.8", 80))
        found.add(probe.getsockname()[0])
        probe.close()
    except OSError:
        pass
    return sorted(found)


def trust_windows_ca(ca: Path) -> None:
    if os.name != "nt":
        print("На этом компьютере сертификат можно поставить командой обновления доверенных центров.")
        print("Файл:", ca)
        return
    result = subprocess.run(
        ["certutil", "-user", "-addstore", "Root", str(ca)],
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        print("Сертификат добавлен в доверенные текущего пользователя Windows.")
    else:
        print("Windows не принял сертификат автоматически. Откройте /trust с телефона и установите файл вручную.")


def serve_tls(listen: tuple[str, int], chain: tuple[Path, Path], target: tuple[str, int]) -> None:
    import ssl

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(chain[0]), str(chain[1]))
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(listen)
    server.listen(50)

    def handle(client: socket.socket) -> None:
        try:
            tls = context.wrap_socket(client, server_side=True)
        except ssl.SSLError:
            client.close()
            return
        try:
            upstream = socket.create_connection(target, timeout=10)
        except OSError:
            tls.close()
            return

        def pump(source, dest) -> None:
            try:
                while True:
                    chunk = source.recv(65536)
                    if not chunk:
                        break
                    dest.sendall(chunk)
            except OSError:
                pass
            finally:
                try:
                    dest.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        left = threading.Thread(target=pump, args=(tls, upstream), daemon=True)
        right = threading.Thread(target=pump, args=(upstream, tls), daemon=True)
        left.start()
        right.start()
        left.join()
        right.join()
        tls.close()
        upstream.close()

    while True:
        client, _addr = server.accept()
        threading.Thread(target=handle, args=(client,), daemon=True).start()


def caddy_binary() -> Path:
    tools = ROOT / ".tools"
    tools.mkdir(exist_ok=True)
    name = "caddy.exe" if os.name == "nt" else "caddy"
    path = tools / name
    if path.exists() and path.stat().st_size > 1_000_000:
        return path
    system, arch = platform_tag()
    if not system or not arch:
        raise SystemExit("Не удалось понять систему для загрузки Caddy.")
    import json
    import urllib.request

    version = "2.10.0"
    try:
        with urllib.request.urlopen("https://api.github.com/repos/caddyserver/caddy/releases/latest", timeout=30) as response:
            version = json.load(response)["tag_name"].lstrip("v")
    except Exception:
        pass
    ext = "zip" if system == "windows" else "tar.gz"
    filename = f"caddy_{version}_{system}_{arch}.{ext}"
    url = f"https://github.com/caddyserver/caddy/releases/download/v{version}/{filename}"
    archive = tools / filename
    print("Скачиваю Caddy:", url)
    urllib.request.urlretrieve(url, archive)
    extract_caddy(archive, path)
    if os.name != "nt":
        path.chmod(0o755)
    return path


def platform_tag() -> tuple[str | None, str | None]:
    system = {"win32": "windows", "linux": "linux", "darwin": "darwin"}.get(sys.platform)
    machine = platform.machine().lower()
    arch = "arm64" if machine in {"aarch64", "arm64"} else "amd64" if machine in {"x86_64", "amd64"} else None
    return system, arch


def extract_caddy(archive: Path, dest: Path) -> None:
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as bundle:
            member = next(item for item in bundle.namelist() if Path(item).name.lower() in {"caddy", "caddy.exe"})
            dest.write_bytes(bundle.read(member))
        return
    import tarfile

    with tarfile.open(archive) as bundle:
        member = next(item for item in bundle.getmembers() if Path(item.name).name == "caddy")
        extracted = bundle.extractfile(member)
        if extracted is None:
            raise SystemExit("В архиве Caddy нет исполняемого файла.")
        dest.write_bytes(extracted.read())


def wait_port(port: int, host: str = "127.0.0.1") -> None:
    for _ in range(50):
        try:
            socket.create_connection((host, port), 0.2).close()
            return
        except OSError:
            time.sleep(0.1)
    raise SystemExit(f"Приложение не открыло порт {port}.")


def open_when_ready(host: str, port: int, url: str) -> None:
    import webbrowser

    try:
        wait_port(port, host)
    except SystemExit:
        return
    webbrowser.open(url)


if __name__ == "__main__":
    main()
