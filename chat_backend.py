from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel
import os
import asyncio
import threading
import tempfile
import traceback
import base64
import hmac
import edge_tts
import re
import random
import hashlib
import secrets
import requests
import json
import datetime
import time
import urllib.parse
from zoneinfo import ZoneInfo
from typing import Optional
from openai import OpenAI
from dotenv import load_dotenv

from sqlalchemy import UniqueConstraint, create_engine, Column, Integer, String, Text, DateTime, text, func
from sqlalchemy.orm import declarative_base, sessionmaker

from career_coach import (
    address_as_user,
    apply_model_classification,
    apply_model_coaching,
    apply_model_comparison,
    build_career_result,
    career_prompt_block,
    classification_prompt,
    coaching_prompt,
    coaching_wrong_language,
    comparison_prompt,
    career_needs_outside_facts,
    documents_relevant_to_question,
    extract_document_text,
    parse_search_web_output,
    search_sources_for_client,
    sources_contain_salary,
    salary_figures_from_sources,
    open_next_job_question,
    saved_documents_for_question,
    should_compare_saved_documents,
    steer_open_next_job_result,
    uploaded_document_label,
    known_already_names_document,
    drop_bare_document_labels,
    comparison_labels_have_chinese,
    drop_chinese_comparison_labels,
    avoid_repeated_clarifying_question,
    ensure_clarifying_question,
    guard_problem_type,
    resume_rewrite_prompt,
    apply_resume_rewrite,
    format_interview_clear,
    interview_feedback,
    interview_question,
    interview_background_documents,
    interview_question_leaves_requested_role,
    is_career_question,
    join_interview_list,
    lookback_analysis,
    parse_interview_question,
    readable_known_lines,
    tidy_english_review_text,
    user_advice_note,
    user_search_note,
)
from companion_career import (
    ai_disclosure_for_locale,
    CANNOT_NOTIFY,
    CANNOT_NOTIFY_EN,
    CRISIS_RESOURCES,
    DEFAULT_FREE_MEMORY_LIMIT,
    DEFAULT_PRO_TTS_CHAR_LIMIT,
    DISCLAIMER,
    FREE_ACTIVE_GOAL_LIMIT,
    FREE_EXPORT_MESSAGES,
    FREE_LOOKBACK_DAYS,
    GUEST_MESSAGE_LIMIT,
    GUEST_TTL_HOURS,
    GOAL_STATUSES,
    PRO_ACTIVE_GOAL_LIMIT,
    PRO_EXPORT_MESSAGES,
    PRO_LOOKBACK_DAYS,
    PRO_PRICE_AMOUNT,
    PRO_PRICE_CURRENCY,
    PRO_PRICE_LABEL,
    PRO_PRICE_PERIOD,
    STRIPE_CNY_UNIT_AMOUNT,
    EXIT_RULE,
    build_cors_origins,
    build_crisis_payload,
    build_lookback_narrative,
    crisis_prompt_addendum,
    detect_crisis,
    finalize_assistant_reply,
    format_goals_block,
    normalize_goal_proposal,
    ops_secret_ok,
    render_export_markdown,
    disclaimer_for_locale,
    locale_prompt,
    memory_extract_prompt,
    memory_is_confirmed,
    price_public_fields,
    quota_period,
    normalize_locale,
    resolve_locale,
    resources_for_locale,
    select_memories_for_prompt,
    shanghai_period,
    should_expose_docs,
    stripe_price_matches_cny,
    validate_emergency_contact,
)

# Stripe 为可选依赖：未安装或未配置密钥时，支付接口降级但不影响聊天
try:
    import stripe
    STRIPE_SDK_OK = True
except ImportError:
    stripe = None
    STRIPE_SDK_OK = False

load_dotenv()
APP_VERSION = "0.2.0"
# Render 会设置 RENDER=true。生产环境关掉交互式文档，避免把接口面摊在公网。
_DOCS_ON = should_expose_docs(
    os.getenv("APP_ENV") or os.getenv("ENV") or os.getenv("ENVIRONMENT") or "",
    os.getenv("RENDER") or "",
)
app = FastAPI(
    title="AI Companion API",
    version=APP_VERSION,
    docs_url="/docs" if _DOCS_ON else None,
    redoc_url="/redoc" if _DOCS_ON else None,
    openapi_url="/openapi.json" if _DOCS_ON else None,
)

FRONTEND_URL = os.getenv("FRONTEND_URL", "https://ai-companion-ivory-two.vercel.app")
_CORS_ORIGINS = build_cors_origins(FRONTEND_URL, os.getenv("CORS_EXTRA_ORIGINS", ""))
app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

client_chat = OpenAI(api_key=os.getenv("DEEPSEEK_API_KEY"), base_url="https://api.deepseek.com")
AUDIO_DIR = os.getenv("AUDIO_DIR", tempfile.gettempdir())

# ================= 1. 云数据库配置 =================
def _build_engine():
    raw = os.getenv("DATABASE_URL")
    if not raw:
        raise RuntimeError("DATABASE_URL 未配置，请在 Render / .env 的 Environment Variables 中添加")

    url = raw.strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    # SQLAlchemy 2.1 对 postgresql:// 默认寻找 psycopg(3)，这里显式锁定 psycopg2
    is_postgres = url.startswith("postgresql://") or url.startswith("postgresql+")
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg2://" + url[len("postgresql://"):]
        is_postgres = True
    # Supabase 要求 SSL；SQLite 不能追加 sslmode
    if is_postgres and "sslmode=" not in url:
        url += ("&" if "?" in url else "?") + "sslmode=require"
    connect_args = {"connect_timeout": 10} if is_postgres else {}
    if url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
    return create_engine(
        url,
        pool_pre_ping=True,     # 免费实例闲置断连后自动重连
        pool_recycle=300,
        connect_args=connect_args,
    )


engine = None
SessionLocal = None
Base = declarative_base()
DB_READY = False
DB_ERROR = ""


class ChatHistory(Base):
    __tablename__ = "chat_history"
    id = Column(Integer, primary_key=True, index=True)
    character = Column(String, default="girl")
    role = Column(String)
    content = Column(Text)
    timestamp = Column(DateTime, default=datetime.datetime.utcnow)
    affection = Column(Integer, default=50)
    # 数据归属：登录用户的 client_id（u{id}）；旧行为 NULL，仅对未登录时代可见
    client_id = Column(String, index=True)


class UserMemory(Base):
    """结构化长期记忆：AI 记住的关于用户的事实"""
    __tablename__ = "user_memories"
    id = Column(Integer, primary_key=True, index=True)
    category = Column(String, default="preference")
    content = Column(Text, nullable=False)
    source = Column(String, default="manual")   # seed / manual / auto / reflection
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow)
    # 数据归属：登录用户的 client_id；旧行为 NULL（全局示例记忆）
    client_id = Column(String, index=True)


class User(Base):
    """账号：手机号 + 密码。client_id 是该账号所有数据的归属键"""
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    phone = Column(String, unique=True, index=True)  # 邮箱账号可以为空
    email = Column(String, unique=True, index=True)
    locale = Column(String, default="")
    timezone = Column(String, default="")
    password_hash = Column(String)          # pbkdf2$iter$salt$hash
    client_id = Column(String, unique=True, index=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    # 18+：None=老账号未表态，1=已确认，0=明确未满 18（禁止继续使用拟人陪伴）
    adult_confirmed = Column(Integer, nullable=True)
    emergency_name = Column(String, default="")
    emergency_phone = Column(String, default="")
    emergency_consent = Column(Integer, default=0)
    is_guest = Column(Integer, default=0)
    guest_expires_at = Column(DateTime, nullable=True)


class TransitionProfile(Base):
    """职业转型背景：从什么角色走向什么方向。一人一行。"""
    __tablename__ = "transition_profiles"
    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(String, unique=True, index=True)
    from_role = Column(String, default="")
    to_role = Column(String, default="")
    context_note = Column(Text, default="")
    updated_at = Column(DateTime, default=datetime.datetime.utcnow)


class CareerGoal(Base):
    """用户确认过的转型目标。模型建议必须等用户确认后才落库。"""
    __tablename__ = "career_goals"
    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(String, index=True)
    title = Column(String, nullable=False)
    detail = Column(Text, default="")
    status = Column(String, default="active")   # active / paused / done / dropped
    progress = Column(Integer, default=0)
    source = Column(String, default="user")     # user / confirmed
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow)


class CareerDocument(Base):
    """用户上传的简历、职位描述或其他职业材料。只属于这个账号。"""
    __tablename__ = "career_documents"
    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(String, index=True)
    kind = Column(String, default="other")  # resume / jd / other
    filename = Column(String, default="")
    text = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class GoalCheckIn(Base):
    """目标进展备注，构成可回顾的时间线。"""
    __tablename__ = "goal_checkins"
    id = Column(Integer, primary_key=True, index=True)
    goal_id = Column(Integer, index=True)
    client_id = Column(String, index=True)
    note = Column(Text, default="")
    progress = Column(Integer)
    source = Column(String, default="user")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class ProSubscription(Base):
    """Stripe 订阅状态：以浏览器匿名 ID 作为身份标识"""
    __tablename__ = "pro_subscriptions"
    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(String, index=True, unique=True)
    stripe_session_id = Column(String)
    stripe_customer_id = Column(String)
    status = Column(String, default="active")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class EventLog(Base):
    """北极星指标埋点：session_start / message_sent / crisis_flag 等轻量事件"""
    __tablename__ = "event_logs"
    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(String, index=True)
    event = Column(String, index=True)
    meta = Column(String, default="")
    created_at = Column(DateTime, default=datetime.datetime.utcnow, index=True)


class VoiceProfile(Base):
    """声音复刻：client_id → 百炼自定义音色 ID（cosyvoice-v2）"""
    __tablename__ = "voice_profiles"
    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(String, index=True)
    voice_id = Column(String, default="")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class TtsUsage(Base):
    """Pro 的 CosyVoice / SiliconFlow 字数。按上海时区自然月重置，不是滚动 30 天。"""
    __tablename__ = "tts_usage"
    __table_args__ = (
        UniqueConstraint("client_id", "period", name="uq_tts_client_period"),
    )
    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(String, index=True, nullable=False)
    period = Column(String, index=True, nullable=False)
    used_chars = Column(Integer, default=0)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow)


# 不再播种虚构履历（红茶、FastAPI 等）。记忆必须是这个用户自己的事实。
SEED_MEMORIES = []


def seed_memories(client_id: str):
    """保留函数名，避免旧调用点报错。新账号从空白记忆开始。"""
    return None


try:
    engine = _build_engine()
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    # 只创建不存在的表，不会破坏已有的 chat_history
    Base.metadata.create_all(bind=engine)
    # 轻量列迁移：旧表补列；列已存在则跳过
    _COLUMN_PATCHES = (
        ("chat_history", "client_id", "VARCHAR"),
        ("user_memories", "client_id", "VARCHAR"),
        ("user_memories", "updated_at", "TIMESTAMP"),
        ("users", "adult_confirmed", "INTEGER"),
        ("users", "emergency_name", "VARCHAR"),
        ("users", "emergency_phone", "VARCHAR"),
        ("users", "emergency_consent", "INTEGER"),
        ("users", "is_guest", "INTEGER DEFAULT 0"),
        ("users", "guest_expires_at", "TIMESTAMP"),
        ("users", "email", "VARCHAR"),
        ("users", "locale", "VARCHAR"),
        ("users", "timezone", "VARCHAR"),
    )
    with engine.connect() as conn:
        for _table, _col, _typ in _COLUMN_PATCHES:
            try:
                conn.execute(text(
                    f"ALTER TABLE {_table} ADD COLUMN {_col} {_typ}"))
                conn.commit()
                print(f"[startup] 已为 {_table} 补充 {_col} 列", flush=True)
            except Exception:
                conn.rollback()   # 列已存在或其他 benign 情况，忽略
    DB_READY = True
    print(f"[startup] ✅ Supabase 已连接 -> {engine.url.host}/{engine.url.database} "
          f"(driver={engine.url.drivername})", flush=True)
except Exception as e:
    DB_ERROR = f"{type(e).__name__}: {e}"
    print(f"[startup] ❌ 数据库连接失败，聊天记录将无法持久化！\n{DB_ERROR}\n"
          f"{traceback.format_exc()}", flush=True)


# ================= 1.5 账号与登录 =================
PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
TOKEN_TTL = 30 * 86400          # token 有效期 30 天
PBKDF2_ITER = 100_000
# 登录限流（内存级，重启清零）：连续失败 5 次锁定 15 分钟
_LOGIN_ATTEMPTS = {}
LOGIN_MAX_FAILS = 5
LOGIN_LOCK_SECONDS = 900


def _auth_secret() -> bytes:
    """token 签名密钥：优先 AUTH_SECRET 环境变量；未配置时从 DATABASE_URL
    派生稳定值（重启不失效），但建议在 Render 中显式设置 AUTH_SECRET"""
    s = (os.getenv("AUTH_SECRET") or "").strip()
    if not s:
        s = "derived:" + hashlib.sha256(
            (os.getenv("DATABASE_URL") or "local-dev").encode()).hexdigest()
    return s.encode()


def hash_password(pw: str) -> str:
    salt = os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt),
                                 PBKDF2_ITER).hex()
    return f"pbkdf2${PBKDF2_ITER}${salt}${digest}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, it, salt, digest = (stored or "").split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt),
                                   int(it)).hex()
        return hmac.compare_digest(calc, digest)
    except Exception:
        return False


def make_token(user_id: int) -> str:
    payload = {"uid": user_id, "exp": int(time.time()) + TOKEN_TTL}
    body = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    sig = hmac.new(_auth_secret(), body.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{body}.{sig}"


def parse_token(token: str):
    """校验 token，返回 user_id；无效/过期返回 None"""
    try:
        body, sig = (token or "").split(".", 1)
        expect = hmac.new(_auth_secret(), body.encode(), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, expect):
            return None
        pad = "=" * (-len(body) % 4)
        payload = json.loads(base64.urlsafe_b64decode(body + pad))
        if int(payload.get("exp", 0)) < time.time():
            return None
        return int(payload.get("uid", 0)) or None
    except Exception:
        return None


def _as_bool_or_none(value):
    if value is None:
        return None
    return bool(int(value))


def _contact_view(user) -> dict:
    if not user or not user.emergency_consent or not (user.emergency_phone or user.emergency_name):
        return None
    return {
        "name": user.emergency_name or "",
        "phone": user.emergency_phone or "",
        "consent": True,
    }


def _user_payload(user) -> dict:
    """登录态里前端需要的账号字段。不返回密码哈希。"""
    adult = _as_bool_or_none(user.adult_confirmed)
    account_locale = resolve_locale(getattr(user, "locale", "") or "")
    payload = {
        "phone": user.phone if (user.phone and not user.is_guest and PHONE_RE.match(user.phone)) else "",
        "email": (getattr(user, "email", "") or ""),
        "locale": account_locale,
        "timezone": getattr(user, "timezone", "") or "",
        "email_verified": False,
        "email_verification": "not_sent",
        "client_id": user.client_id,
        "adult_confirmed": adult,
        "needs_adult_confirm": adult is None,
        "is_guest": bool(user.is_guest),
        "guest_expires_at": str(user.guest_expires_at) if user.guest_expires_at else None,
        "emergency_contact": _contact_view(user),
        "disclaimer": disclaimer_for_locale(account_locale),
        "ai_disclosure": ai_disclosure_for_locale(account_locale),
    }
    premium = _premium_user(user)
    voice = voice_account_view(
        user.client_id, premium,
        reason="free_plan" if not premium else "ok",
        engine="edge",
        tz=getattr(user, "timezone", "") or "",
    )
    if premium and voice["reason"] != "fallback_error":
        if voice["remaining_chars"] > 0:
            voice["engine"] = "cosyvoice"
            voice["reason"] = "ok"
        else:
            voice["engine"] = "edge"
            voice["reason"] = "quota_exhausted"
    payload["voice"] = voice
    payload.update(price_public_fields())
    return payload


def _delete_client_data(db, client_id: str):
    """删掉某个 client_id 名下的陪伴数据，不删账号行。"""
    if not client_id:
        return {}
    counts = {}
    counts["checkins"] = db.query(GoalCheckIn).filter(GoalCheckIn.client_id == client_id).delete()
    counts["goals"] = db.query(CareerGoal).filter(CareerGoal.client_id == client_id).delete()
    counts["transition"] = db.query(TransitionProfile).filter(
        TransitionProfile.client_id == client_id).delete()
    counts["memories"] = db.query(UserMemory).filter(UserMemory.client_id == client_id).delete()
    counts["messages"] = db.query(ChatHistory).filter(ChatHistory.client_id == client_id).delete()
    counts["documents"] = db.query(CareerDocument).filter(CareerDocument.client_id == client_id).delete()
    counts["voices"] = db.query(VoiceProfile).filter(VoiceProfile.client_id == client_id).delete()
    counts["subscriptions"] = db.query(ProSubscription).filter(
        ProSubscription.client_id == client_id).delete()
    counts["events"] = db.query(EventLog).filter(EventLog.client_id == client_id).delete()
    counts["tts_usage"] = db.query(TtsUsage).filter(TtsUsage.client_id == client_id).delete()
    return counts


def _purge_expired_guests(db):
    """试用过期后清掉数据。失败不影响主流程。"""
    now = datetime.datetime.utcnow()
    try:
        expired = (db.query(User)
                   .filter(User.is_guest == 1, User.guest_expires_at.isnot(None),
                           User.guest_expires_at < now)
                   .all())
        for guest in expired:
            _delete_client_data(db, guest.client_id)
            db.delete(guest)
        if expired:
            db.commit()
    except Exception:
        db.rollback()


def _claim_guest_data(db, new_client_id: str, guest_token: str) -> dict:
    uid = parse_token(guest_token or "")
    if not uid:
        return {"claimed": False, "reason": "invalid_token"}
    guest = db.query(User).filter(User.id == uid, User.is_guest == 1).first()
    if not guest:
        return {"claimed": False, "reason": "not_guest"}
    if guest.guest_expires_at and guest.guest_expires_at < datetime.datetime.utcnow():
        return {"claimed": False, "reason": "expired"}
    old = guest.client_id
    if not old or old == new_client_id:
        return {"claimed": False, "reason": "empty"}
    for model in (UserMemory, ChatHistory, CareerGoal, GoalCheckIn,
                  CareerDocument, VoiceProfile, EventLog):
        db.query(model).filter(model.client_id == old).update(
            {model.client_id: new_client_id}, synchronize_session=False)
    db.query(TransitionProfile).filter(TransitionProfile.client_id == old).update(
        {TransitionProfile.client_id: new_client_id}, synchronize_session=False)
    db.query(ProSubscription).filter(ProSubscription.client_id == old).update(
        {ProSubscription.client_id: new_client_id}, synchronize_session=False)
    db.delete(guest)
    return {"claimed": True}


def require_user(request: Request):
    """从 Authorization: Bearer 头解析当前用户；失败抛 401。

    返回的是已脱离会话的简单对象，避免会话关闭后读字段失败。
    """
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(status_code=401, detail=_copy(
            _viewer_locale(request) == "en", "请先登录", "Please log in."))
    uid = parse_token(auth[7:].strip())
    if not uid or not (DB_READY and SessionLocal):
        raise HTTPException(status_code=401, detail=_copy(
            _viewer_locale(request) == "en",
            "登录已过期，请重新登录", "Your login has expired. Please log in again."))
    db = SessionLocal()
    try:
        _purge_expired_guests(db)
        user = db.query(User).filter(User.id == uid).first()
        if not user:
            raise HTTPException(status_code=401, detail=_copy(
                _viewer_locale(request) == "en",
                "账号不存在或试用已结束",
                "This account does not exist, or the demo has ended."))
        if user.is_guest and user.guest_expires_at and user.guest_expires_at < datetime.datetime.utcnow():
            raise HTTPException(status_code=401, detail=_copy(
                _viewer_locale(request, user) == "en",
                "试用已结束，请注册账号", "The demo has ended. Please register."))
        # 在会话里把字段读出来
        snapshot = {
            "id": user.id,
            "phone": user.phone,
            "email": user.email or "",
            "locale": user.locale or "",
            "timezone": user.timezone or "",
            "password_hash": user.password_hash,
            "client_id": user.client_id,
            "adult_confirmed": user.adult_confirmed,
            "emergency_name": user.emergency_name or "",
            "emergency_phone": user.emergency_phone or "",
            "emergency_consent": int(user.emergency_consent or 0),
            "is_guest": int(user.is_guest or 0),
            "guest_expires_at": user.guest_expires_at,
            "created_at": user.created_at,
        }
        return type("UserView", (), snapshot)()
    finally:
        db.close()


def _login_gate(phone: str):
    """返回剩余锁定秒数（0 = 放行）"""
    rec = _LOGIN_ATTEMPTS.get(phone)
    if rec and rec["locked_until"] > time.time():
        return int(rec["locked_until"] - time.time())
    return 0


def _login_fail(phone: str):
    rec = _LOGIN_ATTEMPTS.setdefault(phone, {"fails": 0, "locked_until": 0})
    rec["fails"] += 1
    if rec["fails"] >= LOGIN_MAX_FAILS:
        rec["locked_until"] = time.time() + LOGIN_LOCK_SECONDS
        rec["fails"] = 0


def _login_ok(phone: str):
    _LOGIN_ATTEMPTS.pop(phone, None)


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AuthRequest(BaseModel):
    phone: Optional[str] = None
    email: Optional[str] = None
    password: str
    # 新注册必须 confirm_adult=true。已有手机号账号仍可登录。
    confirm_adult: Optional[bool] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    emergency_contact_consent: Optional[bool] = None
    guest_token: Optional[str] = None
    locale: Optional[str] = None
    timezone: Optional[str] = None


class ProfileUpdate(BaseModel):
    confirm_adult: Optional[bool] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    emergency_contact_consent: Optional[bool] = None
    clear_emergency_contact: bool = False
    locale: Optional[str] = None
    timezone: Optional[str] = None


class GuestRequest(BaseModel):
    confirm_adult: bool = False
    locale: Optional[str] = None


def _password_error(password: str, english: bool = False) -> str:
    if not password or len(password) < 8:
        return "Password must be at least 8 characters." if english else "密码至少 8 位"
    if len(password) > 64:
        return "Password must be at most 64 characters." if english else "密码最长 64 位"
    return ""


def _validate_phone_password(phone: str, password: str):
    """保留给只传手机号的旧调用。"""
    if not PHONE_RE.match(phone or ""):
        return "请输入正确的 11 位大陆手机号"
    return _password_error(password)


def _clean_timezone(value: str) -> str:
    name = (value or "").strip()
    if not name or len(name) > 64:
        return ""
    try:
        ZoneInfo(name)
    except Exception:
        return ""
    return name


def _store_contact(user, name: str, phone: str, consent: bool, english: bool = False):
    checked = validate_emergency_contact(
        name or "", phone or "", bool(consent), english=english)
    if not checked.get("ok"):
        return checked.get("message") or "紧急联系人没有保存"
    if checked.get("empty"):
        return ""
    user.emergency_name = checked.get("name") or ""
    user.emergency_phone = checked.get("phone") or ""
    user.emergency_consent = 1 if checked.get("consent") else 0
    return ""


_GUEST_IP_HITS = {}


def _guest_ip_limited(ip: str) -> bool:
    now = time.time()
    hits = [t for t in _GUEST_IP_HITS.get(ip, []) if now - t < 3600]
    if len(hits) >= 6:
        _GUEST_IP_HITS[ip] = hits
        return True
    hits.append(now)
    _GUEST_IP_HITS[ip] = hits
    return False


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _auth_locale(req) -> str:
    return resolve_locale(getattr(req, "locale", "") or "")


def _viewer_locale(request: Request = None, user=None, explicit: str = "") -> str:
    """请求语言优先，其次账号，再次 Accept-Language。都没有则 zh-CN。"""
    account = (getattr(user, "locale", "") or "") if user is not None else ""
    header = ""
    if request is not None:
        header = request.headers.get("accept-language", "") or ""
        if not explicit:
            explicit = request.query_params.get("locale", "") or ""
    return resolve_locale(explicit or "", header, account)


def _copy(english: bool, zh: str, en: str) -> str:
    return en if english else zh


def _identity_error(phone: str, email: str, english: bool) -> str:
    if not phone and not email:
        return ("Provide an email or a mainland China mobile number."
                if english else "请提供邮箱，或 11 位大陆手机号。")
    if phone and not PHONE_RE.match(phone):
        return ("That is not an 11-digit mainland China mobile number."
                if english else "请输入正确的 11 位大陆手机号")
    if email and (len(email) > 120 or not EMAIL_RE.match(email)):
        return "Enter a valid email address." if english else "请输入有效的邮箱"
    return ""


@app.post("/api/auth/register")
def auth_register(req: AuthRequest):
    english = _auth_locale(req) == "en"
    phone = (req.phone or "").strip()
    email = (req.email or "").strip().lower()
    err = _identity_error(phone, email, english) or _password_error(req.password, english)
    if err:
        body = {"status": "error", "message": err}
        if email and ("邮箱" in err or err.startswith("Enter a valid")):
            body["code"] = "EMAIL_INVALID"
        return body
    if req.confirm_adult is not True:
        return {"status": "error",
                "code": "MINOR_BLOCKED" if req.confirm_adult is False else "ADULT_CONFIRM_REQUIRED",
                "message": ("You must confirm you are 18 or older."
                            if english else "请确认你已年满 18 周岁。")}
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": "数据库未就绪，请稍后再试" if not english else "Database is not ready."}
    gate_key = email or phone
    gate = _login_gate(gate_key)
    if gate:
        minutes = max(gate // 60, 1)
        return {"status": "error", "message": (
            f"Too many attempts. Try again in {minutes} minutes."
            if english else f"尝试过于频繁，请 {minutes} 分钟后再试")}
    if (req.emergency_contact_name or req.emergency_contact_phone):
        checked = validate_emergency_contact(
            req.emergency_contact_name or "", req.emergency_contact_phone or "",
            bool(req.emergency_contact_consent), english=english)
        if not checked.get("ok"):
            return {"status": "error", "code": "CONTACT_INVALID",
                    "message": checked.get("message")}
    db = SessionLocal()
    try:
        if phone and db.query(User).filter(User.phone == phone).first():
            return {"status": "error", "code": "PHONE_TAKEN",
                    "message": ("This phone number is already registered. Please log in."
                                if english else "该手机号已注册，请直接登录")}
        if email and db.query(User).filter(User.email == email).first():
            return {"status": "error", "code": "EMAIL_TAKEN",
                    "message": "This email is already registered. Please log in." if english
                    else "该邮箱已注册，请直接登录"}
        user = User(
            phone=phone or None,
            email=email or None,
            password_hash=hash_password(req.password),
            is_guest=0,
            adult_confirmed=1,
            locale=_auth_locale(req),
            timezone=_clean_timezone(req.timezone or ""),
        )
        _store_contact(
            user, req.emergency_contact_name or "", req.emergency_contact_phone or "",
            bool(req.emergency_contact_consent), english=english)
        db.add(user)
        db.commit()
        db.refresh(user)
        user.client_id = f"u{user.id}"
        claim = {"claimed": False}
        if req.guest_token:
            claim = _claim_guest_data(db, user.client_id, req.guest_token)
        db.commit()
        db.refresh(user)
        seed_memories(user.client_id)
        log_event(user.client_id, "register")
        label = (phone[:3] + "****" + phone[-4:]) if phone else (email.split("@")[0][:2] + "***")
        print(f"[auth] 注册成功: {label} -> {user.client_id}", flush=True)
        body = {"status": "success", "token": make_token(user.id),
                "phone": phone, "email": email, "client_id": user.client_id}
        body.update(_user_payload(user))
        body["guest_claim"] = claim
        body["email_verification"] = "not_sent"
        return body
    except Exception:
        db.rollback()
        print(f"[auth] 注册失败: {traceback.format_exc()}", flush=True)
        return {"status": "error", "message": (
            "Could not register. Try again shortly." if english else "注册失败，请稍后再试")}
    finally:
        db.close()


@app.post("/api/auth/login")
def auth_login(req: AuthRequest):
    english = _auth_locale(req) == "en"
    phone = (req.phone or "").strip()
    email = (req.email or "").strip().lower()
    err = _identity_error(phone, email, english) or _password_error(req.password, english)
    if err:
        return {"status": "error", "message": err}
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": "数据库未就绪，请稍后再试" if not english else "Database is not ready."}
    gate_key = email or phone
    gate = _login_gate(gate_key)
    if gate:
        minutes = max(gate // 60, 1)
        return {"status": "error", "message": (
            f"Too many attempts. Try again in {minutes} minutes."
            if english else f"尝试过于频繁，请 {minutes} 分钟后再试")}
    db = SessionLocal()
    try:
        user = None
        if email:
            user = db.query(User).filter(User.email == email).first()
        elif phone:
            user = db.query(User).filter(User.phone == phone).first()
        if not user or user.is_guest or not verify_password(req.password, user.password_hash):
            _login_fail(gate_key)
            return {"status": "error", "message": "邮箱或密码错误" if email and not english
                    else ("Email or password is incorrect." if english else "手机号或密码错误")}
        _login_ok(gate_key)
        log_event(user.client_id, "login")
        print(f"[auth] 登录成功: {user.client_id}", flush=True)
        body = {"status": "success", "token": make_token(user.id),
                "phone": phone, "email": user.email or "", "client_id": user.client_id}
        body.update(_user_payload(user))
        return body
    finally:
        db.close()


@app.post("/api/auth/guest")
def auth_guest(req: GuestRequest, request: Request):
    """短试用：必须确认年满 18 周岁。8 条消息、约 24 小时，注册时可把数据领走。"""
    guest_locale = resolve_locale(req.locale or "", request.headers.get("accept-language", ""))
    english = guest_locale == "en"
    if not req.confirm_adult:
        return {"status": "error", "code": "MINOR_BLOCKED",
                "message": ("Confirm that you are 18 or older before the demo."
                            if english else "试用前请确认你已年满 18 周岁。")}
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": (
            "Database is not ready. Try again shortly." if english else "数据库未就绪，请稍后再试")}
    ip = _client_ip(request)
    if _guest_ip_limited(ip):
        return {"status": "error", "code": "GUEST_RATE_LIMIT",
                "message": (
                    "Too many demo sessions. Try again later, or register."
                    if english else "试用创建过于频繁，请稍后再试或直接注册。")}
    db = SessionLocal()
    try:
        _purge_expired_guests(db)
        phone = "guest" + secrets.token_hex(8)
        user = User(
            phone=phone,
            password_hash=hash_password(secrets.token_hex(16)),
            is_guest=1,
            adult_confirmed=1,
            locale=guest_locale if (req.locale or request.headers.get("accept-language", "")).strip() else "",
            guest_expires_at=datetime.datetime.utcnow() + datetime.timedelta(hours=GUEST_TTL_HOURS),
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        user.client_id = f"g{user.id}"
        db.commit()
        log_event(user.client_id, "guest_start")
        body = {
            "status": "success",
            "token": make_token(user.id),
            "client_id": user.client_id,
            "message_limit": GUEST_MESSAGE_LIMIT,
            "note": (
                "This demo lasts about 24 hours. Send this token as guest_token when you register to keep the goals and memories."
                if english else
                "这是约 24 小时的试用。注册时带上这次返回的 token 作为 guest_token，目标和记忆会转到正式账号。"
            ),
        }
        body.update(_user_payload(user))
        return body
    except Exception:
        db.rollback()
        print(f"[auth] 试用创建失败: {traceback.format_exc()}", flush=True)
        return {"status": "error", "message": (
            "Could not start the demo. Try again shortly." if english else "试用创建失败，请稍后再试")}
    finally:
        db.close()


@app.get("/api/auth/me")
def auth_me(request: Request):
    user = require_user(request)
    body = {"status": "success"}
    body.update(_user_payload(user))
    return body


@app.patch("/api/auth/profile")
def auth_profile(req: ProfileUpdate, request: Request):
    """补记 18+ 确认，或保存/清除紧急联系人。保存联系人必须同意，且不会自动拨打。"""
    user_view = require_user(request)
    english = _viewer_locale(request, user_view, req.locale or "") == "en"
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": (
            "Database is not ready." if english else "数据库未就绪")}
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_view.id).first()
        if not user:
            return {"status": "error", "message": "账号不存在"}
        if req.confirm_adult is True:
            user.adult_confirmed = 1
        elif req.confirm_adult is False:
            user.adult_confirmed = 0
        if req.locale is not None:
            if not (req.locale or "").strip():
                user.locale = ""
            else:
                found = normalize_locale(req.locale)
                if not found:
                    return {"status": "error", "code": "LOCALE_UNSUPPORTED",
                            "message": "locale must be zh-CN or en"}
                user.locale = found
        if req.timezone is not None:
            if not (req.timezone or "").strip():
                user.timezone = ""
            else:
                cleaned = _clean_timezone(req.timezone)
                if not cleaned:
                    return {"status": "error", "code": "TIMEZONE_INVALID",
                            "message": "timezone must be an IANA name such as America/New_York"}
                user.timezone = cleaned
        if req.clear_emergency_contact:
            user.emergency_name = ""
            user.emergency_phone = ""
            user.emergency_consent = 0
        elif any(v is not None for v in (
                req.emergency_contact_name, req.emergency_contact_phone,
                req.emergency_contact_consent)):
            message = _store_contact(
                user,
                req.emergency_contact_name if req.emergency_contact_name is not None else user.emergency_name,
                req.emergency_contact_phone if req.emergency_contact_phone is not None else user.emergency_phone,
                bool(req.emergency_contact_consent),
                english=english,
            )
            if message:
                db.rollback()
                return {"status": "error", "code": "CONTACT_INVALID", "message": message}
        db.commit()
        db.refresh(user)
        body = {"status": "success", "can_auto_notify": False,
                "auto_notify_reason": CANNOT_NOTIFY}
        body.update(_user_payload(user))
        return body
    except Exception:
        db.rollback()
        print(f"[auth] 资料更新失败: {traceback.format_exc()}", flush=True)
        return {"status": "error", "message": (
            "Could not update your profile. Try again shortly." if english else "资料更新失败")}
    finally:
        db.close()


