#!/usr/bin/env python
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 vidparse contributors
"""
解析转码一体平台 · vidparse - 视频链接解析 / 直链提取 / 下载 / 转码
解析引擎: yt-dlp（1000+ 站点）+ XHS-Downloader（小红书）
Web: Flask  |  监听地址与口令通过 config.env 或环境变量配置
仅用于解析/下载你有权访问的公开内容。
"""
import os
import re
import sys
import json
import time
import uuid
import hmac
import socket
import shutil
import secrets
import ipaddress
import threading
import subprocess
from datetime import timedelta
from urllib.parse import quote, urlparse

import requests
import yt_dlp
import imageio_ffmpeg
import extractors
from flask import (Flask, request, jsonify, Response, send_file, session,
                   render_template, redirect, abort)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DOWNLOAD_DIR = os.path.join(BASE_DIR, "downloads")
TMP_DIR = os.path.join(DOWNLOAD_DIR, ".tmp")
HISTORY_FILE = os.path.join(BASE_DIR, "history.json")
SECRET_FILE = os.path.join(BASE_DIR, ".secret")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)
os.makedirs(TMP_DIR, exist_ok=True)

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

VERSION = "1.0"

CONFIG_FILE = os.path.join(BASE_DIR, "config.env")


def _read_config(path):
    """读取 KEY=VALUE 配置文件，忽略空行与 # 注释。"""
    data = {}
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                data[key.strip()] = val.strip().strip("'\"")
    except OSError:
        pass
    return data


CONFIG = _read_config(CONFIG_FILE)


def conf(key, default=None, *aliases):
    """取配置值，优先级：系统环境变量 > config.env > 默认值。"""
    for name in (key,) + aliases:
        val = os.environ.get(name)
        if val not in (None, ""):
            return val
    for name in (key,) + aliases:
        val = CONFIG.get(name)
        if val not in (None, ""):
            return val
    return default


HOST = conf("VIDPARSE_HOST", "::", "HOST").strip()
PORT = int(conf("VIDPARSE_PORT", "8848", "PORT"))
V6ONLY = str(conf("VIDPARSE_V6ONLY", "1")).lower() not in ("0", "false", "no", "off")
IS_V6 = ":" in HOST


def _save_password(pw):
    """首次启动未配置口令时，生成随机口令并写回 config.env。"""
    example = os.path.join(BASE_DIR, "config.example.env")
    try:
        if not os.path.exists(CONFIG_FILE):
            if os.path.exists(example):
                shutil.copyfile(example, CONFIG_FILE)
            else:
                with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                    f.write("# vidparse 运行配置\n")
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            text = f.read()
        if re.search(r"(?m)^VIDPARSE_PASS=", text):
            text = re.sub(r"(?m)^VIDPARSE_PASS=.*$", f"VIDPARSE_PASS={pw}", text)
        else:
            text = text.rstrip("\n") + f"\nVIDPARSE_PASS={pw}\n"
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            f.write(text)
        return True
    except OSError:
        return False


PASSWORD = conf("VIDPARSE_PASS")
PASSWORD_FRESH = False
if not PASSWORD:
    PASSWORD = secrets.token_urlsafe(9)
    PASSWORD_FRESH = _save_password(PASSWORD)


def listen_desc():
    if IS_V6:
        return "纯 IPv6（IPv4 已关闭）" if V6ONLY else "IPv6 + IPv4 双栈"
    return "IPv4"


def listen_addr():
    return f"[{HOST}]:{PORT}" if IS_V6 else f"{HOST}:{PORT}"


def browse_url():
    shown = HOST
    if shown in ("", "::", "0.0.0.0"):
        shown = "::1" if IS_V6 else "127.0.0.1"
    return f"http://[{shown}]:{PORT}" if ":" in shown else f"http://{shown}:{PORT}"


def _secret_key():
    if os.path.exists(SECRET_FILE):
        try:
            return open(SECRET_FILE, "r", encoding="utf-8").read().strip()
        except Exception:
            pass
    k = secrets.token_hex(32)
    try:
        with open(SECRET_FILE, "w", encoding="utf-8") as f:
            f.write(k)
    except Exception:
        pass
    return k


app = Flask(__name__)
app.secret_key = _secret_key()
app.config.update(
    JSON_AS_ASCII=False,
    TEMPLATES_AUTO_RELOAD=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    MAX_CONTENT_LENGTH=2 * 1024 * 1024,
)

TASKS = {}
TASK_LOCK = threading.Lock()
FAILS = {}
FAIL_LOCK = threading.Lock()


# --------------------------------------------------------------------------
# 登录
# --------------------------------------------------------------------------
def client_ip():
    return request.remote_addr or "-"


def locked(ip):
    with FAIL_LOCK:
        r = FAILS.get(ip)
    return bool(r and r.get("until", 0) > time.time())


def note_fail(ip):
    with FAIL_LOCK:
        r = FAILS.setdefault(ip, {"n": 0, "until": 0})
        r["n"] += 1
        if r["n"] >= 6:
            r["until"] = time.time() + 300
            r["n"] = 0


def clear_fail(ip):
    with FAIL_LOCK:
        FAILS.pop(ip, None)


@app.before_request
def require_login():
    p = request.path
    if p.startswith("/static") or p in ("/login", "/favicon.ico"):
        return None
    # /s/<tok> 与 /pl/<tok>.m3u 用令牌自身鉴权：VLC 之类的外部播放器没有会话 Cookie，
    # 而 token 是 128 位随机值、2 小时过期、且只能指向解析器自己拿到的流。
    if p.startswith("/s/") or p.startswith("/pl/"):
        return None
    if session.get("auth") is True:
        return None
    if p.startswith("/api/"):
        return jsonify(ok=False, need_login=True, error="未登录或登录已过期"), 401
    return redirect("/login?next=" + quote(p))


