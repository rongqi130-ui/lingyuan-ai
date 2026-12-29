# 数据层：定义 MySQL 表、数据库连接池和对外返回字段。阅读顺序：表模型 → engine/DB → serialize。
# 读取环境变量及系统信息；环境配置属于后端，不写进网页。
import os
from datetime import date, datetime, timezone
# Path 用对象拼接和解析路径，避免手写不同系统的路径分隔符。
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy import create_engine, String, Text, Integer, ForeignKey, DateTime, JSON, Boolean, Date, LargeBinary
from sqlalchemy.engine import URL
# ORM 把 Python 对象映射到数据库行；会话用于管理查询和事务。
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

# 从当前源码文件定位项目根目录，不依赖用户在哪个目录执行命令。
ROOT = Path(__file__).resolve().parents[1]
# 读取本地 .env；默认不覆盖进程已有环境变量，所以服务器可用容器环境变量配置。
load_dotenv(ROOT / '.env')

# 统一获取 UTC 时间，再移除时区标记以适配当前 MySQL DateTime 列；返回给前端时会补 Z 表示 UTC。
def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)

# SQLAlchemy 声明式基类：所有继承它的表模型会登记到同一个 metadata，便于统一建表。
class Base(DeclarativeBase):
    pass

# 用户表：保存用户名与密码哈希；原始密码绝不持久保存。
class User(Base):
    __tablename__ = 'users'
    # 主键，唯一标识这条记录。
    id: Mapped[int] = mapped_column(primary_key=True)
    # 唯一用户名，用于登录查找。
    username: Mapped[str] = mapped_column(String(40), unique=True)
    # 带盐的密码哈希，不是明文密码。
    password_hash: Mapped[str] = mapped_column(String(256))
    # 创建时间；default=now 传函数，由插入时调用。
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

# 登录会话表：浏览器持有随机 token，数据库只保存 token 的 SHA-256 摘要及有效期。
class AssistantModel(Base):
    __tablename__ = 'assistant_models'
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    name: Mapped[str] = mapped_column(String(80))
    base_url: Mapped[str] = mapped_column(String(500))
    model: Mapped[str] = mapped_column(String(180))
    encrypted_key: Mapped[str] = mapped_column(Text)
    priority: Mapped[int] = mapped_column(Integer, default=10)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class Session(Base):
    __tablename__ = 'sessions'
    # 随机会话凭证的摘要，用作会话主键。
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    # 关联 users.id，表示数据属于哪个用户。
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    # 会话截止时间，认证时必须检查。
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)

# 资料表：每个用户一条资料，保存头像、经验和最后签到日；user_id 同时是外键和主键。
class Profile(Base):
    __tablename__ = 'user_profiles'
    # 关联 users.id，表示数据属于哪个用户。
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), primary_key=True)
    # 保存枚举编码，显示文案由前端提供。
    gender: Mapped[str] = mapped_column(String(16), default='private')
    # 规范化后的头像二进制数据。
    avatar: Mapped[bytes | None] = mapped_column(LargeBinary(length=16777215), nullable=True)
    # 头像版本，用于更新前端图片地址。
    avatar_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 累计经验，由签到逻辑增加。
    experience: Mapped[int] = mapped_column(Integer, default=0)
    # 最近一次签到时的连续天数。
    streak: Mapped[int] = mapped_column(Integer, default=0)
    # 最后签到的北京时间日期。
    last_checkin: Mapped[date | None] = mapped_column(Date, nullable=True)

# 签到流水：user_id 与 day 组成联合主键，使同一用户同一天最多保存一条签到记录。
class CheckIn(Base):
    __tablename__ = 'daily_checkins'
    # 关联 users.id，表示数据属于哪个用户。
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), primary_key=True)
    # 签到日期，与用户 ID 组成唯一键。
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    # 累计经验，由签到逻辑增加。
    experience: Mapped[int] = mapped_column(Integer)
    # 最近一次签到时的连续天数。
    streak: Mapped[int] = mapped_column(Integer)
    # 创建时间；default=now 传函数，由插入时调用。
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

# 登录流水：记录成功登录时间、IP、估算位置和设备；session_hash 用来标出当前登录。
class LoginRecord(Base):
    __tablename__ = 'login_records'
    # 主键，唯一标识这条记录。
    id: Mapped[int] = mapped_column(primary_key=True)
    # 关联 users.id，表示数据属于哪个用户。
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    # 创建时间；default=now 传函数，由插入时调用。
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    # 兼容 IPv4/IPv6 的文本地址。
    ip_address: Mapped[str] = mapped_column(String(45))
    # IP 推测地区，不是精确定位。
    location: Mapped[str] = mapped_column(String(240))
    # 从 User-Agent 推测的设备类型。
    device: Mapped[str] = mapped_column(String(120))
    # 推测的浏览器名称及版本。
    browser: Mapped[str] = mapped_column(String(120))
    # 区分注册登录与普通登录。
    event: Mapped[str] = mapped_column(String(24))
    # 对应会话摘要，用来识别当前设备的记录。
    session_hash: Mapped[str] = mapped_column(String(64))
    # 是否选择七天保持登录。
    remember_me: Mapped[bool] = mapped_column(Boolean, default=False)

