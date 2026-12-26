"""职业辅导的可核对步骤。不连数据库，不调用付费模型。

分类、材料对比、回顾分析和面试反馈都从用户自己的文字和已确认记录得出。
英文职业和技能名称可对照内置的 O*NET 31.1 名称表。中文对照只使用用户材料里抽出的完整短语。
不编造薪资或岗位数量。
"""
import io
import json
import os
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
    "unclear",
)

# 先匹配更具体的类型。分数高的优先；平手时按这个顺序。
_RULES = (
    ("layoff", (
        "裁员", "被裁", "合同到期", "合同结束", "不续签", "失业", "优化掉",
        "劝退", "辞退", "被开除", "被优化", "试用期被",
        "laid off", "layoff", "redundan", "contract end", "contract is ending",
        "fired", "dismissed", "let go",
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
        "领导不认可", "怎么沟通", "和领导", "同事", "汇报", "绩效面谈", "试用期",
        "manager", "workplace", "communicat", "feedback from", "probation",
    )),
    ("skill_gap", (
        "技能差距", "缺什么技能", "能力不够", "skill gap", "missing skill",
    )),
    ("learning", (
        "学一门", "从哪学", "学什么", "考证", "课程", "自学", "读研", "考研",
        "研究生", "读博", "留学",
        "what to study", "learn next", "certificat", "course",
        "graduate school", "master's", "masters degree",
    )),
    ("direction", (
        "适合做什么", "适合什么工作", "不知道做什么", "方向不清", "职业方向",
        "出国工作", "海外工作", "该不该换",
        "what job suits", "what should i do", "career direction", "which career",
        "work abroad", "working abroad",
    )),
    ("transition", (
        "转行", "转型", "转去做", "从哪开始", "换工作", "跳槽",
        "transition", "switch career", "career change", "where to start",
    )),
)

_CAREER_SIGNALS = (
    "工作", "职业", "岗位", "上班", "求职", "找工作", "跳槽", "老板", "同事",
    "公司", "面试", "简历", "工资", "读研", "出国", "试用期", "领导",
    "job", "career", "work", "role", "offer", "resume", "interview",
)

_STOP_EN = {
    "the", "and", "for", "with", "that", "this", "from", "your", "you", "are",
    "was", "were", "have", "has", "will", "can", "not", "but", "job", "work",
    "role", "team", "using", "use", "our", "their", "about",
}
_STOP_ZH = {
    "熟悉", "负责", "需要", "掌握", "精通", "了解", "具备", "要求", "以及",
    "相关", "工作", "岗位", "能力", "可以", "进行", "具有", "优先",
}
_MARKERS = (
    "需要", "负责", "熟悉", "掌握", "精通", "了解", "具备", "能够", "要求",
    "擅长", "会用", "任职", "使用", "熟练使用", "熟练掌握", "熟练",
    "撰写", "输出", "跟进", "推动", "组织", "参与", "策划", "统计",
)
_GENERIC_CORES = {"数据", "内容", "分析", "报告", "活动", "运营", "工作", "能力", "经验", "文档"}
_REJECT_HEADINGS = {
    "职责", "岗位职责", "任职要求", "工作经历", "教育背景", "教育经历",
    "资格", "资格要求", "技能", "专业技能", "职位描述", "岗位要求",
}

_HEADINGS = {
    "个人简历", "简历", "工作经历", "教育经历", "项目经历", "实习经历", "技能",
    "专业技能", "自我评价", "基本信息", "岗位职责", "任职要求", "职位描述",
    "岗位要求", "工作内容", "职位要求", "联系方式", "教育背景", "教育经历",
    "你将负责", "工作职责", "技能", "资格要求",
}
_WEAK_TERMS = {"审核", "使用", "推动", "核对", "完成", "进行", "相关", "优先", "申报"}
_REFERENCE = None


def _english(locale: str) -> bool:
    return (locale or "").lower().startswith("en")


def _load_reference() -> dict:
    global _REFERENCE
    if _REFERENCE is not None:
        return _REFERENCE
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "onet_reference.json")
    try:
        with open(path, encoding="utf-8") as handle:
            _REFERENCE = json.load(handle)
    except (OSError, json.JSONDecodeError):
        _REFERENCE = {}
    return _REFERENCE


def taxonomy_citation(locale: str = "zh-CN") -> str:
    ref = _load_reference()
    if not ref:
        return (
            "Outside occupation data is unavailable."
            if _english(locale) else
            "外部职业数据目前不可用。"
        )
    if _english(locale):
        return (
            "English occupation, skill, and software names can be checked against the "
            "O*NET 31.1 Database by the U.S. Department of Labor, Employment and Training "
            "Administration (USDOL/ETA), used under the CC BY 4.0 license "
            "(https://creativecommons.org/licenses/by/4.0/). Only names were extracted. "
            "USDOL/ETA has not approved, endorsed, or tested this use. O*NET does not "
            "include Chinese occupation titles, so Chinese phrases are taken only from "
            "the documents you provided."
        )
    return (
        "英文职业、技能和软件名称可对照美国劳工部就业与培训管理局发布的 O*NET 31.1 Database，"
        "按 CC BY 4.0 使用（https://creativecommons.org/licenses/by/4.0/）。这里只抽取了名称，"
        "美国劳工部没有认可或测试这次使用。O*NET 不含中文职业名称，所以中文短语只从你提供的材料里抽取。"
    )


_INTENT_PATTERNS = (
    ("layoff", (
        r"合同.{0,8}不续", r"不续签", r"合同到期", r"合同结束", r"被裁", r"裁员",
        r"劝退", r"辞退", r"被开除", r"laid off", r"layoff", r"contract.{0,16}(end|not renew)",
    )),
    ("transition", (
        r"内部转岗", r"申请.{0,4}转岗", r"转岗", r"换个?赛道", r"转行", r"转型",
        r"转去做", r"跳槽", r"career change", r"internal transfer",
    )),
    ("direction", (
        r"下一份.{0,6}(做|干)", r"不知道自己干", r"不知道做什", r"适合做什",
        r"创业", r"考公务员", r"出国工作", r"海外工作", r"what (job|career)",
    )),
    ("workplace", (
        r"绩效.{0,6}(低|差)", r"打了低分", r"考核", r"领导不认可", r"怎么沟通",
        r"和领导", r"绩效面谈",
    )),
    ("learning", (
        r"读研", r"考研", r"考证", r"备考", r"学一门", r"从哪学", r"考公务员.{0,4}(怎么|如何)",
        r"cpa", r"注册会计师", r"acca", r"cfa",
    )),
    ("direction", (
        r"应届", r"没有实习", r"无实习", r"实习经历", r"远程", r"坐班", r"居家办公",
    )),
    ("workplace", (
        r"老板.{0,8}(骂|凶|批评|刁难)", r"天天骂", r"想辞职",
    )),
    ("salary", (
        r"涨薪", r"加薪", r"谈薪", r"薪资", r"工资", r"salary", r"raise",
    )),
    ("interview", (
        r"面试", r"interview",
    )),
    ("resume", (
        r"简历", r"职位描述", r"岗位描述", r"resume", r"job description",
    )),
    ("skill_gap", (
        r"技能差距", r"缺什么技能", r"skill gap", r"需要补什", r"要补什", r"补什么",
    )),
    ("transition", (
        r"转做", r"改做", r"转到",
    )),
    ("direction", (
        r"回国", r"回国发展",
    )),
)


def classify_career_problem(text: str) -> str:
    """返回问题类型。先看问法，再看关键词。职业相关但类型不清时返回 unclear。"""
    raw = (text or "").strip().lower()
    if not raw:
        return ""
    scores = {}
    for index, (kind, patterns) in enumerate(_INTENT_PATTERNS):
        hit = sum(1 for pattern in patterns if re.search(pattern, raw))
        if hit:
            scores[kind] = scores.get(kind, 0) + hit * 3 - index * 0.01
    for index, (kind, words) in enumerate(_RULES):
        hit = sum(1 for word in words if word in raw)
        if hit:
            scores[kind] = scores.get(kind, 0) + hit - index * 0.01
    # 「离职但不知道下一份做什么」问的是下一份方向，不是被动离职手续。
    if re.search(r"下一份.{0,6}(做|干)|不知道自己干", raw) and not re.search(r"合同.{0,8}不续|被裁|裁员|换个?赛道|转岗|转行", raw):
        scores["direction"] = scores.get("direction", 0) + 4
    if re.search(r"补什么|需要补|要补", raw):
        scores["skill_gap"] = scores.get("skill_gap", 0) + 5
    if scores:
        return max(scores, key=scores.get)
    if any(signal in raw for signal in _CAREER_SIGNALS) or re.search(r"离职|上班|财务|岗位", raw):
        return "unclear"
    return ""


def is_career_question(text: str) -> bool:
    return bool(classify_career_problem(text))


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


def _strip_markers(phrase: str) -> str:
    text = (phrase or "").strip(" ，。；、")
    changed = True
    while changed and text:
        changed = False
        for marker in _MARKERS:
            if text.startswith(marker):
                text = text[len(marker):].strip()
                changed = True
    return text.strip(" 的了着过")


def _clean_line(line: str) -> str:
    text = (line or "").strip()
    text = re.sub(r"^[\s•·●▪◦\-\*]+", "", text)
    text = re.sub(r"^\s*(\d{1,2}[\.、\)]|[（(]\d+[）)]|[一二三四五六七八九十]+[、.])\s*", "", text)
    text = text.strip(" ：:.-")
    return text


def _is_heading_or_meta(line: str) -> bool:
    text = _clean_line(line)
    compact = re.sub(r"\s+", "", text)
    if not compact or compact in _HEADINGS or compact.rstrip("：:") in _HEADINGS:
        return True
    if re.match(r"^(姓名|电话|邮箱|手机)", compact):
        return True
    if re.fullmatch(r"[\u4e00-\u9fff]{1,3}(女士|先生|小姐)", compact):
        return True
    if re.search(r"正在招聘|诚聘|急聘", compact):
        return True
    if compact in {"你将负责", "岗位职责", "任职要求"}:
        return True
    if re.search(r"\d{4}[./年-]\d{1,2}", line or "") and not re.search(r"负责|熟悉|使用|审核|核算|分析", line or ""):
        return True
    return False


def _chinese_phrases(text: str) -> list:
    found = []
    for raw_line in re.split(r"[\n\r]+", text or ""):
        if _is_heading_or_meta(raw_line):
            continue
        line = _clean_line(raw_line)
        for chunk in re.split(r"[，。；;、！？!?/|]+|\.{3}|…+", line):
            raw_chunk = chunk
            chunk = _strip_markers(chunk)
            if not chunk:
                continue
            for piece in re.split(r"以及|和|与|及", chunk):
                raw_piece = raw_chunk
                piece = re.sub(r"^技能[:：]?", "", piece)
                piece = _strip_markers(piece)
                piece = re.sub(r"[A-Za-z][A-Za-z0-9+#.]*", " ", piece)
                piece = re.sub(r"\s+", "", piece)
                tool = re.match(r"^([\u4e00-\u9fff]{2,4})完成(.+)$", piece)
                if tool:
                    found.append(tool.group(1))
                    piece = tool.group(2)
                piece = re.sub(r"(者优先|优先)$", "", piece)
                piece = re.sub(r"^有", "", piece)
                piece = re.sub(r"经验$", "", piece)
                if len(piece) < 2 or piece in _STOP_ZH or piece in _WEAK_TERMS or piece in _HEADINGS:
                    continue
                if (re.fullmatch(r"[\u4e00-\u9fff]{2,8}(师|员|主管|经理|运营)", piece)
                        and not re.search(r"需要|经验|要求|年", raw_piece)):
                    continue
                if piece in {"资格", "清洗"}:
                    continue
                if re.search(r"\d{4}", piece):
                    continue
                if not re.search(r"[\u4e00-\u9fff]", piece):
                    continue
                found.append(piece)
    return found


def _latin_terms(text: str) -> list:
    """英文按短语保留，不把句子拆成孤立单词。"""
    found = []
    cleaned = re.sub(r"\b(required|preferred|must|should)\b", " ", text or "", flags=re.I)
    for sentence in re.split(r"[.\n;]+", cleaned):
        words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9+#]*", sentence) if w.lower() not in _STOP_EN]
        if not words:
            continue
        if len(words) == 1:
            if len(words[0]) >= 2 or words[0].upper() == "R":
                found.append(words[0])
            continue
        found.append(" ".join(words))
        for word in words:
            if word.isupper() or word.upper() == "R" or word.lower() in {"excel", "sql", "python", "tableau"}:
                found.append(word)
    return found


