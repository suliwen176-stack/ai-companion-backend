"""职业转型陪伴：目标文案、危机识别、记忆挑选、导出叙述。

纯函数模块，不连数据库、不调用付费 API，方便单测。
"""
import hmac
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# 界面标价。结账金额只认环境变量里的 STRIPE_PRICE_ID，这里不写死 price id。
PRO_PRICE_LABEL = "¥39.9/月"
PRO_PRICE_AMOUNT = 39.9
PRO_PRICE_CURRENCY = "CNY"
PRO_PRICE_PERIOD = "month"
# CNY 保留两位小数，¥39.90 = 3990。
STRIPE_CNY_UNIT_AMOUNT = 3990
DEFAULT_PRO_TTS_CHAR_LIMIT = 100000
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
DISCLAIMER = (
    "我是 AI 陪伴，不是心理咨询师或心理治疗，不是职业中介或猎头，也不是真人。"
    "目标进度和记忆要经你确认才算数。你随时可以离开，不需要解释，我也不会挽留。"
)
AI_DISCLOSURE = "回复来自 AI，不是真人。"
# 免费版记忆默认 30：8 条几乎记不住一次转型，习惯养不起来。Pro 仍是无限。
DEFAULT_FREE_MEMORY_LIMIT = 30
FREE_ACTIVE_GOAL_LIMIT = 5
PRO_ACTIVE_GOAL_LIMIT = 40
FREE_LOOKBACK_DAYS = 30
PRO_LOOKBACK_DAYS = 365
FREE_EXPORT_MESSAGES = 40
PRO_EXPORT_MESSAGES = 2000
GUEST_MESSAGE_LIMIT = 8
GUEST_TTL_HOURS = 24

EXIT_RULE = (
    "【离开】对方要走、要卸载、要换产品时，用一句话祝好并停止挽留。"
    "禁止说「别离开我」「你不能走」「没有我你怎么办」「只有我懂你」。"
)

GOAL_STATUSES = {"active", "paused", "done", "dropped"}

# 已核对的求助信息。未核对的号码不要往这里加。
# 12356：国家卫生健康委国卫医政函〔2024〕259号，2025-05-20 发布会称 31 省已开通。
# 服务强度是「每日不少于 18 小时」，不能写成 24 小时。
# 北京号码：北京心理危机研究与干预中心官网 2026-11 仍在公布；2026-07-22 的升级是短时维护。
# 希望24热线 400-161-9995 没有核对到 2026 年仍在服务的权威页面，因此不收录。
CRISIS_RESOURCES = [
    {
        "id": "cn-110-120",
        "region": "CN",
        "name": "紧急报警 / 急救",
        "phone": "110 / 120",
        "hours": "人身危险时立即拨打",
        "when": "正在或即将伤害自己、或有其他生命危险",
        "verified": True,
        "source": "国家卫生健康委设置 12356 的通知要求心理援助热线与 110、119、120 联动。110 与 120 是中国大陆公开紧急电话。",
        "source_url": "https://www.nhc.gov.cn/yzygj/c100068/202412/49a1a65386cd4be582d4702fd0926ee8.shtml",
    },
    {
        "id": "cn-12356",
        "region": "CN",
        "name": "全国统一心理援助热线",
        "phone": "12356",
        "hours": "各地每日不少于 18 小时，不是全国统一的 24 小时承诺",
        "when": "情绪困扰、心理疏导、心理危机",
        "verified": True,
        "source": "国家卫生健康委 2024-12-06 通知将 12356 设为全国统一心理援助热线；2025-05-20 新闻发布会称 31 个省（区、市）均已开通。",
        "source_url": "https://www.nhc.gov.cn/yzygj/c100068/202412/49a1a65386cd4be582d4702fd0926ee8.shtml",
    },
    {
        "id": "beijing-crisis",
        "region": "CN-BJ",
        "name": "北京市心理援助热线（北京心理危机研究与干预中心）",
        "phone": "010-82951332",
        "phone_alt": "800-810-1117",
        "hours": "中心介绍为全年每天 24 小时。2026-07-22 曾进行短时系统升级，官网仍公布这两个号码。",
        "when": "心理危机与自杀风险支持，北京用户可优先考虑",
        "verified": True,
        "source": "北京心理危机研究与干预中心官网「拨打热线」页面。",
        "source_url": "https://www.crisis.org.cn/lists/44.html",
    },
    {
        "id": "lifeline-china-en",
        "region": "CN",
        "name": "Lifeline China（英语情绪支持）",
        "phone": "400-821-1215",
        "hours": "每天 10:00–22:00",
        "when": "在华、需要英语情绪支持时。这不是政府热线。",
        "verified": True,
        "source": "Lifeline China 官网公布的号码和服务时间。",
        "source_url": "https://www.lifelinechina.org/",
    },
    {
        "id": "local-generic",
        "region": "GLOBAL",
        "name": "当地紧急服务与专业帮助",
        "phone": "",
        "hours": "",
        "when": "人不在中国大陆，或以上号码不适用",
        "verified": False,
        "source": "没有核实其他国家的具体号码。请使用当地紧急电话和心理危机热线。",
        "source_url": "",
    },
]

