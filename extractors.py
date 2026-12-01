# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 vidparse contributors
"""
解析入口：把链接分派给对应的开源引擎，本文件只做“与平台无关”的编排。

分工：
- yt-dlp：1751 个站点，app.do_parse 直接调用。
- 小红书：yt-dlp 没有该站点，交由开源引擎 XHS-Downloader（`xhs_engine.py` 适配，
  源码在 `engine/xhs/`）。平台改版只更新引擎，本文件不用动；
  `_xhs_builtin` 是引擎不可用时的兜底实现（直接读笔记页的 __INITIAL_STATE__）。
- 今日头条：yt-dlp 有 Toutiao 提取器但不认 `m.toutiao.com/is/{code}` 短链，
  这里补一步链接预处理，顺带识别 `/article/`、`/w/` 这类纯图文并给出人话提示。

返回结构与 app.do_parse 保持一致，方便复用同一套渲染与下载链路。
"""
import json
import re
import base64
from urllib.parse import urlparse, urljoin, unquote

import requests

MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
             "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")

XHS_HOSTS = ("xhslink.com", "xhslink.cn", "xiaohongshu.com")
TT_HOSTS = ("toutiao.com", "toutiaoimg.com")

VCODEC_NAME = {"h264": "avc1", "h265": "hev1", "h266": "vvc1", "av1": "av01"}


class ExtractorError(Exception):
    """可直接展示给用户的中文错误。"""


def _host(url):
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def is_xhs(url):
    h = _host(url)
    return any(h == x or h.endswith("." + x) for x in XHS_HOSTS)


def is_toutiao(url):
    h = _host(url)
    return any(h == x or h.endswith("." + x) for x in TT_HOSTS)


def is_short(url):
    h, p = _host(url), urlparse(url).path or ""
    if any(h == x or h.endswith("." + x) for x in ("xhslink.com", "xhslink.cn")):
        return True
    if h == "m.toutiao.com" and p.startswith("/is/"):
        return True
    return False


def _session():
    s = requests.Session()
    s.headers.update({
        "User-Agent": MOBILE_UA,
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    })
    return s


def resolve_short(url, session=None, limit=5):
    """跟随 3xx 把短链还原成真实地址（不需要执行 JS）。"""
    s = session or _session()
    cur = url
    for _ in range(limit):
        try:
            r = s.get(cur, allow_redirects=False, timeout=20)
        except Exception as e:
            raise ExtractorError(f"短链打不开：{type(e).__name__}")
        loc = r.headers.get("Location")
        if r.status_code in (301, 302, 303, 307, 308) and loc:
            cur = urljoin(cur, loc)
            continue
        return cur
    return cur


def _fmt_dur(sec):
    if not sec:
        return ""
    sec = int(float(sec))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return (f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}")


def _human(n):
    if not n:
        return "-"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0


# --------------------------------------------------------------------------
# 小红书
# --------------------------------------------------------------------------
def _xhs_state(html):
    m = re.search(r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\})\s*</script>", html, re.S)
    if not m:
        return None
    try:
        # 页面里的 JSON 带裸 undefined，不是合法 JSON
        return json.loads(re.sub(r"\bundefined\b", "null", m.group(1)))
    except Exception:
        return None


def _xhs_note(state):
    """两种页面结构都兼容：App/H5 的 noteData.data，和 PC 的 note.noteDetailMap。"""
    data = ((state.get("noteData") or {}).get("data") or {})
    note = data.get("noteData")
    if isinstance(note, dict) and note:
        return note
    m = ((state.get("note") or {}).get("noteDetailMap") or {})
    if isinstance(m, dict) and m:
        item = m.get(list(m)[0]) or {}
        if isinstance(item.get("note"), dict):
            return item["note"]
    return {}


def extract_xhs(url):
    """小红书解析入口：先走开源引擎 XHS-Downloader，失败再回退内置实现。

    引擎负责所有与平台耦合的部分（签名、页面结构、接口字段），
    平台改版时只更新 engine/xhs 即可，本文件不用动。
    内置实现（_xhs_builtin）保留为兜底，引擎缺失或临时失败时顶上。
    """
    errors = []
    try:
        return _xhs_via_engine(url)
    except ExtractorError as exc:
        # 引擎明确给出「图文笔记没有视频」这类结论时直接上抛，不必再试内置实现
        if "没有视频" in str(exc) or "需要登录" in str(exc):
            raise
        errors.append(str(exc))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"引擎异常：{type(exc).__name__}")

    try:
        return _xhs_builtin(url)
    except ExtractorError:
        raise
    except Exception as exc:  # noqa: BLE001
        errors.append(f"内置解析异常：{type(exc).__name__}")

    raise ExtractorError("小红书解析失败：" + "；".join(errors[:2]))


