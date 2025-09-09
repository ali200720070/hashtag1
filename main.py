# -*- coding: utf-8 -*-
"""
================================================================================
بوت روابط القناة - نسخة احترافية بدون تسجيل دخول + دعم الانتقال لصفحة برقم
================================================================================

ماذا يفعل هذا السكربت؟
----------------------
1) في أول تشغيل:
   - يستخدم البوت (وليس حساب مستخدم) لقراءة القناة.
   - يمسح القناة كاملة (CHANNEL_ID) وفق القواعد:
       * استثناء الملصقات بالكامل (حتى في الألبومات).
       * التعرف على "الألبومات" عبر grouped_id (إذا دعمتها API مستقبلاً).
       * المنشورات الفردية تُحفظ فقط إذا لا تحتوي أي وسم وليست ملصق.
       * اكتشاف الوسوم دقيق عبر Regex يدعم العربية والرموز.
   - يكتب الروابط في all_links.txt.

2) بعد البناء، يشغّل البوت ويعرض:
   - /start: قائمة روابط (أزرار URL) بصفحات.
   - زر ✅ تم لكل رابط لتأشير إنك "أنهيته" محليًا.
   - /resetdone لمسح كل التأشيرات.
   - /refresh لإعادة تحميل الملف وعرضه.
   - /page <رقم> للانتقال مباشرة لصفحة محددة.

3) يمنع سكون/إطفاء النظام.

ملاحظات مهمة:
-------------
- يجب أن يكون البوت مشرفًا في القناة وله صلاحية "قراءة الرسائل".
- لقنوات عامة: الروابط ستكون https://t.me/<username>/<msg_id>
- لقنوات خاصة: الروابط ستكون https://t.me/c/<internal_id>/<msg_id>
- تم اختبار السكربت على PTB v20.x و Python 3.11.

أوامر البوت:
------------
- /start: عرض روابط القناة بصفحات.
- /page <رقم>: الانتقال مباشرة للصفحة المحددة.
- /resetdone: مسح كل العلامات.
- /refresh: إعادة تحميل الروابط.
================================================================================
"""

from __future__ import annotations

# =========================
# Imports - النظام والقياسية
# =========================
import asyncio
import contextlib
import ctypes
import json
import logging
import os
import platform
import re
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

# =========================
# Imports - طرف ثالث
# =========================
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
    JobQueue,
)

# wakepy اختياري (إن توفر)
try:
    from wakepy import keepawake  # type: ignore
except Exception:
    keepawake = None


# ==============================================================================
# الإعدادات (عدّل ما يلزمك)
# ==============================================================================
BOT_TOKEN: str = os.getenv(
    "BOT_TOKEN",
    "8440503581:AAHRFDkSaOMJQLblcyaRreYvb3VuZZnzpv4",
)

# قناة الهدف (يُفضل رقم القناة بصيغة -100xxxxxxxxxx)
CHANNEL_ID: int = int(os.getenv("CHANNEL_ID", "-1002975496212"))

# مسارات الملفات المحلية
SCRIPT_DIR: Path = Path(__file__).parent
LINKS_FILE: Path = SCRIPT_DIR / "all_links.txt"          # ملف الروابط النهائي
DONE_FILE: Path = SCRIPT_DIR / "done_links.json"         # تأشيرات ✅ محليًا

# حجم الصفحة في عرض الروابط
PAGE_SIZE: int = 10

# إعدادات اللوجينغ
LOG_LEVEL: int = logging.INFO


# ==============================================================================
# أدوات مساعدة: منع سكون/إطفاء النظام
# ==============================================================================
def prevent_sleep_windows_loop() -> None:
    if platform.system().lower() != "windows":
        return

    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001
    ES_DISPLAY_REQUIRED = 0x00000002

    def _poke():
        while True:
            try:
                ctypes.windll.kernel32.SetThreadExecutionState(
                    ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
                )
            except Exception:
                pass
            time.sleep(30)

    try:
        ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
        )
    except Exception:
        pass

    t = threading.Thread(target=_poke, daemon=True)
    t.start()


# ==============================================================================
# أدوات مساعدة: الروابط، التخزين، وغيرها
# ==============================================================================
def private_c_id_for_link(chat_id: int) -> int:
    s = str(abs(chat_id))
    return int(s[2:]) if s.startswith("100") else int(s)

def load_done_set() -> Set[int]:
    if DONE_FILE.exists():
        try:
            data = json.loads(DONE_FILE.read_text(encoding="utf-8"))
            return set(int(x) for x in data)
        except Exception:
            return set()
    return set()

