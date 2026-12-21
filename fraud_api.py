from urllib.parse import quote
import aiohttp
from core import domains, letters, body

BASE = "https://fraud.cat/api/pub/v1"

class ApiError(Exception):
    pass

class FraudAPI:
    def __init__(self, session, key, allowed):
        self.session = session
        self.key = key
        self.allowed = frozenset(allowed)

    def authorize(self, email):
        if email not in self.allowed:
            raise ApiError("Этот ящик не указан в AUTHORIZED_MAILBOXES")

    async def get(self, path, params=None):
        try:
            async with self.session.get(BASE + path, params=params, headers={"X-Api-Key": self.key}, allow_redirects=False) as r:
                if r.status != 200:
                    hints = {401: "Проверь новый API-ключ", 403: "Проверь разрешённый исходящий IP и MailElite", 429: "Лимит запросов; попробуй позже", 404: "Ресурс недоступен"}
                    raise ApiError(f"API HTTP {r.status}. {hints.get(r.status, 'Попробуй позже')}")
                try:
                    return await r.json()
                except (ValueError, aiohttp.ContentTypeError):
                    raise ApiError("API вернул не JSON") from None
        except (aiohttp.ClientError, TimeoutError):
            raise ApiError("Не удалось связаться с API") from None

    async def domains(self):
        return domains(await self.get("/domains"))

    async def letters(self, email):
        self.authorize(email)
        local, domain = email.rsplit("@",1)
        return letters(await self.get("/mail/letters", {"address":local,"domain":domain}))

    async def letter(self, email, uid):
        self.authorize(email)
        # UID must originate from this mailbox's fetched list (enforced by handler).
        if uid in (".", "..") or "/" in uid or "\\" in uid:
            raise ApiError("Некорректный UID")
        return body(await self.get("/mail/letter/" + quote(uid, safe="")))