def _reference_hits(text: str) -> list:
    """在原文里找完整的 O*NET 英文名称，不做中文切词。"""
    ref = _load_reference()
    if not ref or not text:
        return []
    lowered = text.lower()
    hits = []
    names = list(ref.get("occupations") or []) + list(ref.get("skills") or []) + list(ref.get("software") or [])
    names.sort(key=len, reverse=True)
    for name in names:
        needle = name.lower()
        if len(needle) < 3:
            continue
        if needle in lowered:
            hits.append(name)
        if len(hits) >= 20:
            break
    return hits


def skill_terms(text: str) -> list:
    """抽出可对比的完整短语和英文名称。不把中文切成任意字片。"""
    found = []
    seen = set()
    for token in _reference_hits(text) + _latin_terms(text) + _chinese_phrases(text):
        key = token.lower()
        if key in seen or key in _STOP_ZH or key in _STOP_EN:
            continue
        seen.add(key)
        found.append(token)
        if len(found) >= 40:
            break
    phrases = [item.lower() for item in found if " " in item]
    trimmed = []
    for item in found:
        key = item.lower()
        if " " not in item and re.fullmatch(r"[A-Za-z][A-Za-z0-9+#]*", item or ""):
            skillish = key in {"excel", "sql", "python", "tableau", "r"} or item.isupper()
            if not skillish and any(re.search(r"(^| )" + re.escape(key) + r"( |$)", phrase) for phrase in phrases):
                continue
        if key == "python r":
            continue
        trimmed.append(item)
    return trimmed


def _norm_skill(term: str) -> str:
    text = (term or "").strip().lower()
    text = re.sub(r"^(microsoft|ms)\s+", "", text)
    for suffix in ("流程", "能力", "经验", "技能"):
        if text.endswith(suffix) and len(text) - len(suffix) >= 2:
            text = text[: -len(suffix)]
    return text


def _duty_key(term: str) -> str:
    text = _norm_skill(term)
    text = re.sub(r"^(负责|熟悉|撰写|输出|策划|推动|跟进|统计|用)", "", text)
    return text


def _phrase_cores(term: str) -> list:
    key = _duty_key(term)
    if not re.search(r"[\u4e00-\u9fff]", key):
        return [key] if key else []
    cores = []
    if len(key) >= 3 and key not in _GENERIC_CORES:
        cores.append(key)
    for size in range(min(len(key), 8), 2, -1):
        for start in range(0, len(key) - size + 1):
            piece = key[start:start + size]
            if piece not in _GENERIC_CORES and piece not in cores:
                cores.append(piece)
    return cores


def _text_supports_term(term: str, text: str) -> bool:
    key = _duty_key(term)
    raw = text or ""
    if not key or not raw:
        return False
    if key.lower() in raw.lower():
        return True
    if len(key) >= 4 and re.search(r"[\u4e00-\u9fff]", key):
        mid = len(key) // 2
        left, right = key[:mid], key[mid:]
        return len(left) >= 2 and len(right) >= 2 and left in raw and right in raw
    return False


def _skills_match(left: str, right: str) -> bool:
    a, b = _duty_key(left), _duty_key(right)
    if not a or not b:
        return False
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    if re.fullmatch(r"[a-z0-9+#.]+", shorter):
        skillish = shorter in {"excel", "sql", "python", "tableau", "r"} or shorter.isupper()
        if not skillish and " " in longer:
            return False
        if len(shorter) >= 1:
            return re.search(r"(^|[^a-z0-9])" + re.escape(shorter) + r"([^a-z0-9]|$)", longer) is not None
    if len(shorter) >= 4 and shorter in longer:
        return True
    left_cores = set(_phrase_cores(left))
    right_cores = set(_phrase_cores(right))
    if not re.search(r"[\u4e00-\u9fff]", a + b):
        return False
    shared_cores = [core for core in left_cores & right_cores if len(core) >= 3 and core not in _GENERIC_CORES]
    if shared_cores:
        return True
    for phrase, other in ((a, b), (b, a)):
        if len(phrase) >= 4 and re.search(r"[\u4e00-\u9fff]", phrase):
            mid = len(phrase) // 2
            left, right = phrase[:mid], phrase[mid:]
            if len(left) >= 2 and len(right) >= 2 and left in other and right in other:
                return True
    return False


def compare_materials(resume_text: str, jd_text: str, locale: str = "zh-CN") -> dict:
    """比较用户给的简历和职位描述。去掉标题和序号，并允许同一技能的不同写法。"""
    english = _english(locale)
    resume_terms = skill_terms(resume_text)
    jd_terms = skill_terms(jd_text)
    shared = []
    for item in jd_terms:
        matched = (
            any(_skills_match(item, other) for other in resume_terms)
            or _text_supports_term(item, resume_text)
        )
        if matched and not any(_skills_match(item, kept) for kept in shared):
            shared.append(item)
    for item in resume_terms:
        matched = (
            any(_skills_match(item, other) for other in jd_terms)
            or _text_supports_term(item, jd_text)
        )
        if matched and not any(_skills_match(item, kept) for kept in shared):
            shared.append(item)
    missing = [
        item for item in jd_terms
        if not any(_skills_match(item, other) for other in resume_terms)
        and not _text_supports_term(item, resume_text)
    ]
    extra = [
        item for item in resume_terms
        if not any(_skills_match(item, other) for other in jd_terms)
        and not _text_supports_term(item, jd_text)
    ]
    ref = _load_reference()
    taxonomy = "onet-31.1" if ref else "unavailable"
    note = taxonomy_citation(locale)
    if (resume_text or "").strip() and (jd_text or "").strip():
        prefix = (
            "This comparison uses phrases taken from the resume and job description you provided. "
            if english else
            "这次对比使用从你提供的简历和职位描述里抽出的完整短语。"
        )
        note = prefix + note
    else:
        note = (
            "A skill comparison needs both a resume and a job description. "
            if english else
            "技能对比需要简历和职位描述都在。"
        ) + note
    return {
        "shared": shared[:12],
        "missing_from_resume": missing[:12],
        "only_in_resume": extra[:12],
        "external_taxonomy": taxonomy,
        "taxonomy_source": taxonomy_citation(locale),
        "note": note,
    }


def _known_lines(profile, goals, checkins, memories, documents, english: bool) -> list:
    lines = []
    profile = profile or {}
    if profile.get("from_role") or profile.get("to_role"):
        if english:
            lines.append(
                f"Direction on file: {english_role_label(profile.get('from_role') or '') or 'not written'} → "
                f"{english_role_label(profile.get('to_role') or '') or 'not written'}."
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
    return lines


def _missing_lines(kind: str, profile, goals, documents, english: bool) -> list:
    missing = []
    profile = profile or {}
    kinds = {doc.get("kind") for doc in documents or []}
    if kind in {"direction", "transition", "unclear"} and not (profile.get("to_role") or "").strip():
        missing.append("Target direction is not written." if english else "目标方向还没写。")
    if kind in {"direction", "transition"} and not (profile.get("from_role") or "").strip():
        missing.append("Current or previous role is not written." if english else "现在或原来的角色还没写。")
    if kind != "unclear" and not goals:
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
    if kind == "unclear":
        missing.append(
            "The question does not yet say which career decision this is."
            if english else
            "这个问题还没说清是哪一类职业决定。"
        )
    return missing


_GOAL_HINTS = {
    "salary": ("薪", "工资", "offer", "谈薪", "涨薪", "加薪"),
    "resume": ("简历", "履历", "作品集", "投递", "jd"),
    "skill_gap": ("技能", "作品集", "差距"),
    "interview": ("面试",),
    "workplace": ("沟通", "绩效", "领导", "汇报"),
    "layoff": ("合同", "裁员", "离职", "求职"),
    "learning": ("学", "考证", "课程", "读研", "公务员"),
    "direction": ("方向", "赛道", "适合"),
    "transition": ("转型", "转岗", "转行", "第一步", "赛道"),
}


def _goal_relevant(kind: str, question: str, goal: dict, profile: dict) -> bool:
    title = ((goal or {}).get("title") or "").strip()
    if not title:
        return False
    blob = title.lower()
    if any(hint in blob for hint in _GOAL_HINTS.get(kind, ())):
        return True
    for piece in ((profile or {}).get("from_role"), (profile or {}).get("to_role")):
        piece = (piece or "").strip()
        if piece and piece in title and kind in {"transition", "direction"}:
            return True
    question = question or ""
    return any(token in title for token in re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z]{3,}", question) if token in title)


def _relevant_records(kind, question, profile, goals, checkins):
    goals = [goal for goal in (goals or []) if _goal_relevant(kind, question, goal, profile or {})]
    ids = {goal.get("id") for goal in goals}
    checkins = [row for row in (checkins or []) if row.get("goal_id") in ids]
    return goals, checkins


def _record_bits(profile, goals, checkins):
    profile = profile or {}
    goal = (goals or [None])[0] or {}
    checkin = (checkins or [None])[0] or {}
    return {
        "from_role": (profile.get("from_role") or "").strip(),
        "to_role": (profile.get("to_role") or "").strip(),
        "goal": (goal.get("title") or "").strip(),
        "progress": goal.get("progress"),
        "note": (checkin.get("note") or "").strip(),
    }


def _options(kind: str, english: bool, profile=None, goals=None, checkins=None,
             question: str = "", documents=None, comparison=None) -> list:
    bits = _record_bits(profile, goals, checkins)
    from_role = bits["from_role"]
    to_role = bits["to_role"]
    goal = bits["goal"]
    progress = bits["progress"]
    note = bits["note"]
    if kind == "unclear":
        question = (
            "Which is this about: direction, a job change, skills, a resume, an interview, pay, a workplace conversation, a layoff, or what to study?"
            if english else
            "这件事更接近哪一类：方向、转岗、技能、简历、面试、薪酬、职场沟通、离职，还是接下来学什么？"
        )
        return [{"option": question, "tradeoff": (
            "One answer is enough to choose the next step. No type is assumed."
            if english else
            "回答这一句就够选定下一步。这里不先假定类型。"
        )}]
    if kind == "transition" and (from_role or to_role or goal):
        left = from_role or ("the current role" if english else "现在的角色")
        right = to_role or ("the target role" if english else "目标角色")
        goal_bit = (
            f" Goal \"{goal}\" is at {progress}%."
            if goal and english else
            (f"目标「{goal}」现在是 {progress}%。" if goal else "")
        )
        note_bit = (
            f" Latest check-in: {note}."
            if note and english else
            (f"最近一条进展：{note}。" if note else "")
        )
        if english:
            return [
                {"option": f"List one thing from {left} that {right} can use, and one gap that is still open.{goal_bit}{note_bit}",
                 "tradeoff": "Uses only the direction and records already saved"},
                {"option": f"Write the smallest task that would move {goal or right} forward this week",
                 "tradeoff": "Narrower than a full switch, and easier to check later"},
            ]
        return [
            {"option": f"列出「{left}」里「{right}」用得上的一项，以及还缺的一项。{goal_bit}{note_bit}",
             "tradeoff": "只用已经记下的方向和记录"},
            {"option": f"写下这周能推动「{goal or right}」的一件最小的事",
             "tradeoff": "比一次完整转岗更窄，之后更好核对"},
        ]
    if kind == "direction" and (from_role or to_role):
        if english:
            return [
                {"option": f"Compare the recorded direction {from_role or 'not written'} → {to_role or 'not written'} with one piece of work you have actually done",
                 "tradeoff": "Slower, but based on evidence you can check"},
                {"option": "Name one role to test with a small sample",
                 "tradeoff": "Faster signal, narrower than a full switch"},
            ]
        return [
            {"option": f"把已记录的方向「{from_role or '未写'} → {to_role or '未写'}」和一件你真正做过的事对照",
             "tradeoff": "慢一些，但依据是你能核对的经历"},
            {"option": "说出一个准备用小样本去试的角色",
             "tradeoff": "信号来得快，但窄于一次完整转行"},
        ]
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
            {"option": "Name the task the skill or degree must support", "tradeoff": "Avoids collecting courses with no use"},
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
            {"option": "先写这项技能或学位要支撑的那件任务", "tradeoff": "避免只收集用不上的课程"},
            {"option": "只学一个来源，并做出一个小样本", "tradeoff": "比一次买很多课慢，但更容易核对"},
        ],
    }
    table = table_en if english else table_zh
    options = list(table.get(kind) or table["transition"])
    comparison = comparison or {}
    missing_skills = comparison.get("missing_from_resume") or []
    if kind in {"resume", "skill_gap"} and missing_skills:
        skill = missing_skills[0]
        if english:
            options = [
                {"option": f"Add one resume line that shows {skill}, using work you have actually done",
                 "tradeoff": "This only checks the uploaded resume against the uploaded job description"},
                {"option": f"If you have not done {skill}, say that plainly instead of implying it",
                 "tradeoff": "Honest, and it may show a real gap"},
            ]
        else:
            options = [
                {"option": f"用你真正做过的事，补一条能看出「{skill}」的简历经历",
                 "tradeoff": "这只核对已上传的简历和职位描述"},
                {"option": f"如果还没做过「{skill}」，就直接写还没做过，不要写成已经会",
                 "tradeoff": "老实，但会露出真实缺口"},
            ]
    if kind == "salary":
        role = (profile or {}).get("from_role") or ""
        if english:
            options[0]["option"] = (
                f"Write your current pay, the number you want, and the lowest number you will accept"
                + (f", for the recorded role {role}" if role else "")
                + ". No market range is added."
            )
        else:
            options[0]["option"] = (
                "写下你现在的薪资、你想谈到的数字，和你能接受的最低数字"
                + (f"。对照已记录的角色「{role}」" if role else "")
                + "。这里不补市场区间。"
            )
    if goal and kind in {"transition", "direction", "learning", "skill_gap"}:
        if english:
            options[0]["option"] += f" This can be checked against the goal \"{goal}\" at {progress}%."
        else:
            options[0]["option"] += f"这一步可以对着目标「{goal}」（{progress}%）核对。"
        if note:
            options[0]["option"] += (
                f" Latest check-in: {note}." if english else f"最近一条进展：{note}。"
            )
    return options


