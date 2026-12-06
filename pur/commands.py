"""Служебные команды. В Telegram — «/команда», в Discord — «/команда» или «!команда».

Всем, кому можно писать ей: /start, /link.
Админам (TG_ADMIN_IDS, DISCORD_ADMIN_IDS): остальное.
"""
import logging

from . import config, prompts
from .llm import ROLES
from .textutil import human_gap

log = logging.getLogger("commands")

HELP = """/status — что с ней, отношение, модели
/life — журнал жизни и каркас дня
/mind — сводка «Разума»: рабочая память, цели, убеждения, тумблеры
/goals [add <текст>|done <id>|pause <id>] — список и управление целями
/beliefs [домен] — усвоенные убеждения и уроки
/think — запустить фоновую мысль прямо сейчас
/recall <запрос> — гибридный поиск по памяти (FTS5 + векторы)
/model [роль] [модели] — посмотреть или сменить модели (роли: chat, smart, vision, audio, tts, embed)
/models [провайдер] — список моделей у провайдера
/stats — скорость и надёжность моделей за сутки
/thoughts — показывать её мысли в этом чате (вкл/выкл)
/here — она живёт в этом канале/группе и может вмешаться сама; /here off — только по обращению
/nudge — прочитать и ответить сейчас (даже если спит)
/bond [+N|-N|=N] — отношение: история или поправка
/reflect — обновить память по этому разговору сейчас
/diary — последние записи дневника
/audit [дней] — проверить её жизнь и переписку на противоречия
/panel — пульт (мини-приложение)
/fast — режим отладки без пауз и сна (вкл/выкл)
/link — связать аккаунты (Telegram ↔ Discord ↔ Minecraft)"""

_TOGGLE_SHORT = (
    ("agi.bg_thoughts", "мысли"),
    ("agi.goals", "цели"),
    ("agi.embeddings", "векторы"),
    ("agi.metacog", "метакогниция"),
    ("agi.mc_autonomy", "mc"),
)