def _xhs_via_engine(url):
    """用 XHS-Downloader 拿数据，再用 ffmpeg 补分辨率/编码/时长。"""
    import xhs_engine

    if not xhs_engine.available():
        raise ExtractorError("解析引擎未安装")

    items = xhs_engine.extract(url)
    if not items:
        raise ExtractorError("引擎没返回作品数据")

    d = items[0]
    kind = (d.get("作品类型") or "").strip()
    title = re.sub(r"\s+", " ", (d.get("作品标题") or d.get("作品描述") or "")).strip()[:120]
    title = title.split("\n")[0] or "小红书笔记"

    if kind and kind != "视频":
        raise ExtractorError(f"「{title}」是{kind}笔记，里面没有视频流")

    links = d.get("下载地址") or []
    if isinstance(links, str):
        links = [links]
    links = [u for u in links if isinstance(u, str) and u.startswith(("http://", "https://"))]
    if not links:
        raise ExtractorError(f"「{title}」没有解析到可用的视频流")

    cover = d.get("封面地址") or ""
    if isinstance(cover, list):
        cover = cover[0] if cover else ""

    rows = []
    duration = 0
    for i, u in enumerate(links):
        u = u.replace("http://", "https://", 1)
        meta = xhs_engine.probe(u)          # 读流头，不下载内容
        size = xhs_engine.head_size(u)
        side = int(meta.get("side") or 0)
        label = f"{side}P" if side else (f"原画{i + 1}" if len(links) > 1 else "原画")
        if meta.get("fps") and float(meta["fps"]) >= 50:
            label += f"{int(float(meta['fps']))}"
        vcodec = meta.get("vcodec") or ""
        duration = duration or int(meta.get("duration") or 0)
        rows.append({
            "format_id": f"xhs:e{i}",
            "ext": "mp4",
            "label": label,
            "height": side,
            "width": int(meta.get("width") or 0),
            "fps": meta.get("fps"),
            "vcodec": VCODEC_NAME.get(vcodec, vcodec),
            "acodec": meta.get("acodec") or "",
            "has_video": True,
            "has_audio": bool(meta.get("acodec")),
            "audio_unknown": False,
            "tbr": round(float(meta.get("tbr") or 0), 1),
            "size": size,
            "size_text": _human(size),
            "note": "",
            "url": u,
        })

    rows.sort(key=lambda r: (-r["height"], -r["tbr"]))
    ts = d.get("时间戳")
    upload_date = ""
    try:
        import datetime
        if ts:
            upload_date = datetime.datetime.fromtimestamp(float(ts)).strftime("%Y%m%d")
    except Exception:
        pass

    return {
        "ok": True,
        "playlist": False,
        "id": d.get("作品ID") or "",
        "title": title,
        "uploader": d.get("作者昵称") or "",
        "duration": duration or None,
        "duration_text": _fmt_dur(duration),
        "thumb": cover,
        "webpage_url": d.get("作品链接") or url,
        "extractor": "小红书",
        "view_count": None,
        "upload_date": upload_date,
        "description": (d.get("作品描述") or "")[:600],
        "has_audio_track": any(r["has_audio"] for r in rows),
        "formats": rows,
        "engine": "XHS-Downloader",
    }