def _specific_next_step(kind, options, profile, goals, checkins, english: bool) -> str:
    bits = _record_bits(profile, goals, checkins)
    if kind == "transition" and (bits["from_role"] or bits["to_role"] or bits["goal"]):
        left = bits["from_role"] or ("the current role" if english else "现在的角色")
        right = bits["to_role"] or ("the target role" if english else "目标角色")
        if english:
            step = f"Write one skill from {left} that {right} can use, and one gap that is still open"
            if bits["goal"]:
                step += f", against the goal \"{bits['goal']}\" at {bits['progress']}%"
            if bits["note"]:
                step += f". The latest check-in says: {bits['note']}"
            return step + "."
        step = f"写下「{left}」里「{right}」用得上的一项，以及还缺的一项"
        if bits["goal"]:
            step += f"，对着目标「{bits['goal']}」（{bits['progress']}%）"
        if bits["note"]:
            step += f"。最近一条进展写着：{bits['note']}"
        return step + "。"
    return options[0]["option"] if options else ""


def build_career_result(question: str, profile=None, goals=None, checkins=None,
                        memories=None, documents=None, locale: str = "zh-CN",
                        search_available: bool = False, forced_kind: str = "") -> dict:
    """给前端和提示词共用的结构化结果。不调用模型。"""
    english = _english(locale)
    kind = forced_kind or classify_career_problem(question) or "none"
    resume = next((doc.get("text") or "" for doc in documents or [] if doc.get("kind") == "resume"), "")
    jd = next((doc.get("text") or "" for doc in documents or [] if doc.get("kind") == "jd"), "")
    comparison = None
    if (resume or "").strip() and (jd or "").strip():
        comparison = compare_materials(resume, jd, locale)
    relevant_goals, relevant_checkins = _relevant_records(kind, question, profile, goals, checkins)
    used_documents = saved_documents_for_question(question, kind, documents)
    known = _known_lines(profile, goals, checkins, memories, documents, english)
    if used_documents:
        for doc in used_documents:
            known.append(uploaded_document_label(doc.get("kind") or "other", english))
    missing = [] if kind == "none" else _missing_lines(kind, profile, goals, documents, english)
    options = [] if kind == "none" else _options(
        kind, english, profile, relevant_goals, relevant_checkins,
        question=question, documents=documents, comparison=comparison)
    next_step = "" if kind == "none" else _specific_next_step(
        kind, options, profile, relevant_goals, relevant_checkins, english)
    search_note = user_search_note(search_available, english)
    # 职业台在模型不可用时只返回用户自己的记录，不把固定选项当成辅导。
    fact_lines = list(known)
    if used_documents:
        for doc in used_documents:
            text = (doc.get("text") or "").strip()
            if not text:
                continue
            fact_lines.append(
                document_excerpt_label(doc.get("kind") or "other", english) + concise_document_text(text)
            )
    return {
        "problem_type": "none",
        "known": fact_lines,
        "missing": [],
        "options": [],
        "next_step": "",
        "clarifying_question": "",
        "comparison": None,
        "search": "available" if search_available else "unavailable",
        "search_note": search_note,
        "search_sources": [],
        "salary_data": "unavailable",
        "salary_figures": [],
        "resume_rewrite": [],
        "taxonomy_source": taxonomy_citation(locale),
        "advice_source": "unavailable",
        "advice_note": (
            "Personalized analysis is unavailable right now. Only facts from your own records are shown."
            if english else
            "个性化分析现在不可用。这里只列出你自己记录里的事实。"
        ),
    }


def career_prompt_block(result: dict, locale: str = "zh-CN") -> str:
    english = _english(locale)
    lines = [
        "【Career brief. Use only these records. Do not invent employers, salaries, or search results.】"
        if english else
        "【职业简报。只使用这些记录。不要编造公司、薪资或搜索结果。】"
    ]
    problem_type = result.get("problem_type") or ""
    # 普通聊天没有分类结果时，不把 none 和空辅导栏写进系统提示
    if problem_type and problem_type != "none":
        lines.append(("Problem type: " if english else "问题类型：") + problem_type)
    if result.get("clarifying_question"):
        lines.append(("Ask this one question: " if english else "只问这一句：") + result["clarifying_question"])
    lines.append("Known:" if english else "已知：")
    lines.extend(f"- {item}" for item in result.get("known") or ["(none)" if english else "（无）"])
    missing = [item for item in (result.get("missing") or []) if item]
    if missing:
        lines.append("Missing:" if english else "缺少：")
        lines.extend(f"- {item}" for item in missing)
    options = result.get("options") or []
    if options:
        lines.append("Options:" if english else "选项：")
        for item in options:
            lines.append(f"- {item.get('option')} — {item.get('tradeoff')}")
    next_step = (result.get("next_step") or "").strip()
    if next_step:
        lines.append(("Next step: " if english else "下一步：") + next_step)
    comparison = result.get("comparison") or {}
    if comparison:
        lines.append(("Missing phrases: " if english else "材料里缺的短语：") + "、".join(comparison.get("missing_from_resume") or []))
        lines.append(comparison.get("note") or "")
    lines.append(result.get("search_note") or "")
    # 给模型的搜索约束留在提示里，不写进页面展示的 search_note
    if result.get("search") != "available":
        lines.append(
            "Web search is unavailable. Do not claim that a search was done."
            if english else
            "联网搜索不可用。不要声称已经搜索过。"
        )
    lines.append(result.get("taxonomy_source") or "")
    lines.append(
        "Reply with what is known, what is missing, the options and tradeoffs, and one next step the user can track. Emotional support can be one sentence, then do the career work."
        if english else
        "回复里写清已知、缺少、选项和代价，以及一个之后能追踪的下一步。情绪支持可以有一句，然后做职业上的事。"
    )
    return "\n".join(line for line in lines if line)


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


def interview_question(locale: str = "zh-CN", index: int = 0, role: str = "",
                       documents=None, profile=None) -> str:
    """按岗位和已上传材料出题。没有岗位时，先要一件真事，不假装知道岗位。"""
    english = _english(locale)
    role = (role or "").strip() or ((profile or {}).get("to_role") or "").strip()
    jd = next((doc.get("text") or "" for doc in documents or [] if doc.get("kind") == "jd"), "")
    resume = next((doc.get("text") or "" for doc in documents or [] if doc.get("kind") == "resume"), "")
    focus = ""
    for term in skill_terms(jd) or skill_terms(resume):
        if term not in _WEAK_TERMS and term not in _HEADINGS:
            focus = term
            break
    if english:
        if role and focus:
            bank = (
                f"For the {role} role, use one thing you actually did that involved {focus}.",
                f"What is the hardest part of {role} work involving {focus}, and how would you start?",
                f"Tell me about a time you disagreed with someone while doing {role} work and still moved it forward.",
            )
        elif role:
            bank = (
                f"Use one thing you actually did to explain why you are considering {role}.",
                f"What is the hardest part of {role}, and how would you start on it?",
                f"Tell me about a time you disagreed with someone and still moved the {role} work forward.",
            )
        else:
            bank = _INTERVIEW_QUESTIONS["en"]
    else:
        if role and focus:
            bank = (
                f"针对「{role}」，用一件你真正做过、并且涉及「{focus}」的事来回答。",
                f"「{role}」里和「{focus}」有关的最难一部分，你准备怎么上手？",
                f"讲一次你在做「{role}」相关工作时和别人意见不同、最后把事情推进了的经历。",
            )
        elif role:
            bank = (
                f"用一件你真正做过的事，说明你为什么考虑「{role}」。",
                f"「{role}」最难的一部分，你准备怎么上手？",
                f"讲一次你在「{role}」相关工作里和别人意见不同、最后把事情推进了的经历。",
            )
        else:
            bank = _INTERVIEW_QUESTIONS["zh-CN"]
    return bank[index % len(bank)]


def _answer_parts(text: str) -> dict:
    self_description = bool(re.search(
        r"我觉得|我比较|能力比较|愿意学习|我擅长|沟通能力|学习能力|I think I|I am good at|willing to learn",
        text, re.I))
    situation = bool(re.search(
        r"在.{1,20}时|当时|那天|有一次|项目里|发现|when |while |during |at the |found ",
        text, re.I))
    action = bool(re.search(
        r"我.{0,12}(核对了|调整了|做了|写了|改了|检查了|整理了|推进了|沟通了|逐项核对)|"
        r"\bI (checked|changed|wrote|asked|built|fixed|reviewed|adjusted)\b",
        text, re.I))
    if self_description and not re.search(r"核对了|调整了|做了|写了|改了|检查了|I checked|I changed", text, re.I):
        action = False
        situation = False
    result = bool(re.search(
        r"最后|结果|通过|完成了|因此|所以|一次通过|finally|as a result|passed|completed",
        text, re.I))
    if self_description and not action:
        result = False
    return {"situation": situation, "action": action, "result": result}


