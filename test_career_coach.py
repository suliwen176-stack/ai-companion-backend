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
        }
        for question, kind in cases.items():
            self.assertEqual(classify_career_problem(question), kind, question)

    def test_comparison_uses_only_user_materials(self):
        result = compare_materials("财务 Excel", "数字化 Excel SQL", "zh-CN")
        self.assertEqual(result["external_taxonomy"], "unavailable")
        self.assertIn("SQL", result["missing_from_resume"])
        self.assertIn("外部职业库", result["note"])
        empty = compare_materials("", "SQL", "en")
        self.assertIn("unavailable", empty["note"])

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

    def test_salary_result_does_not_invent_a_range(self):
        result = build_career_result("我想涨薪，怎么谈", locale="zh-CN")
        blob = str(result)
        self.assertEqual(result["salary_data"], "unavailable")
        self.assertNotIn("市场平均", blob)
        self.assertEqual(result["search"], "unavailable")


if __name__ == "__main__":
    unittest.main()
