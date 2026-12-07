"""Служебные команды. В Telegram — «/команда», в Discord — «/команда» или «!команда».

Всем, кому можно писать ей: /start, /link.
Админам (TG_ADMIN_IDS, DISCORD_ADMIN_IDS): остальное.
"""
import logging
import re
from datetime import timedelta

from . import config, prompts
from .cognition.contracts import is_agi_enabled
from .llm import ROLES
from .textutil import human_gap

log = logging.getLogger("commands")

HELP = """/status — что с ней, отношение, модели
/life — журнал жизни и каркас дня
/mind — сводка «Разума»: рабочая память, цели, убеждения, тумблеры
/goals [add <текст>|done <id>|pause <id>] — список и управление целями
/beliefs [домен] — усвоенные убеждения и уроки
/learn [тема] — граф понятий (SM-2, пробелы) или учебная сессия по теме
/skills [домен] — библиотека процедурных навыков и их надёжность
/tom — модель собеседника (настрой, потребности, стиль общения)
/hypotheses — открытые, подтверждённые и опровергнутые гипотезы
/calc <код/выражение> — точный расчёт в безопасной Python-песочнице
/chapters — автобиографические главы жизни и динамические интересы
/projects — творческие мини-проекты и черновики
/claims [статус] — проверенные и спорные утверждения (фактчекинг)
/social — социальный граф и профиль групповых чатов
/diag — самодиагностика (аудит, сбои LLM, проблемные модели, бюджет)
/research <тема> — глубокое многошаговое исследование темы (или список сессий)
/ingest <url или текст> — усвоить ссылку или текст в SM-2 и поиск по памяти
/calendar [add <дата/ритм> <текст>] — проспективные ритмы, планы и памятные даты
/style [calibrate|rollback] — самокалибровка стиля, параметры, история и откат
/vault [export|import|sync] — двусторонняя синхронизация с Obsidian/Markdown-хранилищем
/tools [on|off <имя>] — реестр инструментов, права доступа и статистика вызовов
/bus — недавние цепочки реакций шины когнитивных событий
/screen [on|off|status|<вопрос>] — зрение рабочего стола (по умолчанию выкл) или взглянуть на экран
/bench [quick|agi] [модель1,модель2] — сводка AGI-бенчмарков моделей и команда запуска (/benchmark)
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
/mc_chat [on|off|status] — чат и события Minecraft → в разум (вкл/выкл)
/link — связать аккаунты (Telegram ↔ Discord ↔ Minecraft)"""