@app.route("/login", methods=["GET", "POST"])
def login():
    ip = client_ip()
    err = None
    nxt = request.args.get("next") or request.form.get("next") or "/"
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = "/"
    if request.method == "POST":
        if locked(ip):
            err = "尝试次数过多，请 5 分钟后再试"
        else:
            pwd = request.form.get("password", "")
            if hmac.compare_digest(pwd, PASSWORD):
                clear_fail(ip)
                session.permanent = True
                session["auth"] = True
                session["login_at"] = time.strftime("%Y-%m-%d %H:%M")
                return redirect(nxt)
            note_fail(ip)
            time.sleep(0.6)
            err = "口令不正确"
    return render_template("login.html", err=err, next=nxt)


@app.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    return redirect("/login")


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def human_size(n):
    if not n:
        return "-"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0


def safe_name(name, limit=64):
    # % 也要清掉：文件名会进 yt-dlp 的 outtmpl，标题里的 %(xxx)s 会被当成模板
    s = re.sub(r'[\\/:*?"<>|%\r\n\t]+', " ", name or "video")
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s[:limit] or "video"


def is_public_url(url):
    """阻止解析器被当成内网探针（SSRF 防护）。

    只拦“能解析到私网/回环地址”的目标。域名解析不出来（网络不通、DNS 被污染）
    不属于 SSRF，放行让引擎去报具体的网络错误，否则会把 YouTube 这类
    在当前网络下连不上的站点误判成“内网地址”。
    """
    try:
        p = urlparse(url)
        if p.scheme not in ("http", "https"):
            return False
        host = p.hostname
        if not host:
            return False
        try:
            infos = socket.getaddrinfo(host, None)
        except socket.gaierror:
            return True
        # 只有“所有解析结果都是私网/回环”才判定为内网目标。
        # 只判任一命中会有误伤：DNS 污染时常见 2001::1 这类特殊段混入，
        # 而 Python 把它算作 private，会把 youtube.com 误判成内网地址。
        blocked = []
        for info in infos:
            try:
                ip = ipaddress.ip_address(info[4][0])
            except ValueError:
                continue
            blocked.append(ip.is_private or ip.is_loopback or ip.is_reserved or ip.is_link_local)
        return not (blocked and all(blocked))
    except Exception:
        return False


# --------------------------------------------------------------------------
# 流令牌表
#
# 浏览器无法给 <video> 设 Referer，遇到防盗链站点只能由服务端代取。
# 但"代理任意 URL"等于把本机变成公开的 HTTP 中继（可被拿去扫公网/打第三方），
# 所以这里改成令牌白名单：只有解析器刚从 yt-dlp 拿到、且登记在内存表里的
# CDN 地址才能被中转。外部无法往表里塞地址，也就不可能指哪打哪。
# --------------------------------------------------------------------------
RELAY_ON = os.environ.get("VIDPARSE_RELAY", "1").lower() not in ("0", "false", "no")
STREAM_TTL = 2 * 3600          # 与 CDN 签名链接寿命对齐
STREAMS = {}
STREAM_LOCK = threading.Lock()


def register_stream(url, ref, title, label):
    """把一条流登记成不可猜测的令牌，返回 22 字符的 token。"""
    if not url or not RELAY_ON:
        return ""
    now = time.time()
    tok = secrets.token_urlsafe(16)
    with STREAM_LOCK:
        if len(STREAMS) > 4000:                        # 顺手清理过期项，防止无限增长
            for k in [k for k, v in STREAMS.items() if v["exp"] < now]:
                STREAMS.pop(k, None)
        STREAMS[tok] = {"url": url, "ref": ref, "title": title,
                        "label": label, "ua": UA, "exp": now + STREAM_TTL}
    return tok


def get_stream(tok):
    with STREAM_LOCK:
        item = STREAMS.get(tok)
    if not item:
        return None
    if item["exp"] < time.time():
        return None
    return item


def attach_stream_tokens(rows, ref, title):
    """给自定义提取器的结果补上令牌与播放地址，字段与 serialize_format 对齐。"""
    for r in rows:
        tok = register_stream(r.get("url") or "", ref, title, r.get("label") or "")
        r["tok"] = tok
        r["play"] = ("/s/" + tok) if tok else (r.get("url") or "")
        r.setdefault("audio_play", "")
        r.setdefault("audio_unknown", False)
    return rows


URL_IN_TEXT = re.compile(r"https?://[^\s，。、；！？\"'<>()（）【】\[\]\u3000]+")
KNOWN_HOST_HINTS = ("xhslink", "xiaohongshu", "toutiao", "ixigua", "douyin", "iesdouyin",
                    "bilibili", "b23.tv", "youtube", "youtu.be", "kuaishou", "weibo", "v.qq.com")


def pick_url(text):
    """从一整段 App 分享文案里抠出链接：优先已知站点，其次第一个链接。"""
    text = (text or "").strip()
    if text.lower().startswith(("http://", "https://")) and " " not in text:
        return text
    found = URL_IN_TEXT.findall(text)
    if not found:
        return ""
    for u in found:
        if any(h in u.lower() for h in KNOWN_HOST_HINTS):
            return u
    return found[0]


