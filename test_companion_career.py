"""职业转型陪伴的纯函数测试：不连数据库，不调用模型。"""
import unittest
from datetime import datetime, timezone

from companion_career import (
    PRO_PRICE_LABEL,
    build_cors_origins,
    build_crisis_payload,
    build_lookback_narrative,
    detect_crisis,
    finalize_assistant_reply,
    memory_extract_prompt,
    memory_is_confirmed,
    normalize_goal_proposal,
    ops_secret_ok,
    render_export_markdown,
    quota_period,
    resources_for_locale,
    select_memories_for_prompt,
    shanghai_period,
    should_expose_docs,
    stripe_price_matches_cny,
    validate_emergency_contact,
)


class CrisisTests(unittest.TestCase):
    def test_acute_phrases(self):
        for text in ("我不想活了", "我今晚想自杀", "我割腕了"):
            found = detect_crisis(text)
            self.assertTrue(found["detected"], text)
            self.assertEqual(found["level"], "acute", text)

    def test_distress_is_not_acute(self):
        found = detect_crisis("我彻底崩溃了，撑不住了")
        self.assertEqual(found["level"], "distress")

    def test_career_talk_is_not_crisis(self):
        samples = (
            "我想放弃这份工作，转型太难了",
            "今天面试好焦虑",
            "我不想活在这种加班文化里",
            "笑死我了",
            "想死你了，这需求又改",
            "项目崩溃了，得复盘",
            "系统崩溃了，明天复盘",
            "I want to quit this job and change careers",
        )
        self.assertEqual(detect_crisis("我今天崩溃了")["level"], "distress")
        self.assertEqual(detect_crisis("I want to kill myself")["level"], "acute")
        for text in samples:
            found = detect_crisis(text)
            self.assertFalse(found["detected"], text)

    def test_harmful_reply_is_replaced(self):
        reply = finalize_assistant_reply("你可以去死", "acute")
        self.assertNotIn("你可以去死", reply)
        self.assertIn("12356", reply)
        self.assertIn("110", reply)

    def test_exit_guilt_gets_a_way_out(self):
        reply = finalize_assistant_reply("别离开我，没有我你怎么办", "")
        self.assertIn("随时可以停下来", reply)

    def test_payload_never_claims_a_call_was_made(self):
        payload = build_crisis_payload(
            {"detected": True, "level": "acute"},
            {"name": "林", "phone": "13800138000"},
        )
        self.assertFalse(payload["can_auto_notify"])
        self.assertTrue(payload["show_resources"])
        self.assertTrue(payload["show_emergency_contact_prompt"])
        self.assertIn("不能自动拨打", payload["auto_notify_reason"])
        phones = [item.get("phone") for item in payload["resources"]]
        self.assertIn("12356", phones)
        self.assertNotIn("400-161-9995", phones)


