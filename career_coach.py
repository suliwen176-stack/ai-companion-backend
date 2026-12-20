"""职业辅导的可核对步骤。不连数据库，不调用付费模型。

分类、材料对比、回顾分析和面试反馈都从用户自己的文字和已确认记录得出。
没有外部职业库时，明确说外部数据不可用，不编造薪资或岗位数量。
"""
import io
import re

PROBLEM_TYPES = (
    "direction",
    "transition",
    "skill_gap",
    "resume",
    "interview",
    "salary",
    "workplace",
    "layoff",
    "learning",
)

# 先匹配更具体的类型，避免「转」把所有问题都收成转型。
_RULES = (
    ("layoff", (
        "裁员", "被裁", "合同到期", "合同结束", "不续签", "失业", "优化掉",
        "laid off", "layoff", "redundan", "contract end", "contract is ending",
    )),
    ("salary", (
        "涨薪", "加薪", "薪资", "工资", "谈薪", "offer", "薪酬", "待遇",
        "salary", "raise", "compensation", "pay rise", "negotiat",
    )),
    ("interview", (
        "面试", "面谈准备", "模拟面试", "interview", "mock interview",
    )),
    ("resume", (
        "简历", "履历", "职位描述", "岗位描述", "jd", "resume", "cv", "job description",
    )),
    ("workplace", (
        "领导不认可", "怎么沟通", "和领导", "同事", "汇报", "绩效面谈",
        "manager", "workplace", "communicat", "feedback from",
    )),
    ("skill_gap", (
        "技能差距", "缺什么技能", "能力不够", "skill gap", "missing skill",
    )),
    ("learning", (
        "学一门", "从哪学", "学什么", "考证", "课程", "自学",
        "what to study", "learn next", "certificat", "course",
    )),
    ("direction", (
        "适合做什么", "适合什么工作", "不知道做什么", "方向不清", "职业方向",
        "what job suits", "what should i do", "career direction", "which career",
    )),
    ("transition", (
        "转行", "转型", "转去做", "从哪开始", "换工作", "跳槽",
        "transition", "switch career", "career change", "where to start",
    )),
)

_STOP = {
    "the", "and", "for", "with", "that", "this", "from", "your", "you", "are",
    "was", "were", "have", "has", "will", "can", "not", "but", "job", "work",
    "role", "team", "using", "use", "our", "their", "about",
}


def classify_career_problem(text: str) -> str:
    """返回问题类型。认不出时返回空字符串，不硬套。"""
    raw = (text or "").strip().lower()
    if not raw:
        return ""
    for kind, words in _RULES:
        if any(word in raw for word in words):
            return kind
    return ""


def is_career_question(text: str) -> bool:
    return bool(classify_career_problem(text))


def _english(locale: str) -> bool:
    return (locale or "").lower().startswith("en")


def extract_document_text(filename: str, data: bytes) -> str:
    """从 txt、pdf、docx 取出文字。解析库不在时抛出明确错误。"""
    name = (filename or "").lower()
    if name.endswith((".txt", ".md", ".text")) or not name:
        return data.decode("utf-8", errors="replace")
    if name.endswith(".pdf"):
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise RuntimeError("PDF parser is not installed") from exc
        reader = PdfReader(io.BytesIO(data))
        pages = [(page.extract_text() or "") for page in reader.pages]
        return "\n".join(pages).strip()
    if name.endswith(".docx"):
        try:
            from docx import Document
        except ImportError as exc:
            raise RuntimeError("DOCX parser is not installed") from exc
        document = Document(io.BytesIO(data))
        return "\n".join(p.text for p in document.paragraphs if p.text).strip()
    raise RuntimeError("Unsupported file type")