class Commands:
    def __init__(self, mind):
        self.mind = mind
        self.store, self.ident, self.llm = mind.store, mind.ident, mind.llm

    async def say(self, m, text):
        plat = self.mind.platforms[m.platform]
        try:
            await plat.send(m.chat_id, text[:3800])
        except Exception:
            log.exception("ответ на команду не отправился")

    async def handle(self, m, uid, cmd, args, admin=False, allowed=False):
        log.info("%s команда %s %s от %s", m.platform, cmd, args, m.user_name)
        if cmd == "/start":
            if m.chat_kind == "dm" and allowed:
                await self.first_meeting(m, uid)
            return
        if cmd == "/link":
            if allowed or admin:
                await self.link(m, uid, args)
            return
        if not admin:
            return
        fn = getattr(self, "cmd_" + cmd[1:], None)
        if fn:
            try:
                await fn(m, uid, args)
            except Exception as e:
                log.exception("команда %s", cmd)
                await self.say(m, f"ошибка: {e}"[:500])
        elif cmd in ("/help", "/commands"):
            await self.say(m, HELP)

    def conv_of(self, m, uid):
        chat = self.ident.chat(m.platform, m.chat_id, m.chat_kind, m.chat_title, uid)
        return self.ident.conv(chat["conv_id"])

    # --- для всех ---
    async def first_meeting(self, m, uid):
        conv = self.conv_of(m, uid)
        if self.mind.recent(conv["id"], 1):
            return  # уже знакомы
        await self.mind.pause(1, 3)
        await self.mind.speak(conv["id"], prompts.FIRST_MEETING)

    async def link(self, m, uid, args):
        if m.chat_kind != "dm":
            await self.say(m, "это лучше в личке")
            return
        code = args.strip()
        if not code:
            code = self.ident.new_link_code(uid)
            others = [p for p in ("Telegram", "Discord", "Minecraft") if p.lower() != m.platform]
            await self.say(m, f"Код: {code}\nНапиши мне в {' или '.join(others)}: /link {code} — и это будет один и тот же ты. "
                              "Код действует 10 минут.")
            return
        target = self.ident.redeem(code, uid)
        await self.say(m, "Готово, аккаунты связаны." if target else "Код не подошёл или устарел.")

    # --- админские ---
    async def cmd_status(self, m, uid, args):
        mind = self.mind
        conv = self.conv_of(m, uid)
        bond = mind.bond(conv)
        stage = mind.char.stage(bond).get("name", "")
        ist = self.store.get_state("instances", conv["instance_id"])
        st = mind.conv_state(conv["id"])
        lines = [f"{mind.char.name} · мир {config.WORLD} · этапы ядра M1–M7",
                 f"сейчас: {mind.day_block(conv['instance_id']) or '—'}",
                 f"отношение: {bond:.1f} («{stage}»)" + (f" · имя: {r}" if (r := self._nick(conv)) else ""),
                 (f"заряд {mind.sim.get(conv['instance_id'])['charge']:.0f}% · настроение: "
                  f"{mind.sim.mood_label(mind.sim.get(conv['instance_id'])['mood'])}" if mind.sim else
                  f"настроение: {ist.get('mood') or '—'}"),
                 f"разговор #{conv['id']} ({conv['kind']}): сообщений "
                 f"{self.store.val('SELECT COUNT(*) FROM messages WHERE conv_id=?', conv['id'])}, "
                 f"до рефлексии {st.get('since_reflect', 0)}",
                 f"платформы: {', '.join(mind.platforms)}",
                 "модели: " + " | ".join(f"{r}: {', '.join(x for x, _ in self.llm.chain(r)) or '—'}" for r in ("chat", "smart"))]
        if getattr(mind, "cognition", None):
            try:
                snap = mind.cognition.snapshot(conv["instance_id"])
                cnt = snap["counters"]
                rec_diag = mind.recall.diagnostics(conv["instance_id"]) if getattr(mind, "recall", None) else {}
                rec_lbl = rec_diag.get("embed_model") or ("FTS5" if rec_diag.get("fts_enabled") else "—")
                st_word = "вкл" if snap.get("enabled") else "выкл"
                lines.append(
                    f"разум ({st_word}): целей {cnt['active_goals']}, убеждений {cnt['active_beliefs']}, "
                    f"мыслей/ч {cnt['thoughts_hour']}/{cnt['max_thoughts_hour']} · память {rec_lbl}"
                )
            except Exception:
                pass
        tasks = self.store.all("SELECT kind, text, due FROM tasks WHERE status='open' AND conv_id=? ORDER BY due", conv["id"])
        for t in tasks:
            lines.append(f"задача {t['kind']} через {human_gap(t['due'] - mind.now())}: {t['text']}")
        if conv["kind"] == "dm":
            accs = ", ".join(f"{a['platform']}:{a['display'] or a['ext_id']}" for a in self.ident.accounts(conv["user_id"]))
            lines.append(f"аккаунты: {accs}")
        await self.say(m, "\n".join(lines))

    def _nick(self, conv):
        if conv["kind"] != "dm":
            return ""
        return self.mind.relation(conv["instance_id"], conv["user_id"]).get("nickname") or ""

    async def cmd_life(self, m, uid, args):
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        lines = []
        if self.mind.sim:
            self.mind.sim.step(iid)
            lines += self.mind.sim.describe(iid)
        ev = self.store.all("SELECT ts, text, source FROM events WHERE instance_id=? ORDER BY ts DESC LIMIT 12", iid)
        lines.append("журнал:")
        lines += [f"[{self.mind.clock.local(e['ts']):%d.%m %H:%M}] {e['text']}" for e in reversed(ev)] or ["пусто"]
        await self.say(m, "\n".join(lines))

    def _fmt_chain(self, role):
        items = self.llm.chain(role)
        if not items:
            return "(не задана · локальный фоллбек)" if role == "embed" else "(пусто)"
        return ", ".join(f"{x}@{p.name}" for x, p in items)

    async def cmd_model(self, m, uid, args):
        parts = args.split(maxsplit=1)
        if not parts:
            await self.say(m, "\n".join(f"{r}: {self._fmt_chain(r)}" for r in ROLES)
                           + "\nсменить: /model chat модель1, модель2@провайдер · сбросить: /model chat -")
            return
        role = parts[0].lower()
        if role not in ROLES:
            await self.say(m, f"роли: {', '.join(ROLES)}")
            return
        if len(parts) == 1:
            await self.say(m, f"{role}: {self._fmt_chain(role)}")
            return
        value = None if parts[1].strip() == "-" else parts[1].strip()
        self.store.set_setting(f"model.{role}", value)
        await self.say(m, f"{role}: {self._fmt_chain(role)}")

    async def cmd_models(self, m, uid, args):
        names = await self.llm.list_models(args.strip() or "main")
        await self.say(m, "\n".join(names[:150]) or "пусто")

    async def cmd_stats(self, m, uid, args):
        rows = self.llm.stats(self.mind.now() - 86400)
        if not rows:
            await self.say(m, "за сутки запросов не было")
            return
        out = []
        for r in rows:
            lat = f"{r['lat']:.1f} с" if r["lat"] else "—"
            out.append(f"{r['role']} · {r['model']}: {r['ok'] or 0}/{r['calls']} ок, {lat}, "
                       f"~{int(r['ptok'] or 0)}→{int(r['ctok'] or 0)} ток")
        await self.say(m, "\n".join(out))

    async def cmd_thoughts(self, m, uid, args):
        conv = self.conv_of(m, uid)
        on = not self.mind.conv_state(conv["id"]).get("show_thoughts")
        self.mind.patch_conv(conv["id"], show_thoughts=int(on))
        await self.say(m, "мысли видно" if on else "мысли скрыты")

    async def cmd_here(self, m, uid, args):
        if m.chat_kind == "dm":
            await self.say(m, "это для групп и каналов")
            return
        self.conv_of(m, uid)
        on = args.strip().lower() not in ("off", "выкл", "0", "нет")
        self.ident.set_enabled(m.platform, m.chat_id, on)
        await self.say(m, "ок, теперь она тут живёт" if on else "ок, тут она отвечает только когда к ней обращаются")

    async def cmd_nudge(self, m, uid, args):
        conv = self.conv_of(m, uid)
        async with self.mind.lock(conv["id"]):
            await self.mind.reply(conv["id"], nudged=True)

    async def cmd_bond(self, m, uid, args):
        conv = self.conv_of(m, uid)
        if conv["kind"] != "dm":
            await self.say(m, f"отношение в группе: {self.mind.bond(conv):.1f}")
            return
        iid, who = conv["instance_id"], conv["user_id"]
        a = args.strip().replace(" ", "")
        if a:
            cur = self.mind.bond(conv)
            try:
                target = float(a[1:]) if a.startswith("=") else cur + float(a)
            except ValueError:
                await self.say(m, "/bond +5, /bond -3 или /bond =40")
                return
            target = max(0.0, min(100.0, target))
            self.store.run("UPDATE relations SET bond=? WHERE instance_id=? AND user_id=?", target, iid, who)
            self.store.run("INSERT INTO bond_log(instance_id, user_id, delta, reason, ts) VALUES(?,?,?,?,?)",
                           iid, who, target - cur, "admin", self.mind.now())
        bond = self.mind.bond(conv)
        log_rows = self.store.all("SELECT delta, reason, ts FROM bond_log WHERE instance_id=? AND user_id=? "
                                  "ORDER BY id DESC LIMIT 12", iid, who)
        lines = [f"отношение: {bond:.1f} («{self.mind.char.stage(bond).get('name', '')}»)"]
        lines += [f"{self.mind.clock.local(r['ts']):%d.%m %H:%M} {r['delta']:+.1f} {r['reason']}" for r in log_rows]
        await self.say(m, "\n".join(lines))

    async def cmd_reflect(self, m, uid, args):
        conv = self.conv_of(m, uid)
        self.mind.patch_conv(conv["id"], since_reflect=max(4, self.mind.conv_state(conv["id"]).get("since_reflect", 0)))
        await self.mind.memory.reflect(conv["id"])
        st = self.mind.conv_state(conv["id"])
        await self.say(m, "сводка:\n" + (st.get("summary") or "—"))

    async def cmd_panel(self, m, uid, args):
        url = self.mind.panel.url if self.mind.panel else ""
        if m.platform != "telegram" or m.chat_kind != "dm":
            await self.say(m, "пульт открывается в личке с ботом в Telegram: /panel")
            return
        if not config.PANEL_TG:
            await self.say(m, f"пульт в Telegram выключен — открывай на самом ПК: http://127.0.0.1:{config.PANEL_PORT} "
                              "(включить: PANEL_TG=1 в .env)")
            return
        if not url:
            await self.say(m, "наружу пульт пока не открыт (нет cloudflared или туннель ещё поднимается). "
                              f"На самом ПК: http://127.0.0.1:{config.PANEL_PORT}")
            return
        plat = self.mind.platforms["telegram"]
        await plat.send(m.chat_id, "пульт:", markup={"inline_keyboard": [[{"text": "Открыть пульт",
                                                                          "web_app": {"url": url + "/"}}]]})

    async def cmd_fast(self, m, uid, args):
        on = not self.mind.fast
        self.store.set_setting("fast", "1" if on else "0")
        await self.say(m, "режим отладки: без пауз и сна" if on else "обычный режим: паузы и сон как у неё")

    async def cmd_diary(self, m, uid, args):
        conv = self.conv_of(m, uid)
        rows = self.store.all("SELECT day, kind, text FROM diary WHERE instance_id=? ORDER BY id DESC LIMIT 8",
                              conv["instance_id"])
        tags = {"note": " · заметка", "episode": " · итог"}
        await self.say(m, "\n\n".join(f"[{r['day']}{tags.get(r['kind'], '')}] {r['text']}"
                                      for r in reversed(rows)) or "пусто")

    async def cmd_audit(self, m, uid, args):
        from .audit import Audit
        conv = self.conv_of(m, uid)
        days = int(args) if args.strip().isdigit() else 7
        a = Audit(self.mind)
        rep = a.run(conv["instance_id"], since=self.mind.now() - min(max(days, 1), 8) * 86400)
        await self.say(m, a.text(rep))

    async def cmd_mind(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        if cog is None:
            await self.say(m, "когнитивный модуль выключен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        snap = cog.snapshot(iid)
        cnt = snap["counters"]
        toggles = snap.get("toggles") or {}
        on_list = [lbl for key, lbl in _TOGGLE_SHORT if toggles.get(key)]
        lines = [
            f"Разум: {'вкл' if snap.get('enabled') else 'выкл'} ({', '.join(on_list) or 'всё выкл'})",
            f"мыслей/ч: {cnt['thoughts_hour']}/{cnt['max_thoughts_hour']} (за день {cnt['thoughts_today']}), "
            f"целей: {cnt['active_goals']}, убеждений: {cnt['active_beliefs']}, "
            f"ошибок ожидания: {cnt['unresolved_errors']}, поисков: {cnt['searches_today']}/{cnt['max_search_day']}",
        ]
        ws = snap.get("workspace") or []
        if ws:
            lines.append("рабочая память:")
            for it in ws[:5]:
                lines.append(f"  [{it['slot']}] {it['content'][:140]} ({it.get('effective_salience', it['salience']):.2f})")
        actives = [g for g in (snap.get("goals") or []) if g.get("status") == "active"]
        if actives:
            lines.append("активные цели:")
            for g in actives[:5]:
                pct = int(round(float(g.get("progress") or 0) * 100))
                lines.append(f"  #{g['id']} [{g['domain']}] {g['title']} ({pct}%, p={g['priority']})")
        bg_th = [t for t in (snap.get("thoughts") or []) if t.get("kind") == "bg"]
        if bg_th:
            lines.append("последние мысли:")
            for th in bg_th[:2]:
                hm = f"{self.mind.clock.local(th['ts']):%H:%M}"
                lines.append(f"  [{hm}] {th['text'][:160]}")
        bels = [b for b in (snap.get("beliefs") or []) if b.get("status") == "active"]
        if bels:
            lines.append("убеждения:")
            for b in bels[:3]:
                lines.append(f"  [{b['domain']} · {b['confidence']:.2f}] {b['rule'][:140]}")
        await self.say(m, "\n".join(lines))

    async def cmd_goals(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        if cog is None:
            await self.say(m, "когнитивный модуль выключен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        gm = cog.goals
        raw = args.strip()
        if raw:
            parts = raw.split(maxsplit=1)
            op = parts[0].lower()
            rest = parts[1].strip() if len(parts) > 1 else ""
            if op == "add":
                if not rest:
                    await self.say(m, "использование: /goals add <текст цели>")
                    return
                gid = gm.add(iid, rest, domain="life", priority=3)
                await self.say(m, f"цель #{gid} добавлена: {rest}" if gid else "не удалось добавить цель")
                return
            if op in ("done", "pause", "active", "resume", "abandoned"):
                try:
                    gid = int(rest.lstrip("#"))
                except ValueError:
                    await self.say(m, f"использование: /goals {op} <id>")
                    return
                status = {"pause": "paused", "resume": "active"}.get(op, op)
                ok = gm.set_status(iid, gid, status)
                await self.say(m, f"цель #{gid} → {status}" if ok else f"цель #{gid} не найдена")
                return
        rows = gm.list_all(iid, limit=15)
        if not rows:
            await self.say(m, "целей пока нет\nдобавить: /goals add <текст>")
            return
        lines = []
        for g in rows:
            pct = int(round(float(g.get("progress") or 0) * 100))
            why = f" — {g['why'][:80]}" if g.get("why") else ""
            lines.append(f"#{g['id']} [{g['status']} · {g['domain']} · {pct}% · p={g['priority']}] {g['title']}{why}")
        await self.say(m, "\n".join(lines))

    async def cmd_beliefs(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        if cog is None:
            await self.say(m, "когнитивный модуль выключен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        domain = args.strip().lower() or None
        rows = cog.beliefs.list_all(iid, domain=domain, include_inactive=False, limit=20)
        if not rows:
            await self.say(m, f"убеждений в домене «{domain}» нет" if domain else "убеждений пока нет")
            return
        lines = [
            f"#{b['id']} [{b['domain']} · {b['confidence']:.2f} · ×{b.get('evidence', 1)}] {b['rule']}"
            for b in rows
        ]
        await self.say(m, "\n".join(lines))

    async def cmd_think(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        if cog is None:
            await self.say(m, "когнитивный модуль выключен")
            return
        conv = self.conv_of(m, uid)
        res = await cog.think_once(conv["instance_id"], trigger="manual", force=True)
        if not res:
            await self.say(m, "не удалось сгенерировать мысль (модель не ответила или повтор)")
            return
        extra = " · готова поделиться" if res.get("shared") == 0 else ""
        await self.say(m, f"💭 {res['text']}\n(важность {res['salience']:.2f}{extra})")

    async def cmd_recall(self, m, uid, args):
        q = args.strip()
        if not q:
            await self.say(m, "использование: /recall <запрос>")
            return
        rec = getattr(self.mind, "recall", None)
        if rec is None:
            await self.say(m, "поиск по памяти недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        q_vec = None
        if callable(getattr(rec, "embed_query", None)):
            try:
                q_vec = await rec.embed_query(q)
            except Exception:
                q_vec = None
        res = rec.search_explained(iid, q, limit=5, q_vec=q_vec)
        diag = res.get("diagnostics") or {}
        mode_s = diag.get("embed_model") or ("FTS5" if diag.get("fts_enabled") else "LIKE")
        lines = [f"Поиск «{q}» · {diag.get('mode', '?')} ({mode_s}, векторы {diag.get('vec_indexed', 0)}/{diag.get('vec_total', 0)})"]
        sections = (
            ("факты", res.get("facts") or [], "text"),
            ("убеждения", res.get("beliefs") or [], "rule"),
            ("мысли", res.get("thoughts") or [], "text"),
            ("события", res.get("events") or [], "text"),
            ("дневник", res.get("diary") or [], "text"),
            ("сообщения", res.get("messages") or [], "content"),
        )
        any_hit = False
        for title, rows, col in sections:
            if not rows:
                continue
            any_hit = True
            lines.append(f"{title}:")
            for r in rows[:4]:
                via = r.get("via", "")
                txt = str(r.get(col) or "").replace("\n", " ")[:140]
                lines.append(f"  [{via}] {txt}")
        if not any_hit:
            lines.append("ничего не нашлось")
        await self.say(m, "\n".join(lines))