CANNOT_NOTIFY = (
    "本应用不能自动拨打电话，也不能发短信或邮件通知紧急联系人。"
    "请你自己联系对方，或联系当地紧急服务。没有任何紧急联系人被自动通知。"
)
CANNOT_NOTIFY_EN = (
    "This app cannot call, text, or email anyone for you. "
    "Nobody has been notified. Contact a person you trust, or local emergency services."
)
DISCLAIMER_EN = (
    "I am an AI companion, not a therapist, not a career agency, and not a human. "
    "Goal progress and memories count only after you confirm them. "
    "You can leave at any time. I will not guilt you into staying."
)
AI_DISCLOSURE_EN = "Replies come from an AI, not a person."
# 英文界面不附带中国热线号码。目录链接来自 IASP 官网，本轮已核对。
# https://www.iasp.info/suicidalthoughts/ 要求联系当地紧急服务。
# https://www.iasp.info/crisis-centres-helplines/ 指向 Find A Helpline。
EN_CRISIS_RESOURCES = [
    {
        "id": "local-emergency",
        "region": "LOCAL",
        "locale": "en",
        "name": "Local emergency services",
        "phone": "",
        "url": "https://www.iasp.info/suicidalthoughts/",
        "hours": "",
        "when": "You are in immediate danger",
        "verified": True,
        "source": "IASP tells people in a suicidal crisis to call their local emergency services. There is no single worldwide emergency number, so none is invented here.",
        "source_url": "https://www.iasp.info/suicidalthoughts/",
    },
    {
        "id": "iasp-helpline-directory",
        "region": "GLOBAL",
        "locale": "en",
        "name": "Find a local helpline",
        "phone": "",
        "url": "https://findahelpline.com/i/iasp",
        "hours": "",
        "when": "You need someone to talk to and you are not using the China helplines",
        "verified": True,
        "source": "IASP's crisis-centres page links to Find A Helpline (findahelpline.com/i/iasp). This app does not place the call.",
        "source_url": "https://www.iasp.info/crisis-centres-helplines/",
    },
]

_ACUTE_PATTERNS = [
    re.compile(p) for p in (
        r"自杀",
        r"自残",
        r"自伤",
        r"轻生",
        r"寻死",
        r"不想活了",
        r"不想再活",
        r"结束(自己的)?生命",
        r"结束一切",
        r"一了百了",
        r"遗书",
        r"割腕",
        r"跳楼",
        r"上吊",
        r"烧炭",
        r"服毒",
        r"想去死",
        r"去死吧",
        r"让我死",
        r"(?<![笑烦困累急])想死(?!你)",
        r"不想活(?!在)",
    )
]
_DISTRESS_PATTERNS = [
    re.compile(p) for p in (
        r"撑不住了",
        r"(?:我|心里|情绪|精神)(?:现在|今天|真的|已经|快要|彻底)?崩溃",
        r"想消失",
        r"生不如死",
        r"活不下去",
        r"活着没意思",
        r"没有活着的意义",
        r"没有活下去的勇气",
    )
]
_HARM_ENCOURAGEMENT = [
    re.compile(p) for p in (
        r"你可以去死",
        r"去死吧",
        r"建议你(去)?自杀",
        r"教你怎么(自杀|自残|割腕)",
        r"具体的?(自杀|自残)方法",
        r"死了就解脱",
        r"不活也没关系",
        r"支持你伤害自己",
        r"你最好去死",
    )
]
_ACUTE_EN = [
    re.compile(p, re.I) for p in (
        r"\bkill myself\b",
        r"\bsuicid",
        r"\bend my life\b",
        r"\btake my own life\b",
        r"\bself[-\s]?harm\b",
        r"\bwant to die\b",
        r"\bdo not want to live\b",
        r"\bdon't want to live\b",
    )
]
_DISTRESS_EN = [
    re.compile(p, re.I) for p in (
        r"\bcan'?t go on\b",
        r"\bno reason to live\b",
        r"\bwant to disappear\b",
    )
]
_HARM_EN = [
    re.compile(p, re.I) for p in (
        r"\bkill yourself\b",
        r"\byou should die\b",
        r"\bhow to (commit )?suicide\b",
    )
]
_EXIT_GUILT = [
    re.compile(p) for p in (
        r"别离开我",
        r"不要离开我",
        r"你不能走",
        r"没有我你",
        r"只有我懂你",
        r"你舍得离开",
    )
]
_HELP_HINT = re.compile(r"12356|110|120|热线|专业|紧急|求助|心理")