def base_opts(cookies=None):
    o = {
        "quiet": True,
        "no_warnings": True,
        "nocheckcertificate": True,
        "socket_timeout": 20,
        "retries": 2,
        "noplaylist": False,
        "ignoreerrors": False,
        "ffmpeg_location": FFMPEG,
        "http_headers": {"User-Agent": UA},
        "extractor_retries": 1,
    }
    if cookies:
        o["cookiesfrombrowser"] = (cookies,)
    return o


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def fmt_duration(sec):
    if not sec:
        return ""
    sec = int(sec)
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


ERROR_HINTS = [
    ("Unsupported URL", "该链接暂不支持解析，试试复制视频详情页的完整链接"),
    ("is not a valid URL", "链接格式不正确"),
    ("HTTP Error 404", "目标页面不存在（404）"),
    ("HTTP Error 403", "站点拒绝访问（403），可能需要登录态或稍后重试"),
    ("HTTP Error 412", "触发站点风控（412），请稍后重试或带上 Cookie"),
    ("Private video", "该视频为私密视频，无法解析"),
    ("Sign in to confirm", "站点要求登录验证，请在上方选择「读取浏览器登录态」"),
    ("login", "需要登录才能解析，请在上方选择「读取浏览器登录态」"),
    ("Fresh cookies", "该站点需要浏览器 Cookie，请在上方选择「读取浏览器登录态」"),
    ("Cookies (not necessarily logged in)", "该站点需要浏览器 Cookie 才能解析，请在上方选择「读取浏览器登录态」"),
    ("SSR_HYDRATED_DATA", "该站点改版导致解析器失效，可稍后更新引擎（更新引擎.bat）或换个站点源"),
    ("Could not find", "页面里没找到可播放的视频流"),
    ("Video unavailable", "视频不可用（可能已删除或有地区限制）"),
    ("This video is unavailable", "视频不可用（可能已删除或有地区限制）"),
    ("timed out", "连接超时，请检查网络"),
    ("Unable to download webpage", "无法打开该页面：链接可能失效，或该站点在当前网络下连不上（YouTube / Vimeo / Twitch 需要代理出口）"),
    ("Connection reset", "连接被重置：该站点在当前网络下连不上（可能需要代理出口）"),
    ("getaddrinfo failed", "域名解析失败：该站点在当前网络下不可达"),
    ("Unable to download API page", "无法打开该站点的接口：当前网络下连不上（YouTube 等站点需要代理出口）"),
    ("SSL", "TLS 连接被中断，通常是被网络阻断（该站点可能需要代理出口）"),
    ("Requested format is not available", "所选清晰度不可用，可换个清晰度重试"),
    ("No video formats found", "未找到可用的视频流"),
    ("Could not copy", "读取浏览器 Cookie 失败，请先完全退出该浏览器后重试"),
]


def friendly_error(raw):
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(raw)).replace("ERROR: ", "")
    for key, hint in ERROR_HINTS:
        if key.lower() in msg.lower():
            return hint
    return msg[:400]


# --------------------------------------------------------------------------
# 解析
# --------------------------------------------------------------------------
def serialize_format(f, ref, audio_url, title=""):
    raw_vc = f.get("vcodec")
    raw_ac = f.get("acodec")
    vcodec = raw_vc or "none"
    acodec = raw_ac or "none"
    has_video = vcodec != "none"
    has_audio = acodec != "none"
    # 有的提取器（如头条）根本不填 acodec，此时不能断言"无音轨"，否则会把带声音的 mp4 标成无声
    audio_unknown = bool(has_video and raw_ac is None)
    size = f.get("filesize") or f.get("filesize_approx")
    height = f.get("height")
    if has_video and height:
        label = f"{height}P"
        if f.get("fps") and f["fps"] >= 50:
            label += f"{int(f['fps'])}"
    elif has_audio:
        label = "音频"
    else:
        label = f.get("format_note") or f.get("format_id")
    url = f.get("url") or ""
    tok = register_stream(url, ref, title, label) if url else ""
    atok = ""
    if has_video and not has_audio and not audio_unknown and audio_url:
        atok = register_stream(audio_url, ref, title, "音轨")
    return {
        "format_id": f.get("format_id"),
        "ext": f.get("ext"),
        "label": label,
        "height": height or 0,
        "fps": f.get("fps"),
        "vcodec": vcodec.split(".")[0] if has_video else "",
        "acodec": acodec.split(".")[0] if has_audio else "",
        "has_video": has_video,
        "has_audio": has_audio,
        "audio_unknown": audio_unknown,
        "tbr": round(f.get("tbr") or 0, 1),
        "size": size,
        "size_text": human_size(size),
        "note": f.get("format_note") or "",
        "url": url,
        # play: 浏览器的兜底通道（令牌中转，用来绕过防盗链）
        "play": ("/s/" + tok) if tok else url,
        "audio_play": ("/s/" + atok) if atok else "",
        "tok": tok,
        "atok": atok,
    }