def skill_terms(text: str) -> list:
    """从用户材料里抽出可对比的词，不引用外部职业库。"""
    found = []
    seen = set()
    for token in re.findall(r"[A-Za-z][A-Za-z0-9+#.]{2,}|[\u4e00-\u9fff]{2,8}", text or ""):
        key = token.lower()
        if key in _STOP or key in seen:
            continue
        seen.add(key)
        found.append(token)
        if len(found) >= 40:
            break
    return found


def compare_materials(resume_text: str, jd_text: str, locale: str = "zh-CN") -> dict:
    """只比较用户给的简历和职位描述。没有外部岗位库。"""
    english = _english(locale)
    resume_terms = skill_terms(resume_text)
    jd_terms = skill_terms(jd_text)
    resume_keys = {item.lower() for item in resume_terms}
    jd_keys = {item.lower() for item in jd_terms}
    shared = [item for item in jd_terms if item.lower() in resume_keys]
    missing = [item for item in jd_terms if item.lower() not in resume_keys]
    extra = [item for item in resume_terms if item.lower() not in jd_keys]
    note = (
        "This comparison uses only the resume and job description you provided. "
        "No outside occupation database is bundled, so market demand is not estimated."
        if english else
        "这次对比只用你提供的简历和职位描述。没有内置外部职业库，所以不估计市场需求。"
    )
    if not (resume_text or "").strip() or not (jd_text or "").strip():
        note = (
            "A skill comparison needs both a resume and a job description. Outside occupation data is unavailable."
            if english else
            "技能对比需要简历和职位描述都在。外部职业数据目前不可用。"
        )
    return {
        "shared": shared[:12],
        "missing_from_resume": missing[:12],
        "only_in_resume": extra[:12],
        "external_taxonomy": "unavailable",
        "note": note,
    }


def _known_lines(profile, goals, checkins, memories, documents, english: bool) -> list:
    lines = []
    profile = profile or {}
    if profile.get("from_role") or profile.get("to_role"):
        if english:
            lines.append(
                f"Direction on file: {profile.get('from_role') or 'not written'} → "
                f"{profile.get('to_role') or 'not written'}."
            )
        else:
            lines.append(
                f"已记录的方向：{profile.get('from_role') or '未写'} → {profile.get('to_role') or '未写'}。"
            )
    for goal in goals or []:
        title = goal.get("title") or ""
        progress = goal.get("progress")
        if english:
            lines.append(f"Active goal: {title} ({progress}%).")
        else:
            lines.append(f"进行中的目标：{title}（{progress}%）。")
    for row in (checkins or [])[:6]:
        note = (row.get("note") or "").strip()
        if not note:
            continue
        title = row.get("goal_title") or ""
        lines.append(f"{title}: {note}" if title else note)
    for item in (memories or [])[:6]:
        content = item.get("content") if isinstance(item, dict) else str(item)
        if content:
            lines.append(content)
    for doc in documents or []:
        kind = doc.get("kind") or "other"
        name = doc.get("filename") or kind
        lines.append(("Uploaded " if english else "已上传") + f"{kind}: {name}")
    return lines


def _missing_lines(kind: str, profile, goals, documents, english: bool) -> list:
    missing = []
    profile = profile or {}
    kinds = {doc.get("kind") for doc in documents or []}
    if kind in {"direction", "transition"} and not (profile.get("to_role") or "").strip():
        missing.append("Target direction is not written." if english else "目标方向还没写。")
    if kind in {"direction", "transition"} and not (profile.get("from_role") or "").strip():
        missing.append("Current or previous role is not written." if english else "现在或原来的角色还没写。")
    if not goals:
        missing.append("No confirmed active goal." if english else "还没有已确认的进行中目标。")
    if kind in {"resume", "skill_gap"} and "resume" not in kinds:
        missing.append("No resume has been uploaded." if english else "还没有上传简历。")
    if kind in {"resume", "skill_gap"} and "jd" not in kinds:
        missing.append("No job description has been uploaded." if english else "还没有上传职位描述。")
    if kind == "salary":
        missing.append(
            "No offer numbers were provided, and no salary dataset is bundled."
            if english else
            "没有提供 offer 数字，也没有内置薪资数据。"
        )
    if kind == "interview":
        missing.append(
            "Interview practice needs the role and one answer to review."
            if english else
            "面试练习需要岗位，以及一段可以核对的回答。"
        )
    return missing


