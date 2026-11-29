from typing import Any, List
from pydantic_settings import BaseSettings
from pydantic import Field, field_validator


# T12：模型高级能力的唯一配置源。调用方不得根据模型名前缀猜测能力；
# 新增或替换模型时只在这里登记，并由服务层统一执行 fail-closed 校验。
MODEL_CAPABILITIES: dict[str, dict[str, bool]] = {
    "deepseek-flash": {
        "tool_call": True,
        "json_output": True,
        "vision": True,
    },
    "deepseek-v4.1-flash": {  # 2026-10-12 已被官方下线，仅保留兼容登记
        "tool_call": True,
        "json_output": True,
        "vision": True,
    },
    "deepseek-v4-flash": {
        "tool_call": True,
        "json_output": True,
        "vision": True,
    },
    "qwen-vl-plus": {
        "tool_call": False,
        "json_output": True,
        "vision": True,
    },
    # VisionTool 的既有备用模型也必须显式登记，不能靠名称推断能力。
    "qwen-vl-max": {
        "tool_call": False,
        "json_output": True,
        "vision": True,
    },
}

# 阶段三 5.2 模型注册表：路由/能力校验/成本核算三个消费者的唯一事实源。
# 价格单位为 元/百万 token;初始值含占位成分（deepseek-chat 为公开牌价，
# 其余待 3-E 首轮校准）,价格变更必须走 PR 并更新 effective_from。
MODEL_REGISTRY: dict[str, dict[str, Any]] = {
    "deepseek-flash": {
        "provider": "deepseek", "tier": "light",
        "price_in_per_m": 1.0, "price_out_per_m": 4.0,
        "p95_latency_s": 2.0, "effective_from": "2026-10-12",
    },
    "deepseek-v4.1-flash": {  # 2026-10-12 已下线
        "provider": "deepseek", "tier": "light",
        "price_in_per_m": 1.0, "price_out_per_m": 4.0,
        "p95_latency_s": 2.0, "effective_from": "2026-10-11",
    },
    "deepseek-chat": {
        "provider": "deepseek", "tier": "standard",
        "price_in_per_m": 2.0, "price_out_per_m": 8.0,
        "p95_latency_s": 6.0, "effective_from": "2026-10-04",
    },
    "deepseek-v4-flash": {
        "provider": "deepseek", "tier": "light",
        "price_in_per_m": 1.0, "price_out_per_m": 4.0,
        "p95_latency_s": 2.0, "effective_from": "2026-10-04",
    },
    "qwen-vl-plus": {
        "provider": "dashscope", "tier": "vision",
        "price_in_per_m": 8.0, "price_out_per_m": 8.0,
        "p95_latency_s": 8.0, "effective_from": "2026-10-04",
    },
    "qwen-vl-max": {
        "provider": "dashscope", "tier": "vision",
        "price_in_per_m": 20.0, "price_out_per_m": 20.0,
        "p95_latency_s": 10.0, "effective_from": "2026-10-04",
    },
}

# 阶段三 5.1 规则路由表 v1（键 = TaskType.value,零额外模型调用）。
# T4 multimodal 不入文本路由表:视觉档由能力表强制。
MODEL_ROUTE_TABLE: dict[str, str] = {
    "knowledge": "deepseek-flash",
    "quick": "deepseek-flash",
    "concept": "deepseek-flash",
    "solution": "deepseek-flash",
}


def canonical_model_name(model: str | None) -> str:
    """Map historical model names to the single production model.

    2026-10-12: DeepSeek 官方下线 deepseek-v4.1-flash / deepseek-v4-flash，
    现存模型仅 deepseek-flash / deepseek-v4-pro（经 /v1/models 实测）。
    """
    value = (model or "").strip()
    if value in {"deepseek-flash", "deepseek-v4.1-flash", "deepseek-v4-flash", "deepseek-chat",
                 "qwen-vl-plus", "qwen-vl-max", "qwen-turbo", "qwen-max"}:
        return "deepseek-flash"
    return value