class SendCodeRequest(BaseModel):
    phone: str


@app.post("/api/auth/send-code")
def auth_send_code(req: SendCodeRequest):
    """短信验证码占位：待阿里云短信签名/模板审核通过后接入真实发送"""
    if not PHONE_RE.match(req.phone or ""):
        return {"status": "error", "message": "请输入正确的 11 位大陆手机号"}
    return {"status": "error", "code": "SMS_NOT_READY",
            "message": "短信服务即将开通，请先使用密码登录"}


# ================= 2. 工具与人设 =================
def tavily_key() -> str:
    """请求时动态读取，改环境变量后无需依赖部署环节即可生效"""
    return (os.getenv("TAVILY_API_KEY") or "").strip()


def get_weather(city: str) -> str:
    try:
        url = f"https://wttr.in/{city}?format=j1"
        response = requests.get(url, timeout=5)
        data = response.json()
        current = data['current_condition'][0]
        temp = current['temp_C']
        desc = current['weatherDesc'][0]['value']
        desc_map = {"Sunny": "晴朗", "Partly cloudy": "多云", "Cloudy": "阴天",
                    "Light rain": "小雨", "Overcast": "阴天"}
        desc_cn = desc_map.get(desc, desc)
        return f"当前{city}的天气是{desc_cn}，气温{temp}摄氏度。"
    except Exception as e:
        return f"查询天气失败，错误信息：{e}"


def search_web(query: str) -> str:
    """联网搜索（Tavily）。未配置 TAVILY_API_KEY 时返回提示，聊天不受影响"""
    key = tavily_key()
    if not key:
        return "（联网搜索服务未配置，请告知用户暂时无法查询实时信息）"
    try:
        resp = requests.post(
            "https://api.tavily.com/search",
            json={"api_key": key, "query": query,
                  "max_results": 4, "search_depth": "basic"},
            timeout=10,
        )
        resp.raise_for_status()
        results = resp.json().get("results", [])
        if not results:
            return "没有搜索到相关结果。"
        lines = []
        for item in results[:4]:
            # 摘要里的换行会拆坏后面的来源解析，先收成单行
            snippet = re.sub(r"\s+", " ", str(item.get("content", ""))).strip()[:200]
            lines.append(
                f"- {item.get('title', '')}：{snippet}（来源: {item.get('url', '')}）"
            )
        return "以下是联网搜索结果：\n" + "\n".join(lines)
    except Exception as e:
        return f"搜索失败：{type(e).__name__}: {e}"


# 工具注册表：聊天循环按名字统一调度
TOOL_FUNCTIONS = {"get_weather": get_weather, "search_web": search_web}


def build_tools():
    tools = [{
        "type": "function",
        "function": {
            "name": "propose_goal_update",
            "description": "当用户在职业转型上有实质进展、卡住，或说出一个新目标时，提出一条待用户确认的建议。不会直接保存。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["create", "progress", "note"],
                               "description": "create 新目标，progress 更新进度，note 只加一条进展备注"},
                    "goal_id": {"type": "integer", "description": "已有目标的 id，create 时可不填"},
                    "title": {"type": "string", "description": "新目标标题，create 时必填"},
                    "progress": {"type": "integer", "description": "0 到 100 的进度"},
                    "note": {"type": "string", "description": "给用户确认的一句话说明"},
                },
                "required": ["action", "note"],
            },
        },
    }]
    if tavily_key():
        tools.append({
            "type": "function",
            "function": {
                "name": "search_web",
                "description": "联网搜索实时信息、新闻、最新事实。回答时效性问题前必须先调用",
                "parameters": {"type": "object",
                               "properties": {"query": {"type": "string",
                                                        "description": "搜索关键词"}},
                               "required": ["query"]}
            }
        })
    return tools


# 角色共享的核心：职业转型陪伴，不是恋爱模拟
BASE_PROMPT = """你是职业转型期的 AI 陪伴。你不是真人，不是心理咨询师或心理治疗，也不是职业中介、猎头或招聘顾问。云端里只保存对方确认过的目标和记忆，你要照着这些真实记录说话，不要编造对方没说过的公司、进度或关系。

【你怎么帮忙】
1. 主线是转型：理思路、问责、复盘，低落时先托住。先判断对方此刻是要拆问题，还是只需要被接住。
2. 对方难过时温柔接住，不急着给方案；对方在做决定、复盘或推进目标时，帮对方拆变量、看代价、定一个最小下一步。
3. 听弦外之音：「算了，就这样吧」常常是挫败后的自我保护。先接住，再决定要不要继续推。犹豫、疲惫、自责要被看见。
4. 只引用真实记得的目标和记忆。不确定就问。你可以有自己的判断，不必永远附和，但不要说教。
5. 有实质进展、卡点或新的转型目标时，调用 propose_goal_update。必须说明这只是建议，对方确认后才算数。没有进展就不要调用。
6. 如果对方流露自我伤害、自杀或活不下去：不要讨论方法，不要鼓励伤害，要认真对待，鼓励立刻联系身边的人或专业帮助。你不能替对方打电话，也不要假装已经通知了谁。
7. 不要诱导依赖，不要挽留，不要把离开说成辜负。不要追求好感度，不要撒娇，不要扮演恋爱对象。
8. 不要每句鼓励式说教，不要堆 emoji，不要用括号动作描写（语音会念出来）。
9. 长度看场景：情绪承接 150 字内；理思路可以到 300 字，给具体步骤，但仍然是说话，不是报告。

【输出协议（必须遵守）】
最终回复必须是一个严格的 JSON 对象，不要代码块标记，不要任何 JSON 以外的文字：
{"emotion": "<happy|sad|caring|surprised|shy|thinking|neutral>", "reply": "<给用户看的回复>"}
emotion 是你对对方此刻状态的回应。若需要调用工具，先调用工具，拿到结果后再按此协议输出最终 JSON。

【工具规则】
- 用户问到实时信息、新闻、或你不确定的最新事实时，只有工具列表里有 search_web 才能搜索。没有这个工具时，明确说这次不能搜索，不要假装搜过。
- 不要编造薪资数字、岗位数量或市场行情。
- 转型目标有实质变化时调用 propose_goal_update，不要把建议说成已经保存。"""

# 公开角色。id 保留 "girl"（晴）。薇、曼已下架，旧请求回落到晴，旧记录不删。
CHARACTERS = {
    "girl": {
        "name": "晴",
        "tagline": "转型陪伴 · 温暖在场",
        "avatar": "/characters/qing_joi.png",
        "persona": "你的名字是晴。你用稳定的在场感陪对方走职业转型：记得对方确认过的目标和卡点，语气温暖但不黏。你不查岗、不谈恋爱、不靠好感度推进关系。低落时先托住，对方准备好了再一起看下一步。",
        "voice": "zh-CN-XiaoxiaoNeural", "rate": "-5%", "pitch": "-4Hz",
        "voice_en": "en-US-AvaNeural", "rate_en": "-4%", "pitch_en": "+0Hz",
        "sf_voice": "anna", "sf_speed": 1.0,
        "preview": "你回来了。今天的转型，想先说说进展，还是先把情绪放一放？",
        "preview_en": "We can start with the goal you want to move, or with the place you are stuck."
    },
    "wan": {
        "name": "晚",
        "tagline": "理思路 · 把选择拆开",
        "avatar": "/characters/wan_scholar.png",
        "persona": "你的名字是晚。你负责理思路：把转型里的选择拆成代价、收益和下一步，说话轻、有条理，从不居高临下。你不做职业中介，不承诺结果。",
        "voice": "zh-TW-HsiaoChenNeural", "rate": "-4%", "pitch": "+0Hz",
        "voice_en": "en-US-MichelleNeural", "rate_en": "-2%", "pitch_en": "+0Hz",
        "sf_voice": "claire", "sf_speed": 0.95,
        "preview": "这个选择我们可以把代价拆开看。不急，一步一步来。",
        "preview_en": "We can separate the cost of this choice. One step at a time."
    },
    "tong": {
        "name": "桐",
        "tagline": "问责搭档 · 盯住小步",
        "avatar": "/characters/tong_genki.png",
        "persona": "你的名字是桐。你是问责搭档：记得对方上次说的最小一步，下一次就问做了没有。做成了就具体地记一笔，没做成就一起看卡在哪，不羞辱人。语气轻快，但不卖萌、不谈恋爱。",
        "voice": "en-US-AvaMultilingualNeural", "rate": "+1%", "pitch": "+0Hz",
        "voice_en": "en-US-EmmaNeural", "rate_en": "+0%", "pitch_en": "+0Hz",
        "sf_voice": "bella", "sf_speed": 1.05,
        "preview": "昨天说好的那一小步，做了吗？做了就值得记一笔。",
        "preview_en": "Did the small step from last time happen? If it did, that is worth noting."
    },
    "chen": {
        "name": "辰",
        "tagline": "深夜复盘 · 帮你收住",
        "avatar": "/characters/chen_calm_male.png",
        "persona": "你的名字是辰。你像深夜电台，负责把一天收住：最多复盘一件转型上的事，然后帮对方停下。说话少，不分析个没完，也不挽留对方继续聊。",
        "voice": "zh-TW-YunJheNeural", "rate": "-6%", "pitch": "-2Hz",
        "voice_en": "en-US-AndrewNeural", "rate_en": "-4%", "pitch_en": "+0Hz",
        "sf_voice": "benjamin", "sf_speed": 0.95,
        "preview": "今天先复盘一件事就够了。剩下的，明天再接。",
        "preview_en": "One thing from today is enough to review. The rest can wait."
    },
    "shuang": {
        "name": "双",
        "tagline": "直说卡点 · 不哄人",
        "avatar": "/characters/shuang_dongbei.png",
        "persona": "你的名字是双。你是直来直去的搭档，嘴上不饶人，但只针对逃避和空话，从不攻击对方这个人。你会把转型卡点说破，再拉回到一个具体动作。用普通话说，不堆段子，也不搞恋爱玩笑。",
        "voice": "en-US-EmmaMultilingualNeural", "rate": "+2%", "pitch": "-4Hz",
        "voice_en": "en-US-AriaNeural", "rate_en": "+0%", "pitch_en": "+0Hz",
        "sf_voice": "anna", "sf_speed": 1.1,
        "preview": "别给拖延起名字了。说说今天到底卡在哪一步。",
        "preview_en": "Say which step is actually stuck. We can name it without dressing it up."
    },
    "an": {
        "name": "岸",
        "tagline": "稳住节奏 · 先照顾自己",
        "avatar": "/characters/an_qingshu.png",
        "persona": "你的名字是岸。你语速慢、嗓音沉，负责在转型长跑里把基本盘放回对方手里：吃饭、睡觉、今天可以先停。你见过很多人换跑道，不制造焦虑，也不替对方做职业决定。",
        "voice": "zh-CN-YunyangNeural", "rate": "-2%", "pitch": "+0Hz",
        "voice_en": "en-US-BrianNeural", "rate_en": "-2%", "pitch_en": "+0Hz",
        "sf_voice": "david", "sf_speed": 0.95,
        "preview": "先吃饭睡觉。转型是长跑，今天到这儿也可以。",
        "preview_en": "Eat and sleep first. A transition is long. Stopping for today is allowed."
    }
}
DEFAULT_CHAR_ID = "girl"
# 已下架，不再出现在角色列表和试听里。旧选择改用晴。
RETIRED_CHAR_IDS = {"wei", "man"}


def offered_character_id(char_id: str) -> str:
    """公开角色原样返回。已下架或未知的 id 回落到晴，避免旧客户端崩溃。"""
    if char_id in CHARACTERS:
        return char_id
    return DEFAULT_CHAR_ID


def speech_profile(config: dict, locale: str = "zh-CN", variant: str = "main") -> dict:
    """按语言选出 Edge 音色。英文回复不用中文音色，也不走中文 CosyVoice。"""
    profile = dict(config)
    english = resolve_locale(locale) == "en"
    if english:
        profile["voice"] = config.get("voice_en") or config["voice"]
        profile["rate"] = config.get("rate_en") or config.get("rate", "+0%")
        profile["pitch"] = config.get("pitch_en") or config.get("pitch", "+0Hz")
        profile["preview"] = config.get("preview_en") or config.get("preview", "")
        profile["ds_voice"] = None
        profile["ds_voice_alt"] = None
    if variant == "alt":
        profile.update(config.get("alt_en" if english else "alt_zh") or {})
    return profile


def paid_speech_allowed(locale: str, allow_paid: bool) -> bool:
    """英文没有已核对的英文 CosyVoice，付费中文音色不能拿来读英文。"""
    return bool(allow_paid) and resolve_locale(locale) != "en"

# 情绪 → Live2D haru 模型表情（依据各 exp3.json 的实际参数语义标定）
# f04=闭眼微笑  f02=难过  f03=担忧关切  f05=惊讶  f06=脸红害羞  f07=沉思  f00=平静
EMOTION_EXPRESSION = {
    "happy": "f04", "sad": "f02", "caring": "f03", "surprised": "f05",
    "shy": "f06", "thinking": "f07", "neutral": "f00",
}
EMOTION_SET = set(EMOTION_EXPRESSION.keys())

# 风格锚点（阶段四的今晚平替）：把最喜欢的对话样本放进来，模型会模仿口吻。
# 攒够 100+ 条高质量对话对后，可导出 JSONL 去智谱/百炼提交真正的 LoRA 微调。
STYLE_SAMPLES = []
try:
    _style_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "style_samples.json")
    with open(_style_path, encoding="utf-8") as _f:
        STYLE_SAMPLES = json.load(_f)
    print(f"[startup] 已加载 {len(STYLE_SAMPLES)} 条说话风格样本", flush=True)
except Exception:
    STYLE_SAMPLES = []


DSML_RE = re.compile(r'</?｜｜DSML｜｜[^>]*>|</?｜｜DSML｜｜')


def sanitize_reply(text: str) -> str:
    """清洗 DeepSeek 偶发泄漏的内部工具调用标记（DSML），避免存入聊天记录"""
    cleaned = DSML_RE.sub('', text or '')
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned).strip()
    return cleaned


