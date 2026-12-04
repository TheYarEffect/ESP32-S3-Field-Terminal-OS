import os
import re
import json
import base64
import socket
import urllib.request
import urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import unquote, urlparse, parse_qs

# Конфигурация сервера
HOST = "0.0.0.0"
PORT = 8080
STORAGE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "storage")
os.makedirs(STORAGE_DIR, exist_ok=True)

POLLINATIONS_TEXT_API = "https://pollinations.ai"
POLLINATIONS_VISION_API = "https://pollinations.ai"


def get_local_ip():
    """Определяет локальный IP-адрес ПК в Wi-Fi сети для подсказки при старте."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = "127.0.0.1"
    finally:
        s.close()
    return ip


def safe_join_storage(filename):
    """Гарантирует, что путь файла не выйдет за пределы папки storage."""
    clean_name = os.path.basename(filename)
    if not clean_name:
        return None
    full_path = os.path.abspath(os.path.join(STORAGE_DIR, clean_name))
    if not full_path.startswith(os.path.abspath(STORAGE_DIR) + os.sep):
        return None
    return full_path


def query_text_ai(question):
    """Запрос к текстовой нейросети."""
    if not question.strip():
        return "Пустой запрос."
    prompt = "Отвечай кратко, по делу, без markdown, как в консольном терминале: " + question
    url = POLLINATIONS_TEXT_API + urllib.parse.quote(prompt)
    req = urllib.request.Request(url, headers={"User-Agent": "ESP32-FieldServer/2.0"})
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return resp.read().decode("utf-8", errors="ignore").strip()
    except Exception as e:
        return f"Ошибка AI-шлюза: {e}"


def query_vision_ai(filepath, question):
    """Отправка фотографии с ESP32-S3 в мультимодальную нейросеть."""
    with open(filepath, "rb") as f:
        img_b64 = base64.b64encode(f.read()).decode("utf-8")

    payload = {
        "model": "openai",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"Отвечай кратко, по-русски, без markdown: {question}"},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}}
                ]
            }
        ],
        "max_tokens": 400
    }

    req = urllib.request.Request(
        POLLINATIONS_VISION_API,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "ESP32-FieldServer/2.0"}
    )
    try:
        with urllib.request.urlopen(req, timeout=35) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        return f"Ошибка Vision-шлюза: {e}"


def fetch_clean_webpage(target_url):
    """Скачивает веб-страницу и очищает её от скриптов, стилей и HTML-тегов."""
    if not target_url.startswith(("http://", "https://")):
        target_url = "https://" + target_url
    req = urllib.request.Request(target_url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
            html = re.sub(r'<(script|style)[^>]*>.*?</\1>', '', html, flags=re.DOTALL | re.IGNORECASE)
            text = re.sub(r'<[^>]+>', ' ', html)
            text = re.sub(r'\s+', ' ', text).strip()
            return text[:4000] if text else "(пустая страница)"
    except Exception as e:
        return f"Ошибка загрузки сайта: {e}"


class FieldServerHandler(BaseHTTPRequestHandler):
    # Отключаем стандартный шумный лог HTTPServer, пишем свой понятный
    def log_message(self, format, *args):
        pass

    def _send_text(self, code, text):
        encoded = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        params = parse_qs(parsed.query)

        # 1. Список файлов в хранилище (команда: srv ls)
        if path == "/list":
            try:
                items = sorted(os.listdir(STORAGE_DIR))
                if not items:
                    self._send_text(200, "(хранилище пусто)")
                else:
                    lines = []
                    for name in items:
                        full = os.path.join(STORAGE_DIR, name)
                        if os.path.isfile(full):
                            size_kb = os.path.getsize(full) / 1024
                            lines.append(f"{name} ({size_kb:.1f} KB)")
                    self._send_text(200, "\n".join(lines))
                print("[LIST] Отправлен список файлов на ESP32.")
            except Exception as e:
                self._send_text(500, f"Ошибка чтения: {e}")

        # 2. Скачивание файла или прошивки OTA (команды: pull <файл>, ota server)
        elif path.startswith("/files/"):
            filename = path[7:]
            filepath = safe_join_storage(filename)
            if filepath and os.path.isfile(filepath):
                file_size = os.path.getsize(filepath)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(file_size))
                self.end_headers()
                with open(filepath, "rb") as f:
                    while True:
                        chunk = f.read(4096)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                print(f"[PULL / OTA] Отдан файл: {os.path.basename(filepath)} ({file_size} байт)")
            else:
                self._send_text(404, "File not found")
                print(f"[404] Запрошен несуществующий файл: {filename}")

        # 3. Запрос к текстовому ИИ (команда: ai <вопрос>)
        elif path == "/ai":
            question = params.get("q", [""])[0]
            print(f"[AI] Вопрос от ESP32: {question}")
            answer = query_text_ai(question)
            self._send_text(200, answer)

        # 4. Анализ фотографии с камеры (команда: vision <фото> <вопрос>)
        elif path == "/vision":
            filename = params.get("file", [""])[0]
            question = params.get("q", ["Опиши, что изображено на фото."])[0]
            filepath = safe_join_storage(filename)
            if not filepath or not os.path.isfile(filepath):
                self._send_text(404, "Фото не найдено на сервере.")
                return
            print(f"[VISION] Анализ '{os.path.basename(filepath)}': {question}")
            answer = query_vision_ai(filepath, question)
            self._send_text(200, answer)

        # 5. Текстовый веб-прокси (команда: web <url>)
        elif path == "/web":
            target_url = params.get("url", [""])[0]
            print(f"[WEB] Загрузка страницы: {target_url}")
            clean_text = fetch_clean_webpage(target_url)
            self._send_text(200, clean_text)

        else:
            self._send_text(400, "Unknown endpoint")

    def do_POST(self):
        path = unquote(self.path)
        # Приём файла или фото от ESP32 (команда: push <файл>)
        if path.startswith("/files/"):
            filename = path[7:]
            filepath = safe_join_storage(filename)
            length = int(self.headers.get("Content-Length", 0))
            if not filepath or length <= 0:
                self._send_text(400, "Invalid request or empty body")
                return

            try:
                body = self.rfile.read(length)
                with open(filepath, "wb") as f:
                    f.write(body)
                self._send_text(200, "OK")
                print(f"[PUSH] Получен файл от ESP32: {os.path.basename(filepath)} ({length} байт)")
            except Exception as e:
                self._send_text(500, f"Ошибка сохранения: {e}")
        else:
            self._send_text(400, "Unknown endpoint")


if __name__ == "__main__":
    local_ip = get_local_ip()
    server = HTTPServer((HOST, PORT), FieldServerHandler)
    print("=====================================================")
    print("  ESP32 Field Terminal Server v2.0 запущен!")
    print(f"  Локальный адрес: http://{local_ip}:{PORT}")
    print(f"  Команда для КПК: srv setup {local_ip}:{PORT}")
    print(f"  Папка хранилища: {STORAGE_DIR}")
    print("  Для остановки нажмите Ctrl+C")
    print("=====================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[STOP] Сервер остановлен.")
        server.server_close()