# 生成任务表：原始中文 prompt 与内部 model_prompt 分开存放，状态和输出索引用于恢复与展示。
class Job(Base):
    __tablename__ = 'generations'
    # 主键，唯一标识这条记录。
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 关联 users.id，表示数据属于哪个用户。
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    # 用户请求取消的标志，不等同于任务已经终止。
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default='0')
    # 文生图或图生视频模式。
    mode: Mapped[str] = mapped_column(String(24), default='text_to_image', server_default='text_to_image')
    # 视频帧数，不是秒数。
    frames: Mapped[int] = mapped_column(Integer, default=49, server_default='49')
    # 保存在任务目录中的首帧文件名，可为空。
    input_image: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # 用户输入的原始中文描述，可返回前端。
    prompt: Mapped[str] = mapped_column(Text)
    # 内部模型提示词，不放入对外序列化字段。
    model_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 优化失败后是否使用了原文，供前端显示提示。
    optimization_fallback: Mapped[bool] = mapped_column(Boolean, default=False, server_default='0')
    # 输出宽度，单位像素。
    width: Mapped[int] = mapped_column(Integer)
    # 输出高度，单位像素。
    height: Mapped[int] = mapped_column(Integer)
    # 以字符串保存随机种子；提交工作流时转回整数。
    seed: Mapped[str] = mapped_column(String(24))
    # 采样步数，影响生成耗时但不保证越大越好。
    steps: Mapped[int] = mapped_column(Integer)
    # 任务状态，如 queued/running/completed。
    status: Mapped[str] = mapped_column(String(24), default='queued', index=True)
    # 展示进度，最终保存成功才到 100。
    progress: Mapped[int] = mapped_column(Integer, default=0)
    # 给用户的状态说明。
    message: Mapped[str] = mapped_column(Text, default='等待生成')
    # ComfyUI 返回的任务编号，用于查询和恢复。
    prompt_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # WebSocket 客户端标识，连接与提交必须对应。
    client_id: Mapped[str] = mapped_column(String(36))
    # 图片或视频描述列表；default=list 每次创建新列表，避免共享可变默认值。
    images: Mapped[list] = mapped_column(JSON, default=list)
    # 创建时间；default=now 传函数，由插入时调用。
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    # 软删除时间；为空表示不在回收站。
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 任务结束时间，成功、失败或取消均可能填写。
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

# 用 URL.create 传递独立字段，密码含 @、冒号等字符时也不必手动拼接转义连接串。
url = URL.create('mysql+pymysql', username=os.getenv('DB_USER', 'prompt_studio'),
                 password=os.getenv('DB_PASSWORD', ''), host=os.getenv('DB_HOST', '127.0.0.1'),
                 port=int(os.getenv('DB_PORT', '33317')), database=os.getenv('DB_NAME', 'prompt_studio'),
                 query={'charset': 'utf8mb4'})
# 连接池复用连接；pre_ping 检查失效连接，recycle 定期回收，避免 MySQL 空闲断连。
engine = create_engine(url, pool_pre_ping=True, pool_recycle=1800, connect_args={'connect_timeout': 5})
# 创建会话工厂；expire_on_commit=False 允许提交后继续读取已加载字段，但不自动保证数据最新。
DB = sessionmaker(engine, expire_on_commit=False)

# 使用字段白名单构造浏览器可见的任务数据，特意不返回 model_prompt。
# 对比案例：不要直接返回 job.__dict__，否则新增内部字段时可能意外泄露模型提示词或 ORM 状态。
def serialize(job):
    return {k: getattr(job, k) for k in ('id', 'mode', 'frames', 'prompt', 'width', 'height', 'seed', 'steps',
            'status', 'progress', 'message', 'prompt_id', 'images', 'optimization_fallback')} | {
        'status': 'cancelling' if job.cancel_requested and job.status not in {'completed', 'failed', 'cancelled'} else job.status,
        'input_url': f'/api/jobs/{job.id}/input' if job.input_image else None,
        'deleted_at': job.deleted_at.isoformat() + 'Z' if job.deleted_at else None,
        'created_at': job.created_at.isoformat() + 'Z',
        'completed_at': job.completed_at.isoformat() + 'Z' if job.completed_at else None}