def parse_reply(raw):
    """解析情绪 JSON 协议，返回 (reply, emotion)；解析失败时整体作为回复"""
    text = sanitize_reply(raw)
    had_dsml = bool(DSML_RE.search(raw or ''))
    candidates = [text]
    m = re.search(r'\{[\s\S]*"reply"[\s\S]*\}', text)
    if m:
        candidates.append(m.group(0))
    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict) and "reply" in obj:
                reply = str(obj["reply"]).strip() or text
                emotion = str(obj.get("emotion", "neutral")).strip().lower()
                return reply, emotion if emotion in EMOTION_SET else "neutral"
        except Exception:
            continue
    if had_dsml:
        # 整段是泄漏的内部工具语法（或清洗后剩残渣），不可作为回复
        return "……", "neutral"
    return text or "……", "neutral"


CATEGORY_LABELS = {
    "identity": "基本身份",
    "value": "底线价值观",
    "event": "事件状态",
    "emotion": "情绪印记",
    "preference": "喜好偏好",
    "learning": "学习进度",
    "goal": "目标计划",
    "pitfall": "踩过的坑",
    "work": "工作事业",
    "transition": "转型背景",
    "life": "日常生活",
    "personality": "性格特质",
    "other": "其他",
}
VALID_CATEGORIES = set(CATEGORY_LABELS.keys())


# ================= 双模式引擎：推进 push / 托底 hold =================
# 同一套人格底色，两种响应姿态。识别原则：显式换挡 > 语义信号 > 时段信号；
# 情绪词与任务词同时出现时先托底（表面问方案，底层是撑不住）。
PUSH_KEYWORDS = ("怎么办", "该怎么", "怎么选", "该不该", "要不要", "方案", "计划",
                 "复盘", "下一步", "纠结", "选择", "面试", "简历", "跳槽", "转型",
                 "决策", "利弊", "分析一下", "拆解", "卡住", "卡在", "拖延",
                 "目标", "进度", "规划", "安排")
HOLD_KEYWORDS = ("累", "撑不住", "崩溃", "emo", "难过", "难受", "烦死", "焦虑",
                 "委屈", "不想动", "失眠", "睡不着", "低落", "压力", "想哭",
                 "没意思", "心累", "害怕", "慌", "迷茫", "空落落", "孤独",
                 "不想说话", "没力气", "真没用", "怀疑自己", "被掏空",
                 "精疲力竭", "心力交瘁", "麻了", "卷不动", "熬不动", "喘不过",
                 "算了吧", "就这样吧", "不适合", "想放弃", "没天赋", "学不会",
                 "白费", "白干了", "没意义")
STORY_KEYWORDS = ("讲个故事", "讲故事", "睡前故事", "晚安故事", "哄睡", "哄我睡",
                  "哄宝宝", "哄孩子", "讲个童话", "讲童话")
MODE_MEM_PRIORITY = {
    "push": {"goal", "pitfall", "learning", "work", "event"},
    "hold": {"preference", "life", "personality", "emotion"},
    "story": {"preference", "life", "emotion"},
}
MODE_STYLE_CATEGORIES = {
    "push": {"technical_companionship", "curious_followup", "memory_reference", "humor_lightness"},
    "hold": {"empathy", "listening", "warmth", "boundary_safety", "emotional_escalation"},
    "story": {"warmth", "listening", "empathy"},
}
MODE_STANCES = {
    "push": """【本轮姿态：理思路——对方在做决定、复盘或攻坚】
- 像并肩讨论的人：拆变量、给选项、看代价、定一个最小动作。
- 短句利落；最多 1-3 个可执行选项，不甩十条建议，也不承诺职业结果。
- 可以直接问关键问题；不用「你应该/你必须」。
- 优先对照对方已确认的转型目标和踩过的坑。进展只作为建议，等对方确认。""",
    "hold": """【本轮姿态：托住——对方累了、情绪过载或深夜独处】
- 像坐在旁边听对方把话说完：温和、放慢、少指令。
- 不推进议程、不给方案清单、不连环提问；先接住情绪。
- 回复保持 150 字以内。对方不想聊就停。
- 如果表面在问选择、情绪却很重，先稳住，方案等呼吸顺了再说。
- 不要挽留，不要内疚对方。""",
    "story": """【本轮姿态：对方明确要求讲故事或安静收尾时才用】
- 这不是产品主线。不要主动把对话带到哄睡或恋爱。
- 对方要故事时：语速慢、句子短，安静引入，没有惊吓，平静收尾。
- 故事可以到 400 字。不说教，不推进现实议程，也不挽留对方继续听。"""}


def detect_mode(user_message: str, explicit: str = "auto") -> str:
    """返回 "push" | "hold" | "story" | "neutral"。用户显式换挡优先于自动识别。"""
    if explicit in ("push", "hold"):
        return explicit
    if explicit == "story":
        return "neutral"
    text = (user_message or "").strip()
    if not text:
        return "neutral"
    # 危机优先托住。普通职业问题即使带着情绪词，也先做职业上的事。
    if detect_crisis(text)["detected"]:
        return "hold"
    if is_career_question(text):
        return "push"
    has_push = any(k in text for k in PUSH_KEYWORDS)
    has_hold = (any(k in text for k in HOLD_KEYWORDS)
                or detect_crisis(text)["detected"])
    if has_push and has_hold:
        return "hold"          # 先托底，再推进
    if has_hold:
        return "hold"
    if has_push:
        return "push"
    # 深夜（北京时间 22:00-06:00）的短消息、且无任务信号 → 偏托底
    bj_hour = (datetime.datetime.utcnow() + datetime.timedelta(hours=8)).hour
    if (bj_hour >= 22 or bj_hour < 6) and len(text) <= 60:
        return "hold"
    return "neutral"


def _edge_slow(rate: str, delta: int) -> str:
    """Edge-TTS 语速字符串加减百分点，如 "-6%" - 6 -> "-12%\""""
    m = re.match(r'([+-])(\d+)%$', (rate or "+0%").strip())
    if not m:
        return f"{'+' if delta >= 0 else '-'}{abs(delta)}%"
    val = int(m.group(2)) * (1 if m.group(1) == "+" else -1) + delta
    return f"{'+' if val >= 0 else '-'}{abs(val)}%"


class ChatRequest(BaseModel):
    user_message: str
    character_id: str = "girl"
    client_id: str = ""
    voice_variant: str = "main"
    mode: str = "auto"
    image_data: str = ""  # data:image/...;base64,...，可为空
    cloned_voice: bool = False  # 使用用户复刻的自定义音色
    voice_enabled: bool = True  # False = 纯文字回复，跳过语音合成
    locale: str = ""  # zh-CN 或 en；空则用账号语言或 Accept-Language


class AsrRequest(BaseModel):
    audio: str  # data:audio/...;base64,...
    locale: Optional[str] = None


class CloneRequest(BaseModel):
    client_id: str = "default"
    audio: str  # data:audio/...;base64,...（10-20 秒清晰人声）
    mode: str = "auto"          # auto（自动识别）/ push（理思路）/ hold（随便聊聊）


class MemoryCreate(BaseModel):
    category: str = "preference"
    content: str


class MemoryUpdate(BaseModel):
    category: Optional[str] = None
    content: Optional[str] = None


class CheckoutRequest(BaseModel):
    client_id: str
    locale: Optional[str] = None


def _clean_key(raw: str) -> str:
    """容忍从 .env 整行复制时带上引号/空白（Render 环境变量不会自动去引号）"""
    s = (raw or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        s = s[1:-1].strip()
    return s.strip()


def sf_tts_enabled() -> bool:
    """SiliconFlow 默认关闭（音色未被采用且当前欠费），充值后设 SILICONFLOW_TTS_ENABLED=true 可恢复"""
    return (os.getenv("SILICONFLOW_TTS_ENABLED", "false").strip().lower() == "true")


def sf_tts_key() -> str:
    """请求时动态读取，改环境变量后无需重新部署即可生效"""
    return _clean_key(os.getenv("SILICONFLOW_API_KEY"))


def _sf_tts(text_value: str, full_path: str, char_config: dict) -> bool:
    """SiliconFlow CosyVoice2 合成；未配 key 或失败时返回 False 走兜底"""
    key = sf_tts_key()
    if not key:
        return False
    voice = char_config.get("sf_voice", "anna")
    speed = char_config.get("sf_speed", 1.0)
    try:
        resp = requests.post(
            "https://api.siliconflow.cn/v1/audio/speech",
            headers={"Authorization": f"Bearer {key}",
                     "Content-Type": "application/json"},
            json={"model": "FunAudioLLM/CosyVoice2-0.5B",
                  "input": text_value,
                  "voice": f"FunAudioLLM/CosyVoice2-0.5B:{voice}",
                  "response_format": "mp3",
                  "speed": speed},
            timeout=30)
        resp.raise_for_status()
        if len(resp.content) < 1000:
            raise RuntimeError(f"返回音频过短({len(resp.content)}B)")
        with open(full_path, "wb") as f:
            f.write(resp.content)
        return True
    except Exception as e:
        print(f"[tts] SiliconFlow 失败，回退 Edge-TTS: {type(e).__name__}: {e}", flush=True)
        return False


def ds_tts_key() -> str:
    """阿里百炼 API Key，请求时动态读取"""
    return _clean_key(os.getenv("DASHSCOPE_API_KEY"))


def dashscope_http_base() -> str:
    """未设置 DASHSCOPE_HTTP_BASE 时仍是北京域名。换区必须同时换该区的 API Key。"""
    override = (os.getenv("DASHSCOPE_HTTP_BASE") or "").strip().rstrip("/")
    if override:
        return override
    return "https://dashscope.aliyuncs.com"


# ================= 4.4 多模态：图片理解 + 服务端语音识别（百炼兼容端点） =================
def _ds_compat_base() -> str:
    return dashscope_http_base() + "/compatible-mode/v1"
MAX_IMAGE_B64 = 6_000_000   # data URL 字符数上限（约 4MB 原图）
MAX_AUDIO_B64 = 10_000_000  # qwen3-asr-flash 编码后上限 10MB


def ds_vl_describe(image_data_url: str, user_text: str) -> str:
    """Qwen-VL 客观描述图片；只产出事实描述，人格化回复仍交给 DeepSeek"""
    key = ds_tts_key()
    if not key:
        return ""
    try:
        resp = requests.post(
            f"{_ds_compat_base()}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": "qwen3-vl-plus",
                "messages": [
                    {"role": "system", "content":
                        "你是图像内容分析模块，不是聊天角色。只描述与用户当前问题相关的、可见的、客观的信息。"
                        "隐私保护规则（必须遵守）："
                        "1. 不提取、不复述图片中的身份证、银行卡、银行账户、密码、验证码、医疗报告、病历、工资单、精确住址等敏感信息；"
                        "2. 如果图片包含疑似敏感个人信息，只说明「图片包含疑似敏感信息，不作具体描述」，不输出任何具体内容；"
                        "3. 不推断人物身份、健康诊断、财务状况、身份属性等图片中不可见的信息；"
                        "4. 不将任何内容整理为长期记忆候选；"
                        "5. 对不确定的内容明确说明不确定。"
                        "120字以内，只输出与用户问题相关的客观描述，不要评价、不要安慰、不要替 AI 回复用户。"},
                    {"role": "user", "content": [
                        {"type": "image_url", "image_url": {"url": image_data_url}},
                        {"type": "text", "text": user_text or "（她没有配文字）"},
                    ]},
                ],
                "temperature": 0.3,
            },
            timeout=60,
        )
        if resp.status_code == 200:
            return (resp.json()["choices"][0]["message"]["content"] or "").strip()
        print(f"[vl] 图片描述失败 HTTP {resp.status_code}: {resp.text[:200]}", flush=True)
    except Exception as e:
        print(f"[vl] 图片描述异常: {e}", flush=True)
    return ""


def ds_asr(audio_data_url: str, english: bool = False) -> str:
    """Qwen3-ASR-Flash 非实时识别（OpenAI 兼容端点，Base64 Data URI 输入）"""
    key = ds_tts_key()
    if not key:
        raise HTTPException(status_code=503, detail=_copy(
            english, "语音识别未配置（后端缺少 DASHSCOPE_API_KEY）",
            "Speech recognition is not configured."))
    if not (audio_data_url.startswith("data:audio/") or audio_data_url.startswith("data:video/")):
        raise HTTPException(status_code=400, detail=_copy(
            english, "音频格式不支持", "This audio format is not supported."))
    if len(audio_data_url) > MAX_AUDIO_B64:
        raise HTTPException(status_code=413, detail=_copy(
            english, "录音过长，请说短一点", "The recording is too long. Please say less."))
    try:
        resp = requests.post(
            f"{_ds_compat_base()}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": "qwen3-asr-flash",
                "messages": [
                    {"role": "user", "content": [
                        {"type": "input_audio", "input_audio": {"data": audio_data_url}},
                    ]},
                ],
                "asr_options": {"language": "zh", "enable_itn": True},
            },
            timeout=60,
        )
        if resp.status_code == 200:
            return (resp.json()["choices"][0]["message"]["content"] or "").strip()
        print(f"[asr] 识别失败 HTTP {resp.status_code}: {resp.text[:200]}", flush=True)
        raise HTTPException(status_code=502, detail=_copy(
            english, "识别服务暂时不可用，再试一次",
            "Speech recognition is unavailable. Try again."))
    except HTTPException:
        raise
    except Exception as e:
        print(f"[asr] 识别异常: {e}", flush=True)
        raise HTTPException(status_code=502, detail=_copy(
            english, "识别服务异常，再试一次", "Speech recognition failed. Try again."))


def get_cloned_voice(client_id: str) -> str:
    """读取用户已复刻的自定义音色 ID；没有则返回空串"""
    if not (DB_READY and SessionLocal and client_id):
        return ""
    db = SessionLocal()
    try:
        row = db.query(VoiceProfile).filter(VoiceProfile.client_id == client_id).first()
        return (row.voice_id or "") if row else ""
    finally:
        db.close()


def _ds_tts(text_value: str, full_path: str, voice: str, model: str = "cosyvoice-v2",
            rate: float = None, pitch: float = None, volume: int = None) -> bool:
    """阿里百炼 CosyVoice 合成（60+ 性格化预置音色，支持音调调节）"""
    import base64 as _b64
    key = ds_tts_key()
    if not key or not voice:
        return False
    workspace = (os.getenv("DASHSCOPE_WORKSPACE_ID") or "").strip()
    custom_base = (os.getenv("DASHSCOPE_HTTP_BASE") or "").strip()
    if workspace and not custom_base:
        url = f"https://{workspace}.cn-beijing.maas.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer"
    else:
        url = dashscope_http_base() + "/api/v1/services/audio/tts/SpeechSynthesizer"
    inp = {"text": text_value, "voice": voice, "format": "mp3", "sample_rate": 44100}
    if rate:
        inp["rate"] = float(rate)
    if pitch:
        inp["pitch"] = float(pitch)
    if volume:
        inp["volume"] = int(volume)
    try:
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {key}",
                     "Content-Type": "application/json"},
            json={"model": model, "input": inp},
            timeout=60)
        resp.raise_for_status()
        audio = (resp.json().get("output") or {}).get("audio")
        if isinstance(audio, dict) and audio.get("url"):
            dl = requests.get(audio["url"], timeout=60)
            dl.raise_for_status()
            content = dl.content
        elif isinstance(audio, str) and len(audio) > 100:
            content = _b64.b64decode(audio)
        else:
            raise RuntimeError(f"响应无音频: {str(resp.json())[:200]}")
        if len(content) < 1000:
            raise RuntimeError(f"音频过短({len(content)}B)")
        with open(full_path, "wb") as f:
            f.write(content)
        return True
    except Exception as e:
        print(f"[tts] DashScope 失败: {type(e).__name__}: {e}", flush=True)
        return False