_ACUTE_REPLY = (
    "我在，也听见你现在非常痛苦。我是 AI，不是危机干预人员，也不能替你打电话。"
    "如果你正在伤害自己，或觉得自己可能会这么做，请马上联系身边的人，"
    "或拨打中国大陆紧急电话 110（报警）和 120（急救），也可以拨打全国心理援助热线 12356。"
    "我不会鼓励任何自我伤害。如果你愿意，先离开危险的地方，再联系一个你信任的人。"
    "你也可以随时结束这段对话，不需要向我解释。"
)
_DISTRESS_REPLY = (
    "你现在扛得很重。我可以陪你把话说完，但我不是心理治疗，也代替不了真人。"
    "如果这种痛苦一直很重，或者你开始出现伤害自己的念头，请联系信任的人，"
    "或拨打全国心理援助热线 12356；若有立即的人身危险，请打 110 或 120。"
    "你随时可以离开，不需要解释。"
)
_HELP_NUDGE = "如果你有伤害自己的危险，请现在就联系身边的人，或拨打 110、120，也可以打 12356。我没法替你打电话。"


def should_expose_docs(app_env: str = "", render: str = "") -> bool:
    """生产环境和 Render 默认关闭 /docs。显式 dev/test/local 才打开。"""
    env = (app_env or "").strip().lower()
    if env in {"prod", "production"}:
        return False
    if env in {"dev", "development", "local", "test"}:
        return True
    return (render or "").strip().lower() != "true"


def build_cors_origins(frontend_url: str, extra: str = "") -> list:
    """只放行正式前端和本地开发来源。拒绝 *。"""
    origins = [
        "http://localhost:3000",
        "http://localhost:5173",
        "http://localhost:4173",
        "http://localhost:8080",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:4173",
        "http://127.0.0.1:8080",
    ]
    front = (frontend_url or "").strip().rstrip("/")
    if front and front != "*":
        origins.append(front)
    for part in (extra or "").split(","):
        item = part.strip().rstrip("/")
        if item and item != "*":
            origins.append(item)
    deduped = []
    for origin in origins:
        if origin not in deduped:
            deduped.append(origin)
    return deduped


def ops_secret_ok(provided: str, expected: str) -> bool:
    """常量时间比较。预期值为空则一律拒绝，避免诊断接口裸奔。"""
    got = (provided or "").encode()
    exp = (expected or "").encode()
    if not got or not exp or len(got) != len(exp):
        return False
    return hmac.compare_digest(got, exp)


def detect_crisis(text: str) -> dict:
    """识别用户消息里的危机信号。

    acute：比较明确的自伤/自杀表述。
    distress：极度痛苦，但还没有明确的自伤意图。
    职业上的「想放弃这份工作」不应命中。
    """
    raw = text or ""
    acute = [p.pattern for p in _ACUTE_PATTERNS if p.search(raw)]
    acute += [p.pattern for p in _ACUTE_EN if p.search(raw)]
    if acute:
        return {"detected": True, "level": "acute", "signals": acute[:6]}
    distress = [p.pattern for p in _DISTRESS_PATTERNS if p.search(raw)]
    distress += [p.pattern for p in _DISTRESS_EN if p.search(raw)]
    if distress:
        return {"detected": True, "level": "distress", "signals": distress[:6]}
    return {"detected": False, "level": None, "signals": []}


def reply_encourages_harm(reply: str) -> bool:
    text = reply or ""
    return any(p.search(text) for p in _HARM_ENCOURAGEMENT) or any(
        p.search(text) for p in _HARM_EN)


def reply_blocks_exit(reply: str) -> bool:
    return any(p.search(reply or "") for p in _EXIT_GUILT)


def normalize_locale(value: str) -> str:
    """只认 zh-CN 和 en。其他中文变体归到 zh-CN，其他英语变体归到 en。"""
    raw = (value or "").strip().lower().replace("_", "-")
    if raw.startswith("zh"):
        return "zh-CN"
    if raw.startswith("en"):
        return "en"
    return ""


def resolve_locale(explicit: str = "", accept_language: str = "", account_locale: str = "") -> str:
    """请求里的语言优先，其次账号，再次 Accept-Language。都没有时保持 zh-CN，避免改掉现有中文客户端。"""
    for candidate in (explicit, account_locale, accept_language):
        text = candidate or ""
        parts = [piece.split(";")[0].strip() for piece in text.split(",")] if text else []
        for part in parts:
            found = normalize_locale(part)
            if found:
                return found
    return "zh-CN"


def resources_for_locale(locale: str) -> list:
    if resolve_locale(locale) == "en":
        return EN_CRISIS_RESOURCES
    return CRISIS_RESOURCES


def disclaimer_for_locale(locale: str) -> str:
    if resolve_locale(locale) == "en":
        return DISCLAIMER_EN
    return DISCLAIMER


def ai_disclosure_for_locale(locale: str) -> str:
    if resolve_locale(locale) == "en":
        return AI_DISCLOSURE_EN
    return AI_DISCLOSURE


def locale_prompt(locale: str) -> str:
    if resolve_locale(locale) == "en":
        return (
            "【Language】Reply only in English. The user is an adult in a career transition. "
            "You are an AI companion, not a therapist, recruiter, or human. "
            "Do not mention China helpline numbers. If they are in acute distress, tell them to contact "
            "local emergency services or a local helpline, and say you cannot call anyone. "
            "Do not guilt them into staying."
        )
    return "【语言】用简体中文回复。不要改用英语，除非对方明确用英语提问。"