def interview_feedback(answer: str, locale: str = "zh-CN", question: str = "", role: str = "") -> dict:
    """按回答里的情境、动作、结果和是否扣题给反馈。不预测面试结果。"""
    english = _english(locale)
    text = (answer or "").strip()
    parts = _answer_parts(text)
    missing = []
    labels = {
        "situation": ("situation", "情境"),
        "action": ("the action you took", "你做的动作"),
        "result": ("the result", "结果"),
    }
    present = []
    for key, (en_label, zh_label) in labels.items():
        if parts[key]:
            present.append(en_label if english else zh_label)
        else:
            missing.append(
                f"The answer does not yet show the {en_label}."
                if english else
                f"回答里还看不出{zh_label}。"
            )
    relevance = "unchecked"
    question = (question or "").strip()
    role = (role or "").strip()
    if question or role:
        anchors = skill_terms(question + " " + role)
        hit = any(anchor.lower() in text.lower() for anchor in anchors if len(anchor) >= 2)
        prompt_bits = {"请用", "一件", "真正", "做过", "说明", "为什", "什么", "考虑", "这个", "方向", "讲一", "一次", "经历", "问题"}
        shared = set(re.findall(r"[\u4e00-\u9fff]{2}", question + role)) & set(re.findall(r"[\u4e00-\u9fff]{2}", text))
        shared -= prompt_bits
        experience_ask = bool(re.search(r"讲一次|一件你|tell me about a time|one thing you", question, re.I))
        concrete = parts["situation"] and parts["action"] and parts["result"]
        relevance = "related" if hit or shared or (experience_ask and concrete) or not (anchors or question or role) else "unclear"
        if relevance == "unclear":
            missing.append(
                "The answer does not yet connect to the question or the role."
                if english else
                "回答还没有扣住这个问题或这个岗位。"
            )
    if not text:
        clear = "There is no answer to check." if english else "没有可以核对的回答。"
    elif parts["situation"] and parts["action"] and parts["result"]:
        clear = (
            "The answer shows " + join_interview_list(present, True) + "."
            if english else
            "这段回答里能看到" + join_interview_list(present, False) + "。"
        )
    else:
        clear = (
            "The answer shows " + (join_interview_list(present, True) if present else "none of the checkable parts") + "."
            if english else
            "这段回答里能看到" + ("、".join(present) if present else "的可核对部分还不够") + "。"
        )
    note = (
        "This is practice feedback, not a prediction of an interview result."
        if english else
        "这是练习反馈，不是对面试结果的预测。"
    )
    if relevance == "unchecked":
        note += (
            " Relevance was not checked because the question was not sent."
            if english else
            " 没有传来题目，所以这次没有核对是否扣题。"
        )
    if missing and (not parts["situation"] or not parts["action"] or not parts["result"]):
        nxt = (
            "Answer again and add the missing part: situation, action, or result."
            if english else
            "再答一次，补上还缺的情境、动作或结果。"
        )
    elif relevance == "unclear":
        nxt = (
            "Answer the same question again and connect the example to the role."
            if english else
            "用同一个例子再答一次，并说明它和这个岗位的关系。"
        )
    else:
        nxt = (
            "Keep this example, and use the same structure on the next question."
            if english else
            "保留这个例子，下一题也按情境、动作、结果来答。"
        )
    return {
        "clear": clear,
        "present": present,
        "missing": missing,
        "relevance": relevance,
        "next_step": nxt,
        "note": note,
    }


def _clean_role_name(value: str) -> str:
    text = (value or "").strip()
    text = re.sub(r"[，,。？?！!：:].*$", "", text).strip()
    text = re.sub(r"^(a|an|the)\s+", "", text, flags=re.I).strip()
    text = re.sub(r"\s+(what|which|skills?)\b.*$", "", text, flags=re.I).strip()
    text = re.sub(r"(的)?(岗位|工作|职位|差距|差在哪)$", "", text).strip()
    return text


# 中英文岗位名对到同一组，方便英文问题对上中文材料
_ROLE_ALIAS_GROUPS = (
    ("finance", "financial", "财务", "财务专员", "财税"),
    ("product manager", "product management", "产品经理"),
    ("sales", "销售", "销售代表"),
    ("key account manager", "大客户经理"),
    ("enterprise digitalization", "企业数字化"),
    ("content marketing manager", "内容营销经理"),
)

_ROLE_EN = {
    "财务": "finance",
    "财务专员": "finance specialist",
    "财税": "tax and finance",
    "产品经理": "product manager",
    "销售": "sales",
    "销售代表": "sales representative",
    "大客户经理": "key account manager",
    "企业数字化": "enterprise digitalization",
    "内容营销经理": "content marketing manager",
}


def role_match_terms(role: str) -> list:
    """一个岗位名对应的中英文说法。"""
    cleaned = _clean_role_name(role)
    terms = [cleaned] if cleaned else []
    lowered = cleaned.lower()
    for group in _ROLE_ALIAS_GROUPS:
        group_l = [item.lower() for item in group]
        if lowered in group_l:
            for item in group:
                if item not in terms:
                    terms.append(item)
    return terms


def role_appears_in_text(role: str, text: str) -> bool:
    blob = text or ""
    lowered = blob.lower()
    for term in role_match_terms(role):
        if term and term.lower() in lowered:
            return True
    return False


def english_role_label(role: str) -> str:
    """英文句子里用已知的英文岗位名，不改已保存的方向原文。"""
    text = (role or "").strip()
    if not text:
        return text
    if text in _ROLE_EN:
        return _ROLE_EN[text]
    for zh, en in _ROLE_EN.items():
        if zh in text:
            text = text.replace(zh, en)
    return text


def named_roles_in_question(question: str) -> list:
    """从问题里取出点名的原岗位和目标岗位。"""
    text = question or ""
    roles = []
    pair = re.search(
        r"从\s*(.{1,12}?)\s*转(?:到|做|岗|成|去)?\s*(.{2,16}?)(?:[，,。？?！!\s]|差距|差在|$)",
        text,
    )
    if pair:
        roles.extend([_clean_role_name(pair.group(1)), _clean_role_name(pair.group(2))])
    else:
        single = re.search(r"转(?:到|做|岗|成|去)?\s*([^\s，,。？?]{2,16})", text)
        if single:
            roles.append(_clean_role_name(single.group(1)))
    english_pair = re.search(
        r"from\s+([A-Za-z][A-Za-z0-9 /-]{1,40}?)\s+(?:to|into)\s+([A-Za-z][A-Za-z0-9 /-]{1,40}?)(?=\s*[?.!,]|\s+what|\s+which|$)",
        text,
        re.I,
    )
    if english_pair:
        roles.extend([_clean_role_name(english_pair.group(1)), _clean_role_name(english_pair.group(2))])
    # 问题里直接点名的岗位也算，例如「产品经理现在需要什么能力」
    for group in _ROLE_ALIAS_GROUPS:
        for term in sorted(group, key=len, reverse=True):
            if re.search(re.escape(term), text, re.I):
                roles.append(term)
                break
    cleaned = []
    for role in roles:
        if role and role not in cleaned and role not in {"哪", "哪里", "什么"}:
            cleaned.append(role)
    return cleaned


def documents_cover_named_roles(question: str, documents=None) -> bool:
    """问题点名的岗位都出现在已保存简历或职位描述里时，这些材料才算对得上。"""
    roles = named_roles_in_question(question)
    if not roles:
        return False
    blob = "\n".join((doc.get("text") or "") for doc in (documents or []))
    if not blob.strip():
        return False
    return all(role_appears_in_text(role, blob) for role in roles)


def documents_relevant_to_question(question: str, problem_type: str = "", documents=None) -> bool:
    """问题在问材料、对照、下一份，或点名岗位且已保存材料对得上时，才使用已上传文件。"""
    text = question or ""
    # offer 比较即使被分成 direction，也不使用已保存的职位描述
    if re.search(r"offer|录用通知", text, re.I):
        return False
    # 加班、竞业不把已保存的职位描述扯进来
    kind = problem_type or ""
    if kind in {"workplace", "salary"}:
        return False
    if re.search(r"加班|竞业", text, re.I):
        return False
    if re.search(
        r"简历|履历|职位描述|岗位描述|岗位要求|职位要求|匹配|对照|"
        r"下一份|next job|\bjd\b|resume|job description|\bcv\b|"
        r"\bmatch(?:ing|ed)?\b|\bcompare\b",
        text,
        re.I,
    ):
        return True
    # 差距问题若点名了岗位，且已保存材料就是这些岗位，可以使用；对不上就不用
    return documents_cover_named_roles(text, documents)


def asks_to_compare_uploaded_documents(question: str) -> bool:
    """问题是否明确要求看简历、职位描述或对照匹配。"""
    return bool(re.search(
        r"简历|履历|职位描述|岗位描述|岗位要求|职位要求|匹配|对照|"
        r"\bjd\b|resume|job description|\bcv\b|\bmatch(?:ing|ed)?\b|\bcompare\b",
        question or "",
        re.I,
    ))


def open_next_job_question(question: str) -> bool:
    """只问下一份做什么、没有点名目标岗位、也没有要求对照已上传材料。"""
    text = question or ""
    if not re.search(r"下一份|next job", text, re.I):
        return False
    if named_roles_in_question(text):
        return False
    if asks_to_compare_uploaded_documents(text):
        return False
    return True


def saved_documents_for_question(question: str, problem_type: str = "", documents=None) -> list:
    """这次可以给用户和辅导用的已保存材料。开放的下一份问题只用简历作经历背景。"""
    docs = list(documents or [])
    if not documents_relevant_to_question(question, problem_type, docs):
        return []
    if open_next_job_question(question):
        return [doc for doc in docs if doc.get("kind") == "resume"]
    roles = named_roles_in_question(question)
    explicit = asks_to_compare_uploaded_documents(question) or bool(re.search(
        r"简历|履历|职位描述|岗位描述|\bjd\b|resume|job description|\bcv\b|下一份|next job",
        question or "",
        re.I,
    ))
    # 只点名了岗位时，只使用对得上这些岗位的材料
    if roles and not explicit:
        return [
            doc for doc in docs
            if any(role_appears_in_text(role, doc.get("text") or "") for role in roles)
        ]
    return docs


def should_compare_saved_documents(question: str, problem_type: str = "", documents=None) -> bool:
    """只有简历和职位描述都该用于这个问题时，才做对照。"""
    if open_next_job_question(question):
        return False
    kinds = {doc.get("kind") for doc in saved_documents_for_question(question, problem_type, documents)}
    return "resume" in kinds and "jd" in kinds


KNOWN_EXCERPT_LIMIT = 160


def concise_document_text(text: str, limit: int = KNOWN_EXCERPT_LIMIT) -> str:
    """页面上的材料摘录收成单行，过长时截断并加省略号。"""
    value = re.sub(r"\s+", " ", (text or "").strip())
    if len(value) <= limit:
        return value
    return value[: max(limit - 1, 1)].rstrip() + "…"


def document_excerpt_label(kind: str, english: bool) -> str:
    """已知事实里的材料原文用可读名称，不用 jd 或 resume 这种内部代码。"""
    labels = {
        "resume": ("Resume: ", "简历原文："),
        "jd": ("Job description: ", "职位描述原文："),
    }
    english_label, chinese_label = labels.get(kind or "", ("Document: ", "材料原文："))
    return english_label if english else chinese_label


def uploaded_document_label(kind: str, english: bool) -> str:
    """页面上的已上传材料用可读名称，不带文件名。"""
    labels = {
        "resume": ("Uploaded resume", "已上传的简历"),
        "jd": ("Uploaded job description", "已上传的职位描述"),
    }
    english_label, chinese_label = labels.get(kind or "", ("Uploaded document", "已上传的材料"))
    return english_label if english else chinese_label


def _document_kind_from_label(label: str) -> str:
    text = (label or "").strip().lower()
    if "职位描述" in (label or "") or "job description" in text:
        return "jd"
    if "简历" in (label or "") or "resume" in text:
        return "resume"
    return ""


def known_line_refers_to_document(line: str, kind: str) -> bool:
    """已知事实是否在说这份简历或职位描述。"""
    text = str(line or "")
    lowered = text.lower()
    if kind == "jd":
        markers = ("职位描述原文", "已上传的职位描述", "职位描述", "岗位描述", "uploaded job description", "job description")
    elif kind == "resume":
        markers = ("简历原文", "已上传的简历", "uploaded resume", "resume", "简历")
    else:
        return False
    return any(marker in text or marker in lowered for marker in markers)


def _bare_document_labels(locale: str = "zh-CN") -> set:
    english = _english(locale)
    return {
        uploaded_document_label("resume", english),
        uploaded_document_label("jd", english),
        uploaded_document_label("resume", not english),
        uploaded_document_label("jd", not english),
    }


def _known_line_is_boilerplate(line: str) -> bool:
    text = str(line or "").strip()
    return bool(re.match(
        r"^(Direction on file:|Active goal:|Latest check-in:|已记录的方向：|进行中的目标：|最近一条进展：)",
        text,
    ))


def known_has_substantive_facts(known, locale: str = "zh-CN") -> bool:
    """已知事实里是否已有光秃标签和方向套话以外的内容。"""
    bare = _bare_document_labels(locale)
    for line in known or []:
        text = str(line).strip()
        if text and text not in bare and not _known_line_is_boilerplate(text):
            return True
    return False


def known_already_names_document(known, label: str, document_text: str = "", locale: str = "zh-CN") -> bool:
    """已知事实已提到这份材料，或已有其他实质事实时，不再追加光秃标签。"""
    kind = _document_kind_from_label(label)
    if kind and any(known_line_refers_to_document(line, kind) for line in (known or [])):
        return True
    # 英文已知事实可能用英文描述中文简历，却不出现 resume 这个词
    if _english(locale) and document_text and known_has_substantive_facts(known, locale):
        return True
    return False


