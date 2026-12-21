import asyncio
import logging
import hashlib
import os
from contextlib import suppress

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart, Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, LinkPreviewOptions
from dotenv import load_dotenv

from core import Store, mailbox, SchemaError, parse_users
from fraud_api import FraudAPI, ApiError

log = logging.getLogger("mesfi")
def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t,d in row] for row in rows])
def home():
    return keyboard([[("📬 Ящики","boxes"),("➕ Добавить","add")],[("🌐 Домены","domains"),("🔄 Проверить все","refresh")]])
def back():
    return keyboard([[("← Меню","home")]])
def address_key(email):
    return hashlib.sha256(email.encode()).hexdigest()[:32]
def clip(x,n=100):
    return x[:n] + ("…" if len(x)>n else "")
def chunks(text, limit=1600):
    return [text[i:i+limit] for i in range(0,len(text),limit)] or ["Пустое письмо"]

async def main():
    load_dotenv()
    token = os.environ.get("BOT_TOKEN","")
    key = os.environ.get("FRAUD_API_KEY","")
    try:
        users = parse_users(os.environ.get("ALLOWED_USER_IDS",""))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    allowed = sorted({mailbox(x) for x in os.environ.get("AUTHORIZED_MAILBOXES","").split(",") if x.strip()})
    interval = max(30,int(os.environ.get("POLL_SECONDS") or "60"))
    if not token or not key or not allowed:
        raise SystemExit("Заполни BOT_TOKEN, FRAUD_API_KEY, ALLOWED_USER_IDS, AUTHORIZED_MAILBOXES.")
    if len(allowed)>50:
        raise SystemExit("Не более 50 разрешённых ящиков.")
    store = Store(os.environ.get("DATABASE_PATH") or "data/mail.db")
    bot = Bot(token)
    dp = Dispatcher()
    router = Router()
    dp.include_router(router)
    router.message.filter(F.chat.type == "private", F.from_user.id.in_(users))
    router.callback_query.filter(F.from_user.id.in_(users), F.message.chat.type == "private")
    lock = asyncio.Lock()

    def get_box(i):
        row=store.box(i)
        if not row or row["email"] not in allowed:
            raise ApiError("Ящик недоступен или удалён.")
        return row

    async def send(user, text, markup=None):
        if user not in users:
            raise ApiError("Пользователь не разрешён")
        await bot.send_message(user,text,reply_markup=markup,protect_content=True,link_preview_options=LinkPreviewOptions(is_disabled=True))

    def error_text(exc):
        return str(exc) if isinstance(exc,(ApiError,SchemaError)) else "Не удалось выполнить действие. Попробуй позже."

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session:
        api=FraudAPI(session,key,allowed)

        async def show_boxes(user):
            rows=[[(r["email"],f"box:{r['id']}")] for r in store.boxes() if r["email"] in allowed]
            await send(user, "📬 Общие сохранённые ящики" if rows else "Пока нет добавленных ящиков.",keyboard(rows+[[("➕ Добавить","add"),("← Меню","home")]]))

        async def show_box(user,i,page=0):
            row=get_box(i)
            data=await api.letters(row["email"])
            records=store.record(i,data)
            page=max(0,min(page,max(0,(len(records)-1)//10)))
            rows=[[(clip(m["subject"],48),f"letter:{mid}")] for mid,_,m in records[page*10:(page+1)*10]]
            nav=[]
            if page: nav.append(("← Назад",f"page:{i}:{page-1}"))
            if (page+1)*10<len(records): nav.append(("Вперёд →",f"page:{i}:{page+1}"))
            if nav: rows.append(nav)
            rows += [[("🔄 Обновить",f"box:{i}"),("🔕 Выкл." if row["notify"] else "🔔 Вкл.",f"toggle:{i}")],[("Удалить из списка",f"remove:{i}"),("← Ящики","boxes")]]
            await send(user, f"📬 {row['email']}\nПисем: {len(records)} · общие уведомления: {'вкл.' if row['notify'] else 'выкл.'}",keyboard(rows))

        async def monitor_once(manual=False):
            async with lock:
                for row in store.boxes():
                    if row["email"] not in allowed or (not manual and not row["notify"]):
                        continue
                    try:
                        data=await api.letters(row["email"])
                        if not row["notify"]:
                            store.record(row["id"], data)
                            continue
                        for mid,seen,m in reversed(store.record(row["id"],data,baseline=not row["baseline"])):
                            if seen: continue
                            for user in store.pending_users(mid, users):
                                try:
                                    await send(user, f"🔔 Новое письмо\n{row['email']}\nОт: {clip(m['sender'],200)}\nТема: {clip(m['subject'],300)}",keyboard([[("Открыть письмо",f"letter:{mid}")]]))
                                    store.delivered_to(mid,user)
                                except Exception as exc:
                                    log.warning("Уведомление не доставлено (%s)",type(exc).__name__)
                            if not store.pending_users(mid,users):
                                store.delivered(mid)
                    except Exception as exc:
                        log.warning("Проверка не удалась (%s)",type(exc).__name__)
                        if isinstance(exc, ApiError) and "HTTP 429" in str(exc):
                            break

        async def monitor():
            while True:
                await monitor_once()
                await asyncio.sleep(interval)

        @router.message(CommandStart())
        @router.message(Command("menu"))
        async def start(message: Message):
            user=message.from_user.id
            await send(user, "💌 Mesfi Mail\nВыбери действие.",home())

        @router.message(Command("id"))
        async def identity(message: Message):
            user=message.from_user.id
            await send(user, f"Твой Telegram ID: {user}",home())

        @router.callback_query()
        async def callback(q: CallbackQuery):
            user=q.from_user.id
            await q.answer()
            data=q.data or ""
            try:
                async with lock:
                    if data=="home":
                        await send(user, "💌 Mesfi Mail",home())
                    elif data=="boxes":
                        await show_boxes(user)
                    elif data=="domains":
                        available=await api.domains()
                        text="🌐 Доступные домены:\n"+"\n".join(sorted(available))
                        for part in chunks(text):
                            await send(user, part,back())
                    elif data=="add":
                        available=await api.domains()
                        rows=[[(email,f"add:{address_key(email)}")] for email in allowed if email.rsplit("@",1)[1] in available]
                        await send(user, "Выбери разрешённый общий адрес. Новые адреса добавляются в AUTHORIZED_MAILBOXES на хостинге.",keyboard(rows+[[("← Меню","home")]]))
                    elif data.startswith("add:"):
                        email=next((x for x in allowed if address_key(x)==data.split(":")[1]),None)
                        if not email: raise ApiError("Адрес не найден")
                        if email.rsplit("@",1)[1] not in await api.domains(): raise ApiError("Домен недоступен")
                        await api.letters(email)
                        store.add(email)
                        await show_boxes(user)
                    elif data.startswith("box:"):
                        await show_box(user,int(data.split(":")[1]))
                    elif data.startswith("page:"):
                        _,i,page=data.split(":")
                        await show_box(user,int(i),int(page))
                    elif data.startswith("toggle:"):
                        i=int(data.split(":")[1])
                        get_box(i)
                        store.toggle(i)
                        await show_box(user,i)
                    elif data.startswith("remove:"):
                        i=int(data.split(":")[1])
                        get_box(i)
                        await send(user, "Удалить ящик из общего списка для всех участников? (В fraud.cat ничего не удалится.)",keyboard([[("Да",f"delete:{i}"),("Отмена",f"box:{i}")]]))
                    elif data.startswith("delete:"):
                        i=int(data.split(":")[1])
                        get_box(i)
                        store.remove(i)
                        await show_boxes(user)
                    elif data.startswith("letter:"):
                        row=store.message(int(data.split(":")[1]))
                        if not row or row["email"] not in allowed: raise ApiError("Письмо недоступно")
                        # Reconfirm UID belongs to this authorized inbox before requesting full body.
                        items=await api.letters(row["email"])
                        item=next((m for m in items if m["uid"]==row["uid"]),None)
                        if item is None: raise ApiError("Письмо больше не в списке недавних.")
                        content=await api.letter(row["email"],row["uid"])
                        await send(user, f"От: {clip(item['sender'],300)}\nТема: {clip(item['subject'],300)}\n{clip(item['date'],100)}")
                        for part in chunks(content):
                            await send(user, part)
                        await send(user, "← К списку писем",keyboard([[("Назад",f"box:{row['box']}")]]))
                    elif data=="refresh":
                        await send(user, "Проверяю все сохранённые ящики…")
                    else:
                        await send(user, "Кнопка устарела.",home())
                if data=="refresh":
                    await monitor_once(manual=True)
                    await show_boxes(user)
            except Exception as exc:
                log.warning("Ошибка действия (%s)",type(exc).__name__)
                await send(user, error_text(exc),home())

        task=asyncio.create_task(monitor())
        try:
            await bot.delete_webhook(drop_pending_updates=False)
            await dp.start_polling(bot)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await bot.session.close()

if __name__=="__main__":
    logging.basicConfig(level=logging.INFO,format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    asyncio.run(main())