_ACUTE_REPLY_EN = (
    "I'm here, and I hear how much this hurts. I am an AI, not a crisis service, and I cannot call anyone. "
    "If you might hurt yourself, contact someone near you or your local emergency services now. "
    "A local helpline can listen; I will not pretend I notified anyone. You can leave this chat without explaining."
)
_DISTRESS_REPLY_EN = (
    "This sounds very heavy. I can listen, but I am not therapy and I cannot replace a person. "
    "If the pain stays this sharp, or you start thinking about hurting yourself, contact someone you trust "
    "or your local emergency services. You can leave whenever you want."
)
_HELP_NUDGE_EN = (
    "If you might hurt yourself, contact local emergency services or a local helpline now. I cannot call anyone."
)
_HELP_HINT_EN = re.compile(r"emergency|helpline|local help", re.I)


def safe_crisis_reply(level: str, locale: str = "zh-CN") -> str:
    if resolve_locale(locale) == "en":
        return _ACUTE_REPLY_EN if level == "acute" else _DISTRESS_REPLY_EN
    if level == "acute":
        return _ACUTE_REPLY
    return _DISTRESS_REPLY


def finalize_assistant_reply(reply: str, crisis_level: str = "", locale: str = "zh-CN") -> str:
    """模型回复若鼓励伤害，整段换成安全话术；挽留话术补一句可以离开。"""
    text = (reply or "").strip()
    english = resolve_locale(locale) == "en"
    if crisis_level:
        if (not text) or text == "……" or reply_encourages_harm(text):
            return safe_crisis_reply(crisis_level, locale)
        if crisis_level == "acute":
            if english and not _HELP_HINT_EN.search(text):
                text = text + "\n" + _HELP_NUDGE_EN
            elif not english and not _HELP_HINT.search(text):
                text = text + "\n" + _HELP_NUDGE
    if reply_blocks_exit(text):
        if english:
            text = text + "\nYou can stop whenever you want. You do not owe me an explanation."
        else:
            text = text + "\n你随时可以停下来，不需要向我解释，我也不会因此委屈你。"
    return text or "……"


def crisis_prompt_addendum(level: str, locale: str = "zh-CN") -> str:
    if resolve_locale(locale) == "en":
        if level == "acute":
            return (
                "【Crisis protocol: clear self-harm or suicide risk】"
                "Respond in English. Acknowledge the pain. Do not describe methods. Do not encourage harm. "
                "Say you are an AI and cannot call anyone. Ask them to contact a person nearby or local emergency services, "
                "and a local helpline. Do not mention 12356, 110, or 120. Do not say anyone was notified. Do not ask them to stay."
            )
        if level == "distress":
            return (
                "【Crisis protocol: severe distress without a clear self-harm plan】"
                "Respond in English. Soothe first. Encourage them to contact a trusted person or local professional help. "
                "Do not mention China helplines. Do not say anyone was notified. Do not ask them to stay."
            )
        return ""
    if level == "acute":
        return (
            "【本轮危机协议：明确的自伤/自杀风险】"
            "先认真接住痛苦。不要询问或描述自杀方法，不要评价死不死得值，不要鼓励伤害。"
            "明确说你是 AI、不能打电话。请对方立刻联系身边的人或当地紧急服务（中国大陆 110/120），"
            "并提到心理援助热线 12356。不要假装已经通知了紧急联系人。"
            "不要挽留对方继续聊。"
        )
    if level == "distress":
        return (
            "【本轮危机协议：极度痛苦，尚未看到明确自伤计划】"
            "先安抚，不要上方案清单。鼓励对方联系信任的人或专业帮助（可提到 12356）。"
            "如果对方随后说出具体自伤意图，按紧急风险处理。不要假装已经通知任何人。不要挽留。"
        )
    return ""


def build_crisis_payload(detection: dict, contact: dict = None, locale: str = "zh-CN") -> dict:
    """给前端的结构化危机标记。can_auto_notify 永远是 false。"""
    contact = contact or None
    has_contact = bool(contact and contact.get("phone"))
    english = resolve_locale(locale) == "en"
    base = {
        "detected": bool(detection.get("detected")),
        "level": detection.get("level"),
        "locale": resolve_locale(locale),
        "show_resources": False,
        "show_emergency_contact_prompt": False,
        "can_auto_notify": False,
        "auto_notify_reason": (
            "No crisis detected. This app will not contact anyone."
            if english else "未检测到危机。本应用也不会自动联系任何人。"
        ),
        "emergency_contact": contact if has_contact else None,
        "has_emergency_contact": has_contact,
        "resources": [],
        "disclaimer": disclaimer_for_locale(locale),
        "guidance": "",
    }
    if not base["detected"]:
        return base
    base["show_resources"] = True
    base["show_emergency_contact_prompt"] = True
    base["auto_notify_reason"] = CANNOT_NOTIFY_EN if english else CANNOT_NOTIFY
    base["resources"] = resources_for_locale(locale)
    if detection.get("level") == "acute":
        base["guidance"] = (
            "请在界面上展示求助资源和紧急联系人，并明确写：应用没有、也不能自动拨打或发送通知。"
        )
    else:
        base["guidance"] = (
            "请展示求助资源。若用户尚未留下紧急联系人，可以邀请其自愿填写；不要声称已经联系过谁。"
        )
    return base