def drop_bare_document_labels(known, locale: str = "zh-CN", documents=None) -> list:
    """已有更长句子或其他实质事实时，去掉光秃的上传标签。"""
    english = _english(locale)
    bare = {
        uploaded_document_label("resume", english): "resume",
        uploaded_document_label("jd", english): "jd",
    }
    lines = [str(line) for line in (known or [])]
    substantive = known_has_substantive_facts(lines, locale)
    kept = []
    for line in lines:
        text = line.strip()
        kind = bare.get(text)
        if kind and (
            (english and substantive)
            or any(
                known_line_refers_to_document(other, kind) and str(other).strip() != text
                for other in lines
            )
        ):
            continue
        kept.append(line)
    return kept


def readable_known_lines(lines, locale: str = "zh-CN") -> list:
    """把已知事实里的上传文件名改成可读名称。"""
    english = _english(locale)
    cleaned = []
    for line in lines or []:
        text = str(line)
        text = re.sub(r"已上传\s*jd\s*:\s*\S+", "已上传的职位描述", text, flags=re.I)
        text = re.sub(r"已上传\s*resume\s*:\s*\S+", "已上传的简历", text, flags=re.I)
        text = re.sub(r"Uploaded\s+jd\s*:\s*\S+", "Uploaded job description", text, flags=re.I)
        text = re.sub(r"Uploaded\s+resume\s*:\s*\S+", "Uploaded resume", text, flags=re.I)
        text = re.sub(r"^jd原文：", "职位描述原文：", text)
        text = re.sub(r"^resume原文：", "简历原文：", text)
        text = re.sub(r"^jd:\s*", "Job description: ", text, flags=re.I)
        text = re.sub(r"^resume:\s*", "Resume: ", text, flags=re.I)
        text = re.sub(r"\b(?:pm_jd|finance_resume|resume|jd)\.txt\b", "", text, flags=re.I)
        text = re.sub(r"\s+", " ", text).strip()
        excerpt = re.match(r"^(简历原文：|职位描述原文：|材料原文：|Resume: |Job description: |Document: )(.*)$", text)
        if excerpt:
            text = excerpt.group(1) + concise_document_text(excerpt.group(2))
        if text:
            cleaned.append(text)
    return cleaned


def career_needs_outside_facts(question: str, problem_type: str = "") -> bool:
    """薪资、就业市场或当前岗位要求这类问题，才需要这次请求去查外部事实。"""
    text = question or ""
    kind = problem_type or ""
    if kind == "salary":
        return True
    # 「现在需要什么」只有问到岗位、能力、要求或技能时，才算要查外部事实
    if re.search(r"现在需要什么|需要什么能力|需要什么要求|需要什么技能|current requirements|what skills", text, re.I) and re.search(
        r"岗位|职位|工作|技能|能力|要求|招聘|role|job|skill|skills|hiring|"
        r"经理|工程师|专员|总监|顾问|manager|engineer",
        text,
        re.I,
    ):
        return True
    return bool(re.search(
        r"薪资|工资|年薪|月薪|薪酬|涨薪|salary|compensation|\bpay\b|"
        r"就业市场|招聘市场|市场行情|job market|"
        r"岗位要求|职位要求|招聘要求|role requirements",
        text,
        re.I,
    ))


def parse_search_web_output(raw: str) -> list:
    """从现有 search_web 返回的文字里取出标题、摘要和来源链接。"""
    text = raw or ""
    if "以下是联网搜索结果" not in text and "search results" not in text.lower():
        return []
    found = []
    # 摘要里若还有换行，先并回同一条，再取标题和来源
    joined = []
    for line in text.splitlines():
        if line.startswith("- ") or not joined:
            joined.append(line)
        else:
            joined[-1] += " " + line.strip()
    for line in joined:
        match = re.match(r"^- (.+?)：(.*)（来源: (.*?)）\s*$", line)
        if not match:
            continue
        title = match.group(1).strip()
        snippet = re.sub(r"\s+", " ", match.group(2)).strip()
        url = match.group(3).strip()
        if title or url:
            found.append({"title": title, "url": url, "snippet": snippet})
    return found


def search_sources_for_client(parsed: list) -> list:
    """给页面的来源列表，只保留标题和链接。"""
    sources = []
    for item in parsed or []:
        url = (item.get("url") or "").strip()
        if not url:
            continue
        sources.append({"title": (item.get("title") or "").strip(), "url": url})
    return sources


_PAY_WORD = re.compile(r"年薪|月薪|薪资|工资|薪酬|薪水|salary|compensation|\bpay\b", re.I)
_NOT_PAY_AFTER = re.compile(r"^\s*(?:名|人|员工|下载|浏览|次)")
_SALARY_FIGURE = re.compile(
    r"(?:(?:年薪|月薪|薪资|工资|薪酬|薪水)\s*(?:约|大约)?\s*|"
    r"(?:salary(?:\s+range)?|compensation|pay)\s*(?:is|of|around|about)?\s*)?"
    r"(?:"
    r"\$\s*\d{1,3}(?:,\d{3})+(?:\.\d+)?|\$\s*\d+(?:\.\d+)?"
    r"|"
    r"\d+(?:\.\d+)?\s*(?:万|元|千|[kK])"
    r")"
    r"(?:\s*(?:到|至|to|-|–|—|~)\s*(?:\$\s*)?\d{1,3}(?:,\d{3})*(?:\.\d+)?\s*(?:万|元|千|[kK]|USD|美元)?)?"
    r"(?:\s*(?:USD|CNY|美元|人民币|per year|a year|/year))?",
    re.I,
)


def _snippet_ties_number_to_pay(snippet: str, start: int, end: int) -> bool:
    """同一段摘要里，这个数字附近要有薪资说法。"""
    window = snippet[max(0, start - 28):min(len(snippet), end + 16)]
    return bool(_PAY_WORD.search(window))


def salary_figures_from_sources(parsed: list) -> list:
    """只抄和薪资说法绑在一起的数字。人数、下载量这类数字不算薪资。"""
    found = []
    seen = set()
    for item in parsed or []:
        snippet = item.get("snippet") or ""
        title = (item.get("title") or "").strip()
        url = (item.get("url") or "").strip()
        for match in _SALARY_FIGURE.finditer(snippet):
            figure = match.group(0).strip()
            if not figure or not re.search(r"\d", figure):
                continue
            # 后面跟着名、人、员工、下载、浏览、次的，不是薪资
            if _NOT_PAY_AFTER.search(snippet[match.end():]):
                continue
            if not _snippet_ties_number_to_pay(snippet, match.start(), match.end()):
                continue
            key = (figure, url)
            if key in seen:
                continue
            seen.add(key)
            found.append({
                "figure": figure,
                "source_title": title,
                "source_url": url,
            })
    return found


def sources_contain_salary(parsed: list) -> bool:
    """只有返回的来源摘要里真有薪资数字时，才算有薪资来源。"""
    return bool(salary_figures_from_sources(parsed))


def user_search_note(search_available: bool, english: bool) -> str:
    """给用户看的搜索说明，不写给模型的禁令。"""
    if search_available:
        return "Web search is available for this request." if english else "这次可以使用联网搜索。"
    return "Web search is unavailable for this request." if english else "这次没有可用的联网搜索。"


def exploratory_next_step(english: bool) -> str:
    """开放的下一份问题若被带到已保存职位描述上，改成探索方向的下一步。"""
    if english:
        return "Tonight, write down two or three directions you want to explore, and one piece of experience you already have for each."
    return "今晚写下两三个你想了解的方向，并各记一条你已有的相关经历。"


def steer_open_next_job_result(result: dict, question: str, locale: str = "zh-CN") -> dict:
    """开放的下一份问题不把已保存职位描述当成已选定的下一份工作。"""
    if not open_next_job_question(question):
        return result
    english = _english(locale)
    updated = dict(result)
    updated["comparison"] = None
    known = []
    for line in updated.get("known") or []:
        text = str(line)
        if re.search(r"职位描述|job description|\bjd\b|已上传的职位描述|Uploaded job description", text, re.I):
            continue
        known.append(text)
    updated["known"] = known
    blob = " ".join([
        str(updated.get("next_step") or ""),
        str(updated.get("clarifying_question") or ""),
        " ".join(str(item.get("option") or "") for item in (updated.get("options") or []) if isinstance(item, dict)),
    ])
    if re.search(r"职位描述|岗位描述|已上传的职位|job description|\bjd\b", blob, re.I):
        updated["next_step"] = exploratory_next_step(english)
        updated["options"] = []
        updated["clarifying_question"] = (
            "Which two directions do you want to look at first?"
            if english else
            "你想先了解哪两个方向？"
        )
    updated["advice_note"] = user_advice_note(english, None)
    return updated


def user_advice_note(english: bool, comparison=None) -> str:
    """给用户看的辅导说明，不写模型名或内部核对方式。"""
    if comparison:
        return (
            "This coaching uses your question, confirmed records, and the uploaded resume and job description."
            if english else
            "下面的辅导根据你的问题、已确认记录，以及已上传的简历和职位描述写出。"
        )
    return (
        "This coaching uses your question and confirmed records."
        if english else
        "下面的辅导根据你的问题和已确认记录写出。"
    )


def join_interview_list(items, english: bool) -> str:
    """连接面试反馈列表。先去掉条目末尾标点，避免出现 strategy., You。"""
    cleaned = []
    for item in items or []:
        text = str(item).strip()
        if english:
            text = re.sub(r"[.,;:]+$", "", text).strip()
        else:
            text = re.sub(r"[。．.，,、；;：:]+$", "", text).strip()
        if text:
            cleaned.append(text)
    return (", " if english else "、").join(cleaned)


def tidy_english_review_text(text: str) -> str:
    """英文审阅里若出现句号后再跟逗号，收成正常列表标点。"""
    value = text or ""
    value = re.sub(r"\.\s*,", ",", value)
    value = re.sub(r",\s*\.", ".", value)
    value = re.sub(r",\s*,+", ", ", value)
    return value


def _end_sentence(text: str, english: bool) -> str:
    value = (text or "").strip()
    if not value:
        return ""
    if english:
        return value if value[-1] in ".!?" else value + "."
    return value if value[-1] in "。！？" else value + "。"


def _split_review_sentences(text: str, english: bool) -> str:
    """没有已有/还缺数组时，把模型原文按句子拆成多行，不补写新内容。"""
    value = (text or "").strip()
    if not value:
        return ""
    if english:
        pieces = re.split(r"(?<=[.!?])\s+", value)
    else:
        pieces = re.split(r"(?<=[。！？])\s*", value)
    lines = [piece.strip() for piece in pieces if piece.strip()]
    return "\n".join(lines) if lines else value


def format_interview_clear(clear: str, present, missing, next_step: str, english: bool) -> str:
    """把面试反馈拆成已有、还缺和下一步，避免几段话挤在一起。"""
    existing = (clear or "").strip()
    if english:
        existing = tidy_english_review_text(existing)
    # 模型给了已有或还缺时，按这些数组重写成单独的行，不沿用挤在一起的原文
    if present or missing:
        parts = []
        if present:
            joined = join_interview_list(present, english)
            parts.append(_end_sentence(("Present: " if english else "已有：") + joined, english))
        if missing:
            joined = join_interview_list(missing, english)
            parts.append(_end_sentence(("Missing: " if english else "还缺：") + joined, english))
        step = (next_step or "").strip()
        if step:
            parts.append(_end_sentence(step, english))
        if parts:
            return "\n".join(parts)
    if existing:
        return _split_review_sentences(existing, english)
    parts = []
    if present:
        joined = join_interview_list(present, english)
        parts.append(_end_sentence(("Present: " if english else "已有：") + joined, english))
    if missing:
        joined = join_interview_list(missing, english)
        parts.append(_end_sentence(("Missing: " if english else "还缺：") + joined, english))
    step = (next_step or "").strip()
    if step:
        parts.append(_end_sentence(step, english))
    if parts:
        return "\n".join(parts)
    return tidy_english_review_text(existing) if english else existing


_JD_TITLE_EN = {
    "产品经理": "product manager",
    "大客户经理": "key account manager",
    "客户经理": "account manager",
}


