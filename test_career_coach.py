"""职业分类、材料对比、回顾和面试反馈。不调用付费模型。"""
import unittest

from career_coach import (
    build_career_result,
    classify_career_problem,
    compare_materials,
    extract_document_text,
    interview_feedback,
    lookback_analysis,
)


class CareerCoachTests(unittest.TestCase):
    def test_ordinary_questions_are_classified(self):
        cases = {
            "我想从财务转去做企业数字化，但不知道从哪开始": "transition",
            "不知道自己适合做什么工作": "direction",
            "我想涨薪，怎么谈": "salary",
            "我想学一门技能，从哪学起": "learning",
            "考证有没有用": "learning",
            "领导不认可我的成绩，怎么沟通": "workplace",
            "I was laid off and my contract is ending": "layoff",
            "Can you review my resume against this job description?": "resume",
            "Help me prepare for the interview": "interview",
            "我该不该读研": "learning",
            "试用期被劝退了": "layoff",
            "我想出国工作": "direction",
        }
        self.assertEqual(classify_career_problem("工作上的事我想问问"), "unclear")
        self.assertEqual(classify_career_problem("今天吃什么"), "")
        for question, kind in cases.items():
            self.assertEqual(classify_career_problem(question), kind, question)

    def test_comparison_uses_only_user_materials(self):
        result = compare_materials("财务 Excel", "数字化 Excel SQL", "zh-CN")
        self.assertEqual(result["external_taxonomy"], "onet-31.1")
        self.assertIn("SQL", result["missing_from_resume"])
        self.assertIn("O*NET 31.1", result["note"])
        chinese = compare_materials(
            "负责研发费用辅助账审核，熟悉财务核算和Excel",
            "需要产品经理，负责需求分析和跨部门协作，熟悉SQL和数据分析",
            "zh-CN",
        )
        self.assertEqual(
            chinese["missing_from_resume"],
            ["SQL", "产品经理", "需求分析", "跨部门协作", "数据分析"],
        )
        self.assertEqual(chinese["only_in_resume"], ["Excel", "研发费用辅助账审核", "财务核算"])
        fragments = ("需要产品经理", "负责需求分析和跨", "部门协作", "熟悉", "和数据分析",
                     "负责研发费用辅助", "账审核")
        blob = chinese["missing_from_resume"] + chinese["only_in_resume"] + chinese["shared"]
        for fragment in fragments:
            self.assertNotIn(fragment, blob)
        empty = compare_materials("", "SQL", "en")
        self.assertIn("O*NET", empty["note"])

    def test_plain_text_extract_and_unsupported_type(self):
        self.assertIn("预算", extract_document_text("note.txt", "预算分析".encode()))
        with self.assertRaises(RuntimeError):
            extract_document_text("photo.png", b"not-a-document")
        from io import BytesIO
        from docx import Document
        document = Document()
        document.add_paragraph("SQL and Excel")
        buf = BytesIO()
        document.save(buf)
        self.assertIn("SQL", extract_document_text("cv.docx", buf.getvalue()))

    def test_lookback_and_interview_do_not_invent_progress(self):
        analysis = lookback_analysis(
            [{"id": 1, "title": "写出第一步", "progress": 0, "status": "active"}],
            [],
            "zh-CN",
        )
        self.assertIn("写出第一步", analysis["stalled"])
        self.assertTrue(analysis["missing"])
        feedback = interview_feedback("还行", "en")
        self.assertTrue(feedback["missing"])
        self.assertIn("not a prediction", feedback["note"])
        self.assertIsNone(__import__("re").search(r"[\u4e00-\u9fff]", feedback["clear"]))
        concrete = interview_feedback(
            "我在审核研发费用时，发现三个项目的人员工时和立项书对不上，我逐项核对后调整了分摊，最后材料一次通过。",
            "zh-CN",
            question="讲一次你核对出问题并处理完的经历。",
        )
        self.assertIn("情境", concrete["clear"])
        self.assertIn("动作", concrete["clear"])
        self.assertIn("结果", concrete["clear"])
        self.assertNotIn("The answer", concrete["clear"])
        self.assertEqual(concrete["relevance"], "related")

    def test_salary_result_does_not_invent_a_range(self):
        result = build_career_result("我想涨薪，怎么谈", locale="zh-CN")
        blob = str(result)
        self.assertEqual(result["salary_data"], "unavailable")
        self.assertNotIn("市场平均", blob)
        self.assertEqual(result["search"], "unavailable")

    def test_next_step_uses_saved_direction_goal_and_checkin(self):
        result = build_career_result(
            "我想从财务转去做企业数字化，但不知道从哪开始",
            profile={"from_role": "财务", "to_role": "企业数字化"},
            goals=[{"id": 1, "title": "写出转型第一步", "progress": 40, "status": "active"}],
            checkins=[{"goal_id": 1, "goal_title": "写出转型第一步",
                       "note": "还没开始，卡在不知道先学什么"}],
            locale="zh-CN",
        )
        self.assertIn("财务", result["next_step"])
        self.assertIn("企业数字化", result["next_step"])
        self.assertIn("写出转型第一步", result["next_step"])
        self.assertIn("40%", result["next_step"])
        self.assertIn("还没开始，卡在不知道先学什么", result["next_step"])
        self.assertNotEqual(result["next_step"], "把现在的角色和目标角色之间的差距写下来")
        unclear = build_career_result("工作上的事我想问问", locale="zh-CN")
        self.assertEqual(unclear["problem_type"], "unclear")
        self.assertTrue(unclear["clarifying_question"])
        self.assertTrue(unclear["next_step"])


if __name__ == "__main__":
    unittest.main()