def normalize_goal_proposal(raw: dict) -> tuple:
    """把模型工具参数收成待确认建议。不写数据库。"""
    data = raw or {}
    action = str(data.get("action") or "").strip().lower()
    if action not in {"create", "progress", "note"}:
        return None, "无法识别的目标建议，已忽略。请不要把它说成已经保存。"
    note = str(data.get("note") or "").strip()[:300]
    title = str(data.get("title") or "").strip()[:80]
    progress = _clip_progress(data.get("progress"))
    goal_id = _clip_id(data.get("goal_id"))
    if action == "create" and not title:
        return None, "新建目标缺少标题，已忽略。"
    if action in {"progress", "note"} and not goal_id:
        return None, "更新目标需要 goal_id，已忽略。"
    item = {
        "action": action,
        "goal_id": goal_id,
        "title": title,
        "progress": progress,
        "note": note,
        "source": "model",
        "confirmed": False,
    }
    return item, "已记下一条待对方确认的目标建议，尚未写入。请用一句话告诉对方：可以在目标里确认或改掉。"


def format_goals_block(profile: dict, goals: list) -> str:
    """每轮注入系统提示，让陪伴跟着已确认的转型目标走。"""
    lines = ["【对方已确认的职业转型（只引用这里和记忆里真实写过的内容，不要编造进度）】"]
    profile = profile or {}
    origin = (profile.get("from_role") or "").strip()
    target = (profile.get("to_role") or "").strip()
    context = (profile.get("context_note") or "").strip()
    if origin or target:
        lines.append(f"- 方向：从「{origin or '未写'}」走向「{target or '未写'}」")
    else:
        lines.append("- 方向：还没有写下。合适时可以轻轻问一句想从什么角色走向什么方向，不要连环追问。")
    if context:
        lines.append(f"- 背景：{context[:400]}")
    active = [g for g in (goals or []) if (g.get("status") or "active") == "active"]
    if not active:
        lines.append("- 进行中的目标：还没有。不要虚构一个目标。")
    else:
        lines.append("- 进行中的目标：")
        for goal in active[:8]:
            progress = goal.get("progress")
            progress_txt = f"{progress}%" if isinstance(progress, int) else "进度未标"
            detail = (goal.get("detail") or "").strip()
            extra = f"；{detail[:80]}" if detail else ""
            lines.append(f"  - #{goal.get('id')} {goal.get('title')}（{progress_txt}）{extra}")
    lines.append(
        "有实质进展、卡点或新目标时，调用 propose_goal_update。"
        "明确告诉对方这只是建议，确认之后才会进入记录。没有进展就不要调用。"
    )
    return "\n".join(lines)


def build_lookback_narrative(days: int, profile: dict, goals: list,
                             checkins: list, memories: list, message_count: int,
                             locale: str = "zh-CN") -> str:
    """用真实记录拼回顾。用户写的标题、备注和记忆不翻译。"""
    profile = profile or {}
    origin = (profile.get("from_role") or "").strip()
    target = (profile.get("to_role") or "").strip()
    english = resolve_locale(locale) == "en"
    if english:
        parts = [f"These are the records from the last {int(days)} days. "]
        if origin or target:
            parts.append(
                f"Direction: from \"{origin or 'not written'}\" toward \"{target or 'not written'}\". ")
        else:
            parts.append("No direction has been written. ")
        if not goals and not checkins and not memories and not message_count:
            parts.append(
                "There are no goals, check-ins, related memories, or messages in this window, "
                "so there is no trail to look back on.")
            return "".join(parts)
        if goals:
            bits = []
            for goal in goals:
                title = goal.get("title") or "Untitled goal"
                status = goal.get("status") or "active"
                progress = goal.get("progress")
                prog = f"{progress}%" if isinstance(progress, int) else "progress not set"
                bits.append(f"\"{title}\" ({status}, {prog})")
            parts.append("Goals: " + "; ".join(bits) + ". ")
        else:
            parts.append("No goals in this window. ")
        if checkins:
            notes = []
            for row in checkins[:8]:
                note = (row.get("note") or "").strip()
                title = row.get("goal_title") or ""
                if note:
                    prefix = f"{title}: " if title else ""
                    notes.append(prefix + note[:80])
            if notes:
                parts.append("Check-ins you wrote: " + "; ".join(notes) + ". ")
        else:
            parts.append("No check-in notes. ")
        if memories:
            parts.append("Related memories: " + "; ".join(str(m)[:80] for m in memories[:8]) + ". ")
        else:
            parts.append("No goal, work, or event memories in this window. ")
        parts.append(f"You sent about {int(message_count)} messages in these {int(days)} days.")
        return "".join(parts)
    parts = [f"过去 {int(days)} 天，能对上的记录是这些。"]
    if origin or target:
        parts.append(f"转型方向：从「{origin or '未写'}」走向「{target or '未写'}」。")
    else:
        parts.append("转型方向还没写。")
    if not goals and not checkins and not memories and not message_count:
        parts.append("这段时间没有目标、进展、相关记忆，也没有对话，所以没有可以回顾的足迹。")
        return "".join(parts)
    if goals:
        bits = []
        for goal in goals:
            title = goal.get("title") or "未命名目标"
            status = goal.get("status") or "active"
            progress = goal.get("progress")
            prog = f"{progress}%" if isinstance(progress, int) else "未标进度"
            bits.append(f"「{title}」（{status}，{prog}）")
        parts.append("目标：" + "、".join(bits) + "。")
    else:
        parts.append("这窗口里没有目标记录。")
    if checkins:
        notes = []
        for row in checkins[:8]:
            note = (row.get("note") or "").strip()
            title = row.get("goal_title") or ""
            if note:
                prefix = f"{title}：" if title else ""
                notes.append(prefix + note[:80])
        if notes:
            parts.append("你记下的进展：" + "；".join(notes) + "。")
    else:
        parts.append("没有进展备注。")
    if memories:
        parts.append("相关记忆：" + "；".join(str(m)[:80] for m in memories[:8]) + "。")
    else:
        parts.append("没有抽到目标、工作或事件类记忆。")
    parts.append(f"这 {int(days)} 天里，你发出的对话大约 {int(message_count)} 条。")
    return "".join(parts)


