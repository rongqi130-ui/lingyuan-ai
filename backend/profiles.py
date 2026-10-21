import base64
import binascii
import io
from datetime import timedelta
from PIL import Image, ImageOps, UnidentifiedImageError
from fastapi import HTTPException
from .db import Profile, CheckIn, now

def today():
    return (now() + timedelta(hours=8)).date()

def multiplier(streak):
    return 1.8 if streak >= 31 else 1.5 if streak >= 15 else 1.2 if streak >= 7 else 1.0

def get_profile(db, user_id):
    # Caller holds the user's row lock for any profile creation or changes.
    profile = db.get(Profile, user_id)
    if profile is None:
        profile = Profile(user_id=user_id, gender='private', experience=0, streak=0)
        db.add(profile)
        db.flush()
    return profile

def award_daily(db, user_id):
    profile = get_profile(db, user_id)
    day = today()
    if profile.last_checkin is not None and profile.last_checkin >= day:
        return profile, 0
    streak = profile.streak + 1 if profile.last_checkin == day - timedelta(days=1) else 1
    points = int(round(10 * multiplier(streak)))
    profile.experience += points
    profile.streak = streak
    profile.last_checkin = day
    db.add(CheckIn(user_id=user_id, day=day, experience=points, streak=streak))
    return profile, points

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

def normalize_avatar(value):
    try:
        raw = base64.b64decode(value, validate=True)
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError()
        with Image.open(io.BytesIO(raw)) as img:
            if img.format not in {'PNG', 'JPEG', 'WEBP'} or img.width * img.height > 16000000:
                raise ValueError()
            img.load()
            img = ImageOps.fit(ImageOps.exif_transpose(img).convert('RGB'), (256, 256))
            output = io.BytesIO()
            img.save(output, format='JPEG', quality=88)
            return output.getvalue()
    except (ValueError, binascii.Error, OSError, UnidentifiedImageError, Image.DecompressionBombError):
        raise HTTPException(422, '请上传 2 MB 以内的 PNG、JPEG 或 WebP 图片，像素不超过 1600 万')