def canonical_base_url(base_url: str | None) -> str:
    """Prevent legacy DashScope URLs from activating a Qwen production route."""
    value = (base_url or "").strip().rstrip("/")
    if "dashscope.aliyuncs.com" in value.lower() or not value:
        return "https://api.deepseek.com/v1"
    return value


class Settings(BaseSettings):
    # 阈值待真实历史数据校准；环境变量用 JSON 对象配置。
    MASTERY_CONFIDENCE_CAP: dict[int, float] = Field(default_factory=lambda: {1: 0.50, 2: 0.80})
    MASTERY_CONFIDENCE_LEVELS: dict[str, tuple[int, int | None]] = Field(default_factory=lambda: {
        "insufficient": (0, 0), "low": (1, 1), "medium": (2, 2), "high": (3, None),
    })

    @field_validator("MASTERY_CONFIDENCE_CAP")
    @classmethod
    def validate_mastery_caps(cls, value):
        if any(count < 1 or not 0 <= cap <= 1 for count, cap in value.items()):
            raise ValueError("掌握度上限需为正整数证据数与 0..1 分值")
        return value

    @field_validator("MASTERY_CONFIDENCE_LEVELS")
    @classmethod
    def validate_mastery_levels(cls, value):
        if set(value) != {"insufficient", "low", "medium", "high"} or value["insufficient"] != (0, 0):
            raise ValueError("必须提供四档置信度，insufficient 为 (0, 0)")
        expected = 0
        for name in ("insufficient", "low", "medium", "high"):
            low, high = value[name]
            if low != expected or (name == "high" and high is not None) or (name != "high" and (high is None or high < low)):
                raise ValueError("置信度区间必须连续、不重叠，high 无上界")
            expected = high + 1 if high is not None else low
        return value

    # ---- T02 ReviewScheduler 间隔复习阈值：待真实复习数据校准 ----
    # 新错题首次排期的间隔（天）
    REVIEW_FIRST_INTERVAL_DAYS: int = 1
    # 复习答对后间隔的放大倍数（简单可解释策略，不引入 SM-2 等记忆曲线）
    REVIEW_CORRECT_MULTIPLIER: int = 2
    # 间隔上限（天），答对放大后不超过该值
    REVIEW_MAX_INTERVAL_DAYS: int = 30

    @field_validator("REVIEW_FIRST_INTERVAL_DAYS", "REVIEW_CORRECT_MULTIPLIER", "REVIEW_MAX_INTERVAL_DAYS")
    @classmethod
    def validate_review_scheduler_thresholds(cls, value):
        if value < 1:
            raise ValueError("间隔复习阈值必须为正整数（天/倍数）")
        return value

    APP_NAME: str = "数学AI助手"
    APP_VERSION: str = "1.6.0"
    APP_ENV: str = Field(default="development", alias="APP_ENV")
    DEBUG: bool = Field(default=False, alias="DEBUG")
    LOG_LEVEL: str = Field(default="INFO", alias="LOG_LEVEL")
    JSON_LOGS: bool = Field(default=True, alias="JSON_LOGS")
    METRICS_ENABLED: bool = Field(default=True, alias="METRICS_ENABLED")
    METRICS_BEARER_TOKEN: str = Field(default="", alias="METRICS_BEARER_TOKEN")
    # 阶段一质量闭环指标开关；关闭时后续质量埋点调用方应跳过上报。
    # 指标定义仍保留在 Prometheus registry 中，便于灰度期间保持契约稳定。
    QUALITY_METRICS_ENABLED: bool = Field(default=True, alias="QUALITY_METRICS_ENABLED")
    CRITIC_MODE: str = Field(default="off", alias="CRITIC_MODE")
    CRITIC_SAMPLE_RATE: float = Field(default=0.1, ge=0, le=1, alias="CRITIC_SAMPLE_RATE")
    # deterministic-mock = 离线确定性检查(零 Token);配置真实模型名后走 LLM 后验检查
    CRITIC_MODEL: str = Field(default="deterministic-mock", alias="CRITIC_MODEL")
    CRITIC_TIMEOUT_SECONDS: float = Field(default=30.0, gt=0, le=120, alias="CRITIC_TIMEOUT_SECONDS")
    # Critic 当日 Token 消耗上限:触顶自动降级为 off 并告警日志(路线图 3.5.4)
    CRITIC_MAX_DAILY_TOKENS: int = Field(default=200000, ge=0, alias="CRITIC_MAX_DAILY_TOKENS")
    AGENT_TOOL_GUARD_ENABLED: bool = Field(default=True, alias="AGENT_TOOL_GUARD_ENABLED")
    AGENT_TOOL_DEFAULT_TIMEOUT_SECONDS: float = Field(default=30.0, gt=0, alias="AGENT_TOOL_DEFAULT_TIMEOUT_SECONDS")
    AGENT_TOOL_RETRY_MAX: int = Field(default=1, ge=0, le=3, alias="AGENT_TOOL_RETRY_MAX")
    TOOL_RETRY_BACKOFF_BASE_SECONDS: float = Field(default=0.5, ge=0, le=30, alias="TOOL_RETRY_BACKOFF_BASE_SECONDS")
    CIRCUIT_ENABLED: bool = Field(default=True, alias="CIRCUIT_ENABLED")
    CIRCUIT_FAILURE_THRESHOLD: int = Field(default=5, ge=1, le=100, alias="CIRCUIT_FAILURE_THRESHOLD")
    CIRCUIT_WINDOW_SECONDS: float = Field(default=30.0, gt=0, alias="CIRCUIT_WINDOW_SECONDS")
    CIRCUIT_COOLDOWN_SECONDS: float = Field(default=60.0, gt=0, alias="CIRCUIT_COOLDOWN_SECONDS")
    SSE_HEARTBEAT_ENABLED: bool = Field(default=True, alias="SSE_HEARTBEAT_ENABLED")
    SSE_HEARTBEAT_SECONDS: float = Field(default=15.0, gt=0, le=120, alias="SSE_HEARTBEAT_SECONDS")
    # 阶段二 4.6.3 replay buffer 容量治理：超限淘汰最老事件，恢复遇 seq_hole 发 reset。
    SSE_BUFFER_MAX_EVENTS: int = Field(default=2000, ge=100, alias="SSE_BUFFER_MAX_EVENTS")
    SSE_BUFFER_MAX_BYTES: int = Field(default=2 * 1024 * 1024, ge=65536, alias="SSE_BUFFER_MAX_BYTES")
    SSE_STREAM_TTL_SECONDS: float = Field(default=300.0, gt=0, le=3600, alias="SSE_STREAM_TTL_SECONDS")
    # 阶段二 Agent 级预算（路线图 4.3）：总超时/迭代上限/Run 级 Token 预算。
    # Token 预算设为 0 表示关闭预算护栏。
    AGENT_TOTAL_TIMEOUT_SECONDS: float = Field(default=90.0, gt=0, le=600, alias="AGENT_TOTAL_TIMEOUT_SECONDS")
    AGENT_MAX_TOOL_ROUNDS: int = Field(default=5, ge=1, le=20, alias="AGENT_MAX_TOOL_ROUNDS")
    AGENT_MAX_TOTAL_TOKENS: int = Field(default=60000, ge=0, alias="AGENT_MAX_TOTAL_TOKENS")
    # 阶段二 4.4 分级降级：故障驱动的备用模型切换（L3）。候选与主模型共用
    # LLM_API_BASE / LLM_API_KEY；跨供应商映射待阶段三模型注册表。
    LLM_FAILOVER_ENABLED: bool = Field(default=False, alias="LLM_FAILOVER_ENABLED")
    LLM_FALLBACK_MODELS: list[str] = Field(default_factory=list, alias="LLM_FALLBACK_MODELS")
    LLM_FAILOVER_WINDOW_SECONDS: float = Field(default=60.0, gt=0, le=600, alias="LLM_FAILOVER_WINDOW_SECONDS")
    LLM_FAILOVER_FAILURES: int = Field(default=3, ge=1, le=20, alias="LLM_FAILOVER_FAILURES")
    LLM_FAILOVER_PROBE_SECONDS: float = Field(default=300.0, gt=0, le=3600, alias="LLM_FAILOVER_PROBE_SECONDS")
    # 阶段三 5.1 规则路由:默认关闭=现状;开启后按档位查表(零额外模型调用)。
    MODEL_ROUTING_ENABLED: bool = Field(default=False, alias="MODEL_ROUTING_ENABLED")
    MATHAI_MODEL_ROUTING: dict[str, str] = Field(default_factory=lambda: dict(MODEL_ROUTE_TABLE), alias="MATHAI_MODEL_ROUTING")
    # 阶段四 6.4 冲突检测与仲裁:默认关闭=现状;开启后写入路径做同 kind 近邻仲裁。
    MEMORY_CONFLICT_ENABLED: bool = Field(default=False, alias="MEMORY_CONFLICT_ENABLED")
    MEMORY_CONFLICT_MERGE_SIMILARITY: float = Field(default=0.92, ge=0, le=1, alias="MEMORY_CONFLICT_MERGE_SIMILARITY")
    MEMORY_CONFLICT_DETECT_SIMILARITY: float = Field(default=0.85, ge=0, le=1, alias="MEMORY_CONFLICT_DETECT_SIMILARITY")
    # 阶段五 7.1 学习路径(纯规则,零 LLM):薄弱判定阈值与每周容量。
    LEARNING_PATH_MASTERY_THRESHOLD: float = Field(default=0.6, ge=0.05, le=0.95, alias="LEARNING_PATH_MASTERY_THRESHOLD")
    LEARNING_PATH_WEEK_CAPACITY: int = Field(default=5, ge=1, le=20, alias="LEARNING_PATH_WEEK_CAPACITY")
    # 阶段六 8.4/12.2 灰度放量表:{"model_routing": 10} = 该 flag 对 10% 用户桶生效
    FEATURE_FLAG_ROLLOUT: dict[str, int] = Field(default_factory=dict, alias="FEATURE_FLAG_ROLLOUT")

    @field_validator("CRITIC_MODE")
    @classmethod
    def validate_critic_mode(cls, value):
        if value not in {"off", "sample", "all"}:
            raise ValueError("CRITIC_MODE must be off, sample, or all")
        return value

    # 开发/测试期临时旁路：允许 mock AI 生成的题正式发布。
    # 默认 False（与 §18 硬性规则一致，保护生产题库不被 mock 数据污染）；
    # 端到端联调或题库初始化时，可在 .env 设为 true。
    ALLOW_MOCK_PUBLISH: bool = Field(default=False, alias="ALLOW_MOCK_PUBLISH")

    DATABASE_URL: str = Field(
        default="sqlite:///./data/math_ai.db",
        alias="DATABASE_URL",
    )
    ASYNC_DATABASE_URL: str = Field(
        default="",
        alias="ASYNC_DATABASE_URL",
    )
    DB_USER: str = Field(default="mathai", alias="DB_USER")
    DB_PASSWORD: str = Field(default="changeme", alias="DB_PASSWORD")
    DB_NAME: str = Field(default="math_ai", alias="DB_NAME")
    DB_HOST: str = Field(default="localhost", alias="DB_HOST")
    DB_PORT: str = Field(default="5432", alias="DB_PORT")

    REDIS_URL: str = Field(
        default="redis://localhost:6379/0",
        alias="REDIS_URL",
    )

    # Track A 9.4 缓存分层按层开关（默认全关）。键只覆盖全局内容
    # （公开题库的嵌入/向量检索）；用户作用域数据未设计编键前不得接入。
    CACHE_EMBEDDINGS_ENABLED: bool = Field(
        default=False,
        alias="CACHE_EMBEDDINGS_ENABLED",
    )
    CACHE_VECTOR_SEARCH_ENABLED: bool = Field(
        default=False,
        alias="CACHE_VECTOR_SEARCH_ENABLED",
    )

    CORS_ORIGINS: List[str] = Field(
        default=[
            "http://localhost:8000",
            "http://127.0.0.1:8000",
            "http://localhost:9000",
            "http://127.0.0.1:9000",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ],
        alias="CORS_ORIGINS",
    )
    CORS_MAX_AGE: int = Field(default=600, alias="CORS_MAX_AGE")

    JWT_SECRET_KEY: str = Field(
        default="math-ai-jwt-secret-must-be-overridden-in-production",
        alias="JWT_SECRET_KEY",
    )
    # 默认管理员凭据（内容审核后台登录用）。
    # 仅在两者都非空时，lifespan 才会创建/确认管理员角色。
    # 注意：pydantic-settings 仅把这些值读入 settings 对象、不会写回 os.environ，
    # 因此 init_default_admin 必须读 settings 而非 os.environ。
    ADMIN_USERNAME: str = Field(default="", alias="ADMIN_USERNAME")
    ADMIN_PASSWORD: str = Field(default="", alias="ADMIN_PASSWORD")
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(
        default=60 * 24, alias="JWT_ACCESS_TOKEN_EXPIRE_MINUTES"
    )
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = Field(
        default=30, alias="JWT_REFRESH_TOKEN_EXPIRE_DAYS"
    )

    # ── 登录与限流安全 ──
    # 账户锁定按 user_id 维度累计；限流预算按 IP 维度控制爆破频次，两者分离，
    # 避免共享出口 IP（宿舍/机房）的多个学生被连带误锁。
    LOGIN_MAX_FAILED_ATTEMPTS: int = Field(default=5, alias="LOGIN_MAX_FAILED_ATTEMPTS")
    LOGIN_LOCK_MINUTES: int = Field(default=15, alias="LOGIN_LOCK_MINUTES")
    # 仅当 socket 对端命中下列 CIDR 时，才采信 X-Forwarded-For 作为客户端 IP。
    # 生产拓扑里 frontend nginx 走 docker bridge（172.16.0.0/12）。
    # 逗号分隔字符串而非 List，避免 pydantic-settings 对 env 值做 JSON 解析。
    TRUSTED_PROXY_CIDRS: str = Field(
        default="172.16.0.0/12,127.0.0.1", alias="TRUSTED_PROXY_CIDRS"
    )

    # ── AI 能力开关 ──
    AI_ENABLED: bool = Field(default=True, alias="AI_ENABLED")

    DASHSCOPE_API_KEY: str = Field(default="", alias="DASHSCOPE_API_KEY")

    ENCRYPTION_KEY: str = Field(default="", alias="ENCRYPTION_KEY")

    INPUT_MAX_LENGTH: int = 50000
    RATE_LIMIT_PER_MINUTE: int = 30

    AUTO_MIGRATE: bool = Field(
        default=False, alias="AUTO_MIGRATE"
    )

    # ── LLM 配置 ──
    # 所有生产 AI 链路统一使用 DeepSeek-V4.1-Flash。
    LLM_API_KEY: str = Field(default="", alias="LLM_API_KEY")
    LLM_API_BASE: str = Field(
        default="https://api.deepseek.com/v1",
        alias="LLM_API_BASE",
    )
    LLM_MODEL: str = Field(default="deepseek-flash", alias="LLM_MODEL")
    LLM_MATH_MODEL: str = Field(default="deepseek-flash", alias="LLM_MATH_MODEL")
    VISION_MODEL: str = Field(default="deepseek-flash", alias="VISION_MODEL")
    LLM_TEMPERATURE: float = Field(default=0.3, alias="LLM_TEMPERATURE")
    LLM_MAX_TOKENS: int = Field(default=4096, alias="LLM_MAX_TOKENS")
    LLM_STREAMING: bool = Field(default=True, alias="LLM_STREAMING")

    # ── 向量数据库配置 ──
    QDRANT_HOST: str = Field(default="localhost", alias="QDRANT_HOST")
    QDRANT_PORT: int = Field(default=6333, alias="QDRANT_PORT")
    VECTOR_EMBEDDING_MODEL: str = Field(default="BAAI/bge-small-zh-v1.5", alias="VECTOR_EMBEDDING_MODEL")
    VECTOR_SIZE: int = Field(default=512, alias="VECTOR_SIZE")
    QUESTION_QDRANT_COLLECTION: str = Field(default="math_questions_bge_zh_v1", alias="QUESTION_QDRANT_COLLECTION")
    # T04：待校准初始值，不是经验常数；应使用版本化校准集随 embedding 模型复核。
    QUESTION_DEDUP_THRESHOLD: float = Field(default=0.92, alias="QUESTION_DEDUP_THRESHOLD")
    OUTBOX_BATCH_SIZE: int = Field(default=50, alias="OUTBOX_BATCH_SIZE")
    OUTBOX_MAX_RETRIES: int = Field(default=8, alias="OUTBOX_MAX_RETRIES")
    OUTBOX_POLL_SECONDS: int = Field(default=5, alias="OUTBOX_POLL_SECONDS")

    @field_validator("QUESTION_DEDUP_THRESHOLD")
    @classmethod
    def validate_question_dedup_threshold(cls, value):
        if not 0 < value <= 1:
            raise ValueError("题目向量查重阈值必须在 (0, 1] 范围内")
        return value

    # ── 记忆系统配置 ──
    MEMORY_ENABLED: bool = Field(default=True, alias="MEMORY_ENABLED")
    MEMORY_SHORT_TERM_CAPACITY: int = Field(default=20, alias="MEMORY_SHORT_TERM_CAPACITY")
    # Agent 输入上下文的硬上限（不含系统提示词和当前问题）。按字符估算，
    # 防止长会话把模型上下文窗口耗尽；真正的 token usage 仍以供应商返回为准。
    AGENT_CONTEXT_MAX_MESSAGES: int = Field(default=20, alias="AGENT_CONTEXT_MAX_MESSAGES")
    AGENT_CONTEXT_MAX_CHARS: int = Field(default=12000, alias="AGENT_CONTEXT_MAX_CHARS")
    AGENT_CONTEXT_MAX_TOKENS: int = Field(default=4000, alias="AGENT_CONTEXT_MAX_TOKENS")
    CHAT_CONTEXT_SHADOW_ENABLED: bool = Field(default=False, alias="CHAT_CONTEXT_SHADOW_ENABLED")
    CHAT_CONTEXT_INJECTION_ENABLED: bool = Field(default=False, alias="CHAT_CONTEXT_INJECTION_ENABLED")
    CHAT_CONTEXT_TRIGGER_RATIO: float = Field(default=0.75, ge=0.60, le=0.85, alias="CHAT_CONTEXT_TRIGGER_RATIO")
    CHAT_CONTEXT_MAX_REVISIONS: int = Field(default=20, ge=1, le=1000, alias="CHAT_CONTEXT_MAX_REVISIONS")
    MEMORY_RETRIEVE_TOP_K: int = Field(default=7, alias="MEMORY_RETRIEVE_TOP_K")
    MEMORY_RETRIEVE_MIN_SCORE: float = Field(default=0.3, alias="MEMORY_RETRIEVE_MIN_SCORE")
    MEMORY_QDRANT_COLLECTION: str = Field(default="user_memories_bge_zh_v1", alias="MEMORY_QDRANT_COLLECTION")
    MEMORY_QDRANT_VECTOR_SIZE: int = Field(default=512, alias="MEMORY_QDRANT_VECTOR_SIZE")
    MEMORY_EMBEDDING_MODEL: str = Field(default="BAAI/bge-small-zh-v1.5", alias="MEMORY_EMBEDDING_MODEL")
    MEMORY_DECAY_INTERVAL_MINUTES: int = Field(default=1440, alias="MEMORY_DECAY_INTERVAL_MINUTES")
    MEMORY_PROFILE_CACHE_TTL: int = Field(default=86400, alias="MEMORY_PROFILE_CACHE_TTL")
    MEMORY_EVENT_IDEMPOTENCY_TTL: int = Field(default=86400, alias="MEMORY_EVENT_IDEMPOTENCY_TTL")
    MEMORY_BATCH_WRITE_SIZE: int = Field(default=10, alias="MEMORY_BATCH_WRITE_SIZE")
    MEMORY_USER_RATE_LIMIT: int = Field(default=1, alias="MEMORY_USER_RATE_LIMIT")

    # ── 出题系统适配器配置 ──
    QUESTION_SYSTEM_MODE: str = Field(default="mock", alias="QUESTION_SYSTEM_MODE")
    QUESTION_SYSTEM_API_KEY: str = Field(default="", alias="QUESTION_SYSTEM_API_KEY")
    QUESTION_SYSTEM_BASE_URL: str = Field(default="", alias="QUESTION_SYSTEM_BASE_URL")

    # ── 推荐引擎配置 ──
    RAG_ENABLED: bool = Field(default=True, alias="RAG_ENABLED")
    RAG_ENABLE_AI_EXPLANATION: bool = Field(default=True, alias="RAG_ENABLE_AI_EXPLANATION")
    RAG_ENABLE_VECTOR_SEARCH: bool = Field(default=True, alias="RAG_ENABLE_VECTOR_SEARCH")
    RAG_DEFAULT_RECOMMEND_COUNT: int = Field(default=5, alias="RAG_DEFAULT_RECOMMEND_COUNT")
    RAG_HYBRID_SEARCH_TOP_K: int = Field(default=20, alias="RAG_HYBRID_SEARCH_TOP_K")

    # ── Content Ingestion（Step 1.1-C）──
    # MinerU 独立 runtime 的可执行文件路径。生产代码只读配置，不硬编码 Demo venv 路径。
    MINERU_EXECUTABLE: str = Field(default="", alias="MINERU_EXECUTABLE")
    # MinerU 模型源（huggingface / modelscope）。传递到 subprocess env，
    # 确保 dedicated venv 命中用户级 ModelScope 模型缓存，而非触发重新下载。
    MINERU_MODEL_SOURCE: str = Field(default="modelscope", alias="MINERU_MODEL_SOURCE")
    # 正式存储根目录（仅 metadata 的相对 storage_key 落 PostgreSQL，不存绝对路径）
    CONTENT_STORAGE_ROOT: str = Field(default="./runtime/content", alias="CONTENT_STORAGE_ROOT")
    # 上传/解析安全上限（由配置而非散落的硬编码）
    CONTENT_MAX_UPLOAD_BYTES: int = Field(default=50 * 1024 * 1024, alias="CONTENT_MAX_UPLOAD_BYTES")
    CONTENT_MAX_PAGES: int = Field(default=500, alias="CONTENT_MAX_PAGES")
    # 结构化批量导入（CSV/JSON）行数上限
    CONTENT_MAX_STRUCTURED_ROWS: int = Field(default=2000, alias="CONTENT_MAX_STRUCTURED_ROWS")
    # 内容导入保留策略：failed/全部拒绝批次超过该天数后清除源文件；
    # AI 分析运行超过该天数且不在保留窗口内时截断大 payload（保留审计骨架）。
    CONTENT_RETENTION_DAYS: int = Field(default=180, alias="CONTENT_RETENTION_DAYS")
    CONTENT_ANALYSIS_RUN_KEEP: int = Field(default=3, alias="CONTENT_ANALYSIS_RUN_KEEP")
    # 单次解析 subprocess 超时（秒）
    CONTENT_PARSER_TIMEOUT_SECONDS: int = Field(default=600, alias="CONTENT_PARSER_TIMEOUT_SECONDS")
    # 可选的重型版面解析 sidecar；留空时自动路由不会发起网络调用。
    LAYOUT_WORKER_URL: str = Field(default="", alias="LAYOUT_WORKER_URL")
    LAYOUT_WORKER_TIMEOUT_SECONDS: int = Field(default=120, ge=5, le=900, alias="LAYOUT_WORKER_TIMEOUT_SECONDS")
    # 按页提交可提供真实进度和单页失败定位；关闭后可回退为整 PDF 请求。
    LAYOUT_WORKER_PAGEWISE: bool = Field(default=True, alias="LAYOUT_WORKER_PAGEWISE")

    # ── 手写笔记（T02；SQL 只存已校验的相对 storage_key）──
    NOTE_STORAGE_ROOT: str = Field(default="./runtime/notes", alias="NOTE_STORAGE_ROOT")
    NOTE_MAX_REVISION_BYTES: int = Field(default=5 * 1024 * 1024, alias="NOTE_MAX_REVISION_BYTES")
    NOTE_MAX_ASSET_BYTES: int = Field(default=20 * 1024 * 1024, alias="NOTE_MAX_ASSET_BYTES")
    NOTE_ASSET_CLEANUP_DELAY_HOURS: int = Field(default=24, alias="NOTE_ASSET_CLEANUP_DELAY_HOURS")
    NOTE_RETENTION_HOURS: int = Field(default=24 * 30, alias="NOTE_RETENTION_HOURS")

    # ── MathAnimator（T15，默认关闭；启用后由对话 Agent 工具按教学价值触发）──
    MATH_ANIMATION_ENABLED: bool = Field(default=False, alias="MATH_ANIMATION_ENABLED")
    ANIMATION_STORAGE_ROOT: str = Field(default="./runtime/animations", alias="ANIMATION_STORAGE_ROOT")
    ANIMATION_RENDERER_IMAGE: str = Field(default="", alias="ANIMATION_RENDERER_IMAGE")
    ANIMATION_RENDER_TIMEOUT_SECONDS: int = Field(default=30, ge=1, le=300, alias="ANIMATION_RENDER_TIMEOUT_SECONDS")
    ANIMATION_MAX_OUTPUT_BYTES: int = Field(default=20 * 1024 * 1024, ge=1, alias="ANIMATION_MAX_OUTPUT_BYTES")
    ANIMATION_MAX_ATTEMPTS: int = Field(default=2, ge=1, le=2, alias="ANIMATION_MAX_ATTEMPTS")
    ANIMATION_WORKER_CONCURRENCY: int = Field(default=1, ge=1, le=4, alias="ANIMATION_WORKER_CONCURRENCY")
    ANIMATION_JOB_LEASE_SECONDS: int = Field(default=60, ge=10, le=600, alias="ANIMATION_JOB_LEASE_SECONDS")

    # ── Content AI Pipeline（Step 1.1-E2-A0）──
    # 选择 AI 内容分析 provider：开发阶段默认 mock（不调用任何真实 AI API、
    # 不消耗 token、不要求 API Key）。真实 provider 启用后，只需在 .env 配置对应
    # API Key，后端自动检测并切换，UI / API / DB / workflow 不变。
    #   可选值：mock（默认） / deepseek（真实，OpenAI 兼容，填 DEEPSEEK_API_KEY） / qwen（占位 stub）
    CONTENT_AI_PROVIDER: str = Field(default="mock", alias="CONTENT_AI_PROVIDER")
    # 真实 Qwen provider 配置契约（仅后端读取；API Key 永不离开后端、永不传入前端）。
    # 当前 QwenContentAIProvider 仍为 stub（调用即 AI_PROVIDER_NOT_IMPLEMENTED）。
    QWEN_API_KEY: str = Field(default="", alias="QWEN_API_KEY")
    QWEN_MODEL: str = Field(default="qwen-max", alias="QWEN_MODEL")
    QWEN_BASE_URL: str = Field(
        default="https://dashscope.aliyuncs.com/compatible-mode/v1",
        alias="QWEN_BASE_URL",
    )
    # 真实 DeepSeek provider 配置契约（OpenAI 兼容；API Key 只从环境变量读取）。
    # 默认 base_url 为 DeepSeek 官方兼容端点；DEEPSEEK_MODEL 可填 deepseek-chat / deepseek-reasoner。
    DEEPSEEK_API_KEY: str = Field(default="", alias="DEEPSEEK_API_KEY")
    DEEPSEEK_MODEL: str = Field(default="deepseek-flash", alias="DEEPSEEK_MODEL")
    DEEPSEEK_BASE_URL: str = Field(
        default="https://api.deepseek.com/v1",
        alias="DEEPSEEK_BASE_URL",
    )
    DEEPSEEK_TIMEOUT_SECONDS: int = Field(default=60, alias="DEEPSEEK_TIMEOUT_SECONDS")

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }


settings = Settings()