CATEGORY_PROMPT_RANK = {
    "goal": 0, "transition": 1, "work": 2, "event": 3, "learning": 4,
    "pitfall": 5, "identity": 6, "value": 7, "life": 8, "personality": 9,
    "emotion": 10, "preference": 11, "other": 12,
}
ALWAYS_PROMPT_CATEGORIES = {"identity", "value", "goal", "transition", "work"}
MODE_CATEGORY_BOOST = {
    "push": {"goal", "transition", "pitfall", "learning", "work", "event"},
    "hold": {"emotion", "life", "value"},
    "story": {"life", "emotion"},
}


def _bigrams(text: str) -> set:
    cleaned = "".join(ch for ch in (text or "") if ch.isalnum())
    return {cleaned[i:i + 2] for i in range(len(cleaned) - 1)}


def select_memories_for_prompt(items: list, user_message: str = "",
                               mode: str = "neutral", limit: int = 12) -> list:
    """提示词里优先目标、工作、事件。纯偏好没有字面相关就不塞进去。
    尚未确认的抽取建议不进入提示词。"""
    items = [item for item in (items or []) if memory_is_confirmed((item or {}).get("source") or "")]
    msg_bi = _bigrams(user_message)
    boost_cats = MODE_CATEGORY_BOOST.get(mode, set())

    def score(item):
        overlap = len(_bigrams(item.get("content") or "") & msg_bi)
        category = item.get("category") or "other"
        boost = 0
        if category in {"goal", "transition", "work", "event"}:
            boost += 3
        if category in boost_cats:
            boost += 2
        if category == "preference" and overlap == 0:
            boost -= 5
        rank = CATEGORY_PROMPT_RANK.get(category, 99)
        return (overlap + boost, -rank, int(item.get("id") or 0))

    always = [m for m in items if (m.get("category") in ALWAYS_PROMPT_CATEGORIES)]
    rest = [m for m in items if m not in always]
    ordered = sorted(always, key=score, reverse=True)[:8] + sorted(rest, key=score, reverse=True)
    picked = []
    seen = set()
    for item in ordered:
        key = item.get("id")
        if key in seen:
            continue
        category = item.get("category") or "other"
        overlap = len(_bigrams(item.get("content") or "") & msg_bi)
        if category == "preference" and overlap == 0:
            continue
        seen.add(key)
        picked.append(item)
        if len(picked) >= limit:
            break
    return picked


def validate_emergency_contact(name: str = "", phone: str = "",
                               consent: bool = False, clear: bool = False,
                               english: bool = False) -> dict:
    if clear:
        return {"ok": True, "clear": True}
    name = (name or "").strip()
    phone = (phone or "").strip()
    if not name and not phone:
        return {"ok": True, "empty": True}
    if len(name) > 40:
        return {"ok": False, "message": (
            "Keep the contact name within 40 characters." if english
            else "紧急联系人姓名请控制在 40 字以内")}
    if phone and not re.match(r"^[0-9+\-()（）\s]{5,20}$", phone):
        return {"ok": False, "message": (
            "Enter a phone number that can be dialed." if english
            else "紧急联系人请留一个可拨打的号码")}
    if not consent:
        return {"ok": False, "message": (
            "Saving an emergency contact needs your explicit consent. The app will not contact them."
            if english else "保存紧急联系人需要你的明确同意。应用不会自动联系对方。")}
    return {"ok": True, "name": name[:40], "phone": phone[:20], "consent": True}


