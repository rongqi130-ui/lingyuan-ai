# 个人资料与签到规则：使用北京时间的自然日；经验和连续天数由服务器计算，不能信任浏览器上报。
import base64
import binascii
import io
from datetime import timedelta
from PIL import Image, ImageOps, UnidentifiedImageError
from fastapi import HTTPException
from .db import Profile, CheckIn, now

# 将 UTC 加八小时后取日期，用北京时间判断当天签到；不能直接依赖服务器所在时区。
def today():
    return (now() + timedelta(hours=8)).date()

# 连续 1–6 天为 1 倍，7–14 天 1.2 倍，15–30 天 1.5 倍，31 天起 1.8 倍。
# 对比案例：分段很少可用条件表达式；规则更多时可改为按阈值排序的配置表，避免多层嵌套。
def multiplier(streak):
    return 1.8 if streak >= 31 else 1.5 if streak >= 15 else 1.2 if streak >= 7 else 1.0

# 读取资料，旧账号没有资料时创建默认记录；调用方必须先锁住用户行，避免并发重复创建。
def get_profile(db, user_id):
    # Caller holds the user's row lock for any profile creation or changes.
    # 按主键读取资料；返回 None 表示没有这条记录，不是数据库连接失败。
    profile = db.get(Profile, user_id)
    if profile is None:
        profile = Profile(user_id=user_id, gender='private', experience=0, streak=0)
        db.add(profile)
        # 把待写操作送到数据库以获得主键或触发约束检查；flush 不是 commit，仍可回滚。
        db.flush()
    return profile

# 每日只奖励一次；昨天签到才延续连续天数，漏签则从 1 开始；函数本身不提交事务。
def award_daily(db, user_id):
    profile = get_profile(db, user_id)
    day = today()
    # 当天已签或保存日期在未来时不给重复奖励，保证重复调用的幂等性。
    if profile.last_checkin is not None and profile.last_checkin >= day:
        return profile, 0
    # 只在上次签到恰为昨天时连续加一天；隔天或首次签到则重置为 1。
    streak = profile.streak + 1 if profile.last_checkin == day - timedelta(days=1) else 1
    # 基础 10 点乘当前连续签到倍率；转成整数后保存，避免经验以浮点数累计。
    points = int(round(10 * multiplier(streak)))
    profile.experience += points
    profile.streak = streak
    profile.last_checkin = day
    db.add(CheckIn(user_id=user_id, day=day, experience=points, streak=streak))
    return profile, points

# 把经验转换成等级、升级进度、下次签到奖励，再组成前端展示所需的字典。
def serialize_profile(profile, username, records, gained=0):
    day = today()
    checked = profile.last_checkin == day
    live_streak = profile.streak if profile.last_checkin in (day, day - timedelta(days=1)) else 0
    next_streak = live_streak + 1
    return {'username': username, 'gender': profile.gender,
            'avatar_url': '/api/profile/avatar?v=' + profile.avatar_version if profile.avatar_version else None,
            'experience': profile.experience, 'level': 1 + profile.experience // 100,
            'level_progress': profile.experience % 100, 'next_level_remaining': 100 - profile.experience % 100,
            'streak': live_streak, 'checked_today': checked, 'today': day.isoformat(),
            'last_checkin': profile.last_checkin.isoformat() if profile.last_checkin else None,
            'multiplier': multiplier(live_streak), 'next_reward': int(round(10 * multiplier(next_streak))),
            'gained': gained, 'history': [{'day': r.day.isoformat(), 'experience': r.experience,
                                          'streak': r.streak} for r in records]}

# 验证 Base64 和图片真实格式，修正 EXIF 方向并裁剪为 256×256 JPEG，统一头像大小。
def normalize_avatar(value):
    try:
        # validate=True 拒绝非 Base64 字符；Base64 只是编码，不是加密，仍需 HTTPS 保护传输。
        raw = base64.b64decode(value, validate=True)
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError()
        with Image.open(io.BytesIO(raw)) as img:
            if img.format not in {'PNG', 'JPEG', 'WEBP'} or img.width * img.height > 16000000:
                raise ValueError()
            img.load()
            # 先根据 EXIF 修正方向再转 RGB，最后居中裁剪头像；thumbnail 则保持全图比例且不裁剪。
            img = ImageOps.fit(ImageOps.exif_transpose(img).convert('RGB'), (256, 256))
            output = io.BytesIO()
            img.save(output, format='JPEG', quality=88)
            return output.getvalue()
    except (ValueError, binascii.Error, OSError, UnidentifiedImageError, Image.DecompressionBombError):
        raise HTTPException(422, '请上传 2 MB 以内的 PNG、JPEG 或 WebP 图片，像素不超过 1600 万')