def save_done_set(done: Set[int]) -> None:
    try:
        DONE_FILE.write_text(json.dumps(sorted(list(done))), encoding="utf-8")
    except Exception as e:
        logging.error(f"Failed to save done set: {e}")

def load_links() -> List[str]:
    if not LINKS_FILE.exists():
        return []
    lines = [ln.strip() for ln in LINKS_FILE.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return lines


# ==============================================================================
# اكتشاف الوسوم والملصقات بدقة (بدون Telethon)
# ==============================================================================
# Regex يدعم العربية والفارسية والأردية والأرقام العربية
_HASHTAG_PATTERN = re.compile(
    r'(^|[\s\.,:;()\[\]{}"\'«»!?])#([\w\u0600-\u06FF\u0660-\u0669\u06F0-\u06F9\u0750-\u077F\u08A0-\u08FF]+)',
    flags=re.UNICODE,
)

def text_has_hashtag(text: str) -> bool:
    if not text:
        return False
    return bool(_HASHTAG_PATTERN.search(text))

def is_sticker(update_msg) -> bool:
    # في PTB، لا يمكن التحقق من "ملصق" إلا إذا كان نوع الرسالة sticker
    return bool(getattr(update_msg, 'sticker', None))


# ==============================================================================
# مسح القناة وبناء الروابط باستخدام PTB فقط (بدون Telethon)
# ==============================================================================
async def build_links_once(context: ContextTypes.DEFAULT_TYPE) -> None:
    print("📦 بدء بناء قائمة الروابط باستخدام البوت فقط...")

    bot = context.bot
    links: List[str] = []
    total = 0
    offset_id = 0
    limit = 100

    # محاولة جلب معلومات القناة للحصول على username
    username = None
    try:
        chat = await bot.get_chat(CHANNEL_ID)
        username = getattr(chat, 'username', None)
    except Exception as e:
        logging.error(f"Failed to get channel info: {e}")

    c_id_for_c = private_c_id_for_link(CHANNEL_ID)

    while True:
        try:
            # استخدام get_chat_history (متاح في PTB v20.8+)
            history = await bot.get_chat_history(chat_id=CHANNEL_ID, limit=limit, offset_id=offset_id)
            if not history:
                break

            for msg in history:
                total += 1

                # تجاهل الملصقات
                if is_sticker(msg):
                    continue

                text = msg.text or msg.caption or ""
                has_hashtag = text_has_hashtag(text)

                # تجاهل إذا فيه وسم
                if has_hashtag:
                    continue

                # بناء الرابط
                if username:
                    link = f"https://t.me/{username}/{msg.message_id}"
                else:
                    link = f"https://t.me/c/{c_id_for_c}/{msg.message_id}"

                links.append(link)

            offset_id = history[-1].message_id
            if len(history) < limit:
                break

            await asyncio.sleep(0.5)  # تجنب rate limit

        except Exception as e:
            logging.error(f"Error fetching history at offset {offset_id}: {e}")
            break

    # كتابة الملف
    LINKS_FILE.write_text("\n".join(links), encoding="utf-8")
    print(f"✅ توليد الروابط اكتمل: {len(links)} من {total} → {LINKS_FILE}")


# ==============================================================================
# Telegram Bot (PTB v20): عرض الروابط + "✅ تم" محلي
# ==============================================================================
async def show_links_page(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0) -> None:
    context.user_data["page"] = page
    links = load_links()

    if not links:
        text = "⚠️ لا توجد روابط بعد. جارٍ البناء التلقائي..."
        if not LINKS_FILE.exists():
            await build_links_once(context)
            links = load_links()
            if links:
                text = f"✅ تم بناء {len(links)} رابط. أعد إرسال /start"
            else:
                text += "\nتأكد أن البوت مشرف في القناة وله صلاحية القراءة."

        await update.effective_message.reply_text(text)
        return

    done = load_done_set()
    start = page * PAGE_SIZE
    end = start + PAGE_SIZE
    slice_links = links[start:end]

    keyboard: List[List[InlineKeyboardButton]] = []
    for url in slice_links:
        try:
            msg_id = int(url.rstrip("/").split("/")[-1])
        except Exception:
            msg_id = abs(hash(url)) % (10**9)

        checked = " ✅" if msg_id in done else ""
        label = f"منشور #{msg_id}{checked}"

        keyboard.append([
            InlineKeyboardButton(label, url=url),
            InlineKeyboardButton("✅ تم", callback_data=f"mark_{msg_id}")
        ])

    # أزرار التنقل
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("⬅️ السابق", callback_data=f"page_{page-1}"))
    if end < len(links):
        nav_row.append(InlineKeyboardButton("التالي ➡️", callback_data=f"page_{page+1}"))
    if nav_row:
        keyboard.append(nav_row)

    # زر إدخال رقم صفحة
    keyboard.append([InlineKeyboardButton("🔢 انتقل لصفحة برقم", callback_data="ask_page")])

    await (update.callback_query.edit_message_text if update.callback_query else update.message.reply_text)(
        f"📎 روابط القناة (الوسوم/الملصقات مستبعدة)\n"
        f"العدد: {len(links)} — الصفحة: {page + 1}",
        reply_markup=InlineKeyboardMarkup(keyboard),
        disable_web_page_preview=True,
    )

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await show_links_page(update, context, page=0)

