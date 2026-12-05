"""Стенд ядра без сети: две поддельные платформы, поддельная модель, поддельные часы.

    python tests/test_core.py
"""
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.update(OWNER_TG="111", OWNER_DISCORD="222", TG_ALLOWED_IDS="111", DISCORD_ALLOWED_IDS="222,333",
                  TG_ADMIN_IDS="111", DISCORD_ADMIN_IDS="222", FAST_MODE="0", LLM_API_KEY="x")

from pur.app import build  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.platforms.base import Incoming, Platform  # noqa: E402
from pur.store import Store  # noqa: E402


class FakePlatform(Platform):
    def __init__(self, name, react_ok=True):
        super().__init__()
        self.name, self.sent, self.reactions, self.typings, self.presence = name, [], [], 0, None
        self.n, self.react_ok, self.fail = 1000, react_ok, False

    async def send(self, chat_id, text, reply_to=None, markup=None):
        if self.fail:
            raise RuntimeError("sendMessage: нет связи с Telegram (ConnectTimeout)")
        self.n += 1
        self.sent.append((chat_id, text, reply_to))
        return str(self.n)

    async def typing(self, chat_id):
        self.typings += 1

    def can_react(self, emoji):
        return self.react_ok

    async def react(self, chat_id, msg_id, emoji):
        self.reactions.append((chat_id, msg_id, emoji))
        return True

    async def set_presence(self, status, text=""):
        self.presence = (status, text)


class FakeLLM:
    def __init__(self):
        self.calls, self.queue = [], []

    def chain(self, role):
        class P:
            name = "fake"
        return [("fake-model", P())]

    async def chat(self, role, messages, **kw):
        self.calls.append((role, messages))
        if role == "smart":
            prompt = messages[-1]["content"]
            if "дневник" in prompt:
                return "Сегодня он написал мне сразу в двух местах, и я почти не перегрелась."
            return json.dumps({"summary": "Он вернулся, болтали про лес.", "new_facts": ["любит хвойный лес"],
                               "mood": "радостная", "bond": 2, "people": {}}, ensure_ascii=False)
        if self.queue:
            r = self.queue.pop(0)
            return r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)
        return json.dumps({"thought": "ответлю", "decision": "reply", "messages": [{"text": "привет."}]})

    def stats(self, since):
        return []

    async def close(self):
        pass


class NoSearch:
    async def find(self, q):
        return "- результат: что-то нашлось"


def msg(platform, chat, user, text, kind="dm", n=[0], **kw):
    n[0] += 1
    return Incoming(platform=platform, chat_id=chat, chat_kind=kind, chat_title=kw.pop("title", "чат"),
                    user_id=user, user_name=kw.pop("name", "Алекс"), text=text, msg_id=str(n[0]), **kw)


async def settle(mind, clock, seconds=60):
    """Даём задачам доработать: время двигается, сон не ждёт по-настоящему."""
    for _ in range(3000):
        await asyncio.sleep(0)
        if not any(not t.done() for t in mind.tasks):
            break
    clock.advance(seconds)