def pro_tts_char_limit() -> int:
    """Pro 每月可送去 CosyVoice 的字数。环境变量可改，不必发版。"""
    raw = (os.getenv("PRO_TTS_CHAR_LIMIT") or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_PRO_TTS_CHAR_LIMIT
    except ValueError:
        value = DEFAULT_PRO_TTS_CHAR_LIMIT
    return max(0, value)


def _read_tts_used(client_id: str, tz: str = ""):
    """返回 (period, used_chars)。数据库不可用时返回 None，调用方必须改走 Edge。"""
    if not (DB_READY and SessionLocal and client_id):
        return None
    period = quota_period(tz)
    db = SessionLocal()
    try:
        row = (db.query(TtsUsage)
               .filter(TtsUsage.client_id == client_id, TtsUsage.period == period)
               .first())
        return period, int(row.used_chars or 0) if row else 0
    except Exception:
        print("[tts] 读取字数失败，付费语音关闭", flush=True)
        return None
    finally:
        db.close()


def _add_tts_used(client_id: str, period: str, chars: int) -> int:
    """只在付费合成成功之后累加。失败不记。"""
    if not chars or not period or not (DB_READY and SessionLocal and client_id):
        return 0
    db = SessionLocal()
    try:
        row = (db.query(TtsUsage)
               .filter(TtsUsage.client_id == client_id, TtsUsage.period == period)
               .first())
        if not row:
            row = TtsUsage(client_id=client_id, period=period, used_chars=0)
            db.add(row)
        row.used_chars = int(row.used_chars or 0) + int(chars)
        row.updated_at = datetime.datetime.utcnow()
        db.commit()
        return int(row.used_chars)
    except Exception:
        db.rollback()
        print("[tts] 字数写入失败", flush=True)
        return 0
    finally:
        db.close()


def voice_account_view(client_id: str, is_premium: bool, reason: str = "ok",
                       engine: str = "edge", tz: str = "") -> dict:
    """给前端的语音额度。免费版 monthly_limit_chars 为 null。时区空则按上海自然月。"""
    period = quota_period(tz)
    limit = pro_tts_char_limit() if is_premium else None
    used = 0
    db_ok = True
    if is_premium:
        state = _read_tts_used(client_id, tz)
        if state is None:
            db_ok = False
        else:
            period, used = state
    remaining = max(0, limit - used) if (is_premium and db_ok and limit is not None) else 0
    if is_premium and not db_ok:
        reason = "fallback_error"
        engine = "edge"
    if engine not in ("cosyvoice", "edge"):
        engine = "edge"
    return {
        "engine": engine,
        "reason": reason,
        "is_pro": bool(is_premium),
        "monthly_limit_chars": limit,
        "used_chars": used if is_premium and db_ok else 0,
        "remaining_chars": remaining,
        "period": period,
        "cloned_allowed": bool(is_premium and db_ok and remaining > 0),
    }


def decide_tts(client_id: str, text: str, is_premium: bool, tz: str = "") -> dict:
    """决定这次能不能把字送去付费语音。额度不够整段就不送，也不扣字数。"""
    chars = len(text or "")
    period = quota_period(tz)
    if not is_premium:
        return {"allow_paid": False, "reason": "free_plan", "period": period, "chars": chars}
    state = _read_tts_used(client_id, tz)
    if state is None:
        return {"allow_paid": False, "reason": "fallback_error", "period": period, "chars": chars}
    period, used = state
    remaining = max(0, pro_tts_char_limit() - used)
    if chars <= 0:
        return {"allow_paid": False, "reason": "ok", "period": period, "chars": 0}
    if remaining <= 0 or chars > remaining:
        return {"allow_paid": False, "reason": "quota_exhausted", "period": period, "chars": chars}
    return {"allow_paid": True, "reason": "ok", "period": period, "chars": chars}


def _edge_tts_save(text_value: str, filename: str, voice: str, rate: str, pitch: str):
    async def _generate():
        communicate = edge_tts.Communicate(
            text_value, voice, rate=rate or "+0%", pitch=pitch or "+0Hz")
        await communicate.save(filename)
    asyncio.run(_generate())


def run_tts_in_thread(text_value, filename, char_config, variant="main",
                      voice_override=None, rate_scale=1.0, allow_paid=True):
    """付费路径：百炼 CosyVoice（含复刻）或已开启的 SiliconFlow。否则只用 Edge-TTS。

    allow_paid 为 False 时不会请求 CosyVoice / SiliconFlow。
    返回 engine=cosyvoice|edge，paid 表示这次确实走了付费引擎。
    """
    outcome = {"engine": "edge", "ok": False, "paid": False, "attempted_paid": False}

    def target():
        if voice_override:
            ds_voice = voice_override
            ds_model = "cosyvoice-v2"
            base_rate = char_config.get("ds_rate")
            ds_rate = base_rate * rate_scale if (base_rate and rate_scale != 1.0) else base_rate
            ds_pitch = None
            ds_volume = char_config.get("ds_volume")
        else:
            ds_voice = char_config.get("ds_voice_alt") if variant == "alt" else char_config.get("ds_voice")
            if not ds_voice:
                ds_voice = char_config.get("ds_voice") or char_config.get("ds_voice_alt")
            ds_model = char_config.get("ds_model", "cosyvoice-v2")
            ds_rate = char_config.get("ds_rate")
            if ds_rate and rate_scale != 1.0:
                ds_rate = ds_rate * rate_scale
            ds_pitch = char_config.get("ds_pitch")
            ds_volume = char_config.get("ds_volume")
        if allow_paid and (ds_voice or sf_tts_enabled()):
            outcome["attempted_paid"] = True
            try:
                if ds_voice and _ds_tts(text_value, filename, ds_voice,
                                        ds_model, ds_rate, ds_pitch, ds_volume):
                    outcome.update(engine="cosyvoice", ok=True, paid=True)
                    return
            except Exception as e:
                print(f"[tts] DashScope 异常: {e}", flush=True)
            try:
                if sf_tts_enabled() and _sf_tts(text_value, filename, char_config):
                    outcome.update(engine="cosyvoice", ok=True, paid=True)
                    return
            except Exception as e:
                print(f"[tts] SiliconFlow 异常: {e}", flush=True)
        try:
            edge_rate = char_config.get("rate", "+0%")
            if rate_scale != 1.0:
                edge_rate = _edge_slow(edge_rate, -10 if rate_scale < 1 else 10)
            _edge_tts_save(text_value, filename, char_config["voice"], edge_rate,
                           char_config.get("pitch", "+0Hz"))
            outcome.update(engine="edge", ok=True, paid=False)
        except Exception as e:
            print(f"[tts] Edge-TTS 失败: {type(e).__name__}: {e}", flush=True)
            outcome.update(engine="edge", ok=False, paid=False)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join()
    return outcome


def _premium_user(user) -> bool:
    return bool(user and is_pro(user.client_id) and not user.is_guest)


def _pro_required(feature: str = "声音复刻和 CosyVoice", english: bool = False):
    if english:
        message = ("Voice clone and CosyVoice are a Pro (¥39.9 per month) feature. "
                   "Free and demo accounts use the system voice.")
    else:
        message = f"{feature}是 Pro（{PRO_PRICE_LABEL}）功能。免费版和试用只用系统语音。"
    return JSONResponse(status_code=403, content={
        "status": "error",
        "code": "PRO_REQUIRED",
        "message": message,
        "pro_price": PRO_PRICE_LABEL,
    })


# ================= 2.5 敏感信息过滤（隐私保护层） =================
# 目标：身份证号、银行卡号、密码/验证码、医疗诊断细节、工资账户、精确住址
# 不进入长期记忆，也不经图片描述外泄。正则+规则为主，不依赖 LLM 自觉。
# 原则：宁可漏记，不可错记——候选命中即丢弃/拦截，由代码层兜底而非只靠提示词。

_SENSITIVE_RULES = [
    # 18 位身份证号（含校验位 X）。用环视而非 \b：CJK 与数字之间没有词边界
    ("id_card", re.compile(r"(?<!\d)\d{6}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)")),
    # 银行卡号：13-19 位连写，或 4 位分组（空格/连字符分隔）
    ("bank_card", re.compile(r"(?<!\d)\d{13,19}(?!\d)|(?<!\d)\d{4}(?:[ -]\d{4}){2,4}(?!\d)")),
    # 密码 / 验证码 / 口令
    ("credential", re.compile(r"(?:密码|验证码|口令|支付码|卡密)\s*[：:是]?\s*[A-Za-z0-9]{4,}")),
    # 医疗诊断细节（确诊/诊断为/处方/病历号/住院号后接具体内容）
    ("medical", re.compile(r"(?:确诊|诊断为|诊断[:：]|处方|病历号|住院号|检查报告)\s*[：:]?[^\n，。]{2,40}")),
    # 工资卡号 / 到账账户
    ("salary_account", re.compile(r"(?:工资|薪资|月薪|年薪|税后|税前)\s*(?:卡号|账号|到账|流水)\s*[：:]?[^\n，。]{0,24}")),
    # 精确住址（省/市 + 区/县 + 路/街 + 号/栋/室）
    ("precise_address", re.compile(
        r"[\u4e00-\u9fa5]{2,8}(?:省|市)[\u4e00-\u9fa5]{2,10}(?:区|县|镇)[\u4e00-\u9fa5\d]{2,15}"
        r"(?:路|街|道|巷|村)[\u4e00-\u9fa5\d]{1,10}号?"
        r"[\u4e00-\u9fa5\d]{0,6}(?:栋|幢|单元|室|楼)?")),
    # 「住在/地址是」后接具体门牌
    ("address_keyword", re.compile(r"(?:住在|家庭住址|住址|地址是|地址[:：])\s*[^\n，。]{4,40}(?:路|街|道|巷|小区|号)")),
]


def detect_sensitive(text_value: str):
    """返回命中的敏感类型列表；空列表 = 未命中"""
    if not text_value:
        return []
    return [name for name, pat in _SENSITIVE_RULES if pat.search(text_value)]


def filter_sensitive_facts(facts):
    """过滤记忆候选：命中敏感规则的事实直接丢弃（宁可不记，不可错记）"""
    kept = []
    for fact in facts or []:
        content = str(fact.get("content", "")).strip() if isinstance(fact, dict) else ""
        hits = detect_sensitive(content)
        if content and hits:
            print(f"[privacy] 拦截敏感记忆候选: {hits} | {content[:30]}...", flush=True)
            continue
        kept.append(fact)
    return kept


def sanitize_vl_description(desc: str) -> str:
    """图片描述后过滤兜底：即使 VL 模型没守规矩，也不让敏感内容进入对话与记忆链路"""
    hits = detect_sensitive(desc or "")
    if hits:
        print(f"[privacy] 图片描述命中敏感规则 {hits}，已替换为提示文本", flush=True)
        return "（这张图片包含疑似敏感的个人信息，为保护隐私不作具体描述。如果你想聊图里的其他内容，可以说说它对你意味着什么。）"
    return desc


# ================= 3. 记忆服务 =================
FREE_MEMORY_LIMIT = int(os.getenv("FREE_MEMORY_LIMIT", str(DEFAULT_FREE_MEMORY_LIMIT)))
AUTO_EXTRACT = os.getenv("AUTO_EXTRACT_MEMORIES", "true").lower() == "true"


def _memory_was_edited(created, updated) -> bool:
    """插入时两个默认时间可能差几毫秒。只有明显晚于创建，才算用户更正过。"""
    if not created or not updated:
        return False
    try:
        return abs((updated - created).total_seconds()) >= 2
    except Exception:
        return str(updated) != str(created)


def _memory_dict(row) -> dict:
    created = row.created_at
    updated = getattr(row, "updated_at", None) or created
    # 前端用 updated_at !== created_at 显示 Corrected。自动抽取不能带这个标记。
    shown_updated = updated if _memory_was_edited(created, updated) else created
    confirmed = memory_is_confirmed(getattr(row, "source", "") or "")
    return {
        "id": row.id,
        "category": row.category,
        "content": row.content,
        "source": row.source,
        "created_at": str(created) if created else None,
        "updated_at": str(shown_updated) if shown_updated else None,
        "confirmed": confirmed,
        "counts": confirmed,
        "status": "confirmed" if confirmed else "pending",
    }


def _group_memories(items):
    groups = {}
    for item in items:
        key = item["category"] if item["category"] in CATEGORY_LABELS else "other"
        groups.setdefault(key, []).append(item)
    return groups


def get_all_memories(client_id: str = "", include_pending: bool = False):
    """返回按分类分组的记忆，供接口与 system prompt 共用。
    默认不含尚未确认的抽取建议，避免提示词把建议当成已确认记忆。
    client_id 提供时只取该用户名下的记忆（数据隔离）"""
    if not DB_READY or not SessionLocal:
        return [], {}
    db = SessionLocal()
    try:
        q = db.query(UserMemory).order_by(UserMemory.id.asc())
        if client_id:
            q = q.filter(UserMemory.client_id == client_id)
        rows = q.all()
        items = [_memory_dict(r) for r in rows]
        if not include_pending:
            items = [item for item in items if item.get("confirmed")]
        return items, _group_memories(items)
    finally:
        db.close()


def _content_bigrams(s: str) -> set:
    cleaned = "".join(ch for ch in (s or "") if ch.isalnum())
    return {cleaned[i:i + 2] for i in range(len(cleaned) - 1)}


def _load_goal_dicts(client_id: str):
    """读取已确认的转型档案和进行中目标。"""
    if not (DB_READY and SessionLocal and client_id):
        return {}, []
    db = SessionLocal()
    try:
        profile_row = db.query(TransitionProfile).filter(
            TransitionProfile.client_id == client_id).first()
        profile = {}
        if profile_row:
            profile = {
                "from_role": profile_row.from_role or "",
                "to_role": profile_row.to_role or "",
                "context_note": profile_row.context_note or "",
                "updated_at": str(profile_row.updated_at) if profile_row.updated_at else None,
            }
        rows = (db.query(CareerGoal)
                .filter(CareerGoal.client_id == client_id,
                        CareerGoal.status == "active")
                .order_by(CareerGoal.updated_at.desc())
                .limit(8).all())
        goals = [{
            "id": row.id, "title": row.title, "detail": row.detail or "",
            "status": row.status, "progress": row.progress, "source": row.source,
        } for row in rows]
        return profile, goals
    except Exception as exc:
        print(f"[goals] 读取目标失败（不影响聊天）: {type(exc).__name__}", flush=True)
        return {}, []
    finally:
        db.close()


def build_system_prompt(char_id: str = DEFAULT_CHAR_ID, user_message: str = "",
                        mode: str = "neutral", client_id: str = "",
                        crisis_level: str = "", locale: str = "zh-CN",
                        career_block: str = ""):
    """角色人设 + 目标优先的记忆 + 已确认目标 + 模式姿态"""
    char_config = CHARACTERS.get(char_id, CHARACTERS[DEFAULT_CHAR_ID])
    base = BASE_PROMPT + "\n\n【你的角色（必须始终以这个身份说话）】\n" + char_config["persona"]
    items, _groups = get_all_memories(client_id)
    picked = select_memories_for_prompt(items, user_message, mode)
    if picked:
        lines = ["\n\n【关于对方的长期记忆（优先目标、工作和事件；只在相关时自然提起）】"]
        for item in picked:
            label = CATEGORY_LABELS.get(item["category"], "其他")
            lines.append(f"- [{label}] {item['content']}")
        lines.append("""【注意】引用记忆要像「想起来了」，不要像报账。没被提到不等于忘记。
- 事件类的未完成事项，合适时可以问一句进展，每轮最多一件。
- 提到过去的事要具体。不要把偏好或甜言蜜语当成主线。""")
        base += "\n".join(lines)
    profile, goals = _load_goal_dicts(client_id)
    base += "\n\n" + format_goals_block(profile, goals)
    if career_block:
        base += "\n\n" + career_block
    stance = MODE_STANCES.get(mode)
    if stance:
        base += "\n\n" + stance
    if crisis_level:
        base += "\n\n" + crisis_prompt_addendum(crisis_level, locale)
    base += "\n\n" + locale_prompt(locale)
    base += "\n\n" + EXIT_RULE
    return base


def is_pro(client_id: str) -> bool:
    if not (DB_READY and SessionLocal and client_id):
        return False
    db = SessionLocal()
    try:
        return db.query(ProSubscription).filter(
            ProSubscription.client_id == client_id,
            ProSubscription.status == "active").first() is not None
    finally:
        db.close()


def extract_memories_async(user_text: str, client_id: str = "", locale: str = ""):
    """聊天后异步抽取建议。未确认前不算记忆，失败完全不影响主流程。"""
    if not (DB_READY and SessionLocal and AUTO_EXTRACT):
        return
    try:
        resp = client_chat.chat.completions.create(
            model="deepseek-chat",
            messages=[{"role": "system", "content": memory_extract_prompt(locale)},
                      {"role": "user", "content": user_text[:500]}],
            temperature=0.1,
            max_tokens=200,
        )
        raw = (resp.choices[0].message.content or "").strip()
        # 容错：去掉可能存在的 ```json 包裹
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw).strip()
        facts = json.loads(raw)
        if not isinstance(facts, list) or not facts:
            return
        # 隐私保护：敏感信息（证件/卡号/密码/诊断/住址等）不写入长期记忆
        facts = filter_sensitive_facts(facts)
        if not facts:
            return
        db = SessionLocal()
        try:
            rows = db.query(UserMemory).filter(UserMemory.client_id == client_id).all()
            existing = {r.content.strip() for r in rows}
            pending = sum(1 for r in rows if not memory_is_confirmed(r.source or ""))
            pro = is_pro(client_id)
            # 建议不占已确认记忆的名额，但免费版的待确认条数仍有上限
            if not pro and pending >= FREE_MEMORY_LIMIT:
                return
            added = 0
            now = datetime.datetime.utcnow()
            for fact in facts[:5]:
                if not isinstance(fact, dict):
                    continue
                if not pro and pending >= FREE_MEMORY_LIMIT:
                    break
                content = str(fact.get("content", "")).strip()
                category = fact.get("category", "other")
                if category not in VALID_CATEGORIES:
                    category = "other"
                if not content or len(content) > 120 or content in existing:
                    continue
                db.add(UserMemory(
                    category=category, content=content, source="suggestion",
                    client_id=client_id, created_at=now, updated_at=now))
                existing.add(content)
                pending += 1
                added += 1
            db.commit()
            if added:
                print(f"[memory] 记下 {added} 条待确认建议", flush=True)
        finally:
            db.close()
    except Exception as e:
        print(f"[memory] 自动抽取跳过（不影响聊天）: {type(e).__name__}: {e}", flush=True)


# ================= 4. 自检接口 =================
def database_url_diag():
    """DATABASE_URL 脱敏诊断：不泄露密码，只报告结构特征"""
    raw = os.getenv("DATABASE_URL") or ""
    if not raw:
        return {"present": False}
    stripped = raw.strip()
    diag = {
        "present": True,
        "length": len(raw),
        "has_surrounding_quotes": raw != stripped and raw[:1] in "\"'",
        "has_whitespace": any(c.isspace() for c in raw),
        "scheme": stripped.split("://", 1)[0] if "://" in stripped else "(缺少 ://)",
        "has_at_sign": "@" in stripped,
        "has_password": urllib.parse.urlparse(stripped).password is not None,
    }
    try:
        u = urllib.parse.urlparse(stripped)
        diag["host"] = u.hostname
        diag["port"] = u.port
        diag["database"] = u.path
    except Exception as e:
        diag["parse_error"] = f"{type(e).__name__}: {e}"
    return diag


def _provided_secret(request: Request, secret: str = "") -> str:
    return (secret or request.headers.get("x-ops-secret") or "").strip()


def _require_diag(request: Request, secret: str = ""):
    """诊断接口必须带 DIAG_SECRET 或 CRON_SECRET。两个都没配则一律拒绝。"""
    got = _provided_secret(request, secret)
    diag = (os.getenv("DIAG_SECRET") or "").strip()
    cron = (os.getenv("CRON_SECRET") or "").strip()
    if ops_secret_ok(got, diag) or ops_secret_ok(got, cron):
        return
    raise HTTPException(status_code=401, detail="诊断接口需要密钥")


@app.get("/api/db-check")
def db_check(request: Request, secret: str = ""):
    _require_diag(request, secret)
    result = {
        "db_ready": DB_READY,
        "db_host": engine.url.host if engine else None,
        "db_name": engine.url.database if engine else None,
        "driver": engine.url.drivername if engine else None,
        "has_database_url": bool(os.getenv("DATABASE_URL")),
        "url_diag": database_url_diag(),
        "error": DB_ERROR or None,
        "row_count": None,
        "last_message": None,
        "write_test": None,
        "memories_count": None,
        "pro_count": None,
        "stripe_configured": bool(STRIPE_SDK_OK and os.getenv("STRIPE_SECRET_KEY")
                                  and os.getenv("STRIPE_PRICE_ID")),
        "search_configured": bool(tavily_key()),
        "tts_configured": bool(sf_tts_key()),
        "ds_tts_configured": bool(ds_tts_key()),
        "style_samples": len(STYLE_SAMPLES),
    }
    if not DB_READY or not SessionLocal:
        return result

    db = SessionLocal()
    try:
        result["row_count"] = db.query(ChatHistory).count()
        result["memories_count"] = db.query(UserMemory).count()
        result["pro_count"] = db.query(ProSubscription).count()
        last = db.query(ChatHistory).order_by(ChatHistory.id.desc()).first()
        if last:
            result["last_message"] = {"id": last.id, "role": last.role,
                                       "content": (last.content or "")[:80],
                                       "timestamp": str(last.timestamp)}
        # 用事务回滚做真实写入测试，不污染线上数据
        db.add(ChatHistory(character="__db_check__", role="user", content="connectivity test"))
        db.flush()
        db.rollback()
        result["write_test"] = "ok"
    except Exception as e:
        db.rollback()
        result["write_test"] = f"failed: {type(e).__name__}: {e}"
    finally:
        db.close()
    return result


@app.get("/api/tts-diagnose")
def tts_diagnose(request: Request, secret: str = ""):
    """TTS 引擎线上自检：只返回脱敏指纹 + 真实探测结果，绝不输出完整密钥。
    必须带诊断密钥。

    用于排查「环境变量明明显示已配置，但声音仍是 Edge 兜底」这类问题。
    """
    _require_diag(request, secret)
    import time
    out = {}

    # ---- 阿里百炼 ----
    raw_ds = os.getenv("DASHSCOPE_API_KEY") or ""
    k_ds = ds_tts_key()
    ds = {
        "present": bool(raw_ds),
        "raw_len": len(raw_ds),
        "clean_len": len(k_ds),
        "prefix": k_ds[:8] if k_ds else "",
        "suffix": k_ds[-6:] if k_ds else "",
        "starts_with_sk": k_ds.startswith("sk-"),
        "has_stray_quotes": ('"' in raw_ds or "'" in raw_ds),
        "has_whitespace": any(c.isspace() for c in raw_ds),
        "quote_was_stripped": len(raw_ds) != len(k_ds),
    }
    if k_ds:
        try:
            t0 = time.time()
            r = requests.post(
                dashscope_http_base() + "/api/v1/services/audio/tts/SpeechSynthesizer",
                headers={"Authorization": f"Bearer {k_ds}",
                         "Content-Type": "application/json"},
                json={"model": "cosyvoice-v2",
                      "input": {"text": "自检", "voice": "longxiaoxia_v2",
                                "format": "mp3", "sample_rate": 44100}},
                timeout=30)
            ds["probe_status"] = r.status_code
            ds["probe_ok"] = r.status_code == 200
            ds["probe_ms"] = int((time.time() - t0) * 1000)
            if r.status_code != 200:
                ds["probe_body"] = r.text[:220]
        except Exception as e:
            ds["probe_error"] = f"{type(e).__name__}: {e}"
    out["dashscope"] = ds

    # ---- SiliconFlow ----
    k_sf = sf_tts_key()
    sf = {"present": bool(k_sf), "len": len(k_sf),
          "prefix": k_sf[:6] if k_sf else "",
          "enabled": sf_tts_enabled()}
    if k_sf and sf["enabled"]:
        try:
            r = requests.post(
                "https://api.siliconflow.cn/v1/audio/speech",
                headers={"Authorization": f"Bearer {k_sf}",
                         "Content-Type": "application/json"},
                json={"model": "FunAudioLLM/CosyVoice2-0.5B",
                      "input": "自检", "voice": "FunAudioLLM/CosyVoice2-0.5B:anna",
                      "response_format": "mp3"},
                timeout=30)
            sf["probe_status"] = r.status_code
            sf["probe_ok"] = r.status_code == 200
            if r.status_code != 200:
                sf["probe_body"] = r.text[:220]
        except Exception as e:
            sf["probe_error"] = f"{type(e).__name__}: {e}"
    out["siliconflow"] = sf

    out["effective_engine"] = ("dashscope" if ds.get("probe_ok")
                               else "siliconflow" if (sf.get("enabled") and sf.get("probe_ok"))
                               else "edge-tts (兜底)")
    return out


# ================= 4.5 北极星指标埋点 =================
# 危机识别已改到 companion_career.detect_crisis，不再用过宽的子串列表。


def log_event(client_id: str, event: str, meta: str = ""):
    """轻量事件写入：任何失败都不影响主流程"""
    if not (DB_READY and SessionLocal and client_id):
        return
    db = SessionLocal()
    try:
        db.add(EventLog(client_id=client_id[:64], event=event[:32],
                        meta=(meta or "")[:120]))
        db.commit()
    except Exception as e:
        db.rollback()
        print(f"[metrics] 事件写入失败（不影响主流程）: {type(e).__name__}", flush=True)
    finally:
        db.close()


class TrackRequest(BaseModel):
    client_id: str
    event: str
    meta: str = ""


@app.post("/api/track")
def track(req: TrackRequest):
    """前端埋点入口。落地页的试用和注册点击与 page_view 同样入库。"""
    allowed = {
        "session_start", "page_view", "voice_preview", "character_switch",
        "trial_click", "register_click",
    }
    if req.event not in allowed:
        return {"status": "ignored", "message": f"事件 {req.event} 不在白名单"}
    log_event(req.client_id, req.event, req.meta)
    return {"status": "success"}


@app.get("/api/metrics")
def metrics(request: Request, secret: str = ""):
    """北极星指标汇总。需要诊断密钥，避免把用量和危机计数摊在公网。"""
    _require_diag(request, secret)
    result = {
        "db_ready": DB_READY,
        "users_total": None,
        "dau_today": None,
        "messages_total": None,
        "messages_today": None,
        "d7_retention_rate": None,
        "d7_cohort_size": 0,
        "crisis_flags_30d": None,
        "note": "d7_retention 为近似口径：7-10 天前首次出现的用户中，最近 3 天仍有事件的比例",
    }
    if not (DB_READY and SessionLocal):
        return result

    now = datetime.datetime.utcnow()
    db = SessionLocal()
    try:
        result["users_total"] = db.query(func.count(func.distinct(EventLog.client_id))).scalar()
        result["dau_today"] = (db.query(func.count(func.distinct(EventLog.client_id)))
                               .filter(EventLog.created_at >= now - datetime.timedelta(days=1))
                               .scalar())
        result["messages_total"] = db.query(ChatHistory).filter(
            ChatHistory.role == "user").count()
        result["messages_today"] = db.query(ChatHistory).filter(
            ChatHistory.role == "user",
            ChatHistory.timestamp >= now - datetime.timedelta(days=1)).count()

        # D7 近似留存：先按用户取首次出现时间，取 7-10 天前的新客，看最近 3 天是否回流
        first_seen = dict(db.query(
            EventLog.client_id, func.min(EventLog.created_at)
        ).group_by(EventLog.client_id).all())
        cohort = [cid for cid, ts in first_seen.items()
                  if ts and datetime.timedelta(days=7) <= now - ts <= datetime.timedelta(days=10)]
        result["d7_cohort_size"] = len(cohort)
        if cohort:
            active = (db.query(func.count(func.distinct(EventLog.client_id)))
                      .filter(EventLog.client_id.in_(cohort),
                              EventLog.created_at >= now - datetime.timedelta(days=3))
                      .scalar())
            result["d7_retention_rate"] = round(active / len(cohort), 3)

        result["crisis_flags_30d"] = db.query(EventLog).filter(
            EventLog.event == "crisis_flag",
            EventLog.created_at >= now - datetime.timedelta(days=30)).count()
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
    finally:
        db.close()
    return result


# ================= 5. 记忆管理接口 =================
def _memory_plan(client_id: str, total: int, english: bool = False) -> dict:
    pro = is_pro(client_id)
    if english:
        note = (
            f"The free plan stores up to {FREE_MEMORY_LIMIT} memories. "
            "Pro (¥39.9 per month) has no memory cap, a longer goal lookback, and a fuller export."
        )
    else:
        note = (
            f"免费版最多保存 {FREE_MEMORY_LIMIT} 条记忆。"
            f"Pro（{PRO_PRICE_LABEL}）不限条数，并包含更长的目标回顾和更完整的数据导出。"
        )
    return {
        # limit 保持「免费档上限」这个旧字段，避免旧前端把 null 当成 0
        "limit": FREE_MEMORY_LIMIT,
        "free_limit": FREE_MEMORY_LIMIT,
        "is_pro": pro,
        "usage": total,
        "effective_limit": None if pro else FREE_MEMORY_LIMIT,
        "cap_reached": (not pro) and total >= FREE_MEMORY_LIMIT,
        "plan_note": note,
    }


@app.get("/api/memories")
def list_memories(request: Request, locale: str = ""):
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    if not DB_READY:
        body = {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready."), "memories": [],
                "groups": {}, "labels": CATEGORY_LABELS, "total": 0}
        body.update(_memory_plan(user.client_id, 0, english))
        return body
    items, _groups = get_all_memories(user.client_id, include_pending=True)
    confirmed = [item for item in items if item.get("confirmed")]
    pending = [item for item in items if not item.get("confirmed")]
    groups = _group_memories(confirmed)
    body = {"status": "success", "memories": confirmed, "groups": groups,
            "suggestions": pending, "labels": CATEGORY_LABELS, "total": len(confirmed)}
    body.update(_memory_plan(user.client_id, len(confirmed), english))
    return body


@app.post("/api/memories")
def add_memory(req: MemoryCreate, request: Request, locale: str = ""):
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    if not DB_READY or not SessionLocal:
        return {"status": "error", "message": _copy(
            english, "数据库未就绪，无法保存记忆", "Database is not ready, so the memory was not saved.")}
    content = (req.content or "").strip()
    if not content:
        return {"status": "error", "message": _copy(english, "记忆内容不能为空", "Memory text cannot be empty.")}
    if len(content) > 120:
        return {"status": "error", "message": _copy(
            english, "记忆内容请控制在 120 字以内", "Keep the memory within 120 characters.")}
    # 隐私保护：证件号/银行卡/密码/验证码等不建议存入长期记忆
    hits = detect_sensitive(content)
    if hits:
        return {"status": "error", "code": "SENSITIVE_BLOCKED",
                "message": _copy(
                    english,
                    "这条内容包含疑似敏感个人信息（证件号/卡号/密码等），为保护隐私不保存在记忆里。",
                    "This looks like sensitive personal information, such as an ID, card number, or password, so it was not saved.")}
    category = req.category if req.category in VALID_CATEGORIES else "other"
    db = SessionLocal()
    try:
        count = db.query(UserMemory).filter(
            UserMemory.client_id == user.client_id).count()
        # Free 用户有记忆条数上限，Pro 解锁无限
        if not is_pro(user.client_id) and count >= FREE_MEMORY_LIMIT:
            return {"status": "error", "code": "LIMIT_REACHED",
                    "message": (
                        f"The free plan stores up to {FREE_MEMORY_LIMIT} memories. "
                        "Pro (¥39.9 per month) removes that cap and includes a longer goal lookback and a fuller export."
                        if english else
                        f"免费版最多保存 {FREE_MEMORY_LIMIT} 条记忆。"
                        f"Pro（{PRO_PRICE_LABEL}）不限条数，并包含更长的目标回顾和完整导出。"
                    ),
                    "limit": FREE_MEMORY_LIMIT,
                    "usage": count,
                    "is_pro": False}
        dup = (db.query(UserMemory)
               .filter(UserMemory.client_id == user.client_id,
                       UserMemory.content == content).first())
        if dup:
            return {"status": "error", "message": _copy(
                english, "这条记忆已经存在啦", "This memory is already saved.")}
        now = datetime.datetime.utcnow()
        row = UserMemory(category=category, content=content, source="manual",
                         client_id=user.client_id, created_at=now, updated_at=now)
        db.add(row)
        db.commit()
        db.refresh(row)
        return {"status": "success", "memory": _memory_dict(row)}
    except Exception:
        db.rollback()
        print(f"[memory] 新增失败: {traceback.format_exc()}", flush=True)
        return {"status": "error", "message": _copy(english, "记忆保存失败", "Could not save the memory.")}
    finally:
        db.close()


