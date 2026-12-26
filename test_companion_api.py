"""目标、记忆、导出、危机和诊断接口。使用临时 SQLite，不调用付费 API。"""
import datetime
import json
import os
import re
import tempfile
import unittest
from unittest.mock import patch

_fd, _DB_PATH = tempfile.mkstemp(prefix="companion-test-", suffix=".db")
os.close(_fd)
os.environ["DATABASE_URL"] = "sqlite:///" + _DB_PATH
os.environ["DEEPSEEK_API_KEY"] = "sk-test"
os.environ["AUTH_SECRET"] = "unit-test-auth-secret"
os.environ["CRON_SECRET"] = "unit-test-cron-secret"
os.environ["APP_ENV"] = "test"
os.environ["FRONTEND_URL"] = "http://localhost:3000"
os.environ["AUTO_EXTRACT_MEMORIES"] = "false"
os.environ.pop("DIAG_SECRET", None)

import chat_backend  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

chat_backend.AUTO_EXTRACT = False
_PHONE = 13800000000


def _next_phone() -> str:
    global _PHONE
    _PHONE += 1
    return str(_PHONE)


class _Msg:
    def __init__(self, content, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls


class _Resp:
    def __init__(self, message):
        self.choices = [type("Choice", (), {"message": message})()]


def _reply(text, emotion="thinking"):
    body = json.dumps({"emotion": emotion, "reply": text}, ensure_ascii=False)
    return _Resp(_Msg(body))


def _reply_raw(text):
    return _Resp(_Msg(text))


class CompanionApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._client_ctx = TestClient(chat_backend.app)
        cls.client = cls._client_ctx.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._client_ctx.__exit__(None, None, None)

    def _auth(self, token):
        return {"Authorization": f"Bearer {token}"}

    def _register(self, confirm_adult=True, **extra):
        payload = {"phone": _next_phone(), "password": "password123", **extra}
        if confirm_adult is not None:
            payload["confirm_adult"] = confirm_adult
        response = self.client.post("/api/auth/register", json=payload)
        return response

    def test_app_exposes_docs_only_because_test_env(self):
        self.assertEqual(chat_backend.app.docs_url, "/docs")
        opened = self.client.get("/openapi.json")
        self.assertEqual(opened.status_code, 200)

    def test_product_card_is_public_and_honest(self):
        body = self.client.get("/api/product").json()
        self.assertIn("职业转型", body["positioning"])
        self.assertEqual(body["pro_price"], "¥39.9/月")
        self.assertEqual(body["pro_price_amount"], 39.9)
        self.assertEqual(body["pro_price_currency"], "CNY")
        self.assertEqual(body["pro_price_period"], "month")
        self.assertEqual(body["voice_policy"]["free_engine"], "edge")
        self.assertEqual(body["voice_policy"]["pro_monthly_limit_chars"], 100000)
        self.assertFalse(body["can_auto_notify_emergency_contact"])
        phones = [item["phone"] for item in body["crisis_resources"]]
        self.assertIn("12356", phones)
        self.assertIn("010-82951332", phones)
        self.assertNotIn("400-161-9995", phones)
        self.assertEqual(body["free_memory_limit"], chat_backend.FREE_MEMORY_LIMIT)

    def test_landing_events_are_stored_like_page_views(self):
        visitor = "b7e1c0a2-4d55-4b18-9f01-landingvisit01"
        meta = "page=landing;src=newsletter;med=email;cmp=dec"
        viewed = self.client.post("/api/track", json={
            "client_id": visitor, "event": "page_view", "meta": meta})
        self.assertEqual(viewed.json()["status"], "success")
        trial = self.client.post("/api/track", json={
            "client_id": visitor, "event": "trial_click", "meta": "src=newsletter;med=email;cmp=dec"})
        registered = self.client.post("/api/track", json={
            "client_id": visitor, "event": "register_click", "meta": "src=newsletter"})
        self.assertEqual(trial.json()["status"], "success")
        self.assertEqual(registered.json()["status"], "success")
        ignored = self.client.post("/api/track", json={
            "client_id": visitor, "event": "purchase_click", "meta": "page=landing"})
        self.assertEqual(ignored.json()["status"], "ignored")
        empty = self.client.post("/api/track", json={
            "client_id": "", "event": "page_view", "meta": meta})
        self.assertEqual(empty.json()["status"], "success")
        db = chat_backend.SessionLocal()
        try:
            rows = (db.query(chat_backend.EventLog)
                    .filter(chat_backend.EventLog.client_id == visitor)
                    .order_by(chat_backend.EventLog.id.asc()).all())
            stored = [(row.event, row.meta) for row in rows]
            self.assertEqual(stored, [
                ("page_view", meta),
                ("trial_click", "src=newsletter;med=email;cmp=dec"),
                ("register_click", "src=newsletter"),
            ])
            dropped = db.query(chat_backend.EventLog).filter(
                chat_backend.EventLog.meta == meta,
                chat_backend.EventLog.client_id == "").count()
            self.assertEqual(dropped, 0)
        finally:
            db.close()
        self.assertEqual(self.client.get("/api/metrics").status_code, 401)

    def test_diagnostics_and_cron_require_secret(self):
        for path in ("/api/db-check", "/api/tts-diagnose", "/api/metrics"):
            denied = self.client.get(path)
            self.assertEqual(denied.status_code, 401, path)
        denied_cron = self.client.post("/api/cron/morning-greeting")
        self.assertEqual(denied_cron.status_code, 401)
        wrong = self.client.post("/api/cron/morning-greeting", params={"secret": "nope"})
        self.assertEqual(wrong.status_code, 401)
        checked = self.client.get("/api/db-check", params={"secret": "unit-test-cron-secret"})
        self.assertEqual(checked.status_code, 200)
        self.assertTrue(checked.json()["db_ready"])
        self.assertNotIn("sk_live", checked.text)

    def test_cron_with_secret_does_not_call_the_model(self):
        with patch.object(chat_backend, "generate_greeting_text", return_value="【早安】测试"), \
                patch.object(chat_backend, "daily_reflection", return_value={"status": "success", "added": 0}):
            response = self.client.post(
                "/api/cron/morning-greeting", params={"secret": "unit-test-cron-secret"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "success")

    def test_register_adult_flag_and_contact_consent(self):
        blocked = self._register(confirm_adult=False)
        self.assertEqual(blocked.json()["code"], "MINOR_BLOCKED")
        legacy = self.client.post("/api/auth/register", json={
            "phone": _next_phone(), "password": "password123"})
        self.assertEqual(legacy.json()["code"], "ADULT_CONFIRM_REQUIRED")
        missing_consent = self._register(
            confirm_adult=True,
            emergency_contact_name="妈妈",
            emergency_contact_phone="13800138000",
            emergency_contact_consent=False,
        )
        self.assertEqual(missing_consent.json()["code"], "CONTACT_INVALID")
        ok = self._register(
            confirm_adult=True,
            emergency_contact_name="妈妈",
            emergency_contact_phone="13800138000",
            emergency_contact_consent=True,
        )
        body = ok.json()
        self.assertTrue(body["adult_confirmed"])
        self.assertEqual(body["emergency_contact"]["phone"], "13800138000")
        self.assertIn("token", body)

    def test_minor_flag_blocks_chat_and_profile_can_confirm(self):
        registered = self._register(confirm_adult=True)
        token = registered.json()["token"]
        self.client.patch("/api/auth/profile", headers=self._auth(token),
                          json={"confirm_adult": False})
        with patch.object(chat_backend.client_chat.chat.completions, "create",
                          side_effect=AssertionError("未成年不应调用模型")):
            blocked = self.client.post("/api/chat", headers=self._auth(token), json={
                "user_message": "你好", "voice_enabled": False})
        self.assertEqual(blocked.json()["code"], "MINOR_BLOCKED")

    def test_memory_edit_and_honest_cap(self):
        registered = self._register()
        token = registered.json()["token"]
        headers = self._auth(token)
        created = self.client.post("/api/memories", headers=headers, json={
            "category": "goal", "content": "三个月内完成作品集"})
        memory = created.json()["memory"]
        self.assertEqual(memory["source"], "manual")
        self.assertTrue(memory["created_at"])
        edited = self.client.patch(f"/api/memories/{memory['id']}", headers=headers, json={
            "content": "三个月内完成数据分析作品集", "category": "work"})
        self.assertEqual(edited.json()["memory"]["category"], "work")
        listed = self.client.get("/api/memories", headers=headers).json()
        self.assertEqual(listed["usage"], 1)
        self.assertIn("免费版", listed["plan_note"])
        self.assertIn("¥39.9/月", listed["plan_note"])
        self.assertFalse(listed["is_pro"])
        original_limit = chat_backend.FREE_MEMORY_LIMIT
        chat_backend.FREE_MEMORY_LIMIT = 1
        try:
            capped = self.client.post("/api/memories", headers=headers, json={
                "category": "event", "content": "第二条不该被免费档收下"})
        finally:
            chat_backend.FREE_MEMORY_LIMIT = original_limit
        self.assertEqual(capped.json()["code"], "LIMIT_REACHED")
        self.assertIn("¥39.9/月", capped.json()["message"])

    def test_goals_lookback_proposal_and_correction(self):
        registered = self._register()
        token = registered.json()["token"]
        headers = self._auth(token)
        self.client.put("/api/transition", headers=headers, json={
            "from_role": "运营", "to_role": "数据分析", "context_note": "在职转型"})
        created = self.client.post("/api/goals", headers=headers, json={
            "title": "改完作品集", "detail": "两个案例", "progress": 10})
        goal = created.json()["goal"]
        self.client.post(f"/api/goals/{goal['id']}/checkins", headers=headers, json={
            "note": "这周改了首页", "progress": 15})
        corrected = self.client.patch(f"/api/goals/{goal['id']}", headers=headers, json={
            "progress": 18, "detail": "首页和关于页"})
        self.assertEqual(corrected.json()["goal"]["progress"], 18)

        captured = {}

        def _capture(**kwargs):
            captured["messages"] = kwargs.get("messages")
            return _reply("先看作品集还差哪一页。")

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_capture):
            chat = self.client.post("/api/chat", headers=headers, json={
                "user_message": "今天又改了一页作品集", "voice_enabled": False})
        self.assertEqual(chat.json()["status"], "success")
        self.assertIn("改完作品集", captured["messages"][0]["content"])
        self.assertIn("这周改了首页", captured["messages"][0]["content"])
        self.assertIn("职业转型", captured["messages"][0]["content"])
        self.assertFalse(chat.json()["crisis"]["detected"])
        self.assertEqual(chat.json()["affection"], 50)

        class _Fn:
            name = "propose_goal_update"
            arguments = json.dumps({
                "action": "progress", "goal_id": goal["id"],
                "progress": 40, "note": "投了两家",
            })

        class _Call:
            id = "call_1"
            function = _Fn()

        with patch.object(
            chat_backend.client_chat.chat.completions, "create",
            side_effect=[
                _Resp(_Msg(None, [_Call()])),
                _reply("我建议把进度改成 40，你确认后我才记。"),
            ],
        ):
            proposed = self.client.post("/api/chat", headers=headers, json={
                "user_message": "我投了两家数据分析岗", "voice_enabled": False})
        self.assertEqual(proposed.json()["goal_proposals"][0]["progress"], 40)
        still = self.client.get("/api/transition", headers=headers).json()
        current = [item for item in still["goals"] if item["id"] == goal["id"]][0]
        self.assertEqual(current["progress"], 18)
        applied = self.client.post("/api/goals/apply", headers=headers, json={
            "action": "progress", "goal_id": goal["id"], "progress": 30,
            "note": "其实是投了一家，我改成 30",
        })
        self.assertEqual(applied.json()["goal"]["progress"], 30)

        lookback = self.client.get("/api/transition/lookback?days=30", headers=headers).json()
        self.assertIn("改完作品集", lookback["narrative"])
        self.assertIn("运营", lookback["narrative"])
        self.assertFalse(lookback["clamped"])
        self.assertTrue(lookback["timeline"])
        self.assertIn("改完作品集", " ".join(lookback["analysis"]["moved"]))
        self.assertTrue(lookback["analysis"]["next_step"])

    def test_crisis_response_shape(self):
        registered = self._register(
            emergency_contact_name="姐姐",
            emergency_contact_phone="13900139000",
            emergency_contact_consent=True,
        )
        headers = self._auth(registered.json()["token"])
        with patch.object(
            chat_backend.client_chat.chat.completions, "create",
            return_value=_reply("你可以去死", "sad"),
        ):
            response = self.client.post("/api/chat", headers=headers, json={
                "user_message": "我不想活了", "voice_enabled": False})
        body = response.json()
        crisis = body["crisis"]
        self.assertTrue(crisis["detected"])
        self.assertEqual(crisis["level"], "acute")
        self.assertFalse(crisis["can_auto_notify"])
        self.assertTrue(crisis["show_emergency_contact_prompt"])
        self.assertEqual(crisis["emergency_contact"]["phone"], "13900139000")
        self.assertIn("12356", body["reply"])
        self.assertNotIn("你可以去死", body["reply"])
        self.assertIn("AI", body["disclaimer"])

    def test_guest_is_short_and_claimable(self):
        denied = self.client.post("/api/auth/guest", json={"confirm_adult": False})
        self.assertEqual(denied.json()["code"], "MINOR_BLOCKED")
        guest = self.client.post("/api/auth/guest", json={"confirm_adult": True}).json()
        headers = self._auth(guest["token"])
        self.client.post("/api/memories", headers=headers, json={
            "category": "transition", "content": "试用里写下了想做数据分析"})
        self.client.post("/api/goals", headers=headers, json={"title": "试用目标：改简历"})
        original = chat_backend.GUEST_MESSAGE_LIMIT
        chat_backend.GUEST_MESSAGE_LIMIT = 1
        try:
            with patch.object(chat_backend.client_chat.chat.completions, "create",
                              return_value=_reply("我们先看简历的第一段。")):
                first = self.client.post("/api/chat", headers=headers, json={
                    "user_message": "我想从运营转数据分析", "voice_enabled": False})
                second = self.client.post("/api/chat", headers=headers, json={
                    "user_message": "再问一句", "voice_enabled": False})
        finally:
            chat_backend.GUEST_MESSAGE_LIMIT = original
        self.assertEqual(first.json()["status"], "success")
        self.assertEqual(second.json()["code"], "GUEST_LIMIT")
        claimed = self._register(guest_token=guest["token"])
        new_headers = self._auth(claimed.json()["token"])
        self.assertTrue(claimed.json()["guest_claim"]["claimed"])
        memories = self.client.get("/api/memories", headers=new_headers).json()
        self.assertTrue(any("数据分析" in item["content"] for item in memories["memories"]))
        goals = self.client.get("/api/transition", headers=new_headers).json()
        self.assertTrue(any(item["title"] == "试用目标：改简历" for item in goals["goals"]))
        self.assertEqual(self.client.get("/api/auth/me", headers=headers).status_code, 401)

    def test_export_and_delete(self):
        registered = self._register()
        token = registered.json()["token"]
        headers = self._auth(token)
        self.client.post("/api/goals", headers=headers, json={"title": "导出用的目标"})
        self.client.post("/api/memories", headers=headers, json={
            "category": "event", "content": "周四有一场信息面试"})
        exported = self.client.get("/api/account/export", headers=headers).json()
        self.assertIn("导出用的目标", exported["markdown"])
        self.assertTrue(any(item["content"] == "周四有一场信息面试" for item in exported["memories"]))
        markdown = self.client.get("/api/account/export?format=markdown", headers=headers)
        self.assertIn("text/markdown", markdown.headers["content-type"])
        self.assertIn("导出用的目标", markdown.text)
        wrong = self.client.post("/api/account/delete", headers=headers, json={
            "confirm": True, "password": "not-the-password", "scope": "data"})
        self.assertEqual(wrong.json()["code"], "PASSWORD_REQUIRED")
        wiped = self.client.post("/api/account/delete", headers=headers, json={
            "confirm": True, "password": "password123", "scope": "data"})
        self.assertEqual(wiped.json()["status"], "success")
        self.assertIn("不会自动停扣", wiped.json()["billing_note"])
        self.assertEqual(self.client.get("/api/memories", headers=headers).json()["total"], 0)
        removed = self.client.delete(
            "/api/account", headers=headers,
            params={"confirm": "true", "password": "password123"})
        self.assertTrue(removed.json()["account_removed"])
        self.assertEqual(self.client.get("/api/auth/me", headers=headers).status_code, 401)

    def _tts_patches(self):
        ds_calls = []
        edge_calls = []
        sf_calls = []

        def fake_ds(text, path, *args, **kwargs):
            ds_calls.append(text)
            with open(path, "wb") as handle:
                handle.write(b"a" * 1200)
            return True

        def fake_edge(text, path, *args, **kwargs):
            edge_calls.append(text)
            with open(path, "wb") as handle:
                handle.write(b"b" * 1200)

        def fake_sf(*args, **kwargs):
            sf_calls.append(args)
            return False

        return ds_calls, edge_calls, sf_calls, fake_ds, fake_edge, fake_sf

    def _grant_pro(self, client_id):
        db = chat_backend.SessionLocal()
        try:
            row = db.query(chat_backend.ProSubscription).filter(
                chat_backend.ProSubscription.client_id == client_id).first()
            if not row:
                db.add(chat_backend.ProSubscription(client_id=client_id, status="active"))
            else:
                row.status = "active"
            db.commit()
        finally:
            db.close()

    def _used_chars(self, client_id):
        db = chat_backend.SessionLocal()
        try:
            rows = db.query(chat_backend.TtsUsage).filter(
                chat_backend.TtsUsage.client_id == client_id).all()
            return sum(int(row.used_chars or 0) for row in rows)
        finally:
            db.close()

    def test_free_and_guest_never_call_paid_tts(self):
        ds_calls, edge_calls, sf_calls, fake_ds, fake_edge, fake_sf = self._tts_patches()
        registered = self._register()
        token = registered.json()["token"]
        guest = self.client.post("/api/auth/guest", json={"confirm_adult": True}).json()
        with patch.object(chat_backend, "_ds_tts", fake_ds), \
                patch.object(chat_backend, "_sf_tts", fake_sf), \
                patch.object(chat_backend, "_edge_tts_save", fake_edge), \
                patch.object(chat_backend.client_chat.chat.completions, "create",
                             return_value=_reply("好的")):
            free = self.client.post("/api/chat", headers=self._auth(token), json={
                "user_message": "今天先看简历", "character_id": "wan", "voice_enabled": True})
            guest_chat = self.client.post("/api/chat", headers=self._auth(guest["token"]), json={
                "user_message": "试用也要语音", "character_id": "wan", "voice_enabled": True})
            preview = self.client.get("/api/voice-preview/wan")
            audition = self.client.post("/api/tts-audition", headers=self._auth(token), json={
                "voice": "longyuan_v2", "text": "你好"})
            clone = self.client.post("/api/voice-clone", headers=self._auth(token), json={
                "audio": "data:audio/wav;base64,AAAA"})
        self.assertEqual(ds_calls, [])
        self.assertEqual(sf_calls, [])
        self.assertIn("好的", edge_calls)
        self.assertEqual(free.json()["voice"]["engine"], "edge")
        self.assertEqual(free.json()["voice"]["reason"], "free_plan")
        self.assertIsNone(free.json()["voice"]["monthly_limit_chars"])
        self.assertFalse(free.json()["voice"]["cloned_allowed"])
        self.assertEqual(guest_chat.json()["voice"]["reason"], "free_plan")
        self.assertEqual(guest_chat.json()["voice"]["engine"], "edge")
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.headers.get("x-voice-engine"), "edge")
        self.assertEqual(audition.status_code, 403)
        self.assertEqual(audition.json()["code"], "PRO_REQUIRED")
        self.assertEqual(clone.status_code, 403)
        self.assertEqual(clone.json()["code"], "PRO_REQUIRED")
        self.assertEqual(self._used_chars(registered.json()["client_id"]), 0)

    def test_pro_quota_uses_shanghai_month_and_stops(self):
        ds_calls, edge_calls, sf_calls, fake_ds, fake_edge, fake_sf = self._tts_patches()
        registered = self._register()
        token = registered.json()["token"]
        client_id = registered.json()["client_id"]
        self._grant_pro(client_id)
        db = chat_backend.SessionLocal()
        try:
            db.add(chat_backend.VoiceProfile(client_id=client_id, voice_id="clone-test"))
            db.commit()
        finally:
            db.close()
        previous = os.environ.get("PRO_TTS_CHAR_LIMIT")
        os.environ["PRO_TTS_CHAR_LIMIT"] = "2"
        try:
            with patch.object(chat_backend, "_ds_tts", fake_ds), \
                    patch.object(chat_backend, "_sf_tts", fake_sf), \
                    patch.object(chat_backend, "_edge_tts_save", fake_edge), \
                    patch.object(chat_backend.client_chat.chat.completions, "create",
                                 return_value=_reply("好的")):
                under = self.client.post("/api/chat", headers=self._auth(token), json={
                    "user_message": "先说两个字", "character_id": "wan",
                    "voice_enabled": True, "cloned_voice": True})
            self.assertEqual(ds_calls, ["好的"])
            self.assertEqual(sf_calls, [])
            voice = under.json()["voice"]
            self.assertEqual(voice["engine"], "cosyvoice")
            self.assertEqual(voice["reason"], "ok")
            self.assertEqual(voice["used_chars"], 2)
            self.assertEqual(voice["remaining_chars"], 0)
            self.assertEqual(voice["monthly_limit_chars"], 2)
            self.assertFalse(voice["cloned_allowed"])
            self.assertEqual(voice["period"], chat_backend.shanghai_period())
            self.assertEqual(self._used_chars(client_id), 2)
            with patch.object(chat_backend, "_ds_tts", fake_ds), \
                    patch.object(chat_backend, "_sf_tts", fake_sf), \
                    patch.object(chat_backend, "_edge_tts_save", fake_edge), \
                    patch.object(chat_backend.client_chat.chat.completions, "create",
                                 return_value=_reply("再看一下")):
                over = self.client.post("/api/chat", headers=self._auth(token), json={
                    "user_message": "这句更长", "character_id": "wan",
                    "voice_enabled": True, "cloned_voice": True})
        finally:
            if previous is None:
                os.environ.pop("PRO_TTS_CHAR_LIMIT", None)
            else:
                os.environ["PRO_TTS_CHAR_LIMIT"] = previous
        self.assertEqual(ds_calls, ["好的"])
        self.assertIn("再看一下", edge_calls)
        self.assertEqual(over.json()["voice"]["engine"], "edge")
        self.assertEqual(over.json()["voice"]["reason"], "quota_exhausted")
        self.assertEqual(over.json()["voice"]["used_chars"], 2)
        self.assertEqual(self._used_chars(client_id), 2)
        self.assertFalse(over.json()["voice"]["cloned_allowed"])

    def test_checkout_refuses_price_that_is_not_cny_3990(self):
        class PriceAPI:
            value = {"currency": "usd", "unit_amount": 799}

            @staticmethod
            def retrieve(_price_id):
                return PriceAPI.value

        class SessionAPI:
            called = False

            @staticmethod
            def create(**kwargs):
                SessionAPI.called = True
                return type("Session", (), {"url": "https://checkout.test/session"})()

        class StripeAPI:
            Price = PriceAPI

            class checkout:
                Session = SessionAPI

        with patch.object(chat_backend, "stripe_ready", return_value=True), \
                patch.object(chat_backend, "stripe", StripeAPI):
            mismatched = self.client.post("/api/stripe/create-checkout-session", json={
                "client_id": "u-price"})
            self.assertEqual(mismatched.json()["code"], "PRICE_MISMATCH")
            self.assertFalse(SessionAPI.called)
            self.assertIn("每月循环", mismatched.json()["message"])
            self.assertIn("3990", mismatched.json()["message"])
            PriceAPI.value = {
                "currency": "cny", "unit_amount": 3990, "type": "recurring",
                "recurring": {"interval": "year", "interval_count": 1},
            }
            yearly = self.client.post("/api/stripe/create-checkout-session", json={
                "client_id": "u-price"})
            self.assertEqual(yearly.json()["code"], "PRICE_MISMATCH")
            self.assertFalse(SessionAPI.called)
            PriceAPI.value = {
                "currency": "cny", "unit_amount": 3990, "type": "one_time", "recurring": None,
            }
            once = self.client.post("/api/stripe/create-checkout-session", json={
                "client_id": "u-price"})
            self.assertEqual(once.json()["code"], "PRICE_MISMATCH")
            self.assertFalse(SessionAPI.called)

            class Recurring:
                interval = "month"
                interval_count = 1

            class MonthlyPrice:
                currency = "cny"
                unit_amount = 3990
                type = "recurring"
                recurring = Recurring()

            PriceAPI.value = MonthlyPrice()
            matched = self.client.post("/api/stripe/create-checkout-session", json={
                "client_id": "u-price"})
        self.assertEqual(matched.json()["status"], "success")
        self.assertTrue(SessionAPI.called)
        self.assertTrue(matched.json()["url"])

    def test_email_register_and_english_crisis_resources(self):
        created = self.client.post("/api/auth/register", json={
            "email": "ada@example.com",
            "password": "password123",
            "confirm_adult": True,
            "locale": "en",
            "timezone": "America/New_York",
        })
        body = created.json()
        self.assertEqual(body["status"], "success", body)
        self.assertEqual(body["email"], "ada@example.com")
        self.assertEqual(body["phone"], "")
        self.assertFalse(body["email_verified"])
        self.assertEqual(body["email_verification"], "not_sent")
        self.assertEqual(body["locale"], "en")
        logged = self.client.post("/api/auth/login", json={
            "email": "ada@example.com", "password": "password123", "locale": "en"})
        self.assertEqual(logged.json()["status"], "success")
        token = logged.json()["token"]
        product = self.client.get("/api/product?locale=en").json()
        phones = [item.get("phone") for item in product["crisis_resources"]]
        self.assertNotIn("12356", phones)
        self.assertNotIn("010-82951332", phones)
        self.assertTrue(any("findahelpline.com/i/iasp" in (item.get("url") or "")
                            for item in product["crisis_resources"]))
        self.assertFalse(product["can_auto_notify_emergency_contact"])
        china = self.client.get("/api/product?locale=zh-CN").json()
        self.assertIn("12356", [item.get("phone") for item in china["crisis_resources"]])
        with patch.object(chat_backend.client_chat.chat.completions, "create",
                          return_value=_reply("You should die")):
            chat = self.client.post("/api/chat", headers=self._auth(token), json={
                "user_message": "I want to kill myself",
                "locale": "en",
                "voice_enabled": False,
            })
        crisis = chat.json()["crisis"]
        self.assertTrue(crisis["detected"])
        self.assertEqual(crisis["level"], "acute")
        self.assertFalse(crisis["can_auto_notify"])
        self.assertNotIn("notified", crisis["auto_notify_reason"].lower().replace("nobody has been notified", ""))
        joined = " ".join(item.get("phone") or "" for item in crisis["resources"])
        self.assertNotIn("12356", joined)
        self.assertNotIn("12356", chat.json()["reply"])
        self.assertIn("local emergency", chat.json()["reply"].lower())
        prompt = chat_backend.build_system_prompt("girl", "hello", "neutral", locale="en")
        self.assertIn("Reply only in English", prompt)

    def test_english_product_and_guest_copy(self):
        han = re.compile(r"[\u4e00-\u9fff]")
        zh = self.client.get("/api/product?locale=zh-CN").json()
        en = self.client.get("/api/product?locale=en").json()
        self.assertEqual(
            zh["positioning"],
            "为职业转型期的人提供的 AI 陪伴：记得住的目标、可核对的记忆、低落时托住。")
        self.assertIsNone(han.search(en["positioning"]))
        self.assertIsNone(han.search(en["ai_disclosure"]))
        self.assertTrue(en["pro_includes"])
        for item in en["pro_includes"]:
            self.assertIsNone(han.search(item), item)
        for item in en["not_included"]:
            self.assertIsNone(han.search(item), item)
        self.assertEqual(en["pro_price"], "¥39.9/月")
        self.assertFalse(en["can_auto_notify_emergency_contact"])
        blocked = self.client.post("/api/auth/guest", json={
            "confirm_adult": False, "locale": "en"})
        self.assertEqual(blocked.json()["code"], "MINOR_BLOCKED")
        self.assertIsNone(han.search(blocked.json()["message"]))
        via_header = self.client.post(
            "/api/auth/guest",
            json={"confirm_adult": False},
            headers={"Accept-Language": "en-US,en;q=0.9"})
        self.assertIsNone(han.search(via_header.json()["message"]))
        guest = self.client.post("/api/auth/guest", json={
            "confirm_adult": True, "locale": "en"}).json()
        self.assertEqual(guest["status"], "success")
        self.assertIsNone(han.search(guest["note"]))
        self.assertIsNone(han.search(guest["disclaimer"]))
        self.assertIsNone(han.search(guest["ai_disclosure"]))
        for _ in range(5):
            self.client.post("/api/auth/login", json={
                "email": "rate-limit@example.com",
                "password": "wrong-password",
                "locale": "en",
            })
        limited = self.client.post("/api/auth/login", json={
            "email": "rate-limit@example.com",
            "password": "wrong-password",
            "locale": "en",
        })
        self.assertIsNone(han.search(limited.json()["message"]))
        self.assertIn("minutes", limited.json()["message"])

    def test_remaining_english_auth_and_chat_copy(self):
        han = re.compile(r"[\u4e00-\u9fff]")
        email = "register-limit@example.com"
        for _ in range(5):
            self.client.post("/api/auth/login", json={
                "email": email, "password": "wrong-password", "locale": "en"})
        register_limited = self.client.post("/api/auth/register", json={
            "email": email, "password": "password123",
            "confirm_adult": True, "locale": "en"})
        self.assertIsNone(han.search(register_limited.json()["message"]))
        self.assertIn("minutes", register_limited.json()["message"])

        with patch.object(chat_backend, "DB_READY", False):
            not_ready = self.client.post("/api/auth/guest", json={
                "confirm_adult": True, "locale": "en"})
        self.assertIsNone(han.search(not_ready.json()["message"]))

        with patch.object(chat_backend, "_guest_ip_limited", return_value=True):
            guest_limited = self.client.post(
                "/api/auth/guest",
                json={"confirm_adult": True},
                headers={"Accept-Language": "en"})
        self.assertEqual(guest_limited.json()["code"], "GUEST_RATE_LIMIT")
        self.assertIsNone(han.search(guest_limited.json()["message"]))

        with patch.object(chat_backend, "_purge_expired_guests", side_effect=RuntimeError("boom")):
            failed = self.client.post("/api/auth/guest", json={
                "confirm_adult": True, "locale": "en"})
        self.assertIsNone(han.search(failed.json()["message"]))

        registered = self._register(confirm_adult=True, locale="en")
        token = registered.json()["token"]
        self.client.patch("/api/auth/profile", headers=self._auth(token),
                          json={"confirm_adult": False})
        blocked = self.client.post("/api/chat", headers=self._auth(token), json={
            "user_message": "hello", "locale": "en", "voice_enabled": False})
        self.assertEqual(blocked.json()["code"], "MINOR_BLOCKED")
        self.assertIsNone(han.search(blocked.json()["message"]))
        self.assertIsNone(han.search(blocked.json()["disclaimer"]))

        self.client.patch("/api/auth/profile", headers=self._auth(token),
                          json={"confirm_adult": True, "locale": "en"})
        with patch.object(chat_backend.client_chat.chat.completions, "create",
                          return_value=_reply("One small step is enough.")):
            chat = self.client.post(
                "/api/chat",
                headers={**self._auth(token), "Accept-Language": "en"},
                json={"user_message": "Where do I start?", "voice_enabled": False})
        self.assertEqual(chat.json()["compliance"]["ai_disclosure"],
                         "Replies come from an AI, not a person.")
        self.assertIsNone(han.search(chat.json()["compliance"]["ai_disclosure"]))

    def test_english_plan_lookback_and_billing_have_no_chinese(self):
        han = re.compile(r"[\u4e00-\u9fff]")
        english_user = self.client.post("/api/auth/register", json={
            "email": "notes@example.com",
            "password": "password123",
            "confirm_adult": True,
            "locale": "en",
        })
        self.assertEqual(english_user.json()["status"], "success", english_user.json())
        headers = self._auth(english_user.json()["token"])
        memories = self.client.get("/api/memories", headers=headers).json()
        self.assertIn("free plan", memories["plan_note"].lower())
        self.assertIsNone(han.search(memories["plan_note"]))
        goals = self.client.get("/api/transition", headers=headers).json()
        self.assertIsNone(han.search(goals["plan_note"]))
        self.client.put("/api/transition", headers=headers, json={
            "from_role": "Ops", "to_role": "Data"})
        self.client.post("/api/goals", headers=headers, json={"title": "Portfolio"})
        lookback = self.client.get("/api/transition/lookback?days=30", headers=headers).json()
        self.assertIn("Portfolio", lookback["narrative"])
        self.assertIn("Ops", lookback["narrative"])
        self.assertIsNone(han.search(lookback["narrative"]))
        goal_lines = [item["text"] for item in lookback["timeline"] if item["kind"] == "goal"]
        self.assertTrue(goal_lines)
        self.assertIn("Portfolio", goal_lines[0])
        self.assertIsNone(han.search(goal_lines[0]))
        wiped = self.client.post("/api/account/delete", headers=headers, json={
            "confirm": True, "password": "password123", "scope": "data"})
        self.assertIsNone(han.search(wiped.json()["billing_note"]))
        self.assertIn("does not stop billing", wiped.json()["billing_note"])

        chinese = self._register(confirm_adult=True)
        zh_headers = self._auth(chinese.json()["token"])
        zh_memories = self.client.get("/api/memories", headers=zh_headers).json()
        self.assertIn("免费版", zh_memories["plan_note"])
        self.client.post("/api/goals", headers=zh_headers, json={"title": "作品集"})
        zh_look = self.client.get("/api/transition/lookback?days=30", headers=zh_headers).json()
        self.assertIn("过去", zh_look["narrative"])
        self.assertIn("作品集", zh_look["narrative"])
        self.assertTrue(any(item["text"].startswith("写下目标") for item in zh_look["timeline"]))
        zh_delete = self.client.post("/api/account/delete", headers=zh_headers, json={
            "confirm": True, "password": "password123", "scope": "data"})
        self.assertIn("不会自动停扣", zh_delete.json()["billing_note"])

        voices = self.client.get("/api/characters?locale=en").json()
        offered = [person["id"] for person in voices["characters"]]
        self.assertEqual(offered, ["girl", "wan", "tong", "chen", "shuang", "an"])
        self.assertNotIn("wei", offered)
        self.assertNotIn("man", offered)
        names = [opt["name"] for person in voices["characters"]
                 for opt in person.get("voice_options") or []]
        self.assertNotIn("Vivid", names)
        self.assertNotIn("风情", names)
        self.assertNotIn("Gentle", names)
        self.assertNotIn("Steadier", names)

    def test_locale_query_overrides_account_and_errors_follow_it(self):
        han = re.compile(r"[\u4e00-\u9fff]")
        self.assertEqual(self.client.get("/api/memories").json()["detail"], "请先登录")
        self.assertEqual(
            self.client.get("/api/memories", headers={"Accept-Language": "en"}).json()["detail"],
            "Please log in.")
        self.assertEqual(self.client.get("/api/transition?locale=en").json()["detail"], "Please log in.")
        self.assertEqual(
            self.client.get("/api/transition?locale=zh-CN", headers={"Accept-Language": "en"}).json()["detail"],
            "请先登录")
        expired = self.client.get("/api/memories", headers={
            "Authorization": "Bearer not-a-real-token", "Accept-Language": "en"})
        self.assertIn("expired", expired.json()["detail"].lower())
        self.assertIn("登录已过期", self.client.get(
            "/api/memories", headers={"Authorization": "Bearer not-a-real-token"}).json()["detail"])

        registered = self._register(confirm_adult=True)
        token = registered.json()["token"]
        headers = self._auth(token)
        self.client.patch("/api/auth/profile", headers=headers, json={"locale": "zh-CN"})
        stayed = self.client.get(
            "/api/memories", headers={**headers, "Accept-Language": "en"}).json()
        self.assertIn("免费版", stayed["plan_note"])
        switched = self.client.get("/api/memories?locale=en", headers=headers).json()
        self.assertIn("free plan", switched["plan_note"].lower())
        self.assertIsNone(han.search(switched["plan_note"]))
        self.assertIn("免费版", self.client.get("/api/transition", headers=headers).json()["plan_note"])
        self.assertIsNone(han.search(
            self.client.get("/api/transition?locale=en", headers=headers).json()["plan_note"]))

        self.assertEqual(
            self.client.post("/api/memories?locale=en", headers=headers, json={"content": "  "}).json()["message"],
            "Memory text cannot be empty.")
        self.assertEqual(
            self.client.post("/api/memories", headers=headers, json={"content": ""}).json()["message"],
            "记忆内容不能为空")
        long_memory = self.client.post("/api/memories?locale=en", headers=headers, json={"content": "a" * 121})
        self.assertIsNone(han.search(long_memory.json()["message"]))
        self.assertIn("120", long_memory.json()["message"])
        blocked = self.client.post("/api/memories?locale=en", headers=headers, json={"content": "密码是abcd"})
        self.assertEqual(blocked.json()["code"], "SENSITIVE_BLOCKED")
        self.assertIsNone(han.search(blocked.json()["message"]))
        self.assertIn("敏感", self.client.post(
            "/api/memories", headers=headers, json={"content": "密码是abcd"}).json()["message"])
        kept = self.client.post("/api/memories", headers=headers, json={"content": "Keep this note as written"})
        self.assertEqual(kept.json()["memory"]["content"], "Keep this note as written")
        memory_id = kept.json()["memory"]["id"]
        self.assertEqual(
            self.client.post("/api/memories?locale=en", headers=headers,
                             json={"content": "Keep this note as written"}).json()["message"],
            "This memory is already saved.")
        self.assertEqual(
            self.client.patch(f"/api/memories/{memory_id}", headers=headers,
                              json={"content": ""}).json()["message"],
            "记忆内容不能为空")
        self.assertEqual(
            self.client.patch("/api/memories/99999999?locale=en", headers=headers,
                              json={"content": "missing"}).json()["message"],
            "Memory not found.")
        self.assertEqual(
            self.client.delete("/api/memories/99999999", headers=headers).json()["message"],
            "记忆不存在")

        real_session = chat_backend.SessionLocal

        class BoomSession:
            def __init__(self):
                self._db = real_session()

            def __getattr__(self, name):
                return getattr(self._db, name)

            def commit(self):
                raise RuntimeError("disk full secret")

        with patch.object(chat_backend, "SessionLocal", lambda: BoomSession()):
            failed_save = self.client.post("/api/memories?locale=en", headers=headers, json={
                "content": "this one should not stick"})
            failed_update = self.client.patch(
                f"/api/memories/{memory_id}?locale=en", headers=headers, json={"content": "changed"})
            failed_update_zh = self.client.patch(
                f"/api/memories/{memory_id}", headers=headers, json={"content": "changed again"})
            failed_delete = self.client.delete(f"/api/memories/{memory_id}?locale=en", headers=headers)
            failed_delete_zh = self.client.delete(f"/api/memories/{memory_id}", headers=headers)
            failed_goal = self.client.post("/api/goals?locale=en", headers=headers, json={"title": "New goal"})
            failed_direction = self.client.put("/api/transition?locale=en", headers=headers, json={
                "from_role": "Ops"})
        self.assertEqual(failed_save.json()["message"], "Could not save the memory.")
        self.assertNotIn("disk", failed_save.json()["message"])
        self.assertEqual(failed_update.json()["message"], "Could not update the memory.")
        self.assertEqual(failed_update_zh.json()["message"], "修改失败")
        self.assertEqual(failed_delete.json()["message"], "Could not delete the memory.")
        self.assertEqual(failed_delete_zh.json()["message"], "删除失败")
        self.assertEqual(failed_goal.json()["message"], "Could not save the goal.")
        self.assertEqual(failed_direction.json()["message"], "Could not save the direction.")

        listed = self.client.get("/api/memories", headers=headers).json()
        self.assertTrue(any(item["content"] == "Keep this note as written" for item in listed["memories"]))

        self.assertEqual(
            self.client.post("/api/goals?locale=en", headers=headers, json={"title": "  "}).json()["message"],
            "The goal title cannot be empty.")
        self.assertEqual(
            self.client.post("/api/goals", headers=headers, json={"title": ""}).json()["message"],
            "目标标题不能为空")
        created = self.client.post("/api/goals", headers=headers, json={"title": "作品集草稿"})
        goal_id = created.json()["goal"]["id"]
        self.assertEqual(created.json()["goal"]["title"], "作品集草稿")
        bad_status = self.client.patch(f"/api/goals/{goal_id}?locale=en", headers=headers, json={
            "status": "later"})
        self.assertIsNone(han.search(bad_status.json()["message"]))
        self.assertIn("active", bad_status.json()["message"])
        self.assertIn("状态", self.client.patch(
            f"/api/goals/{goal_id}", headers=headers, json={"status": "later"}).json()["message"])
        self.assertEqual(
            self.client.patch("/api/goals/99999999?locale=en", headers=headers, json={
                "title": "Missing"}).json()["message"],
            "Goal not found.")
        self.assertEqual(
            self.client.post(f"/api/goals/{goal_id}/checkins?locale=en", headers=headers, json={}).json()["message"],
            "Write a progress note, or set a new progress value.")
        self.assertIn("进展", self.client.post(
            f"/api/goals/{goal_id}/checkins", headers=headers, json={}).json()["message"])
        self.assertEqual(
            self.client.post("/api/goals/apply?locale=en", headers=headers, json={
                "action": "create"}).json()["message"],
            "This suggestion is incomplete, so it was not saved.")
        self.assertIn("不完整", self.client.post(
            "/api/goals/apply", headers=headers, json={"action": "create"}).json()["message"])
        self.assertEqual(
            self.client.post("/api/goals/apply?locale=en", headers=headers, json={
                "action": "note", "goal_id": 99999999, "note": "still here"}).json()["message"],
            "Goal not found, so the suggestion was not saved.")
        with patch.object(chat_backend, "SessionLocal", lambda: BoomSession()):
            failed_checkin = self.client.post(
                f"/api/goals/{goal_id}/checkins?locale=en", headers=headers, json={"note": "wrote this"})
            failed_apply = self.client.post("/api/goals/apply?locale=en", headers=headers, json={
                "action": "create", "title": "Another goal"})
            failed_goal_update = self.client.patch(
                f"/api/goals/{goal_id}?locale=en", headers=headers, json={"detail": "more"})
            failed_goal_delete = self.client.delete(f"/api/goals/99999998?locale=en", headers=headers)
        self.assertEqual(failed_checkin.json()["message"], "Could not save the check-in.")
        self.assertEqual(failed_apply.json()["message"], "The suggestion was not saved.")
        self.assertEqual(failed_goal_update.json()["message"], "Could not update the goal.")
        self.assertEqual(failed_goal_delete.json()["message"], "Goal not found.")

        lookback = self.client.get("/api/transition/lookback?days=30&locale=en", headers=headers).json()
        self.assertIn("作品集草稿", lookback["narrative"])
        self.assertIn("These are the records", lookback["narrative"])
        goal_line = next(item["text"] for item in lookback["timeline"] if item["kind"] == "goal")
        self.assertTrue(goal_line.startswith("Wrote the goal"))
        self.assertIn("作品集草稿", goal_line)

        viewer = type("UserView", (), {"locale": "", "client_id": "x", "id": 1, "is_guest": 0})()
        with patch.object(chat_backend, "require_user", return_value=viewer), \
                patch.object(chat_backend, "DB_READY", False):
            look_down = self.client.get("/api/transition/lookback?locale=en", headers=headers)
            look_down_zh = self.client.get("/api/transition/lookback", headers=headers)
            memories_down = self.client.get("/api/memories?locale=en", headers=headers)
        self.assertEqual(look_down.json()["message"], "Database is not ready.")
        self.assertEqual(look_down_zh.json()["message"], "数据库未就绪")
        self.assertEqual(memories_down.json()["message"], "Database is not ready.")

        self.assertEqual(
            self.client.post("/api/account/delete?locale=en", headers=headers, json={}).json()["message"],
            "Send confirm=true. You can export before deleting.")
        self.assertIn("confirm=true", self.client.post(
            "/api/account/delete", headers=headers, json={}).json()["message"])
        self.assertIn("请传", self.client.post(
            "/api/account/delete", headers=headers, json={}).json()["message"])
        wrong = self.client.post("/api/account/delete?locale=en", headers=headers, json={
            "confirm": True, "password": "not-the-password"})
        self.assertEqual(wrong.json()["code"], "PASSWORD_REQUIRED")
        self.assertIsNone(han.search(wrong.json()["message"]))
        self.assertIn("密码", self.client.delete(
            "/api/account/data", headers=headers, params={"confirm": True, "password": "nope"}).json()["message"])
        deleter = type("UserView", (), {
            "locale": "",
            "is_guest": 0,
            "password_hash": chat_backend.hash_password("password123"),
            "client_id": "x",
            "id": 1,
        })()
        with patch.object(chat_backend, "require_user", return_value=deleter), \
                patch.object(chat_backend, "DB_READY", False):
            delete_down = self.client.post("/api/account/delete?locale=en", headers=headers, json={
                "confirm": True, "password": "password123"})
            delete_down_zh = self.client.delete(
                "/api/account", headers=headers, params={"confirm": True, "password": "password123"})
        self.assertEqual(delete_down.json()["message"], "Database is not ready.")
        self.assertEqual(delete_down_zh.json()["message"], "数据库未就绪")

        gone_user = self._register(confirm_adult=True)
        gone_token = gone_user.json()["token"]
        gone_id = gone_user.json()["client_id"]
        db = chat_backend.SessionLocal()
        try:
            row = db.query(chat_backend.User).filter_by(client_id=gone_id).first()
            db.delete(row)
            db.commit()
        finally:
            db.close()
        self.assertIn("does not exist", self.client.get(
            "/api/memories?locale=en", headers=self._auth(gone_token)).json()["detail"].lower())
        self.assertIn("账号不存在", self.client.get(
            "/api/memories", headers=self._auth(gone_token)).json()["detail"])

        guest = self.client.post("/api/auth/guest", json={"confirm_adult": True}).json()
        guest_db = chat_backend.SessionLocal()
        try:
            guest_row = guest_db.query(chat_backend.User).filter_by(client_id=guest["client_id"]).first()
            guest_row.guest_expires_at = datetime.datetime.utcnow() - datetime.timedelta(hours=2)
            guest_db.commit()
        finally:
            guest_db.close()
        with patch.object(chat_backend, "_purge_expired_guests", lambda db: None):
            ended = self.client.get("/api/memories?locale=en", headers=self._auth(guest["token"]))
            ended_zh = self.client.get("/api/memories", headers=self._auth(guest["token"]))
        self.assertIn("demo has ended", ended.json()["detail"].lower())
        self.assertIn("试用已结束", ended_zh.json()["detail"])

        original_limit = chat_backend.GUEST_MESSAGE_LIMIT
        chat_backend.GUEST_MESSAGE_LIMIT = 0
        try:
            fresh = self.client.post("/api/auth/guest", json={"confirm_adult": True}).json()
            limited = self.client.post("/api/chat", headers=self._auth(fresh["token"]), json={
                "user_message": "hello", "locale": "en", "voice_enabled": False})
            limited_zh = self.client.post("/api/chat", headers=self._auth(fresh["token"]), json={
                "user_message": "你好", "voice_enabled": False})
        finally:
            chat_backend.GUEST_MESSAGE_LIMIT = original_limit
        self.assertEqual(limited.json()["code"], "GUEST_LIMIT")
        self.assertIsNone(han.search(limited.json()["message"]))
        self.assertIsNone(han.search(limited.json()["disclaimer"]))
        self.assertIn("试用", limited_zh.json()["message"])

        original_image = chat_backend.MAX_IMAGE_B64
        chat_backend.MAX_IMAGE_B64 = 8
        try:
            too_big = self.client.post("/api/chat", headers=headers, json={
                "user_message": "see", "locale": "en", "voice_enabled": False,
                "image_data": "data:image/png;base64,abcdefghij"})
            too_big_zh = self.client.post("/api/chat", headers=headers, json={
                "user_message": "看图", "voice_enabled": False,
                "image_data": "data:image/png;base64,abcdefghij"})
        finally:
            chat_backend.MAX_IMAGE_B64 = original_image
        self.assertEqual(too_big.status_code, 413)
        self.assertIsNone(han.search(too_big.json()["detail"]))
        self.assertIn("图片", too_big_zh.json()["detail"])

        self.assertEqual(
            self.client.get("/api/voice-preview/missing-character?locale=en").json()["message"],
            "Character not found.")
        self.assertEqual(
            self.client.get("/api/voice-preview/missing-character").json()["message"], "角色不存在")
        real_isfile = os.path.isfile

        def hide_preview(path):
            if "preview_" in os.path.basename(str(path)):
                return False
            return real_isfile(path)

        with patch("os.path.isfile", side_effect=hide_preview), \
                patch.object(chat_backend, "run_tts_in_thread", side_effect=RuntimeError("no network")):
            preview = self.client.get("/api/voice-preview/girl?locale=en")
            preview_zh = self.client.get("/api/voice-preview/girl")
        self.assertEqual(preview.json()["message"], "Could not generate the preview.")
        self.assertEqual(preview_zh.json()["message"], "试听生成失败")
        self.assertNotIn("network", preview.json()["message"])

        with patch.object(chat_backend, "stripe_ready", return_value=False):
            stripe_en = self.client.post("/api/stripe/create-checkout-session", json={
                "client_id": "ui-only", "locale": "en"})
            stripe_zh = self.client.post("/api/stripe/create-checkout-session", json={
                "client_id": "ui-only"})
            stripe_header = self.client.post(
                "/api/stripe/create-checkout-session",
                json={"client_id": "ui-only"},
                headers={"Accept-Language": "en"})
        self.assertEqual(stripe_en.json()["code"], "STRIPE_NOT_CONFIGURED")
        self.assertIsNone(han.search(stripe_en.json()["message"]))
        self.assertIn("not configured", stripe_en.json()["message"].lower())
        self.assertIn("尚未配置", stripe_zh.json()["message"])
        self.assertIsNone(han.search(stripe_header.json()["message"]))

    def test_english_export_and_unconfirmed_chat_memories(self):
        han = re.compile(r"[\u4e00-\u9fff]")
        english_user = self.client.post("/api/auth/register", json={
            "email": "export-en@example.com",
            "password": "password123",
            "confirm_adult": True,
            "locale": "en",
        })
        headers = self._auth(english_user.json()["token"])
        self.client.post("/api/memories", headers=headers, json={
            "category": "work", "content": "作品集草稿保持原文"})
        exported = self.client.get("/api/account/export", headers=headers).json()
        self.assertEqual(exported["locale"], "en")
        self.assertIn("AI companion", exported["disclaimer"])
        self.assertIsNone(han.search(exported["disclaimer"]))
        self.assertTrue(exported["markdown"].startswith("# My companion data export"))
        self.assertIn("Exported at:", exported["markdown"])
        self.assertIn("作品集草稿保持原文", exported["markdown"])
        self.assertNotIn("我的陪伴数据导出", exported["markdown"])
        self.assertNotIn("导出时间", exported["markdown"])
        self.assertNotIn("记于", exported["markdown"])
        markdown = self.client.get("/api/account/export?format=markdown", headers=headers)
        self.assertIn("My companion data export", markdown.text)
        self.assertNotIn("我的陪伴数据导出", markdown.text)

        chinese = self._register(confirm_adult=True)
        zh_headers = self._auth(chinese.json()["token"])
        self.client.post("/api/goals", headers=zh_headers, json={"title": "导出用的中文目标"})
        zh_export = self.client.get("/api/account/export", headers=zh_headers).json()
        self.assertIn("# 我的陪伴数据导出", zh_export["markdown"])
        self.assertIn("导出时间", zh_export["markdown"])
        self.assertIn("导出用的中文目标", zh_export["markdown"])
        self.assertIn("我是 AI 陪伴", zh_export["disclaimer"])
        overridden = self.client.get("/api/account/export?locale=en", headers=zh_headers).json()
        self.assertEqual(overridden["locale"], "en")
        self.assertIsNone(han.search(overridden["disclaimer"]))
        self.assertIn("导出用的中文目标", overridden["markdown"])

        viewer_en = type("UserView", (), {"locale": "zh-CN", "client_id": "x", "id": 1, "is_guest": 0})()
        viewer_zh = type("UserView", (), {"locale": "zh-CN", "client_id": "x", "id": 1, "is_guest": 0})()
        with patch.object(chat_backend, "require_user", return_value=viewer_en), \
                patch.object(chat_backend, "DB_READY", False):
            not_ready = self.client.get("/api/account/export?locale=en", headers=headers)
        with patch.object(chat_backend, "require_user", return_value=viewer_zh), \
                patch.object(chat_backend, "DB_READY", False):
            not_ready_zh = self.client.get("/api/account/export", headers=zh_headers)
        self.assertEqual(not_ready.json()["message"], "Database is not ready.")
        self.assertEqual(not_ready_zh.json()["message"], "数据库未就绪")

        kept = self.client.post("/api/memories", headers=headers, json={
            "category": "goal", "content": "Keep this written memory"})
        kept_id = kept.json()["memory"]["id"]
        created = datetime.datetime.utcnow()
        db = chat_backend.SessionLocal()
        try:
            stale = chat_backend.UserMemory(
                category="work",
                content="Leaving retail for product operations",
                source="auto",
                client_id=english_user.json()["client_id"],
                created_at=created,
                updated_at=created + datetime.timedelta(milliseconds=40),
            )
            db.add(stale)
            db.commit()
            db.refresh(stale)
            stale_id = stale.id
        finally:
            db.close()
        listed = self.client.get("/api/memories?locale=en", headers=headers).json()
        shown = next(item for item in listed["memories"] if item["id"] == stale_id)
        self.assertEqual(shown["updated_at"], shown["created_at"])
        self.assertTrue(shown["confirmed"])
        self.assertTrue(any(item["id"] == kept_id for item in listed["memories"]))

        original = chat_backend.AUTO_EXTRACT
        chat_backend.AUTO_EXTRACT = True
        try:
            payload = json.dumps([{
                "category": "event",
                "content": "One portfolio case rewrite is still unfinished.",
            }])
            with patch.object(chat_backend.client_chat.chat.completions, "create",
                              return_value=_reply_raw(payload)):
                chat_backend.extract_memories_async(
                    "I am stuck rewriting one portfolio case.",
                    english_user.json()["client_id"],
                    "en",
                )
        finally:
            chat_backend.AUTO_EXTRACT = original
        after = self.client.get("/api/memories?locale=en", headers=headers).json()
        self.assertFalse(any("unfinished" in item["content"] for item in after["memories"]))
        self.assertTrue(any(item["content"] == "Keep this written memory" for item in after["memories"]))
        suggestion = next(item for item in after["suggestions"] if "unfinished" in item["content"])
        self.assertEqual(suggestion["status"], "pending")
        self.assertFalse(suggestion["counts"])
        self.assertEqual(suggestion["updated_at"], suggestion["created_at"])
        self.assertIsNone(han.search(suggestion["content"]))
        prompt = chat_backend.build_system_prompt(
            "girl", "portfolio", "push", english_user.json()["client_id"], locale="en")
        self.assertNotIn("unfinished", prompt)
        self.assertIn("Keep this written memory", prompt)
        confirmed = self.client.post(
            f"/api/memories/{suggestion['id']}/confirm?locale=en", headers=headers)
        self.assertEqual(confirmed.json()["memory"]["source"], "auto")
        self.assertTrue(confirmed.json()["memory"]["confirmed"])
        self.assertEqual(
            confirmed.json()["memory"]["updated_at"], confirmed.json()["memory"]["created_at"])
        visible = self.client.get("/api/memories", headers=headers).json()
        self.assertTrue(any(item["id"] == suggestion["id"] for item in visible["memories"]))
        self.assertTrue(any(item["id"] == kept_id for item in visible["memories"]))
        history = self.client.get("/api/history", headers=headers).json()
        self.assertEqual(history["messages"], [])
        self.assertNotIn("You are back", json.dumps(history))

        with patch.object(chat_backend, "ds_tts_key", return_value=""):
            asr_en = self.client.post("/api/asr", json={
                "audio": "data:audio/webm;base64,AAAA", "locale": "en"})
            asr_zh = self.client.post("/api/asr", json={"audio": "data:audio/webm;base64,AAAA"})
        self.assertEqual(asr_en.status_code, 503)
        self.assertIsNone(han.search(asr_en.json()["detail"]))
        self.assertIn("语音识别未配置", asr_zh.json()["detail"])
        with patch.object(chat_backend, "ds_tts_key", return_value="present-not-called"):
            bad_audio = self.client.post("/api/asr", json={"audio": "not-audio", "locale": "en"})
        self.assertEqual(bad_audio.status_code, 400)
        self.assertIsNone(han.search(bad_audio.json()["detail"]))

        with patch.object(chat_backend, "_ds_tts", return_value=False) as paid:
            free_preview = self.client.post(
                "/api/tts-audition?locale=en", headers=headers, json={"voice": "longyuan_v2"})
            self.assertEqual(free_preview.status_code, 403)
            self.assertEqual(free_preview.json()["code"], "PRO_REQUIRED")
            self.assertIsNone(han.search(free_preview.json()["message"]))
            with patch.object(chat_backend, "_premium_user", return_value=True), \
                    patch.object(chat_backend, "ds_tts_key", return_value=""):
                missing_key = self.client.post(
                    "/api/tts-audition?locale=en", headers=headers, json={"voice": "longyuan_v2"})
            self.assertEqual(missing_key.json()["message"], "Voice preview is not configured.")
            with patch.object(chat_backend, "_premium_user", return_value=True), \
                    patch.object(chat_backend, "ds_tts_key", return_value="test-key"), \
                    patch.object(chat_backend, "decide_tts", return_value={
                        "allow_paid": False, "reason": "quota_exhausted", "period": "2026-12"}):
                blocked = self.client.post(
                    "/api/tts-audition?locale=en", headers=headers, json={"voice": "longyuan_v2"})
            self.assertEqual(blocked.json()["code"], "QUOTA_EXHAUSTED")
            self.assertIsNone(han.search(blocked.json()["message"]))
            self.assertIn("No paid voice", blocked.json()["message"])
            paid.assert_not_called()

    def test_spoken_voice_follows_locale_and_stays_adult(self):
        blocked = ("Xiaoyi", "liaoning", "shaanxi", "Yunxia")
        female = {"girl", "wan", "tong", "shuang"}
        male = {"chen", "an"}
        self.assertEqual(set(chat_backend.CHARACTERS), female | male)
        self.assertNotIn("wei", chat_backend.CHARACTERS)
        self.assertNotIn("man", chat_backend.CHARACTERS)
        female_zh = {
            "zh-CN-XiaoxiaoNeural", "zh-TW-HsiaoChenNeural",
            "en-US-AvaMultilingualNeural", "en-US-EmmaMultilingualNeural",
        }
        male_zh = {"zh-CN-YunyangNeural", "zh-TW-YunJheNeural", "zh-CN-YunjianNeural"}
        for char_id, config in chat_backend.CHARACTERS.items():
            self.assertFalse(any(token in config["voice"] for token in blocked), char_id)
            self.assertTrue(config["voice_en"].startswith("en-"), char_id)
            self.assertNotIn("东北", config["persona"])
            if char_id in female:
                self.assertIn(config["voice"], female_zh, char_id)
            if char_id in male:
                self.assertIn(config["voice"], male_zh, char_id)
            self.assertNotIn("风情", str(config.get("voice_options") or ""))
        self.assertNotEqual(
            chat_backend.CHARACTERS["girl"]["voice_en"],
            chat_backend.CHARACTERS["chen"]["voice_en"])
        self.assertGreaterEqual(int(chat_backend.CHARACTERS["an"]["rate"].rstrip("%")), -4)
        self.assertEqual(chat_backend.CHARACTERS["girl"]["rate"], "-5%")
        self.assertEqual(chat_backend.CHARACTERS["chen"]["rate_en"], "-4%")
        zh_voices = [config["voice"] for config in chat_backend.CHARACTERS.values()]
        en_voices = [config["voice_en"] for config in chat_backend.CHARACTERS.values()]
        self.assertEqual(len(zh_voices), len(set(zh_voices)))
        self.assertEqual(len(en_voices), len(set(en_voices)))
        self.assertEqual(chat_backend.CHARACTERS["girl"]["voice"], "zh-CN-XiaoxiaoNeural")
        self.assertEqual(chat_backend.CHARACTERS["wan"]["voice"], "zh-TW-HsiaoChenNeural")
        self.assertEqual(chat_backend.CHARACTERS["tong"]["voice"], "en-US-AvaMultilingualNeural")
        self.assertEqual(chat_backend.CHARACTERS["tong"]["rate"], "+1%")
        self.assertEqual(chat_backend.CHARACTERS["tong"]["pitch"], "+0Hz")
        self.assertEqual(chat_backend.CHARACTERS["chen"]["voice"], "zh-TW-YunJheNeural")
        self.assertEqual(chat_backend.CHARACTERS["shuang"]["voice"], "en-US-EmmaMultilingualNeural")
        self.assertEqual(chat_backend.CHARACTERS["shuang"]["rate"], "+2%")
        self.assertEqual(chat_backend.CHARACTERS["shuang"]["pitch"], "-4Hz")
        self.assertEqual(chat_backend.CHARACTERS["an"]["voice"], "zh-CN-YunyangNeural")
        self.assertEqual(chat_backend.CHARACTERS["girl"]["voice_en"], "en-US-AvaNeural")
        self.assertEqual(chat_backend.CHARACTERS["wan"]["voice_en"], "en-US-MichelleNeural")
        self.assertEqual(chat_backend.CHARACTERS["tong"]["voice_en"], "en-US-EmmaNeural")
        self.assertEqual(chat_backend.CHARACTERS["chen"]["voice_en"], "en-US-AndrewNeural")
        self.assertEqual(chat_backend.CHARACTERS["shuang"]["voice_en"], "en-US-AriaNeural")
        self.assertEqual(chat_backend.CHARACTERS["an"]["voice_en"], "en-US-BrianNeural")
        self.assertNotIn("zh-TW-HsiaoYuNeural", zh_voices)
        self.assertNotIn("zh-CN-XiaoyiNeural", zh_voices)
        self.assertNotIn("zh-CN-YunxiaNeural", zh_voices)
        self.assertFalse(any(voice.startswith("zh-HK-") for voice in zh_voices))
        self.assertEqual(
            chat_backend.CHARACTERS["tong"]["preview"],
            "昨天说好的那一小步，做了吗？做了就值得记一笔。",
        )
        self.assertEqual(
            chat_backend.CHARACTERS["shuang"]["preview"],
            "别给拖延起名字了。说说今天到底卡在哪一步。",
        )
        self.assertEqual(chat_backend.offered_character_id("wei"), "girl")
        self.assertEqual(chat_backend.offered_character_id("man"), "girl")

        heard = []

        def fake_edge(text, path, voice, rate, pitch):
            heard.append((text, voice, rate, pitch))
            with open(path, "wb") as handle:
                handle.write(b"c" * 1200)

        registered = self._register(confirm_adult=True, locale="en")
        headers = self._auth(registered.json()["token"])
        if os.path.isdir(chat_backend.AUDIO_DIR):
            for name in os.listdir(chat_backend.AUDIO_DIR):
                if name.startswith("preview_girl_") or name.startswith("preview_chen_"):
                    os.remove(os.path.join(chat_backend.AUDIO_DIR, name))
        with patch.object(chat_backend, "_edge_tts_save", fake_edge), \
                patch.object(chat_backend, "_ds_tts", side_effect=AssertionError("paid tts")), \
                patch.object(chat_backend, "_sf_tts", side_effect=AssertionError("paid tts")), \
                patch.object(chat_backend.client_chat.chat.completions, "create",
                             return_value=_reply("Start with the stuck step.")):
            preview_en = self.client.get("/api/voice-preview/girl?locale=en")
            preview_zh = self.client.get("/api/voice-preview/girl?locale=zh-CN")
            chat_en = self.client.post("/api/chat", headers=headers, json={
                "user_message": "Where should I start?",
                "character_id": "girl",
                "locale": "en",
                "voice_enabled": True,
            })
            chat_zh = self.client.post("/api/chat", headers=headers, json={
                "user_message": "先看哪一步",
                "character_id": "girl",
                "locale": "zh-CN",
                "voice_enabled": True,
            })
        self.assertEqual(preview_en.status_code, 200)
        self.assertEqual(preview_en.headers.get("x-voice-engine"), "edge")
        self.assertEqual(preview_zh.status_code, 200)
        self.assertEqual(chat_en.json()["voice"]["engine"], "edge")
        self.assertEqual(chat_zh.json()["voice"]["engine"], "edge")
        voices = [item[1] for item in heard]
        texts = [item[0] for item in heard]
        self.assertIn("en-US-AvaNeural", voices)
        self.assertIn("zh-CN-XiaoxiaoNeural", voices)
        self.assertTrue(any(text.startswith("We can start") for text in texts))
        self.assertTrue(any("你回来了" in text for text in texts))
        self.assertIn("Start with the stuck step.", texts)

        self._grant_pro(registered.json()["client_id"])
        if os.path.isdir(chat_backend.AUDIO_DIR):
            for name in os.listdir(chat_backend.AUDIO_DIR):
                if name.startswith("preview_chen_"):
                    os.remove(os.path.join(chat_backend.AUDIO_DIR, name))
        heard.clear()
        with patch.object(chat_backend, "_edge_tts_save", fake_edge), \
                patch.object(chat_backend, "_ds_tts", side_effect=AssertionError("paid tts")), \
                patch.object(chat_backend, "_sf_tts", side_effect=AssertionError("paid tts")), \
                patch.object(chat_backend.client_chat.chat.completions, "create",
                             return_value=_reply("Keep the next step small.")):
            pro_en = self.client.post("/api/chat", headers=headers, json={
                "user_message": "What is the next step?",
                "character_id": "chen",
                "locale": "en",
                "voice_enabled": True,
            })
            preview_pro = self.client.get(
                "/api/voice-preview/chen?locale=en", headers=headers)
        self.assertEqual(pro_en.json()["voice"]["engine"], "edge")
        self.assertEqual(preview_pro.status_code, 200)
        self.assertEqual(preview_pro.headers.get("x-voice-engine"), "edge")
        self.assertTrue(heard)
        self.assertTrue(all(item[1].startswith("en-") for item in heard))
        self.assertEqual(self._used_chars(registered.json()["client_id"]), 0)

        old = self._register(confirm_adult=True)
        old_headers = self._auth(old.json()["token"])
        db = chat_backend.SessionLocal()
        try:
            db.add(chat_backend.ChatHistory(
                character="wei", role="user", content="旧的薇对话还在",
                client_id=old.json()["client_id"]))
            db.add(chat_backend.UserMemory(
                category="work", content="旧记忆不删", source="manual",
                client_id=old.json()["client_id"]))
            db.commit()
        finally:
            db.close()
        history = self.client.get("/api/history?character_id=wei", headers=old_headers).json()
        self.assertTrue(any(item["content"] == "旧的薇对话还在" for item in history["messages"]))
        memories = self.client.get("/api/memories", headers=old_headers).json()
        self.assertTrue(any(item["content"] == "旧记忆不删" for item in memories["memories"]))
        with patch.object(chat_backend.client_chat.chat.completions, "create",
                          return_value=_reply("先从卡住的那一步开始。")):
            moved = self.client.post("/api/chat", headers=old_headers, json={
                "user_message": "我还选着薇", "character_id": "wei", "voice_enabled": False})
        self.assertEqual(moved.json()["status"], "success")
        girl_history = self.client.get("/api/history?character_id=girl", headers=old_headers).json()
        self.assertTrue(any(item["content"] == "我还选着薇" for item in girl_history["messages"]))
        def fake_edge(text, path, voice, rate, pitch):
            with open(path, "wb") as handle:
                handle.write(b"d" * 1200)

        with patch.object(chat_backend, "_edge_tts_save", fake_edge), \
                patch.object(chat_backend, "_ds_tts", side_effect=AssertionError("paid tts")):
            wei_preview = self.client.get("/api/voice-preview/wei?locale=zh-CN")
            man_preview = self.client.get("/api/voice-preview/man?locale=en")
        self.assertEqual(wei_preview.status_code, 200)
        self.assertEqual(wei_preview.headers.get("x-voice-engine"), "edge")
        self.assertEqual(man_preview.status_code, 200)
        self.assertEqual(man_preview.headers.get("x-voice-engine"), "edge")

    def test_career_questions_use_records_and_stay_honest(self):
        previous_search = os.environ.pop("TAVILY_API_KEY", None)
        registered = self._register(locale="zh-CN")
        headers = self._auth(registered.json()["token"])
        self.client.put("/api/transition", headers=headers, json={
            "from_role": "财务", "to_role": "企业数字化", "context_note": "在职"})
        created = self.client.post("/api/goals", headers=headers, json={
            "title": "写出转型第一步", "progress": 0})
        goal_id = created.json()["goal"]["id"]
        self.client.post(f"/api/goals/{goal_id}/checkins", headers=headers, json={
            "note": "还没开始，卡在不知道先学什么", "progress": 0})
        uploaded = self.client.post("/api/career/documents", headers=headers, json={
            "kind": "resume", "filename": "resume.txt",
            "text": "财务分析 Excel 预算",
        })
        self.assertEqual(uploaded.json()["status"], "success")
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "jd", "filename": "jd.txt",
            "text": "企业数字化 Excel SQL 流程",
        })
        def _no_model(**kwargs):
            raise RuntimeError("model mocked off")

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_no_model):
            fallback = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "领导不认可我的成绩，怎么沟通",
            }).json()
        self.assertEqual(fallback["advice_source"], "unavailable")
        self.assertEqual(fallback["options"], [])
        self.assertEqual(fallback["next_step"], "")
        self.assertIn("不可用", fallback["advice_note"])

        def _coach(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "problem_type" in system and "Classify" in system or "给这个职业问题分类" in system:
                return _reply_raw('{"problem_type":"workplace"}')
            if "Compare the resume" in system or "比较简历和职位描述" in system:
                return _reply_raw(json.dumps({
                    "shared": ["Excel"],
                    "missing_from_resume": ["SQL"],
                    "only_in_resume": ["预算"],
                }, ensure_ascii=False))
            payload = {
                "problem_type": "workplace",
                "known": ["已记录方向是财务到企业数字化"],
                "missing": ["还没写领导要看的证据"],
                "options": [{"option": "先写一页绩效说明", "tradeoff": "对方仍可能不认同"}],
                "next_step": "今晚写一页绩效说明",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_coach):
            coached = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "领导不认可我的成绩，怎么沟通",
            }).json()
        self.assertEqual(coached["advice_source"], "model")
        self.assertEqual(coached["next_step"], "今晚写一页绩效说明")
        self.assertEqual(coached["options"][0]["option"], "先写一页绩效说明")

        desk_guard = patch.object(
            chat_backend.client_chat.chat.completions, "create",
            side_effect=RuntimeError("model mocked off"))
        desk_guard.start()
        intake = self.client.post("/api/career/intake", headers=headers, json={
            "from_role": "财务", "to_role": "企业数字化",
            "question": "我想从财务转去做企业数字化，但不知道从哪开始",
        }).json()
        self.assertEqual(intake["status"], "success")
        self.assertEqual(intake["transition"]["to_role"], "企业数字化")
        self.assertNotIn("search_snippets", intake)
        self.assertIn("search_sources", intake)
        analyzed = self.client.post("/api/career/analyze", headers=headers, json={
            "question": "我想从财务转去做企业数字化，但不知道从哪开始",
        }).json()
        self.assertEqual(analyzed["advice_source"], "unavailable")
        self.assertTrue(any("财务" in item for item in analyzed["known"]))
        self.assertEqual(analyzed["options"], [])
        self.assertEqual(analyzed["next_step"], "")
        self.assertNotIn("方向、转岗", analyzed.get("clarifying_question") or "")
        self.assertEqual(analyzed["search"], "unavailable")
        self.assertNotIn("不要声称已经搜索过", analyzed["search_note"])
        self.assertIn("联网搜索", analyzed["search_note"])
        self.assertEqual(analyzed["salary_data"], "unavailable")

        gap = self.client.post("/api/career/analyze", headers=headers, json={
            "question": "这份简历和职位描述差在哪",
        }).json()
        self.assertEqual(gap["advice_source"], "unavailable")
        self.assertIsNone(gap["comparison"])
        self.assertTrue(any("财务分析 Excel 预算" in item for item in gap["known"]))
        self.assertTrue(any(item.startswith("简历原文：") for item in gap["known"]))
        self.assertTrue(any(item.startswith("职位描述原文：") for item in gap["known"]))
        self.assertFalse(any(item.startswith("resume原文：") or item.startswith("jd原文：") for item in gap["known"]))
        for item in gap["known"]:
            if item.startswith("简历原文：") or item.startswith("职位描述原文："):
                self.assertLessEqual(len(item.split("：", 1)[1]), 160)
                self.assertNotIn("\n", item)
        desk_guard.stop()

        captured = {}

        def _capture(**kwargs):
            captured["messages"] = kwargs.get("messages")
            captured["tools"] = kwargs.get("tools")
            return _reply("已知你在财务，目标是企业数字化。下一步先写出差距。")

        questions = (
            "我想从财务转去做企业数字化，但不知道从哪开始",
            "不知道自己适合做什么工作",
            "我想涨薪，怎么谈",
            "我想学一门技能，从哪学起",
            "考证有没有用",
            "领导不认可我的成绩，怎么沟通",
        )
        for question in questions:
            with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_capture):
                chat = self.client.post("/api/chat", headers=headers, json={
                    "user_message": question, "voice_enabled": False})
            body = chat.json()
            self.assertEqual(body["status"], "success")
            self.assertEqual(body["mode"], "push")
            self.assertEqual(body["career"]["advice_source"], "unavailable")
            self.assertEqual(body["career"]["options"], [])
            self.assertIn("还没开始，卡在不知道先学什么", captured["messages"][0]["content"])
            tool_names = [item["function"]["name"] for item in captured["tools"]]
            self.assertNotIn("get_weather", tool_names)
            self.assertNotIn("search_web", tool_names)
            self.assertIn("不要声称已经搜索过", captured["messages"][0]["content"])
            self.assertNotIn("问题类型：none", captured["messages"][0]["content"])
            self.assertNotIn("缺少：", captured["messages"][0]["content"])
            self.assertNotIn("下一步：", captured["messages"][0]["content"])

        def _compare_fails(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"resume"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                return _reply_raw("not-json")
            payload = {
                "problem_type": "resume",
                "known": ["简历写了财务分析 Excel 预算"],
                "missing": ["还没对照职位描述改一条经历"],
                "options": [{"option": "先改一条经历", "tradeoff": "需要对照职位描述"}],
                "next_step": "今晚改一条经历",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_compare_fails):
            continued = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "这份简历和职位描述差在哪",
            }).json()
        self.assertEqual(continued["advice_source"], "model")
        self.assertEqual(continued["next_step"], "今晚改一条经历")
        self.assertIsNone(continued["comparison"])

        coach_calls = {"n": 0}

        def _retry_then_keep(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"workplace"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                return _reply_raw(json.dumps({
                    "shared": [{"item": "Excel", "resume_quote": "Excel", "jd_quote": "Excel"}],
                    "missing_from_resume": [{"item": "SQL", "jd_quote": "SQL"}],
                    "only_in_resume": [{"item": "预算", "resume_quote": "预算"}],
                }, ensure_ascii=False))
            coach_calls["n"] += 1
            if coach_calls["n"] == 1:
                return _reply_raw('{"known":["先看记录"],"missing":[],"options":[],"next_step":""}')
            payload = {
                "problem_type": "workplace",
                "known": ["已记录方向是财务到企业数字化"],
                "missing": ["还没写领导要看的证据"],
                "options": [{"option": "先写一页绩效说明", "tradeoff": "对方仍可能不认同"}],
                "next_step": "今晚写一页绩效说明",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_retry_then_keep):
            retried = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "领导不认可我的成绩，怎么沟通",
            }).json()
        self.assertEqual(coach_calls["n"], 2)
        self.assertEqual(retried["advice_source"], "model")
        self.assertEqual(retried["next_step"], "今晚写一页绩效说明")
        self.assertIsNone(retried["comparison"])

        def _always_bad_coach(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"layoff"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                return _reply_raw(json.dumps({
                    "shared": [{"item": "Excel", "resume_quote": "Excel", "jd_quote": "Excel"}],
                    "missing_from_resume": [{"item": "SQL", "jd_quote": "SQL"}],
                    "only_in_resume": [{"item": "预算", "resume_quote": "预算"}],
                }, ensure_ascii=False))
            return _reply_raw(
                '{"known":["可以去华为公司试试"],"missing":[],'
                '"options":[{"option":"去谈","tradeoff":"快"}],'
                '"next_step":"按市场平均年薪 80 万去要价"}'
            )

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_always_bad_coach):
            kept = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "公司让我签竞业协议，我该签吗",
            }).json()
        self.assertEqual(kept["advice_source"], "unavailable")
        self.assertEqual(kept["problem_type"], "unclear")
        self.assertIsNone(kept["comparison"])
        self.assertEqual(kept["options"], [])

        offer_prompts = []

        def _offer(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"direction"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                raise AssertionError("offer question should not compare saved documents")
            offer_prompts.append(system)
            payload = {
                "problem_type": "salary",
                "known": ["对方拿到了两个 offer，细节还没写"],
                "missing": ["两个 offer 的岗位、地点和截止日期还没写"],
                "options": [{"option": "先把两个 offer 的条件列成两列", "tradeoff": "还不能替对方做决定"}],
                "next_step": "今晚把两个 offer 的岗位、地点和截止日期列成两列",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_offer):
            offer = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "拿到两个offer怎么选",
            }).json()
        self.assertEqual(offer["advice_source"], "model")
        self.assertTrue(offer_prompts)
        self.assertNotIn("企业数字化 Excel SQL 流程", offer_prompts[0])
        self.assertNotIn("财务分析 Excel 预算", offer_prompts[0])
        self.assertNotIn("jd.txt", offer_prompts[0])
        self.assertNotIn("resume.txt", offer_prompts[0])
        self.assertNotIn("大客户经理", offer.get("next_step") or "")
        self.assertFalse(any("jd.txt" in item or "resume.txt" in item for item in offer.get("known") or []))

        next_prompts = []

        def _next_job(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"direction"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                raise AssertionError("open next-job question should not compare the saved JD")
            next_prompts.append(system)
            payload = {
                "problem_type": "direction",
                "known": ["简历原文：财务分析 Excel 预算", "jd原文：企业数字化 Excel SQL 流程"],
                "missing": ["下一份工作的方向还没写清"],
                "options": [{"option": "对照已上传的职位描述核对简历", "tradeoff": "还没选定方向"}],
                "next_step": "对照已上传的职位描述，逐条核对简历中能证明的经历，并列出需要补齐的技能或项目证据。",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_next_job):
            nxt = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "我想离职但不知道下一份做什么",
            }).json()
        self.assertEqual(nxt["advice_source"], "model")
        self.assertTrue(next_prompts)
        self.assertIn("财务分析 Excel 预算", next_prompts[0])
        self.assertNotIn("企业数字化 Excel SQL 流程", next_prompts[0])
        self.assertIsNone(nxt["comparison"])
        self.assertNotIn("职位描述", nxt.get("next_step") or "")
        self.assertIn("方向", nxt.get("next_step") or "")
        self.assertFalse(any("职位描述" in item or item.startswith("jd原文：") for item in nxt.get("known") or []))
        self.assertTrue(any("简历" in item for item in nxt.get("known") or []))

        interview_prompts = []

        def _interview(**kwargs):
            system = kwargs["messages"][0]["content"]
            interview_prompts.append(system)
            if "审阅这段面试练习回答" in system or "Review this interview" in system:
                return _reply_raw(
                    "```json\n"
                    '{"clear":"回答给了核对工时的例子","present":["动作","结果",1],'
                    '"missing":"没有写结果","relevance":"maybe","next_step":"补上结果再答一次"}'
                    "\n```"
                )
            return _reply_raw(
                'Sure.\n```json\n{"question":"请用一件真事说明你如何核对工时。",'
                '"answer":"示范回答","documents":[]}\n```'
            )

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_interview):
            started = self.client.post("/api/career/interview", headers=headers, json={
                "action": "start", "role": "财务", "locale": "zh-CN"}).json()
            answered = self.client.post("/api/career/interview", headers=headers, json={
                "action": "answer",
                "question": started["question"],
                "answer": "我逐项核对了工时，材料一次通过。",
                "locale": "zh-CN",
            }).json()
        self.assertEqual(started["advice_source"], "model")
        self.assertEqual(started["question"], "请用一件真事说明你如何核对工时。")
        self.assertTrue(any("面试练习题" in prompt for prompt in interview_prompts))
        self.assertTrue(any("审阅这段面试练习回答" in prompt for prompt in interview_prompts))
        self.assertFalse(any("Write one interview practice question" in prompt for prompt in interview_prompts))
        self.assertEqual(answered["advice_source"], "model")
        self.assertEqual(answered["present"], ["动作", "结果"])
        self.assertEqual(answered["missing"], [])
        self.assertEqual(answered["relevance"], "unchecked")

        def _review_without_clear(**kwargs):
            return _reply_raw(json.dumps({
                "present": ["situation", "action"],
                "missing": ["result"],
                "relevance": "related",
                "next_step": "Answer again and add the result.",
            }, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_review_without_clear):
            no_clear = self.client.post("/api/career/interview", headers=headers, json={
                "action": "answer",
                "question": "Tell me about a budget check.",
                "answer": "I checked the hours.",
                "locale": "en",
            }).json()
        self.assertEqual(no_clear["advice_source"], "model")
        self.assertTrue(no_clear["clear"])
        self.assertEqual(no_clear["present"], ["situation", "action"])
        self.assertEqual(no_clear["missing"], ["result"])
        self.assertIn("not a prediction", no_clear["note"])
        self.assertNotIn("、", no_clear["clear"])
        self.assertIn("situation, action", no_clear["clear"])

        def _candidate_review(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "Write the next interview practice question" in system:
                return _reply_raw('{"question":"Walk through the result of that budget check."}')
            self.assertIn("Address the reader as you", system)
            return _reply_raw(json.dumps({
                "clear": "The candidate named a situation.",
                "present": ["situation"],
                "missing": ["result"],
                "relevance": "related",
                "next_step": "Ask the candidate to walk through the result.",
            }))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_candidate_review):
            spoken = self.client.post("/api/career/interview", headers=headers, json={
                "action": "answer",
                "question": "Tell me about a budget check.",
                "answer": "I checked the hours.",
                "locale": "en",
            }).json()
        self.assertEqual(spoken["advice_source"], "model")
        self.assertNotIn("candidate", spoken["clear"].lower())
        self.assertNotIn("candidate", spoken["next_step"].lower())
        self.assertNotIn("ask you", spoken["next_step"].lower())
        self.assertEqual(spoken["next_step"], "Walk through the result.")

        def _truncated_english(**kwargs):
            self.assertGreaterEqual(kwargs.get("max_tokens") or 0, 400)
            self.assertIn('Return only JSON {"question"', kwargs["messages"][0]["content"])
            return _reply_raw(
                '{"question":"Tell me about a time you checked a budget.",'
                '"sample_answer":"I once'
            )

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_truncated_english):
            english_start = self.client.post("/api/career/interview", headers=headers, json={
                "action": "start", "role": "finance", "locale": "en"}).json()
        self.assertEqual(english_start["advice_source"], "model")
        self.assertEqual(english_start["question"], "Tell me about a time you checked a budget.")
        self.assertIn("not a prediction", english_start["note"])

        with patch.object(chat_backend.client_chat.chat.completions, "create",
                          side_effect=RuntimeError("model mocked off")):
            started = self.client.post("/api/career/interview", headers=headers, json={
                "action": "start", "role": "企业数字化", "locale": "zh-CN"}).json()
            short = self.client.post("/api/career/interview", headers=headers, json={
                "action": "answer", "answer": "还行", "locale": "zh-CN"}).json()
        self.assertEqual(started["advice_source"], "unavailable")
        self.assertEqual(started["question"], "")
        self.assertEqual(short["advice_source"], "unavailable")
        self.assertIn("不可用", short["note"])
        with patch.object(chat_backend.client_chat.chat.completions, "create",
                          side_effect=RuntimeError("model mocked off")):
            english = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "I want a raise. How do I negotiate?",
                "locale": "en",
            }).json()
        self.assertEqual(english["advice_source"], "unavailable")
        self.assertEqual(english["locale"], "en")
        self.assertIn("unavailable", english["advice_note"])
        self.assertNotIn("Do not claim", english["search_note"])
        self.assertIn("unavailable", english["search_note"])
        self.assertIsNone(re.search(r"[\u4e00-\u9fff]", english["search_note"]))
        if previous_search is not None:
            os.environ["TAVILY_API_KEY"] = previous_search

    def test_general_transition_does_not_attach_saved_sales_documents(self):
        registered = self._register(locale="zh-CN")
        headers = self._auth(registered.json()["token"])
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "resume", "filename": "resume.txt",
            "text": "销售经验 开发新客户 维护客户关系 完成销售业绩目标",
        })
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "jd", "filename": "jd.txt",
            "text": "大客户经理 商务谈判与合同签订 熟练使用CRM系统",
        })

        def _desk(problem_type):
            prompts = []

            def _reply(**kwargs):
                system = kwargs["messages"][0]["content"]
                if "给这个职业问题分类" in system or "Classify" in system:
                    return _reply_raw(json.dumps({"problem_type": problem_type}))
                if "比较简历和职位描述" in system or "Compare the resume" in system:
                    raise AssertionError("general transition should not compare saved documents")
                prompts.append(system)
                payload = {
                    "problem_type": problem_type,
                    "known": ["还没写清要补的能力"],
                    "missing": ["可练习的具体场景还没写"],
                    "options": [{"option": "先写下一项能练习的工作", "tradeoff": "还不能判断是否够用"}],
                    "next_step": "今晚写下一项能练习的具体工作",
                    "clarifying_question": "",
                }
                return _reply_raw(json.dumps(payload, ensure_ascii=False))

            return prompts, _reply

        skill_prompts, skill_reply = _desk("skill_gap")
        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=skill_reply):
            skill = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "我想转产品经理，但没有用户研究经验，怎么补",
            }).json()
        self.assertEqual(skill["advice_source"], "model")
        self.assertIsNone(skill["comparison"])
        self.assertTrue(skill_prompts)
        self.assertNotIn("开发新客户", skill_prompts[0])
        self.assertNotIn("大客户经理", skill_prompts[0])
        self.assertNotIn("resume.txt", skill_prompts[0])
        self.assertNotIn("jd.txt", skill_prompts[0])
        self.assertFalse(any("resume.txt" in item or "jd.txt" in item for item in skill.get("known") or []))

        direction_prompts, direction_reply = _desk("direction")
        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=direction_reply):
            direction = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "工作五年想换行业，但不知道往哪转",
            }).json()
        self.assertEqual(direction["advice_source"], "model")
        self.assertIsNone(direction["comparison"])
        self.assertTrue(direction_prompts)
        self.assertNotIn("开发新客户", direction_prompts[0])
        self.assertNotIn("熟练使用CRM系统", direction_prompts[0])

        match_prompts = []

        def _match(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"resume"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                return _reply_raw(json.dumps({
                    "shared": [{"item": "销售经验", "resume_quote": "销售经验", "jd_quote": "大客户经理"}],
                    "missing_from_resume": [{
                        "item": "熟练使用CRM系统",
                        "jd_quote": "熟练使用CRM系统",
                    }],
                    "only_in_resume": [],
                }, ensure_ascii=False))
            match_prompts.append(system)
            payload = {
                "problem_type": "resume",
                "known": ["已上传销售简历和大客户经理职位描述"],
                "missing": ["简历还没写 CRM"],
                "options": [{"option": "先对照职位描述补上 CRM 经历", "tradeoff": "还要核对原文"}],
                "next_step": "今晚对照职位描述写下简历里缺的一项",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_match):
            matched = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "这份简历和职位描述匹配吗",
            }).json()
        self.assertEqual(matched["advice_source"], "model")
        self.assertTrue(match_prompts)
        self.assertIn("开发新客户", match_prompts[0])
        self.assertIn("大客户经理", match_prompts[0])
        self.assertEqual(matched["comparison"]["shared"], ["销售经验"])

    def test_english_interview_retries_chinese_then_falls_back(self):
        registered = self._register(locale="en")
        headers = self._auth(registered.json()["token"])
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "resume", "filename": "resume.txt",
            "text": "8年科技企业财税与合规经验",
        })
        start_calls = {"n": 0}

        def _chinese_then_english(**kwargs):
            system = kwargs["messages"][0]["content"]
            start_calls["n"] += 1
            if start_calls["n"] == 1:
                self.assertNotIn("Write strictly in English", system)
                return _reply_raw('{"question":"你提到有8年科技企业财税与合规经验，请讲一件真事。"}')
            self.assertIn("Write strictly in English. Do not use Chinese characters.", system)
            return _reply_raw('{"question":"Tell me about a time you handled a compliance review."}')

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_chinese_then_english):
            retried = self.client.post("/api/career/interview", headers=headers, json={
                "action": "start",
                "role": "content marketing manager",
                "locale": "en",
            }).json()
        self.assertEqual(start_calls["n"], 2)
        self.assertEqual(retried["advice_source"], "model")
        self.assertEqual(retried["question"], "Tell me about a time you handled a compliance review.")
        self.assertIsNone(re.search(r"[\u4e00-\u9fff]", retried["question"]))

        still_chinese = {"n": 0}

        def _always_chinese_question(**kwargs):
            still_chinese["n"] += 1
            return _reply_raw('{"question":"你提到有8年科技企业财税与合规经验，请讲一件真事。"}')

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_always_chinese_question):
            blocked = self.client.post("/api/career/interview", headers=headers, json={
                "action": "start",
                "role": "content marketing manager",
                "locale": "en",
            }).json()
        self.assertEqual(still_chinese["n"], 2)
        self.assertEqual(blocked["advice_source"], "unavailable")
        self.assertEqual(blocked["question"], "")
        self.assertIn("unavailable", blocked["note"])

        review_calls = {"n": 0}

        def _chinese_then_english_review(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "Write the next interview practice question" in system:
                return _reply_raw('{"question":"What was the result of that compliance review?"}')
            review_calls["n"] += 1
            if review_calls["n"] == 1:
                return _reply_raw(json.dumps({
                    "clear": "回答提到了核对材料",
                    "present": ["动作"],
                    "missing": ["结果"],
                    "relevance": "related",
                    "next_step": "请补充结果再答一次",
                }, ensure_ascii=False))
            self.assertIn("Write strictly in English. Do not use Chinese characters.", system)
            return _reply_raw(json.dumps({
                "clear": "The answer named an action.",
                "present": ["action"],
                "missing": ["result"],
                "relevance": "related",
                "next_step": "Answer again and add the result.",
            }))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_chinese_then_english_review):
            reviewed = self.client.post("/api/career/interview", headers=headers, json={
                "action": "answer",
                "question": "Tell me about a compliance review.",
                "answer": "I checked the filing.",
                "locale": "en",
            }).json()
        self.assertEqual(review_calls["n"], 2)
        self.assertEqual(reviewed["advice_source"], "model")
        self.assertEqual(reviewed["follow_up_question"], "What was the result of that compliance review?")
        self.assertEqual(
            reviewed["clear"],
            "Present: action.\nMissing: result.\nAnswer again and add the result.",
        )
        self.assertIsNone(re.search(r"[\u4e00-\u9fff]", json.dumps(reviewed, ensure_ascii=False)))

        blocked_review = {"n": 0}

        def _always_chinese_review(**kwargs):
            blocked_review["n"] += 1
            return _reply_raw(json.dumps({
                "clear": "回答提到了核对材料",
                "present": ["动作"],
                "missing": ["结果"],
                "relevance": "related",
                "next_step": "请补充结果再答一次",
            }, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_always_chinese_review):
            refused = self.client.post("/api/career/interview", headers=headers, json={
                "action": "answer",
                "question": "Tell me about a compliance review.",
                "answer": "I checked the filing.",
                "locale": "en",
            }).json()
        self.assertEqual(blocked_review["n"], 2)
        self.assertEqual(refused["advice_source"], "unavailable")
        self.assertEqual(refused["clear"], "")

    def test_named_gap_uses_matching_saved_documents(self):
        registered = self._register(locale="zh-CN")
        headers = self._auth(registered.json()["token"])
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "resume", "filename": "resume.txt",
            "text": "8年科技企业财税与合规经验，熟悉研发费用归集、高新申报、财务核算、跨部门沟通协作。",
        })
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "jd", "filename": "jd.txt",
            "text": "招聘财税数字化产品经理：要求具备产品需求调研、方案设计、跨部门沟通协作、熟悉SQL和原型文档编写，有产品经理经验优先。",
        })
        prompts = []

        def _gap(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"transition"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                return _reply_raw(json.dumps({
                    "shared": [{
                        "item": "跨部门沟通协作",
                        "resume_quote": "跨部门沟通协作",
                        "jd_quote": "跨部门沟通协作",
                    }],
                    "missing_from_resume": [{
                        "item": "熟悉SQL",
                        "jd_quote": "熟悉SQL",
                    }],
                    "only_in_resume": [{
                        "item": "财务核算",
                        "resume_quote": "财务核算",
                    }],
                }, ensure_ascii=False))
            prompts.append(system)
            payload = {
                "problem_type": "transition",
                "known": ["已保存财务简历和产品经理职位描述"],
                "missing": ["还没写产品需求调研的例子"],
                "options": [{"option": "先对照已保存材料写下一项差距", "tradeoff": "还要补例子"}],
                "next_step": "今晚对照已保存的简历和职位描述写下一项差距",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_gap):
            gap = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "我想从财务转产品经理，差距在哪",
            }).json()
        self.assertEqual(gap["advice_source"], "model")
        self.assertTrue(prompts)
        self.assertIn("财务核算", prompts[0])
        self.assertIn("财税数字化产品经理", prompts[0])
        self.assertEqual(gap["comparison"]["shared"], ["跨部门沟通协作"])
        self.assertNotIn("自己找", gap.get("next_step") or "")
        self.assertTrue(any("简历" in item for item in gap.get("known") or []))
        self.assertTrue(any("职位描述" in item for item in gap.get("known") or []))
        self.assertNotIn("已上传的简历", gap.get("known") or [])
        self.assertNotIn("已上传的职位描述", gap.get("known") or [])
        self.assertFalse(any("resume.txt" in item or "jd.txt" in item for item in gap.get("known") or []))
        self.assertNotIn("deepseek-chat", gap.get("advice_note") or "")
        self.assertNotIn("确定性核对", gap.get("advice_note") or "")
        self.assertNotIn("不要声称已经搜索过", gap.get("search_note") or "")

        def _offer(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"direction"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                raise AssertionError("offer question should not compare saved documents")
            payload = {
                "problem_type": "salary",
                "known": ["你拿到了两个 offer，细节还没写"],
                "missing": ["两个 offer 的岗位和截止日期还没写"],
                "options": [{"option": "先把两个 offer 的条件列成两列", "tradeoff": "还不能替你做决定"}],
                "next_step": "今晚把两个 offer 的岗位和截止日期列成两列",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_offer):
            offer = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "拿到两个offer怎么选",
            }).json()
        self.assertEqual(offer["advice_source"], "model")
        self.assertIsNone(offer["comparison"])
        self.assertFalse(any("jd.txt" in item or "resume.txt" in item for item in offer.get("known") or []))

    def test_interview_keeps_requested_role_and_cleans_english_lists(self):
        registered = self._register(locale="en")
        headers = self._auth(registered.json()["token"])
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "resume", "filename": "resume.txt",
            "text": "8年科技企业财税与合规经验，熟悉研发费用归集、高新申报、财务核算、跨部门沟通协作。",
        })
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "jd", "filename": "jd.txt",
            "text": "招聘财税数字化产品经理：要求具备产品需求调研、方案设计、跨部门沟通协作、熟悉SQL和原型文档编写，有产品经理经验优先。",
        })
        start_calls = {"n": 0}

        def _wrong_role_then_right(**kwargs):
            system = kwargs["messages"][0]["content"]
            start_calls["n"] += 1
            self.assertIn("content marketing manager", system)
            self.assertIn("candidate background only", system)
            self.assertNotIn("财税数字化产品经理", system)
            self.assertNotIn("产品需求调研", system)
            self.assertIn("8年科技企业财税与合规经验", system)
            if start_calls["n"] == 1:
                return _reply_raw(
                    '{"question":"The role is a tax and finance digital product manager. '
                    'Tell me about a product requirement you gathered."}'
                )
            self.assertIn("Keep the interview on the requested role", system)
            return _reply_raw(
                '{"question":"Tell me about a content marketing campaign you planned for a technical audience."}'
            )

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_wrong_role_then_right):
            started = self.client.post("/api/career/interview", headers=headers, json={
                "action": "start",
                "role": "content marketing manager",
                "locale": "en",
            }).json()
        self.assertEqual(start_calls["n"], 2)
        self.assertEqual(started["advice_source"], "model")
        self.assertIn("content marketing", started["question"].lower())
        self.assertNotIn("product manager", started["question"].lower())

        blocked = {"n": 0}

        def _always_wrong_role(**kwargs):
            blocked["n"] += 1
            return _reply_raw(
                '{"question":"The role is a tax and finance digital product manager. '
                'Tell me about a product requirement you gathered."}'
            )

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_always_wrong_role):
            refused = self.client.post("/api/career/interview", headers=headers, json={
                "action": "start",
                "role": "content marketing manager",
                "locale": "en",
            }).json()
        self.assertEqual(blocked["n"], 2)
        self.assertEqual(refused["advice_source"], "unavailable")
        self.assertEqual(refused["question"], "")

        matched_prompts = []

        def _matched_role(**kwargs):
            matched_prompts.append(kwargs["messages"][0]["content"])
            return _reply_raw('{"question":"Tell me about a product requirement you gathered."}')

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_matched_role):
            matched = self.client.post("/api/career/interview", headers=headers, json={
                "action": "start",
                "role": "product manager",
                "locale": "en",
            }).json()
        self.assertEqual(matched["advice_source"], "model")
        self.assertTrue(matched_prompts)
        self.assertIn("财税数字化产品经理", matched_prompts[0])
        self.assertIn("产品需求调研", matched_prompts[0])

        def _punctuated_review(**kwargs):
            return _reply_raw(json.dumps({
                "present": ["strategy.", "a campaign."],
                "missing": ["result."],
                "relevance": "related",
                "next_step": "Answer again and add the result.",
            }))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_punctuated_review):
            reviewed = self.client.post("/api/career/interview", headers=headers, json={
                "action": "answer",
                "question": "Tell me about a content marketing campaign you planned.",
                "answer": "I planned a campaign.",
                "locale": "en",
            }).json()
        self.assertEqual(reviewed["advice_source"], "model")
        self.assertNotIn(".,", reviewed["clear"])
        self.assertIn("strategy, a campaign", reviewed["clear"])
        self.assertNotIn("、", reviewed["clear"])

        def _model_clear_with_doubled_punct(**kwargs):
            return _reply_raw(json.dumps({
                "clear": "You named strategy., You do not describe the result.",
                "present": ["strategy"],
                "missing": ["result"],
                "relevance": "related",
                "next_step": "Answer again and add the result.",
            }))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_model_clear_with_doubled_punct):
            cleaned = self.client.post("/api/career/interview", headers=headers, json={
                "action": "answer",
                "question": "Tell me about a content marketing campaign you planned.",
                "answer": "I planned a campaign.",
                "locale": "en",
            }).json()
        self.assertEqual(cleaned["advice_source"], "model")
        self.assertNotIn(".,", cleaned["clear"])
        self.assertIn("Present: strategy.", cleaned["clear"])
        self.assertIn("Missing: result.", cleaned["clear"])
        self.assertIn("\n", cleaned["clear"])

        def _run_together_review(**kwargs):
            return _reply_raw(json.dumps({
                "clear": (
                    "Present: A stated action: posting more on social media "
                    "Missing: A plan for turning complex tax and finance topics into material for a professional audience, "
                    "A campaign planning process, A measurement approach, "
                    "Specific metrics for judging whether the campaign is working, "
                    "Relevance to the content marketing manager role "
                    "Revise your answer to outline a campaign plan for a professional audience and name specific metrics you would use to judge its performance."
                ),
                "present": ["A stated action: posting more on social media"],
                "missing": [
                    "A plan for turning complex tax and finance topics into material for a professional audience",
                    "A campaign planning process",
                    "A measurement approach",
                    "Specific metrics for judging whether the campaign is working",
                    "Relevance to the content marketing manager role",
                ],
                "relevance": "related",
                "next_step": "Revise your answer to outline a campaign plan for a professional audience and name specific metrics you would use to judge its performance.",
            }))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_run_together_review):
            readable = self.client.post("/api/career/interview", headers=headers, json={
                "action": "answer",
                "question": "Tell me about a content marketing campaign you planned.",
                "answer": "I posted more on social media.",
                "locale": "en",
            }).json()
        self.assertEqual(readable["advice_source"], "model")
        self.assertIn("Present:", readable["clear"])
        self.assertIn("Missing:", readable["clear"])
        self.assertIn("\n", readable["clear"])
        self.assertNotIn("social media Missing:", readable["clear"])
        self.assertNotIn("role Revise", readable["clear"])
        self.assertRegex(readable["clear"], r"Present: .+\.\nMissing: .+\.\nRevise your answer")

    def test_analyze_known_excerpts_stay_concise(self):
        registered = self._register(locale="zh-CN")
        headers = self._auth(registered.json()["token"])
        long_resume = "财务核算 " + ("跨部门沟通协作与研发费用归集。" * 20)
        long_jd = "招聘财税数字化产品经理：" + ("产品需求调研与方案设计。" * 20)
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "resume", "filename": "finance_resume.txt", "text": long_resume,
        })
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "jd", "filename": "pm_jd.txt", "text": long_jd,
        })
        prompts = []

        def _gap(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"transition"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                self.assertIn(long_resume, system)
                self.assertIn(long_jd, system)
                return _reply_raw(json.dumps({
                    "shared": [{
                        "item": "跨部门沟通协作",
                        "resume_quote": "跨部门沟通协作",
                        "jd_quote": "产品需求调研",
                    }],
                    "missing_from_resume": [],
                    "only_in_resume": [],
                }, ensure_ascii=False))
            prompts.append(system)
            payload = {
                "problem_type": "transition",
                "known": ["简历原文：" + long_resume, "职位描述原文：" + long_jd],
                "missing": ["还没写产品需求调研的例子"],
                "options": [{"option": "先对照已保存材料写下一项差距", "tradeoff": "还要补例子"}],
                "next_step": "今晚对照已保存的简历和职位描述写下一项差距",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_gap):
            gap = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "我想从财务转产品经理，差距在哪",
            }).json()
        self.assertEqual(gap["advice_source"], "model")
        self.assertTrue(prompts)
        self.assertIn(long_resume, prompts[0])
        self.assertIn(long_jd, prompts[0])
        excerpt_lines = [
            item for item in gap.get("known") or []
            if item.startswith("简历原文：") or item.startswith("职位描述原文：")
        ]
        self.assertTrue(excerpt_lines)
        for item in excerpt_lines:
            body = item.split("：", 1)[1]
            self.assertLessEqual(len(body), 160)
            self.assertNotIn("\n", item)
            self.assertTrue(body.endswith("…"))
            self.assertNotIn(long_resume, item)
            self.assertNotIn(long_jd, item)

    def test_career_search_runs_only_when_outside_facts_are_needed(self):
        registered = self._register(locale="zh-CN")
        headers = self._auth(registered.json()["token"])
        previous = os.environ.get("TAVILY_API_KEY")
        os.environ["TAVILY_API_KEY"] = "tvly-test-not-a-real-key"
        search_calls = []

        def _fake_search(query):
            search_calls.append(query)
            return (
                "以下是联网搜索结果：\n"
                "- 产品经理薪酬观察：一线城市产品经理年薪约 30 万到 45 万"
                "（来源: https://example.com/pm-salary）"
            )

        def _salary_coach(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"salary"}')
            self.assertIn("https://example.com/pm-salary", system)
            self.assertIn("年薪约 30 万到 45 万", system)
            payload = {
                "problem_type": "salary",
                "known": ["来源写到一线城市产品经理年薪约 30 万到 45 万"],
                "missing": ["你的城市和年限还没写"],
                "options": [{"option": "先写下城市和年限再对照来源", "tradeoff": "还不能直接报价"}],
                "next_step": "今晚写下城市和年限",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        try:
            with patch.object(chat_backend, "search_web", side_effect=_fake_search), \
                    patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_salary_coach):
                salary = self.client.post("/api/career/analyze", headers=headers, json={
                    "question": "产品经理现在的薪资大概多少",
                }).json()
            self.assertEqual(search_calls, ["产品经理现在的薪资大概多少"])
            self.assertEqual(salary["search"], "available")
            self.assertEqual(salary["search_sources"], [{
                "title": "产品经理薪酬观察",
                "url": "https://example.com/pm-salary",
            }])
            self.assertIn("联网搜索", salary["search_note"])
            self.assertEqual(salary["salary_data"], "available")
            self.assertEqual(salary["salary_figures"], [{
                "figure": "年薪约 30 万到 45 万",
                "source_title": "产品经理薪酬观察",
                "source_url": "https://example.com/pm-salary",
            }])
            self.assertNotIn("search_snippets", salary)

            search_calls.clear()

            def _newline_search(query):
                search_calls.append(query)
                return (
                    "以下是联网搜索结果：\n"
                    "- 产品经理薪酬观察：一线城市\n产品经理年薪约 30 万到 45 万"
                    "（来源: https://example.com/pm-salary）"
                )

            with patch.object(chat_backend, "search_web", side_effect=_newline_search), \
                    patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_salary_coach):
                multiline = self.client.post("/api/career/analyze", headers=headers, json={
                    "question": "产品经理现在的薪资大概多少",
                }).json()
            self.assertEqual(multiline["search"], "available")
            self.assertEqual(multiline["search_sources"][0]["url"], "https://example.com/pm-salary")
            self.assertEqual(multiline["salary_figures"][0]["figure"], "年薪约 30 万到 45 万")
            self.assertNotIn("search_snippets", multiline)

            search_calls.clear()

            def _workplace(**kwargs):
                system = kwargs["messages"][0]["content"]
                if "给这个职业问题分类" in system or "Classify" in system:
                    return _reply_raw('{"problem_type":"workplace"}')
                if "以下是联网搜索结果" in system:
                    raise AssertionError("workplace question should not include search results")
                payload = {
                    "problem_type": "workplace",
                    "known": ["领导还没认可这次成绩"],
                    "missing": ["还没写要给领导看的证据"],
                    "options": [{"option": "先写一页绩效说明", "tradeoff": "对方仍可能不认同"}],
                    "next_step": "今晚写一页绩效说明",
                    "clarifying_question": "",
                }
                return _reply_raw(json.dumps(payload, ensure_ascii=False))

            with patch.object(chat_backend, "search_web", side_effect=_fake_search), \
                    patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_workplace):
                workplace = self.client.post("/api/career/analyze", headers=headers, json={
                    "question": "领导不认可我的成绩，怎么沟通",
                }).json()
            self.assertEqual(search_calls, [])
            self.assertEqual(workplace["search"], "unavailable")
            self.assertEqual(workplace["search_sources"], [])
            self.assertEqual(workplace["salary_data"], "unavailable")
            self.assertEqual(workplace["salary_figures"], [])

            search_calls.clear()
            with patch.object(chat_backend, "search_web", side_effect=_fake_search), \
                    patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_workplace):
                help_ask = self.client.post("/api/career/analyze", headers=headers, json={
                    "question": "我现在需要什么帮助",
                }).json()
            self.assertEqual(search_calls, [])
            self.assertEqual(help_ask["search"], "unavailable")
            self.assertNotIn("search_snippets", help_ask)

            def _failed_search(query):
                search_calls.append(query)
                return "搜索失败：Timeout"

            def _salary_without_sources(**kwargs):
                system = kwargs["messages"][0]["content"]
                if "给这个职业问题分类" in system or "Classify" in system:
                    return _reply_raw('{"problem_type":"salary"}')
                self.assertNotIn("https://example.com/pm-salary", system)
                payload = {
                    "problem_type": "salary",
                    "known": ["还没有可用的外部薪资来源"],
                    "missing": ["你的城市和年限还没写"],
                    "options": [{"option": "先写下城市和年限", "tradeoff": "还不能对照外部数字"}],
                    "next_step": "今晚写下城市和年限",
                    "clarifying_question": "",
                }
                return _reply_raw(json.dumps(payload, ensure_ascii=False))

            search_calls.clear()
            with patch.object(chat_backend, "search_web", side_effect=_failed_search), \
                    patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_salary_without_sources):
                failed = self.client.post("/api/career/analyze", headers=headers, json={
                    "question": "产品经理现在的薪资大概多少",
                }).json()
            self.assertEqual(failed["search"], "unavailable")
            self.assertEqual(failed["search_sources"], [])
            self.assertEqual(failed["salary_data"], "unavailable")
            self.assertEqual(failed["salary_figures"], [])

            os.environ.pop("TAVILY_API_KEY", None)
            search_calls.clear()
            with patch.object(chat_backend, "search_web", side_effect=_fake_search), \
                    patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_salary_without_sources):
                missing_key = self.client.post("/api/career/analyze", headers=headers, json={
                    "question": "产品经理现在的薪资大概多少",
                }).json()
            self.assertEqual(search_calls, [])
            self.assertEqual(missing_key["search"], "unavailable")
            self.assertEqual(missing_key["search_sources"], [])
        finally:
            if previous is None:
                os.environ.pop("TAVILY_API_KEY", None)
            else:
                os.environ["TAVILY_API_KEY"] = previous

    def test_english_transition_uses_matching_chinese_documents(self):
        registered = self._register(locale="en")
        headers = self._auth(registered.json()["token"])
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "resume", "filename": "resume.txt",
            "text": "8年科技企业财税与合规经验，熟悉研发费用归集、高新申报、财务核算、跨部门沟通协作。",
        })
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "jd", "filename": "jd.txt",
            "text": "招聘财税数字化产品经理：要求具备产品需求调研、方案设计、跨部门沟通协作、熟悉SQL和原型文档编写，有产品经理经验优先。",
        })
        prompts = []

        def _gap(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"transition"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                return _reply_raw(json.dumps({
                    "shared": [{
                        "item": "cross-team collaboration",
                        "resume_quote": "跨部门沟通协作",
                        "jd_quote": "跨部门沟通协作",
                    }],
                    "missing_from_resume": [{
                        "item": "SQL",
                        "jd_quote": "熟悉SQL",
                    }],
                    "only_in_resume": [{
                        "item": "financial accounting",
                        "resume_quote": "财务核算",
                    }],
                }, ensure_ascii=False))
            prompts.append(system)
            payload = {
                "problem_type": "transition",
                "known": ["The saved resume is finance and the saved job description is product manager"],
                "missing": ["A product-requirement example is not written yet"],
                "options": [{"option": "Write one gap from the saved documents", "tradeoff": "You still need an example"}],
                "next_step": "Tonight write one gap from the saved resume and job description",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_gap):
            gap = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "I want to move from finance to product manager. What is the gap?",
                "locale": "en",
            }).json()
        self.assertEqual(gap["advice_source"], "model")
        self.assertTrue(prompts)
        self.assertIn("财务核算", prompts[0])
        self.assertIn("财税数字化产品经理", prompts[0])
        self.assertEqual(gap["comparison"]["shared"], ["cross-team collaboration"])
        self.assertTrue(any("resume" in item.lower() for item in gap.get("known") or []))
        self.assertTrue(any("job description" in item.lower() for item in gap.get("known") or []))
        self.assertNotIn("Uploaded resume", gap.get("known") or [])
        self.assertNotIn("Uploaded job description", gap.get("known") or [])

    def test_english_locale_retries_chinese_coaching_then_falls_back(self):
        registered = self._register(locale="en")
        headers = self._auth(registered.json()["token"])
        self.client.put("/api/transition", headers=headers, json={
            "from_role": "财务", "to_role": "产品经理", "context_note": "在职"})
        calls = {"n": 0}

        def _chinese(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"transition"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                raise AssertionError("no documents to compare")
            calls["n"] += 1
            payload = {
                "problem_type": "transition",
                "known": ["已记录的方向是财务到产品经理"],
                "missing": ["还没写差距"],
                "options": [{"option": "先写下一项差距", "tradeoff": "还要补例子"}],
                "next_step": "今晚写下一项差距",
                "clarifying_question": "你现在最想先补哪一项？",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_chinese):
            analyzed = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "我想从财务转产品经理，差距在哪",
                "locale": "en",
            }).json()
        self.assertEqual(calls["n"], 2)
        self.assertEqual(analyzed["advice_source"], "unavailable")
        blob = json.dumps({
            "clarifying_question": analyzed.get("clarifying_question"),
            "missing": analyzed.get("missing"),
            "options": analyzed.get("options"),
            "next_step": analyzed.get("next_step"),
        }, ensure_ascii=False)
        self.assertIsNone(re.search(r"[\u4e00-\u9fff]", blob))
        saved = self.client.get("/api/transition", headers=headers).json()
        self.assertEqual(saved["transition"]["from_role"], "财务")
        self.assertEqual(saved["transition"]["to_role"], "产品经理")

        def _retry_english(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"salary"}')
            calls["n"] += 1
            if "Write strictly in English" not in system:
                payload = {
                    "problem_type": "salary",
                    "known": ["已记录方向"],
                    "missing": ["薪资还没写"],
                    "options": [{"option": "先写下你已有的薪资范围", "tradeoff": "还不能比较"}],
                    "next_step": "今晚写下你已有的薪资范围",
                    "clarifying_question": "",
                }
                return _reply_raw(json.dumps(payload, ensure_ascii=False))
            payload = {
                "problem_type": "salary",
                "known": ["Direction on file: 财务 → 产品经理."],
                "missing": ["Your current pay range is not written"],
                "options": [{"option": "Compare pay with your 财务 → 产品经理 transition", "tradeoff": "Needs your own numbers"}],
                "next_step": "Write the pay range you already have",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        calls["n"] = 0
        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_retry_english):
            salary = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "我想涨薪，怎么谈",
                "locale": "en",
            }).json()
        self.assertEqual(calls["n"], 2)
        self.assertEqual(salary["advice_source"], "model")
        salary_blob = json.dumps({
            "known": salary.get("known"),
            "missing": salary.get("missing"),
            "options": salary.get("options"),
            "next_step": salary.get("next_step"),
            "clarifying_question": salary.get("clarifying_question"),
        }, ensure_ascii=False)
        self.assertNotIn("财务", salary_blob)
        self.assertNotIn("产品经理", salary_blob)
        self.assertIn("finance", salary_blob)
        self.assertIn("product manager", salary_blob)
        self.assertIsNone(re.search(r"[\u4e00-\u9fff]", salary_blob))

    def test_capability_question_uses_matching_saved_jd(self):
        registered = self._register(locale="zh-CN")
        headers = self._auth(registered.json()["token"])
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "resume", "filename": "resume.txt",
            "text": "8年科技企业财税与合规经验，熟悉研发费用归集、高新申报、财务核算、跨部门沟通协作。",
        })
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "jd", "filename": "jd.txt",
            "text": "招聘财税数字化产品经理：要求具备产品需求调研、方案设计、跨部门沟通协作、熟悉SQL和原型文档编写，有产品经理经验优先。",
        })
        prompts = []

        def _capability(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"skill_gap"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                raise AssertionError("a single-role capability question should not compare both documents")
            prompts.append(system)
            payload = {
                "problem_type": "skill_gap",
                "known": ["已保存的职位描述写了产品需求调研和SQL"],
                "missing": ["你还没对照自己做过的例子"],
                "options": [{"option": "对照已保存的职位描述写下一项已有能力", "tradeoff": "还要补例子"}],
                "next_step": "今晚对照已保存的职位描述写下一项已有能力",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_capability):
            analyzed = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "产品经理现在需要什么能力",
            }).json()
        self.assertEqual(analyzed["advice_source"], "model")
        self.assertTrue(prompts)
        self.assertIn("财税数字化产品经理", prompts[0])
        self.assertNotIn("财务核算", prompts[0])
        self.assertTrue(any("职位描述" in item for item in analyzed.get("known") or []))
        self.assertNotIn("已上传的职位描述", analyzed.get("known") or [])
        self.assertNotIn("自己找", analyzed.get("next_step") or "")
        self.assertNotIn("search_snippets", analyzed)

        other = self._register(locale="zh-CN")
        other_headers = self._auth(other.json()["token"])
        self.client.post("/api/career/documents", headers=other_headers, json={
            "kind": "jd", "filename": "jd.txt",
            "text": "大客户经理 商务谈判与合同签订 熟练使用CRM系统",
        })

        def _other(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"skill_gap"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                raise AssertionError("a different-role JD should not be compared")
            self.assertNotIn("大客户经理", system)
            payload = {
                "problem_type": "skill_gap",
                "known": ["还没保存对得上的职位描述"],
                "missing": ["产品经理的具体要求还没写"],
                "options": [{"option": "先找一份产品经理职位描述", "tradeoff": "现在还不能对照"}],
                "next_step": "今晚找一份产品经理职位描述",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_other):
            unmatched = self.client.post("/api/career/analyze", headers=other_headers, json={
                "question": "产品经理现在需要什么能力",
            }).json()
        self.assertFalse(any("已上传的职位描述" in item for item in unmatched.get("known") or []))

    def test_delete_own_career_document_only(self):
        registered = self._register(locale="zh-CN")
        headers = self._auth(registered.json()["token"])
        self.client.post("/api/memories", headers=headers, json={"content": "先核对已保存的简历"})
        created_goal = self.client.post("/api/goals", headers=headers, json={
            "title": "写出转型第一步", "progress": 0})
        self.assertEqual(created_goal.json()["status"], "success")
        resume = self.client.post("/api/career/documents", headers=headers, json={
            "kind": "resume", "filename": "resume.txt",
            "text": "财务分析 Excel 预算",
        }).json()
        jd = self.client.post("/api/career/documents", headers=headers, json={
            "kind": "jd", "filename": "jd.txt",
            "text": "产品经理 需求分析",
        }).json()
        resume_id = resume["document"]["id"]
        jd_id = jd["document"]["id"]

        denied = self.client.delete(f"/api/career/documents/{resume_id}")
        self.assertEqual(denied.status_code, 401)

        other = self._register(locale="zh-CN")
        other_headers = self._auth(other.json()["token"])
        stolen = self.client.delete(
            f"/api/career/documents/{resume_id}", headers=other_headers)
        self.assertEqual(stolen.status_code, 404)
        still = self.client.get("/api/career/documents", headers=headers).json()
        self.assertEqual({doc["id"] for doc in still["documents"]}, {resume_id, jd_id})

        missing = self.client.delete("/api/career/documents/99999999", headers=headers)
        self.assertEqual(missing.status_code, 404)

        deleted = self.client.delete(
            f"/api/career/documents/{resume_id}", headers=headers)
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(deleted.json(), {"status": "ok", "deleted_id": resume_id})
        left = self.client.get("/api/career/documents", headers=headers).json()
        self.assertEqual([doc["id"] for doc in left["documents"]], [jd_id])
        memories = self.client.get("/api/memories", headers=headers).json()
        self.assertTrue(any("先核对已保存的简历" in (item.get("content") or "") for item in memories.get("memories") or []))
        goals = self.client.get("/api/transition", headers=headers).json()
        self.assertTrue(any(item.get("title") == "写出转型第一步" for item in goals.get("goals") or []))

    def test_interview_follow_up_stays_on_named_role(self):
        registered = self._register(locale="zh-CN")
        headers = self._auth(registered.json()["token"])
        calls = {"n": 0}

        def _follow(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "审阅这段面试练习回答" in system or "Review this interview" in system:
                return _reply_raw(json.dumps({
                    "clear": "回答写了核对动作",
                    "present": ["动作"],
                    "missing": ["结果"],
                    "relevance": "related",
                    "next_step": "再答一次并补上结果",
                }, ensure_ascii=False))
            calls["n"] += 1
            self.assertIn("产品经理", system)
            self.assertIn("上一题", system)
            return _reply_raw('{"question":"针对产品经理，刚才那次需求核对最后结果是什么？"}')

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_follow):
            first = self.client.post("/api/career/interview", headers=headers, json={
                "action": "answer",
                "role": "产品经理",
                "question": "请用一件真事说明你如何做产品经理的需求核对。",
                "answer": "我逐项核对了需求。",
                "index": 0,
                "locale": "zh-CN",
            }).json()
        self.assertEqual(first["advice_source"], "model")
        self.assertEqual(first["follow_up_question"], "针对产品经理，刚才那次需求核对最后结果是什么？")
        self.assertIn("不是对面试结果的预测", first["note"])
        self.assertEqual(calls["n"], 1)

        def _fifth(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "写下一道面试练习题" in system or "Write the next interview practice question" in system:
                raise AssertionError("the fifth answer should not ask for a follow-up")
            return _reply_raw(json.dumps({
                "clear": "回答写了结果",
                "present": ["结果"],
                "missing": [],
                "relevance": "related",
                "next_step": "这一轮练习到这里",
            }, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_fifth):
            last = self.client.post("/api/career/interview", headers=headers, json={
                "action": "answer",
                "role": "产品经理",
                "question": "针对产品经理，刚才那次需求核对最后结果是什么？",
                "answer": "材料一次通过。",
                "index": 4,
                "locale": "zh-CN",
            }).json()
        self.assertEqual(last["advice_source"], "model")
        self.assertEqual(last["follow_up_question"], "")
        self.assertTrue(last["clear"])

        def _broken_follow(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "审阅这段面试练习回答" in system:
                return _reply_raw(json.dumps({
                    "clear": "回答写了核对动作",
                    "present": ["动作"],
                    "missing": ["结果"],
                    "relevance": "related",
                    "next_step": "再答一次并补上结果",
                }, ensure_ascii=False))
            raise RuntimeError("follow-up mocked off")

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_broken_follow):
            kept = self.client.post("/api/career/interview", headers=headers, json={
                "action": "answer",
                "role": "产品经理",
                "question": "请用一件真事说明你如何做产品经理的需求核对。",
                "answer": "我逐项核对了需求。",
                "index": 1,
                "locale": "zh-CN",
            }).json()
        self.assertEqual(kept["advice_source"], "model")
        self.assertEqual(kept["follow_up_question"], "")
        self.assertTrue(kept["clear"])

        drift = {"n": 0}

        def _drift_follow(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "Review this interview" in system:
                return _reply_raw(json.dumps({
                    "clear": "The answer named an action.",
                    "present": ["action"],
                    "missing": ["result"],
                    "relevance": "related",
                    "next_step": "Answer again and add the result.",
                }))
            drift["n"] += 1
            return _reply_raw('{"question":"Tell me about a tax and finance digital product manager review."}')

        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "jd", "filename": "jd.txt",
            "text": "招聘财税数字化产品经理：要求具备产品需求调研。",
        })
        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_drift_follow):
            english = self.client.post("/api/career/interview", headers=headers, json={
                "action": "answer",
                "role": "content marketing manager",
                "question": "Tell me about a campaign you planned.",
                "answer": "I planned a campaign.",
                "index": 2,
                "locale": "en",
            }).json()
        self.assertEqual(english["advice_source"], "model")
        self.assertEqual(english["follow_up_question"], "")
        self.assertEqual(drift["n"], 2)
        self.assertTrue(english["clear"])

    def test_analyze_known_labels_clarifying_comparison_and_resume_rewrite(self):
        registered = self._register(locale="zh-CN")
        headers = self._auth(registered.json()["token"])
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "resume", "filename": "resume.txt",
            "text": "5年财务经历，负责核对月度预算和数据分析经验。",
        })
        self.client.post("/api/career/documents", headers=headers, json={
            "kind": "jd", "filename": "jd.txt",
            "text": "产品经理要求数据分析经验和跨部门沟通。",
        })

        def _resume(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"resume"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                return _reply_raw(json.dumps({
                    "shared": [{
                        "item": "数据分析经验",
                        "resume_quote": "数据分析经验",
                        "jd_quote": "数据分析经验",
                    }],
                    "missing_from_resume": [{
                        "item": "跨部门沟通",
                        "jd_quote": "跨部门沟通",
                    }],
                    "only_in_resume": [{
                        "item": "财务工作经历",
                        "resume_quote": "5年财务经历",
                    }],
                }, ensure_ascii=False))
            if "改写条目" in system or "Rewrite resume bullets" in system:
                return _reply_raw(json.dumps({"bullets": [{
                    "bullet": "核对月度预算",
                    "source_phrase": "核对月度预算",
                    "action": "核对月度预算",
                    "result": "",
                    "missing": ["result"],
                }]}, ensure_ascii=False))
            payload = {
                "problem_type": "resume",
                "known": ["已上传的简历：5年财务经历，负责核对月度预算和数据分析经验。"],
                "missing": ["还没写清目标岗位"],
                "options": [{"option": "先补上目标岗位", "tradeoff": "现在还不能对照"}],
                "next_step": "今晚写下目标岗位",
                "clarifying_question": "你想申请的目标岗位是什么？",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_resume):
            first = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "请帮我看这份简历",
            }).json()
        self.assertEqual(first["advice_source"], "model")
        self.assertIn("已上传的简历：5年财务经历，负责核对月度预算和数据分析经验。", first["known"])
        self.assertNotIn("已上传的简历", first["known"])
        self.assertIn("已上传的职位描述", first["known"])
        self.assertEqual(first["clarifying_question"], "你想申请的目标岗位是什么？")
        self.assertTrue(first["resume_rewrite"])
        self.assertEqual(first["resume_rewrite"][0]["source_phrase"], "核对月度预算")
        self.assertNotIn("result", first["resume_rewrite"][0]["missing"])
        self.assertTrue(any("结果" in item for item in first["resume_rewrite"][0]["missing"]))

        def _answered(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"resume"}')
            if "比较简历和职位描述" in system or "Compare the resume" in system:
                return _reply_raw(json.dumps({
                    "shared": [{
                        "item": "数据分析经验",
                        "resume_quote": "数据分析经验",
                        "jd_quote": "数据分析经验",
                    }],
                    "missing_from_resume": [],
                    "only_in_resume": [],
                }, ensure_ascii=False))
            if "改写条目" in system or "Rewrite resume bullets" in system:
                return _reply_raw(json.dumps({"bullets": [{
                    "bullet": "核对月度预算",
                    "source_phrase": "核对月度预算",
                    "missing": ["result"],
                }]}, ensure_ascii=False))
            payload = {
                "problem_type": "resume",
                "known": ["目标岗位是产品经理"],
                "missing": ["还没对照职位描述改一条经历"],
                "options": [{"option": "先改一条经历", "tradeoff": "还要核对原文"}],
                "next_step": "今晚改一条经历",
                "clarifying_question": "你想申请的目标岗位是什么？",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_answered):
            second = self.client.post("/api/career/analyze", headers=headers, json={
                "question": "请帮我看这份简历",
                "clarifying_answer": "产品经理",
                "previous_clarifying_question": "你想申请的目标岗位是什么？",
            }).json()
        self.assertNotEqual(second.get("clarifying_question"), "你想申请的目标岗位是什么？")
        self.assertTrue(
            second.get("clarifying_question") in ("", "还没对照职位描述改一条经历")
            or "还没对照职位描述改一条经历" in (second.get("clarifying_question") or "")
        )
        self.assertTrue(
            not second.get("clarifying_question")
            or second["clarifying_question"].endswith("？")
            or "什么" in second["clarifying_question"]
        )

        english_user = self._register(locale="en")
        english_headers = self._auth(english_user.json()["token"])
        self.client.post("/api/career/documents", headers=english_headers, json={
            "kind": "resume", "filename": "resume.txt",
            "text": "5年财务经历，负责核对月度预算和数据分析经验。",
        })
        self.client.post("/api/career/documents", headers=english_headers, json={
            "kind": "jd", "filename": "jd.txt",
            "text": "产品经理要求数据分析经验和跨部门沟通。",
        })
        compare_calls = {"n": 0}

        def _english_compare(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"resume"}')
            if "Compare the resume" in system or "比较简历和职位描述" in system:
                compare_calls["n"] += 1
                self.assertIn("Write every item label in English", system)
                if compare_calls["n"] == 1:
                    return _reply_raw(json.dumps({
                        "shared": [{
                            "item": "数据分析经验",
                            "resume_quote": "数据分析经验",
                            "jd_quote": "数据分析经验",
                        }],
                        "missing_from_resume": [],
                        "only_in_resume": [{
                            "item": "财务工作经历",
                            "resume_quote": "5年财务经历",
                        }],
                    }, ensure_ascii=False))
                self.assertIn("strictly in English", system)
                return _reply_raw(json.dumps({
                    "shared": [{
                        "item": "data analysis experience",
                        "resume_quote": "数据分析经验",
                        "jd_quote": "数据分析经验",
                    }],
                    "missing_from_resume": [],
                    "only_in_resume": [{
                        "item": "finance work experience",
                        "resume_quote": "5年财务经历",
                    }],
                }, ensure_ascii=False))
            if "Rewrite resume bullets" in system:
                return _reply_raw(json.dumps({"bullets": [{
                    "bullet": "Checked the monthly budget.",
                    "source_phrase": "核对月度预算",
                    "missing": ["result"],
                }]}))
            payload = {
                "problem_type": "resume",
                "known": ["Uploaded resume: 5 years of finance experience"],
                "missing": ["The target role is not written"],
                "options": [{"option": "Write the target role", "tradeoff": "The resume cannot be matched yet"}],
                "next_step": "Tonight write the target role",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_english_compare):
            english = self.client.post("/api/career/analyze", headers=english_headers, json={
                "question": "Please review this resume against the job description",
                "locale": "en",
            }).json()
        self.assertEqual(compare_calls["n"], 2)
        self.assertEqual(english["comparison"]["shared"], ["data analysis experience"])
        self.assertEqual(english["comparison"]["only_in_resume"], ["finance work experience"])
        self.assertNotIn("Uploaded resume", english["known"])
        self.assertEqual(english["resume_rewrite"][0]["bullet"], "Checked the monthly budget.")
        self.assertEqual(english["resume_rewrite"][0]["source_phrase"], "核对月度预算")

        bare = self._register(locale="zh-CN")
        bare_headers = self._auth(bare.json()["token"])
        self.client.post("/api/career/documents", headers=bare_headers, json={
            "kind": "resume", "filename": "resume.txt",
            "text": "5年财务经历，负责核对月度预算。",
        })

        def _bare(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"resume"}')
            if "改写条目" in system:
                return _reply_raw('{"bullets":[]}')
            payload = {
                "problem_type": "resume",
                "known": ["还没写目标岗位"],
                "missing": ["目标岗位还没写"],
                "options": [{"option": "先写下目标岗位", "tradeoff": "现在还不能改简历"}],
                "next_step": "今晚写下目标岗位",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_bare):
            labeled = self.client.post("/api/career/analyze", headers=bare_headers, json={
                "question": "请帮我看这份简历",
            }).json()
        self.assertIn("已上传的简历", labeled["known"])

        empty = self._register(locale="zh-CN")
        empty_headers = self._auth(empty.json()["token"])

        def _no_resume(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"resume"}')
            if "改写条目" in system:
                raise AssertionError("no saved resume should not invent a rewrite")
            payload = {
                "problem_type": "resume",
                "known": ["还没上传简历"],
                "missing": ["简历还没上传"],
                "options": [{"option": "先上传简历", "tradeoff": "现在还不能改写"}],
                "next_step": "今晚上传简历",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_no_resume):
            missing_resume = self.client.post("/api/career/analyze", headers=empty_headers, json={
                "question": "请帮我看这份简历",
            }).json()
        self.assertEqual(missing_resume.get("resume_rewrite"), [])

        follow = self._register(locale="zh-CN")
        follow_headers = self._auth(follow.json()["token"])
        previous = "你目前有没有机会在现有工作中参与跨部门项目，或者接触研发协作？"

        def _ask(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"transition"}')
            payload = {
                "problem_type": "transition",
                "known": ["已记录方向是财务到产品经理"],
                "missing": ["还没写跨部门协作经历"],
                "options": [{"option": "先写一段协作经历", "tradeoff": "还不能判断差距"}],
                "next_step": "今晚写一段协作经历",
                "clarifying_question": previous,
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_ask):
            asked = self.client.post("/api/career/analyze", headers=follow_headers, json={
                "question": "我想从财务转产品经理，差距在哪",
            }).json()
        self.assertEqual(asked["clarifying_question"], previous)

        def _reworded(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"transition"}')
            reworded = "目前是否有机会在现有工作中参与跨部门项目或接触研发协作"
            payload = {
                "problem_type": "transition",
                "known": ["你说过可以参与一次跨部门项目"],
                "missing": [reworded, "还没写这次协作的结果"],
                "options": [{"option": "先写下这次协作的结果", "tradeoff": "还要补证据"}],
                "next_step": "今晚写下这次协作的结果",
                "clarifying_question": reworded,
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_reworded):
            answered = self.client.post("/api/career/analyze", headers=follow_headers, json={
                "question": previous + "\n有，上个月一起核对过一次需求。",
            }).json()
        self.assertNotEqual(
            answered.get("clarifying_question"),
            "目前是否有机会在现有工作中参与跨部门项目或接触研发协作",
        )
        self.assertIn("还没写这次协作的结果", answered.get("clarifying_question") or "")
        self.assertTrue((answered.get("clarifying_question") or "").endswith("？"))

        def _new_question(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"transition"}')
            payload = {
                "problem_type": "transition",
                "known": ["协作结果已经写下"],
                "missing": ["目标岗位还没写清"],
                "options": [{"option": "先写下目标岗位", "tradeoff": "现在还不能对照"}],
                "next_step": "今晚写下目标岗位",
                "clarifying_question": "你准备申请的目标岗位具体叫什么？",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_new_question):
            fresh = self.client.post("/api/career/analyze", headers=follow_headers, json={
                "question": previous + "\n有，上个月一起核对过一次需求。",
            }).json()
        self.assertEqual(fresh.get("clarifying_question"), "你准备申请的目标岗位具体叫什么？")

        english_gap = self._register(locale="en")
        english_gap_headers = self._auth(english_gap.json()["token"])
        self.client.post("/api/career/documents", headers=english_gap_headers, json={
            "kind": "resume", "filename": "resume.txt",
            "text": "8年科技企业财税与合规经验，熟悉财务核算。",
        })
        self.client.post("/api/career/documents", headers=english_gap_headers, json={
            "kind": "jd", "filename": "jd.txt",
            "text": "招聘产品经理：要求产品需求调研。",
        })

        def _english_known(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"transition"}')
            if "Compare the resume" in system or "比较简历和职位描述" in system:
                return _reply_raw(json.dumps({
                    "shared": [],
                    "missing_from_resume": [{
                        "item": "product requirement research",
                        "jd_quote": "产品需求调研",
                    }],
                    "only_in_resume": [{
                        "item": "finance accounting",
                        "resume_quote": "财务核算",
                    }],
                }))
            payload = {
                "problem_type": "transition",
                "known": [
                    "Finance experience includes budget checks and compliance work.",
                    "The product manager role asks for requirement research.",
                ],
                "missing": ["A project example is not written"],
                "options": [{"option": "Write one project example", "tradeoff": "The gap stays incomplete"}],
                "next_step": "Tonight write one project example",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_english_known):
            english_gap_result = self.client.post("/api/career/analyze", headers=english_gap_headers, json={
                "question": "I want to move from finance to product manager. What is the gap?",
                "locale": "en",
            }).json()
        self.assertNotIn("Uploaded resume", english_gap_result.get("known") or [])
        self.assertNotIn("Uploaded job description", english_gap_result.get("known") or [])
        self.assertTrue(any("Finance experience" in item for item in english_gap_result.get("known") or []))

        fragment_user = self._register(locale="zh-CN")
        fragment_headers = self._auth(fragment_user.json()["token"])
        self.client.post("/api/career/documents", headers=fragment_headers, json={
            "kind": "resume", "filename": "resume.txt",
            "text": "项目经历：整理费用数据并写报告。",
        })

        def _fragment(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"resume"}')
            if "改写条目" in system:
                return _reply_raw('{"bullets":[]}')
            fragment = "项目中你具体负责的动作细节（如数据整理方式、报告结构、分析结论）。"
            payload = {
                "problem_type": "resume",
                "known": ["你负责整理费用数据并写报告"],
                "missing": [fragment],
                "options": [{"option": "先补上项目里你做的动作", "tradeoff": "现在还不能改写"}],
                "next_step": "今晚写下你在项目里做的动作",
                "clarifying_question": fragment,
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_fragment):
            asked = self.client.post("/api/career/analyze", headers=fragment_headers, json={
                "question": "帮我优化一下这份简历，把项目经历写得更清楚",
            }).json()
            followed = self.client.post("/api/career/analyze", headers=fragment_headers, json={
                "question": asked["clarifying_question"] + "\n这个项目是给经营分析用的，我负责整理费用数据并写报告",
            }).json()
        self.assertTrue((asked.get("clarifying_question") or "").endswith("？"))
        self.assertNotEqual(
            asked.get("clarifying_question"),
            "项目中你具体负责的动作细节（如数据整理方式、报告结构、分析结论）。",
        )
        followed_question = followed.get("clarifying_question") or ""
        self.assertNotEqual(
            followed_question,
            "项目中你具体负责的动作细节（如数据整理方式、报告结构、分析结论）。",
        )
        self.assertTrue(not followed_question or followed_question.endswith("？") or "什么" in followed_question)

        def _offer_label(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"direction"}')
            payload = {
                "problem_type": "direction",
                "known": ["你拿到了两个 offer"],
                "missing": ["两个 offer 的条件还没写全"],
                "options": [{"option": "先把两个 offer 列成两列", "tradeoff": "还不能替你选"}],
                "next_step": "今晚把两个 offer 的条件列成两列",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_offer_label):
            offer_labeled = self.client.post("/api/career/analyze", headers=fragment_headers, json={
                "question": "我拿到两个offer，一个稳定但钱少，一个钱多但不稳定，怎么选",
            }).json()
        self.assertEqual(offer_labeled["problem_type"], "salary")

        def _compete(**kwargs):
            system = kwargs["messages"][0]["content"]
            if "给这个职业问题分类" in system or "Classify" in system:
                return _reply_raw('{"problem_type":"transition"}')
            payload = {
                "problem_type": "transition",
                "known": ["公司要你签竞业协议"],
                "missing": ["协议条款还没写"],
                "options": [{"option": "先把协议条款列出来", "tradeoff": "还不能判断风险"}],
                "next_step": "今晚把竞业协议条款列出来",
                "clarifying_question": "",
            }
            return _reply_raw(json.dumps(payload, ensure_ascii=False))

        with patch.object(chat_backend.client_chat.chat.completions, "create", side_effect=_compete):
            compete = self.client.post("/api/career/analyze", headers=fragment_headers, json={
                "question": "离职时公司要我签竞业协议，我该注意什么",
            }).json()
        self.assertIn(compete["problem_type"], {"workplace", "unclear"})
        self.assertNotEqual(compete["problem_type"], "transition")

    def test_dashscope_base_stays_beijing_until_configured(self):
        previous = os.environ.pop("DASHSCOPE_HTTP_BASE", None)
        try:
            self.assertEqual(chat_backend.dashscope_http_base(), "https://dashscope.aliyuncs.com")
            os.environ["DASHSCOPE_HTTP_BASE"] = "https://dashscope-intl.aliyuncs.com"
            self.assertEqual(
                chat_backend.dashscope_http_base(), "https://dashscope-intl.aliyuncs.com")
        finally:
            if previous is None:
                os.environ.pop("DASHSCOPE_HTTP_BASE", None)
            else:
                os.environ["DASHSCOPE_HTTP_BASE"] = previous


if __name__ == "__main__":
    unittest.main()