def _xhs_builtin(url):
    """内置兜底实现：直接解析笔记页的 __INITIAL_STATE__（引擎不可用时才走这里）。"""
    s = _session()
    final = resolve_short(url, s) if is_short(url) else url
    if "/login" in final:
        raise ExtractorError("小红书要求登录后才能查看这条笔记（可能是私密或已删除）")

    r = s.get(final, allow_redirects=False, timeout=20)
    if r.status_code in (301, 302, 303, 307, 308):
        loc = r.headers.get("Location", "")
        if "/login" in loc:
            raise ExtractorError("小红书这条笔记需要登录才能查看，换用笔记的分享链接再试")
        raise ExtractorError("小红书页面跳转异常，可能笔记已删除")

    state = _xhs_state(r.text)
    if not state:
        raise ExtractorError("没拿到小红书笔记数据，可能页面结构变了或笔记不可见")
    note = _xhs_note(state)

    title = (note.get("title") or note.get("desc") or "").strip()
    title = re.sub(r"\s+", " ", title).split("\n")[0][:120] or "小红书笔记"
    desc = (note.get("desc") or "")[:600]
    user = note.get("user") or {}
    uploader = user.get("nickName") or user.get("nickname") or ""

    video = note.get("video") or {}
    dur = (video.get("capa") or {}).get("duration") or None

    cover = ""
    vimg = video.get("image") or {}
    fid = vimg.get("firstFrameFileid") or vimg.get("thumbnailFileid")
    if fid:
        cover = "https://sns-img-qc.xhscdn.com/" + fid
    if not cover:
        imgs = note.get("imageList") or []
        if imgs:
            cover = imgs[0].get("urlDefault") or imgs[0].get("url") or ""

    rows = []
    streams = ((video.get("media") or {}).get("stream") or {})
    for codec, arr in streams.items():
        if not isinstance(arr, list):
            continue
        for i, it in enumerate(arr):
            if not isinstance(it, dict):
                continue
            u = it.get("masterUrl") or it.get("master_url") or it.get("backupUrls", [None])[0]
            if not u:
                continue
            h = int(it.get("height") or 0)
            w = int(it.get("width") or 0)
            fps = it.get("fps")
            # 竖屏视频（720x1280）按短边叫 720P 才符合习惯，别写成 1280P
            side = min(w, h) if (w and h) else h
            label = f"{side}P" if side else (it.get("qualityType") or "原画")
            if fps and float(fps) >= 50:
                label += f"{int(float(fps))}"
            size = it.get("size") or 0
            br = it.get("videoBitrate") or it.get("avgBitrate") or 0
            rows.append({
                "format_id": f"xhs:{codec}:{i}",
                "ext": "mp4",
                "label": label,
                "height": side or h,
                "width": w,
                "fps": fps,
                "vcodec": VCODEC_NAME.get(codec, codec),
                "acodec": "aac",
                "has_video": True,
                "has_audio": True,
                "audio_unknown": False,
                "tbr": round(float(br) / 1000, 1) if br else 0,
                "size": size,
                "size_text": _human(size),
                "note": it.get("qualityType") or "",
                "url": u.replace("http://", "https://", 1),
            })

    if not rows:
        if (note.get("type") or "") != "video":
            raise ExtractorError(f"「{title}」是图文笔记，里面没有视频流")
        raise ExtractorError(f"「{title}」没有解析到可用的视频流")

    rows.sort(key=lambda r: (-r["height"], -r["tbr"]))
    return {
        "ok": True,
        "playlist": False,
        "id": note.get("noteId") or "",
        "title": title,
        "uploader": uploader,
        "duration": dur,
        "duration_text": _fmt_dur(dur),
        "thumb": cover,
        "webpage_url": final,
        "extractor": "小红书",
        "view_count": None,
        "upload_date": "",
        "description": desc,
        "has_audio_track": True,
        "formats": rows,
    }


# --------------------------------------------------------------------------
# 今日头条：短链还原 + 图文识别
# --------------------------------------------------------------------------
ART_PATH = re.compile(r"^/(article|w|group)/")


def toutiao_info(url):
    """取头条条目元信息：标题、作者、是否有视频。失败返回 {}。"""
    s = _session()
    real = resolve_short(url, s) if is_short(url) else url
    m = re.search(r"/(?:video|article|w|group)/(\d{8,})|/i(\d{8,})", real)
    gid = (m.group(1) or m.group(2)) if m else ""
    info = {"real_url": real, "gid": gid, "title": "", "uploader": "", "is_video": False}
    if not gid:
        return info
    try:
        d = s.get(f"https://m.toutiao.com/i{gid}/info/", timeout=20).json().get("data") or {}
    except Exception:
        d = {}
    info["title"] = d.get("title") or ""
    info["uploader"] = ((d.get("media_user") or {}).get("screen_name")
                        or (d.get("media_user") or {}).get("name") or "")
    info["is_video"] = bool(d.get("video_id") or d.get("play_url_list") or d.get("video_list"))
    return info


def toutiao_message(url):
    """把「不支持」翻译成人话，返回 (提示, 真实地址)。"""
    info = toutiao_info(url)
    t = info.get("title") or ""
    real = info.get("real_url") or url
    if not info.get("is_video"):
        kind = "图文文章" if "/article/" in real else ("微头条" if "/w/" in real else "图文内容")
        head = f"「{t}」" if t else "这条链接"
        return (f"{head}是{kind}，里面没有视频流，只有正文和配图。\n"
                f"可以点「打开原页面」在浏览器里看。"), real
    return "", real