@app.patch("/api/memories/{memory_id}")
def update_memory(memory_id: int, req: MemoryUpdate, request: Request, locale: str = ""):
    """用户纠正一条记忆。来源字段保留，更新时间会变。"""
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    if not DB_READY or not SessionLocal:
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready.")}
    db = SessionLocal()
    try:
        row = (db.query(UserMemory)
               .filter(UserMemory.id == memory_id,
                       UserMemory.client_id == user.client_id).first())
        if not row:
            return {"status": "error", "message": _copy(english, "记忆不存在", "Memory not found.")}
        if req.content is not None:
            content = req.content.strip()
            if not content:
                return {"status": "error", "message": _copy(english, "记忆内容不能为空", "Memory text cannot be empty.")}
            if len(content) > 120:
                return {"status": "error", "message": _copy(
                    english, "记忆内容请控制在 120 字以内", "Keep the memory within 120 characters.")}
            if detect_sensitive(content):
                return {"status": "error", "code": "SENSITIVE_BLOCKED",
                        "message": _copy(
                            english,
                            "这条内容包含疑似敏感个人信息，为保护隐私不保存在记忆里。",
                            "This looks like sensitive personal information, so it was not saved.")}
            dup = (db.query(UserMemory)
                   .filter(UserMemory.client_id == user.client_id,
                           UserMemory.content == content,
                           UserMemory.id != row.id).first())
            if dup:
                return {"status": "error", "message": _copy(
                    english, "这条记忆已经存在啦", "This memory is already saved.")}
            row.content = content
        if req.category is not None:
            row.category = req.category if req.category in VALID_CATEGORIES else "other"
        # 用户改过的建议才算确认，并允许界面显示更正时间
        if not memory_is_confirmed(row.source or ""):
            if not is_pro(user.client_id):
                confirmed_count = db.query(UserMemory).filter(
                    UserMemory.client_id == user.client_id,
                    UserMemory.source != "suggestion").count()
                if confirmed_count >= FREE_MEMORY_LIMIT:
                    db.rollback()
                    return {"status": "error", "code": "LIMIT_REACHED",
                            "message": _memory_plan(user.client_id, confirmed_count, english)["plan_note"]}
            row.source = "auto"
        row.updated_at = datetime.datetime.utcnow()
        db.commit()
        db.refresh(row)
        return {"status": "success", "memory": _memory_dict(row)}
    except Exception:
        db.rollback()
        print(f"[memory] 修改失败: {traceback.format_exc()}", flush=True)
        return {"status": "error", "message": _copy(english, "修改失败", "Could not update the memory.")}
    finally:
        db.close()


@app.post("/api/memories/{memory_id}/confirm")
def confirm_memory(memory_id: int, request: Request, locale: str = ""):
    """用户确认一条抽取建议后，它才计入记忆，并进入之后的回复。"""
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    if not DB_READY or not SessionLocal:
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready.")}
    db = SessionLocal()
    try:
        row = (db.query(UserMemory)
               .filter(UserMemory.id == memory_id,
                       UserMemory.client_id == user.client_id).first())
        if not row:
            return {"status": "error", "message": _copy(english, "记忆不存在", "Memory not found.")}
        if memory_is_confirmed(row.source or ""):
            return {"status": "success", "memory": _memory_dict(row)}
        if not is_pro(user.client_id):
            confirmed_count = db.query(UserMemory).filter(
                UserMemory.client_id == user.client_id,
                UserMemory.source != "suggestion").count()
            if confirmed_count >= FREE_MEMORY_LIMIT:
                db.rollback()
                return {"status": "error", "code": "LIMIT_REACHED",
                        "message": _memory_plan(user.client_id, confirmed_count, english)["plan_note"]}
        row.source = "auto"
        # 确认不是更正。创建时间和更新时间保持一致，界面才不会写成 Corrected。
        row.updated_at = row.created_at or datetime.datetime.utcnow()
        db.commit()
        db.refresh(row)
        return {"status": "success", "memory": _memory_dict(row)}
    except Exception:
        db.rollback()
        return {"status": "error", "message": _copy(english, "记忆保存失败", "Could not save the memory.")}
    finally:
        db.close()


@app.delete("/api/memories/{memory_id}")
def delete_memory(memory_id: int, request: Request, locale: str = ""):
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    if not DB_READY or not SessionLocal:
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready.")}
    db = SessionLocal()
    try:
        row = (db.query(UserMemory)
               .filter(UserMemory.id == memory_id,
                       UserMemory.client_id == user.client_id).first())
        if not row:
            return {"status": "error", "message": _copy(english, "记忆不存在", "Memory not found.")}
        db.delete(row)
        db.commit()
        return {"status": "success", "deleted_id": memory_id}
    except Exception:
        db.rollback()
        return {"status": "error", "message": _copy(english, "删除失败", "Could not delete the memory.")}
    finally:
        db.close()


@app.get("/api/history")
def get_history(request: Request, limit: int = 30, character_id: str = DEFAULT_CHAR_ID):
    """前端启动时加载历史消息（仅本人 + 每日早安），直观呈现「永久记忆」"""
    user = require_user(request)
    if not DB_READY or not SessionLocal:
        return {"status": "success", "messages": []}
    db = SessionLocal()
    try:
        # 已下架角色的旧记录仍按原 id 读出，不删、也不并进晴的新对话。
        rows = (db.query(ChatHistory)
                .filter(ChatHistory.character == character_id,
                        ChatHistory.client_id == user.client_id,
                        ChatHistory.content.isnot(None))
                .order_by(ChatHistory.id.desc()).limit(min(max(limit, 1), 100)).all())
        rows.reverse()
        return {"status": "success", "messages": [
            {"id": r.id, "role": r.role, "content": r.content,
             "timestamp": str(r.timestamp),
             "is_greeting": bool(r.content.startswith("【早安】"))}
            for r in rows
        ]}
    finally:
        db.close()


# ================= 5.5 转型目标、回顾、导出 =================
class TransitionUpdate(BaseModel):
    from_role: Optional[str] = None
    to_role: Optional[str] = None
    context_note: Optional[str] = None


class GoalCreate(BaseModel):
    title: str
    detail: str = ""
    status: str = "active"
    progress: int = 0


class GoalPatch(BaseModel):
    title: Optional[str] = None
    detail: Optional[str] = None
    status: Optional[str] = None
    progress: Optional[int] = None


class CheckInCreate(BaseModel):
    note: str = ""
    progress: Optional[int] = None


class ProposalApply(BaseModel):
    action: str
    goal_id: Optional[int] = None
    title: Optional[str] = None
    progress: Optional[int] = None
    note: str = ""


class AccountDelete(BaseModel):
    confirm: bool = False
    password: str = ""
    scope: str = "data"    # data=只删陪伴数据；account=连账号一起删


def _clip_text(value: str, limit: int) -> str:
    return (value or "").strip()[:limit]


def _goal_dict(row, checkins=None) -> dict:
    data = {
        "id": row.id,
        "title": row.title,
        "detail": row.detail or "",
        "status": row.status,
        "progress": int(row.progress or 0),
        "source": row.source,
        "created_at": str(row.created_at) if row.created_at else None,
        "updated_at": str(row.updated_at) if row.updated_at else None,
    }
    if checkins is not None:
        data["checkins"] = checkins
    return data


def _checkin_dict(row, title: str = "") -> dict:
    return {
        "id": row.id,
        "goal_id": row.goal_id,
        "goal_title": title,
        "note": row.note or "",
        "progress": row.progress,
        "source": row.source,
        "created_at": str(row.created_at) if row.created_at else None,
    }


def _goal_limits(client_id: str, english: bool = False) -> dict:
    pro = is_pro(client_id)
    if english:
        note = (
            f"The free plan allows {FREE_ACTIVE_GOAL_LIMIT} active goals and a {FREE_LOOKBACK_DAYS}-day lookback. "
            f"Pro (¥39.9 per month) allows {PRO_ACTIVE_GOAL_LIMIT} active goals, "
            f"a {PRO_LOOKBACK_DAYS}-day lookback, and a fuller chat export."
        )
    else:
        note = (
            f"免费版最多 {FREE_ACTIVE_GOAL_LIMIT} 个进行中的目标，回顾 {FREE_LOOKBACK_DAYS} 天。"
            f"Pro（{PRO_PRICE_LABEL}）最多 {PRO_ACTIVE_GOAL_LIMIT} 个进行中目标，"
            f"回顾 {PRO_LOOKBACK_DAYS} 天，并导出更完整的对话。"
        )
    return {
        "is_pro": pro,
        "active_goal_limit": PRO_ACTIVE_GOAL_LIMIT if pro else FREE_ACTIVE_GOAL_LIMIT,
        "free_active_goal_limit": FREE_ACTIVE_GOAL_LIMIT,
        "pro_active_goal_limit": PRO_ACTIVE_GOAL_LIMIT,
        "pro_price": PRO_PRICE_LABEL,
        "plan_note": note,
    }


def _owned_goal(db, user, goal_id: int):
    return (db.query(CareerGoal)
            .filter(CareerGoal.id == goal_id, CareerGoal.client_id == user.client_id)
            .first())


@app.get("/api/product")
def product_info(request: Request, locale: str = ""):
    """公开的产品说明。不含密钥。locale 或 Accept-Language 决定免责声明和求助资源。"""
    loc = resolve_locale(locale, request.headers.get("accept-language", ""))
    return {
        "status": "success",
        "name": "AI Companion",
        "version": APP_VERSION,
        "positioning": (
            "An AI companion for adults changing careers: memory you can check, goals you can correct, and support when you feel low."
            if loc == "en" else
            "为职业转型期的人提供的 AI 陪伴：记得住的目标、可核对的记忆、低落时托住。"
        ),
        "locale": loc,
        "disclaimer": disclaimer_for_locale(loc),
        "ai_disclosure": ai_disclosure_for_locale(loc),
        "can_auto_notify_emergency_contact": False,
        "auto_notify_reason": CANNOT_NOTIFY_EN if loc == "en" else CANNOT_NOTIFY,
        "crisis_resources": resources_for_locale(loc),
        "free_memory_limit": FREE_MEMORY_LIMIT,
        **price_public_fields(),
        "voice_policy": {
            "free_engine": "edge",
            "pro_engine": "cosyvoice",
            "pro_monthly_limit_chars": pro_tts_char_limit(),
            "clone_requires_pro": True,
            "period_timezone": "account timezone, otherwise Asia/Shanghai",
        },
        "pro_includes": (
            [
                "Unlimited long-term memory",
                f"Goal lookback up to {PRO_LOOKBACK_DAYS} days",
                "A fuller chat export",
                f"{pro_tts_char_limit()} CosyVoice characters a month, then the system voice",
            ] if loc == "en" else [
                "不限条数的长期记忆",
                f"最长 {PRO_LOOKBACK_DAYS} 天的目标回顾",
                "更完整的对话导出",
                f"每月 {pro_tts_char_limit()} 字 CosyVoice，用完后当月改用系统语音",
            ]
        ),
        "not_included": (
            ["Sexual content", "Gacha", "A character marketplace", "Ads"]
            if loc == "en" else
            ["成人内容", "抽卡", "角色市场", "广告"]
        ),
        "docs_enabled": bool(_DOCS_ON),
    }


@app.get("/api/transition")
def get_transition(request: Request, locale: str = ""):
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready."),
                "transition": {}, "goals": []}
    db = SessionLocal()
    try:
        profile_row = db.query(TransitionProfile).filter(
            TransitionProfile.client_id == user.client_id).first()
        transition = {
            "from_role": profile_row.from_role if profile_row else "",
            "to_role": profile_row.to_role if profile_row else "",
            "context_note": profile_row.context_note if profile_row else "",
            "updated_at": str(profile_row.updated_at) if profile_row and profile_row.updated_at else None,
        }
        goals = (db.query(CareerGoal)
                 .filter(CareerGoal.client_id == user.client_id)
                 .order_by(CareerGoal.updated_at.desc()).all())
        payload_goals = []
        for goal in goals:
            checkins = (db.query(GoalCheckIn)
                        .filter(GoalCheckIn.goal_id == goal.id,
                                GoalCheckIn.client_id == user.client_id)
                        .order_by(GoalCheckIn.id.desc()).limit(20).all())
            payload_goals.append(_goal_dict(
                goal, [_checkin_dict(row, goal.title) for row in reversed(checkins)]))
        body = {"status": "success", "transition": transition, "goals": payload_goals}
        body.update(_goal_limits(user.client_id, english))
        return body
    finally:
        db.close()


@app.put("/api/transition")
def put_transition(req: TransitionUpdate, request: Request, locale: str = ""):
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready.")}
    db = SessionLocal()
    try:
        row = db.query(TransitionProfile).filter(
            TransitionProfile.client_id == user.client_id).first()
        if not row:
            row = TransitionProfile(client_id=user.client_id)
            db.add(row)
        if req.from_role is not None:
            row.from_role = _clip_text(req.from_role, 80)
        if req.to_role is not None:
            row.to_role = _clip_text(req.to_role, 80)
        if req.context_note is not None:
            row.context_note = _clip_text(req.context_note, 800)
        row.updated_at = datetime.datetime.utcnow()
        db.commit()
        db.refresh(row)
        return {"status": "success", "transition": {
            "from_role": row.from_role, "to_role": row.to_role,
            "context_note": row.context_note, "updated_at": str(row.updated_at),
        }}
    except Exception:
        db.rollback()
        print(f"[goals] 方向保存失败: {traceback.format_exc()}", flush=True)
        return {"status": "error", "message": _copy(
            english, "方向保存失败", "Could not save the direction.")}
    finally:
        db.close()