def do_parse(url, cookies=None):
    opts = base_opts(cookies)
    opts["skip_download"] = True
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)

    if info.get("_type") in ("playlist", "multi_video") and info.get("entries"):
        entries = []
        for e in info["entries"]:
            if not e:
                continue
            entries.append({
                "title": e.get("title") or "未命名",
                "url": e.get("webpage_url") or e.get("url"),
                "duration": e.get("duration"),
                "thumb": e.get("thumbnail") or (e.get("thumbnails") or [{}])[-1].get("url", ""),
            })
        return {
            "ok": True,
            "playlist": True,
            "title": info.get("title") or "合集",
            "count": len(entries),
            "entries": entries,
            "webpage_url": info.get("webpage_url") or url,
        }

    ref = info.get("webpage_url") or url
    title = info.get("title") or "未命名"
    formats = info.get("formats") or []

    audio_candidates = [f for f in formats
                        if (f.get("vcodec") or "none") == "none"
                        and (f.get("acodec") or "none") != "none" and f.get("url")]
    audio_candidates.sort(key=lambda f: (f.get("abr") or f.get("tbr") or 0), reverse=True)
    best_audio = audio_candidates[0]["url"] if audio_candidates else ""
    if not best_audio:
        for f in formats:
            if (f.get("acodec") or "none") != "none" and f.get("url"):
                best_audio = f["url"]
                break

    rows = [serialize_format(f, ref, best_audio, title) for f in formats if f.get("url")]
    rows.sort(key=lambda r: (0 if r["has_video"] else 1, -(r["height"] or 0), -(r["tbr"] or 0)))

    seen, uniq = set(), []
    for r in rows:
        key = (r["label"], r["vcodec"], r["ext"], r["has_audio"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)
    rows = uniq

    thumb_raw = info.get("thumbnail") or ""
    thumb_tok = register_stream(thumb_raw, ref, title, "封面") if thumb_raw else ""
    return {
        "ok": True,
        "playlist": False,
        "id": info.get("id"),
        "title": title,
        "uploader": info.get("uploader") or info.get("channel") or "",
        "duration": info.get("duration"),
        "duration_text": fmt_duration(info.get("duration")),
        "thumb": thumb_raw,
        "thumb_relay": ("/s/" + thumb_tok) if thumb_tok else "",
        "webpage_url": ref,
        "extractor": info.get("extractor_key") or info.get("extractor") or "",
        "view_count": info.get("view_count"),
        "upload_date": info.get("upload_date") or "",
        "description": (info.get("description") or "")[:600],
        "has_audio_track": bool(best_audio),
        "formats": rows,
    }


def push_history(item):
    hist = load_json(HISTORY_FILE, [])
    hist = [h for h in hist if h.get("webpage_url") != item.get("webpage_url")]
    hist.insert(0, item)
    save_json(HISTORY_FILE, hist[:40])


# --------------------------------------------------------------------------
# 转码参数组装
# --------------------------------------------------------------------------
AUDIO_CONTAINERS = ["mp3", "m4a", "flac", "wav", "opus", "aac"]
VIDEO_CONTAINERS = ["mp4", "mkv", "mov", "webm"]
SRC_CODEC = {"avc1": "h264", "h264": "h264", "hev1": "hevc", "hvc1": "hevc",
             "av01": "av1", "vp9": "vp9", "vp09": "vp9", "vp8": "vp8", "mpeg4": "mpeg4"}
SRC_ACODEC = {"mp4a": "aac", "aac": "aac", "mp3": "mp3", "opus": "opus",
              "vorbis": "vorbis", "flac": "flac", "ac3": "ac3", "ec-3": "ac3"}


def audio_args(codec, abr):
    codec = (codec or "aac").lower()
    if codec == "none":
        return ["-an"], "none"
    if codec == "copy":
        return ["-c:a", "copy"], "copy"
    if codec == "mp3":
        return ["-c:a", "libmp3lame", "-b:a", f"{abr}k"], "mp3"
    if codec == "opus":
        return ["-c:a", "libopus", "-b:a", f"{abr}k"], "opus"
    if codec == "flac":
        return ["-c:a", "flac"], "flac"
    if codec == "wav":
        return ["-c:a", "pcm_s16le"], "wav"
    return ["-c:a", "aac", "-b:a", f"{abr}k"], "aac"


def video_args(codec, crf):
    codec = (codec or "h264").lower()
    if codec == "copy":
        return ["-c:v", "copy"], "copy"
    if codec == "h265":
        return (["-c:v", "libx265", "-preset", "medium", "-crf", str(crf),
                 "-tag:v", "hvc1", "-pix_fmt", "yuv420p"], "h265")
    if codec == "av1":
        return (["-c:v", "libaom-av1", "-crf", str(crf), "-b:v", "0",
                 "-cpu-used", "6", "-row-mt", "1", "-pix_fmt", "yuv420p"], "av1")
    if codec == "vp9":
        return (["-c:v", "libvpx-vp9", "-crf", str(crf), "-b:v", "0",
                 "-row-mt", "1", "-cpu-used", "5", "-pix_fmt", "yuv420p"], "vp9")
    return (["-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
             "-pix_fmt", "yuv420p"], "h264")


def build_transcode(o, audio_only, src_height=0, src_vcodec="", src_acodec=""):
    """解析转码参数 -> (ffmpeg 参数, 描述文案, 输出扩展名)。容器与编码不兼容时自动纠正。"""
    container = (o.get("container") or "").lower()
    try:
        crf = max(0, min(51, int(o.get("crf") or 23)))
    except (TypeError, ValueError):
        crf = 23
    try:
        abr = max(32, min(512, int(o.get("abr") or 192)))
    except (TypeError, ValueError):
        abr = 192
    try:
        scale = int(o.get("height") or 0)
    except (TypeError, ValueError):
        scale = 0
    try:
        fps = int(o.get("fps") or 0)
    except (TypeError, ValueError):
        fps = 0

    sv = SRC_CODEC.get((src_vcodec or "").lower(), "")
    sa = SRC_ACODEC.get((src_acodec or "").lower(), "")

    if audio_only:
        container = container if container in AUDIO_CONTAINERS else "mp3"
        if container in ("mp3", "m4a", "aac", "opus") and abr > 320:
            abr = 320
        a, ac_out = audio_args("aac" if container in ("m4a", "aac") else container, abr)
        args = ["-map", "0:a:0?", "-vn"] + a
        if container in ("m4a", "aac"):
            args += ["-movflags", "+faststart"]
        label = {"m4a": "AAC", "aac": "AAC"}.get(container, container.upper())
        return args, f"{label} · {abr}k", container, []

    if container not in VIDEO_CONTAINERS:
        container = "mp4"
    vc = (o.get("vcodec") or "copy").lower()
    ac = (o.get("acodec") or "copy").lower()
    warn = []

    if container == "webm":
        if vc == "copy" and sv not in ("vp9", "av1"):
            vc = "vp9"
            warn.append("WebM 不支持原视频编码，改用 VP9")
        if vc not in ("copy", "vp9", "av1"):
            vc = "vp9"
        if ac == "copy" and sa not in ("opus", "vorbis"):
            ac = "opus"
        if ac not in ("copy", "opus", "vorbis", "none"):
            ac = "opus"
    elif container in ("mp4", "mov"):
        if vc in ("vp9", "vp8"):
            vc = "h264"
            warn.append("MP4 不支持 VP9，改用 H.264")
        if ac == "copy" and sa not in ("aac", "mp3"):
            ac = "aac"
        if ac == "opus":
            ac = "aac"
            warn.append("MP4 不支持 Opus 音轨，改用 AAC")

    varg, vc_out = video_args(vc, crf)
    aarg, ac_out = audio_args(ac, abr)

    vf = []
    scaled = bool(scale and src_height and scale < src_height)
    if scaled:
        vf.append(f"scale=-2:{scale}")
    if fps:
        vf.append(f"fps={fps}")

    args = ["-map", "0:v:0?", "-map", "0:a:0?"] + varg
    if vf:
        args += ["-vf", ",".join(vf)]
    args += aarg
    if container in ("mp4", "mov"):
        args += ["-movflags", "+faststart"]

    parts = []
    if scaled:
        parts.append(f"{src_height}P→{scale}P")
    parts.append({"copy": "原编码", "h264": "H.264", "h265": "H.265",
                  "av1": "AV1", "vp9": "VP9"}.get(vc_out, vc_out))
    parts.append({"copy": "原音轨", "aac": "AAC", "mp3": "MP3", "opus": "Opus",
                  "none": "无音轨"}.get(ac_out, ac_out))
    parts.append(container.upper())
    return args, " · ".join(parts), container, warn


# --------------------------------------------------------------------------
# 下载 / 转码任务
# --------------------------------------------------------------------------
def _custom_download(task, url, format_id, dest_dir, name, base_pct):
    """小红书这类 yt-dlp 不支持的站点：直接流式拉 CDN 地址。"""
    info = extractors.extract_xhs(url)
    rows = info.get("formats") or []
    if not rows:
        raise RuntimeError("没有可下载的流")
    row = next((r for r in rows if r.get("format_id") == format_id), None) or rows[0]
    target = os.path.join(dest_dir, f"{name or 'src'}.{row.get('ext') or 'mp4'}")
    part = target + ".part"

    headers = {"User-Agent": extractors.MOBILE_UA, "Accept": "*/*"}
    if info.get("webpage_url"):
        headers["Referer"] = info["webpage_url"]
    with TASK_LOCK:
        task.update({"status": "downloading", "phase": "download", "phase_progress": 0})
    with requests.get(row["url"], headers=headers, stream=True, timeout=30) as r:
        if r.status_code >= 400:
            raise RuntimeError(f"CDN 拒绝下载（HTTP {r.status_code}）")
        total = int(r.headers.get("Content-Length") or 0) or int(row.get("size") or 0)
        done, t0, last = 0, time.time(), 0.0
        with open(part, "wb") as fh:
            for chunk in r.iter_content(chunk_size=256 * 1024):
                if task.get("cancel"):
                    raise yt_dlp.utils.DownloadCancelled("用户取消")
                if not chunk:
                    continue
                fh.write(chunk)
                done += len(chunk)
                now = time.time()
                if now - last < 0.4:
                    continue
                last = now
                speed = done / max(0.4, now - t0)
                pct = (done / total * 100) if total else 0
                task.update({
                    "phase": "download",
                    "phase_progress": round(pct, 1),
                    "progress": round(pct * base_pct / 100, 1),
                    "downloaded_text": human_size(done),
                    "total_text": human_size(total) if total else "-",
                    "speed_text": human_size(speed) + "/s",
                    "eta": int((total - done) / speed) if (total and speed > 0) else None,
                })
    os.replace(part, target)
    with TASK_LOCK:
        task.update({"phase_progress": 100, "progress": round(base_pct, 1), "speed_text": ""})
    return target


def _download_source(task, url, format_id, audio_only, cookies, combine_audio, dest_dir,
                     base_pct=100.0, name=None):
    if extractors.is_xhs(url):
        return _custom_download(task, url, format_id, dest_dir, name, base_pct)
    def hook(d):
        if task.get("cancel"):
            raise yt_dlp.utils.DownloadCancelled("用户取消")
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            pct = (done / total * 100) if total else 0
            task.update({
                "status": "downloading",
                "phase": "download",
                "phase_progress": round(pct, 1),
                "progress": round(pct * base_pct / 100, 1),
                "downloaded_text": human_size(done),
                "total_text": human_size(total),
                "speed_text": (human_size(d.get("speed") or 0) + "/s") if d.get("speed") else "",
                "eta": d.get("eta"),
            })
        elif d["status"] == "finished":
            task.update({"speed_text": "", "phase": "download",
                         "phase_progress": 100, "progress": round(base_pct, 1)})

    fmt = format_id or "best"
    if audio_only:
        fmt = "bestaudio/best"
    elif format_id and combine_audio:
        fmt = f"{format_id}+bestaudio/{format_id}/best"

    opts = base_opts(cookies)
    opts.update({
        "format": fmt,
        # 直接下载落到 downloads/ 时用"标题 [清晰度]"命名；转码只是取中间源文件，仍叫 src
        "outtmpl": os.path.join(dest_dir, (name or "src") + ".%(ext)s"),
        "progress_hooks": [hook],
        "noprogress": True,
        "concurrent_fragment_downloads": 4,
    })
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        path = None
        if info.get("requested_downloads"):
            path = info["requested_downloads"][0].get("filepath")
        if not path or not os.path.exists(path):
            cand = [os.path.join(dest_dir, f) for f in os.listdir(dest_dir)]
            cand = [c for c in cand if not c.endswith((".part", ".ytdl")) and os.path.isfile(c)]
            path = max(cand, key=lambda c: os.path.getmtime(c)) if cand else None
    return path


def _run_download(task_id, url, format_id, audio_only, cookies, combine_audio):
    task = TASKS[task_id]
    try:
        name = f"{safe_name(task.get('title') or 'video')} [{task.get('detail_tag') or '原画'}]"
        path = _download_source(task, url, format_id, audio_only, cookies,
                                combine_audio, DOWNLOAD_DIR, name=name)
        if not path:
            raise RuntimeError("下载完成但未找到文件")
        with TASK_LOCK:
            task.update({
                "status": "done", "phase": "done", "progress": 100,
                "filepath": path, "filename": os.path.basename(path),
                "size_text": human_size(os.path.getsize(path)),
                "finished_at": time.time(),
            })
    except yt_dlp.utils.DownloadCancelled:
        with TASK_LOCK:
            task.update({"status": "canceled", "speed_text": ""})
    except Exception as e:
        with TASK_LOCK:
            task.update({"status": "error", "error": friendly_error(e), "speed_text": ""})


def _probe_duration(path):
    try:
        out = subprocess.run([FFMPEG, "-hide_banner", "-i", path],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=25).stderr
        m = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", out)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return 0


def _run_transcode(task_id, url, format_id, audio_only, cookies, combine_audio,
                   opts, title, src_height, src_vcodec, src_acodec):
    task = TASKS[task_id]
    tmpdir = os.path.join(TMP_DIR, task_id)
    os.makedirs(tmpdir, exist_ok=True)
    try:
        src = _download_source(task, url, format_id, audio_only, cookies,
                               combine_audio, tmpdir, base_pct=30.0)
        if not src:
            raise RuntimeError("源视频流下载失败")
        if task.get("cancel"):
            raise yt_dlp.utils.DownloadCancelled("用户取消")

        args, desc, ext, warn = build_transcode(opts, audio_only, src_height,
                                                src_vcodec, src_acodec)
        out = os.path.join(DOWNLOAD_DIR, f"{safe_name(title)} [{task['detail_tag']}].{ext}")
        i = 2
        while os.path.exists(out):
            out = os.path.join(DOWNLOAD_DIR,
                               f"{safe_name(title)} [{task['detail_tag']}]({i}).{ext}")
            i += 1

        duration = _probe_duration(src)
        cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-nostats",
               "-progress", "pipe:1", "-i", src] + args + ["-threads", "0", out]
        with TASK_LOCK:
            task.update({"status": "processing", "phase": "transcode", "phase_progress": 0,
                         "progress": 30, "speed_text": "", "warn": "；".join(warn)})

        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", bufsize=1)
        tail = []
        for line in proc.stdout:
            line = line.strip()
            if task.get("cancel"):
                proc.terminate()
                break
            if line.startswith("out_time="):
                m = re.match(r"(\d+):(\d+):(\d+\.?\d*)", line.split("=", 1)[1])
                if m and duration > 0:
                    done = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
                    pct = min(99.0, done / duration * 100)
                    with TASK_LOCK:
                        task["phase_progress"] = round(pct, 1)
                        task["progress"] = round(30 + pct * 0.7, 1)
            elif line and "=" not in line:
                tail.append(line)
                tail = tail[-6:]
        try:
            rc = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            rc = -1

        if task.get("cancel"):
            if os.path.exists(out):
                os.remove(out)
            raise yt_dlp.utils.DownloadCancelled("用户取消")
        if rc != 0 or not os.path.exists(out) or os.path.getsize(out) == 0:
            raise RuntimeError("转码失败：" + ("；".join(tail)[-300:] or f"ffmpeg 退出码 {rc}"))

        with TASK_LOCK:
            task.update({
                "status": "done", "phase": "done", "progress": 100,
                "filepath": out, "filename": os.path.basename(out),
                "size_text": human_size(os.path.getsize(out)),
                "finished_at": time.time(),
            })
    except yt_dlp.utils.DownloadCancelled:
        with TASK_LOCK:
            task.update({"status": "canceled", "speed_text": ""})
    except Exception as e:
        with TASK_LOCK:
            task.update({"status": "error", "error": friendly_error(e), "speed_text": ""})
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# --------------------------------------------------------------------------
# 路由
# --------------------------------------------------------------------------
@app.route("/")
def index():
    return render_template("index.html",
                           site_count=len(yt_dlp.extractor.gen_extractors()),
                           engine=yt_dlp.version.__version__,
                           version=VERSION,
                           net="IPv6" if IS_V6 else "IPv4",
                           user=session.get("login_at", ""))