def _options(kind: str, english: bool) -> list:
    table_en = {
        "direction": [
            {"option": "List two roles you have actually done pieces of", "tradeoff": "Slower, but based on evidence you can check"},
            {"option": "Pick one role to test with a small project", "tradeoff": "Faster signal, narrower than a full switch"},
        ],
        "transition": [
            {"option": "Map the gap between the current role and the target role", "tradeoff": "Takes a sitting, then the next step is smaller"},
            {"option": "Apply to one adjacent role first", "tradeoff": "Keeps income options open, may not be the final role"},
        ],
        "skill_gap": [
            {"option": "Compare the resume with one job description", "tradeoff": "Only as good as those two documents"},
            {"option": "Practice the missing skill on a work sample", "tradeoff": "Shows evidence, does not prove the market wants it"},
        ],
        "resume": [
            {"option": "Rewrite one bullet so it matches a requirement in the job description", "tradeoff": "Narrow edit, easier to check"},
            {"option": "Remove a line that the job description does not ask for", "tradeoff": "Shorter resume, may drop context"},
        ],
        "interview": [
            {"option": "Answer one likely question with a real example", "tradeoff": "Practice, not a prediction of the interview"},
            {"option": "Prepare one question to ask them", "tradeoff": "Useful, but does not replace your own examples"},
        ],
        "salary": [
            {"option": "Write the number you want and the lowest number you will accept", "tradeoff": "Uses your figures only; no market range is invented"},
            {"option": "List non-salary terms that matter, such as scope or start date", "tradeoff": "Useful when the base number cannot move"},
        ],
        "workplace": [
            {"option": "Write the result, the evidence, and the ask in three lines", "tradeoff": "Clear, but the other person may still disagree"},
            {"option": "Ask what evidence they would need to see", "tradeoff": "Gets their standard, does not guarantee recognition"},
        ],
        "layoff": [
            {"option": "List dates, documents, and what you are owed to confirm", "tradeoff": "Practical, not legal advice"},
            {"option": "Choose one search action for this week", "tradeoff": "Starts motion without pretending the search is finished"},
        ],
        "learning": [
            {"option": "Name the task the skill must support", "tradeoff": "Avoids collecting courses with no use"},
            {"option": "Study one source and produce one small sample", "tradeoff": "Slower than buying a pile of courses, easier to check"},
        ],
    }
    table_zh = {
        "direction": [
            {"option": "列出两个你真正做过其中一部分的角色", "tradeoff": "慢一些，但依据是你能核对的经历"},
            {"option": "选一个角色，用一个小作品试", "tradeoff": "信号来得快，但窄于一次完整转行"},
        ],
        "transition": [
            {"option": "把现在的角色和目标角色之间的差距写下来", "tradeoff": "要花一次时间，之后的下一步会更小"},
            {"option": "先看一个相邻岗位", "tradeoff": "收入选择还在，但不一定是最终角色"},
        ],
        "skill_gap": [
            {"option": "用一份简历对照一份职位描述", "tradeoff": "结论只对这两份材料成立"},
            {"option": "用一个作品样本练那项缺口技能", "tradeoff": "能留下证据，但不能证明市场一定要它"},
        ],
        "resume": [
            {"option": "改一条经历，让它对应职位描述里的一项要求", "tradeoff": "改动小，容易核对"},
            {"option": "删掉职位描述没有要求的一句", "tradeoff": "简历更短，可能少了背景"},
        ],
        "interview": [
            {"option": "用一件真事回答一个可能被问到的问题", "tradeoff": "这是练习，不是对面试结果的预测"},
            {"option": "准备一个要问对方的问题", "tradeoff": "有用，但不能代替你自己的例子"},
        ],
        "salary": [
            {"option": "写下你想要的数字，和你能接受的最低数字", "tradeoff": "只用你的数字，不编市场区间"},
            {"option": "列出薪资以外在意的条件，例如职责或入职时间", "tradeoff": "基本工资动不了时仍然有用"},
        ],
        "workplace": [
            {"option": "用三行写下结果、证据和你的请求", "tradeoff": "清楚，但对方仍可能不认同"},
            {"option": "问对方要看到什么证据", "tradeoff": "能知道对方的标准，不保证被认可"},
        ],
        "layoff": [
            {"option": "列出日期、材料和需要确认的事项", "tradeoff": "这是事务清单，不是法律意见"},
            {"option": "定一个这周的求职动作", "tradeoff": "先动起来，不假装求职已经完成"},
        ],
        "learning": [
            {"option": "先写这项技能要支撑的那件任务", "tradeoff": "避免只收集用不上的课程"},
            {"option": "只学一个来源，并做出一个小样本", "tradeoff": "比一次买很多课慢，但更容易核对"},
        ],
    }
    table = table_en if english else table_zh
    return table.get(kind) or table["transition"]