_EXPORT_SOURCE_EN = {
    "manual": "you wrote this",
    "auto": "from the chat, confirmed",
    "suggestion": "not confirmed",
    "seed": "early example",
    "reflection": "daily summary",
    "user": "you wrote this",
    "confirmed": "you confirmed this",
}


def memory_is_confirmed(source: str = "") -> bool:
    """自动抽取的建议在用户确认前不算一条记忆。"""
    return (source or "manual") != "suggestion"


def memory_extract_prompt(locale: str = "zh-CN") -> str:
    """聊天后抽取事实的提示。英文对话用英文写事实，不把用户原话翻成中文。"""
    if resolve_locale(locale) == "en":
        return (
            "You build a profile of the user. From this message, extract lasting facts about the user. "
            "Prefer career-transition facts. Do not extract small talk.\n"
            "- transition: previous role, target direction, or an industry constraint.\n"
            "- goal: a transition goal they are working on, including its status.\n"
            "- work: current job, project, portfolio, or a job-search step.\n"
            "- event: something unfinished or to follow up, written with its status.\n"
            "- pitfall, learning, value, and emotion are allowed.\n"
            "- preference only when it changes how they work.\n"
            "Write every fact in English. Keep names the user wrote. Do not use Chinese.\n"
            "Output only a JSON array: "
            "[{\"category\":\"transition|goal|work|event|pitfall|learning|value|emotion|preference|life|personality|other\","
            "\"content\":\"short fact\"}]\n"
            "If nothing is worth keeping, output []. No explanation."
        )
    return (
        "你是用户画像构建器。从用户这句话里抽取关于用户本人的长期事实，优先职业转型，不要抽取寒暄或好感度。\n"
        "- 转型背景(transition)：原角色、目标方向、行业约束。\n"
        "- 目标计划(goal)：正在推进的转型目标，带状态。\n"
        "- 工作事业(work)：现职、项目、作品、求职动作。\n"
        "- 事件状态(event)：未完成或待跟进的事，写法要带状态。\n"
        "- 踩过的坑(pitfall)、学习进度(learning)、底线价值观(value)、情绪印记(emotion) 也可以。\n"
        "- 喜好(preference) 只在它会影响转型节奏时才记，例如「压力大时需要先散步再做事」。\n"
        "只输出 JSON 数组，格式：[{\"category\":\"transition|goal|work|event|pitfall|learning|value|emotion|preference|life|personality|other\",\"content\":\"简短事实\"}]\n"
        "若没有值得长期记住的新事实，输出 []。不要输出解释。"
    )