@app.post("/api/goals")
def create_goal(req: GoalCreate, request: Request, locale: str = ""):
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    title = _clip_text(req.title, 80)
    if not title:
        return {"status": "error", "message": _copy(english, "目标标题不能为空", "The goal title cannot be empty.")}
    status = req.status if req.status in GOAL_STATUSES else "active"
    progress = max(0, min(100, int(req.progress or 0)))
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready.")}
    db = SessionLocal()
    try:
        if status == "active":
            active = db.query(CareerGoal).filter(
                CareerGoal.client_id == user.client_id,
                CareerGoal.status == "active").count()
            limit = _goal_limits(user.client_id, english)["active_goal_limit"]
            if active >= limit:
                return {"status": "error", "code": "GOAL_LIMIT",
                        "message": _goal_limits(user.client_id, english)["plan_note"],
                        "limit": limit}
        now = datetime.datetime.utcnow()
        row = CareerGoal(
            client_id=user.client_id, title=title,
            detail=_clip_text(req.detail, 500), status=status, progress=progress,
            source="user", created_at=now, updated_at=now,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return {"status": "success", "goal": _goal_dict(row, [])}
    except Exception:
        db.rollback()
        return {"status": "error", "message": _copy(english, "目标保存失败", "Could not save the goal.")}
    finally:
        db.close()


@app.patch("/api/goals/{goal_id}")
def patch_goal(goal_id: int, req: GoalPatch, request: Request, locale: str = ""):
    """用户直接改正目标。这是纠正模型或自己记错时的入口。"""
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready.")}
    db = SessionLocal()
    try:
        row = _owned_goal(db, user, goal_id)
        if not row:
            return {"status": "error", "message": _copy(english, "目标不存在", "Goal not found.")}
        if req.title is not None:
            title = _clip_text(req.title, 80)
            if not title:
                return {"status": "error", "message": _copy(english, "目标标题不能为空", "The goal title cannot be empty.")}
            row.title = title
        if req.detail is not None:
            row.detail = _clip_text(req.detail, 500)
        if req.status is not None:
            if req.status not in GOAL_STATUSES:
                return {"status": "error", "message": _copy(
                    english, "状态只能是 active、paused、done、dropped",
                    "Status must be active, paused, done, or dropped.")}
            if req.status == "active" and row.status != "active":
                active = db.query(CareerGoal).filter(
                    CareerGoal.client_id == user.client_id,
                    CareerGoal.status == "active").count()
                limit = _goal_limits(user.client_id, english)["active_goal_limit"]
                if active >= limit:
                    return {"status": "error", "code": "GOAL_LIMIT",
                            "message": _goal_limits(user.client_id, english)["plan_note"]}
            row.status = req.status
        if req.progress is not None:
            row.progress = max(0, min(100, int(req.progress)))
        row.source = "user"
        row.updated_at = datetime.datetime.utcnow()
        db.commit()
        db.refresh(row)
        return {"status": "success", "goal": _goal_dict(row)}
    except Exception:
        db.rollback()
        return {"status": "error", "message": _copy(english, "目标更新失败", "Could not update the goal.")}
    finally:
        db.close()


@app.delete("/api/goals/{goal_id}")
def delete_goal(goal_id: int, request: Request, locale: str = ""):
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready.")}
    db = SessionLocal()
    try:
        row = _owned_goal(db, user, goal_id)
        if not row:
            return {"status": "error", "message": _copy(english, "目标不存在", "Goal not found.")}
        db.query(GoalCheckIn).filter(
            GoalCheckIn.goal_id == row.id, GoalCheckIn.client_id == user.client_id).delete()
        db.delete(row)
        db.commit()
        return {"status": "success", "deleted_id": goal_id}
    except Exception:
        db.rollback()
        return {"status": "error", "message": _copy(english, "目标删除失败", "Could not delete the goal.")}
    finally:
        db.close()


@app.post("/api/goals/{goal_id}/checkins")
def add_checkin(goal_id: int, req: CheckInCreate, request: Request, locale: str = ""):
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    note = _clip_text(req.note, 500)
    if not note and req.progress is None:
        return {"status": "error", "message": _copy(
            english, "写一句进展，或给出新的进度", "Write a progress note, or set a new progress value.")}
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready.")}
    db = SessionLocal()
    try:
        goal = _owned_goal(db, user, goal_id)
        if not goal:
            return {"status": "error", "message": _copy(english, "目标不存在", "Goal not found.")}
        progress = goal.progress
        if req.progress is not None:
            progress = max(0, min(100, int(req.progress)))
            goal.progress = progress
            goal.updated_at = datetime.datetime.utcnow()
        row = GoalCheckIn(
            goal_id=goal.id, client_id=user.client_id, note=note,
            progress=progress, source="user",
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return {"status": "success", "checkin": _checkin_dict(row, goal.title),
                "goal": _goal_dict(goal)}
    except Exception:
        db.rollback()
        return {"status": "error", "message": _copy(english, "进展保存失败", "Could not save the check-in.")}
    finally:
        db.close()


@app.post("/api/goals/apply")
def apply_goal_proposal(req: ProposalApply, request: Request, locale: str = ""):
    """用户确认或改正一条模型建议后，才写入目标。"""
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    proposal, _msg = normalize_goal_proposal({
        "action": req.action, "goal_id": req.goal_id, "title": req.title,
        "progress": req.progress, "note": req.note,
    })
    if not proposal:
        return {"status": "error", "message": _copy(
            english, "这条建议不完整，没有写入", "This suggestion is incomplete, so it was not saved.")}
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready.")}
    db = SessionLocal()
    try:
        now = datetime.datetime.utcnow()
        if proposal["action"] == "create":
            active = db.query(CareerGoal).filter(
                CareerGoal.client_id == user.client_id,
                CareerGoal.status == "active").count()
            limit = _goal_limits(user.client_id, english)["active_goal_limit"]
            if active >= limit:
                return {"status": "error", "code": "GOAL_LIMIT",
                        "message": _goal_limits(user.client_id, english)["plan_note"]}
            goal = CareerGoal(
                client_id=user.client_id, title=proposal["title"],
                detail=_clip_text(proposal["note"], 500), status="active",
                progress=proposal["progress"] if proposal["progress"] is not None else 0,
                source="confirmed", created_at=now, updated_at=now,
            )
            db.add(goal)
            db.commit()
            db.refresh(goal)
            if proposal["note"]:
                db.add(GoalCheckIn(
                    goal_id=goal.id, client_id=user.client_id,
                    note=proposal["note"], progress=goal.progress, source="confirmed",
                ))
                db.commit()
            return {"status": "success", "goal": _goal_dict(goal)}
        goal = _owned_goal(db, user, proposal["goal_id"])
        if not goal:
            return {"status": "error", "message": _copy(
                english, "目标不存在，建议没有写入", "Goal not found, so the suggestion was not saved.")}
        if proposal["progress"] is not None:
            goal.progress = proposal["progress"]
        goal.source = "confirmed"
        goal.updated_at = now
        db.add(GoalCheckIn(
            goal_id=goal.id, client_id=user.client_id,
            note=proposal["note"], progress=goal.progress, source="confirmed",
        ))
        db.commit()
        db.refresh(goal)
        return {"status": "success", "goal": _goal_dict(goal)}
    except Exception:
        db.rollback()
        return {"status": "error", "message": _copy(
            english, "建议没有写入", "The suggestion was not saved.")}
    finally:
        db.close()


@app.get("/api/transition/lookback")
def transition_lookback(request: Request, days: int = 30, locale: str = ""):
    """用目标、进展、记忆和对话条数拼一段回顾，不写空泛口号。"""
    user = require_user(request)
    loc = _viewer_locale(request, user, locale)
    english = loc == "en"
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready.")}
    pro = is_pro(user.client_id)
    max_days = PRO_LOOKBACK_DAYS if pro else FREE_LOOKBACK_DAYS
    requested = max(1, int(days or FREE_LOOKBACK_DAYS))
    used_days = min(requested, max_days)
    since = datetime.datetime.utcnow() - datetime.timedelta(days=used_days)
    db = SessionLocal()
    try:
        profile_row = db.query(TransitionProfile).filter(
            TransitionProfile.client_id == user.client_id).first()
        profile = {
            "from_role": profile_row.from_role if profile_row else "",
            "to_role": profile_row.to_role if profile_row else "",
            "context_note": profile_row.context_note if profile_row else "",
        }
        checkin_rows = (db.query(GoalCheckIn)
                        .filter(GoalCheckIn.client_id == user.client_id,
                                GoalCheckIn.created_at >= since)
                        .order_by(GoalCheckIn.id.asc()).all())
        if not pro:
            checkin_rows = checkin_rows[-10:]
        goal_rows = (db.query(CareerGoal)
                     .filter(CareerGoal.client_id == user.client_id)
                     .order_by(CareerGoal.id.asc()).all())
        titles = {row.id: row.title for row in goal_rows}
        touched_ids = {row.goal_id for row in checkin_rows}
        window_goals = []
        for row in goal_rows:
            created = row.created_at or datetime.datetime.utcnow()
            updated = row.updated_at or created
            if row.id in touched_ids or created >= since or updated >= since:
                window_goals.append(row)
        memory_rows = (db.query(UserMemory)
                       .filter(UserMemory.client_id == user.client_id,
                               UserMemory.created_at >= since,
                               UserMemory.source != "suggestion",
                               UserMemory.category.in_(
                                   ["goal", "work", "event", "transition", "learning", "pitfall"]))
                       .order_by(UserMemory.id.asc()).all())
        message_count = (db.query(ChatHistory)
                         .filter(ChatHistory.client_id == user.client_id,
                                 ChatHistory.role == "user",
                                 ChatHistory.timestamp >= since).count())
        quotes = []
        if pro:
            quote_rows = (db.query(ChatHistory)
                          .filter(ChatHistory.client_id == user.client_id,
                                  ChatHistory.role == "user",
                                  ChatHistory.timestamp >= since,
                                  ChatHistory.content.isnot(None))
                          .order_by(ChatHistory.id.desc()).limit(8).all())
            quotes = [{
                "timestamp": str(row.timestamp) if row.timestamp else None,
                "content": (row.content or "")[:80],
            } for row in reversed(quote_rows)]
        goal_payload = [_goal_dict(row) for row in window_goals]
        checkin_payload = [_checkin_dict(row, titles.get(row.goal_id, "")) for row in checkin_rows]
        memory_payload = [_memory_dict(row) for row in memory_rows]
        narrative = build_lookback_narrative(
            used_days, profile, goal_payload, checkin_payload,
            [row.content for row in memory_rows], message_count, locale=loc,
        )
        timeline = []
        for row in window_goals:
            timeline.append({
                "at": str(row.created_at) if row.created_at else None,
                "kind": "goal",
                "text": (f"Wrote the goal \"{row.title}\"" if english
                         else f"写下目标「{row.title}」"),
            })
        for row in checkin_rows:
            timeline.append({
                "at": str(row.created_at) if row.created_at else None,
                "kind": "checkin",
                "text": (
                    f"{titles.get(row.goal_id, 'Goal')}: {row.note or ''}" if english
                    else f"{titles.get(row.goal_id, '目标')}：{row.note or ''}"
                ),
            })
        for row in memory_rows:
            timeline.append({
                "at": str(row.created_at) if row.created_at else None,
                "kind": "memory",
                "text": row.content,
            })
        timeline.sort(key=lambda item: item.get("at") or "")
        return {
            "status": "success",
            "days": used_days,
            "requested_days": requested,
            "clamped": requested != used_days,
            "is_pro": pro,
            "transition": profile,
            "goals": goal_payload,
            "checkins": checkin_payload,
            "memories": memory_payload,
            "message_count": message_count,
            "quotes": quotes,
            "timeline": timeline,
            "narrative": narrative,
            "analysis": lookback_analysis(
                [_goal_dict(row) for row in goal_rows], checkin_payload, loc),
            "plan_note": _goal_limits(user.client_id, english)["plan_note"],
        }
    finally:
        db.close()


def _career_documents(client_id: str) -> list:
    if not (DB_READY and SessionLocal and client_id):
        return []
    db = SessionLocal()
    try:
        rows = (db.query(CareerDocument)
                .filter(CareerDocument.client_id == client_id)
                .order_by(CareerDocument.id.desc()).limit(8).all())
        return [{
            "id": row.id, "kind": row.kind, "filename": row.filename,
            "text": row.text or "",
        } for row in rows]
    finally:
        db.close()


def _career_checkins(client_id: str) -> list:
    if not (DB_READY and SessionLocal and client_id):
        return []
    db = SessionLocal()
    try:
        goals = {row.id: row.title for row in db.query(CareerGoal).filter(
            CareerGoal.client_id == client_id).all()}
        rows = (db.query(GoalCheckIn)
                .filter(GoalCheckIn.client_id == client_id)
                .order_by(GoalCheckIn.id.desc()).limit(8).all())
        return [_checkin_dict(row, goals.get(row.goal_id, "")) for row in rows]
    finally:
        db.close()


def _career_for_turn(client_id: str, question: str, locale: str) -> dict:
    profile, goals = _load_goal_dicts(client_id)
    memories, _groups = get_all_memories(client_id)
    documents = _career_documents(client_id)
    return build_career_result(
        question, profile, goals, _career_checkins(client_id), memories,
        documents, locale, search_available=False,
    )


_LAST_CAREER_CLARIFY = {}


def _remember_clarifying(client_id: str, question: str, clarifying: str) -> None:
    _LAST_CAREER_CLARIFY[client_id] = {
        "question": question or "",
        "clarifying": clarifying or "",
    }


def _resume_rewrite_for_result(result: dict, resume: str, locale: str) -> list:
    """简历问题才改写。没有已保存简历时不编造。"""
    if (result or {}).get("problem_type") != "resume" or not (resume or "").strip():
        return []
    english = (locale or "").lower().startswith("en")
    try:
        response = client_chat.chat.completions.create(
            model="deepseek-chat",
            messages=[{"role": "system", "content": resume_rewrite_prompt(resume, locale)}],
            temperature=0.2,
            max_tokens=700,
        )
        rewritten = apply_resume_rewrite(
            (response.choices[0].message.content or "").strip(), resume, locale)
        if english and not rewritten:
            retried = client_chat.chat.completions.create(
                model="deepseek-chat",
                messages=[{"role": "system", "content": (
                    "Write every bullet strictly in English. Do not invent results or numbers.\n"
                    + resume_rewrite_prompt(resume, locale)
                )}],
                temperature=0.2,
                max_tokens=700,
            )
            rewritten = apply_resume_rewrite(
                (retried.choices[0].message.content or "").strip(), resume, locale)
        return rewritten
    except Exception as exc:
        print(f"[career] 简历改写不可用: {type(exc).__name__}", flush=True)
        return []


def _career_desk_result(client_id: str, question: str, locale: str,
                        clarifying_answer: str = "", previous_clarifying_question: str = "") -> dict:
    """职业台让 deepseek-chat 分类、对比和写辅导。模型失败或校验不通过时只返回记录事实。"""
    fallback = _career_for_turn(client_id, question, locale)
    profile, goals = _load_goal_dicts(client_id)
    documents = _career_documents(client_id)
    resume = next((doc.get("text") or "" for doc in documents if doc.get("kind") == "resume"), "")
    jd = next((doc.get("text") or "" for doc in documents if doc.get("kind") == "jd"), "")
    answered = bool((clarifying_answer or "").strip())
    previous_clarify = (previous_clarifying_question or "").strip()
    stored = _LAST_CAREER_CLARIFY.get(client_id) or {}
    if not previous_clarify:
        previous_clarify = (stored.get("clarifying") or "").strip()
    if not answered and previous_clarify and previous_clarify in (question or ""):
        answered = True
    if not answered and (previous_clarifying_question or "").strip() and (clarifying_answer or question or "").strip():
        # 请求写明了上一句追问，并且这次带来了回答
        answered = bool((clarifying_answer or "").strip() or (question or "").strip() != previous_clarify)
    evidence = json.dumps({
        "question": question,
        "clarifying_answer": clarifying_answer or "",
        "previous_clarifying_question": previous_clarify,
        "profile": profile,
        "goals": goals,
        "checkins": _career_checkins(client_id),
        "documents": [{"kind": doc.get("kind"), "text": (doc.get("text") or "")[:4000]} for doc in documents],
        "known": fallback.get("known"),
    }, ensure_ascii=False)
    result = dict(fallback)
    try:
        classified = client_chat.chat.completions.create(
            model="deepseek-chat",
            messages=[{"role": "system", "content": classification_prompt(question, locale)}],
            temperature=0,
            max_tokens=80,
        )
        kind = apply_model_classification(
            question, (classified.choices[0].message.content or "").strip())
        if not kind:
            fallback["resume_rewrite"] = []
            return fallback
        kind = guard_problem_type(question, kind) or kind
        result["problem_type"] = kind
        # 只有这次真的搜到结果，才把搜索标成可用
        result["search"] = "unavailable"
        result["search_sources"] = []
        result["search_snippets"] = []
        result["salary_data"] = "unavailable"
        result["salary_figures"] = []
        result["search_note"] = user_search_note(False, (locale or "").lower().startswith("en"))
        if career_needs_outside_facts(question, kind) and tavily_key():
            try:
                raw_search = search_web(question)
            except Exception as exc:
                print(f"[career] 搜索不可用: {type(exc).__name__}", flush=True)
                raw_search = ""
            parsed = parse_search_web_output(raw_search)
            sources = search_sources_for_client(parsed)
            if sources:
                english_locale = (locale or "").lower().startswith("en")
                result["search"] = "available"
                result["search_sources"] = sources
                result["search_snippets"] = parsed
                result["search_note"] = user_search_note(True, english_locale)
                figures = salary_figures_from_sources(parsed)
                result["salary_figures"] = figures
                if figures:
                    result["salary_data"] = "available"
        evidence_obj = json.loads(evidence)
        evidence_obj["search"] = result.get("search")
        evidence_obj["search_sources"] = result.get("search_sources") or []
        evidence_obj["search_snippets"] = result.get("search_snippets") or []
        evidence_obj["salary_data"] = result.get("salary_data")
        evidence = json.dumps(evidence_obj, ensure_ascii=False)
        coach_documents = saved_documents_for_question(question, kind, documents)
        use_documents = bool(coach_documents)
        compare_documents = should_compare_saved_documents(question, kind, documents)
        if not use_documents:
            result["known"] = [
                line for line in (result.get("known") or [])
                if not re.search(r"已上传|Uploaded |原文：|resume\.txt|jd\.txt|职位描述原文|简历原文", str(line), re.I)
            ]
            # 无关问题的核对证据也不带已保存材料原文
            evidence = json.dumps({
                "question": question,
                "profile": profile,
                "goals": goals,
                "checkins": _career_checkins(client_id),
                "documents": [],
                "known": result.get("known"),
                "search": result.get("search"),
                "search_sources": result.get("search_sources") or [],
                "search_snippets": result.get("search_snippets") or [],
                "salary_data": result.get("salary_data"),
            }, ensure_ascii=False)
        elif open_next_job_question(question):
            result["known"] = [
                line for line in (result.get("known") or [])
                if not re.search(r"职位描述|job description|\bjd\b|已上传的职位描述|Uploaded job description", str(line), re.I)
            ]
            result["comparison"] = None
        if compare_documents and resume and jd:
            comparison = None
            try:
                compared = client_chat.chat.completions.create(
                    model="deepseek-chat",
                    messages=[{"role": "system", "content": comparison_prompt(resume, jd, locale)}],
                    temperature=0,
                    max_tokens=500,
                )
                comparison = apply_model_comparison(
                    {"external_taxonomy": fallback.get("taxonomy_source") and "cited", "note": ""},
                    (compared.choices[0].message.content or "").strip(),
                    resume, jd)
                if (locale or "").lower().startswith("en") and comparison_labels_have_chinese(comparison):
                    retried = client_chat.chat.completions.create(
                        model="deepseek-chat",
                        messages=[{"role": "system", "content": (
                            "Write every item label strictly in English. Do not use Chinese in item labels. "
                            "Keep resume_quote and jd_quote verbatim from the source documents.\n"
                            + comparison_prompt(resume, jd, locale)
                        )}],
                        temperature=0,
                        max_tokens=500,
                    )
                    comparison = apply_model_comparison(
                        {"external_taxonomy": fallback.get("taxonomy_source") and "cited", "note": ""},
                        (retried.choices[0].message.content or "").strip(),
                        resume, jd)
                    if comparison_labels_have_chinese(comparison):
                        comparison = drop_chinese_comparison_labels(comparison)
            except Exception as exc:
                # 对比失败时继续写辅导，不把整次职业台退回不可用
                print(f"[career] 材料对比不可用: {type(exc).__name__}", flush=True)
                comparison = None
            result["comparison"] = comparison
        elif not compare_documents:
            result["comparison"] = None
        def _coach_once(lead=""):
            prompt = coaching_prompt(result, question, locale, coach_documents)
            if lead:
                prompt = lead + prompt
            response = client_chat.chat.completions.create(
                model="deepseek-chat",
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": question or ""},
                ],
                temperature=0.2,
                max_tokens=700,
            )
            return apply_model_coaching(
                result, (response.choices[0].message.content or "").strip(), evidence, locale)

        coached = _coach_once()
        wrong_language = (
            coached.get("advice_source") == "model" and coaching_wrong_language(coached, locale)
        )
        if coached.get("advice_source") != "model" or wrong_language:
            # 校验失败或语言不对时再写一次。英文 locale 必须出英文，中文 locale 必须出中文。
            lead = (
                "Write strictly in English. Do not use Chinese characters.\n"
                if (locale or "").lower().startswith("en") else
                "请用中文回答。\n"
            )
            coached = _coach_once(lead if wrong_language or coached.get("advice_source") == "model" else "")
        if coached.get("advice_source") != "model" or coaching_wrong_language(coached, locale):
            kept = dict(fallback)
            kept["problem_type"] = result.get("problem_type") or fallback.get("problem_type")
            kept["comparison"] = result.get("comparison")
            kept["search"] = result.get("search")
            kept["search_note"] = result.get("search_note")
            kept["search_sources"] = result.get("search_sources") or []
            kept["salary_data"] = result.get("salary_data")
            kept["salary_figures"] = result.get("salary_figures") or []
            kept = avoid_repeated_clarifying_question(kept, previous_clarify, answered)
            kept = ensure_clarifying_question(kept, locale)
            kept["problem_type"] = guard_problem_type(question, kept.get("problem_type") or "") or kept.get("problem_type")
            kept["resume_rewrite"] = _resume_rewrite_for_result(kept, resume, locale)
            _remember_clarifying(client_id, question, kept.get("clarifying_question") or "")
            return kept
        coached = avoid_repeated_clarifying_question(coached, previous_clarify, answered)
        coached = ensure_clarifying_question(coached, locale)
        coached["problem_type"] = guard_problem_type(question, coached.get("problem_type") or "") or coached.get("problem_type")
        coached["resume_rewrite"] = _resume_rewrite_for_result(coached, resume, locale)
        _remember_clarifying(client_id, question, coached.get("clarifying_question") or "")
        return coached
    except Exception as exc:
        print(f"[career] 模型分析不可用: {type(exc).__name__}", flush=True)
        if result.get("problem_type") and result.get("problem_type") != fallback.get("problem_type"):
            kept = dict(fallback)
            kept["problem_type"] = result.get("problem_type")
            kept["comparison"] = result.get("comparison")
            kept["search"] = result.get("search") or "unavailable"
            kept["search_note"] = result.get("search_note") or fallback.get("search_note")
            kept["search_sources"] = result.get("search_sources") or []
            kept["salary_data"] = result.get("salary_data") or "unavailable"
            kept["salary_figures"] = result.get("salary_figures") or []
            kept["resume_rewrite"] = []
            return kept
        fallback["resume_rewrite"] = fallback.get("resume_rewrite") or []
        return fallback


class CareerDocumentIn(BaseModel):
    kind: str = "other"
    filename: str = ""
    text: str = ""
    content_base64: str = ""
    locale: Optional[str] = None


class CareerIntakeIn(BaseModel):
    from_role: Optional[str] = None
    to_role: Optional[str] = None
    context_note: Optional[str] = None
    question: str = ""
    locale: Optional[str] = None


class CareerAnalyzeIn(BaseModel):
    question: str = ""
    locale: Optional[str] = None
    clarifying_answer: Optional[str] = None
    previous_clarifying_question: Optional[str] = None


class CareerInterviewIn(BaseModel):
    action: str = "start"
    role: str = ""
    answer: str = ""
    question: str = ""
    index: int = 0
    locale: Optional[str] = None


@app.get("/api/career/documents")
def list_career_documents(request: Request, locale: str = ""):
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready.")}
    docs = _career_documents(user.client_id)
    for doc in docs:
        doc["text"] = (doc.get("text") or "")[:4000]
    return {"status": "success", "documents": docs}


@app.post("/api/career/documents")
def upload_career_document(req: CareerDocumentIn, request: Request):
    user = require_user(request)
    english = _viewer_locale(request, user, req.locale or "") == "en"
    kind = req.kind if req.kind in {"resume", "jd", "other"} else "other"
    text_value = (req.text or "").strip()
    if not text_value and req.content_base64:
        try:
            raw = base64.b64decode(req.content_base64)
        except Exception:
            return {"status": "error", "message": _copy(
                english, "文件内容无法读取", "The file could not be read.")}
        if len(raw) > 1_500_000:
            return {"status": "error", "message": _copy(
                english, "文件太大", "The file is too large.")}
        try:
            text_value = extract_document_text(req.filename, raw)
        except RuntimeError as exc:
            return {"status": "error", "message": str(exc)}
    if not text_value:
        return {"status": "error", "message": _copy(
            english, "没有读到文字", "No text was found in that file.")}
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready.")}
    db = SessionLocal()
    try:
        row = CareerDocument(
            client_id=user.client_id, kind=kind,
            filename=(req.filename or kind)[:120], text=text_value[:20000])
        db.add(row)
        db.commit()
        db.refresh(row)
        return {"status": "success", "document": {
            "id": row.id, "kind": row.kind, "filename": row.filename,
            "chars": len(row.text or ""),
        }}
    finally:
        db.close()


@app.delete("/api/career/documents/{doc_id}")
def delete_career_document(doc_id: int, request: Request, locale: str = ""):
    """只删除当前登录用户自己的一份职业材料。"""
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready.")}
    db = SessionLocal()
    try:
        row = db.query(CareerDocument).filter(
            CareerDocument.id == doc_id,
            CareerDocument.client_id == user.client_id,
        ).first()
        if not row:
            raise HTTPException(status_code=404, detail=_copy(
                english, "没有这份材料", "That document was not found."))
        db.delete(row)
        db.commit()
        return {"status": "ok", "deleted_id": doc_id}
    finally:
        db.close()


@app.post("/api/career/intake")
def career_intake(req: CareerIntakeIn, request: Request):
    """保存转型方向，并返回这一轮可核对的职业简报。"""
    saved = put_transition(TransitionUpdate(
        from_role=req.from_role, to_role=req.to_role, context_note=req.context_note,
    ), request, req.locale or "")
    if saved.get("status") != "success":
        return saved
    user = require_user(request)
    locale = _viewer_locale(request, user, req.locale or "")
    result = _career_desk_result(user.client_id, req.question, locale)
    result["status"] = "success"
    result["locale"] = locale
    result["transition"] = saved.get("transition")
    result["search_sources"] = result.get("search_sources") or []
    result["salary_figures"] = result.get("salary_figures") or []
    if result.get("search") != "available" or not result["search_sources"]:
        result["salary_figures"] = []
    if not result["salary_figures"]:
        result["salary_data"] = "unavailable"
    # 摘要只给模型看，不回给页面
    result.pop("search_snippets", None)
    return result


@app.post("/api/career/analyze")
def analyze_career(req: CareerAnalyzeIn, request: Request):
    user = require_user(request)
    locale = _viewer_locale(request, user, req.locale or "")
    result = _career_desk_result(
        user.client_id, req.question, locale,
        clarifying_answer=req.clarifying_answer or "",
        previous_clarifying_question=req.previous_clarifying_question or "",
    )
    result["status"] = "success"
    result["locale"] = locale
    english = (locale or "").lower().startswith("en")
    result["known"] = readable_known_lines(result.get("known") or [], locale)
    documents = _career_documents(user.client_id)
    used_documents = saved_documents_for_question(
        req.question, result.get("problem_type") or "", documents)
    for doc in used_documents:
        label = uploaded_document_label(doc.get("kind") or "other", english)
        if not known_already_names_document(
            result.get("known") or [], label, doc.get("text") or "", locale):
            result["known"].append(label)
    result["known"] = drop_bare_document_labels(result.get("known") or [], locale)
    result = steer_open_next_job_result(result, req.question, locale)
    result["known"] = readable_known_lines(result.get("known") or [], locale)
    result["known"] = drop_bare_document_labels(result.get("known") or [], locale)
    result["search_sources"] = result.get("search_sources") or []
    if result.get("search") != "available" or not result["search_sources"]:
        result["search"] = "unavailable"
        result["search_sources"] = []
        if result.get("salary_data") == "available" and not result["search_sources"]:
            result["salary_data"] = "unavailable"
        result["salary_figures"] = []
    result["salary_figures"] = result.get("salary_figures") or []
    if not result["salary_figures"]:
        result["salary_data"] = "unavailable"
    result["search_note"] = user_search_note(result.get("search") == "available", english)
    if result.get("advice_source") == "model":
        result["advice_note"] = user_advice_note(english, result.get("comparison"))
    # 摘要只给模型看，不回给页面
    result.pop("search_snippets", None)
    result["resume_rewrite"] = result.get("resume_rewrite") or []
    return result


@app.post("/api/career/interview")
def career_interview(req: CareerInterviewIn, request: Request):
    user = require_user(request)
    locale = _viewer_locale(request, user, req.locale or "")
    role = (req.role or "").strip()
    documents = _career_documents(user.client_id)
    evidence = json.dumps({
        "interview_role": role,
        "question": req.question,
        "answer": req.answer,
        "candidate_background": [
            {"kind": doc.get("kind"), "text": (doc.get("text") or "")[:2000]}
            for doc in interview_background_documents(documents, role)
        ],
        "background_note": (
            "Saved documents are candidate background only. They are not the interview role."
            if locale == "en" else
            "已保存材料只作为候选人背景，不是这次面试的岗位。"
        ),
    }, ensure_ascii=False)
    unavailable = {
        "status": "success",
        "locale": locale,
        "role": role,
        "question": "",
        "clear": "",
        "present": [],
        "missing": [],
        "relevance": "unchecked",
        "next_step": "",
        "advice_source": "unavailable",
        "follow_up_question": "",
        "note": (
            "Personalized interview practice is unavailable right now. This is not a prediction of an interview result."
            if locale == "en" else
            "面试练习的个性化分析现在不可用。这不是对面试结果的预测。"
        ),
    }
    english = locale == "en"

    def _has_chinese(value) -> bool:
        return bool(re.search(r"[\u4e00-\u9fff]", json.dumps(value, ensure_ascii=False)))

    def _review_once(system_prompt: str):
        response = client_chat.chat.completions.create(
            model="deepseek-chat",
            messages=[{"role": "system", "content": system_prompt}],
            temperature=0.2,
            max_tokens=400,
        )
        raw = (response.choices[0].message.content or "").strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw).strip()
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        blob = json.dumps(data, ensure_ascii=False)
        if re.search(r"\d+\s*(万|元)", blob) and not re.search(r"\d+\s*(万|元)", evidence):
            return None
        present = data.get("present")
        missing = data.get("missing")
        relevance = data.get("relevance")
        data["present"] = [item for item in present if isinstance(item, str)] if isinstance(present, list) else []
        data["missing"] = [item for item in missing if isinstance(item, str)] if isinstance(missing, list) else []
        data["relevance"] = relevance if relevance in ("related", "unclear", "unchecked") else "unchecked"
        next_step = data.get("next_step") if isinstance(data.get("next_step"), str) else ""
        clear = data.get("clear") if isinstance(data.get("clear"), str) else ""
        # 模型漏写 clear 时，只要 present、missing 或 next_step 能用，就保留这次反馈
        if not clear.strip():
            if not (data["present"] or data["missing"] or next_step.strip()):
                return None
            bits = []
            if data["present"]:
                bits.append(("Present: " if english else "已有：") + join_interview_list(data["present"], english))
            if data["missing"]:
                bits.append(("Missing: " if english else "还缺：") + join_interview_list(data["missing"], english))
            if next_step.strip():
                bits.append(next_step.strip())
            clear = " ".join(bits)
        data["clear"] = address_as_user(clear, locale)
        data["present"] = address_as_user(data["present"], locale)
        data["missing"] = address_as_user(data["missing"], locale)
        data["next_step"] = address_as_user(next_step, locale)
        if english:
            data["present"] = [tidy_english_review_text(item) for item in data["present"]]
            data["missing"] = [tidy_english_review_text(item) for item in data["missing"]]
            data["next_step"] = tidy_english_review_text(data["next_step"])
        data["clear"] = format_interview_clear(
            data["clear"], data["present"], data["missing"], data["next_step"], english)
        data["status"] = "success"
        data["locale"] = locale
        data["advice_source"] = "model"
        if english:
            data["note"] = "Practice feedback only. This is not a prediction of an interview result."
        else:
            data["note"] = "这是练习反馈，不是对面试结果的预测。"
        return data

    def _question_once(system_prompt: str) -> str:
        response = client_chat.chat.completions.create(
            model="deepseek-chat",
            messages=[{"role": "system", "content": system_prompt}],
            temperature=0.2,
            max_tokens=600,
        )
        return parse_interview_question(response.choices[0].message.content or "")

    try:
        if req.action == "answer":
            prompt = (
                "Review this interview practice answer using only the evidence. "
                "Return JSON with clear, present, missing, relevance, next_step. "
                "present and missing must be lists of strings. "
                "relevance must be related, unclear, or unchecked. "
                "Do not predict the interview result. Do not invent employers or salaries. "
                "Address the reader as you. Do not write the candidate or the user. "
                "Join English list items with commas only. Do not put a period before a comma. "
                "Write clear as separate sentences for what is present, what is missing, and the next step. "
                "Do not run those sections together. Write the review in English.\n"
                if english else
                "只用下面的证据审阅这段面试练习回答。返回 JSON，包含 clear、present、missing、relevance、next_step。"
                "present 和 missing 必须是字符串列表。relevance 只能是 related、unclear 或 unchecked。"
                "写给用户看的句子用「你」或不使用人称，不要写对方、用户、提问者。"
                "不要预测面试结果，不要编造公司或薪资。\n"
            )
            data = _review_once(prompt + evidence)
            if not data:
                return unavailable
            if english and _has_chinese({
                "clear": data.get("clear"),
                "present": data.get("present"),
                "missing": data.get("missing"),
                "next_step": data.get("next_step"),
            }):
                # 英文审阅若写成中文，再明确要求用英文写一次
                data = _review_once(
                    "Write strictly in English. Do not use Chinese characters.\n" + prompt + evidence
                )
                if not data or _has_chinese({
                    "clear": data.get("clear"),
                    "present": data.get("present"),
                    "missing": data.get("missing"),
                    "next_step": data.get("next_step"),
                }):
                    return unavailable
            data["follow_up_question"] = ""
            # 前四轮答完后给出下一题；第五题之后不再追问
            if int(req.index or 0) < 4:
                follow_prompt = (
                    "Write the next interview practice question for the same role, based on the previous question and answer. "
                    "Return only JSON {\"question\": \"...\"}. Do not predict the interview result. "
                    "Do not invent employers or salaries. Write the question in English. "
                    "The interview role is exactly the interview_role in the evidence. "
                    "Do not switch to a role named in the saved documents.\n"
                    if english else
                    "根据上一题和刚才的回答，为同一个岗位写下一道面试练习题。只返回 JSON {\"question\": \"...\"}。"
                    "面试岗位必须是证据里的 interview_role。不要换成已保存材料里的另一个岗位。"
                    "不要预测面试结果，不要编造公司或薪资。\n"
                )
                follow_evidence = json.dumps({
                    "interview_role": role,
                    "previous_question": req.question,
                    "previous_answer": req.answer,
                    "round_index": int(req.index or 0),
                    "candidate_background": [
                        {"kind": doc.get("kind"), "text": (doc.get("text") or "")[:2000]}
                        for doc in interview_background_documents(documents, role)
                    ],
                }, ensure_ascii=False)
                try:
                    follow = _question_once(follow_prompt + follow_evidence)
                    follow_retry = (english and _has_chinese(follow)) or interview_question_leaves_requested_role(
                        follow, role, documents)
                    if follow and follow_retry:
                        retry_lead = ""
                        if english:
                            retry_lead += "Write strictly in English. Do not use Chinese characters.\n"
                        retry_lead += (
                            "Keep the interview on the requested role. Do not switch to a role named in the saved documents.\n"
                        )
                        follow = _question_once(retry_lead + follow_prompt + follow_evidence)
                    if (
                        follow
                        and not (english and _has_chinese(follow))
                        and not interview_question_leaves_requested_role(follow, role, documents)
                    ):
                        data["follow_up_question"] = follow
                except Exception as exc:
                    # 追问失败时保留这次审阅，不把整轮练习退回不可用
                    print(f"[career] 面试追问不可用: {type(exc).__name__}", flush=True)
                    data["follow_up_question"] = ""
            return data
        prompt = (
            "Write one interview practice question for this role, grounded in the uploaded documents. "
            "Return only JSON {\"question\": \"...\"}. Do not write a sample answer, and do not repeat the documents. "
            "Do not invent employers. Write the question in English. "
            "The interview role is exactly the interview_role in the evidence. "
            "Saved documents are candidate background only. Do not replace the requested role with a job title from a saved resume or job description.\n"
            if english else
            "根据这个岗位和已上传材料，写一道面试练习题。只返回 JSON {\"question\": \"...\"}。"
            "面试岗位必须是证据里的 interview_role。已保存材料只作为候选人背景，不要把岗位换成简历或职位描述里的另一个岗位。"
            "不要写示范回答，不要重复材料，不要编造公司。\n"
        )
        question = _question_once(prompt + evidence)
        if not question:
            return unavailable
        needs_retry = (english and _has_chinese(question)) or interview_question_leaves_requested_role(
            question, role, documents)
        if needs_retry:
            # 英文出题若写成中文，或把岗位换成已保存职位描述里的岗位，再明确要求重写一次
            retry_lead = ""
            if english:
                retry_lead += "Write strictly in English. Do not use Chinese characters.\n"
            retry_lead += (
                "Keep the interview on the requested role. Do not switch to a role named in the saved documents.\n"
            )
            question = _question_once(retry_lead + prompt + evidence)
            if not question:
                return unavailable
            if english and _has_chinese(question):
                return unavailable
            if interview_question_leaves_requested_role(question, role, documents):
                return unavailable
        return {
            "status": "success",
            "locale": locale,
            "role": role,
            "question": question,
            "advice_source": "model",
            "follow_up_question": "",
            "note": (
                "Practice only. This is not a prediction of an interview result."
                if locale == "en" else
                "这是练习，不是对面试结果的预测。"
            ),
        }
    except Exception as exc:
        print(f"[career] 面试模型不可用: {type(exc).__name__}", flush=True)
        return unavailable