def build_career_result(question: str, profile=None, goals=None, checkins=None,
                        memories=None, documents=None, locale: str = "zh-CN",
                        search_available: bool = False) -> dict:
    """给前端和提示词共用的结构化结果。不调用模型。"""
    english = _english(locale)
    kind = classify_career_problem(question) or "none"
    known = _known_lines(profile, goals, checkins, memories, documents, english)
    missing = _missing_lines(kind, profile, goals, documents, english)
    options = [] if kind == "none" else _options(kind, english)
    next_step = options[0]["option"] if options else ""
    resume = next((doc.get("text") or "" for doc in documents or [] if doc.get("kind") == "resume"), "")
    jd = next((doc.get("text") or "" for doc in documents or [] if doc.get("kind") == "jd"), "")
    comparison = None
    if kind in {"resume", "skill_gap"}:
        comparison = compare_materials(resume, jd, locale)
    search_note = (
        "Web search is available for this request."
        if search_available else
        ("Web search is unavailable. Do not claim that a search was done."
         if english else
         "联网搜索不可用。不要声称已经搜索过。")
    )
    return {
        "problem_type": kind,
        "known": known,
        "missing": missing,
        "options": options,
        "next_step": next_step,
        "comparison": comparison,
        "search": "available" if search_available else "unavailable",
        "search_note": search_note,
        "salary_data": "unavailable",
    }


def career_prompt_block(result: dict, locale: str = "zh-CN") -> str:
    english = _english(locale)
    lines = [
        "【Career brief. Use only these records. Do not invent employers, salaries, or search results.】"
        if english else
        "【职业简报。只使用这些记录。不要编造公司、薪资或搜索结果。】"
    ]
    lines.append(("Problem type: " if english else "问题类型：") + result.get("problem_type", ""))
    lines.append("Known:" if english else "已知：")
    lines.extend(f"- {item}" for item in result.get("known") or ["(none)" if english else "（无）"])
    lines.append("Missing:" if english else "缺少：")
    lines.extend(f"- {item}" for item in result.get("missing") or ["(none)" if english else "（无）"])
    lines.append("Options:" if english else "选项：")
    for item in result.get("options") or []:
        lines.append(f"- {item.get('option')} — {item.get('tradeoff')}")
    lines.append(("Next step: " if english else "下一步：") + (result.get("next_step") or ""))
    lines.append(result.get("search_note") or "")
    lines.append(
        "Reply with what is known, what is missing, the options and tradeoffs, and one next step the user can track. Emotional support can be one sentence, then do the career work."
        if english else
        "回复里写清已知、缺少、选项和代价，以及一个之后能追踪的下一步。情绪支持可以有一句，然后做职业上的事。"
    )
    return "\n".join(lines)