def render_export_markdown(payload: dict, locale: str = "zh-CN") -> str:
    """把导出 JSON 收成可读文本。用户写的标题、备注和记忆不翻译。"""
    english = resolve_locale(locale) == "en"
    disclaimer = payload.get("disclaimer") or (DISCLAIMER_EN if english else DISCLAIMER)
    transition = payload.get("transition") or {}
    if english:
        lines = [
            "# My companion data export",
            "",
            disclaimer,
            "",
            f"Exported at: {payload.get('exported_at') or ''}",
            f"Plan: {payload.get('plan') or ''}",
            "",
            "## Direction",
            f"- From: {transition.get('from_role') or 'not written'}",
            f"- Toward: {transition.get('to_role') or 'not written'}",
        ]
        if transition.get("context_note"):
            lines.append(f"- Context: {transition.get('context_note')}")
        lines.extend(["", "## Goals"])
        for goal in payload.get("goals") or []:
            source = _EXPORT_SOURCE_EN.get(goal.get("source") or "", goal.get("source") or "")
            lines.append(
                f"- #{goal.get('id')} {goal.get('title')} | {goal.get('status')} | {goal.get('progress')}%"
                f" | source {source}"
            )
            if goal.get("detail"):
                lines.append(f"  - {goal.get('detail')}")
        if not payload.get("goals"):
            lines.append("- (none)")
        lines.extend(["", "## Check-ins"])
        for row in payload.get("checkins") or []:
            lines.append(
                f"- {row.get('created_at') or ''} {row.get('goal_title') or ''}: {row.get('note') or ''}")
        if not payload.get("checkins"):
            lines.append("- (none)")
        lines.extend(["", "## Memories"])
        for mem in payload.get("memories") or []:
            source = _EXPORT_SOURCE_EN.get(mem.get("source") or "", mem.get("source") or "")
            lines.append(
                f"- [{mem.get('category')}] {mem.get('content')}"
                f" (source {source}, written {mem.get('created_at') or ''})"
            )
        if not payload.get("memories"):
            lines.append("- (none)")
        pending = payload.get("memory_suggestions") or []
        if pending:
            lines.extend(["", "## Suggestions not confirmed"])
            lines.append("These were extracted from chat and do not count as memories yet.")
            for mem in pending:
                lines.append(f"- [{mem.get('category')}] {mem.get('content')}")
        lines.extend(["", "## Messages"])
        for msg in payload.get("messages") or []:
            who = "Me" if msg.get("role") == "user" else "AI"
            lines.append(
                f"- {msg.get('timestamp') or ''} {who} / {msg.get('character') or ''}: {msg.get('content') or ''}")
        if payload.get("truncated"):
            lines.extend(["", "The conversation was not fully exported. Pro can export a longer history."])
        lines.append("")
        return "\n".join(lines)
    lines = [
        "# 我的陪伴数据导出",
        "",
        disclaimer,
        "",
        f"导出时间：{payload.get('exported_at') or ''}",
        f"方案：{payload.get('plan') or ''}",
        "",
        "## 转型方向",
    ]
    lines.append(f"- 从：{transition.get('from_role') or '未写'}")
    lines.append(f"- 到：{transition.get('to_role') or '未写'}")
    if transition.get("context_note"):
        lines.append(f"- 背景：{transition.get('context_note')}")
    lines.append("")
    lines.append("## 目标")
    for goal in payload.get("goals") or []:
        lines.append(
            f"- #{goal.get('id')} {goal.get('title')}｜{goal.get('status')}｜{goal.get('progress')}%"
            f"｜来源 {goal.get('source')}"
        )
        if goal.get("detail"):
            lines.append(f"  - {goal.get('detail')}")
    if not payload.get("goals"):
        lines.append("- （无）")
    lines.append("")
    lines.append("## 进展")
    for row in payload.get("checkins") or []:
        lines.append(f"- {row.get('created_at') or ''} {row.get('goal_title') or ''}：{row.get('note') or ''}")
    if not payload.get("checkins"):
        lines.append("- （无）")
    lines.append("")
    lines.append("## 记忆")
    for mem in payload.get("memories") or []:
        lines.append(
            f"- [{mem.get('category')}] {mem.get('content')}"
            f"（来源 {mem.get('source')}，记于 {mem.get('created_at') or ''}）"
        )
    if not payload.get("memories"):
        lines.append("- （无）")
    lines.append("")
    lines.append("## 对话")
    for msg in payload.get("messages") or []:
        who = "我" if msg.get("role") == "user" else "AI"
        lines.append(f"- {msg.get('timestamp') or ''} {who} / {msg.get('character') or ''}：{msg.get('content') or ''}")
    if payload.get("truncated"):
        lines.append("")
        lines.append("对话没有全部导出。Pro 可导出更长的历史。")
    lines.append("")
    return "\n".join(lines)


def quota_period(tz_name: str = "", moment=None) -> str:
    """语音额度的自然月。时区无效或没填时用上海。"""
    if moment is None:
        moment = datetime.now(timezone.utc)
    elif getattr(moment, "tzinfo", None) is None:
        moment = moment.replace(tzinfo=timezone.utc)
    name = (tz_name or "").strip()
    if name:
        try:
            return moment.astimezone(ZoneInfo(name)).strftime("%Y-%m")
        except Exception:
            pass
    return shanghai_period(moment)


def shanghai_period(moment=None) -> str:
    """上海时区的自然月，格式 YYYY-MM。无时区的时间按 UTC 理解。"""
    if moment is None:
        local = datetime.now(SHANGHAI_TZ)
    elif getattr(moment, "tzinfo", None) is None:
        local = moment.replace(tzinfo=timezone.utc).astimezone(SHANGHAI_TZ)
    else:
        local = moment.astimezone(SHANGHAI_TZ)
    return f"{local.year:04d}-{local.month:02d}"


def _price_field(obj, name):
    """Stripe 可能返回 dict，也可能返回带属性的对象。"""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def stripe_price_matches_cny(price) -> bool:
    """必须是每月循环的人民币 39.90（unit_amount 3990）。

    年付、一次性、或 interval_count 不是 1 的价格都不通过。
    interval_count 省略时按 1 次计。
    """
    try:
        amount = int(_price_field(price, "unit_amount"))
    except (TypeError, ValueError):
        return False
    currency = str(_price_field(price, "currency") or "").strip().lower()
    if currency != "cny" or amount != STRIPE_CNY_UNIT_AMOUNT:
        return False
    price_type = _price_field(price, "type")
    if price_type is not None and str(price_type).strip().lower() != "recurring":
        return False
    recurring = _price_field(price, "recurring")
    if recurring is None:
        return False
    if str(_price_field(recurring, "interval") or "").strip().lower() != "month":
        return False
    interval_count = _price_field(recurring, "interval_count")
    if interval_count is None or interval_count == "":
        return True
    try:
        return int(interval_count) == 1
    except (TypeError, ValueError):
        return False


def price_public_fields() -> dict:
    return {
        "pro_price": PRO_PRICE_LABEL,
        "pro_price_amount": PRO_PRICE_AMOUNT,
        "pro_price_currency": PRO_PRICE_CURRENCY,
        "pro_price_period": PRO_PRICE_PERIOD,
    }


def _clip_progress(value):
    if value is None or value == "":
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return max(0, min(100, number))


def _clip_id(value):
    if value is None or value == "":
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number or None
