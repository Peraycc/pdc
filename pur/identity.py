"""Люди, аккаунты, инстансы и разговоры.

- Человек (users) может писать с нескольких платформ (accounts). Твои аккаунты связываются через
  OWNER_TG / OWNER_DISCORD в .env, остальные — командой /link.
- У каждого человека своя копия её жизни (instances), создаётся при первом сообщении в личку.
- Личка с человеком — один разговор (convs) на все его платформы: что ты написал в Telegram,
  она помнит и в Discord.
- Группа или канал — свой разговор; он живёт в инстансе владельца.
"""
import logging
import secrets

from . import config

log = logging.getLogger("identity")


class Identity:
    def __init__(self, store, clock):
        self.store, self.clock = store, clock

    # --- люди ---
    def owner_accounts(self):
        return {("telegram", config.OWNER_TG), ("discord", config.OWNER_DISCORD),
                ("minecraft", config.OWNER_MC)} - {("telegram", ""), ("discord", ""), ("minecraft", "")}

    def owner_id(self):
        return self.store.val("SELECT id FROM users WHERE is_owner=1 ORDER BY id LIMIT 1")

    def user_for(self, platform, ext_id, display=""):
        """id человека по аккаунту; новый — создаётся (аккаунты владельца — сразу к владельцу)."""
        ext_id = str(ext_id)
        row = self.store.one("SELECT user_id, display FROM accounts WHERE platform=? AND ext_id=?",
                             platform, ext_id)
        if row:
            if display and display != row["display"]:
                self.store.run("UPDATE accounts SET display=? WHERE platform=? AND ext_id=?",
                               display, platform, ext_id)
            return row["user_id"]
        is_owner = (platform, ext_id) in self.owner_accounts()
        uid = self.owner_id() if is_owner else None
        if not uid:
            uid = self.store.run("INSERT INTO users(name, is_owner, created) VALUES(?,?,?)",
                                 display, int(is_owner), self.clock.time())
        self.store.run("INSERT INTO accounts(platform, ext_id, user_id, display) VALUES(?,?,?,?)",
                       platform, ext_id, uid, display)
        log.info("новый аккаунт %s:%s → человек %s%s", platform, ext_id, uid, " (владелец)" if is_owner else "")
        return uid

    def name(self, user_id):
        return (self.store.val("SELECT name FROM users WHERE id=?", user_id)
                or self.store.val("SELECT display FROM accounts WHERE user_id=? LIMIT 1", user_id) or "кто-то")

    def accounts(self, user_id):
        return self.store.all("SELECT platform, ext_id, display FROM accounts WHERE user_id=?", user_id)

    # --- копии жизни ---
    def instance_for(self, user_id, create=True):
        iid = self.store.val("SELECT id FROM instances WHERE owner_id=?", user_id)
        if not iid and create:
            iid = self.store.run("INSERT INTO instances(owner_id, created) VALUES(?,?)",
                                 user_id, self.clock.time())
            log.info("новая копия её жизни #%s для человека %s", iid, user_id)
        return iid

    def home_instance(self, fallback_user):
        """Инстанс для групп: владельца, а если владельца ещё нет — того, кто пишет."""
        return self.instance_for(self.owner_id() or fallback_user)

    # --- разговоры ---
    def dm_conv(self, user_id):
        iid = self.instance_for(user_id)
        cid = self.store.val("SELECT id FROM convs WHERE instance_id=? AND kind='dm' AND user_id=?",
                             iid, user_id)
        if not cid:
            cid = self.store.run("INSERT INTO convs(instance_id, kind, user_id, title, created) "
                                 "VALUES(?,?,?,?,?)", iid, "dm", user_id, "", self.clock.time())
        return cid

    def find_chat(self, platform, chat_ext):
        """Только чтение строки chats без создания новых записей."""
        return self.store.one("SELECT * FROM chats WHERE platform=? AND ext_id=?", platform, str(chat_ext))

    def chat(self, platform, chat_ext, kind, title, user_id):
        """Строка chats для чата на платформе (создаётся при первом сообщении) + id разговора."""
        chat_ext = str(chat_ext)
        row = self.store.one("SELECT * FROM chats WHERE platform=? AND ext_id=?", platform, chat_ext)
        if row:
            if title and title != row["title"]:
                self.store.run("UPDATE chats SET title=? WHERE platform=? AND ext_id=?", title, platform, chat_ext)
                self.store.run("UPDATE convs SET title=? WHERE id=?", title, row["conv_id"])
            return row
        if kind == "dm":
            cid = self.dm_conv(user_id)
        else:
            cid = self.store.run("INSERT INTO convs(instance_id, kind, title, created) VALUES(?,?,?,?)",
                                 self.home_instance(user_id), "group", title, self.clock.time())
        self.store.run("INSERT INTO chats(platform, ext_id, conv_id, kind, title, enabled) VALUES(?,?,?,?,?,?)",
                       platform, chat_ext, cid, kind, title, 1 if kind == "dm" else 0)
        return self.store.one("SELECT * FROM chats WHERE platform=? AND ext_id=?", platform, chat_ext)

    def set_enabled(self, platform, chat_ext, on):
        self.store.run("UPDATE chats SET enabled=? WHERE platform=? AND ext_id=?", int(on), platform, str(chat_ext))

    def conv(self, conv_id):
        return self.store.one("SELECT * FROM convs WHERE id=?", conv_id)

    def chats_of(self, conv_id):
        return self.store.all("SELECT * FROM chats WHERE conv_id=?", conv_id)

    # --- связка аккаунтов ---
    def new_link_code(self, user_id):
        code = f"{secrets.randbelow(10**6):06d}"
        self.store.run("DELETE FROM link_codes WHERE user_id=? OR expires<?", user_id, self.clock.time())
        self.store.run("INSERT INTO link_codes(code, user_id, expires) VALUES(?,?,?)",
                       code, user_id, self.clock.time() + 600)
        return code

    def redeem(self, code, user_id):
        """Аккаунты текущего человека переезжают к тому, кто выдал код. Личка сливается в одну."""
        row = self.store.one("SELECT * FROM link_codes WHERE code=? AND expires>?", code.strip(), self.clock.time())
        if not row:
            return None
        target = row["user_id"]
        self.store.run("DELETE FROM link_codes WHERE code=?", code.strip())
        if target == user_id:
            return target
        old_dm = self.store.val("SELECT id FROM convs WHERE kind='dm' AND user_id=?", user_id)
        new_dm = self.dm_conv(target)
        if old_dm:
            self.store.run("UPDATE messages SET conv_id=? WHERE conv_id=?", new_dm, old_dm)
            self.store.run("UPDATE chats SET conv_id=? WHERE conv_id=?", new_dm, old_dm)
            self.store.run("DELETE FROM convs WHERE id=?", old_dm)
        self.store.run("UPDATE accounts SET user_id=? WHERE user_id=?", target, user_id)
        self.store.run("UPDATE messages SET user_id=? WHERE user_id=?", target, user_id)
        self.store.run("UPDATE beliefs SET about_user_id=? WHERE about_user_id=?", target, user_id)
        self.store.run("UPDATE prospective_items SET user_id=? WHERE user_id=?", target, user_id)
        old_inst = self.store.val("SELECT id FROM instances WHERE owner_id=?", user_id)
        target_inst = self.instance_for(target, create=False)
        for mm in self.store.all("SELECT * FROM mental_models WHERE user_id=?", user_id):
            dest_inst = target_inst if (old_inst and mm["instance_id"] == old_inst and target_inst) else mm["instance_id"]
            if old_inst and dest_inst == old_inst:
                continue
            existing = self.store.one(
                "SELECT * FROM mental_models WHERE instance_id=? AND user_id=?",
                dest_inst, target,
            )
            if existing is None:
                self.store.run(
                    "INSERT INTO mental_models("
                    "instance_id, user_id, inferred_mood, mood_confidence, mood_ts, "
                    "comm_style, current_needs, shared_context, trust_notes, updated"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?)",
                    dest_inst, target, mm["inferred_mood"], mm["mood_confidence"], mm["mood_ts"],
                    mm["comm_style"], mm["current_needs"], mm["shared_context"], mm["trust_notes"], mm["updated"],
                )
            elif float(mm["updated"] or 0) > float(existing["updated"] or 0):
                self.store.run(
                    "UPDATE mental_models SET "
                    "inferred_mood=?, mood_confidence=?, mood_ts=?, "
                    "current_needs=CASE WHEN ?!='' THEN ? ELSE current_needs END, "
                    "trust_notes=CASE WHEN ?!='' THEN ? ELSE trust_notes END, "
                    "updated=? "
                    "WHERE instance_id=? AND user_id=?",
                    mm["inferred_mood"], mm["mood_confidence"], mm["mood_ts"],
                    mm["current_needs"], mm["current_needs"],
                    mm["trust_notes"], mm["trust_notes"],
                    mm["updated"], dest_inst, target,
                )
            self.store.run(
                "DELETE FROM mental_models WHERE instance_id=? AND user_id=?",
                mm["instance_id"], user_id,
            )
        for se in self.store.all(
            "SELECT * FROM social_edges WHERE user_a=? OR user_b=?", user_id, user_id
        ):
            if old_inst and se["instance_id"] == old_inst:
                continue
            na = target if se["user_a"] == user_id else se["user_a"]
            nb = target if se["user_b"] == user_id else se["user_b"]
            if na == nb:
                self.store.run("DELETE FROM social_edges WHERE id=?", se["id"])
                continue
            if na > nb:
                na, nb = nb, na
            existing = self.store.one(
                "SELECT * FROM social_edges WHERE instance_id=? AND conv_id=? "
                "AND ((user_a=? AND user_b=?) OR (user_a=? AND user_b=?)) AND id!=?",
                se["instance_id"], se["conv_id"], na, nb, nb, na, se["id"],
            )
            if existing is not None:
                ia = max(1, int(existing["interactions"] or 1))
                ib = max(1, int(se["interactions"] or 1))
                total_i = int(existing["interactions"] or 0) + int(se["interactions"] or 0)
                merged_aff = round(
                    (float(existing["affinity"] or 0.5) * ia + float(se["affinity"] or 0.5) * ib)
                    / (ia + ib),
                    4,
                )
                merged_upd = max(float(existing["updated"] or 0), float(se["updated"] or 0))
                merged_notes = existing["notes"] or se["notes"] or ""
                self.store.run(
                    "UPDATE social_edges SET affinity=?, interactions=?, notes=?, updated=? WHERE id=?",
                    merged_aff, total_i, merged_notes, merged_upd, existing["id"],
                )
                self.store.run("DELETE FROM social_edges WHERE id=?", se["id"])
            else:
                self.store.run(
                    "UPDATE social_edges SET user_a=?, user_b=? WHERE id=?",
                    na, nb, se["id"],
                )
        if old_inst:
            for table in ("relations", "facts", "people", "diary", "events", "tasks", "loops",
                          "prediction_errors", "thoughts", "workspace_items",
                          "creative_projects", "goals", "beliefs", "embeddings",
                          "hypotheses", "concept_links", "concepts", "skills", "mental_models",
                          "social_edges", "group_profiles", "affective_tags", "life_chapters",
                          "interests", "epistemic_claims", "diagnostics_log",
                          "cognition_events", "research_sessions", "prospective_items",
                          "style_calibration", "ingested_docs", "vault_sync_state",
                          "tool_permissions"):
                self.store.run(f"DELETE FROM {table} WHERE instance_id=?", old_inst)
            self.store.run("DELETE FROM instances WHERE id=?", old_inst)
        self.store.run("DELETE FROM users WHERE id=?", user_id)
        log.info("человек %s привязан к %s", user_id, target)
        return target
