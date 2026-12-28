"""Local SQLite API and static-file server for the demonstration landing page."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "leads.sqlite3"
ALLOWED_SERVICES = {
    "Эвакуатор с манипулятором",
    "Экскаватор-погрузчик",
    "Не знаю — нужна консультация",
}
MAX_BODY_BYTES = 12_000


def connect_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=5)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_db() -> None:
    with connect_db() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS leads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 100),
                phone TEXT NOT NULL CHECK(length(phone) BETWEEN 8 AND 32),
                service TEXT NOT NULL,
                details TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'new'
                    CHECK(status IN ('new', 'in_progress', 'done'))
            )
            """
        )


def validate_payload(payload: object) -> dict[str, str]:
    if not isinstance(payload, dict):
        raise ValueError("Некорректный формат заявки.")

    name = str(payload.get("name", "")).strip()
    phone = str(payload.get("phone", "")).strip()
    service = str(payload.get("service", "")).strip()
    details = str(payload.get("details", "")).strip()

    if not name or len(name) > 100:
        raise ValueError("Укажите имя длиной не более 100 символов.")
    if not re.fullmatch(r"\+?[0-9()\s-]{8,32}", phone):
        raise ValueError("Проверьте номер телефона.")
    if not 8 <= len(re.sub(r"\D", "", phone)) <= 15:
        raise ValueError("В номере должно быть от 8 до 15 цифр.")
    if service not in ALLOWED_SERVICES:
        raise ValueError("Выберите вариант техники из списка.")
    if len(details) > 2_000:
        raise ValueError("Описание задачи должно быть не длиннее 2000 символов.")

    return {"name": name, "phone": phone, "service": service, "details": details}


class LandingHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        super().end_headers()

    def log_message(self, _format: str, *args: object) -> None:
        # Keep submitted contact details and local request metadata out of console logs.
        return

    def send_json(self, status_code: int, data: dict[str, object]) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/leads":
            self.send_json(405, {"error": "Для этого адреса используется POST."})
            return
        if path == "/data" or path.startswith("/data/"):
            self.send_json(404, {"error": "Адрес не найден."})
            return
        super().do_GET()

    def do_POST(self) -> None:
        if urlsplit(self.path).path != "/api/leads":
            self.send_json(404, {"error": "Адрес не найден."})
            return

        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self.send_json(415, {"error": "Ожидается JSON."})
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_json(400, {"error": "Некорректный размер запроса."})
            return
        if content_length <= 0 or content_length > MAX_BODY_BYTES:
            self.send_json(413, {"error": "Размер заявки превышает допустимый."})
            return

        try:
            payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
            lead = validate_payload(payload)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
            self.send_json(400, {"error": str(error) or "Некорректная заявка."})
            return

        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            with connect_db() as connection:
                cursor = connection.execute(
                    """INSERT INTO leads (created_at, name, phone, service, details)
                       VALUES (?, ?, ?, ?, ?)""",
                    (created_at, lead["name"], lead["phone"], lead["service"], lead["details"]),
                )
        except sqlite3.Error:
            self.send_json(500, {"error": "Не удалось записать заявку в базу."})
            return

        self.send_json(201, {"ok": True, "id": cursor.lastrowid})


def print_leads() -> None:
    initialize_db()
    with connect_db() as connection:
        rows = connection.execute(
            "SELECT id, created_at, name, phone, service, details, status FROM leads ORDER BY id DESC"
        ).fetchall()
    if not rows:
        print("Заявок пока нет.")
        return
    for row in rows:
        print(f"#{row['id']} · {row['created_at']} · {row['name']} · {row['phone']} · {row['service']}")
        if row["details"]:
            print(f"  {row['details']}")


def export_leads(path: Path) -> None:
    initialize_db()
    with connect_db() as connection:
        rows = connection.execute(
            "SELECT id, created_at, name, phone, service, details, status FROM leads ORDER BY id"
        ).fetchall()
    with path.open("w", newline="", encoding="utf-8-sig") as output:
        writer = csv.writer(output)
        writer.writerow(("id", "created_at", "name", "phone", "service", "details", "status"))
        writer.writerows(tuple(row) for row in rows)
    print(f"Экспортировано заявок: {len(rows)} · {path.resolve()}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Локальный сайт и SQLite-база заявок.")
    parser.add_argument("--port", type=int, default=8000, help="Порт локального сайта (по умолчанию 8000).")
    parser.add_argument("--list", action="store_true", help="Показать сохранённые заявки.")
    parser.add_argument("--export", type=Path, metavar="CSV", help="Экспортировать заявки в CSV.")
    args = parser.parse_args()

    if args.list:
        print_leads()
        return
    if args.export:
        export_leads(args.export)
        return
    if not 1024 <= args.port <= 65535:
        parser.error("Порт должен быть от 1024 до 65535.")

    initialize_db()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), LandingHandler)
    server.daemon_threads = True
    print(f"Сайт: http://127.0.0.1:{args.port}")
    print(f"Локальная база: {DB_PATH}")
    print("Остановка сервера: Ctrl+C")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nСервер остановлен.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