async def main():
    import random
    random.seed(7)
    tz = ZoneInfo("Europe/Moscow")
    clock = FakeClock(datetime(2026, 11, 6, 21, 0, tzinfo=tz))
    store = Store(":memory:")
    tg, dc = FakePlatform("telegram"), FakePlatform("discord")
    llm = FakeLLM()
    mind, life = build({"telegram": tg, "discord": dc}, clock=clock, store=store, llm=llm, search=NoSearch(),
                       rng=random.Random(7))
    # в этих сценариях она свободна (кроме сна); настоящая занятость — в сценарии 12 и tests/test_life.py
    real_availability = mind.sim.availability

    def free(iid, now):
        at, reason, mode = real_availability(iid, now)
        return (at, reason, mode) if mode == "asleep" else (now, "", "free")
    mind.sim.availability = free
    ok = []

    def said(n=1):
        """Её последние реплики, как они записаны в память (без опечаток и сбоев)."""
        return [r["content"] for r in reversed(store.all(
            "SELECT content FROM messages WHERE role='assistant' ORDER BY id DESC LIMIT ?", n))]

    def check(cond, what):
        ok.append(bool(cond))
        print(("✓ " if cond else "✗ ") + what)

    # 1. личка в Telegram: JSON-ответ, «печатает», реакция, действия
    llm.queue.append({"thought": "он вернулся", "decision": "reply", "reaction": "👀",
                      "messages": [{"text": "о. ты"}, {"text": "я тут ловушку чинила"}],
                      "actions": [{"type": "event", "text": "чинила ловушку на просеке", "significance": 2},
                                  {"type": "name", "text": "пуря"},
                                  {"type": "remember", "text": "в субботу он едет за город"},
                                  {"type": "promise", "minutes": 2, "text": "скину, что было на ловушке"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "привет, что делаешь?"))
    await settle(mind, clock, 5)
    await settle(mind, clock)
    check(tg.typings > 0 and len(tg.sent) >= 1 and "".join(said(2)).replace("\n", "").endswith("я тут ловушку чинила"),
          f"Telegram: ответ с «печатает» ({[t for _, t, _ in tg.sent]})")
    check(tg.reactions and tg.reactions[0][2] == "👀", "реакция поставлена")
    check(store.val("SELECT COUNT(*) FROM events WHERE text LIKE '%ловушку%'") == 1, "мелочь записана в журнал")
    check(store.val("SELECT nickname FROM relations") == "пуря", "имя от него сохранено")
    check(store.val("SELECT COUNT(*) FROM tasks WHERE kind='promise' AND status='open'") == 1, "обещание стало задачей")
    sysprompt = llm.calls[0][1][0]["content"]
    check("Ситуация:" in sysprompt and "АЛекс" not in sysprompt, "промпт собран, блок «Ситуация» на месте")
    check("заряд:" in sysprompt and "за окном:" in sysprompt and "сейчас ты" in sysprompt, "в промпте — её жизнь сейчас (занятие, заряд, погода)")

    # 2. обещание выполняется через 2 минуты
    llm.queue.append({"thought": "обещала", "decision": "reply", "messages": [{"text": "на ловушке заяц. белый уже"}]})
    clock.advance(130)
    await life.tick()
    await settle(mind, clock)
    check("заяц" in said()[0], "обещание выполнено в срок")
    check("Пришло время сделать" in llm.calls[-1][1][0]["content"], "в промпте — что она обещала")

    # 3. тот же человек пишет в Discord: тот же разговор и та же память
    before = len(llm.calls)
    llm.queue.append({"decision": "reply", "messages": [{"text": "о, ты и тут"}]})
    await mind.on_incoming(msg("discord", "D-dm", "222", "а я в дискорде"))
    await settle(mind, clock)
    check(dc.sent and said()[0] == "о, ты и тут", "Discord: ответ ушёл в Discord")
    check(store.val("SELECT COUNT(*) FROM convs WHERE kind='dm'") == 1, "личка одна на обе платформы")
    hist = json.dumps(llm.calls[before][1], ensure_ascii=False)
    check("привет, что делаешь" in hist, "в Discord она помнит переписку из Telegram")
    check("Discord" in llm.calls[before][1][0]["content"], "она знает, что сейчас Discord")

    # 4. «отвечу позже»
    llm.queue.append({"decision": "later", "later": {"minutes": 20, "why": "досматриваю серию"}})
    await mind.on_incoming(msg("discord", "D-dm", "222", "ты тут?"))
    await settle(mind, clock)
    n_sent = len(dc.sent)
    check(store.val("SELECT COUNT(*) FROM tasks WHERE kind='later' AND status='open'") == 1, "«позже» стало задачей")
    llm.queue.append({"decision": "reply", "messages": [{"text": "досмотрела. тут"}]})
    clock.advance(20 * 60 + 5)
    await life.tick()
    await settle(mind, clock)
    check(len(dc.sent) > n_sent and said()[0] == "досмотрела. тут", "через 20 мин ответила сама")
    check("ответить позже" in llm.calls[-1][1][0]["content"], "в промпте — почему отвечает только сейчас")

    # 5. сервер Discord: канал не включён — только по обращению; посторонний без обращения — тишина
    n_calls = len(llm.calls)
    await mind.on_incoming(msg("discord", "chan1", "999", "всем привет", kind="group", name="Петя",
                               title="#общий", server="Клуб"))
    await settle(mind, clock)
    check(len(llm.calls) == n_calls, "чужой канал без обращения — она молчит")
    llm.queue.append({"decision": "reply", "messages": [{"text": "м? я тут", "reply_to": "м1"}]})
    await mind.on_incoming(msg("discord", "chan1", "222", "пур, ты тут?", kind="group", name="Алекс",
                               title="#общий", server="Клуб", mentions_bot=True))
    await settle(mind, clock)
    check(said()[0] == "м? я тут" and dc.sent[-1][2], "по обращению ответила с reply на сообщение")
    check("на сервере «Клуб»" in llm.calls[-1][1][0]["content"], "знает, на каком она сервере")

    # 6. команды: /here, /status, /link
    await mind.on_incoming(msg("discord", "chan1", "222", "!here", kind="group", title="#общий", server="Клуб"))
    await settle(mind, clock)
    check(store.val("SELECT enabled FROM chats WHERE ext_id='chan1'") == 1, "!here включил канал")
    await mind.on_incoming(msg("telegram", "111", "111", "/status"))
    await settle(mind, clock)
    check("отношение" in tg.sent[-1][1] and "telegram:" in tg.sent[-1][1] and "discord:" in tg.sent[-1][1],
          "/status: отношение и оба аккаунта")
    await mind.on_incoming(msg("discord", "D-dm2", "333", "/link"))
    await settle(mind, clock)
    code = dc.sent[-1][1].split()[1]
    friend_tg = mind.ident.user_for("telegram", "444", "Друг")
    await mind.commands.link(msg("telegram", "444", "444", f"/link {code}"), friend_tg, code)
    check(store.val("SELECT user_id FROM accounts WHERE ext_id='444'") ==
          store.val("SELECT user_id FROM accounts WHERE ext_id='333'"), "/link связал аккаунты друга")

    # 7. ночь: ночные сообщения ждут утра, утром отвечает с пометкой «проснулась»
    clock.t = datetime(2026, 11, 7, 2, 0, tzinfo=tz).timestamp()
    await life.tick()
    check(tg.presence == ("idle", "на ночной зарядке") and dc.presence[0] == "idle", "ночью статус «на зарядке»")
    await settle(mind, clock, 0)
    check(store.val("SELECT COUNT(*) FROM diary WHERE kind='day'") == 1, "ночью записан дневник")
    n_calls = len(llm.calls)
    await mind.on_incoming(msg("telegram", "111", "111", "спишь?"))
    await settle(mind, clock)
    check(len([c for c in llm.calls[n_calls:] if c[0] == "chat"]) == 0, "ночью не отвечает")
    cid_dm = store.val("SELECT id FROM convs WHERE kind='dm'")
    check(mind.conv_state(cid_dm).get("check_mode") == "asleep", "ночное сообщение ждёт, пока она проснётся")
    llm.queue.append({"decision": "reply", "messages": [{"text": "утро. я спала"}]})
    clock.t = datetime(2026, 11, 7, 9, 50, tzinfo=tz).timestamp()
    await life.tick()
    await settle(mind, clock)
    check(said()[0] == "утро. я спала", "утром ответила на ночное")
    check("только что проснулась" in llm.calls[-1][1][0]["content"], "знает, что проснулась")
    night_call = next(c for c in reversed(llm.calls) if c[0] == "chat")[1]
    check(any("02:0" in m["content"] and "спишь?" in m["content"] for m in night_call if m["role"] == "user"),
          "видит, когда пришло ночное сообщение")

    # 8. тревожное сообщение будит ночью
    clock.t = datetime(2026, 11, 8, 3, 0, tzinfo=tz).timestamp()
    await life.tick()
    llm.queue.append({"decision": "reply", "messages": [{"text": "я тут. что случилось? позвони кому-нибудь из близких"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "я не хочу больше жить"))
    await settle(mind, clock)
    check("я тут" in said()[0] and "█" not in tg.sent[-1][1], "тревожное сообщение — отвечает сразу, даже ночью, без сбоев")

    # 9. модель вернула не JSON — всё равно работает
    clock.t = datetime(2026, 11, 8, 14, 0, tzinfo=tz).timestamp()
    await life.tick()
    llm.queue += ["ну такое\n\nя бы не стала", "опять не JSON"]  # и на повторную просьбу — не JSON
    await mind.on_incoming(msg("telegram", "111", "111", "как тебе идея?"))
    await settle(mind, clock)
    check("".join(said(2)).replace("\n", "").endswith("я бы не стала"), "ответ обычным текстом тоже доставлен")
    check("служебно: твой ответ не разобрался" in llm.calls[-1][1][-1]["content"]
          or any("служебно: твой ответ не разобрался" in (c[1][-1]["content"] if isinstance(c[1][-1]["content"], str) else "")
                 for c in llm.calls[-3:]), "не JSON — модель попросили ответить ещё раз")
    llm.queue += ['{"thought": "т", "messages": [{"text": "сломанный, но спасён")], "actions": []}'] * 2  # и повтор сломан
    await mind.on_incoming(msg("telegram", "111", "111", "а так?"))
    await settle(mind, clock)
    check(said()[0] == "сломанный, но спасён" and not any('"messages"' in t for t in said(3)),
          "сломанный JSON — в переписку только текст, сам JSON никогда")

    # 10. рефлексия после сессии
    clock.advance(15 * 60)
    await life.tick()
    await settle(mind, clock)
    check(store.val("SELECT COUNT(*) FROM facts WHERE text='любит хвойный лес'") >= 1, "рефлексия добавила факт")
    check(any(r["reason"] == "reflect" for r in store.all("SELECT reason FROM bond_log")), "отношение выросло после разговора")

    # 11. Telegram не принял ответ — она не теряет его, а отвечает позже
    clock.t = datetime(2026, 11, 8, 15, 0, tzinfo=tz).timestamp()
    await life.tick()
    tg.fail = True
    llm.queue.append({"decision": "reply", "messages": [{"text": "сыграем, ага"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "сыграем партеечку?"))
    await settle(mind, clock, 5)
    cid = store.val("SELECT id FROM convs WHERE kind='dm'")
    st = mind.conv_state(cid)
    check(st.get("retry_at") and mind.last_user_id(cid) > st.get("answered_id", 0),
          "отправка не удалась — сообщение осталось неотвеченным, назначен повтор")
    tg.fail = False
    llm.queue.append({"decision": "reply", "messages": [{"text": "сыграем, ага"}]})
    clock.advance(70)
    await life.tick()
    await settle(mind, clock)
    check(said()[0] == "сыграем, ага" and not mind.conv_state(cid).get("retry_at"), "через минуту ответ дошёл")

    # 12. настоящая занятость: смотрит серию — увидит, когда серия кончится, и скажет об этом
    mind.sim.availability = real_availability
    clock.t = datetime(2026, 11, 8, 20, 0, tzinfo=tz).timestamp()
    iid = store.val("SELECT id FROM instances")
    mind.sim.step(iid)
    lst = mind.sim.get(iid)
    lst["chat_until"] = 0
    lst["act"] = None
    mind.sim.begin(iid, lst, "series", clock.t, clock.t + 50 * 60, extra={"episodes": 2})
    mind.sim.save(iid, lst)
    n_calls = len([c for c in llm.calls if c[0] == "chat"])
    await mind.on_incoming(msg("telegram", "111", "111", "что смотришь?"))
    await settle(mind, clock, 5)
    st = mind.conv_state(cid)
    check(st.get("check_at") and st.get("check_reason") == "досмотрела серию"
          and len([c for c in llm.calls if c[0] == "chat"]) == n_calls,
          f"смотрит серию — прочитает после неё (через {(st.get('check_at', 0) - clock.t) / 60:.0f} мин)")
    llm.queue.append({"decision": "reply", "messages": [{"text": "сериал один. серия кончилась"}]})
    clock.t = st["check_at"] + 10
    await life.tick()
    await settle(mind, clock)
    sp = [c for c in llm.calls if c[0] == "chat"][-1][1][0]["content"]
    check(said()[0] == "сериал один. серия кончилась" and "досмотрела серию" in sp and "смотришь сериал" in sp,
          "ответила после серии и знает, почему не сразу")
    check(mind.sim.get(iid)["chat_until"] > clock.t, "после ответа — живая переписка, серия на паузе")

    # 13. P0: посторонний не создаёт записи в БД и не ломает чужой инстанс; patch_state валидирует таблицу
    u_before = store.val("SELECT COUNT(*) FROM users")
    c_before = store.val("SELECT COUNT(*) FROM chats")
    i_before = store.val("SELECT COUNT(*) FROM instances")
    await mind.on_incoming(msg("telegram", "999", "999", "привет, я чужой", name="Чужой"))
    await mind.on_incoming(msg("telegram", "999", "999", "/start", name="Чужой"))
    await mind.on_incoming(msg("discord", "chan_x", "999", "пур, эй", kind="group", name="Чужой", mentions_bot=True))
    check(store.val("SELECT COUNT(*) FROM users") == u_before
          and store.val("SELECT COUNT(*) FROM chats") == c_before
          and store.val("SELECT COUNT(*) FROM instances") == i_before,
          "посторонний не создаёт записей в users/chats/instances")
    bad_tbl = False
    try:
        store.patch_state("facts", 1, x=1)
    except ValueError:
        bad_tbl = True
    check(bad_tbl, "patch_state отклоняет недопустимую таблицу")

    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