def lookback_analysis(goals, checkins, locale: str = "zh-CN") -> dict:
    """根据目标和进展记录说明什么动了、什么停了。不编造进度。"""
    english = _english(locale)
    moved = []
    stalled = []
    checkins = checkins or []
    noted = {row.get("goal_id") for row in checkins if row.get("goal_id")}
    for goal in goals or []:
        title = goal.get("title") or ""
        progress = goal.get("progress")
        status = goal.get("status") or ""
        if goal.get("id") in noted or (isinstance(progress, int) and progress > 0):
            moved.append(
                f"{title}: {progress}% ({status})" if english else f"{title}：{progress}%（{status}）"
            )
        elif status == "active":
            stalled.append(title)
    if not goals:
        summary = (
            "No confirmed goal is on file, so progress cannot be judged yet."
            if english else
            "还没有已确认的目标，所以现在判断不了进展。"
        )
        next_step = "Write one goal you can check next week." if english else "写一个下周能核对的目标。"
    elif stalled and not moved:
        summary = (
            "The confirmed goals have no check-in in this window."
            if english else
            "这些已确认目标在这段时间里没有进展记录。"
        )
        next_step = (
            f"Add one check-in for {stalled[0]}."
            if english else
            f"给「{stalled[0]}」补一条进展。"
        )
    else:
        summary = (
            "Progress below is taken only from confirmed goals and check-in notes."
            if english else
            "下面的进展只来自已确认的目标和进展备注。"
        )
        next_step = (
            f"Record the next check-in for {stalled[0]}."
            if stalled and english else
            (f"给「{stalled[0]}」记下一条进展。" if stalled else
             ("Keep the next check-in tied to the goal that moved." if english else "下一条进展继续对着已经动过的那个目标。"))
        )
    return {
        "summary": summary,
        "moved": moved,
        "stalled": stalled,
        "missing": [] if checkins else [
            "No check-in notes in this window." if english else "这段时间没有进展备注。"
        ],
        "next_step": next_step,
    }


_INTERVIEW_QUESTIONS = {
    "zh-CN": (
        "请用一件你真正做过的事，说明你为什么考虑这个方向。",
        "这个岗位最难的一部分，你准备怎么上手？",
        "讲一次你和别人意见不同、最后把事情推进了的经历。",
    ),
    "en": (
        "Use one thing you actually did to explain why you are considering this direction.",
        "What is the hardest part of this role, and how would you start on it?",
        "Tell me about a time you disagreed with someone and still moved the work forward.",
    ),
}


def interview_question(locale: str = "zh-CN", index: int = 0) -> str:
    bank = _INTERVIEW_QUESTIONS["en" if _english(locale) else "zh-CN"]
    return bank[index % len(bank)]


def interview_feedback(answer: str, locale: str = "zh-CN") -> dict:
    """按回答本身给反馈，不调用模型，也不预测面试结果。"""
    english = _english(locale)
    text = (answer or "").strip()
    missing = []
    if len(text) < 40:
        missing.append(
            "The answer is too short to check. Add the situation, what you did, and the result."
            if english else
            "回答太短，核对不了。补上情境、你做了什么、结果。"
        )
    if text and not re.search(r"\d", text) and "我" not in text and "I " not in text and not text.startswith("I"):
        missing.append(
            "No concrete action is visible yet."
            if english else
            "还看不出一个具体动作。"
        )
    clear = (
        "The answer can be checked against a real example."
        if text and not missing else
        ("The answer is not specific enough to check yet." if english else "这段回答还不够具体，核对不了。")
    )
    nxt = (
        "Answer the same question again with one real example."
        if english else
        "用一件真事把同一个问题再答一次。"
    )
    return {
        "clear": clear,
        "missing": missing,
        "next_step": nxt,
        "note": (
            "This is practice feedback, not a prediction of an interview result."
            if english else
            "这是练习反馈，不是对面试结果的预测。"
        ),
    }