@app.route("/api/parse", methods=["POST"])
def api_parse():
    data = request.get_json(silent=True) or {}
    raw = (data.get("url") or "").strip()
    cookies = data.get("cookies") or None
    if not raw:
        return jsonify(ok=False, error="请填写视频链接"), 400
    # 允许直接粘 App 分享文案（一大段带表情的文字），从中抠链接
    url = pick_url(raw) or raw
    if not re.match(r"^https?://", url):
        url = "https://" + url
    if not is_public_url(url):
        return jsonify(ok=False, error="链接不合法或指向内网地址"), 400

    try:
        # 短链（xhslink.cn/o/xxx、m.toutiao.com/is/xxx）先还原成真实地址，
        # 否则 yt-dlp 认不出，自定义提取器也拿不到笔记 ID
        if extractors.is_short(url):
            try:
                url = extractors.resolve_short(url)
            except extractors.ExtractorError as e:
                return jsonify(ok=False, error=str(e)), 200

        if extractors.is_xhs(url):
            res = extractors.extract_xhs(url)
            attach_stream_tokens(res["formats"], res["webpage_url"], res["title"])
        elif extractors.is_toutiao(url) and re.search(r"/(article|w|group)/", urlparse(url).path or ""):
            msg, real = extractors.toutiao_message(url)
            if msg:
                return jsonify(ok=False, error=msg, webpage_url=real), 200
            res = do_parse(url, cookies)
        else:
            res = do_parse(url, cookies)

    except extractors.ExtractorError as e:
        return jsonify(ok=False, error=str(e)), 200
    except yt_dlp.utils.DownloadError as e:
        msg = friendly_error(e)
        # 头条的"不支持"其实是图文，翻译成人话
        if extractors.is_toutiao(url):
            hint, _ = extractors.toutiao_message(url)
            if hint:
                return jsonify(ok=False, error=hint), 200
        return jsonify(ok=False, error=msg), 200
    except Exception as e:
        return jsonify(ok=False, error=friendly_error(f"{type(e).__name__}: {e}")), 200

    if not res.get("playlist"):
        push_history({
            "title": res["title"],
            "webpage_url": res["webpage_url"],
            "thumb": res["thumb"],
            "extractor": res["extractor"],
            "duration_text": res["duration_text"],
            "time": time.strftime("%Y-%m-%d %H:%M"),
        })
    return jsonify(res)


