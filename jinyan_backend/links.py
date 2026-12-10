"""Resolve supported public share links through the configured provider."""
import json
import re
from urllib.parse import urlsplit
import requests

from .seedance import public_https


SOURCES = {
    "douyin": (("douyin.com",), "/api/v1/douyin/app/v3/fetch_one_video_by_share_url", "share_url"),
    "xiaohongshu": (("xiaohongshu.com", "xhslink.com"), "/api/v1/xiaohongshu/app_v2/get_video_note_detail", "share_text"),
    "kuaishou": (("kuaishou.com", "gifshow.com"), "/api/v1/kuaishou/web/fetch_one_video_by_url", "url"),
}
MEDIA_HOSTS = ("douyinvod.com", "bytecdn.cn", "bytecdn.com", "volccdn.com", "pstatp.com",
               "xhscdn.com", "kwimgs.com", "kwaicdn.com", "ksapisrv.com", "yximgs.com")
VIDEO_KEYS = ("play_addr", "playAddr", "play_addr_h264", "play_url", "playUrl", "masterUrl", "backupUrls",
              "download_addr", "videoUrl", "video_url", "videoPlayUrl", "main_url", "master_url", "photoUrl", "mp4Url")
WRAPPERS = ("data", "result", "aweme_detail", "aweme_details", "item_detail", "item", "note", "note_info",
            "note_card", "noteCard", "note_detail", "data_list", "note_list", "photo", "video", "video_info",
            "video_info_v2", "videoInfo", "stream", "media", "h264", "h265", "main")


def under(host, domains):
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def source(url):
    host = public_https(url).hostname.rstrip(".").lower()
    for domains, route, param in SOURCES.values():
        if under(host, domains):
            return route, param
    raise ValueError("当前支持抖音、小红书和快手的公开作品分享链接。其他平台请使用视频文件。")


def values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value[:30]:
            yield from values(item)
    elif isinstance(value, dict):
        for field in ("url_list", "urlList", "urls", "url", "src"):
            yield from values(value.get(field))


def candidate_urls(value, depth=0):
    if depth > 12:
        return
    if isinstance(value, dict):
        for field in VIDEO_KEYS:
            yield from values(value.get(field))
        for field in WRAPPERS:
            yield from candidate_urls(value.get(field), depth + 1)
    elif isinstance(value, list):
        for child in value[:40]:
            yield from candidate_urls(child, depth + 1)


def resolve(url, api_key):
    path, param = source(url)
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.get("https://api.tikhub.io" + path, params={param: url},
                             headers={"Authorization": "Bearer " + api_key},
                             timeout=(6, 25), allow_redirects=False, stream=True) as response:
                if response.status_code in (401, 403):
                    raise ValueError("链接解析服务鉴权失败，请联系管理员。")
                if response.status_code != 200:
                    raise ValueError(f"链接解析服务返回 HTTP {response.status_code}。")
                chunks = bytearray()
                for chunk in response.iter_content(65536):
                    chunks.extend(chunk)
                    if len(chunks) > 2 * 1024 * 1024:
                        raise ValueError("解析结果过大，请上传视频文件。")
        payload = json.loads(chunks)
    except requests.RequestException:
        raise ValueError("链接解析服务暂不可用，请稍后重试。") from None
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("链接解析服务返回了无法识别的数据。") from None
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(payload, dict) or str(payload.get("code", 200)) not in ("0", "200"):
        raise ValueError("平台未返回公开的作品数据，请核对分享链接。")
    if "/douyin/" in path and isinstance(data, dict) and isinstance(data.get("aweme_detail"), dict):
        post = data["aweme_detail"]
        match = re.search(r"/video/([0-9]+)", urlsplit(url).path)
        if match and str(post.get("aweme_id") or post.get("item_id") or "") != match[1]:
            raise ValueError("返回的抖音作品与分享链接不匹配。")
        data = post.get("video")
    for candidate in candidate_urls(data):
        try:
            host = public_https(candidate).hostname.lower()
        except ValueError:
            continue
        if under(host, MEDIA_HOSTS) and urlsplit(candidate).path:
            return candidate
    raise ValueError("未找到可用于参考的公开视频，请确认链接或上传文件。")
