"""
Telegram avto-post boti: rubrika "Claude maslahatlar".

Ikki rejim:
  python bot.py generate  -> yangi post yaratib, ADMIN'ga tugmalar bilan yuboradi
  python bot.py process   -> ADMIN bosgan tugmalarni o'qib, ularga javob beradi
"""
import json
import os
import pathlib
import sys
import uuid

import requests

RUBRIKA = "Claude maslahatlar"
MODEL = "claude-sonnet-5-5"
STATE_FILE = pathlib.Path(__file__).parent / "state.json"

ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]
BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHANNEL = os.environ["TELEGRAM_CHANNEL"]  # masalan: @kanal_nomi
ADMIN_ID = int(os.environ["TELEGRAM_ADMIN_ID"])  # sizning Telegram ID raqamingiz
API = f"https://api.telegram.org/bot{BOT_TOKEN}"


# ---------- holat (state) ----------
def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"history": [], "pending": {}, "offset": 0}


def save_state(state):
    STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
    )


# ---------- Telegram ----------
def tg(method, **params):
    r = requests.post(f"{API}/{method}", json=params, timeout=30)
    if not r.ok:
        raise RuntimeError(f"{method}: {r.status_code} {r.text}")
    return r.json()["result"]


def safe_answer(callback_id, text):
    # Tugma bosilganiga ko'p vaqt o'tgan bo'lsa, Telegram xato qaytaradi — e'tibor bermaymiz
    try:
        tg("answerCallbackQuery", callback_query_id=callback_id, text=text)
    except RuntimeError:
        pass


def keyboard(pid):
    return {
        "inline_keyboard": [
            [{"text": "✅ Kanalga yuborish", "callback_data": f"ok:{pid}"}],
            [
                {"text": "🔄 Boshqa post", "callback_data": f"redo:{pid}"},
                {"text": "❌ Bekor qilish", "callback_data": f"no:{pid}"},
            ],
        ]
    }


# ---------- Claude ----------
def generate_post(state):
    avoid = state["history"][-60:] + [p["mavzu"] for p in state["pending"].values()]
    oldingi = "\n".join(f"- {m}" for m in avoid) or "(hali yo'q)"
    system = (
        "Sen Telegram kanal muharririsan. Kanal rubrikasi: "
        f"«{RUBRIKA}» — Claude AI'dan foydalanish bo'yicha amaliy maslahatlar. "
        "Postlarni o'zbek tilida (lotin yozuvida), sodda va aniq yoz. "
        "Har postda: qisqa sarlavha, 1 ta aniq maslahat, 1 ta tayyor misol (prompt) "
        "va oxirida 1 qator xulosa bo'lsin. Hajmi 700–1200 belgi. "
        "Faqat shu HTML teglardan foydalan: <b>, <i>, <code>, <pre>. "
        "Boshqa Markdown yoki teg ishlatma. Hamma teglar to'g'ri yopilgan bo'lsin."
    )
    user = (
        "Yangi post yarat. Quyidagi mavzular allaqachon yozilgan, takrorlama:\n"
        f"{oldingi}\n\n"
        'Javobni FAQAT JSON ko\'rinishida ber: {"mavzu": "qisqa mavzu nomi", "post": "post matni"}'
    )
    r = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": MODEL,
            "max_tokens": 4000,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        },
        timeout=120,
    )
    r.raise_for_status()
    data = r.json()
    # Faqat matn bloklarini olamiz (ichki "fikrlash" bloklari o'tkazib yuboriladi)
    text = "".join(
        b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"
    ).strip()
    if not text:
        raise RuntimeError(
            f"Claude matn qaytarmadi (stop_reason={data.get('stop_reason')})"
        )
    # JSON'ni { dan } gacha ajratib olamiz
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start : end + 1])


def with_retries(state, send):
    """Post yaratadi va yuboradi. HTML noto'g'ri bo'lsa, 3 martagacha qayta urinadi."""
    for _ in range(3):
        data = generate_post(state)
        try:
            send(data["post"])
            return data
        except RuntimeError as e:
            if "parse entities" not in str(e):
                raise
    raise RuntimeError("To'g'ri formatdagi post yaratib bo'lmadi")


# ---------- rejimlar ----------
def cmd_generate(state):
    pid = uuid.uuid4().hex[:8]
    data = with_retries(
        state,
        lambda text: tg(
            "sendMessage",
            chat_id=ADMIN_ID,
            text=text[:4096],
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=keyboard(pid),
        ),
    )
    state["pending"][pid] = data
    print("Tasdiqlash uchun yuborildi:", data["mavzu"])


def cmd_process(state):
    updates = tg(
        "getUpdates",
        offset=state["offset"],
        timeout=0,
        allowed_updates=["callback_query"],
    )
    for u in updates:
        state["offset"] = u["update_id"] + 1
        cq = u.get("callback_query")
        if not cq or cq["from"]["id"] != ADMIN_ID:
            continue

        action, _, pid = cq["data"].partition(":")
        msg = cq["message"]
        chat_id, message_id = msg["chat"]["id"], msg["message_id"]
        post = state["pending"].get(pid)

        if not post:
            safe_answer(cq["id"], "Bu post allaqachon ko'rib chiqilgan")
            continue

        if action == "ok":
            tg(
                "sendMessage",
                chat_id=CHANNEL,
                text=post["post"][:4096],
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            state["history"].append(post["mavzu"])
            del state["pending"][pid]
            tg(
                "editMessageReplyMarkup",
                chat_id=chat_id,
                message_id=message_id,
                reply_markup={"inline_keyboard": []},
            )
            safe_answer(cq["id"], "✅ Kanalga yuborildi")
            print("Kanalga yuborildi:", post["mavzu"])

        elif action == "no":
            state["history"].append(post["mavzu"])
            del state["pending"][pid]
            tg(
                "editMessageReplyMarkup",
                chat_id=chat_id,
                message_id=message_id,
                reply_markup={"inline_keyboard": []},
            )
            safe_answer(cq["id"], "❌ Bekor qilindi")

        elif action == "redo":
            state["history"].append(post["mavzu"])  # eski mavzu qayta chiqmasin
            data = with_retries(
                state,
                lambda text: tg(
                    "editMessageText",
                    chat_id=chat_id,
                    message_id=message_id,
                    text=text[:4096],
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                    reply_markup=keyboard(pid),
                ),
            )
            state["pending"][pid] = data
            safe_answer(cq["id"], "🔄 Yangi post tayyor")


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("generate", "process"):
        sys.exit("Foydalanish: python bot.py [generate|process]")
    state = load_state()
    try:
        if sys.argv[1] == "generate":
            cmd_generate(state)
        else:
            cmd_process(state)
    finally:
        save_state(state)  # xato bo'lsa ham, o'qilgan tugmalar qayta ishlanmasligi uchun


if __name__ == "__main__":
    main()