_TOGGLE_SHORT = (
    ("agi.bg_thoughts", "мысли"),
    ("agi.goals", "цели"),
    ("agi.embeddings", "векторы"),
    ("agi.metacog", "метакогниция"),
    ("agi.mc_autonomy", "mc"),
    ("agi.learning", "учёба"),
    ("agi.skills", "навыки"),
    ("agi.tom", "tom"),
    ("agi.reasoning", "гипотезы"),
    ("agi.counterfactual", "симулятор"),
    ("agi.affect", "аффект"),
    ("agi.narrative", "главы"),
    ("agi.epistemic", "фактчек"),
    ("agi.creative", "творчество"),
    ("agi.sandbox", "песочница"),
    ("agi.social_graph", "соцграф"),
    ("agi.auto_budget", "автобюджет"),
    ("agi.event_bus", "шина"),
    ("agi.system2", "system2"),
    ("agi.deep_research", "исследования"),
    ("agi.prospective", "ритмы"),
    ("agi.calibration", "стиль"),
    ("agi.ingestion", "документы"),
    ("agi.vault", "vault"),
    ("agi.tools", "инструменты"),
    ("agi.desktop_vision", "экран"),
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
        ls = snap.get("learning_stats") or {}
        if ls or "skills" in snap or "hypotheses" in snap:
            avg_m = int(round(float(ls.get("avg_mastery") or 0.0) * 100))
            act_sk = sum(1 for s in (snap.get("skills") or []) if s.get("status") == "active")
            open_h = sum(1 for h in (snap.get("hypotheses") or []) if h.get("status") == "open")
            lines.append(
                f"учёба и навыки: понятий {ls.get('total', 0)} (ср. {avg_m}%, к повтору {ls.get('due', 0)}, "
                f"пробелов {ls.get('with_gaps', 0)}, сессий {ls.get('studied_today', 0)}/{cnt.get('max_study_day', 3)}), "
                f"навыков {act_sk}, гипотез {open_h}"
            )
        if "budget_scale" in snap or "creative_projects" in snap:
            b_scale = float(snap.get("budget_scale", 1.0))
            disp_n = cnt.get("disputed_claims", 0)
            lines.append(
                f"расширенная когниция: глав {cnt.get('chapters', 0)}, интересов {cnt.get('interests', 0)}, "
                f"аффектов {cnt.get('affective_tags', 0)}, утверждений {cnt.get('epistemic_claims', 0)}"
                f"{f' (спорных {disp_n})' if disp_n else ''}, "
                f"проектов {cnt.get('active_creative', 0)}/{cnt.get('creative_projects', 0)} "
                f"(шагов {cnt.get('creative_today', 0)}/{cnt.get('max_creative_day', 2)}), "
                f"соц. связей {cnt.get('social_edges', 0)}, бюджет {b_scale:.2f}"
            )
        if "event_bus" in snap or "tools" in snap:
            lines.append(
                f"глубокая когниция: событий шины {cnt.get('events_total', 0)}, "
                f"исследований {cnt.get('research_sessions', 0)} (сегодня {cnt.get('research_today', 0)}/{cnt.get('max_research_day', 2)}), "
                f"ритмов/дат {cnt.get('active_prospective', 0)}, стиль v{cnt.get('calibration_version', 0)}, "
                f"документов {cnt.get('ingested_docs', 0)}, vault {cnt.get('vault_tracked', 0)}, "
                f"инструментов {cnt.get('tools_enabled', 0)}/{cnt.get('tools_total', 0)}"
            )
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

    async def cmd_learn(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        learning = getattr(cog, "learning", None) if cog is not None else None
        if learning is None:
            await self.say(m, "модуль самообучения недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        now = self.mind.now()
        topic = args.strip()
        if topic:
            res = await learning.study_step(iid, self.mind, now=now, topic=topic, force=True)
            if not res:
                await self.say(m, f"не удалось провести учебную сессию по теме «{topic}»")
                return
            pct = int(round(float(res.get("mastery") or 0.0) * 100))
            lines = [
                f"📚 Учёба [{res.get('mode', 'study')}]: {res['name']} — владение {pct}% (качество {res.get('quality', '?')}/5)",
            ]
            if res.get("workspace_note"):
                lines.append(res["workspace_note"])
            row = self.store.one(
                "SELECT summary FROM concepts WHERE id=? AND instance_id=?",
                res["concept_id"], iid,
            )
            if row and row.get("summary"):
                lines.append(f"понимание: {row['summary'][:300]}")
            if res.get("closed_gaps"):
                lines.append(f"закрыто пробелов: {res['closed_gaps']}")
            open_gaps = res.get("open_gaps") or []
            if open_gaps:
                lines.append("открытые пробелы: " + "; ".join(open_gaps[:4]))
            extras = []
            if res.get("links_added"):
                extras.append(f"связей +{res['links_added']}")
            if res.get("hypothesis_id"):
                extras.append(f"гипотеза #{res['hypothesis_id']}")
            if res.get("searched"):
                extras.append("с поиском")
            if extras:
                lines.append("дополнительно: " + ", ".join(extras))
            await self.say(m, "\n".join(lines))
            return

        st = learning.stats(iid, now=now)
        concepts = learning.list_all(iid, limit=12, now=now)
        due = learning.due_for_review(iid, now=now, limit=5)
        gapped = learning.with_gaps(iid, limit=5, now=now)
        if not concepts:
            await self.say(m, "понятий пока нет\nизучить тему: /learn <тема>")
            return
        avg_pct = int(round(float(st.get("avg_mastery") or 0.0) * 100))
        lines = [
            f"Понятий: {st['total']} · ср. владение {avg_pct}% · к повтору: {st['due']} · "
            f"с пробелами: {st['with_gaps']} · связей: {st['links']} · сессий сегодня: {st['studied_today']}",
            "топ понятий:",
        ]
        for c in concepts[:10]:
            pct = int(round(float(c.get("effective_mastery", c.get("mastery", 0))) * 100))
            due_s = " [повтор]" if (c.get("next_review") is not None and float(c["next_review"]) <= now) else ""
            gap_s = f" · пробел: {c['gaps'][0][:50]}" if c.get("gaps") else ""
            lines.append(f"  #{c['id']} [{c['domain']}] {c['name']} — {pct}%{due_s}{gap_s}")
        if due:
            lines.append("к повтору по SM-2: " + ", ".join(d["name"] for d in due[:5]))
        if gapped:
            gap_items = [f"{g['name']}: {g['gaps'][0][:60]}" for g in gapped[:4] if g.get("gaps")]
            if gap_items:
                lines.append("открытые пробелы:\n  " + "\n  ".join(gap_items))
        await self.say(m, "\n".join(lines))

    async def cmd_skills(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        sk_lib = getattr(cog, "skills", None) if cog is not None else None
        if sk_lib is None:
            await self.say(m, "библиотека навыков недоступна")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        domain = args.strip().lower() or None
        rows = sk_lib.list_all(iid, domain=domain, limit=25)
        active = [s for s in rows if s.get("status") == "active"]
        if not active:
            await self.say(m, f"активных навыков в домене «{domain}» нет" if domain else "активных навыков пока нет")
            return
        lines = [f"Навыки ({domain or 'все домены'}): {len(active)} акт."]
        for s in active[:15]:
            pct = int(round(float(s.get("mastery") or 0.0) * 100))
            ok_c = int(s.get("success_count") or 0)
            fail_c = int(s.get("fail_count") or 0)
            lines.append(
                f"#{s['id']} [{s['domain']}] {s['name']} (v{s.get('version', 1)} · {pct}% · {ok_c}/{fail_c} ок/сбоев)"
            )
        await self.say(m, "\n".join(lines))

    async def cmd_tom(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        tom = getattr(cog, "tom", None) if cog is not None else None
        if tom is None:
            await self.say(m, "модуль Theory of Mind недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        target_uid = (
            conv["user_id"]
            if (conv["kind"] == "dm" and conv.get("user_id"))
            else (self.ident.owner_id() or uid)
        )
        model = tom.get(iid, target_uid, now=self.mind.now())
        who_name = self.ident.name(target_uid) or f"id={target_uid}"
        conf_pct = int(round(float(model.get("mood_confidence") or 0.0) * 100))
        style = model.get("comm_style") or {}
        lines = [
            f"Модель собеседника ({who_name}):",
            f"настрой: {model.get('inferred_mood', 'neutral')} (уверенность {conf_pct}%)",
        ]
        if model.get("current_needs"):
            lines.append(f"потребности: {model['current_needs']}")
        style_parts = []
        if style.get("msg_count"):
            style_parts.append(f"сообщений {style['msg_count']}, ср. длина {style.get('avg_len', 0)}")
        if style.get("prefers_short"):
            style_parts.append("предпочитает коротко")
        if style.get("humor_rate"):
            style_parts.append(f"юмор {int(round(float(style['humor_rate']) * 100))}%")
        if style.get("emoji_rate"):
            style_parts.append(f"эмодзи {int(round(float(style['emoji_rate']) * 100))}%")
        if style.get("question_rate"):
            style_parts.append(f"вопросы {int(round(float(style['question_rate']) * 100))}%")
        notes = style.get("style_notes") or []
        if notes:
            style_parts.append("заметки: " + "; ".join(str(x) for x in notes[-3:]))
        lines.append("стиль: " + (", ".join(style_parts) if style_parts else "пока мало данных"))
        if model.get("shared_context"):
            lines.append("общее: " + "; ".join(model["shared_context"][:5]))
        if model.get("trust_notes"):
            lines.append(f"доверие: {model['trust_notes']}")
        await self.say(m, "\n".join(lines))

    async def cmd_hypotheses(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        reas = getattr(cog, "reasoning", None) if cog is not None else None
        if reas is None:
            await self.say(m, "модуль гипотез недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        st_arg = args.strip().lower() or None
        rows = reas.list_all(iid, status=st_arg, limit=25)
        if st_arg is None:
            rows = [h for h in rows if h.get("status") in ("open", "confirmed", "refuted")]
        if not rows:
            await self.say(m, f"гипотез со статусом «{st_arg}» нет" if st_arg else "гипотез пока нет")
            return
        lines = [f"Гипотезы ({len(rows)}):"]
        for h in rows[:15]:
            pct = int(round(float(h.get("confidence") or 0.5) * 100))
            ev_for = int(h.get("evidence_for") or 0)
            ev_ag = int(h.get("evidence_against") or 0)
            pred = f" → {h['prediction'][:80]}" if h.get("prediction") else ""
            lines.append(
                f"#{h['id']} [{h['status']} · {h['domain']} · {pct}% · +{ev_for}/-{ev_ag}] {h['statement'][:140]}{pred}"
            )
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

    async def cmd_calc(self, m, uid, args):
        code = args.strip()
        if not code:
            await self.say(m, "использование: /calc <выражение или код Python>")
            return
        cog = getattr(self.mind, "cognition", None)
        sb = getattr(cog, "sandbox", None) if cog is not None else None
        if sb is None:
            await self.say(m, "песочница расчётов недоступна")
            return
        if not is_agi_enabled(self.store, "agi.sandbox"):
            await self.say(m, "песочница расчётов выключена (agi.sandbox=0)")
            return
        res = sb.run(code)
        if res.get("ok"):
            lines = [f"🧮 Результат: {res.get('result') or '(пусто)'}"]
            if res.get("output") and res["output"] != res.get("result"):
                lines.append(f"вывод:\n{res['output'][:1500]}")
            lines.append(f"(шагов AST: {res.get('steps', 0)})")
            await self.say(m, "\n".join(lines))
        else:
            err_lines = [f"🧮 Ошибка: {res.get('error') or 'не удалось выполнить'}"]
            if res.get("output"):
                err_lines.append(f"вывод до ошибки:\n{res['output'][:800]}")
            await self.say(m, "\n".join(err_lines))

    async def cmd_chapters(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        narr = getattr(cog, "narrative", None) if cog is not None else None
        if narr is None:
            await self.say(m, "модуль глав жизни и интересов недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        now = self.mind.now()
        chaps = narr.list_chapters(iid, limit=8)
        ints = narr.top_interests(iid, limit=10, now=now)
        if not chaps and not ints:
            await self.say(m, "глав жизни и интересов пока нет")
            return
        lines = []
        if chaps:
            lines.append(f"Главы жизни ({len(chaps)}):")
            for ch in chaps:
                ps = self.mind.clock.local(ch["period_start"]).strftime("%d.%m") if ch.get("period_start") else "?"
                pe = self.mind.clock.local(ch["period_end"]).strftime("%d.%m") if ch.get("period_end") else "?"
                themes = ", ".join((ch.get("themes") or [])[:4])
                th_s = f" · темы: {themes}" if themes else ""
                lines.append(f"#{ch['id']} «{ch['title']}» ({ps}–{pe}, настрой {ch.get('mood_avg', 0.0):+.2f}){th_s}")
                lines.append(f"  {str(ch.get('summary') or '')[:220]}")
                if ch.get("growth_notes"):
                    lines.append(f"  рост: {str(ch['growth_notes'])[:160]}")
        else:
            lines.append("Главы жизни: пока нет")
        if ints:
            lines.append(f"Интересы ({len(ints)}):")
            for it in ints:
                pct = int(round(float(it.get("effective_weight", it.get("weight", 0.0))) * 100))
                lines.append(f"  - {it['topic']} ({pct}%, {it.get('origin', 'chat')})")
        await self.say(m, "\n".join(lines))

    async def cmd_projects(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        cr = getattr(cog, "creative", None) if cog is not None else None
        if cr is None:
            await self.say(m, "модуль творческих проектов недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        st_arg = args.strip().lower() or None
        rows = cr.list_all(iid, status=st_arg, limit=15)
        if not rows:
            await self.say(m, f"творческих проектов со статусом «{st_arg}» нет" if st_arg else "творческих проектов пока нет")
            return
        lines = [f"Творческие проекты ({len(rows)}):"]
        for p in rows[:12]:
            steps = p.get("steps") or []
            done_n = sum(1 for s in steps if isinstance(s, dict) and s.get("done"))
            prog = f"{done_n}/{len(steps)} шагов" if steps else "без плана"
            lines.append(f"#{p['id']} [{p['status']} · {p['kind']} · {prog}] «{p['title']}»")
            art = " ".join(str(p.get("artifact") or "").split())
            if art:
                lines.append(f"  черновик: {art[:180]}{'…' if len(art) > 180 else ''}")
        await self.say(m, "\n".join(lines))

    async def cmd_claims(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        ep = getattr(cog, "epistemic", None) if cog is not None else None
        if ep is None:
            await self.say(m, "модуль эпистемической проверки недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        st_arg = args.strip().lower() or None
        rows = ep.list_all(iid, status=st_arg, limit=20)
        if not rows:
            await self.say(m, f"утверждений со статусом «{st_arg}» нет" if st_arg else "утверждений пока нет")
            return
        disputed_n = sum(1 for c in rows if c.get("status") == "disputed")
        header = f"Утверждения ({len(rows)}" + (f", спорных: {disputed_n}" if disputed_n else "") + "):"
        lines = [header]
        for c in rows[:15]:
            pct = int(round(float(c.get("reliability") or 0.0) * 100))
            st_lbl = str(c.get("status") or "unverified")
            mark = "⚠️ " if st_lbl == "disputed" else ("❌ " if st_lbl == "refuted" else ("✅ " if st_lbl == "verified" else "• "))
            lines.append(f"{mark}#{c['id']} [{st_lbl} · {pct}% · {c.get('source_kind', '?')}] {str(c.get('claim') or '')[:150]}")
            if c.get("conflict_with"):
                lines.append(f"   конфликт: {str(c['conflict_with'])[:160]}")
            elif c.get("evidence"):
                lines.append(f"   основание: {str(c['evidence'])[:160]}")
        await self.say(m, "\n".join(lines))

    async def cmd_social(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        soc = getattr(cog, "social", None) if cog is not None else None
        if soc is None:
            await self.say(m, "модуль социального графа недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        snap = soc.snapshot(iid, conv_id=conv["id"] if conv["kind"] == "group" else None)
        edges = snap.get("edges") or []
        profiles = snap.get("profiles") or []
        if not edges and not profiles:
            await self.say(m, "данных социального графа групп пока нет")
            return
        lines = ["Социальный граф групп:"]
        for prof in profiles[:5]:
            vibe = prof.get("vibe") or "—"
            lines.append(f"Группа #{prof['conv_id']} · атмосфера: {vibe}")
            experts = prof.get("experts") or {}
            if experts:
                ex_s = ", ".join(
                    f"{dom}: {info.get('name') if isinstance(info, dict) else info}"
                    for dom, info in list(experts.items())[:5]
                )
                lines.append(f"  знатоки: {ex_s}")
            memes = prof.get("memes") or []
            if memes:
                lines.append("  словечки/мемы: " + ", ".join(str(x) for x in memes[-6:]))
        if edges:
            lines.append(f"Связи ({len(edges)}):")
            for e in edges[:15]:
                note = f" ({e['notes']})" if e.get("notes") else ""
                lines.append(
                    f"  #{e['conv_id']} {e['user_a_name']} ↔ {e['user_b_name']}: "
                    f"{e['relation']}, aff={float(e.get('affinity') or 0.5):.2f}, ×{e.get('interactions', 0)}{note}"
                )
        await self.say(m, "\n".join(lines))

    async def cmd_diag(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        diag = getattr(cog, "diagnostics", None) if cog is not None else None
        if diag is None:
            await self.say(m, "модуль самодиагностики недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        now = self.mind.now()
        rep = diag.run_daily(iid, self.mind, now=now)
        scale = diag.current_budget_scale(iid)
        tl = diag.timeline(iid, days=7)
        fail_pct = int(round(float(rep.get("llm_fail_rate") or 0.0) * 100))
        sk_pct = int(round(float(rep.get("skill_success_rate") or 0.0) * 100))
        probs = rep.get("problem_models") or []
        lines = [
            f"Диагностика ({rep.get('day', '—')}):",
            f"аудит (24ч): ошибок {rep.get('audit_errors', 0)}, странностей {rep.get('audit_oddities', 0)}",
            f"LLM (24ч): вызовов {rep.get('llm_calls', 0)}, сбои {fail_pct}%",
            f"ошибок ожидания: {rep.get('pred_errors', 0)} · навыки: {sk_pct}% · "
            f"настроение: v={float(rep.get('avg_mood_v') or 0.0):+.2f}, a={float(rep.get('avg_mood_a') or 0.3):.2f}",
            f"бюджет фона (budget_scale): {scale:.2f}",
            "проблемные модели: " + (", ".join(probs) if probs else "нет"),
        ]
        if len(tl) > 1:
            hist_s = ", ".join(f"{r['day'][-5:]}:{float(r.get('budget_scale', 1.0)):.2f}" for r in tl[-5:])
            lines.append(f"история ({len(tl)} дн.): {hist_s}")
        await self.say(m, "\n".join(lines))

    async def cmd_research(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        dr = getattr(cog, "research", None) if cog is not None else None
        if dr is None:
            await self.say(m, "модуль глубоких исследований недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        topic = args.strip()
        if not topic:
            sessions = dr.list_sessions(iid, limit=10)
            if not sessions:
                await self.say(m, "исследований пока нет\nзапустить: /research <тема>")
                return
            lines = [f"Глубокие исследования ({len(sessions)}):"]
            for s in sessions[:8]:
                c_n = len(s.get("concepts_created") or [])
                lines.append(f"#{s['id']} [{s['status']} · {s.get('hops', 0)} шагов · понятий {c_n}] {s['topic'][:90]}")
                if s.get("summary"):
                    lines.append(f"  {str(s['summary'])[:180]}")
            await self.say(m, "\n".join(lines))
            return

        res = await dr.investigate(iid, self.mind, topic, force=True)
        if not res:
            await self.say(m, f"не удалось провести исследование по теме «{topic}»")
            return
        concepts = res.get("concepts_created") or []
        gaps = res.get("gaps_left") or []
        lines = [
            f"🔎 Исследование #{res['id']}: {res['topic']}",
            f"шагов: {res.get('hops', 0)} · понятий: {len(concepts)} · фактов: {res.get('claims_created', 0)}",
        ]
        if concepts:
            lines.append("понятия: " + ", ".join(str(c) for c in concepts[:8]))
        if res.get("summary"):
            lines.append("итог: " + str(res["summary"])[:1200])
        if gaps:
            lines.append("открытые вопросы: " + "; ".join(str(g) for g in gaps[:4]))
        await self.say(m, "\n".join(lines))

    async def cmd_ingest(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        ing = getattr(cog, "ingestion", None) if cog is not None else None
        if ing is None:
            await self.say(m, "модуль усвоения документов недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        raw = args.strip()
        if not raw:
            docs = ing.list_docs(iid, limit=10)
            if not docs:
                await self.say(m, "усвоенных документов пока нет\nиспользование: /ingest <url или текст>")
                return
            lines = [f"Усвоенные документы ({len(docs)}):"]
            for d in docs[:10]:
                cn = len(d.get("concepts_extracted") or [])
                lines.append(f"#{d['id']} [{d.get('source_type', '?')} · {d.get('chunks_count', 0)} ч. · понятий {cn}] {d.get('title', 'Документ')[:90]}")
            await self.say(m, "\n".join(lines))
            return

        now = self.mind.now()
        if re.match(r"^https?://\S+$", raw, re.I):
            res = await ing.ingest_url(iid, raw, mind=self.mind, now=now)
        else:
            res = await ing.ingest_text(iid, raw, source_type="text", source_ref="cmd", mind=self.mind, now=now)
        if not res.get("ok"):
            await self.say(m, f"не удалось усвоить материал: {res.get('error') or 'ошибка'}")
            return
        concepts = res.get("concepts_extracted") or []
        dup_s = " (уже в памяти, дубликат)" if res.get("dedup") else ""
        lines = [
            f"📥 Усвоено #{res.get('id', 0)}{dup_s}: {res.get('title', 'Документ')}",
            f"тип: {res.get('source_type', '?')} · фрагментов: {res.get('chunks_count', 0)} · понятий: {len(concepts)}",
        ]
        if concepts:
            lines.append("понятия: " + ", ".join(str(c) for c in concepts[:8]))
        if res.get("summary"):
            lines.append("суть: " + str(res["summary"])[:700])
        await self.say(m, "\n".join(lines))

    async def cmd_calendar(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        prosp = getattr(cog, "prospective", None) if cog is not None else None
        if prosp is None:
            await self.say(m, "модуль проспективной памяти недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        now = self.mind.now()
        raw = args.strip()
        if raw.lower().startswith("add ") or raw.lower() == "add":
            rest = raw[3:].strip()
            parts = rest.split(maxsplit=1)
            if len(parts) < 2:
                await self.say(m, "использование: /calendar add <суббота|завтра|ДД.ММ|YYYY-MM-DD|Nд|ЧЧ-ЧЧ|ЧЧ:ММ> <текст>")
                return
            spec, title = parts[0].strip(), parts[1].strip()
            if spec.lower() in ("в", "во") and " " in title:
                spec, title = title.split(maxsplit=1)
                spec, title = spec.strip(), title.strip()
            _WEEKDAYS_RU = {
                "понедельник": 0, "пн": 0,
                "вторник": 1, "вт": 1,
                "среда": 2, "среду": 2, "ср": 2,
                "четверг": 3, "чт": 3,
                "пятница": 4, "пятницу": 4, "пт": 4,
                "суббота": 5, "субботу": 5, "сб": 5,
                "воскресенье": 6, "вс": 6,
            }
            kind = "reminder"
            sched = {}
            spec_low = spec.lower().rstrip(",.:;")
            m_dm = re.fullmatch(r"(\d{1,2})\.(\d{1,2})", spec)
            m_ymd = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", spec)
            m_days = re.fullmatch(r"(\d+)[dд]", spec, re.I)
            m_win = re.fullmatch(r"(\d{1,2})[-–](\d{1,2})", spec)
            m_hm = re.fullmatch(r"(\d{1,2}):(\d{2})", spec)
            try:
                if spec_low in _WEEKDAYS_RU:
                    kind = "recurring_plan"
                    sched = {"weekdays": [_WEEKDAYS_RU[spec_low]], "hour_start": 10, "hour_end": 20, "minute": 0}
                    title = title or rest
                elif spec_low in ("завтра", "послезавтра"):
                    kind = "reminder"
                    offset_d = 1 if spec_low == "завтра" else 2
                    target_dt = (self.mind.clock.local(now) + timedelta(days=offset_d)).replace(
                        hour=10, minute=0, second=0, microsecond=0
                    )
                    sched = {"due_ts": target_dt.timestamp()}
                    title = title or rest
                elif m_dm:
                    kind = "anniversary"
                    sched = {"day": int(m_dm.group(1)), "month": int(m_dm.group(2)), "hour": 10, "minute": 0}
                elif m_ymd:
                    kind = "anniversary"
                    sched = {
                        "origin_year": int(m_ymd.group(1)),
                        "month": int(m_ymd.group(2)),
                        "day": int(m_ymd.group(3)),
                        "hour": 10,
                        "minute": 0,
                    }
                elif m_days:
                    kind = "recurring_plan"
                    sched = {"interval_days": max(1, int(m_days.group(1))), "hour": 10, "minute": 0}
                elif m_win:
                    kind = "rhythm"
                    hs, he = int(m_win.group(1)), int(m_win.group(2))
                    sched = {"weekdays": [0, 1, 2, 3, 4, 5, 6], "hour_start": hs, "hour_end": he, "mode": "active"}
                elif m_hm:
                    kind = "recurring_plan"
                    hh, mm = int(m_hm.group(1)), int(m_hm.group(2))
                    sched = {"weekdays": [0, 1, 2, 3, 4, 5, 6], "hour_start": hh, "hour_end": min(24, hh + 1), "minute": mm}
                else:
                    kind = "reminder"
                    title = rest
                    sched = {"due_ts": now + 86400.0}
                item_id = prosp.upsert(
                    iid,
                    title,
                    kind=kind,
                    schedule=sched,
                    user_id=conv["user_id"] if conv["kind"] == "dm" else None,
                    confidence=0.9,
                    source="admin",
                    now=now,
                )
            except ValueError as e:
                await self.say(m, f"неверное расписание: {e}")
                return
            await self.say(m, f"📅 Добавлено #{item_id} [{kind}]: {title}")
            return

        items = prosp.list_all(iid, include_inactive=False, limit=25)
        if not items:
            await self.say(m, "ритмов и памятных дат пока нет\nдобавить: /calendar add ДД.ММ <текст>")
            return
        lines = [f"Календарь и ритмы ({len(items)}):"]
        for it in items[:20]:
            pct = int(round(float(it.get("confidence") or 0.6) * 100))
            nd = it.get("next_due")
            due_s = f" · след. {self.mind.clock.local(nd):%d.%m %H:%M}" if nd else ""
            lines.append(f"#{it['id']} [{it['kind']} · {pct}%] {it['title']}{due_s}")
        await self.say(m, "\n".join(lines))

    async def cmd_style(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        cal = getattr(cog, "calibration", None) if cog is not None else None
        if cal is None:
            await self.say(m, "модуль самокалибровки стиля недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        parts = args.strip().split()
        op = parts[0].lower() if parts else ""

        def _fmt_params(p):
            return (
                f"verbosity={float(p.get('verbosity', 0)):+.2f}, humor={float(p.get('humor', 0.45)):.2f}, "
                f"analogy={float(p.get('analogy_depth', 0.5)):.2f}, curiosity={float(p.get('curiosity_rate', 1.0)):.2f}, "
                f"directness={float(p.get('directness', 0.5)):.2f}"
            )

        if op in ("calibrate", "калибровка", "run"):
            res = await cal.calibrate(iid, mind=self.mind, now=self.mind.now(), force=True)
            if not res:
                await self.say(m, "не удалось выполнить калибровку стиля")
                return
            lines = [
                f"🎛 Калибровка стиля v{res['version']}:",
                _fmt_params(res["params"]),
                f"изменения: {res.get('changelog') or '—'}",
            ]
            await self.say(m, "\n".join(lines))
            return

        if op in ("rollback", "откат"):
            target_v = None
            if len(parts) >= 2:
                try:
                    target_v = int(parts[1].lstrip("v#"))
                except ValueError:
                    await self.say(m, "использование: /style rollback [номер_версии]")
                    return
            res = cal.rollback(iid, version=target_v)
            if not res:
                await self.say(m, "некуда откатывать (предыдущая версия не найдена)")
                return
            lines = [
                f"↩️ Откат стиля к v{res['version']}:",
                _fmt_params(res["params"]),
                f"изменения: {res.get('changelog') or '—'}",
            ]
            await self.say(m, "\n".join(lines))
            return

        cur = cal.current(iid)
        hist = cal.history(iid, limit=6)
        lines = [
            f"Стиль общения (активна v{cur['version']}):",
            _fmt_params(cur["params"]),
            f"пояснение: {cur.get('changelog') or 'базовые параметры по умолчанию'}",
        ]
        if hist:
            lines.append("история версий:")
            for h in hist[:5]:
                mark = "★ " if h.get("active") else "  "
                lines.append(f"{mark}v{h['version']}: {str(h.get('changelog') or '—')[:120]}")
        lines.append("команды: /style calibrate · /style rollback [v]")
        await self.say(m, "\n".join(lines))

    async def cmd_vault(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        vault = getattr(cog, "vault", None) if cog is not None else None
        if vault is None:
            await self.say(m, "модуль Obsidian Vault недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        op = (args.strip().split()[0].lower() if args.strip() else "status")
        now = self.mind.now()
        if op == "export":
            res = vault.export_vault(iid, now=now)
            if not res.get("ok"):
                await self.say(m, f"Obsidian Vault выключен или недоступен ({res.get('dir', '')})")
                return
            await self.say(
                m,
                f"📤 Vault export: записано {res['exported']}, пропущено {res['skipped']}, "
                f"сохранено ручных правок {res.get('preserved', 0)}\nпапка: {res['dir']}",
            )
            return
        if op == "import":
            res = vault.import_vault(iid, now=now)
            if not res.get("ok"):
                await self.say(m, f"Obsidian Vault выключен или недоступен ({res.get('dir', '')})")
                return
            await self.say(
                m,
                f"📥 Vault import: импортировано {res['imported']}, пропущено {res['skipped']}\nпапка: {res['dir']}",
            )
            return
        if op == "sync":
            res = vault.sync(iid, now=now)
            if not res.get("ok"):
                await self.say(m, f"Obsidian Vault выключен или недоступен ({res.get('dir', '')})")
                return
            await self.say(
                m,
                f"🔄 Vault sync: импорт {res['imported']}, экспорт {res['exported']}, "
                f"пропущено {res['skipped']}\nпапка: {res['dir']}",
            )
            return
        st = vault.status(iid)
        lines = [
            f"Obsidian Vault: {'вкл' if st.get('enabled') else 'выкл'} · папка: {st.get('dir', '—')}",
            f"существует: {'да' if st.get('exists') else 'нет'} · отслеживается: {st.get('tracked_files', 0)} · "
            f"на диске: {st.get('disk_files', 0)} · изменено: {st.get('modified_on_disk', 0)}",
            "команды: /vault export · /vault import · /vault sync",
        ]
        await self.say(m, "\n".join(lines))

    async def cmd_tools(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        tools = getattr(cog, "tools", None) if cog is not None else None
        if tools is None:
            await self.say(m, "реестр инструментов недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        parts = args.strip().split()
        if len(parts) >= 2 and parts[0].lower() in ("on", "off", "вкл", "выкл"):
            enable = parts[0].lower() in ("on", "вкл")
            tname = parts[1].strip().lower()
            upd = tools.set_permission(iid, tname, enabled=enable)
            if not upd:
                await self.say(m, f"инструмент «{tname}» не найден")
                return
            await self.say(m, f"инструмент {tname}: {'вкл' if upd['enabled'] else 'выкл'}")
            return
        items = tools.list_tools(iid)
        if not items:
            await self.say(m, "инструменты не зарегистрированы")
            return
        enabled_all = is_agi_enabled(self.store, "agi.tools")
        lines = [f"Инструменты ({'вкл' if enabled_all else 'выкл'}, всего {len(items)}):"]
        for t in items:
            st_w = "вкл" if t.get("enabled") else "выкл"
            cfm = " · подтв." if t.get("require_confirm") else ""
            err_s = f" · err: {t['last_error'][:50]}" if t.get("last_error") else ""
            lines.append(
                f"• {t['name']} [{st_w}{cfm} · вызовов {t.get('calls_count', 0)}] — {t.get('description', '')[:70]}{err_s}"
            )
        lines.append("управление: /tools on <имя> · /tools off <имя>")
        await self.say(m, "\n".join(lines))

    async def cmd_bus(self, m, uid, args):
        cog = getattr(self.mind, "cognition", None)
        bus = getattr(cog, "event_bus", None) if cog is not None else None
        if bus is None:
            await self.say(m, "шина когнитивных событий недоступна")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        st = bus.stats(iid)
        events = bus.recent(iid, limit=12)
        lines = [
            f"Шина событий ({'вкл' if is_agi_enabled(self.store, 'agi.event_bus') else 'выкл'}): "
            f"всего {st.get('total', 0)} · подписчиков {st.get('subscribers_count', 0)}",
        ]
        by_type = st.get("by_type") or {}
        if by_type:
            lines.append("по типам: " + ", ".join(f"{k}={v}" for k, v in list(by_type.items())[:8]))
        if not events:
            lines.append("событий пока не было")
        else:
            lines.append("последние цепочки:")
            for ev in events[:10]:
                hm = f"{self.mind.clock.local(ev['ts']):%H:%M}" if ev.get("ts") else "--:--"
                hb = ", ".join(ev.get("handled_by") or []) or "—"
                src = ev.get("source") or "?"
                lines.append(f"  [{hm}] {ev['event_type']} ({src}) → {hb}")
        await self.say(m, "\n".join(lines))

    async def cmd_screen(self, m, uid, args):
        desktop = getattr(self.mind, "desktop", None)
        if desktop is None:
            await self.say(m, "модуль зрения рабочего стола недоступен")
            return
        conv = self.conv_of(m, uid)
        iid = conv["instance_id"]
        raw = args.strip()
        low = raw.lower()
        if low in ("on", "вкл", "1", "enable"):
            self.store.set_setting("agi.desktop_vision", "1")
            st = desktop.status(iid, now=self.mind.now())
            auto_s = f"авто {st['auto_interval_sec']} с" if st.get("auto_interval_sec") else "только по запросу"
            await self.say(
                m,
                f"🖥 Зрение рабочего стола: ВКЛ ({auto_s}, блок-лист приватных окон: {st.get('blocklist_count', 0)})\n"
                "запрос: /screen <вопрос> · выключить: /screen off",
            )
            return
        if low in ("off", "выкл", "0", "disable"):
            self.store.set_setting("agi.desktop_vision", "0")
            await self.say(m, "🖥 Зрение рабочего стола: ВЫКЛ (снимки отключены)")
            return
        if not raw or low in ("status", "статус", "info"):
            st = desktop.status(iid, now=self.mind.now())
            state_w = "ВКЛ" if st.get("enabled") else "ВЫКЛ (по умолчанию ради приватности)"
            sup_w = "да" if st.get("supported") else "нет (требуется Windows)"
            auto_w = f"{st['auto_interval_sec']} с" if st.get("auto_interval_sec") else "выкл"
            mode_w = "только активное окно" if st.get("window_only") else "весь экран"
            lines = [
                f"🖥 Зрение рабочего стола: {state_w}",
                f"поддержка ОС: {sup_w} · режим: {mode_w} · авто-интервал: {auto_w}",
                f"приватный блок-лист: {st.get('blocklist_count', 0)} паттернов · "
                f"снимков: {st.get('captures_count', 0)} · заблокировано: {st.get('blocked_count', 0)}",
            ]
            if st.get("last_text"):
                lw = st.get("last_window") or {}
                w_title = str(lw.get("title") or "").strip()
                w_proc = str(lw.get("process") or "").strip()
                w_lbl = f"{w_title} ({w_proc})" if (w_title and w_proc) else (w_title or w_proc or "экран")
                age_s = human_gap(st["age_sec"]) if st.get("age_sec") is not None else "—"
                fresh_s = "свежий" if st.get("fresh") else "устарел"
                lines.append(f"последний снимок ({age_s} назад, {fresh_s}, {w_lbl[:60]}): {st['last_text'][:220]}")
            else:
                lines.append("последний снимок: ещё не делался")
            lines.append("команды: /screen on · /screen off · /screen status · /screen <вопрос>")
            await self.say(m, "\n".join(lines))
            return

        res = await desktop.inspect(iid, question=raw, now=self.mind.now())
        if not res.get("ok"):
            reason = res.get("reason") or "не удалось посмотреть экран"
            prefix = "🔒 " if res.get("blocked") else "🖥 "
            await self.say(m, f"{prefix}{reason}")
            return
        win = res.get("window") if isinstance(res.get("window"), dict) else {}
        w_title = " ".join(str(win.get("title") or "").split()).strip()
        w_proc = str(win.get("process") or "").strip()
        w_lbl = f"{w_title} ({w_proc})" if (w_title and w_proc) else (w_title or w_proc or "рабочий стол")
        cache_s = " (кэш)" if res.get("cached") else ""
        await self.say(m, f"🖥 Экран ({w_lbl[:72]}){cache_s}:\n{res.get('text') or '—'}")

    async def cmd_bench(self, m, uid, args):
        from .benchmark import SUITES, list_saved_reports

        parts = args.strip().split()
        suite = "agi"
        models_arg = ""
        if parts:
            first_low = parts[0].lower()
            if first_low in SUITES:
                suite = first_low
                models_arg = " ".join(parts[1:]).strip()
            else:
                models_arg = " ".join(parts).strip()
        models_clean = ",".join(x.strip() for x in re.split(r"[\s,]+", models_arg) if x.strip())

        cli_parts = [r".venv\Scripts\python.exe tools\benchmark.py", f"--suite {suite}"]
        if models_clean:
            cli_parts.append(f"--models {models_clean}")
        cli_cmd = " ".join(cli_parts)

        reports = []
        try:
            reports = list_saved_reports(limit=3)
        except Exception:
            log.exception("не удалось прочитать отчёты бенчмарка")

        lines = [
            "📊 AGI-бенчмарк моделей (живой прогон занимает минуты и не блокирует чат):",
            "• В Пульте: вкладка «Модели → Бенчмарк»",
            f"• В терминале: {cli_cmd}",
        ]
        if reports:
            lines.append(f"Последние сохранённые отчёты ({len(reports)}):")
            for rep in reports:
                ts_s = str(rep.get("created_at") or "").replace("T", " ")[:16] or rep.get("name", "—")
                r_suite = rep.get("suite") or "?"
                r_models = ", ".join(rep.get("models") or []) or "—"
                top_m = rep.get("top_model") or "—"
                top_sc = rep.get("top_score")
                sc_s = f"{float(top_sc):.1f}/100" if top_sc is not None else "—"
                canc_s = " [прерван]" if rep.get("cancelled") else ""
                lines.append(f"  • {ts_s} [{r_suite}]{canc_s}: лидер {top_m} ({sc_s}) · модели: {r_models[:80]}")
        else:
            lines.append("Сохранённых отчётов в reports/ пока нет.")
        await self.say(m, "\n".join(lines))

    async def cmd_benchmark(self, m, uid, args):
        await self.cmd_bench(m, uid, args)

    async def cmd_mc_chat(self, m, uid, args):
        raw = (args or "").strip().lower()
        mc = self.mind.platforms.get("minecraft")
        if raw in ("on", "1", "true", "вкл"):
            self.store.set_setting("mc.chat", "1")
        elif raw in ("off", "0", "false", "выкл"):
            self.store.set_setting("mc.chat", "0")
        elif raw not in ("", "status", "статус"):
            await self.say(m, "используй: /mc_chat [on|off|status]")
            return
        if mc is not None and callable(getattr(mc, "is_chat_enabled", None)):
            chat_on = mc.is_chat_enabled()
            active = mc.is_active_play()
        else:
            val = self.store.setting("mc.chat")
            chat_on = (val not in ("0", "false", "off", "no")) if val else bool(config.MC_CHAT)
            active = False
        await self.say(
            m,
            f"Minecraft → в разум: {'вкл' if chat_on else 'выкл'} · "
            f"активная игра: {'да' if active else 'нет'}"
            + ("" if mc is not None else " (платформа не подключена)"),
        )
