"""职业分类、材料对比、回顾和面试反馈。不调用付费模型。"""
import json
import unittest

from career_coach import (
    apply_model_coaching,
    apply_model_comparison,
    build_career_result,
    career_prompt_block,
    classify_career_problem,
    compare_materials,
    documents_relevant_to_question,
    extract_document_text,
    interview_background_documents,
    interview_question_leaves_requested_role,
    jd_matches_interview_role,
    join_interview_list,
    tidy_english_review_text,
    interview_feedback,
    lookback_analysis,
    address_as_user,
    coaching_prompt,
    parse_interview_question,
    named_roles_in_question,
    documents_cover_named_roles,
    saved_documents_for_question,
    coaching_wrong_language,
    localize_direction_labels,
)


def json_text():
    return (
        '{"known":["对方说领导不认可成绩"],"missing":["还没有对方要看的证据"],'
        '"options":[{"option":"先写一页绩效说明","tradeoff":"对方仍可能不认同"}],'
        '"next_step":"今晚写一页绩效说明，列出结果和证据"}'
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
            "年底合同不续了，我该怎么办": "layoff",
            "我想申请内部转岗": "transition",
            "我想离职但不知道下一份做什么": "direction",
            "绩效被打了低分": "workplace",
            "我想创业": "direction",
            "家里催我考公务员": "direction",
            "我在公司干了八年财务，想换个赛道，但不知道自己干嘛": "transition",
            "我想考CPA": "learning",
            "我是应届生，没有实习经历怎么办": "direction",
            "老板天天骂我，我想辞职又怕找不到工作": "workplace",
            "远程工作和坐班怎么选": "direction",
            "我想转做数据分析，需要补什么": "skill_gap",
            "我想回国发展": "direction",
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
        self.assertIn("产品经理", chinese["missing_from_resume"])
        self.assertIn("SQL", chinese["missing_from_resume"])
        self.assertIn("跨部门协作", chinese["missing_from_resume"])
        self.assertEqual(chinese["only_in_resume"], ["Excel", "研发费用辅助账审核", "财务核算"])
        fragments = ("需要产品经理", "负责需求分析和跨", "部门协作", "熟悉", "和数据分析",
                     "负责研发费用辅助", "账审核")
        blob = chinese["missing_from_resume"] + chinese["only_in_resume"] + chinese["shared"]
        for fragment in fragments:
            self.assertNotIn(fragment, blob)
        empty = compare_materials("", "SQL", "en")
        self.assertIn("O*NET", empty["note"])
        realistic = compare_materials(
            "个人简历\n工作经历\n2018.07-至今 某科技公司 财务专员\n"
            "1. 负责研发费用辅助账审核，核对人员工时和立项书\n"
            "2. 使用 Excel 做预算和月度核算\n"
            "3. 熟悉财务核算流程\n技能\nExcel、财务核算\n",
            "岗位职责\n1.负责产品需求调研\n2.熟悉跨部门协作，推动需求落地\n"
            "3.熟悉财务核算\n任职要求\n1. 熟悉 SQL 和数据分析\n"
            "2. 熟练使用 Excel\n3. 有产品经理经验者优先\n",
            "zh-CN",
        )
        blob = realistic["missing_from_resume"] + realistic["only_in_resume"] + realistic["shared"]
        for junk in ("岗位职责", "1.负责产品需求调研", "2.熟悉", "工作经历",
                     "2018.07-至今某科技公司财务专员", "审核", "使用"):
            self.assertNotIn(junk, blob)
        self.assertIn("财务核算", realistic["shared"])
        self.assertTrue(any("Excel" in item or "excel" in item.lower() for item in realistic["shared"]))
        self.assertIn("产品需求调研", realistic["missing_from_resume"])
        self.assertIn("SQL", realistic["missing_from_resume"])
        pair = compare_materials(
            "工作经历\n2018.07-至今 某科技公司 财务专员\n"
            "负责研发费用辅助账的建立与审核，核对人员工时、设备使用和材料领用，编制高新申报材料。\n"
            "使用Excel和金蝶完成月度核算与成本分摊。\n"
            "参与跨部门沟通，向研发部门收集立项书和工时记录。\n",
            "岗位职责\n1. 负责产品需求调研、需求分析和产品方案设计\n"
            "2. 推动跨部门协作，跟进研发上线\n任职要求\n"
            "1. 3年以上产品经理经验\n2. 熟悉SQL，能够独立进行数据分析\n"
            "3. 具备良好的沟通能力和文档能力\n",
            "zh-CN",
        )
        self.assertIn("跨部门协作", pair["shared"])
        self.assertNotIn("金蝶完成月度核算", pair["only_in_resume"])
        tax = compare_materials(
            "王女士\n教育背景\n• 负责税务申报、发票管理和纳税调整\n•使用用友\n",
            "我们正在招聘税务主管\n你将负责\n统筹公司税务筹划与申报\n",
            "zh-CN",
        )
        blob = tax["missing_from_resume"] + tax["only_in_resume"]
        for junk in ("我们正在招聘税务主管", "你将负责", "王女士", "教育背景", "•负责税务申报"):
            self.assertNotIn(junk, blob)
        self.assertIn("税务申报", tax["shared"])
        analysis = compare_materials(
            "负责客户需求访谈和需求文档撰写，组织产品评审。跟进开发进度，推动版本按期上线。"
            "用数据看板分析用户留存，输出分析报告。技能：熟练使用 SQL、Tableau",
            "数据分析师 ... 负责业务数据提取与清洗 ... 撰写数据分析报告 ... 熟练掌握 SQL ... "
            "熟悉 Python 或 R ... 有数据可视化经验者优先",
            "zh-CN",
        )
        self.assertTrue(any("分析报告" in item for item in analysis["shared"]))
        self.assertNotIn("数据分析师", analysis["missing_from_resume"])
        content = compare_materials(
            "负责公众号内容策划与日常更新 ... 策划并执行线上活动 ... 统计活动数据并复盘",
            "负责微信公众号、小红书的内容运营 ... 策划线上活动 ... 分析运营数据",
            "zh-CN",
        )
        self.assertTrue(content["shared"])
        english = compare_materials(
            "Financial analyst. Advanced Excel. Build financial models.",
            "Financial analyst required. Advanced Excel required. Analyze models. Build reports.",
            "en",
        )
        self.assertIn("Financial analyst", english["shared"])
        self.assertIn("Advanced Excel", english["shared"])
        self.assertNotIn("Financial", english["shared"])
        self.assertNotIn("Analyze", english["missing_from_resume"])
        from career_coach import coaching_prompt
        prompt = coaching_prompt(
            {"problem_type": "resume", "known": [], "missing": [], "comparison": None,
             "search": "unavailable", "salary_data": "unavailable", "options": [], "next_step": ""},
            "这份简历和职位描述差在哪",
            "zh-CN",
            [{"kind": "resume", "filename": "r.txt", "text": "输出分析报告"}],
        )
        self.assertIn("输出分析报告", prompt)
        offer_prompt = coaching_prompt(
            {"problem_type": "direction", "known": [], "missing": [], "comparison": None,
             "search": "unavailable", "salary_data": "unavailable", "options": [], "next_step": ""},
            "拿到两个offer怎么选",
            "zh-CN",
            [{"kind": "jd", "filename": "jd.txt", "text": "开拓并维护重点客户，完成业绩目标"}],
        )
        self.assertNotIn("开拓并维护重点客户", offer_prompt)
        self.assertNotIn("大客户经理", offer_prompt)
        self.assertNotIn("jd.txt", offer_prompt)
        offer_known = build_career_result(
            "拿到两个offer怎么选",
            documents=[
                {"kind": "resume", "filename": "resume.txt", "text": "开发新客户"},
                {"kind": "jd", "filename": "jd.txt", "text": "开拓并维护重点客户"},
            ],
            locale="zh-CN",
        )
        offer_blob = " ".join(offer_known["known"])
        self.assertNotIn("jd.txt", offer_blob)
        self.assertNotIn("resume.txt", offer_blob)
        self.assertNotIn("开发新客户", offer_blob)
        next_prompt = coaching_prompt(
            {"problem_type": "direction", "known": [], "missing": [], "comparison": None,
             "search": "unavailable", "salary_data": "unavailable", "options": [], "next_step": ""},
            "我想离职但不知道下一份做什么",
            "zh-CN",
            [
                {"kind": "resume", "filename": "resume.txt", "text": "财务核算 Excel"},
                {"kind": "jd", "filename": "jd.txt", "text": "产品经理 需求分析"},
            ],
        )
        self.assertIn("财务核算 Excel", next_prompt)
        self.assertNotIn("产品经理 需求分析", next_prompt)
        self.assertIn("不要把已保存的职位描述当成已经选定的下一份工作", next_prompt)
        self.assertTrue(documents_relevant_to_question("我想离职但不知道下一份做什么", "direction"))
        from career_coach import open_next_job_question, should_compare_saved_documents
        self.assertTrue(open_next_job_question("我想离职但不知道下一份做什么"))
        self.assertFalse(should_compare_saved_documents(
            "我想离职但不知道下一份做什么",
            "direction",
            [
                {"kind": "resume", "text": "财务核算 Excel"},
                {"kind": "jd", "text": "产品经理 需求分析"},
            ],
        ))
        self.assertTrue(documents_relevant_to_question("这份简历和职位描述差在哪", "resume"))
        self.assertTrue(documents_relevant_to_question("请对照简历和职位描述看匹配度", "resume"))
        self.assertFalse(documents_relevant_to_question(
            "我想转产品经理，但没有用户研究经验，怎么补", "skill_gap"))
        self.assertFalse(documents_relevant_to_question(
            "工作五年想换行业，但不知道往哪转", "direction"))
        self.assertFalse(documents_relevant_to_question(
            "我想转产品经理，但没有用户研究经验，怎么补", "transition"))
        sales_docs = [
            {"kind": "resume", "filename": "resume.txt", "text": "销售经验 开发新客户 维护客户关系"},
            {"kind": "jd", "filename": "jd.txt", "text": "大客户经理 商务谈判 熟练使用CRM系统"},
        ]
        skill_prompt = coaching_prompt(
            {"problem_type": "skill_gap", "known": ["已上传resume: resume.txt"], "missing": [],
             "comparison": {"shared": ["销售经验"]}, "search": "unavailable",
             "salary_data": "unavailable", "options": [], "next_step": ""},
            "我想转产品经理，但没有用户研究经验，怎么补",
            "zh-CN",
            sales_docs,
        )
        self.assertNotIn("销售经验 开发新客户", skill_prompt)
        self.assertNotIn("大客户经理", skill_prompt)
        self.assertNotIn("resume.txt", skill_prompt)
        self.assertNotIn("jd.txt", skill_prompt)
        self.assertIn('"comparison": null', skill_prompt)
        direction_prompt = coaching_prompt(
            {"problem_type": "direction", "known": [], "missing": [], "comparison": None,
             "search": "unavailable", "salary_data": "unavailable", "options": [], "next_step": ""},
            "工作五年想换行业，但不知道往哪转",
            "zh-CN",
            sales_docs,
        )
        self.assertNotIn("销售经验 开发新客户", direction_prompt)
        self.assertNotIn("熟练使用CRM系统", direction_prompt)
        skill_known = build_career_result(
            "我想转产品经理，但没有用户研究经验，怎么补",
            documents=sales_docs,
            locale="zh-CN",
        )
        skill_blob = " ".join(skill_known["known"])
        self.assertNotIn("resume.txt", skill_blob)
        self.assertNotIn("jd.txt", skill_blob)
        self.assertNotIn("开发新客户", skill_blob)
        self.assertIsNone(skill_known["comparison"])
        finance_docs = [
            {"kind": "resume", "filename": "resume.txt",
             "text": "8年科技企业财税与合规经验，熟悉研发费用归集、高新申报、财务核算、跨部门沟通协作。"},
            {"kind": "jd", "filename": "jd.txt",
             "text": "招聘财税数字化产品经理：要求具备产品需求调研、方案设计、跨部门沟通协作、熟悉SQL和原型文档编写，有产品经理经验优先。"},
        ]
        self.assertTrue(documents_relevant_to_question(
            "我想从财务转产品经理，差距在哪", "transition", finance_docs))
        self.assertFalse(documents_relevant_to_question(
            "我想从财务转产品经理，差距在哪", "transition", sales_docs))
        self.assertFalse(documents_relevant_to_question(
            "我想转产品经理，但没有用户研究经验，怎么补", "skill_gap", sales_docs))
        self.assertFalse(documents_relevant_to_question(
            "拿到两个offer怎么选", "direction", finance_docs))
        self.assertFalse(documents_relevant_to_question(
            "公司让我签竞业协议，我该签吗", "workplace", finance_docs))
        gap_prompt = coaching_prompt(
            {"problem_type": "transition", "known": [], "missing": [], "comparison": None,
             "search": "unavailable", "salary_data": "unavailable", "options": [], "next_step": ""},
            "我想从财务转产品经理，差距在哪",
            "zh-CN",
            finance_docs,
        )
        self.assertIn("财务核算", gap_prompt)
        self.assertIn("财税数字化产品经理", gap_prompt)
        gap_known = build_career_result(
            "我想从财务转产品经理，差距在哪",
            documents=finance_docs,
            locale="zh-CN",
        )
        gap_blob = " ".join(gap_known["known"])
        self.assertIn("财务核算", gap_blob)
        self.assertIn("产品经理", gap_blob)
        self.assertIn("已上传的简历", gap_blob)
        self.assertIn("已上传的职位描述", gap_blob)
        self.assertIn("简历原文：", gap_blob)
        self.assertIn("职位描述原文：", gap_blob)
        self.assertNotIn("resume原文：", gap_blob)
        self.assertNotIn("jd原文：", gap_blob)
        self.assertNotIn("resume.txt", gap_blob)
        self.assertNotIn("jd.txt", gap_blob)
        next_known = build_career_result(
            "我想离职但不知道下一份做什么",
            documents=finance_docs,
            locale="zh-CN",
        )
        next_blob = " ".join(next_known["known"])
        self.assertIn("财务核算", next_blob)
        self.assertIn("简历原文：", next_blob)
        self.assertNotIn("职位描述原文：", next_blob)
        self.assertNotIn("产品经理经验优先", next_blob)
        self.assertNotIn("jd原文：", next_blob)
        self.assertNotIn("finance_resume.txt", gap_blob)
        self.assertNotIn("pm_jd.txt", gap_blob)
        self.assertEqual(join_interview_list(["strategy.", "a campaign."], True), "strategy, a campaign")
        self.assertEqual(
            tidy_english_review_text("strategy., You do not describe"),
            "strategy, You do not describe",
        )
        self.assertTrue(interview_question_leaves_requested_role(
            "The role is a tax and finance digital product manager. Tell me about a requirement.",
            "content marketing manager",
            finance_docs,
        ))
        self.assertFalse(interview_question_leaves_requested_role(
            "Tell me about a content marketing campaign you planned.",
            "content marketing manager",
            finance_docs,
        ))
        self.assertFalse(jd_matches_interview_role(finance_docs[1]["text"], "content marketing manager"))
        self.assertTrue(jd_matches_interview_role(finance_docs[1]["text"], "product manager"))
        from career_coach import career_needs_outside_facts, parse_search_web_output, sources_contain_salary
        self.assertTrue(career_needs_outside_facts("产品经理现在的薪资大概多少", "salary"))
        self.assertFalse(career_needs_outside_facts("领导不认可我的成绩，怎么沟通", "workplace"))
        self.assertFalse(career_needs_outside_facts("我现在需要什么帮助", "unclear"))
        self.assertTrue(career_needs_outside_facts("产品经理现在需要什么技能", "skill_gap"))
        self.assertTrue(career_needs_outside_facts("产品经理现在需要什么能力", "skill_gap"))
        self.assertTrue(career_needs_outside_facts("产品经理现在需要什么要求", "skill_gap"))
        multiline = parse_search_web_output(
            "以下是联网搜索结果：\n"
            "- 产品经理薪酬观察：一线城市\n产品经理年薪约 30 万"
            "（来源: https://example.com/pm-salary）"
        )
        self.assertEqual(multiline[0]["url"], "https://example.com/pm-salary")
        self.assertIn("年薪约 30 万", multiline[0]["snippet"])
        from career_coach import format_interview_clear
        rebuilt = format_interview_clear(
            "回答提到了核对材料，但还没有写结果。",
            ["核对材料"],
            ["结果"],
            "再答一次并补上结果。",
            False,
        )
        self.assertEqual(
            rebuilt,
            "已有：核对材料。\n还缺：结果。\n再答一次并补上结果。",
        )
        split = format_interview_clear(
            "回答提到了核对材料。还没有写结果。请再答一次。",
            [],
            [],
            "",
            False,
        )
        self.assertEqual(split, "回答提到了核对材料。\n还没有写结果。\n请再答一次。")
        parsed = parse_search_web_output(
            "以下是联网搜索结果：\n"
            "- 产品经理薪酬观察：一线城市产品经理年薪约 30 万"
            "（来源: https://example.com/pm-salary）"
        )
        self.assertEqual(parsed[0]["url"], "https://example.com/pm-salary")
        self.assertTrue(sources_contain_salary(parsed))
        from career_coach import salary_figures_from_sources
        self.assertEqual(salary_figures_from_sources(parsed), [{
            "figure": "年薪约 30 万",
            "source_title": "产品经理薪酬观察",
            "source_url": "https://example.com/pm-salary",
        }])
        self.assertEqual(salary_figures_from_sources([{
            "title": "岗位说明",
            "url": "https://example.com/role",
            "snippet": "需要产品需求调研和跨部门沟通",
        }]), [])
        self.assertEqual(salary_figures_from_sources([{
            "title": "公司介绍",
            "url": "https://example.com/company",
            "snippet": "该公司有 3万 名员工，成立于 2018 年",
        }]), [])
        self.assertEqual(salary_figures_from_sources([{
            "title": "应用数据",
            "url": "https://example.com/app",
            "snippet": "下载量达到 10k，页面浏览 5千",
        }]), [])
        self.assertEqual(salary_figures_from_sources([{
            "title": "团队介绍",
            "url": "https://example.com/team",
            "snippet": "团队规模 8千人",
        }]), [])
        ranged = salary_figures_from_sources([{
            "title": "Pay range",
            "url": "https://example.com/pay",
            "snippet": "The salary range is 80k to 120k USD",
        }])
        self.assertEqual(len(ranged), 1)
        self.assertEqual(ranged[0]["figure"], "salary range is 80k to 120k USD")
        self.assertIn("80k to 120k USD", ranged[0]["figure"])
        self.assertNotEqual(ranged[0]["figure"], "80k")
        self.assertNotEqual(ranged[0]["figure"], "120k")
        dollars = salary_figures_from_sources([{
            "title": "Pay note",
            "url": "https://example.com/usd",
            "snippet": "The compensation is $90,000 per year",
        }])
        self.assertEqual(len(dollars), 1)
        self.assertIn("$90,000", dollars[0]["figure"])
        self.assertIn(dollars[0]["figure"], "The compensation is $90,000 per year")
        self.assertEqual(salary_figures_from_sources([{
            "title": "Headcount",
            "url": "https://example.com/staff",
            "snippet": "The company has $90,000 employees",
        }]), [])
        from career_coach import known_already_names_document, apply_resume_rewrite, comparison_labels_have_chinese
        self.assertTrue(known_already_names_document(
            ["已上传的简历：5年财务经历"], "已上传的简历"))
        self.assertTrue(known_already_names_document(
            ["简历原文：5年财务经历"], "已上传的简历"))
        self.assertTrue(known_already_names_document(
            ["职位描述原文：产品经理要求数据分析"], "已上传的职位描述"))
        self.assertTrue(known_already_names_document(
            ["The resume lists five years of finance work."], "Uploaded resume"))
        self.assertTrue(known_already_names_document(
            ["The job description asks for data analysis."], "Uploaded job description"))
        self.assertFalse(known_already_names_document(
            ["已记录的方向：财务 → 产品经理。"], "已上传的简历"))
        from career_coach import drop_bare_document_labels, clarifying_asks_same_thing, avoid_repeated_clarifying_question, ensure_clarifying_question
        self.assertEqual(
            drop_bare_document_labels(
                ["已上传的职位描述", "已上传的简历", "职位描述原文：产品经理", "简历原文：财务经历"],
                "zh-CN",
            ),
            ["职位描述原文：产品经理", "简历原文：财务经历"],
        )
        previous = "你目前有没有机会在现有工作中参与跨部门项目，或者接触研发协作？"
        reworded = "目前是否有机会在现有工作中参与跨部门项目或接触研发协作"
        self.assertTrue(clarifying_asks_same_thing(previous, reworded))
        self.assertFalse(clarifying_asks_same_thing(previous, "你的目标岗位是什么？"))
        repeated = avoid_repeated_clarifying_question(
            {"clarifying_question": reworded, "missing": [reworded, "还没写目标岗位"]},
            previous,
            True,
        )
        self.assertEqual(repeated["clarifying_question"], "还没写目标岗位")
        asked_again = ensure_clarifying_question(repeated, "zh-CN")
        self.assertIn("还没写目标岗位", asked_again["clarifying_question"])
        self.assertTrue(asked_again["clarifying_question"].endswith("？"))
        self.assertNotIn("跨部门", asked_again["clarifying_question"])
        only_same = avoid_repeated_clarifying_question(
            {"clarifying_question": reworded, "missing": [reworded]},
            previous,
            True,
        )
        self.assertEqual(only_same["clarifying_question"], "")
        fresh = avoid_repeated_clarifying_question(
            {"clarifying_question": "你的目标岗位是什么？", "missing": ["目标岗位还没写"]},
            previous,
            True,
        )
        self.assertEqual(fresh["clarifying_question"], "你的目标岗位是什么？")
        self.assertTrue(comparison_labels_have_chinese({
            "shared": ["数据分析经验"],
            "missing_from_resume": [],
            "only_in_resume": ["财务工作经历"],
        }))
        rewritten = apply_resume_rewrite(
            json.dumps({"bullets": [{
                "bullet": "核对了月度预算",
                "source_phrase": "核对月度预算",
                "situation": "",
                "task": "",
                "action": "核对月度预算",
                "result": "节省 20%",
                "missing": [],
            }]}, ensure_ascii=False),
            "负责核对月度预算",
            "zh-CN",
        )
        self.assertEqual(rewritten[0]["source_phrase"], "核对月度预算")
        self.assertEqual(rewritten[0]["result"], "")
        self.assertNotIn("result", rewritten[0]["missing"])
        self.assertTrue(any("结果" in item for item in rewritten[0]["missing"]))
        leaked = apply_resume_rewrite(
            json.dumps({"bullets": [{
                "bullet": "整理费用数据并写报告",
                "source_phrase": "整理费用数据并写报告",
                "missing": [
                    "项目背景与目标（situation/task）",
                    "个人在项目中的具体角色与动作细节",
                    "项目成果与量化结果",
                    "action",
                ],
            }]}, ensure_ascii=False),
            "整理费用数据并写报告",
            "zh-CN",
        )
        leaked_blob = " ".join(leaked[0]["missing"])
        self.assertNotIn("situation", leaked_blob)
        self.assertNotIn("task", leaked_blob)
        self.assertNotIn("action", leaked_blob)
        short_labels = apply_resume_rewrite(
            json.dumps({"bullets": [{
                "bullet": "整理费用数据并写报告",
                "source_phrase": "整理费用数据并写报告",
                "missing": ["结果", "量化指标", "应用场景, 结果, 你具体做了什么", "项目背景"],
            }]}, ensure_ascii=False),
            "整理费用数据并写报告",
            "zh-CN",
        )
        short_blob = " ".join(short_labels[0]["missing"])
        for label in ("结果", "量化指标", "应用场景", "项目背景", "你具体做了什么"):
            self.assertNotIn(label, short_labels[0]["missing"])
        self.assertIn("简历未写明这项工作的具体结果", short_blob)
        self.assertIn("简历未写明这项工作的量化指标", short_blob)
        self.assertIn("简历未写明这项工作的应用场景", short_blob)
        self.assertIn("简历未写明这项工作的项目背景", short_blob)
        self.assertIn("简历未写明你在这项工作中具体做了什么", short_blob)
        self.assertTrue(all("未写明" in item for item in short_labels[0]["missing"]))
        english_labels = apply_resume_rewrite(
            json.dumps({"bullets": [{
                "bullet": "Organized expense data and wrote the report.",
                "source_phrase": "整理费用数据并写报告",
                "missing": ["result", "quantified result", "context", "background"],
            }]}),
            "整理费用数据并写报告",
            "en",
        )
        english_blob = " ".join(english_labels[0]["missing"])
        for label in ("result", "quantified result", "context", "background"):
            self.assertNotIn(label, english_labels[0]["missing"])
        self.assertIn("does not state the result", english_blob)
        self.assertIn("quantified result", english_blob)
        self.assertIn("does not state the context", english_blob)
        self.assertIn("does not state the background", english_blob)
        kept_sentence = apply_resume_rewrite(
            json.dumps({"bullets": [{
                "bullet": "整理费用数据并写报告",
                "source_phrase": "整理费用数据并写报告",
                "missing": ["未说明月结、预算和费用分析的具体成果或量化结果"],
            }]}, ensure_ascii=False),
            "整理费用数据并写报告",
            "zh-CN",
        )
        self.assertEqual(
            kept_sentence[0]["missing"],
            ["未说明月结、预算和费用分析的具体成果或量化结果"],
        )
        from career_coach import guard_problem_type, apply_model_classification, clarifying_is_question, ensure_clarifying_question
        self.assertEqual(
            apply_model_classification(
                "我拿到两个offer，一个稳定但钱少，一个钱多但不稳定，怎么选",
                '{"problem_type":"direction"}',
            ),
            "salary",
        )
        self.assertEqual(
            guard_problem_type("离职时公司要我签竞业协议，我该注意什么", "transition"),
            "unclear",
        )
        self.assertFalse(clarifying_is_question(
            "项目中你具体负责的动作细节（如数据整理方式、报告结构、分析结论）。", "zh-CN"))
        asked = ensure_clarifying_question({
            "clarifying_question": "项目中你具体负责的动作细节（如数据整理方式、报告结构、分析结论）。",
            "missing": ["项目中你具体负责的动作细节（如数据整理方式、报告结构、分析结论）。"],
        }, "zh-CN")
        self.assertTrue(clarifying_is_question(asked["clarifying_question"], "zh-CN"))
        self.assertTrue(known_already_names_document(
            ["Finance experience includes budget checks and compliance work."],
            "Uploaded resume",
            "8年科技企业财税与合规经验",
            "en",
        ))
        self.assertEqual(apply_resume_rewrite("{}", "", "zh-CN"), [])
        self.assertEqual(parse_search_web_output("搜索失败：Timeout"), [])
        self.assertEqual(
            [doc["kind"] for doc in interview_background_documents(finance_docs, "content marketing manager")],
            ["resume"],
        )
        self.assertEqual(
            [doc["kind"] for doc in interview_background_documents(finance_docs, "product manager")],
            ["resume", "jd"],
        )
        long_resume = "财务核算 " + ("跨部门沟通协作与研发费用归集。" * 20)
        long_jd = "招聘财税数字化产品经理：" + ("产品需求调研与方案设计。" * 20)
        long_docs = [
            {"kind": "resume", "filename": "finance_resume.txt", "text": long_resume},
            {"kind": "jd", "filename": "pm_jd.txt", "text": long_jd},
        ]
        long_known = build_career_result(
            "这份简历和职位描述差在哪",
            documents=long_docs,
            locale="zh-CN",
        )
        excerpt_lines = [
            line for line in long_known["known"]
            if line.startswith("简历原文：") or line.startswith("职位描述原文：")
        ]
        self.assertEqual(len(excerpt_lines), 2)
        for line in excerpt_lines:
            body = line.split("：", 1)[1]
            self.assertLessEqual(len(body), 160)
            self.assertNotIn("\n", line)
            self.assertTrue(body.endswith("…"))
        long_prompt = coaching_prompt(
            {"problem_type": "resume", "known": long_known["known"], "missing": [], "comparison": None,
             "search": "unavailable", "salary_data": "unavailable", "options": [], "next_step": ""},
            "这份简历和职位描述差在哪",
            "zh-CN",
            long_docs,
        )
        self.assertIn(long_resume, long_prompt)
        self.assertIn(long_jd, long_prompt)
        overtime_prompt = coaching_prompt(
            {"problem_type": "workplace", "known": [], "missing": [], "comparison": None,
             "search": "unavailable", "salary_data": "unavailable", "options": [], "next_step": ""},
            "公司要我加班不给钱",
            "zh-CN",
            [{"kind": "jd", "filename": "jd.txt", "text": "产品经理 需求分析"}],
        )
        self.assertNotIn("产品经理 需求分析", overtime_prompt)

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
        weak = interview_feedback(
            "我觉得我沟通能力比较好，也愿意学习。",
            "zh-CN",
            question="讲一次你和别人意见不同、最后把事情推进了的经历。",
            role="产品经理",
        )
        self.assertNotIn("你做的动作", weak["present"])
        self.assertTrue(any("动作" in item for item in weak["missing"]))
        from career_coach import interview_question
        asked = interview_question("zh-CN", 0, "产品经理", [
            {"kind": "jd", "text": "负责产品需求调研，熟悉 SQL"},
        ])
        self.assertIn("产品经理", asked)
        self.assertNotEqual(asked, "请用一件你真正做过的事，说明你为什么考虑这个方向。")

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
        self.assertEqual(result["advice_source"], "unavailable")
        self.assertEqual(result["options"], [])
        self.assertEqual(result["next_step"], "")
        self.assertTrue(any("财务" in item for item in result["known"]))
        unclear = build_career_result("工作上的事我想问问", locale="zh-CN")
        self.assertEqual(unclear["advice_source"], "unavailable")
        self.assertEqual(unclear["options"], [])
        self.assertEqual(unclear["clarifying_question"], "")
        salary = build_career_result(
            "我想涨薪，怎么谈",
            profile={"from_role": "财务", "to_role": "企业数字化"},
            goals=[{"id": 1, "title": "写出转型第一步", "progress": 40, "status": "active"}],
            checkins=[{"goal_id": 1, "goal_title": "写出转型第一步",
                       "note": "还没开始，卡在不知道先学什么"}],
            locale="zh-CN",
        )
        resume = build_career_result(
            "这份简历和职位描述差在哪",
            profile={"from_role": "财务", "to_role": "企业数字化"},
            goals=[{"id": 1, "title": "写出转型第一步", "progress": 40, "status": "active"}],
            checkins=[{"goal_id": 1, "goal_title": "写出转型第一步",
                       "note": "还没开始，卡在不知道先学什么"}],
            locale="zh-CN",
        )
        for item in (salary, resume):
            blob = item["next_step"] + " ".join(opt["option"] for opt in item["options"])
            self.assertNotIn("写出转型第一步", blob)
            self.assertNotIn("还没开始，卡在不知道先学什么", blob)
            self.assertEqual(item["advice_source"], "unavailable")
            self.assertIn("不可用", item["advice_note"])

    def test_model_coaching_is_used_only_when_checkable(self):
        base = build_career_result("领导不认可我的成绩，怎么沟通", locale="zh-CN")
        good = apply_model_coaching(base, json_text(), "领导不认可我的成绩，怎么沟通", "zh-CN")
        self.assertEqual(good["advice_source"], "model")
        self.assertIn("绩效说明", good["next_step"])
        self.assertNotIn("deepseek-chat", good["advice_note"])
        self.assertNotIn("确定性核对", good["advice_note"])
        self.assertNotIn("不要声称已经搜索过", good["search_note"])
        self.assertIn("已确认记录", good["advice_note"])
        bad = apply_model_coaching(
            base,
            '{"known":["在某不知名公司做到总监"],"missing":[],"options":[{"option":"去谈","tradeoff":"快"}],"next_step":"按市场平均年薪 80 万去要价"}',
            "领导不认可我的成绩，怎么沟通",
            "zh-CN",
        )
        self.assertEqual(bad["advice_source"], "unavailable")
        self.assertEqual(bad["next_step"], "")
        rejected = apply_model_comparison(
            {},
            '{"shared":["优化内容策略"],"missing_from_resume":["职责"],"only_in_resume":[]}',
            "负责公众号内容策划",
            "负责微信公众号内容运营",
        )
        self.assertIsNone(rejected)

    def test_quote_backed_comparison_keeps_paraphrase_and_drops_fake_quote(self):
        resume = "开发新客户，完成月度销售指标"
        jd = "开拓并维护重点客户，完成业绩目标"
        accepted = apply_model_comparison(
            {},
            '{"shared":[{"item":"开拓客户","resume_quote":"开发新客户","jd_quote":"开拓并维护重点客户"}],'
            '"missing_from_resume":[],"only_in_resume":[]}',
            resume,
            jd,
        )
        self.assertEqual(accepted["shared"], ["开拓客户"])
        self.assertEqual(accepted["missing_from_resume"], [])
        mixed = apply_model_comparison(
            {},
            '{"shared":['
            '{"item":"开拓客户","resume_quote":"开发新客户","jd_quote":"开拓并维护重点客户"},'
            '{"item":"编造的共享项","resume_quote":"开发新客户","jd_quote":"并不存在的职位要求"}'
            '],"missing_from_resume":[{"item":"业绩目标","jd_quote":"完成业绩目标"}],'
            '"only_in_resume":[]}',
            resume,
            jd,
        )
        self.assertEqual(mixed["shared"], ["开拓客户"])
        self.assertNotIn("编造的共享项", mixed["shared"])
        self.assertEqual(mixed["missing_from_resume"], ["业绩目标"])

    def test_chat_brief_omits_none_type_and_empty_coaching(self):
        result = build_career_result(
            "领导不认可我的成绩，怎么沟通",
            documents=[{"kind": "resume", "filename": "resume.txt", "text": "财务分析 Excel"}],
            locale="zh-CN",
        )
        block = career_prompt_block(result, "zh-CN")
        self.assertNotIn("问题类型：none", block)
        self.assertNotIn("缺少：", block)
        self.assertNotIn("选项：", block)
        self.assertNotIn("下一步：", block)
        self.assertIn("已知：", block)
        self.assertFalse(any("财务分析 Excel" in item for item in result["known"]))
        resume_result = build_career_result(
            "这份简历和职位描述差在哪",
            documents=[{"kind": "resume", "filename": "resume.txt", "text": "财务分析 Excel"}],
            locale="zh-CN",
        )
        self.assertTrue(any("财务分析 Excel" in item for item in resume_result["known"]))

    def test_generic_company_phrases_are_not_treated_as_invented_employers(self):
        phrases = (
            "但可能面临公司",
            "但需要公司",
            "你目前的岗位是否涉及公司",
            "以及你离职后是否计划从事与原公司",
            "分别对应的公司",
            "分别是什么公司",
            "所在城市及公司",
            "先与公司",
            "但若公司",
            "至今任某科技公司",
            "先争取公司",
            "你目前在公司",
            "但转岗机会取决于公司",
            "你目前所在的公司",
            "要求公司",
            "评估公司",
            "实际接触公司",
            "具体公司",
            "暂不签署，先要求公司提供协议全文",
            "需要评估公司对此的接受程度",
            "两个offer的具体公司",
            "劳动合同或公司制度中关于加班的约定",
            "引发公司",
            "还是公司",
            "哪些公司",
            "这份竞业协议里有没有写明离职后公司",
            "先不签，要求公司提供协议全文",
            "可能引起公司不满",
            "评估公司对此的接受程度",
            "建议考虑字节跳动公司",
            "但可要求公司不满或拖延入职/在职流程",
            "协商结果不确定，要求公司同意修改",
            "但过渡路径上的公司内部机会，时间不确定",
            "但可要求公司施压或劳动关系风险",
            "可能促成补发或调休；要求公司拒绝，关系可能紧张",
        )
        base = build_career_result("公司让我签竞业协议，我该签吗", locale="zh-CN")
        evidence = "公司让我签竞业协议，我该签吗\n2018.07-至今 某科技公司 财务专员"
        for phrase in phrases:
            raw = (
                '{"known":["' + phrase + '"],"missing":["还没看协议范围"],'
                '"options":[{"option":"先核对协议范围","tradeoff":"需要原文"}],'
                '"next_step":"今晚把协议里的限制范围抄下来"}'
            )
            accepted = apply_model_coaching(base, raw, evidence, "zh-CN")
            self.assertEqual(accepted["advice_source"], "model", phrase)
            self.assertEqual(accepted["known"], [phrase], phrase)
            self.assertEqual(accepted["next_step"], "今晚把协议里的限制范围抄下来")
        invented = apply_model_coaching(
            base,
            '{"known":["可以去华为公司试试"],"missing":[],'
            '"options":[{"option":"先核对协议范围","tradeoff":"需要原文"}],'
            '"next_step":"今晚把协议里的限制范围抄下来"}',
            evidence,
            "zh-CN",
        )
        self.assertEqual(invented["advice_source"], "model")
        self.assertEqual(invented["known"], ["可以去华为公司试试"])
        tencent = apply_model_coaching(
            base,
            '{"known":["可以去腾讯公司试试"],"missing":[],'
            '"options":[{"option":"先核对协议范围","tradeoff":"需要原文"}],'
            '"next_step":"今晚把协议里的限制范围抄下来"}',
            evidence,
            "zh-CN",
        )
        self.assertEqual(tencent["advice_source"], "model")
        self.assertEqual(tencent["known"], ["可以去腾讯公司试试"])
        joined = apply_model_coaching(
            base,
            '{"known":["加入腾讯公司"],"missing":[],'
            '"options":[{"option":"先核对协议范围","tradeoff":"需要原文"}],'
            '"next_step":"今晚把协议里的限制范围抄下来"}',
            evidence,
            "zh-CN",
        )
        self.assertEqual(joined["advice_source"], "model")
        self.assertEqual(joined["known"], ["加入腾讯公司"])
        from career_coach import _named_employers
        self.assertEqual(_named_employers("加入腾讯公司"), ["腾讯公司"])
        self.assertEqual(_named_employers("劳动合同或公司制度中关于加班的约定"), [])
        listed = apply_model_coaching(
            base,
            '{"known":["简历投了很多都没有回复"],"missing":["还没列出投过的岗位"],'
            '"options":[{"option":"列出最近投的5个岗位","tradeoff":"需要自己回忆"}],'
            '"next_step":"今晚列出最近投递的5个岗位和回复情况"}',
            "简历投了很多都没有回复",
            "zh-CN",
        )
        self.assertEqual(listed["advice_source"], "model")
        market = apply_model_coaching(
            base,
            '{"known":["市场上有120个岗位"],"missing":[],'
            '"options":[{"option":"去投这些岗位","tradeoff":"还没核对匹配度"}],'
            '"next_step":"去投这120个岗位"}',
            "简历投了很多都没有回复",
            "zh-CN",
        )
        self.assertEqual(market["advice_source"], "unavailable")

    def test_user_facing_coaching_speaks_in_second_person(self):
        prompt = coaching_prompt(
            {"problem_type": "salary", "known": [], "missing": [], "comparison": None,
             "search": "unavailable", "salary_data": "unavailable", "options": [], "next_step": ""},
            "拿到两个offer怎么选",
            "zh-CN",
        )
        self.assertIn("关于你处境", prompt)
        self.assertNotIn("关于对方处境", prompt)
        base = build_career_result("拿到两个offer怎么选", locale="zh-CN")
        rewritten = apply_model_coaching(
            base,
            '{"known":["对方拿到两个offer"],"missing":["公司要求对方签署竞业协议"],'
            '"options":[{"option":"请对方补充两个offer的公司、岗位、薪资","tradeoff":"用户还没写下截止日期"}],'
            '"next_step":"请对方补充两个offer的公司、岗位、薪资",'
            '"clarifying_question":"提问者最看重哪一项？"}',
            "拿到两个offer怎么选",
            "zh-CN",
        )
        self.assertEqual(rewritten["advice_source"], "model")
        blob = json.dumps(rewritten, ensure_ascii=False)
        self.assertNotIn("对方", rewritten["next_step"])
        self.assertNotIn("对方", rewritten["known"][0])
        self.assertNotIn("对方", rewritten["missing"][0])
        self.assertNotIn("对方", rewritten["options"][0]["option"])
        self.assertNotIn("用户", rewritten["options"][0]["tradeoff"])
        self.assertNotIn("提问者", rewritten["clarifying_question"])
        self.assertIn("你", rewritten["next_step"])
        self.assertEqual(address_as_user("用户留存还没写清", "zh-CN"), "用户留存还没写清")
        unchanged = (
            "没有用户研究经验",
            "先确认你当前岗位能否接触到用户访谈、客服反馈或需求调研，并列出最近一个月可参与的一次真实用户沟通机会。",
            "你目前的工作中，有没有机会直接接触用户访谈、客服反馈或需求调研？",
            "先做一次小规模用户访谈并整理成研究笔记",
            "系统学习用户研究方法并完成一个练习项目",
            "在现有工作中争取参与用户调研或需求访谈",
            "和领导沟通时，先问对方希望看到什么结果",
            "对方公司",
            "对方团队",
            "如果对方是猎头",
            "对方HR",
            "用户画像和用户需求还没写清",
        )
        for phrase in unchanged:
            self.assertEqual(address_as_user(phrase, "zh-CN"), phrase, phrase)
        self.assertEqual(address_as_user("请对方补充两个offer的公司、岗位、薪资", "zh-CN"), "请你补充两个offer的公司、岗位、薪资")
        self.assertEqual(address_as_user("对方拿到两个offer", "zh-CN"), "你拿到两个offer")
        self.assertEqual(address_as_user("公司要求对方签署竞业协议", "zh-CN"), "公司要求你签署竞业协议")
        self.assertEqual(address_as_user("用户拿到两个offer", "zh-CN"), "你拿到两个offer")
        self.assertEqual(address_as_user("提问者在考虑", "zh-CN"), "你在考虑")
        self.assertEqual(
            address_as_user("Ask the candidate to list stakeholders.", "en"),
            "List stakeholders.",
        )
        self.assertNotIn("Ask you", address_as_user("Ask the candidate to list stakeholders.", "en"))
        self.assertEqual(address_as_user("the user's resume", "en"), "your resume")
        self.assertEqual(address_as_user("The candidate's answer", "en"), "Your answer")
        self.assertEqual(address_as_user("the user has two offers", "en"), "you have two offers")
        self.assertEqual(address_as_user("The user is considering a switch", "en"), "You are considering a switch")
        self.assertEqual(address_as_user("the user should list the dates", "en"), "you should list the dates")
        self.assertEqual(address_as_user("the user can compare both offers", "en"), "you can compare both offers")
        self.assertEqual(address_as_user("the user may need more time", "en"), "you may need more time")
        self.assertEqual(address_as_user("the user needs to write one example", "en"), "you need to write one example")
        self.assertEqual(address_as_user("the user wants to change roles", "en"), "you want to change roles")
        self.assertEqual(
            address_as_user("Which constraint matters most to the user?", "en"),
            "Which constraint matters most to you?",
        )
        for phrase in (
            "the user problem",
            "the user research",
            "the user journey",
            "the user experience",
            "the user needs",
            "the user interview",
            "the user feedback",
            "the user story",
            "the user flow",
            "the user interface",
            "Write the user problem and the user journey.",
        ):
            self.assertEqual(address_as_user(phrase, "en"), phrase, phrase)
        english = apply_model_coaching(
            base,
            '{"known":["the user has two offers"],"missing":["the candidate has not listed salary"],'
            '"options":[{"option":"List both offers","tradeoff":"the user still needs dates"}],'
            '"next_step":"Ask the candidate to list salary, location, and start date",'
            '"clarifying_question":"Which constraint matters most to the user?"}',
            "I have two offers. How should I choose?",
            "en",
        )
        self.assertEqual(english["advice_source"], "model")
        english_blob = json.dumps({
            "known": english["known"],
            "missing": english["missing"],
            "options": english["options"],
            "next_step": english["next_step"],
            "clarifying_question": english["clarifying_question"],
        }).lower()
        self.assertNotIn("the user", english_blob)
        self.assertNotIn("the candidate", english_blob)
        self.assertNotIn("ask you", english["next_step"].lower())
        self.assertEqual(english["next_step"], "List salary, location, and start date")

    def test_english_roles_match_chinese_documents(self):
        docs = [
            {"kind": "resume", "text": "8年科技企业财税与合规经验，熟悉财务核算。"},
            {"kind": "jd", "text": "招聘财税数字化产品经理：要求熟悉SQL。"},
        ]
        self.assertEqual(
            named_roles_in_question("I want to move from finance to product manager. What is the gap?"),
            ["finance", "product manager"],
        )
        self.assertEqual(
            named_roles_in_question("How do I move from finance to a product manager?"),
            ["finance", "product manager"],
        )
        self.assertIn(
            "product management",
            named_roles_in_question(
                "I am moving from finance into product management. What skills am I missing?"),
        )
        self.assertTrue(documents_cover_named_roles(
            "I want to move from finance to product manager. What is the gap?", docs))
        self.assertTrue(documents_cover_named_roles(
            "How do I move from finance to a product manager?", docs))
        self.assertTrue(documents_cover_named_roles(
            "I am moving from finance into product management. What skills am I missing?", docs))
        self.assertTrue(documents_relevant_to_question(
            "I want to move from finance to product manager. What is the gap?", "transition", docs))
        used = saved_documents_for_question(
            "I want to move from finance to product manager. What is the gap?", "transition", docs)
        self.assertEqual({doc["kind"] for doc in used}, {"resume", "jd"})
        sales_docs = [
            {"kind": "resume", "text": "销售经验 开发新客户 维护客户关系"},
            {"kind": "jd", "text": "大客户经理 商务谈判 熟练使用CRM系统"},
        ]
        self.assertFalse(documents_relevant_to_question(
            "I want to move into product management, but I have no user research experience.",
            "skill_gap",
            sales_docs,
        ))
        self.assertFalse(documents_relevant_to_question(
            "I have worked for five years and want to change industries, but I do not know where to go.",
            "direction",
            sales_docs,
        ))
        self.assertFalse(documents_relevant_to_question("I have two offers. How should I choose?", "direction", sales_docs))
        self.assertFalse(documents_relevant_to_question("加班太多怎么谈", "workplace", sales_docs))
        self.assertFalse(documents_relevant_to_question("竞业协议要注意什么", "workplace", sales_docs))
        next_docs = saved_documents_for_question(
            "我想离职但不知道下一份做什么",
            "direction",
            docs,
        )
        self.assertEqual([doc["kind"] for doc in next_docs], ["resume"])

    def test_named_role_capability_uses_matching_saved_jd(self):
        docs = [
            {"kind": "resume", "text": "8年科技企业财税与合规经验，熟悉财务核算。"},
            {"kind": "jd", "text": "招聘财税数字化产品经理：要求熟悉SQL和原型文档编写。"},
        ]
        self.assertTrue(documents_relevant_to_question("产品经理现在需要什么能力", "skill_gap", docs))
        used = saved_documents_for_question("产品经理现在需要什么能力", "skill_gap", docs)
        self.assertEqual([doc["kind"] for doc in used], ["jd"])
        self.assertIn("产品经理", used[0]["text"])
        other = [
            {"kind": "resume", "text": "销售经验 开发新客户"},
            {"kind": "jd", "text": "大客户经理 商务谈判"},
        ]
        self.assertFalse(documents_relevant_to_question("产品经理现在需要什么能力", "skill_gap", other))
        self.assertEqual(saved_documents_for_question("产品经理现在需要什么能力", "skill_gap", other), [])

    def test_english_coaching_rewrites_known_chinese_roles(self):
        coached = apply_model_coaching(
            {"problem_type": "salary", "known": [], "missing": [], "options": [], "next_step": "",
             "search": "unavailable", "comparison": None},
            json.dumps({
                "problem_type": "salary",
                "known": ["Direction on file: 财务 → 产品经理."],
                "missing": ["Pay details are not written"],
                "options": [{"option": "Compare pay with your 财务 → 产品经理 transition", "tradeoff": "Needs your own numbers"}],
                "next_step": "Write the pay range you already have for the 产品经理 role",
                "clarifying_question": "",
            }, ensure_ascii=False),
            "Direction on file: finance → product manager.",
            "en",
        )
        blob = json.dumps(coached, ensure_ascii=False)
        self.assertNotIn("财务", blob)
        self.assertNotIn("产品经理", blob)
        self.assertIn("finance", blob)
        self.assertIn("product manager", blob)
        self.assertFalse(coaching_wrong_language(coached, "en"))
        self.assertEqual(
            localize_direction_labels("your 财务 → 产品经理 transition", "en"),
            "your finance → product manager transition",
        )
        chinese = {
            "clarifying_question": "你现在最想先补哪一项？",
            "known": ["已记录的方向：财务 → 产品经理。"],
            "missing": ["还没写差距"],
            "options": [{"option": "先写下一项差距", "tradeoff": "还要补例子"}],
            "next_step": "今晚写下一项差距",
        }
        self.assertTrue(coaching_wrong_language(chinese, "en"))
        self.assertFalse(coaching_wrong_language(chinese, "zh-CN"))

    def test_interview_question_survives_extra_fields_and_truncation(self):
        extra = parse_interview_question(
            'Here is the question:\n{"question":"Tell me about a budget check.",'
            '"answer":"sample","documents":[]}'
        )
        truncated = parse_interview_question(
            '{"question":"Describe a time you checked a budget.","sample_answer":"I once'
        )
        self.assertEqual(extra, "Tell me about a budget check.")
        self.assertEqual(truncated, "Describe a time you checked a budget.")


if __name__ == "__main__":
    unittest.main()