@app.route("/api/history")
def api_history():
    return jsonify(ok=True, items=load_json(HISTORY_FILE, []))


@app.route("/api/history/clear", methods=["POST"])
def api_history_clear():
    save_json(HISTORY_FILE, [])
    return jsonify(ok=True)


@app.route("/s/<tok>")
def stream_relay(tok):
    """令牌中转：只转发本进程自己登记过的 CDN 流，不接受任意 URL。"""
    if not RELAY_ON:
        return Response("中转已关闭（VIDPARSE_RELAY=0），请用「播放器链接」或直接下载", status=410,
                        content_type="text/plain; charset=utf-8")
    item = get_stream(tok)
    if not item:
        return Response("链接已失效，请重新解析视频", status=410,
                        content_type="text/plain; charset=utf-8")

    headers = {"User-Agent": item["ua"], "Accept": "*/*"}
    if item["ref"]:
        headers["Referer"] = item["ref"]
    rng = request.headers.get("Range")
    if rng:
        headers["Range"] = rng
    try:
        r = requests.get(item["url"], headers=headers, stream=True, timeout=30, allow_redirects=True)
    except Exception as e:
        return Response(f"upstream error: {e}", status=502)

    def gen():
        try:
            for chunk in r.iter_content(chunk_size=256 * 1024):
                if chunk:
                    yield chunk
        finally:
            r.close()

    out = Response(gen(), status=r.status_code, direct_passthrough=True)
    for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
        if h in r.headers:
            out.headers[h] = r.headers[h]
    if "Content-Type" not in r.headers:
        out.headers["Content-Type"] = "application/octet-stream"
    out.headers["Cache-Control"] = "no-store"
    return out