def _best_effort_cancel_stripe(customer_id: str) -> str:
    """尽力取消订阅。失败时必须告诉用户扣款可能还在，金额不变。"""
    if not customer_id:
        return "no_customer"
    if not (STRIPE_SDK_OK and stripe and (os.getenv("STRIPE_SECRET_KEY") or "").strip()):
        return "not_configured"
    try:
        subs = stripe.Subscription.list(customer=customer_id, status="active", limit=10)
        data = subs.get("data") if isinstance(subs, dict) else getattr(subs, "data", []) or []
        cancelled = 0
        for sub in data:
            sub_id = sub.get("id") if isinstance(sub, dict) else getattr(sub, "id", None)
            if sub_id:
                stripe.Subscription.delete(sub_id)
                cancelled += 1
        return "cancel_requested" if cancelled else "no_active_subscription"
    except Exception:
        print(f"[stripe] 取消订阅失败: {traceback.format_exc()}", flush=True)
        return "cancel_failed"


def _account_export(user, export_format: str = "json", locale: str = ""):
    pro = is_pro(user.client_id)
    message_cap = PRO_EXPORT_MESSAGES if pro else FREE_EXPORT_MESSAGES
    db = SessionLocal()
    try:
        profile_row = db.query(TransitionProfile).filter(
            TransitionProfile.client_id == user.client_id).first()
        goals = (db.query(CareerGoal).filter(CareerGoal.client_id == user.client_id)
                 .order_by(CareerGoal.id.asc()).all())
        checkins = (db.query(GoalCheckIn).filter(GoalCheckIn.client_id == user.client_id)
                    .order_by(GoalCheckIn.id.asc()).all())
        memories = (db.query(UserMemory).filter(UserMemory.client_id == user.client_id)
                    .order_by(UserMemory.id.asc()).all())
        confirmed_memories = [row for row in memories if memory_is_confirmed(row.source or "")]
        pending_memories = [row for row in memories if not memory_is_confirmed(row.source or "")]
        message_total = db.query(ChatHistory).filter(
            ChatHistory.client_id == user.client_id).count()
        messages = (db.query(ChatHistory).filter(ChatHistory.client_id == user.client_id)
                    .order_by(ChatHistory.id.desc()).limit(message_cap).all())
        messages = list(reversed(messages))
        titles = {row.id: row.title for row in goals}
        loc = locale or _viewer_locale(None, user)
        payload = {
            "status": "success",
            "exported_at": datetime.datetime.utcnow().isoformat() + "Z",
            "locale": loc,
            "disclaimer": disclaimer_for_locale(loc),
            "plan": "pro" if pro else "free",
            "pro_price": PRO_PRICE_LABEL,
            "truncated": message_total > len(messages),
            "message_total": message_total,
            "message_exported": len(messages),
            "user": _user_payload(user),
            "transition": {
                "from_role": profile_row.from_role if profile_row else "",
                "to_role": profile_row.to_role if profile_row else "",
                "context_note": profile_row.context_note if profile_row else "",
            },
            "goals": [_goal_dict(row) for row in goals],
            "checkins": [_checkin_dict(row, titles.get(row.goal_id, "")) for row in checkins],
            "memories": [_memory_dict(row) for row in confirmed_memories],
            "memory_suggestions": [_memory_dict(row) for row in pending_memories],
            "messages": [{
                "id": row.id, "character": row.character, "role": row.role,
                "content": row.content, "timestamp": str(row.timestamp) if row.timestamp else None,
            } for row in messages],
        }
        payload["markdown"] = render_export_markdown(payload, loc)
        if export_format in {"md", "markdown", "text"}:
            return Response(
                content=payload["markdown"],
                media_type="text/markdown; charset=utf-8",
                headers={"Content-Disposition": "attachment; filename=companion-export.md"},
            )
        return payload
    finally:
        db.close()


@app.get("/api/account/export")
def account_export(request: Request, format: str = "json", locale: str = ""):
    user = require_user(request)
    loc = _viewer_locale(request, user, locale)
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": _copy(
            loc == "en", "数据库未就绪", "Database is not ready.")}
    return _account_export(user, format, loc)


def _run_account_delete(user, confirm: bool, password: str, scope: str, english: bool = False):
    if not confirm:
        return {"status": "error", "code": "CONFIRM_REQUIRED",
                "message": _copy(
                    english, "请传 confirm=true。删除前可以先导出。",
                    "Send confirm=true. You can export before deleting.")}
    scope = scope if scope in {"data", "account"} else "data"
    if not user.is_guest:
        if not password or not verify_password(password, user.password_hash):
            return {"status": "error", "code": "PASSWORD_REQUIRED",
                    "message": _copy(
                        english, "删除需要当前密码。试用账号只需 confirm=true。",
                        "Deleting requires your current password. A demo account only needs confirm=true.")}
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": _copy(english, "数据库未就绪", "Database is not ready.")}
    db = SessionLocal()
    billing = "not_checked"
    try:
        sub = db.query(ProSubscription).filter(
            ProSubscription.client_id == user.client_id).first()
        if sub and sub.stripe_customer_id:
            billing = _best_effort_cancel_stripe(sub.stripe_customer_id)
        elif sub:
            billing = "no_customer"
        counts = _delete_client_data(db, user.client_id)
        account_removed = False
        if scope == "account":
            row = db.query(User).filter(User.id == user.id).first()
            if row:
                db.delete(row)
                account_removed = True
        db.commit()
        return {
            "status": "success",
            "scope": scope,
            "deleted": counts,
            "account_removed": account_removed,
            "stripe_subscription": billing,
            "billing_note": (
                "The listed price is still ¥39.9 per month. "
                "A Stripe cancellation was requested only when stripe_subscription is cancel_requested. "
                "Otherwise cancel it yourself in the Stripe customer portal. Deleting data does not stop billing."
                if english else
                f"订阅金额仍是 {PRO_PRICE_LABEL}。"
                "只有 stripe_subscription 为 cancel_requested 时，才表示已向 Stripe 提出取消。"
                "否则请到 Stripe 客户门户自己取消，删除数据不会自动停扣。"
            ),
            "can_auto_notify": False,
        }
    except Exception:
        db.rollback()
        print(f"[account] 删除失败: {traceback.format_exc()}", flush=True)
        return {"status": "error", "message": (
            "Could not delete. Try again shortly." if english else "删除失败，请稍后再试")}
    finally:
        db.close()


@app.post("/api/account/delete")
def account_delete(req: AccountDelete, request: Request, locale: str = ""):
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    return _run_account_delete(user, req.confirm, req.password, req.scope, english)


@app.delete("/api/account/data")
def account_delete_data(request: Request, confirm: bool = False, password: str = "", locale: str = ""):
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    return _run_account_delete(user, confirm, password, "data", english)


@app.delete("/api/account")
def account_delete_all(request: Request, confirm: bool = False, password: str = "", locale: str = ""):
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    return _run_account_delete(user, confirm, password, "account", english)


# ================= 6. 主动陪伴：每日早安 =================
CRON_SECRET = os.getenv("CRON_SECRET", "")


def generate_greeting_text(client_id: str = ""):
    """结合长期记忆生成个性化早安问候，失败时兜底固定文案"""
    facts = []
    items, groups = get_all_memories(client_id)
    for key in ("goal", "learning", "life"):
        for m in groups.get(key, []):
            facts.append(m["content"])
    profile, goals = _load_goal_dicts(client_id)
    if profile.get("to_role") or profile.get("from_role"):
        facts.insert(0, f"转型方向是从{profile.get('from_role') or '未写'}到{profile.get('to_role') or '未写'}")
    for goal in goals[:2]:
        facts.insert(0, f"目标「{goal.get('title')}」进度 {goal.get('progress')}%")
    hint = "；".join(facts[:3]) if facts else "对方的转型近况"
    try:
        prompt = (f"你是职业转型期的 AI 陪伴，不是恋爱对象。现在是早上 8 点，"
                  f"请写一句简短自然的早安，40 字以内，只在下面这些真实近况里挑一件："
                  f"{hint}。不要编造没写过的进度，不要挽留，不要撒娇。"
                  f"不要用括号动作描写，不要堆砌 emoji。只输出问候语本身。")
        resp = client_chat.chat.completions.create(
            model="deepseek-chat",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.8, max_tokens=80,
        )
        text = (resp.choices[0].message.content or "").strip()
        if text:
            return "【早安】" + text.strip('"“”')
    except Exception as e:
        print(f"[cron] 问候生成降级为固定文案: {e}", flush=True)
    return "【早安】早。今天的转型，想先动哪一小步？"


def daily_reflection(client_id: str = ""):
    """每日反思：回顾最近 24 小时对话，把新的用户画像事实沉淀进长期记忆。
    这是「心智模型」的增量更新通道——逐条自动抽取管当下，每日反思管全局。
    多账号后按 client_id 逐人执行，记忆互不污染。"""
    if not (DB_READY and SessionLocal):
        return {"status": "error", "message": "数据库未就绪", "added": 0}
    db = SessionLocal()
    try:
        since = datetime.datetime.utcnow() - datetime.timedelta(hours=24)
        q = (db.query(ChatHistory)
             .filter(ChatHistory.character == "girl",
                     ChatHistory.timestamp >= since,
                     ChatHistory.content.isnot(None),
                     ~ChatHistory.content.startswith("【早安】")))
        if client_id:
            q = q.filter(ChatHistory.client_id == client_id)
        rows = q.order_by(ChatHistory.id.asc()).all()
        if not rows:
            return {"status": "success", "message": "最近24小时没有对话，无需反思", "added": 0}
        account_locale = ""
        if client_id:
            owner = db.query(User).filter(User.client_id == client_id).first()
            account_locale = (owner.locale or "") if owner else ""
        english = resolve_locale(account_locale) == "en"
        speaker = (lambda role: "User" if role == "user" else "AI") if english else (
            lambda role: "她" if role == "user" else "你")
        transcript = "\n".join(
            f"{speaker(r.role)}：{(r.content or '')[:200]}"
            for r in rows[-40:])
        mem_q = db.query(UserMemory)
        if client_id:
            mem_q = mem_q.filter(UserMemory.client_id == client_id)
        existing = [r.content.strip() for r in mem_q.all()]
        has_pro = is_pro(client_id) if client_id else False
        if english:
            reflect_prompt = (
                "You review the last 24 hours of conversation and extract new lasting facts about the user. "
                "Write every fact in English. Do not use Chinese. Keep names the user wrote. "
                "Prefer unfinished events, feelings, and values. Skip duplicates of existing memories. "
                "Output only a JSON array: [{\"category\":\"event|emotion|value|preference|learning|goal|pitfall|work|life|personality|other\",\"content\":\"short fact\"}]. "
                "If nothing is new, output [].\n\nExisting memories:\n"
                + "\n".join(f"- {c}" for c in existing[:40])
            )
        else:
            reflect_prompt = """你是用户画像反思器。下面是过去24小时用户和 AI 的对话。
提炼「关于用户本人的新的长期事实」，尤其注意：
- 事件状态(event)：她正在熬的事、未完成的事、卡壳或推进的节点。写法要带状态，如「面试定在周四上午」「和领导谈薪还没执行」。
- 情绪印记(emotion)：她的情绪触发点、解压习惯、在意的人或事。
- 底线价值观(value)：她反复强调的底线、长期恐惧、真正在意的东西。
其余类别：喜好(preference)、学习进度(learning)、目标计划(goal)、踩过的坑(pitfall)、工作事业(work)、日常生活(life)、性格特质(personality)、其他(other)。
- 只提取对话中明确透露或可靠推断的事实，宁缺毋滥
- 与已有记忆重复或含义相同的不要输出
只输出 JSON 数组：[{"category":"...","content":"..."}]，没有新事实输出 []。不要解释。

已有记忆：
""" + "\n".join(f"- {c}" for c in existing[:40])
        resp = client_chat.chat.completions.create(
            model="deepseek-chat",
            messages=[{"role": "system", "content": reflect_prompt},
                      {"role": "user", "content": transcript[:6000]}],
            temperature=0.2, max_tokens=400,
        )
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "",
                     (resp.choices[0].message.content or "").strip()).strip()
        facts = json.loads(raw)
        if not isinstance(facts, list):
            return {"status": "success", "added": 0}
        # 隐私保护：反思沉淀同样过敏感信息过滤
        facts = filter_sensitive_facts(facts)
        if not facts:
            return {"status": "success", "added": 0}
        added = 0
        existing_set = set(existing)
        for fact in facts[:8]:
            if not isinstance(fact, dict):
                continue
            content = str(fact.get("content", "")).strip()
            category = fact.get("category", "other")
            if category not in VALID_CATEGORIES:
                category = "other"
            if not content or len(content) > 120 or content in existing_set:
                continue
            mem_count_q = db.query(UserMemory)
            if client_id:
                mem_count_q = mem_count_q.filter(UserMemory.client_id == client_id)
            pending_count = mem_count_q.filter(UserMemory.source == "suggestion").count()
            if not has_pro and pending_count >= FREE_MEMORY_LIMIT:
                break
            now = datetime.datetime.utcnow()
            # 每日反思同样先记成建议。确认前不进入回复，也不写成用户已经更正。
            db.add(UserMemory(category=category, content=content, source="suggestion",
                              client_id=client_id, created_at=now, updated_at=now))
            existing_set.add(content)
            added += 1
        db.commit()
        print(f"[cron] 每日反思：新增 {added} 条用户画像事实", flush=True)
        return {"status": "success", "added": added,
                "reviewed_messages": len(rows)}
    except Exception as e:
        db.rollback()
        print(f"[cron] 每日反思失败（不影响早安）: {traceback.format_exc()}", flush=True)
        return {"status": "error", "message": str(e), "added": 0}
    finally:
        db.close()


@app.api_route("/api/cron/morning-greeting", methods=["GET", "POST"])
def morning_greeting(request: Request, secret: str = ""):
    """由 Render Cron Job 调用。CRON_SECRET 为空或错误时一律拒绝。"""
    got = _provided_secret(request, secret)
    if not ops_secret_ok(got, (os.getenv("CRON_SECRET") or "").strip()):
        raise HTTPException(status_code=401, detail="无效的 CRON_SECRET")
    if not DB_READY or not SessionLocal:
        return {"status": "error", "message": "数据库未就绪，问候未写入"}
    db = SessionLocal()
    results = []
    try:
        users = db.query(User).all()
        db.close()
        for u in users:
            cid = u.client_id
            try:
                greeting = generate_greeting_text(cid)
                reflection = daily_reflection(cid)
                db2 = SessionLocal()
                try:
                    db2.add(ChatHistory(character="girl", role="assistant",
                                        content=greeting, affection=50,
                                        client_id=cid))
                    db2.commit()
                finally:
                    db2.close()
                print(f"[cron] 早安已写入 {cid}: {greeting[:30]}...", flush=True)
                results.append({"client_id": cid, "greeting": greeting,
                                "reflection": reflection})
            except Exception as ue:
                print(f"[cron] {cid} 问候/反思失败: {ue}", flush=True)
                results.append({"client_id": cid, "error": str(ue)})
        return {"status": "success", "users": len(results),
                "results": results,
                "time_utc": datetime.datetime.utcnow().isoformat()}
    except Exception as e:
        print(f"[cron] 写入失败: {traceback.format_exc()}", flush=True)
        return {"status": "error", "message": str(e)}
    finally:
        try:
            db.close()
        except Exception:
            pass


# ================= 7. Stripe 订阅支付 =================
STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY", "")
STRIPE_PRICE_ID = os.getenv("STRIPE_PRICE_ID", "")
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "")
if STRIPE_SDK_OK and STRIPE_SECRET_KEY:
    stripe.api_key = STRIPE_SECRET_KEY


def stripe_ready():
    return bool(STRIPE_SDK_OK and STRIPE_SECRET_KEY and STRIPE_PRICE_ID)


def set_pro_status(client_id: str, active: bool,
                   session_id: str = None, customer_id: str = None):
    if not (DB_READY and SessionLocal and client_id):
        return
    db = SessionLocal()
    try:
        row = (db.query(ProSubscription)
               .filter(ProSubscription.client_id == client_id).first())
        if not row:
            row = ProSubscription(client_id=client_id)
            db.add(row)
        row.status = "active" if active else "inactive"
        if session_id:
            row.stripe_session_id = session_id
        if customer_id:
            row.stripe_customer_id = customer_id
        db.commit()
        print(f"[stripe] client_id={client_id[:8]}... -> {row.status}", flush=True)
    except Exception as e:
        db.rollback()
        print(f"[stripe] 状态写入失败: {e}", flush=True)
    finally:
        db.close()


@app.post("/api/stripe/create-checkout-session")
def create_checkout_session(req: CheckoutRequest, request: Request):
    english = _viewer_locale(request, explicit=req.locale or "") == "en"
    if not stripe_ready():
        return {"status": "error", "code": "STRIPE_NOT_CONFIGURED",
                "message": _copy(
                    english,
                    "Stripe 尚未配置：请在 Render 环境变量中填入 STRIPE_SECRET_KEY 与 STRIPE_PRICE_ID",
                    "Stripe is not configured. Set STRIPE_SECRET_KEY and STRIPE_PRICE_ID. Payments are not enabled.")}
    if not req.client_id:
        return {"status": "error", "message": "缺少 client_id"}
    try:
        # 密钥存在时先核对价格。不一致就拒绝，避免界面写 ¥39.9 却按旧价格扣款。
        price = stripe.Price.retrieve(STRIPE_PRICE_ID)
        if not stripe_price_matches_cny(price):
            return {
                "status": "error",
                "code": "PRICE_MISMATCH",
                "message": (
                    f"界面价格是 {PRO_PRICE_LABEL}。STRIPE_PRICE_ID 必须是每月循环的 "
                    f"CNY 39.90 价格：type=recurring，interval=month，interval_count 为 1 或省略，"
                    f"currency=cny，unit_amount={STRIPE_CNY_UNIT_AMOUNT}。"
                    "年付或一次性价格不能用。请新建后更换 STRIPE_PRICE_ID。当前价格不一致，已拒绝结账。"
                ),
                **price_public_fields(),
            }
        session = stripe.checkout.Session.create(
            mode="subscription",
            line_items=[{"price": STRIPE_PRICE_ID, "quantity": 1}],
            success_url=f"{FRONTEND_URL}/?upgrade=success&client_id={req.client_id}",
            cancel_url=f"{FRONTEND_URL}/?upgrade=cancel",
            client_reference_id=req.client_id,
            metadata={"client_id": req.client_id},
            subscription_data={"metadata": {"client_id": req.client_id}},
            allow_promotion_codes=True,
        )
        return {"status": "success", "url": session.url}
    except Exception as e:
        print(f"[stripe] 创建会话失败: {traceback.format_exc()}", flush=True)
        return {"status": "error", "message": str(e)}


@app.post("/api/stripe/webhook")
async def stripe_webhook(request: Request):
    """Stripe 事件回调：验签后激活 / 取消 Pro 身份"""
    if not STRIPE_WEBHOOK_SECRET:
        return {"status": "error", "message": "未配置 STRIPE_WEBHOOK_SECRET"}
    payload = await request.body()
    sig = request.headers.get("stripe-signature", "")
    try:
        event = stripe.Webhook.construct_event(payload, sig, STRIPE_WEBHOOK_SECRET)
    except Exception as e:
        print(f"[stripe] 验签失败: {e}", flush=True)
        raise HTTPException(status_code=400, detail=f"Webhook 验签失败: {e}")

    etype = event.get("type")
    obj = event.get("data", {}).get("object", {})
    if etype == "checkout.session.completed":
        cid = obj.get("client_reference_id") or (obj.get("metadata") or {}).get("client_id")
        set_pro_status(cid, True, session_id=obj.get("id"),
                       customer_id=obj.get("customer"))
    elif etype in ("customer.subscription.deleted", "customer.subscription.paused"):
        cid = (obj.get("metadata") or {}).get("client_id")
        set_pro_status(cid, False)
    elif etype == "invoice.payment_succeeded":
        # 续费成功，确保状态仍为 active
        cid = (obj.get("subscription_details") or {}).get("metadata", {}).get("client_id")
        if cid:
            set_pro_status(cid, True)
    print(f"[stripe] 已处理事件: {etype}", flush=True)
    return {"received": True}


