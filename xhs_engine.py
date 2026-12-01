# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 vidparse contributors
"""
小红书解析引擎适配层。

解析交给开源项目 **XHS-Downloader**（JoeanAmier，GPL-3.0，engine/xhs 目录），
我们只做两件与平台无关的事：
  1. 把引擎返回的中文键结构翻译成本项目的 format 结构；
  2. 用 ffmpeg 读流头补出分辨率 / 编码 / 时长 / 码率（引擎只给“最优一档”的地址）。

这么做的好处：小红书改版（签名算法、页面结构、接口字段）时，只需更新 engine/xhs，
本文件与 extractors.py 都不用动。更新方式见 更新引擎.bat。

引擎缺失或调用失败时返回 None，由 extractors.extract_xhs 回退到内置解析。
"""
import asyncio
import os
import re
import subprocess
import sys
import tempfile
import threading

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENGINE_DIR = os.path.join(BASE_DIR, "engine", "xhs")
WORK_DIR = os.path.join(tempfile.gettempdir(), "vidparse_xhs_engine")

_import_lock = threading.Lock()
_engine_mod = None


def available():
    """引擎目录是否就位。"""
    return os.path.isfile(os.path.join(ENGINE_DIR, "source", "application", "app.py"))


class _Silent:
    """引擎的日志接口是「可调用对象 + write()」，给一个黑洞实现避免刷屏。"""

    def __call__(self):
        return self

    def write(self, *args, **kwargs):
        return None

    def flush(self):
        return None


def _load():
    """延迟导入引擎（首次导入约 0.3s，之后走模块缓存）。"""
    global _engine_mod
    with _import_lock:
        if _engine_mod is not None:
            return _engine_mod
        if not available():
            raise RuntimeError("引擎未安装")
        if ENGINE_DIR not in sys.path:
            sys.path.insert(0, ENGINE_DIR)
        from source.application import XHS  # noqa: E402
        _engine_mod = XHS
        return _engine_mod


def _run_async(coro_factory):
    """在独立线程里跑协程，避免调用方已有 event loop 时 asyncio.run 报错。"""
    box = {}

    def target():
        try:
            box["ok"] = asyncio.run(coro_factory())
        except Exception as exc:  # noqa: BLE001
            box["err"] = exc

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(timeout=90)
    if t.is_alive():
        raise TimeoutError("引擎调用超时")
    if "err" in box:
        raise box["err"]
    return box.get("ok")


def extract(url, timeout=15):
    """调用引擎取作品数据。成功返回 list[dict]（引擎原始中文键），失败抛异常。"""
    XHS = _load()
    os.makedirs(WORK_DIR, exist_ok=True)

    async def job():
        async with XHS(
            work_path=WORK_DIR,
            avg_delay=0.1,          # 默认 6s 请求间隔，对单条解析太慢
            timeout=timeout,
            image_download=False,
            video_download=False,
            cover_download=False,
            record_data=False,
            download_record=False,
            language="zh_CN",
        ) as xhs:
            xhs.print = _Silent()
            return await xhs.extract(url, download=False)

    return _run_async(job) or []


# --------------------------------------------------------------------------
# 媒体探测：分辨率 / 编码 / 时长 / 码率 / 体积
# --------------------------------------------------------------------------
_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VID_RE = re.compile(r"Video:\s*([a-zA-Z0-9_\-]+).*?,\s*(\d{2,5})x(\d{2,5})")
_AUD_RE = re.compile(r"Audio:\s*([a-zA-Z0-9_\-]+)")
_BR_RE = re.compile(r"bitrate:\s*(\d+)\s*kb/s")
_FPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*fps")

_ffmpeg_exe = None


def _ffmpeg():
    global _ffmpeg_exe
    if _ffmpeg_exe is None:
        import imageio_ffmpeg
        _ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    return _ffmpeg_exe


def probe(url, timeout=25):
    """用 ffmpeg 读流头（只读元数据，不下载内容），失败返回空 dict。"""
    try:
        p = subprocess.run(
            [_ffmpeg(), "-hide_banner", "-user_agent", "Mozilla/5.0", "-i", url],
            capture_output=True, text=True, timeout=timeout,
        )
        err = p.stderr or ""
    except Exception:
        return {}
    info = {}
    if m := _DUR_RE.search(err):
        info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    if m := _VID_RE.search(err):
        info["vcodec"] = m.group(1)
        w, h = int(m.group(2)), int(m.group(3))
        info["width"], info["height"] = w, h
        info["side"] = min(w, h)          # 竖屏按短边称呼，720x1280 叫 720P
    if m := _AUD_RE.search(err):
        info["acodec"] = m.group(1)
    if m := _BR_RE.search(err):
        info["tbr"] = float(m.group(1))
    if m := _FPS_RE.search(err):
        info["fps"] = float(m.group(1))
    return info


def head_size(url, timeout=8):
    """取文件体积；失败返回 0（不阻塞解析流程）。"""
    try:
        import requests
        r = requests.head(url, timeout=timeout, allow_redirects=True,
                          headers={"User-Agent": "Mozilla/5.0"})
        n = int(r.headers.get("Content-Length") or 0)
        return n
    except Exception:
        return 0