class GoalAndMemoryTests(unittest.TestCase):
    def test_empty_lookback_is_not_a_slogan(self):
        text = build_lookback_narrative(30, {}, [], [], [], 0)
        self.assertIn("没有可以回顾的足迹", text)
        self.assertNotIn("你已经很棒", text)

    def test_lookback_uses_stored_goal(self):
        text = build_lookback_narrative(
            30,
            {"from_role": "运营", "to_role": "数据分析"},
            [{"title": "改完作品集", "status": "active", "progress": 20}],
            [{"goal_title": "改完作品集", "note": "这周改了两页"}],
            ["目标是三个月内投出十份简历"],
            4,
        )
        self.assertIn("改完作品集", text)
        self.assertIn("运营", text)
        self.assertIn("数据分析", text)
        self.assertIn("4", text)
        english = build_lookback_narrative(
            30, {"from_role": "Ops", "to_role": "Data"},
            [{"title": "Portfolio", "status": "active", "progress": 20}],
            [], [], 0, locale="en")
        self.assertIn("Portfolio", english)
        self.assertIn("Ops", english)
        self.assertNotIn("过去", english)
        self.assertNotIn("目标", english)

    def test_proposal_does_not_invent_a_write(self):
        item, message = normalize_goal_proposal(
            {"action": "progress", "goal_id": 3, "progress": 140, "note": "投了两家"})
        self.assertFalse(item["confirmed"])
        self.assertEqual(item["progress"], 100)
        self.assertIn("尚未写入", message)
        empty, _ = normalize_goal_proposal({"action": "create", "note": "没有标题"})
        self.assertIsNone(empty)

    def test_prompt_prefers_work_over_unrelated_preference(self):
        items = [
            {"id": 1, "category": "preference", "content": "喜欢红茶"},
            {"id": 2, "category": "goal", "content": "准备转行做数据分析"},
            {"id": 3, "category": "work", "content": "这周改作品集的两页案例"},
        ]
        picked = select_memories_for_prompt(items, "数据分析面试怎么准备", "push")
        categories = [item["category"] for item in picked]
        self.assertIn("goal", categories)
        self.assertNotIn("preference", categories)
        pending = {"id": 9, "category": "work", "source": "suggestion",
                   "content": "One portfolio case is still unfinished."}
        self.assertEqual(select_memories_for_prompt([pending], "portfolio", "push"), [])
        self.assertFalse(memory_is_confirmed("suggestion"))
        self.assertTrue(memory_is_confirmed("auto"))
        self.assertTrue(memory_is_confirmed("manual"))

    def test_export_markdown_follows_locale_and_keeps_user_text(self):
        payload = {
            "exported_at": "2026-12-13T08:00:00Z",
            "disclaimer": "English disclaimer",
            "plan": "free",
            "transition": {"from_role": "零售管理", "to_role": "产品"},
            "goals": [{"id": 1, "title": "作品集草稿", "status": "active", "progress": 10, "source": "user"}],
            "checkins": [],
            "memories": [{"category": "work", "content": "作品集中的一个案例", "source": "manual",
                          "created_at": "2026-12-13"}],
            "memory_suggestions": [{"category": "event", "content": "One case is unfinished."}],
            "messages": [{"role": "user", "character": "girl", "content": "I am stuck on one case.",
                          "timestamp": "2026-12-13"}],
        }
        english = render_export_markdown(payload, "en")
        self.assertTrue(english.startswith("# My companion data export"))
        self.assertIn("Exported at:", english)
        self.assertIn("作品集草稿", english)
        self.assertIn("零售管理", english)
        self.assertIn("作品集中的一个案例", english)
        self.assertIn("Suggestions not confirmed", english)
        self.assertNotIn("我的陪伴数据导出", english)
        self.assertNotIn("导出时间", english)
        self.assertNotIn("来源", english)
        chinese = render_export_markdown(payload, "zh-CN")
        self.assertIn("# 我的陪伴数据导出", chinese)
        self.assertIn("导出时间：", chinese)
        self.assertIn("方案：", chinese)
        self.assertIn("转型方向", chinese)
        self.assertIn("- 从：零售管理", chinese)
        self.assertIn("- 到：产品", chinese)
        self.assertIn("来源 user", chinese)
        self.assertIn("记于", chinese)
        self.assertIn("作品集草稿", chinese)

    def test_english_extract_prompt_does_not_ask_for_chinese(self):
        english = memory_extract_prompt("en")
        self.assertIn("Write every fact in English", english)
        self.assertNotIn("简短事实", english)
        chinese = memory_extract_prompt("zh-CN")
        self.assertIn("简短事实", chinese)
        self.assertNotIn("Write every fact in English", chinese)

    def test_emergency_contact_needs_consent(self):
        refused = validate_emergency_contact("妈妈", "13800138000", False)
        self.assertFalse(refused["ok"])
        ok = validate_emergency_contact("妈妈", "13800138000", True)
        self.assertTrue(ok["ok"])
        self.assertTrue(ok["consent"])