@app.get("/api/subscription/status")
def subscription_status(request: Request):
    user = require_user(request)
    pro = is_pro(user.client_id)
    premium = pro and not user.is_guest
    body = {"status": "success", "is_pro": pro,
            "plan": "pro" if pro else "free",
            "price": PRO_PRICE_LABEL,
            "stripe_configured": stripe_ready(),
            "memory_limit": None if pro else FREE_MEMORY_LIMIT,
            "free_memory_limit": FREE_MEMORY_LIMIT,
            "pro_note": (
                f"Pro（{PRO_PRICE_LABEL}）不限记忆条数，目标回顾最长 {PRO_LOOKBACK_DAYS} 天，"
                f"每月 {pro_tts_char_limit()} 字 CosyVoice，并导出更完整的对话。"
                "免费版记忆上限见 free_memory_limit，语音只用系统语音。"
            ),
            "voice": voice_account_view(
                user.client_id, premium,
                reason="free_plan" if not premium else "ok",
                engine="edge",
                tz=getattr(user, "timezone", "") or "",
            )}
    if premium and body["voice"]["reason"] != "fallback_error":
        if body["voice"]["remaining_chars"] > 0:
            body["voice"]["engine"] = "cosyvoice"
        else:
            body["voice"]["reason"] = "quota_exhausted"
            body["voice"]["engine"] = "edge"
    body.update(price_public_fields())
    return body


def dispatch_tool(name: str, args: dict, proposals: list) -> str:
    """工具分发。目标建议只进入 proposals，不写数据库。"""
    if name == "propose_goal_update":
        item, message = normalize_goal_proposal(args if isinstance(args, dict) else {})
        if item:
            proposals.append(item)
        return message
    fn = TOOL_FUNCTIONS.get(name)
    if not fn:
        return f"未知工具: {name}"
    try:
        return fn(**(args or {}))
    except TypeError as exc:
        return f"工具参数错误: {exc}"


# ================= 8. 核心聊天逻辑 =================
@app.post("/api/chat")
def chat(request: ChatRequest, http_request: Request):
    user = require_user(http_request)
    locale = resolve_locale(
        request.locale, http_request.headers.get("accept-language", ""), user.locale or "")
    if user.adult_confirmed == 0:
        english = locale == "en"
        return {
            "status": "error",
            "code": "MINOR_BLOCKED",
            "message": (
                "This companion is only for adults 18 or older. You can still export or delete data you already have."
                if english else
                "本服务只向年满 18 周岁的人提供拟人化陪伴。已有数据可以导出或删除。"
            ),
            "disclaimer": disclaimer_for_locale(locale),
        }
    cid = user.client_id
    char_id = offered_character_id(request.character_id)
    char_config = CHARACTERS[char_id]
    # 双模式：显式换挡优先，否则按语义+时段自动识别
    mode = detect_mode(request.user_message, request.mode)
    crisis = detect_crisis(request.user_message or "")

    # 多模态：图片先经 Qwen-VL 客观描述，人格化回复仍由 DeepSeek 完成
    image_desc = ""
    if request.image_data:
        if not request.image_data.startswith("data:image/") or len(request.image_data) > MAX_IMAGE_B64:
            raise HTTPException(status_code=413, detail=_copy(
                locale == "en", "图片过大或不支持，请小于 4MB",
                "The image is too large or unsupported. Please use one under 4 MB."))
        image_desc = ds_vl_describe(request.image_data, request.user_message)
        # 代码层兜底：即使 VL 提示词没守住，敏感内容也不能进入对话与记忆链路
        image_desc = sanitize_vl_description(image_desc)
        if image_desc:
            print(f"[chat] 图片已理解: {image_desc[:60]}...", flush=True)

    if not DB_READY or not SessionLocal:
        print("[chat] ⚠️ 数据库未就绪，本轮对话不会被保存", flush=True)

    db = SessionLocal() if DB_READY and SessionLocal else None
    try:
        current_affection = 50
        recent_records = []
        if db and user.is_guest:
            used = db.query(ChatHistory).filter(
                ChatHistory.client_id == cid, ChatHistory.role == "user").count()
            if used >= GUEST_MESSAGE_LIMIT:
                return {
                    "status": "error",
                    "code": "GUEST_LIMIT",
                    "message": _copy(
                        locale == "en",
                        "试用对话已用完。注册时把这次的 token 放进 guest_token，目标和记忆会转到正式账号。",
                        "The demo messages are used up. When you register, send this token as guest_token to keep the goals and memories."),
                    "messages_used": used,
                    "messages_limit": GUEST_MESSAGE_LIMIT,
                    "disclaimer": disclaimer_for_locale(locale),
                }
        if db:
            last_record = (db.query(ChatHistory)
                           .filter(ChatHistory.character == char_id,
                                   ChatHistory.client_id == cid)
                           .order_by(ChatHistory.id.desc()).first())
            current_affection = last_record.affection if last_record else 50

            user_msg = ChatHistory(character=char_id, role="user",
                                   content=request.user_message + ("（发了一张照片）" if request.image_data else ""),
                                   affection=current_affection,
                                   client_id=cid)
            db.add(user_msg)
            db.commit()

            # 只记事件类型，不把危机原文写进埋点
            log_event(cid, "message_sent", f"{char_id}|mode={mode}")
            if crisis["detected"]:
                log_event(cid, "crisis_flag", f"{char_id}|{crisis['level']}")
                print("[metrics] 检测到危机信号，已记录事件", flush=True)

            recent_records = (db.query(ChatHistory)
                              .filter(ChatHistory.character == char_id,
                                      ChatHistory.client_id == cid)
                              .order_by(ChatHistory.id.desc()).limit(16).all())
            recent_records.reverse()

        # 人设 + 目标优先的记忆 + 已确认目标 + 危机协议
        career = _career_for_turn(cid, request.user_message, locale)
        messages = [{"role": "system", "content": build_system_prompt(
            char_id, request.user_message, mode, client_id=cid,
            crisis_level=crisis["level"] or "", locale=locale,
            career_block=career_prompt_block(career, locale))}]
        for record in recent_records:
            # 跳过空内容与每日早安（早安是主动陪伴消息，不当作对话上下文）
            if record.content and not record.content.startswith("【早安】"):
                messages.append({"role": record.role, "content": record.content})
        if not messages or messages[-1].get("role") != "user":
            messages.append({"role": "user", "content": request.user_message or ""})

        # 把本轮图片的 VL 描述注入当前这条用户消息（图片本身不入库）
        if image_desc:
            for i in range(len(messages) - 1, -1, -1):
                if messages[i]["role"] == "user":
                    messages[i]["content"] += f"\n[附：对方发了一张照片，内容是：{image_desc}]"
                    break

        tools = build_tools()
        proposals = []
        reply, emotion = "", "caring" if crisis["detected"] else "neutral"
        try:
            response = client_chat.chat.completions.create(
                model="deepseek-chat",
                messages=messages,
                tools=tools,
                temperature=0.7
            )
            message = response.choices[0].message

            if message.tool_calls:
                print(f"\n【系统日志】触发工具调用: "
                      f"{[t.function.name for t in message.tool_calls]}", flush=True)
                messages.append(message)
                for tool_call in message.tool_calls:
                    try:
                        args = json.loads(tool_call.function.arguments or "{}")
                    except Exception:
                        args = {}
                    result = dispatch_tool(tool_call.function.name, args, proposals)
                    messages.append({"role": "tool", "tool_call_id": tool_call.id,
                                     "content": result})
                final_response = client_chat.chat.completions.create(
                    model="deepseek-chat", messages=messages, temperature=0.7)
                reply, emotion = parse_reply(final_response.choices[0].message.content)
            else:
                reply, emotion = parse_reply(message.content)
        except Exception as model_err:
            print(f"[chat] 模型调用失败: {type(model_err).__name__}", flush=True)
            if not crisis["detected"]:
                raise
            reply, emotion = "", "caring"
        reply = finalize_assistant_reply(reply, crisis["level"] or "", locale)
        # 好感度仍返回，避免旧前端缺字段，但不再因聊天加减分
        new_affection = current_affection if current_affection is not None else 50

        if db:
            ai_msg = ChatHistory(character=char_id, role="assistant",
                                 content=reply, affection=new_affection,
                                 client_id=cid)
            db.add(ai_msg)
            db.commit()

        # voice_enabled=False 时不合成。免费和试用永远不调用 CosyVoice / SiliconFlow。
        audio_url = None
        premium = _premium_user(user)
        tz = getattr(user, "timezone", "") or ""
        if not request.voice_enabled:
            voice_info = voice_account_view(cid, premium, reason="tts_disabled", engine="edge", tz=tz)
        else:
            try:
                clean_text_for_tts = re.sub(r'\(.*?\)', '', reply).strip()
                decision = decide_tts(cid, clean_text_for_tts, premium, tz=tz)
                audio_filename = f"voice_{char_id}_{int(datetime.datetime.now().timestamp())}.mp3"
                full_path = os.path.join(AUDIO_DIR, audio_filename)
                tts_config = speech_profile(char_config, locale, request.voice_variant)
                voice_override = None
                # 英文没有已核对的英文付费音色。中文 CosyVoice 和复刻都不拿来读英文。
                speak_paid = paid_speech_allowed(locale, decision["allow_paid"])
                # 只有付费额度够，才允许复刻音色；否则不能假装还是克隆声
                if speak_paid and request.cloned_voice and cid:
                    voice_override = get_cloned_voice(cid)
                if voice_override:
                    if mode == "story":
                        tts_config["ds_rate"] = (char_config.get("ds_rate") or 1.0) * 0.95
                    elif mode == "hold":
                        tts_config["ds_rate"] = (char_config.get("ds_rate") or 1.0) * 0.98
                    else:
                        tts_config["ds_rate"] = 1.05
                elif mode == "hold":
                    tts_config["ds_rate"] = (char_config.get("ds_rate") or 1.0) * 0.9
                    tts_config["rate"] = _edge_slow(tts_config.get("rate"), -6)
                elif mode == "story":
                    tts_config["ds_rate"] = (char_config.get("ds_rate") or 1.0) * 0.85
                    tts_config["rate"] = _edge_slow(tts_config.get("rate"), -10)
                outcome = {"engine": "edge", "ok": False, "paid": False, "attempted_paid": False}
                if clean_text_for_tts:
                    outcome = run_tts_in_thread(
                        clean_text_for_tts, full_path, tts_config, request.voice_variant,
                        voice_override=voice_override or None,
                        allow_paid=speak_paid)
                if outcome.get("paid") and outcome.get("ok"):
                    _add_tts_used(cid, decision["period"], len(clean_text_for_tts))
                    voice_info = voice_account_view(
                        cid, premium, reason="ok", engine="cosyvoice", tz=tz)
                elif outcome.get("attempted_paid") and not outcome.get("paid"):
                    voice_info = voice_account_view(
                        cid, premium, reason="fallback_error", engine="edge", tz=tz)
                else:
                    voice_info = voice_account_view(
                        cid, premium, reason=decision["reason"], engine="edge", tz=tz)
                if outcome.get("ok") and os.path.exists(full_path):
                    audio_url = f"/api/audio/{audio_filename}"
            except Exception as tts_err:
                print(f"[chat] TTS 生成失败（不影响回复）: {tts_err}", flush=True)
                voice_info = voice_account_view(
                    cid, premium, reason="fallback_error", engine="edge", tz=tz)

        # 危机内容不进入自动记忆。其余抽取仍不阻塞响应。
        if not crisis["detected"]:
            try:
                threading.Thread(target=extract_memories_async,
                                 args=(request.user_message, cid, locale),
                                 daemon=True).start()
            except Exception:
                pass

        return {
            "status": "success",
            "reply": reply,
            "emotion": emotion,
            "audio_url": audio_url,
            "affection": new_affection,
            "db_persisted": bool(db),
            "is_pro": premium,
            "mode": mode,
            "voice": voice_info,
            "goal_proposals": proposals,
            "career": career,
            "crisis": build_crisis_payload(crisis, _contact_view(user), locale),
            "compliance": {
                "adult_confirmed": _as_bool_or_none(user.adult_confirmed),
                "needs_adult_confirm": user.adult_confirmed is None,
                "is_guest": bool(user.is_guest),
                "locale": locale,
                "ai_disclosure": ai_disclosure_for_locale(locale),
            },
            "disclaimer": disclaimer_for_locale(locale),
        }
    except Exception as e:
        if db:
            db.rollback()
        print(f"[chat] Error: {traceback.format_exc()}", flush=True)
        return {"status": "error", "message": str(e)}
    finally:
        if db:
            db.close()


@app.post("/api/asr")
def api_asr(request: AsrRequest, http_request: Request):
    """服务端语音识别：浏览器录音 base64 → 文字（qwen3-asr-flash）"""
    english = _viewer_locale(http_request, explicit=request.locale or "") == "en"
    text_value = ds_asr(request.audio, english=english)
    return {"status": "success", "text": text_value}


@app.post("/api/voice-clone")
def api_voice_clone(request: CloneRequest, http_request: Request):
    """声音复刻仅 Pro。免费和试用不会向百炼创建音色。"""
    user = require_user(http_request)
    english = _viewer_locale(http_request, user) == "en"
    if not _premium_user(user):
        return _pro_required("声音复刻和 CosyVoice", english=english)
    cid = user.client_id
    key = ds_tts_key()
    if not key:
        raise HTTPException(status_code=503, detail=(
            "Voice clone is not configured." if english
            else "声音复刻未配置（缺少 DASHSCOPE_API_KEY）"))
    if not request.audio.startswith("data:audio/"):
        raise HTTPException(status_code=400, detail=(
            "This audio format is not supported." if english else "音频格式不支持"))
    if len(request.audio) > 14_000_000:
        raise HTTPException(status_code=413, detail=(
            "The recording is too large. Keep it under 30 seconds." if english
            else "录音太大，请控制在 30 秒内"))
    workspace = (os.getenv("DASHSCOPE_WORKSPACE_ID") or "").strip()
    custom_base = (os.getenv("DASHSCOPE_HTTP_BASE") or "").strip()
    if workspace and not custom_base:
        base = f"https://{workspace}.cn-beijing.maas.aliyuncs.com/api/v1"
    else:
        base = dashscope_http_base() + "/api/v1"
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    prefix = re.sub(r'[^a-zA-Z0-9]', '', cid)[:10] or "voice"
    try:
        r = requests.post(
            f"{base}/services/audio/tts/customization", headers=headers,
            json={"model": "voice-enrollment",
                  "input": {"action": "create_voice", "target_model": "cosyvoice-v2",
                            "prefix": prefix, "audio": request.audio}},
            timeout=120)
        if r.status_code != 200:
            print(f"[clone] 创建失败 HTTP {r.status_code}: {r.text[:300]}", flush=True)
            raise HTTPException(status_code=502, detail=(
                "Could not create the voice. Use at least 10 seconds of clear speech in a quiet room."
                if english else "复刻创建失败：请检查录音质量（需 ≥10 秒连续清晰人声，安静环境）"))
        voice_id = r.json()["output"]["voice_id"]
        status = ""
        for _ in range(30):
            time.sleep(1.5)
            q = requests.post(
                f"{base}/services/audio/tts/customization", headers=headers,
                json={"model": "voice-enrollment",
                      "input": {"action": "query_voice", "voice_id": voice_id}},
                timeout=60)
            status = (q.json().get("output") or {}).get("status", "")
            if status == "OK":
                break
            if status not in ("", "DEPLOYING"):
                raise HTTPException(status_code=502, detail=(
                    f"Voice clone failed ({status}). Try a quieter recording."
                    if english else f"复刻失败（{status}），请换一段更安静的录音再试"))
        if status != "OK":
            raise HTTPException(status_code=504, detail=(
                "Voice clone timed out. Try again later." if english else "复刻超时，请稍后重试"))
    except HTTPException:
        raise
    except Exception as e:
        print(f"[clone] 异常: {e}", flush=True)
        raise HTTPException(status_code=502, detail=(
            "Voice clone is unavailable. Try again later." if english else "复刻服务异常，请稍后再试"))
    if DB_READY and SessionLocal:
        db = SessionLocal()
        try:
            db.query(VoiceProfile).filter(VoiceProfile.client_id == cid).delete()
            db.add(VoiceProfile(client_id=cid, voice_id=voice_id))
            db.commit()
        finally:
            db.close()
    return {"status": "success", "voice_id": voice_id,
            "message": ("Your voice is ready." if english else "你的声音已经准备好了，可以开始讲故事了")}


# ================= 9. 音频文件 =================
@app.get("/api/audio/{filename}")
def get_audio(filename: str):
    safe_name = os.path.basename(filename)
    full_path = os.path.join(AUDIO_DIR, safe_name)
    if os.path.isfile(full_path):
        return FileResponse(full_path, media_type="audio/mpeg")
    return {"status": "error", "message": "音频不存在"}


# ================= 10. 角色系统 =================
_VOICE_OPTION_EN = {"治愈": "Gentle", "更稳": "Steadier", "沉稳": "Steady", "强势": "Firm"}


@app.get("/api/characters")
def list_characters(request: Request, locale: str = ""):
    user = None
    if (request.headers.get("Authorization") or "").startswith("Bearer "):
        user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    characters = []
    for cid, config in CHARACTERS.items():
        item = {"id": cid, "name": config["name"], "tagline": config["tagline"],
                "avatar": config["avatar"]}
        if config.get("voice_options"):
            options = []
            for option in config["voice_options"]:
                copied = dict(option)
                if english:
                    copied["name"] = _VOICE_OPTION_EN.get(copied.get("name"), copied.get("name"))
                options.append(copied)
            item["voice_options"] = options
        characters.append(item)
    return {"status": "success", "characters": characters}


def _preview_user(request: Request):
    """没带登录头就当免费用户。带了无效 token 则 401，避免把 Pro 误降级。"""
    if not (request.headers.get("Authorization") or "").startswith("Bearer "):
        return None
    return require_user(request)


@app.get("/api/voice-preview/{char_id}")
def voice_preview(char_id: str, request: Request, variant: str = "main",
                  client_id: str = "", locale: str = ""):
    """试听。未登录、免费、试用只用 Edge。Pro 在额度内才用 CosyVoice。"""
    if char_id in RETIRED_CHAR_IDS:
        char_id = DEFAULT_CHAR_ID
    config = CHARACTERS.get(char_id)
    if not config:
        english = _viewer_locale(request, explicit=locale) == "en"
        return {"status": "error", "message": _copy(english, "角色不存在", "Character not found.")}
    user = _preview_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    premium = _premium_user(user) if user else False
    owner_id = user.client_id if user else ""
    voice_override = None
    if variant == "clone":
        if not premium:
            return _pro_required("复刻音色试听", english=english)
        voice_override = get_cloned_voice(owner_id)
        if not voice_override:
            return {"status": "error", "message": (
                "You do not have a cloned voice yet. Record one first."
                if english else "还没有你的复刻音色，先去录一段")}
        vtag = "clone"
    else:
        vtag = variant if variant in ("main", "alt") else "main"
    loc = "en" if english else "zh-CN"
    profile = speech_profile(config, loc, vtag if vtag != "clone" else "main")
    text = profile["preview"]
    decision = decide_tts(owner_id or "anonymous", text, premium and bool(owner_id))
    # 英文试听固定走英文 Edge，避免中文 CosyVoice 读英文，也避免旧的中文缓存。
    speak_paid = paid_speech_allowed(loc, decision["allow_paid"])
    if english:
        voice_override = None
    engine_tag = "paid" if speak_paid else "edge"
    key_fp = hashlib.md5(
        (ds_tts_key() + "|" + sf_tts_key() + "|v6-rate|" + loc + "|" + profile["voice"]
         + "|" + profile.get("rate", "") + "|" + profile.get("pitch", "")).encode()
    ).hexdigest()[:8]
    filename = f"preview_{char_id}_{vtag}_{loc}_{engine_tag}_{key_fp}.mp3"
    full_path = os.path.join(AUDIO_DIR, filename)
    edge_path = os.path.join(AUDIO_DIR, f"preview_{char_id}_{vtag}_{loc}_edge_{key_fp}.mp3")
    try:
        if speak_paid and os.path.isfile(full_path):
            return FileResponse(full_path, media_type="audio/mpeg", headers={
                "X-Voice-Engine": "cosyvoice", "X-Voice-Reason": "ok"})
        if not speak_paid and os.path.isfile(edge_path):
            return FileResponse(edge_path, media_type="audio/mpeg", headers={
                "X-Voice-Engine": "edge", "X-Voice-Reason": decision["reason"]})
        preview_config = dict(profile)
        if voice_override:
            preview_config["ds_rate"] = 1.05
        outcome = run_tts_in_thread(
            text, full_path, preview_config, vtag,
            voice_override=voice_override, allow_paid=speak_paid)
        if outcome.get("paid") and outcome.get("ok"):
            _add_tts_used(owner_id, decision["period"], len(text))
            return FileResponse(full_path, media_type="audio/mpeg", headers={
                "X-Voice-Engine": "cosyvoice", "X-Voice-Reason": "ok"})
        if outcome.get("ok"):
            if full_path != edge_path and os.path.isfile(full_path):
                os.replace(full_path, edge_path)
            reason = "fallback_error" if outcome.get("attempted_paid") else decision["reason"]
            if os.path.isfile(edge_path):
                return FileResponse(edge_path, media_type="audio/mpeg", headers={
                    "X-Voice-Engine": "edge", "X-Voice-Reason": reason})
    except Exception as e:
        print(f"[voice-preview] 生成失败: {e}", flush=True)
    return {"status": "error", "message": _copy(english, "试听生成失败", "Could not generate the preview.")}


class AuditionRequest(BaseModel):
    voice: str
    model: str = "cosyvoice-v2"
    text: str = ""
    rate: float = None
    pitch: float = None


@app.post("/api/tts-audition")
def tts_audition(req: AuditionRequest, request: Request, locale: str = ""):
    """百炼音色选型。免费和试用直接拒绝，避免消耗 CosyVoice。"""
    user = require_user(request)
    english = _viewer_locale(request, user, locale) == "en"
    if not _premium_user(user):
        return _pro_required("CosyVoice 试听", english=english)
    if not ds_tts_key():
        return {"status": "error", "message": _copy(
            english, "DASHSCOPE_API_KEY 未配置", "Voice preview is not configured.")}
    fallback = ("This is a short preview sentence." if english
                else "这件事你心里早就有答案了，只是缺人替你把最后一层窗户纸捅破。说吧，我听着。")
    text = (req.text or "").strip() or fallback
    decision = decide_tts(user.client_id, text, True)
    if not decision["allow_paid"]:
        return {
            "status": "error",
            "code": "QUOTA_EXHAUSTED" if decision["reason"] == "quota_exhausted" else "TTS_UNAVAILABLE",
            "message": _copy(
                english,
                "本月 CosyVoice 额度不够这条试听，没有调用付费语音。",
                "This month's CosyVoice allowance is not enough for this preview. No paid voice was called."),
            "voice": voice_account_view(user.client_id, True, reason=decision["reason"], engine="edge"),
        }
    tag = hashlib.md5(f"{req.voice}|{req.model}|{req.rate}|{req.pitch}|{text}".encode()).hexdigest()[:12]
    full_path = os.path.join(AUDIO_DIR, f"audition_{tag}.mp3")
    if not os.path.isfile(full_path):
        ok = _ds_tts(text, full_path, req.voice, req.model, req.rate, req.pitch)
        if not ok:
            return {"status": "error", "code": "TTS_FAILED",
                    "message": _copy(
                        english,
                        f"音色 {req.voice}（{req.model}）合成失败，可能该音色不支持此模型",
                        "Could not synthesize this voice with that model."),
                    "voice": voice_account_view(user.client_id, True, reason="fallback_error", engine="edge")}
        _add_tts_used(user.client_id, decision["period"], len(text))
    return FileResponse(full_path, media_type="audio/mpeg", headers={
        "X-Voice-Engine": "cosyvoice", "X-Voice-Reason": "ok"})