def jd_role_titles(jd_text: str) -> list:
    """从职位描述里取出岗位名称，供面试出题核对是否跑题。"""
    text = jd_text or ""
    titles = []
    for match in re.finditer(r"招聘\s*([^\s：:，,]{2,24})", text):
        titles.append(match.group(1))
    for match in re.finditer(r"([\u4e00-\u9fff]{2,16}(?:经理|工程师|专员|总监|顾问))", text):
        titles.append(match.group(1))
    for match in re.finditer(
        r"\b([A-Za-z][A-Za-z0-9 /-]{1,48}?(?:manager|engineer|specialist|director|consultant))\b",
        text,
        re.I,
    ):
        titles.append(match.group(1).strip())
    extra = []
    for title in titles:
        mapped = _JD_TITLE_EN.get(title)
        if mapped:
            extra.append(mapped)
        if title.endswith("产品经理") and "product manager" not in extra:
            extra.append("product manager")
    cleaned = []
    for title in titles + extra:
        item = (title or "").strip()
        if item and item not in cleaned:
            cleaned.append(item)
    return cleaned


_ROLE_STOPWORDS = {
    "manager", "engineer", "specialist", "director", "consultant",
    "senior", "junior", "lead", "the", "and", "for", "with",
}


def jd_matches_interview_role(jd_text: str, role: str) -> bool:
    """已保存职位描述是否对得上这次面试指定的岗位。"""
    asked = (role or "").strip()
    jd = jd_text or ""
    if not asked or not jd.strip():
        return False
    asked_l = asked.lower()
    jd_l = jd.lower()
    if asked_l in jd_l:
        return True
    for title in jd_role_titles(jd):
        title_l = title.lower()
        if not title_l:
            continue
        if title_l in asked_l or asked_l in title_l:
            return True
    tokens = re.findall(r"[a-z]{4,}", asked_l) + re.findall(r"[\u4e00-\u9fff]{2,}", asked)
    distinctive = [token for token in tokens if token not in _ROLE_STOPWORDS]
    return bool(distinctive) and all(token in jd_l or token in jd for token in distinctive)


def interview_background_documents(documents, role: str) -> list:
    """面试背景保留简历。指定了岗位时，只有对得上的职位描述才放进去。"""
    asked = (role or "").strip()
    kept = []
    for doc in documents or []:
        if doc.get("kind") == "jd" and asked and not jd_matches_interview_role(doc.get("text") or "", asked):
            continue
        kept.append(doc)
    return kept


def interview_question_leaves_requested_role(question: str, role: str, documents=None) -> bool:
    """题目把面试岗位换成已保存职位描述里的另一个岗位时，视为跑题。"""
    asked = (role or "").strip()
    text = question or ""
    if not asked or not text:
        return False
    jd = next((doc.get("text") or "" for doc in (documents or []) if doc.get("kind") == "jd"), "")
    asked_l = asked.lower()
    text_l = text.lower()
    if asked_l in text_l:
        return False
    for title in jd_role_titles(jd):
        title_l = title.lower()
        if title_l and title_l not in asked_l and title_l in text_l:
            return True
    return False


def coaching_prompt(result: dict, question: str, locale: str = "zh-CN", documents=None) -> str:
    """给 deepseek-chat 的职业台提示。只能根据给定证据写。"""
    english = _english(locale)
    kind = result.get("problem_type") or ""
    used_documents = saved_documents_for_question(question, kind, documents)
    use_documents = bool(used_documents)
    compare_documents = should_compare_saved_documents(question, kind, documents)
    known = list(result.get("known") or [])
    if not use_documents:
        # 无关问题不把已上传文件名或原文带进辅导证据
        known = [
            line for line in known
            if not re.search(r"已上传|Uploaded |原文：|resume\.txt|jd\.txt|职位描述原文|简历原文", str(line), re.I)
        ]
    elif open_next_job_question(question):
        # 开放的下一份问题不把已保存职位描述当成已经选定的下一份工作
        known = [
            line for line in known
            if not re.search(r"职位描述|job description|\bjd\b|已上传的职位描述|Uploaded job description", str(line), re.I)
        ]
    evidence = {
        "question": question,
        "problem_type": result.get("problem_type"),
        "known": known,
        "missing": result.get("missing"),
        "comparison": result.get("comparison") if compare_documents else None,
        "documents": [
            {"kind": doc.get("kind"), "text": (doc.get("text") or "")[:4000]}
            for doc in used_documents
        ],
        "search": result.get("search"),
        "search_sources": result.get("search_sources") or [],
        "search_snippets": result.get("search_snippets") or [],
        "salary_data": result.get("salary_data"),
        "fallback_options": result.get("options"),
        "fallback_next_step": result.get("next_step"),
    }
    if english:
        return (
            "Write career coaching as one JSON object with keys problem_type, known, missing, options, next_step, clarifying_question. "
            "options must be a list of objects with option and tradeoff. "
            "Use only the evidence. Use uploaded resume or job-description text only when it is included. "
            "Do not redirect an unrelated offer, workplace, or layoff question to a saved job description. "
            "If the user asks what the next job should be and has not named a target role or asked to compare documents, do not treat a saved job description as the chosen next job. Use a resume only as experience background, and help the user explore directions. "
            "Do not invent an employer, salary, search result, or job count. "
            "If the situation is unclear, ask one question about your situation. Do not ask you to pick a category. "
            "Write every user-facing sentence in English, even if the question is in Chinese. "
            "Use English role names such as finance and product manager when the saved direction uses 财务 or 产品经理. "
            "Write every user-facing sentence to the reader as you. Do not write the user, the candidate, or 对方. "
            "Use English punctuation in lists. "
            "If search is unavailable, do not say a search was done. "
            "If search snippets are included, use only those sources and do not invent salaries, employers, or job counts. "
            "known and missing are lists of strings. next_step is one checkable action.\n"
            + json.dumps(evidence, ensure_ascii=False)
        )
    return (
        "只根据下面的证据写一个 JSON 对象，键为 problem_type、known、missing、options、next_step、clarifying_question。"
        "只有证据里给出了简历或职位描述原文时，才使用这些材料。"
        "不要把无关的 offer、职场或离职问题转到已保存的职位描述上。"
        "如果用户只问下一份做什么，没有点名目标岗位，也没有要求对照材料，不要把已保存的职位描述当成已经选定的下一份工作。简历只作为经历背景，下一步帮用户探索方向。"
        "options 是含 option 和 tradeoff 的列表。不要编造公司、薪资、搜索结果或岗位数量。"
        "情况不清时，只问一个关于你处境的问题，不要让你挑选分类。"
        "写给用户看的句子必须是中文，即使用户用英文提问。"
        "写给用户看的句子用「你」或不使用人称，不要写对方、用户、提问者。"
        "搜索不可用时，不要说已经搜索过。如果证据里有搜索摘要，只使用这些来源，不要编造薪资、公司或岗位数量。"
        "known 和 missing 是字符串列表。next_step 是一件能核对的事。\n"
        + json.dumps(evidence, ensure_ascii=False)
    )


def classification_prompt(question: str, locale: str = "zh-CN") -> str:
    english = _english(locale)
    kinds = "direction, transition, skill_gap, resume, interview, salary, workplace, layoff, learning, unclear"
    if english:
        return (
            "Classify the career question. Return JSON {\"problem_type\": one of "
            + kinds + "}. Use unclear only if the career issue is real but the type is not clear. "
            "If it is not a career question, return {\"problem_type\":\"none\"}.\n"
            + (question or "")
        )
    return (
        "给这个职业问题分类。只返回 JSON {\"problem_type\": ...}，取值只能是 "
        + kinds + "。确实是职业问题但类型不清时用 unclear。不是职业问题就返回 none。\n"
        + (question or "")
    )


def comparison_prompt(resume_text: str, jd_text: str, locale: str = "zh-CN") -> str:
    english = _english(locale)
    payload = json.dumps({"resume": resume_text, "job_description": jd_text}, ensure_ascii=False)
    if english:
        return (
            "Compare the resume and job description. Return JSON with this shape:\n"
            '{"shared":[{"item":"...","resume_quote":"...","jd_quote":"..."}],'
            '"missing_from_resume":[{"item":"...","jd_quote":"..."}],'
            '"only_in_resume":[{"item":"...","resume_quote":"..."}]}\n'
            "item may paraphrase the same skill or duty. Write every item label in English, "
            "even when the resume or job description is Chinese. "
            "resume_quote and jd_quote must be copied verbatim from the matching document. "
            "Do not invent items or quotes. Do not use headings.\n"
            + payload
        )
    return (
        "比较简历和职位描述。只返回 JSON，格式如下：\n"
        '{"shared":[{"item":"...","resume_quote":"...","jd_quote":"..."}],'
        '"missing_from_resume":[{"item":"...","jd_quote":"..."}],'
        '"only_in_resume":[{"item":"...","resume_quote":"..."}]}\n'
        "item 可以概括同一项技能或职责。resume_quote 和 jd_quote 必须从对应材料原文摘录。"
        "不要编造条目或引文，不要用标题。\n" + payload
    )


def _item_supported(item: str, text: str) -> bool:
    raw = text or ""
    key = (item or "").strip()
    if not key:
        return False
    if key.lower() in raw.lower():
        return True
    parts = re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z][A-Za-z0-9+#]*", key)
    return bool(parts) and all(part.lower() in raw.lower() for part in parts)


def _comparison_item_ok(item: str, text: str) -> bool:
    key = (item or "").strip()
    if not key or key in _REJECT_HEADINGS or key in _HEADINGS:
        return False
    return _item_supported(key, text)


def _comparison_label_ok(item: str) -> bool:
    """对比标签只要非空、且不是标题。概括写法靠引文核对。"""
    key = (item or "").strip()
    return bool(key) and key not in _REJECT_HEADINGS and key not in _HEADINGS


def _quote_supported(quote: str, text: str) -> bool:
    """引文必须能在对应原文里找到。允许空白差异，不允许编造。"""
    key = (quote or "").strip()
    raw = text or ""
    if not key:
        return False
    if key.lower() in raw.lower():
        return True
    compact_key = re.sub(r"\s+", "", key).lower()
    compact_raw = re.sub(r"\s+", "", raw).lower()
    return bool(compact_key) and compact_key in compact_raw


def _accept_comparison_entry(entry, resume_text: str, jd_text: str,
                             need_resume: bool, need_jd: bool) -> str:
    """接受带原文引文的条目；纯字符串仍按旧规则核对。不合格的条目丢掉。"""
    if isinstance(entry, str):
        item = entry.strip()
        if need_resume and not _comparison_item_ok(item, resume_text):
            return ""
        if need_jd and not _comparison_item_ok(item, jd_text):
            return ""
        return item if _comparison_label_ok(item) else ""
    if not isinstance(entry, dict):
        return ""
    item = str(entry.get("item") or "").strip()
    if not _comparison_label_ok(item):
        return ""
    if need_resume and not _quote_supported(str(entry.get("resume_quote") or ""), resume_text):
        return ""
    if need_jd and not _quote_supported(str(entry.get("jd_quote") or ""), jd_text):
        return ""
    return item


def apply_model_comparison(base: dict, raw: str, resume_text: str, jd_text: str) -> dict:
    """核对模型对比。单条不合格就丢掉，不整份作废。没有合格条目时返回 None。"""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip()).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    shared = data.get("shared")
    missing = data.get("missing_from_resume")
    extra = data.get("only_in_resume")
    if not all(isinstance(item, list) for item in (shared, missing, extra)):
        return None
    kept_shared = [
        item for item in (
            _accept_comparison_entry(entry, resume_text, jd_text, True, True) for entry in shared
        ) if item
    ][:12]
    kept_missing = [
        item for item in (
            _accept_comparison_entry(entry, resume_text, jd_text, False, True) for entry in missing
        ) if item
    ][:12]
    kept_extra = [
        item for item in (
            _accept_comparison_entry(entry, resume_text, jd_text, True, False) for entry in extra
        ) if item
    ][:12]
    if not (kept_shared or kept_missing or kept_extra):
        return None
    updated = dict(base or {})
    updated["shared"] = kept_shared
    updated["missing_from_resume"] = kept_missing
    updated["only_in_resume"] = kept_extra
    updated["comparison_source"] = "model"
    updated["external_taxonomy"] = (base or {}).get("external_taxonomy", "unavailable")
    updated["note"] = (base or {}).get("note", "")
    return updated