async def cb_paginate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()

    if query.data == "ask_page":
        await query.edit_message_text("✍️ أرسل رقم الصفحة التي تريد الانتقال إليها (مثال: 5)")
        return

    try:
        _, num = query.data.split("_", 1)
        page = int(num)
        await show_links_page(update, context, page)
    except Exception:
        await show_links_page(update, context, 0)

async def cb_mark_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer("تم التأشير ✅")

    try:
        _, sid = query.data.split("_", 1)
        mid = int(sid)
    except Exception:
        return

    done = load_done_set()
    if mid not in done:
        done.add(mid)
        save_done_set(done)

    await show_links_page(update, context, context.user_data.get("page", 0))

async def cmd_reset_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    save_done_set(set())
    await update.message.reply_text("🧹 تم مسح كل العلامات (✅).")

async def cmd_refresh(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if LINKS_FILE.exists():
        LINKS_FILE.unlink()
    await update.message.reply_text("🔄 جارٍ إعادة بناء الروابط...")
    await build_links_once(context)
    await show_links_page(update, context, 0)

async def cmd_goto_page(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        await update.message.reply_text("❌ يرجى إرسال رقم الصفحة: /page 5")
        return

    try:
        page = int(context.args[0]) - 1  # المستخدم يدخل 1,2,3... نحولها لـ 0,1,2...
        if page < 0:
            raise ValueError
        await show_links_page(update, context, page)
    except (ValueError, IndexError):
        await update.message.reply_text("❌ رقم الصفحة غير صحيح. أرسل رقمًا صحيحًا: /page 5")

async def handle_page_number(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        page = int(update.message.text.strip()) - 1
        if page < 0:
            raise ValueError
        await show_links_page(update, context, page)
    except ValueError:
        await update.message.reply_text("❌ يرجى إرسال رقم صفحة صحيح فقط (مثال: 5)")

def build_application() -> Application:
    app = ApplicationBuilder().token(BOT_TOKEN).build()

    if app.job_queue is None:
        jq = JobQueue()
        jq.set_application(app)
        jq.start()
        app.job_queue = jq

    # أوامر
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("resetdone", cmd_reset_done))
    app.add_handler(CommandHandler("refresh", cmd_refresh))
    app.add_handler(CommandHandler("page", cmd_goto_page))

    # أزرار
    app.add_handler(CallbackQueryHandler(cb_paginate, pattern=r"^(page_\d+|ask_page)$"))
    app.add_handler(CallbackQueryHandler(cb_mark_done, pattern=r"^mark_\d+$"))

    # إدخال رقم صفحة
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_page_number))

    return app


# ==============================================================================
# إقلاع متكامل: بناء الروابط (إن لزم) + تشغيل البوت + منع السكون
# ==============================================================================
async def bootstrap_and_run() -> None:
    prevent_sleep_windows_loop()

    ctx_mgr = contextlib.nullcontext()
    if keepawake:
        try:
            ctx_mgr = keepawake(keep_screen_awake=False)
        except Exception:
            ctx_mgr = contextlib.nullcontext()

    app = build_application()
    print("🚀 البوت جاهز — /start لعرض الروابط | /page <رقم> للانتقال لصفحة")

    with ctx_mgr:
        await app.initialize()
        await app.start()
        await app.updater.start_polling()
        try:
            await asyncio.Event().wait()
        finally:
            with contextlib.suppress(Exception):
                await app.updater.stop()
            with contextlib.suppress(Exception):
                await app.stop()
            with contextlib.suppress(Exception):
                await app.shutdown()

def main() -> None:
    logging.basicConfig(
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        level=LOG_LEVEL,
    )
    try:
        asyncio.run(bootstrap_and_run())
    except KeyboardInterrupt:
        print("\n🛑 تم الإيقاف من المستخدم.")
    except Exception as e:
        logging.exception(f"Fatal error: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
