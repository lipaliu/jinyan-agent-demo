"""Resolve supported public share links through the configured provider."""
import json
import re
from collections import OrderedDict
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit
import requests

from .seedance import public_https


ACCOUNT_PATH = "/api/v1/tikhub/user/get_user_info"
SOURCES = {
    "douyin": (("douyin.com", "iesdouyin.com"), "/api/v1/douyin/app/v3/fetch_one_video_by_share_url", "share_url"),
    "xiaohongshu": (("xiaohongshu.com", "xhslink.com", "xhslink.cn"), "/api/v1/xiaohongshu/app_v2/get_video_note_detail", "share_text"),
    "kuaishou": (("kuaishou.com", "gifshow.com"), "/api/v1/kuaishou/web/fetch_one_video_by_url", "url"),
}
MEDIA_HOSTS = ("douyinvod.com", "douyin.com", "zjcdn.com", "bytecdn.cn", "bytecdn.com", "volccdn.com", "pstatp.com",
               "xhscdn.com", "xiaohongshu.com", "kwimgs.com", "kwaicdn.com", "gifshow.com", "ksapisrv.com")
VIDEO_KEYS = ("play_addr_h264", "play_addr", "play_url", "playUrl", "master_url", "masterUrl", "mp4Url", "backupUrls",
              "download_addr", "videoUrl", "video_url", "videoPlayUrl", "main_url", "photoUrl", "photo_url")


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
        for field in ("url_list", "urlList", "urls", "url", "src", "baseUrl", "base_url"):
            yield from values(value.get(field))


def candidate_urls(value, depth=0):
    if depth > 12:
        return
    if isinstance(value, dict):
        for field in VIDEO_KEYS:
            yield from values(value.get(field))
        for field, child in value.items():
            if field not in VIDEO_KEYS and field not in {
                "recommend", "recommendations", "related", "related_videos", "author", "comments", "advertisement",
            }:
                yield from candidate_urls(child, depth + 1)
    elif isinstance(value, list):
        for child in value[:40]:
            yield from candidate_urls(child, depth + 1)


def douyin_posts(data, depth=0):
    if depth > 12:
        return
    if isinstance(data, list):
        for child in data[:40]:
            yield from douyin_posts(child, depth + 1)
    elif isinstance(data, dict):
        detail = data.get("aweme_detail")
        if isinstance(detail, dict) and detail:
            yield detail
        elif isinstance(data.get("video"), dict) and (data.get("aweme_id") or data.get("item_id")):
            yield data
        else:
            for field in ("aweme_details", "data", "result", "item_detail", "item_list"):
                yield from douyin_posts(data.get(field), depth + 1)


def select_main_video(path, url, data):
    if "/douyin/" in path:
        posts = list(douyin_posts(data))
        requested = re.search(r"/(?:video|note)/([0-9]+)(?:/|$)", urlsplit(url).path)
        if requested:
            posts = [post for post in posts if str(post.get("aweme_id") or post.get("item_id")) == requested[1]]
        if len(posts) != 1 or posts[0].get("images") or posts[0].get("image_list"):
            raise ValueError("TikHub 未返回与抖音分享链接匹配的单条视频。")
        return posts[0].get("video")
    if not isinstance(data, dict):
        return data
    if "/xiaohongshu/" in path:
        post = data.get("note") or data.get("note_card") or data.get("noteDetail")
        requested = re.search(r"/(?:explore|(?:discovery/)?item)/([0-9a-f]{24})(?:/|$)", urlsplit(url).path, re.I)
        if not post and isinstance(data.get("items"), list):
            notes = [item.get("note_card") or item.get("note") or item
                     for item in data["items"][:40] if isinstance(item, dict)]
            notes = [note for note in notes if isinstance(note, dict)]
            if requested:
                notes = [note for note in notes if str(note.get("note_id") or note.get("noteId") or note.get("id")).lower()
                         == requested[1].lower()]
            if len(notes) != 1:
                raise ValueError("TikHub 未返回与小红书分享链接匹配的单条笔记。")
            post = notes[0]
        post = post if isinstance(post, dict) else data
        actual = post.get("note_id") or post.get("noteId") or post.get("id")
        if requested and actual and requested[1].lower() != str(actual).lower():
            raise ValueError("返回的小红书笔记与分享链接不匹配。")
        if str(post.get("type", "")).lower() in {"normal", "image"}:
            raise ValueError("这条小红书笔记是图文内容，请选择视频笔记。")
        return post.get("video") or post.get("video_info") or post.get("video_info_v2") or post
    if "/kuaishou/" in path:
        post = data.get("photo") or data.get("photoInfo") or data.get("photo_info") or data
        if not isinstance(post, dict):
            return None
        requested = re.search(r"/(?:short-video|photo)/([A-Za-z0-9_-]+)(?:/|$)", urlsplit(url).path)
        actual = post.get("photoId") or post.get("photo_id")
        if requested and actual and requested[1] != str(actual):
            raise ValueError("返回的快手作品与分享链接不匹配。")
        return post
    return data


def tikhub_response(path, api_key, params=None):
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.get("https://api.tikhub.io" + path, params=params,
                             headers={"Authorization": "Bearer " + api_key},
                             timeout=(6, 25), allow_redirects=False, stream=True) as response:
                if response.status_code in (401, 403):
                    raise ValueError("链接解析服务鉴权失败，请联系管理员。")
                if response.status_code == 402:
                    raise ValueError("TikHub 额度不足，请检查账户余额。")
                if response.status_code == 429:
                    raise ValueError("TikHub 请求过于频繁，请稍后再试。")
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
    code = str(payload.get("code")) if isinstance(payload, dict) else ""
    if code in {"401", "403"}:
        raise ValueError("链接解析服务鉴权失败，请联系管理员。")
    if code == "402":
        raise ValueError("TikHub 额度不足，请检查账户余额。")
    if code == "429":
        raise ValueError("TikHub 请求过于频繁，请稍后再试。")
    if code not in {"0", "200"}:
        raise ValueError("TikHub 未返回可用数据，请检查账户或作品状态。")
    return payload


def check_account(api_key):
    account = tikhub_response(ACCOUNT_PATH, api_key).get("user_data")
    if not isinstance(account, dict) or account.get("account_disabled") is True or account.get("is_active") is False:
        raise ValueError("TikHub 账户未启用，或未返回有效的账户信息。")


def resolve(url, api_key):
    path, param = source(url)
    payload = tikhub_response(path, api_key, {param: url})
    for candidate in candidate_urls(select_main_video(path, url, payload.get("data"))):
        if candidate.startswith("//"):
            candidate = "https:" + candidate
        elif candidate.startswith("http://"):
            candidate = "https://" + candidate[7:]
        try:
            host = public_https(candidate).hostname.lower()
        except ValueError:
            continue
        if under(host, MEDIA_HOSTS) and urlsplit(candidate).path:
            return candidate
    raise ValueError("未找到可用于参考的公开视频，请确认链接或上传文件。")