def comparison_labels_have_chinese(comparison) -> bool:
    """英文对照的条目标签里是否还留着中文。"""
    if not comparison:
        return False
    labels = []
    for key in ("shared", "missing_from_resume", "only_in_resume"):
        labels.extend(str(item) for item in (comparison.get(key) or []))
    return bool(re.search(r"[\u4e00-\u9fff]", " ".join(labels)))


def drop_chinese_comparison_labels(comparison):
    """英文对照若仍有中文标签，丢掉这些条目，引文要求不变。"""
    if not comparison:
        return comparison
    updated = dict(comparison)
    for key in ("shared", "missing_from_resume", "only_in_resume"):
        updated[key] = [
            item for item in (comparison.get(key) or [])
            if not re.search(r"[\u4e00-\u9fff]", str(item))
        ]
    if not (updated.get("shared") or updated.get("missing_from_resume") or updated.get("only_in_resume")):
        return None
    return updated


def apply_model_classification(question: str, raw: str) -> str:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip()).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return ""
    kind = (data or {}).get("problem_type") if isinstance(data, dict) else ""
    if kind in PROBLEM_TYPES:
        return guard_problem_type(question, kind)
    return ""


def guard_problem_type(question: str, kind: str) -> str:
    """问题已经点明 offer、薪资或竞业时，不让模型改成别的类型。"""
    text = question or ""
    current = kind if kind in PROBLEM_TYPES else ""
    if re.search(r"offer|薪资|工资|薪酬|涨薪|salary|compensation|\bpay\b", text, re.I):
        return "salary"
    if re.search(r"竞业", text):
        if current in {"workplace", "unclear"}:
            return current
        return "unclear"
    return current


_GENERIC_COMPANY_STEMS = {"科技", "网络", "咨询", "金融", "贸易", "建筑", "原", "本", "该", "贵"}
# 动词、形容词、限定词不是公司名。只把剩下的专名当成雇主。
_NON_EMPLOYER_STEM = re.compile(
    r"要求|评估|接触|实际|具体|提供|签署|接受|对照|核对|确认|了解|面临|需要|"
    r"涉及|计划|取决于|争取|对应|什么|以及|是否|可能|分别|至今|相关|目前|所在|"
    r"这家|那家|一家|对方|现在|当前|目标|其他|别的|任何|所有|整个|各个|"
    r"两个|三个|这个|那个|自己|我们|他们|离开|选择|比较|"
    r"劳动合同|合同|制度|规章|条例|或|和|"
    r"原|该|本|贵|你|我|但|若|先|与|在|及|的"
)


def _named_employers(text: str) -> list:
    """只抽出真正的公司名。动词、形容词、限定词加上「公司」不算雇主。"""
    names = []
    for match in re.finditer(r"([\u4e00-\u9fffA-Za-z0-9]{1,16})公司", text or ""):
        prefix = match.group(1)
        placeholder = re.search(r"(某[\u4e00-\u9fff]{1,12})$", prefix)
        if placeholder:
            names.append(placeholder.group(1) + "公司")
            continue
        # 或/和连接的是前后两段，不能把整段当成公司名
        if re.search(r"[或和]", prefix):
            prefix = re.split(r"[或和]", prefix)[-1]
        trimmed = re.sub(
            r"^.*(?:目前|所在|面临|需要|涉及|计划|取决于|争取|对应|什么|以及|是否|但|若|先|与|在|及|的|原|你)",
            "",
            prefix,
        )
        # 先去掉加入/进入/去/到，再判断剩下的是不是专名
        trimmed = re.sub(r"^(?:可以|应该|建议|去|到|加入|进入|应聘|面试)+", "", trimmed)
        if not trimmed or len(trimmed) < 2 or trimmed in _GENERIC_COMPANY_STEMS:
            continue
        if _NON_EMPLOYER_STEM.search(trimmed):
            continue
        names.append(trimmed + "公司")
    for match in re.finditer(r"([\u4e00-\u9fff]{2,16}有限公司)", text or ""):
        names.append(match.group(1))
    for match in re.finditer(
        r"\b([A-Z][A-Za-z0-9&.\-]+(?:\s+[A-Z][A-Za-z0-9&.\-]+){0,3}\s+(?:Inc|Corp|Ltd|LLC|Company))\b",
        text or "",
    ):
        names.append(match.group(1))
    # 同一公司名只核对一次
    unique = []
    for name in names:
        if name not in unique:
            unique.append(name)
    return unique


def _fabricated_open_role_count(blob: str) -> bool:
    """只拒绝把在招岗位数量说成事实。让用户列出自己投过的岗位不算。"""
    text = blob or ""
    if re.search(r"\d+\s*(?:job openings|open roles)", text, re.I):
        if not re.search(r"applied|list|review|you applied", text, re.I):
            return True
    for match in re.finditer(r"\d+\s*(?:个岗位|个职位)", text):
        window = text[max(0, match.start() - 20):min(len(text), match.end() + 16)]
        if re.search(r"列出|写下|回顾|整理|投递|投了|申请过|你投|你申请|最近投", window):
            continue
        if re.search(r"市场|在招|招聘|开放|空缺|共有|目前有|现在有|有\s*\d+", window):
            return True
    return False


def parse_interview_question(raw: str) -> str:
    """从面试出题结果里取出 question。允许代码块、前后说明、多余字段，以及被截断的 JSON。"""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip()).strip()
    data = None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                data = json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                data = None
    if isinstance(data, dict) and str(data.get("question") or "").strip():
        return str(data.get("question")).strip()
    match = re.search(r'"question"\s*:\s*"((?:\\.|[^"\\])*)"', text)
    if not match:
        return ""
    try:
        return json.loads('"' + match.group(1) + '"').strip()
    except json.JSONDecodeError:
        return match.group(1).strip()


def address_as_user(value, locale: str = "zh-CN"):
    """只改明确指向提问者的第三人称。产品词、对方公司或领导保持原样。"""
    english = _english(locale)
    if isinstance(value, str):
        text = value
        if english:
            # 「Ask the candidate to ...」改成直接对读者说的祈使句，避免变成 Ask you
            def _ask_reader(match):
                rest = (match.group(1) or "").strip()
                if not rest:
                    return match.group(0)
                return rest[0].upper() + rest[1:]
            text = re.sub(
                r"\bAsk the candidate to\s+(.+)",
                _ask_reader,
                text,
                flags=re.I,
            )
            def _you(match, word):
                return word[0].upper() + word[1:] if match.group(0)[0].isupper() else word
            # 所有格先改，避免 the user's 变成 you's
            text = re.sub(r"\bthe user's\b", lambda m: _you(m, "your"), text, flags=re.I)
            text = re.sub(r"\bthe candidate's\b", lambda m: _you(m, "your"), text, flags=re.I)
            text = re.sub(r"\bthe user has\b", lambda m: _you(m, "you have"), text, flags=re.I)
            text = re.sub(r"\bthe user is\b", lambda m: _you(m, "you are"), text, flags=re.I)
            text = re.sub(r"\bthe user should\b", lambda m: _you(m, "you should"), text, flags=re.I)
            text = re.sub(r"\bthe user can\b", lambda m: _you(m, "you can"), text, flags=re.I)
            text = re.sub(r"\bthe user may\b", lambda m: _you(m, "you may"), text, flags=re.I)
            text = re.sub(r"\bthe user needs to\b", lambda m: _you(m, "you need to"), text, flags=re.I)
            text = re.sub(r"\bthe user wants to\b", lambda m: _you(m, "you want to"), text, flags=re.I)
            # 产品/UX 复合词保持原样，其余指向读者的 the user 改成 you
            text = re.sub(
                r"\bthe user\b(?!\s+(?:problem|research|journey|experience|needs|interview|feedback|story|flow|interface)\b)",
                lambda m: _you(m, "you"),
                text,
                flags=re.I,
            )
            text = re.sub(r"\bthe candidate has\b", lambda m: _you(m, "you have"), text, flags=re.I)
            text = re.sub(r"\bthe candidate is\b", lambda m: _you(m, "you are"), text, flags=re.I)
            text = re.sub(r"\bthe candidate\b", lambda m: _you(m, "you"), text, flags=re.I)
            text = text.replace("、", ", ")
        else:
            text = text.replace("提问者", "你")
            # 只改明确指向提问者的说法。用户研究、用户访谈等产品词不动。
            text = re.sub(r"用户(?=拿到|还没|尚未|目前|现在|需要|想要|希望|可以|应该)", "你", text)
            text = re.sub(r"请对方", "请你", text)
            text = re.sub(r"对方(?=拿到|补充|签署|在考虑)", "你", text)
            text = re.sub(r"(要求|让|叫)对方", r"\1你", text)
        return text
    if isinstance(value, list):
        return [address_as_user(item, locale) for item in value]
    if isinstance(value, dict):
        return {key: address_as_user(item, locale) for key, item in value.items()}
    return value


def localize_direction_labels(value, locale: str = "zh-CN"):
    """英文辅导里把已知的中文岗位名换成英文，不改数据库里的方向。"""
    if not _english(locale):
        return value
    if isinstance(value, str):
        return english_role_label(value)
    if isinstance(value, list):
        return [localize_direction_labels(item, locale) for item in value]
    if isinstance(value, dict):
        return {key: localize_direction_labels(item, locale) for key, item in value.items()}
    return value


def coaching_wrong_language(result: dict, locale: str = "zh-CN") -> bool:
    """用户能看到的辅导语言必须跟 locale 一致。"""
    known = []
    for line in (result or {}).get("known") or []:
        text = str(line)
        # 简历和职位描述摘录可以保留原文语言
        if re.match(r"^(简历原文：|职位描述原文：|材料原文：|Resume: |Job description: |Document: )", text):
            continue
        known.append(text)
    blob = json.dumps({
        "clarifying_question": (result or {}).get("clarifying_question"),
        "known": known,
        "missing": (result or {}).get("missing"),
        "options": (result or {}).get("options"),
        "next_step": (result or {}).get("next_step"),
    }, ensure_ascii=False)
    if _english(locale):
        return bool(re.search(r"[\u4e00-\u9fff]", blob))
    return bool(re.search(r"[A-Za-z]{4,}", blob)) and not re.search(r"[\u4e00-\u9fff]", blob)


def apply_model_coaching(result: dict, raw: str, evidence: str, locale: str = "zh-CN") -> dict:
    """模型结果能核对时采用。编造或格式不对时保持有限核对。"""
    english = _english(locale)
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return result
    if not isinstance(data, dict):
        return result
    known = data.get("known")
    missing = data.get("missing")
    options = data.get("options")
    next_step = data.get("next_step")
    if not (isinstance(known, list) and isinstance(missing, list) and isinstance(options, list)):
        return result
    if not isinstance(next_step, str) or not next_step.strip():
        return result
    clean_options = []
    for item in options:
        if not isinstance(item, dict) or not item.get("option") or not item.get("tradeoff"):
            return result
        clean_options.append({"option": str(item["option"]), "tradeoff": str(item["tradeoff"])})
    if not clean_options:
        return result
    clarifying = str(data.get("clarifying_question") or "")
    if re.search(r"方向、转岗、技能、简历、面试、薪酬|which is this about: direction", clarifying + next_step, re.I):
        return result
    blob = json.dumps(data, ensure_ascii=False)
    source = evidence or ""
    if result.get("search") != "available" and re.search(r"搜索到|已经搜索|search results|I searched", blob, re.I):
        return result
    if _fabricated_open_role_count(blob):
        return result
    for number in re.findall(r"\d+(?:\.\d+)?\s*(?:万|元|k|K)", blob):
        if number not in source:
            return result
    # 以「公司」结尾的普通说法不改写，也不因此丢掉整份辅导。
    # 第三人称只改成人称，不因此丢掉辅导。
    updated = dict(result)
    known_lines = []
    for item in address_as_user([str(item) for item in known], locale):
        # 材料摘录保留原文，只改方向和辅导句子里的岗位名
        if re.match(r"^(简历原文：|职位描述原文：|材料原文：|Resume: |Job description: |Document: )", item):
            known_lines.append(item)
        else:
            known_lines.append(localize_direction_labels(item, locale))
    updated["known"] = readable_known_lines(known_lines, locale)
    updated["missing"] = localize_direction_labels(
        address_as_user([str(item) for item in missing], locale), locale)
    updated["options"] = localize_direction_labels(address_as_user(clean_options, locale), locale)
    updated["next_step"] = localize_direction_labels(address_as_user(next_step.strip(), locale), locale)
    if clarifying:
        updated["clarifying_question"] = localize_direction_labels(
            address_as_user(clarifying, locale), locale)
    if data.get("problem_type") in PROBLEM_TYPES:
        updated["problem_type"] = guard_problem_type(
            str((result or {}).get("question") or ""), data.get("problem_type"))
        if not updated["problem_type"]:
            updated["problem_type"] = data.get("problem_type")
    updated["advice_source"] = "model"
    updated["advice_note"] = user_advice_note(english, updated.get("comparison"))
    updated["search_note"] = user_search_note(updated.get("search") == "available", english)
    return updated