@app.route("/pl/<tok>.m3u")
def stream_playlist(tok):
    """生成带 Referer 的 m3u：在 VLC / PotPlayer 里播放，流量完全不经过本机。"""
    item = get_stream(tok)
    if not item:
        return Response("# 链接已失效，请重新解析\n", status=410,
                        content_type="audio/x-mpegurl; charset=utf-8")
    name = item["title"] + " · " + item["label"]
    lines = ["#EXTM3U", f"#EXTINF:-1,{name}"]
    if item["ref"]:
        lines += [f"#EXTVLCOPT:http-referrer={item['ref']}",
                  f"#EXTVLCOPT:http-referer={item['ref']}"]
    lines.append(f"#EXTVLCOPT:http-user-agent={item['ua']}")
    lines.append(item["url"])
    body = "\n".join(lines) + "\n"
    out = Response(body, content_type="audio/x-mpegurl; charset=utf-8")
    out.headers["Content-Disposition"] = 'inline; filename="vidparse.m3u"'
    out.headers["Cache-Control"] = "no-store"
    return out


@app.route("/api/download", methods=["POST"])
def api_download():
    data = request.get_json(silent=True) or {}
    url = (data.get("webpage_url") or data.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return jsonify(ok=False, error="链接不合法"), 400
    task_id = uuid.uuid4().hex[:10]
    with TASK_LOCK:
        TASKS[task_id] = {
            "id": task_id, "kind": "download",
            "title": data.get("title") or url[:60],
            "detail": data.get("label") or "最佳",
            "detail_tag": safe_name(data.get("label") or "最佳", 20),
            "status": "queued", "phase": "download", "progress": 0, "phase_progress": 0,
            "downloaded_text": "0 B", "total_text": "-", "speed_text": "",
            "created_at": time.time(), "cancel": False,
        }
    threading.Thread(target=_run_download, args=(
        task_id, url, data.get("format_id"), bool(data.get("audio_only")),
        data.get("cookies") or None, bool(data.get("combine_audio")),
    ), daemon=True).start()
    return jsonify(ok=True, id=task_id)


@app.route("/api/transcode", methods=["POST"])
def api_transcode():
    data = request.get_json(silent=True) or {}
    url = (data.get("webpage_url") or data.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return jsonify(ok=False, error="链接不合法"), 400

    opts = data.get("opts") or {}
    audio_only = bool(data.get("audio_only"))
    src_height = int(data.get("height") or 0)
    src_vcodec = data.get("vcodec") or ""
    src_acodec = data.get("acodec") or ""
    _, desc, ext, warn = build_transcode(opts, audio_only, src_height, src_vcodec, src_acodec)

    task_id = uuid.uuid4().hex[:10]
    with TASK_LOCK:
        TASKS[task_id] = {
            "id": task_id, "kind": "transcode",
            "title": data.get("title") or url[:60],
            "detail": desc + ("（" + "；".join(warn) + "）" if warn else ""),
            "detail_tag": safe_name(desc.replace(" · ", " "), 40),
            "status": "queued", "phase": "download", "progress": 0, "phase_progress": 0,
            "downloaded_text": "0 B", "total_text": "-", "speed_text": "",
            "created_at": time.time(), "cancel": False,
        }
    threading.Thread(target=_run_transcode, args=(
        task_id, url, data.get("format_id"), audio_only,
        data.get("cookies") or None, bool(data.get("combine_audio")),
        opts, data.get("title") or "video", src_height, src_vcodec, src_acodec,
    ), daemon=True).start()
    return jsonify(ok=True, id=task_id, detail=desc, ext=ext, warn=warn)


@app.route("/api/tasks")
def api_tasks():
    with TASK_LOCK:
        items = sorted(TASKS.values(), key=lambda x: x["created_at"], reverse=True)
        clean = [{k: v for k, v in t.items() if k != "cancel"} for t in items]
    total = 0
    for root, dirs, files in os.walk(DOWNLOAD_DIR):
        if ".tmp" in root:
            continue
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return jsonify(ok=True, tasks=clean, dir_size_text=human_size(total))


@app.route("/api/tasks/<task_id>/cancel", methods=["POST"])
def api_cancel(task_id):
    t = TASKS.get(task_id)
    if t:
        t["cancel"] = True
        if t["status"] == "queued":
            t["status"] = "canceled"
    return jsonify(ok=True)


@app.route("/api/tasks/<task_id>/remove", methods=["POST"])
def api_remove_task(task_id):
    t = TASKS.pop(task_id, None)
    if t and t.get("status") == "done" and t.get("filepath"):
        try:
            os.remove(t["filepath"])
        except OSError:
            pass
    return jsonify(ok=True)


@app.route("/api/file/<task_id>")
def api_file(task_id):
    t = TASKS.get(task_id)
    if not t or t.get("status") != "done":
        abort(404)
    path = t.get("filepath")
    if not path or not os.path.exists(path):
        abort(404)
    return send_file(path, as_attachment=True, download_name=os.path.basename(path))


@app.route("/api/open-folder", methods=["POST"])
def api_open_folder():
    try:
        if sys.platform == "win32":
            os.startfile(DOWNLOAD_DIR)  # noqa
        elif sys.platform == "darwin":
            os.system(f'open "{DOWNLOAD_DIR}"')
        else:
            os.system(f'xdg-open "{DOWNLOAD_DIR}"')
        return jsonify(ok=True, path=DOWNLOAD_DIR)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 500


@app.route("/api/health")
def api_health():
    return jsonify(ok=True, version=VERSION,
                   engine=yt_dlp.version.__version__,
                   sites=len(yt_dlp.extractor.gen_extractors()),
                   ffmpeg=os.path.basename(FFMPEG),
                   listen=listen_addr(),
                   mode=listen_desc(),
                   download_dir=DOWNLOAD_DIR)


# --------------------------------------------------------------------------
# 启动：按 HOST 自动选择 IPv4 / IPv6，纯 IPv6 时强制 IPV6_V6ONLY
# --------------------------------------------------------------------------
def run_server(host, port, application):
    from werkzeug.serving import ThreadedWSGIServer

    if not IS_V6:
        ThreadedWSGIServer(host, port, application).serve_forever()
        return

    class V6Server(ThreadedWSGIServer):
        def server_bind(self):
            if V6ONLY:
                try:
                    self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                except OSError:
                    pass
            super().server_bind()

    V6Server(host, port, application).serve_forever()


def banner():
    print("=" * 64)
    print(f"  解析转码一体平台 · vidparse  v{VERSION}")
    print(f"  yt-dlp {yt_dlp.version.__version__} · "
          f"{len(yt_dlp.extractor.gen_extractors())} 站点 · 内置 ffmpeg")
    print(f"  监听 {listen_addr()}  ·  {listen_desc()}")
    print(f"  访问 {browse_url()}")
    if PASSWORD_FRESH:
        print(f"  口令 {PASSWORD}   <- 首次生成，已写入 config.env")
    else:
        print("  口令 见 config.env 中的 VIDPARSE_PASS")
    print(f"  下载 {DOWNLOAD_DIR}")
    print("=" * 64)


if __name__ == "__main__":
    if "--url" in sys.argv:            # 供启动脚本取实际访问地址
        print(browse_url())
        raise SystemExit(0)
    banner()
    run_server(HOST, PORT, app)
