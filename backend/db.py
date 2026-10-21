import os
from datetime import date, datetime, timezone
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy import create_engine, String, Text, Integer, ForeignKey, DateTime, JSON, Boolean, Date, LargeBinary
from sqlalchemy.engine import URL
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / '.env')

def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)

class Base(DeclarativeBase):
    pass

class User(Base):
    __tablename__ = 'users'
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(40), unique=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

class Session(Base):
    __tablename__ = 'sessions'
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)

class Profile(Base):
    __tablename__ = 'user_profiles'
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), primary_key=True)
    gender: Mapped[str] = mapped_column(String(16), default='private')
    avatar: Mapped[bytes | None] = mapped_column(LargeBinary(length=16777215), nullable=True)
    avatar_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    experience: Mapped[int] = mapped_column(Integer, default=0)
    streak: Mapped[int] = mapped_column(Integer, default=0)
    last_checkin: Mapped[date | None] = mapped_column(Date, nullable=True)

class CheckIn(Base):
    __tablename__ = 'daily_checkins'
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    experience: Mapped[int] = mapped_column(Integer)
    streak: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

class LoginRecord(Base):
    __tablename__ = 'login_records'
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    ip_address: Mapped[str] = mapped_column(String(45))
    location: Mapped[str] = mapped_column(String(240))
    device: Mapped[str] = mapped_column(String(120))
    browser: Mapped[str] = mapped_column(String(120))
    event: Mapped[str] = mapped_column(String(24))
    session_hash: Mapped[str] = mapped_column(String(64))
    remember_me: Mapped[bool] = mapped_column(Boolean, default=False)

class Job(Base):
    __tablename__ = 'generations'
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default='0')
    mode: Mapped[str] = mapped_column(String(24), default='text_to_image', server_default='text_to_image')
    frames: Mapped[int] = mapped_column(Integer, default=49, server_default='49')
    input_image: Mapped[str | None] = mapped_column(String(100), nullable=True)
    prompt: Mapped[str] = mapped_column(Text)
    model_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    optimization_fallback: Mapped[bool] = mapped_column(Boolean, default=False, server_default='0')
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    seed: Mapped[str] = mapped_column(String(24))
    steps: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), default='queued', index=True)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str] = mapped_column(Text, default='等待生成')
    prompt_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    client_id: Mapped[str] = mapped_column(String(36))
    images: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

url = URL.create('mysql+pymysql', username=os.getenv('DB_USER', 'prompt_studio'),
                 password=os.getenv('DB_PASSWORD', ''), host=os.getenv('DB_HOST', '127.0.0.1'),
                 port=int(os.getenv('DB_PORT', '33317')), database=os.getenv('DB_NAME', 'prompt_studio'),
                 query={'charset': 'utf8mb4'})
engine = create_engine(url, pool_pre_ping=True, pool_recycle=1800, connect_args={'connect_timeout': 5})
DB = sessionmaker(engine, expire_on_commit=False)

def serialize(job):
    return {k: getattr(job, k) for k in ('id', 'mode', 'frames', 'prompt', 'width', 'height', 'seed', 'steps',
            'status', 'progress', 'message', 'prompt_id', 'images', 'optimization_fallback')} | {
        'status': 'cancelling' if job.cancel_requested and job.status not in {'completed', 'failed', 'cancelled'} else job.status,
        'input_url': f'/api/jobs/{job.id}/input' if job.input_image else None,
        'deleted_at': job.deleted_at.isoformat() + 'Z' if job.deleted_at else None,
        'created_at': job.created_at.isoformat() + 'Z',
        'completed_at': job.completed_at.isoformat() + 'Z' if job.completed_at else None}