def _norm_question(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").strip())


def _question_content(text: str) -> str:
    """去掉人称、语气和标点，留下追问在问的内容。"""
    value = (text or "").strip().lower()
    value = re.sub(r"[？?！!。．，,、；;：:\s]", "", value)
    for filler in (
        "你", "您", "目前", "当前", "现在", "是否", "有没有", "有无",
        "或者", "或", "吗", "呢", "么",
        "do you", "does", "is there", "are there", "currently", "now",
    ):
        value = value.replace(filler, "")
    return value


def clarifying_asks_same_thing(left: str, right: str) -> bool:
    """措辞、人称或标点变了，但问的还是同一件事。"""
    a = _question_content(left)
    b = _question_content(right)
    if not a or not b:
        return False
    if a == b or a in b or b in a:
        return True
    grams_a = {a[i:i + 2] for i in range(len(a) - 1)} if len(a) >= 2 else {a}
    grams_b = {b[i:i + 2] for i in range(len(b) - 1)} if len(b) >= 2 else {b}
    union = grams_a | grams_b
    if not union:
        return False
    return (len(grams_a & grams_b) / len(union)) >= 0.55


def clarifying_is_question(text: str, locale: str = "zh-CN") -> bool:
    """追问必须是一句问话，不能是名词短语。"""
    value = (text or "").strip()
    if not value:
        return False
    if _english(locale):
        return value.endswith("?") or bool(re.match(
            r"^(what|which|who|whom|when|where|why|how|do|does|did|is|are|can|could|would|will)\b",
            value,
            re.I,
        ))
    return value.endswith("？") or value.endswith("?") or bool(re.search(
        r"吗|呢|什么|哪些|哪一|是否|有没有|怎么|如何|多少", value))


def clarifying_question_from_missing(text: str, locale: str = "zh-CN") -> str:
    """把还缺的一点改成可以回答的问句。"""
    value = (text or "").strip().rstrip("。.;；")
    if not value:
        return ""
    if clarifying_is_question(value, locale):
        if _english(locale) and not value.endswith("?"):
            return value + "?"
        if not _english(locale) and not value.endswith(("？", "?")):
            return value + "？"
        return value
    if _english(locale):
        return "Can you add this detail: " + value + "?"
    return "请补充这一点：" + value + "，具体是什么？"


def ensure_clarifying_question(result: dict, locale: str = "zh-CN") -> dict:
    """clarifying_question 必须是问句。名词短语改成问句，或换一条能问的缺失点。"""
    updated = dict(result or {})
    current = str(updated.get("clarifying_question") or "").strip()
    if not current:
        return updated
    # 名词短语直接改成问句，避免又捡回已经回答过的那一句
    updated["clarifying_question"] = clarifying_question_from_missing(current, locale)
    return updated


def avoid_repeated_clarifying_question(result: dict, previous_question: str, answered: bool) -> dict:
    """用户已经回答过的追问不再换个说法再问一遍。"""
    updated = dict(result or {})
    current = str(updated.get("clarifying_question") or "").strip()
    previous = (previous_question or "").strip()
    if not answered or not current or not previous:
        return updated
    if not clarifying_asks_same_thing(current, previous):
        return updated
    replacement = ""
    for item in updated.get("missing") or []:
        text = str(item).strip()
        if text and not clarifying_asks_same_thing(text, previous) and not clarifying_asks_same_thing(text, current):
            replacement = text
            break
    updated["clarifying_question"] = replacement
    return updated


def resume_rewrite_prompt(resume_text: str, locale: str = "zh-CN") -> str:
    """只根据已上传简历改写条目。"""
    english = _english(locale)
    payload = json.dumps({"resume": resume_text}, ensure_ascii=False)
    if english:
        return (
            "Rewrite resume bullets using only the uploaded resume. Return JSON "
            '{"bullets":[{"bullet":"...","source_phrase":"...","situation":"","task":"","action":"","result":"","missing":[]}]} . '
            "Each source_phrase must be copied verbatim from the resume. "
            "Use situation, task, action, and result only when that part is in the resume. "
            "If a result or number is not in the resume, leave it empty and put that part in missing. "
            "Each missing item must be a short English sentence saying what the resume did not state. "
            "Do not return bare labels such as result, quantified result, context, or background. "
            "Do not invent employers, numbers, or results. Write bullet text in English. "
            "source_phrase may stay in the resume language.\n"
            + payload
        )
    return (
        "只根据已上传简历改写条目。返回 JSON "
        '{"bullets":[{"bullet":"...","source_phrase":"...","situation":"","task":"","action":"","result":"","missing":[]}]} 。'
        "每条 source_phrase 必须从简历原文摘录。"
        "situation、task、action、result 只有简历里写了才填写。"
        "结果或数字如果原文没有，就留空，并把这一部分写进 missing。"
        "missing 每条都要写成一句短句，说明简历没有写明什么。"
        "不要只返回结果、量化指标、应用场景、项目背景、项目目标、你具体做了什么这类短标签。"
        "不要编造公司、数字或结果。\n"
        + payload
    )


def rewrite_missing_phrase(key: str, locale: str = "zh-CN") -> str:
    """内部字段名改成给用户看的缺项短句。"""
    english = _english(locale)
    phrases = {
        "situation": (
            "The resume does not state the project background.",
            "简历未写明这项工作的项目背景",
        ),
        "task": (
            "The resume does not state the project goal.",
            "简历未写明这项工作的项目目标",
        ),
        "action": (
            "The resume does not state what you personally did.",
            "简历未写明你在这项工作中具体做了什么",
        ),
        "result": (
            "The resume does not state the result of this work.",
            "简历未写明这项工作的具体结果",
        ),
    }
    english_phrase, chinese_phrase = phrases.get(key, (key, key))
    return english_phrase if english else chinese_phrase


def expand_bare_missing_label(text: str, locale: str = "zh-CN") -> str:
    """短标签改成说明简历没写什么的短句。已经是完整说法的保持原样。"""
    value = (text or "").strip().rstrip("。.")
    if not value:
        return ""
    english = _english(locale)
    labels = {
        "结果": "简历未写明这项工作的具体结果",
        "量化指标": "简历未写明这项工作的量化指标",
        "量化结果": "简历未写明这项工作的量化结果",
        "应用场景": "简历未写明这项工作的应用场景",
        "项目背景": "简历未写明这项工作的项目背景",
        "项目目标": "简历未写明这项工作的项目目标",
        "你具体做了什么": "简历未写明你在这项工作中具体做了什么",
        "result": "The resume does not state the result of this work.",
        "the result": "The resume does not state the result of this work.",
        "quantified result": "The resume does not state a quantified result for this work.",
        "quantified results": "The resume does not state a quantified result for this work.",
        "context": "The resume does not state the context of this work.",
        "background": "The resume does not state the background of this work.",
        "the project background": "The resume does not state the project background.",
        "the project goal": "The resume does not state the project goal.",
        "what you personally did": "The resume does not state what you personally did.",
    }
    mapped = labels.get(value) or labels.get(value.lower())
    if not mapped:
        return text.strip()
    if english and re.search(r"[\u4e00-\u9fff]", mapped):
        # 英文回复里的中文短标签，改成英文短句
        chinese_to_english = {
            "结果": "The resume does not state the result of this work.",
            "量化指标": "The resume does not state a quantified result for this work.",
            "量化结果": "The resume does not state a quantified result for this work.",
            "应用场景": "The resume does not state the context of this work.",
            "项目背景": "The resume does not state the project background.",
            "项目目标": "The resume does not state the project goal.",
            "你具体做了什么": "The resume does not state what you personally did.",
        }
        return chinese_to_english.get(value, mapped)
    if not english and not re.search(r"[\u4e00-\u9fff]", mapped):
        english_to_chinese = {
            "result": "简历未写明这项工作的具体结果",
            "the result": "简历未写明这项工作的具体结果",
            "quantified result": "简历未写明这项工作的量化结果",
            "quantified results": "简历未写明这项工作的量化结果",
            "context": "简历未写明这项工作的应用场景",
            "background": "简历未写明这项工作的项目背景",
            "the project background": "简历未写明这项工作的项目背景",
            "the project goal": "简历未写明这项工作的项目目标",
            "what you personally did": "简历未写明你在这项工作中具体做了什么",
        }
        return english_to_chinese.get(value.lower(), mapped)
    return mapped


def missing_already_covers(missing, key: str) -> bool:
    blob = " ".join(str(item) for item in (missing or []))
    hints = {
        "situation": ("背景", "情境", "background", "situation"),
        "task": ("目标", "任务", "goal", "task"),
        "action": ("动作", "负责", "做了", "action", "did"),
        "result": ("结果", "成果", "result"),
    }
    return any(hint in blob.lower() or hint in blob for hint in hints.get(key, ()))


def tidy_rewrite_missing(missing, locale: str = "zh-CN") -> list:
    """去掉 missing 里的内部字段名，换成可读说明。"""
    cleaned = []
    for item in missing or []:
        text = str(item).strip()
        text = re.sub(r"[（(]\s*situation\s*/\s*task\s*[）)]", "", text, flags=re.I)
        text = re.sub(r"[（(]\s*(situation|task|action|result)\s*[）)]", "", text, flags=re.I)
        if text.lower() in {"situation", "task", "action", "result"}:
            text = rewrite_missing_phrase(text.lower(), locale)
        text = re.sub(r"\s+", " ", text).strip(" ,，、")
        parts = [part.strip() for part in re.split(r"[,，、]", text) if part.strip()]
        if len(parts) > 1 and all(
            expand_bare_missing_label(part, locale) != part for part in parts
        ):
            for part in parts:
                sentence = expand_bare_missing_label(part, locale)
                if sentence and sentence not in cleaned:
                    cleaned.append(sentence)
            continue
        text = expand_bare_missing_label(text, locale)
        if text and text not in cleaned:
            cleaned.append(text)
    return cleaned


def apply_resume_rewrite(raw: str, resume_text: str, locale: str = "zh-CN") -> list:
    """核对改写条目。原文没有的数字或结果丢掉，不编造。"""
    resume = resume_text or ""
    if not resume.strip():
        return []
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip()).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    rows = data.get("bullets") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    english = _english(locale)
    kept = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        bullet = str(row.get("bullet") or "").strip()
        source = str(row.get("source_phrase") or "").strip()
        if not bullet or not _quote_supported(source, resume):
            continue
        if english and re.search(r"[\u4e00-\u9fff]", bullet):
            continue
        if not english and not re.search(r"[\u4e00-\u9fff]", bullet):
            continue
        invented = False
        for number in re.findall(r"\d+(?:\.\d+)?", bullet):
            if number not in resume:
                invented = True
                break
        if invented:
            continue
        missing = tidy_rewrite_missing(row.get("missing") or [], locale)
        parts = {}
        for key in ("situation", "task", "action", "result"):
            value = str(row.get(key) or "").strip()
            if value and value not in resume and not _quote_supported(value, resume):
                phrase = rewrite_missing_phrase(key, locale)
                if phrase not in missing and not missing_already_covers(missing, key):
                    missing.append(phrase)
                value = ""
            parts[key] = value
        if parts["result"] and parts["result"] not in resume and not _quote_supported(parts["result"], resume):
            parts["result"] = ""
            phrase = rewrite_missing_phrase("result", locale)
            if phrase not in missing and not missing_already_covers(missing, "result"):
                missing.append(phrase)
        kept.append({
            "bullet": bullet,
            "source_phrase": source,
            "situation": parts["situation"],
            "task": parts["task"],
            "action": parts["action"],
            "result": parts["result"],
            "missing": missing,
        })
    return kept[:8]
