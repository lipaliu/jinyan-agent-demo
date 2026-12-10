"""Resolve supported public share links through the configured provider."""
import json
import re
from collections import OrderedDict
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit
import requests

from .seedance import public_https


SOURCES = {
    "douyin": (("douyin.com", "iesdouyin.com"), "/api/v1/douyin/app/v3/fetch_one_video_by_share_url", "share_url"),
    "xiaohongshu": (("xiaohongshu.com", "xhslink.com", "xhslink.cn"), "/api/v1/xiaohongshu/app_v2/get_video_note_detail", "share_text"),
    "kuaishou": (("kuaishou.com", "gifshow.com"), "/api/v1/kuaishou/web/fetch_one_video_by_url", "url"),
}
MEDIA_HOSTS = ("douyinvod.com", "douyin.com", "zjcdn.com", "bytecdn.cn", "bytecdn.com", "volccdn.com", "pstatp.com",
               "xhscdn.com", "xiaohongshu.com", "kwimgs.com", "kwaicdn.com", "gifshow.com", "ksapisrv.com")
VIDEO_KEYS = ("play_addr_h264", "play_addr", "play_url", "playUrl", "master_url", "masterUrl", "mp4Url", "backupUrls",
              "download_addr", "videoUrl", "video_url", "videoPlayUrl", "main_url")


class LinkError(ValueError):
    pass


def under(host, domains):
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def source(url):
    host = public_https(url).hostname.rstrip(".").lower()
    for domains, route, param in SOURCES.values():
        if under(host, domains):
            return route, param
    raise ValueError("当前支持抖音、小红书和快手的公开作品分享链接。其他平台请使用视频文件。")


def share_address(text):
    """Extract one supported HTTPS URL from a platform share message."""
    addresses = set()
    for value in re.findall(r'https?://[^\s<>"，。！？【】（）]+', text):
        value = value.rstrip('),.!?，。】）').split('#', 1)[0]
        if value.startswith('http://'):
            value = 'https://' + value[7:]
        try:
            source(value)
        except ValueError:
            continue
        addresses.add(value)
    if len(addresses) != 1:
        raise ValueError("请粘贴一条抖音、小红书或快手的公开作品分享链接。")
    return addresses.pop()


class ShareResolver:
    def __init__(self, key):
        self._key = key
        self._cache = OrderedDict()
        self._lock = Lock()

    @property
    def ready(self):
        return bool(self._key)

    def __call__(self, url):
        if not self.ready:
            raise LinkError("分享链接解析未配置，请上传视频或使用 HTTPS 视频文件直链。")
        with self._lock:
            cached = self._cache.get(url)
            if cached and monotonic() < cached[0]:
                self._cache.move_to_end(url)
                return cached[1]
        try:
            media = resolve(url, self._key)
        except ValueError as error:
            raise LinkError(str(error) + " 可改用本地上传。") from None
        with self._lock:
            self._cache[url] = (monotonic() + 60, media)
            self._cache.move_to_end(url)
            if len(self._cache) > 64:
                self._cache.popitem(last=False)
        return media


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
        for field, child in value.items():
            if field not in VIDEO_KEYS:
                yield from candidate_urls(child, depth + 1)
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
    if not isinstance(payload, dict) or str(payload.get("code")) not in {"0", "200"}:
        raise ValueError("TikHub 未返回可用的作品数据，请检查链接和作品状态。")
    data = payload.get("data")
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
