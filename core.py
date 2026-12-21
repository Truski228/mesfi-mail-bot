"""Validation, response parsing and SQLite storage. No network access here."""
import re
import sqlite3
from pathlib import Path
from contextlib import closing, contextmanager
from html.parser import HTMLParser

def parse_users(value):
    users = [x.strip() for x in value.split(",") if x.strip()]
    if not 1 <= len(users) <= 3 or any(not x.isascii() or not x.isdigit() or not 0 < int(x) <= 2**52 for x in users):
        raise ValueError("ALLOWED_USER_IDS: укажи от 1 до 3 числовых Telegram ID через запятую")
    ids = tuple(dict.fromkeys(int(x) for x in users))
    if len(ids) != len(users):
        raise ValueError("ALLOWED_USER_IDS: ID должны быть уникальными")
    return ids

def mailbox(value):
    text = value.strip()
    local, sep, domain = text.rpartition("@")
    domain = domain.lower()
    if not sep or not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}", local) or not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", domain):
        raise ValueError("Некорректный адрес")
    return local + "@" + domain

class SchemaError(Exception):
    pass

def collection(payload, keys):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in (*keys, "data", "result"):
            if key in payload:
                return collection(payload[key], keys)
    raise SchemaError("Неизвестный формат списка API")

def domains(payload):
    result = set()
    for item in collection(payload, ("domains", "items")):
        name = item if isinstance(item, str) else next((item[k] for k in ("domain", "name", "hostname") if isinstance(item, dict) and isinstance(item.get(k), str)), None)
        if not name:
            raise SchemaError("Неизвестный формат домена")
        try:
            result.add(mailbox("test@" + name).split("@")[1])
        except ValueError:
            raise SchemaError("Некорректный домен API") from None
    return result

def field(obj, *keys, default=""):
    for key in keys:
        value = obj.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value):
            return str(value)
    return default

def letters(payload):
    out = {}
    for item in collection(payload, ("letters", "messages", "items")):
        if not isinstance(item, dict):
            raise SchemaError("Неизвестный формат письма")
        uid = field(item, "uid", "UID")
        if not uid or len(uid) > 512:
            raise SchemaError("В письме отсутствует корректный UID")
        out[uid] = {"uid": uid, "subject": field(item, "subject", "title", default="Без темы"), "sender": field(item, "from", "sender", "from_address", default="Не указан"), "date": field(item, "date", "received_at", "created_at")}
    return list(out.values())

class PlainHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.hidden = 0
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        if tag in ("br", "p", "div", "li", "tr"):
            self.out.append("\n")
    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.hidden:
            self.hidden -= 1
    def handle_data(self, data):
        if not self.hidden:
            self.out.append(data)

def body(payload):
    if not isinstance(payload, dict):
        raise SchemaError("Неизвестный формат тела письма")
    for key in ("letter", "message", "data", "result"):
        if isinstance(payload.get(key), dict):
            return body(payload[key])
    plain = field(payload, "text", "plain", "text_plain", "body_text", "textPlain")
    if plain:
        return plain
    html = field(payload, "html", "body_html", "text_html", "textHtml", "body", "content")
    if not html:
        raise SchemaError("Поле тела письма не найдено")
    parser = PlainHTML()
    parser.feed(html)
    return "".join(parser.out).strip()

class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.db() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS boxes(id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL, notify INTEGER DEFAULT 1, baseline INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, box INTEGER REFERENCES boxes(id) ON DELETE CASCADE, uid TEXT NOT NULL, notified INTEGER DEFAULT 0, UNIQUE(box,uid));
            CREATE TABLE IF NOT EXISTS deliveries(message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE, user_id INTEGER NOT NULL, PRIMARY KEY(message_id,user_id));
            """)
    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path)) as c:
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys=ON")
            with c:
                yield c
    def add(self, email):
        with self.db() as c:
            c.execute("INSERT OR IGNORE INTO boxes(email) VALUES (?)", (email,))
    def boxes(self):
        with self.db() as c:
            return [dict(r) for r in c.execute("SELECT * FROM boxes ORDER BY id")]
    def box(self, id):
        with self.db() as c:
            r = c.execute("SELECT * FROM boxes WHERE id=?", (id,)).fetchone()
            return dict(r) if r else None
    def remove(self, id):
        with self.db() as c:
            c.execute("DELETE FROM boxes WHERE id=?", (id,))
    def toggle(self, id):
        with self.db() as c:
            c.execute("UPDATE boxes SET notify=1-notify, baseline=0 WHERE id=?", (id,))
    def record(self, box, messages, baseline=False):
        result = []
        with self.db() as c:
            for m in messages:
                c.execute("INSERT OR IGNORE INTO messages(box,uid) VALUES (?,?)", (box,m["uid"]))
                if baseline:
                    c.execute("UPDATE messages SET notified=1 WHERE box=? AND uid=?", (box,m["uid"]))
                r = c.execute("SELECT id,notified FROM messages WHERE box=? AND uid=?", (box,m["uid"])).fetchone()
                result.append((r["id"],r["notified"],m))
            if baseline:
                c.execute("UPDATE boxes SET baseline=1 WHERE id=?", (box,))
        return result
    def delivered(self, id):
        with self.db() as c:
            c.execute("UPDATE messages SET notified=1 WHERE id=?", (id,))
    def pending_users(self, id, users):
        with self.db() as c:
            row=c.execute("SELECT notified FROM messages WHERE id=?", (id,)).fetchone()
            if not row or row["notified"]:
                return []
            done={r["user_id"] for r in c.execute("SELECT user_id FROM deliveries WHERE message_id=?", (id,))}
            return [u for u in users if u not in done]
    def delivered_to(self, id, user):
        with self.db() as c:
            c.execute("INSERT OR IGNORE INTO deliveries(message_id,user_id) VALUES (?,?)", (id,user))
    def message(self, id):
        with self.db() as c:
            r = c.execute("SELECT m.uid,b.email,b.id AS box FROM messages m JOIN boxes b ON m.box=b.id WHERE m.id=?", (id,)).fetchone()
            return dict(r) if r else None