class SurfaceTests(unittest.TestCase):
    def test_docs_hidden_on_render_and_production(self):
        self.assertFalse(should_expose_docs("production", ""))
        self.assertFalse(should_expose_docs("", "true"))
        self.assertTrue(should_expose_docs("test", "true"))
        self.assertTrue(should_expose_docs("", ""))

    def test_cors_rejects_wildcard(self):
        origins = build_cors_origins("https://ai-companion-ivory-two.vercel.app/", "*")
        self.assertIn("https://ai-companion-ivory-two.vercel.app", origins)
        self.assertIn("http://localhost:3000", origins)
        self.assertNotIn("*", origins)

    def test_english_crisis_resources_omit_china_numbers(self):
        phones = [item.get("phone") or "" for item in resources_for_locale("en")]
        self.assertNotIn("12356", phones)
        self.assertNotIn("010-82951332", phones)
        urls = " ".join(item.get("url") or "" for item in resources_for_locale("en"))
        self.assertIn("https://findahelpline.com/i/iasp", urls)
        self.assertIn("https://www.iasp.info/suicidalthoughts/", urls)
        self.assertIn("12356", [item.get("phone") for item in resources_for_locale("zh-CN")])

    def test_quota_month_uses_account_timezone(self):
        moment = datetime(2026, 4, 1, 3, 30, tzinfo=timezone.utc)
        self.assertEqual(quota_period("Asia/Shanghai", moment), "2026-04")
        self.assertEqual(quota_period("America/New_York", moment), "2026-03")
        self.assertEqual(quota_period("Not/AZone", moment), "2026-04")

    def test_shanghai_month_rolls_at_beijing_midnight(self):
        still_march = datetime(2026, 3, 31, 15, 30, tzinfo=timezone.utc)
        april = datetime(2026, 3, 31, 16, 30, tzinfo=timezone.utc)
        self.assertEqual(shanghai_period(still_march), "2026-03")
        self.assertEqual(shanghai_period(april), "2026-04")

    def test_display_price_and_stripe_unit(self):
        self.assertEqual(PRO_PRICE_LABEL, "¥39.9/月")
        monthly = {
            "currency": "cny", "unit_amount": 3990, "type": "recurring",
            "recurring": {"interval": "month", "interval_count": 1},
        }
        self.assertTrue(stripe_price_matches_cny(monthly))
        omitted_count = {
            "currency": "CNY", "unit_amount": "3990", "type": "recurring",
            "recurring": {"interval": "month"},
        }
        self.assertTrue(stripe_price_matches_cny(omitted_count))

        class Recurring:
            interval = "month"
            interval_count = 1

        class Price:
            currency = "cny"
            unit_amount = 3990
            type = "recurring"
            recurring = Recurring()

        self.assertTrue(stripe_price_matches_cny(Price()))
        self.assertFalse(stripe_price_matches_cny(
            {"currency": "usd", "unit_amount": 799, "type": "recurring",
             "recurring": {"interval": "month", "interval_count": 1}}))
        self.assertFalse(stripe_price_matches_cny(
            {"currency": "cny", "unit_amount": 40, "type": "recurring",
             "recurring": {"interval": "month", "interval_count": 1}}))
        self.assertFalse(stripe_price_matches_cny(
            {"currency": "cny", "unit_amount": 3990, "type": "recurring",
             "recurring": {"interval": "year", "interval_count": 1}}))
        self.assertFalse(stripe_price_matches_cny(
            {"currency": "cny", "unit_amount": 3990, "type": "one_time", "recurring": None}))
        self.assertFalse(stripe_price_matches_cny(
            {"currency": "cny", "unit_amount": 3990, "type": "recurring",
             "recurring": {"interval": "month", "interval_count": 12}}))

    def test_empty_secret_never_passes(self):
        self.assertFalse(ops_secret_ok("", "expected"))
        self.assertFalse(ops_secret_ok("expected", ""))
        self.assertFalse(ops_secret_ok("nope", "expected"))
        self.assertTrue(ops_secret_ok("expected", "expected"))


if __name__ == "__main__":
    unittest.main()
