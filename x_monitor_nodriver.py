#!/usr/bin/env python3
"""
Monitor X accounts: @binancezh, @binancewallet.
Notify via Feishu when new tweets are published.

Uses nodriver to take over an already-logged-in Chrome browser
(127.0.0.1:9222) instead of making HTTP requests.
"""

import asyncio
import configparser
import email.utils
import html
import json
import logging
import math
import os
import re
import socket
import subprocess
import time
import urllib.request
from xml.etree import ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Optional

import nodriver as uc
from nodriver.cdp import network
from nodriver.cdp.network import CookieParam
from urllib.request import Request, urlopen

# ── Module Constants ────────────────────────────────────────────────

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# ── Data Models ─────────────────────────────────────────────────────


class FetchStatus(Enum):
    OK = "ok"
    EXPIRED = "expired"
    FAIL = "fail"


@dataclass
class Tweet:
    id: str
    text: str
    link: str
    pub_time: str

    @property
    def id_numeric(self) -> int:
        return int(self.id)

    @property
    def beijing_time(self) -> str:
        if not self.pub_time:
            return self.pub_time
        try:
            dt = datetime.fromisoformat(self.pub_time)
            beijing = dt + timedelta(hours=8)
            return beijing.strftime("%Y-%m-%d %H:%M")
        except Exception:
            return self.pub_time


@dataclass
class FetchResult:
    tweets: list[Tweet] = field(default_factory=list)
    status: FetchStatus = FetchStatus.OK

    @property
    def expired(self) -> bool:
        return self.status == FetchStatus.EXPIRED


@dataclass
class Reply(Tweet):
    """监控账号在监控账号 Alpha 帖下的楼内回复（含自回复与跨号互回）。"""
    parent_id: str = ""
    parent_link: str = ""
    parent_handle: str = ""
    parent_text: str = ""


@dataclass
class AccountResult:
    handle: str
    tweets: list[Tweet] = field(default_factory=list)
    replies: list[Reply] = field(default_factory=list)  # Alpha 帖楼内新回复
    status: FetchStatus = FetchStatus.OK  # overall result for this account


# ── Binance Alpha Classification ──────────────────────────────────────
# 分类「币安 Alpha」生态的可领取激励推文，用于推送时打上显著的 ALPHA 标记。
# 飞书卡片 lark_md：`# ` 为标题级大字号且加粗，<font color='red'> 着色。

ALPHA_BANNER = "# <font color='red'>🔴 ALPHA</font>"


class AlphaCategory(Enum):
    """币安 Alpha 激励推文类别。"""

    LISTING = "新币上线"
    ALPHA_BOX = "Alpha Box 盲盒"
    AIRDROP_REMINDER = "空投领取提醒"
    AIRDROP_WAVE = "空投奖励发放"
    BOOSTER = "Booster 活动"
    POINTS_REDEMPTION = "积分兑换"
    PRE_TGE = "Pre-TGE 认购"
    TGE = "TGE 活动"


def classify_alpha(text: str) -> Optional[AlphaCategory]:
    """将推文正文分类为币安 Alpha 激励类型。

    命中任一类别返回对应的 AlphaCategory；不匹配返回 None。
    按优先级匹配（Pre-TGE > TGE > Booster > 盲盒 > 积分兑换 > 空投 Wave > 空投提醒 > 新币上线）。
    """
    txt = text.lower()
    # Pre-TGE 认购帖常蹭「Alpha 积分」等字样，须先于 Booster/盲盒等判定（实盘锚点：2026-10-29 PREDICT 双语帖）
    if "pre-tge" in txt or "pretge" in txt:
        return AlphaCategory.PRE_TGE
    # TGE 活动通知（实盘锚点：2026-11-12 PREDICT 双语帖）常与 Pre-TGE 同属一个项目周期，
    # 且正文多含「空投/Alpha 积分」等蹭词，须先于空投类判定以防被抢走
    if "tge" in txt:
        return AlphaCategory.TGE
    if "booster" in txt:
        return AlphaCategory.BOOSTER
    # 「盲盒」须伴随 alpha 上下文，防活动文案蹭词误报（如 referral 礼品的"惊喜盲盒"）
    if "alpha box" in txt or ("盲盒" in txt and "alpha" in txt):
        return AlphaCategory.ALPHA_BOX
    if "redemption" in txt or "redeem" in txt:
        return AlphaCategory.POINTS_REDEMPTION
    if "airdrop rewards are here" in txt or "wave of" in txt:
        return AlphaCategory.AIRDROP_WAVE
    if "claim the binance alpha airdrop" in txt or "领取币安 alpha 空投" in txt:
        return AlphaCategory.AIRDROP_REMINDER
    if "first platform to feature" in txt or "成为首个上线" in txt:
        return AlphaCategory.LISTING
    return None


# ── Alpha 楼内回复监控：父帖集合 ─────────────────────────────────────

ALPHA_REPLY_WINDOW_DAYS = 7   # 只监控 7 天内 Alpha 推文下的回复
MAX_REPLIES_PER_PUSH = 5      # 单账号单轮回复推送上限（防刷屏）
PARENT_QUOTE_MAX_CHARS = 140  # 回复条目下引用的原帖正文截断长度（全文走原帖链接）
PANEL_SUMMARY_CHARS = 30      # 折叠面板标题的推文摘要截断长度


def _flat_trunc(text: str, limit: int) -> str:
    """正文压成单行并截断（超出加 …）。"""
    flat = " ".join(text.split())
    return (flat[:limit] + "…") if len(flat) > limit else flat


def _quote_parent(text: str) -> str:
    """原帖正文压成单行并截断，供回复条目下方引用展示。"""
    return _flat_trunc(text, PARENT_QUOTE_MAX_CHARS)


def _summarize(text: str) -> str:
    """推文摘要，用作折叠面板标题。"""
    return _flat_trunc(text, PANEL_SUMMARY_CHARS)


def _collapsible_panel(title: str, elements: list, expanded: bool = False,
                       header_position: str = "top") -> dict:
    """飞书折叠面板，需飞书客户端 ≥ V7.9（面板为 2.0 组件，混用进 1.0 卡片已真机验证）。

    标题栏恒可见，右侧箭头即折叠/展开按钮；子面板展开状态在总面板
    收起再展开后保持不变（docs/FEISHU-CARD-COLLAPSE.md 实测结论）。
    header_position="bottom" 时标题栏渲染在内容末尾（读到底就地收起）；
    收起态下无位置差异，展开/收起共用一个按钮，两态文案须通用。
    """
    header = {
        "title": {"tag": "markdown", "content": title},
        "vertical_align": "center",
        "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined",
                 "size": "16px 16px"},
        "icon_position": "right",
        "icon_expanded_angle": -180,
    }
    if header_position != "top":  # top 为默认值，显式写入曾疑干扰子面板渲染，仅 bottom 时传
        header["position"] = header_position
    return {
        "tag": "collapsible_panel",
        "expanded": expanded,
        "header": header,
        "border": {"color": "grey", "corner_radius": "6px"},
        "padding": "8px 8px 8px 8px",
        "elements": elements,
    }


def _md_el(content: str) -> dict:
    """markdown 元素（可放进折叠面板；div lark_md 不可作为面板子元素）。"""
    return {"tag": "markdown", "content": content}


def find_alpha_parents(backup_dir: str, now: datetime) -> dict[str, dict]:
    """扫描备份目录，返回 7 天内 Alpha 类推文集合 {推文ID: {"handle", "text"}}。

    楼内回复的备份记录（带 parent_link，即 _backup_tweets 写入回复时所加的
    协议字段）不作为父帖，杜绝楼中楼第三层监控。损坏文件静默跳过。
    """
    parents: dict[str, str] = {}
    try:
        names = os.listdir(backup_dir)
    except OSError:
        return parents
    cutoff = now - timedelta(days=ALPHA_REPLY_WINDOW_DAYS)
    for name in names:
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(backup_dir, name), "r", encoding="utf-8") as f:
                data = json.load(f)
            pub = datetime.fromisoformat(str(data["pubTime"]).replace("Z", "+00:00"))
            if pub < cutoff:
                continue
            if data.get("parent_link"):
                continue  # 楼内回复不作为父帖候选（避免楼中楼第三层监控）
            if classify_alpha(data.get("text", "")) is None:
                continue
            parents[str(data["id"])] = {"handle": data.get("handle", ""),
                                        "text": data.get("text", "")}
        except (OSError, KeyError, ValueError, TypeError, json.JSONDecodeError):
            continue
    return parents


def _is_reply_candidate(r: dict, handle: str, watermark: Optional[int]) -> bool:
    """回复候选谓词（run() 预筛与 select_new_replies 共用，防两处漂移）。

    条件：作者是 handle 本人、有自身 ID、且（首跑 watermark=None 或）ID 大于水位。
    """
    rid = r.get("selfId") or ""
    if not rid:
        return False
    if (r.get("selfHandle") or "").lower() != handle.lower():
        return False
    return watermark is None or int(rid) > watermark


def select_new_replies(rows: list[dict], handle: str,
                       parents: dict[str, dict],
                       watermark: Optional[int],
                       metas: dict[str, dict]) -> list[Reply]:
    """从搜索页候选中筛出应推送的 Alpha 楼内新回复（按 ID 升序）。

    入选条件见 _is_reply_candidate（run() 已预筛，此处为防御性复核，
    from:{handle} 查询下作者比对天然成立）；另要求 syndication 元数据（metas）
    显示父帖在活跃 Alpha 集合中。范围（2026-09-08 修订）：
    监控账号回复任意监控账号的 Alpha 帖均推送（自回复 + 跨号互回）。
    """
    out: dict[str, Reply] = {}
    for r in rows:
        if not _is_reply_candidate(r, handle, watermark):
            continue
        rid = r["selfId"]
        if rid in out:
            continue
        meta = metas.get(rid)
        if not meta:
            continue
        parent_id = meta.get("in_reply_to_status_id_str") or ""
        if parent_id not in parents:
            continue
        parent_info = parents[parent_id]
        parent_handle = parent_info["handle"] or handle
        out[rid] = Reply(id=rid, text=r.get("text", ""), link=r.get("selfLink", ""),
                         pub_time=r.get("pubTime", ""),
                         parent_id=parent_id, parent_handle=parent_handle,
                         parent_text=parent_info.get("text", ""),
                         parent_link=f"https://x.com/{parent_handle}/status/{parent_id}")
    return sorted(out.values(), key=lambda t: t.id_numeric)


def _resolved_watermark(cand_ids: list[int], resolved: set[int], watermark: int) -> int:
    """水位前缀推进：只越过「从低到高连续已解析」的前缀（cand_ids 须升序）。

    未解析（syndication 失败）的候选留在缝隙内下轮重试，避免被永久吞掉。
    """
    advance = watermark
    for cid in cand_ids:
        if cid in resolved:
            advance = cid  # 候选均已 > watermark 且严格升序（run() 预筛保证）
        else:
            break
    return advance


SYNDICATION_MAX_LOOKUPS = 20  # 单轮单账号 syndication 查询上限


def _syndication_token(tweet_id: int) -> str:
    """syndication 接口 token 参数。

    等价 JS：((id/1e15)*Math.PI).toString(36).replace(/(0+|\\.)/g,'')
    """
    x = (tweet_id / 1e15) * math.pi
    ip, frac = int(x), x - int(x)
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    base = ""
    n = ip
    while n:
        n, r = divmod(n, 36)
        base = digits[r] + base
    s = (base or "0") + "."
    for _ in range(12):
        frac *= 36
        d = int(frac)
        frac -= d
        s += digits[d]
    return "".join(c for c in s if c not in "0.")


def fetch_tweet_meta(tweet_id: str, proxy: Optional[str]) -> Optional[dict]:
    """查 X syndication 公开接口取单条推文元数据（重点 in_reply_to 字段）。

    返回 dict；网络/解析失败返回 None（调用方按未解析处理，水位不越过）。
    """
    try:
        url = ("https://cdn.syndication.twimg.com/tweet-result"
               f"?id={tweet_id}&token={_syndication_token(int(tweet_id))}&lang=zh")
        handlers = []
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        opener = urllib.request.build_opener(*handlers)
        req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with opener.open(req, timeout=3) as resp:
            return json.loads(resp.read().decode())
    except Exception as e:
        log(f"[FAIL][REPLIES] syndication {tweet_id}: {e}")
        return None


# ── Nitter RSS Fetching ─────────────────────────────────────────────
# 免登录、免浏览器的第一优先数据源（2026-12-06 实盘：公共 Nitter 仅个别存活，
# 实例列表须可配置轮换）。RSS 提供 20 条窗口，优于浏览器路径的 3 条抓取窗口。

RSS_GET_TIMEOUT = 15
RSS_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
_DC_NS = "{http://purl.org/dc/elements/1.1/}"


def _rss_get(url: str, proxy: Optional[str], timeout: int = RSS_GET_TIMEOUT) -> Optional[str]:
    """GET 单个 RSS 页（可走代理）。任何失败返回 None，由调用方轮换实例。"""
    try:
        handlers = []
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        opener = urllib.request.build_opener(*handlers)
        req = Request(url, headers={"User-Agent": RSS_UA})
        with opener.open(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")
    except Exception as e:
        log(f"[RSS] 请求失败 {url}: {e}")
        return None


def parse_rss(xml_text: str) -> list[dict]:
    """解析 Nitter RSS 2.0 → 候选行 [{id, handle, text, link, pub_time}]，保持源序（新→旧）。

    正文优先取 description 各 <p> 段拼接（Nitter 将推文长文截断在 <p> 内，
    完整正文由调用方经 hydrate_tweets/syndication 补齐），无 <p> 时回退 title。
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    rows: list[dict] = []
    for it in root.iter("item"):
        rid = (it.findtext("guid") or "").strip()
        if not rid.isdigit():
            continue
        handle = (it.findtext(_DC_NS + "creator") or "").lstrip("@").strip()
        link = f"https://x.com/{handle}/status/{rid}" if handle else \
            (it.findtext("link") or "").split("#")[0]
        desc = it.findtext("description") or ""
        parts = [html.unescape(re.sub("<[^>]+>", "", p)).strip()
                 for p in re.findall(r"<p[^>]*>(.*?)</p>", desc, re.S)]
        parts = [p for p in parts if p]
        text = "\n".join(parts) if parts else html.unescape(
            (it.findtext("title") or "")).strip()
        pub_iso = ""
        try:
            pub = (it.findtext("pubDate") or "").strip()
            if pub:
                pub_iso = email.utils.parsedate_to_datetime(pub).isoformat()
        except (TypeError, ValueError):
            pass
        rows.append({"id": rid, "handle": handle, "text": text,
                     "link": link, "pub_time": pub_iso})
    return rows


def fetch_rss_handle(handle: str, instances: list[str],
                     proxy: Optional[str] = None,
                     with_replies: bool = False) -> Optional[list[dict]]:
    """按实例顺序轮换抓取账号 feed。空 feed 与请求失败均视为该实例不可用。

    返回候选行列表（新→旧）；两轮轮换后仍无数据返回 None（调用方决定回退浏览器路径）。
    """
    suffix = "/with_replies" if with_replies else ""
    for _round in range(2):  # 偶发 503（实例账号池限流）靠二轮重试兜（实盘 2026-12-06）
        for inst in instances:
            xml_text = _rss_get(f"https://{inst}/{handle}{suffix}/rss", proxy)
            if not xml_text:
                continue
            rows = parse_rss(xml_text)
            if rows:
                log(f"[RSS] @{handle}{' 回复' if with_replies else ''}: {len(rows)} 条（{inst}）")
                return rows
    return None


def hydrate_tweets(rows: list[dict], proxy: Optional[str] = None) -> list[Tweet]:
    """逐行经 syndication 补全整正文与发布时间；取不到时沿用 RSS 截断文本兜底。"""
    out: list[Tweet] = []
    for r in rows:
        text, pub = r["text"], r["pub_time"]
        meta = fetch_tweet_meta(r["id"], proxy)
        if meta and meta.get("text"):
            text = meta["text"]
            created = (meta.get("created_at") or "").replace("Z", "+00:00")
            if created:
                try:
                    pub = datetime.fromisoformat(created).isoformat()
                except ValueError:
                    pub = created
        out.append(Tweet(id=r["id"], text=text, link=r["link"], pub_time=pub))
    return out


def _parse_proxy(value: Optional[str]) -> Optional[str]:
    """Parse proxy config value.

    Returns None if proxy is disabled (false/empty),
    otherwise returns the proxy URL string.
    """
    if not value or value.strip().lower() == "false":
        return None
    return value.strip()


@dataclass
class Config:
    feishu_app_id: str
    feishu_app_secret: str
    feishu_chat_id: str
    handles: list[str]
    fetch_count: int
    max_retries: int
    retry_delay: int
    proxy: Optional[str] = None
    user_data_dir: str = "/tmp/xmonitor-chrome"
    rss_enabled: bool = False
    rss_instances: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, config_path: Optional[str] = None) -> "Config":
        if config_path is None:
            config_path = os.path.join(_SCRIPT_DIR, "config.ini")
        cfg = configparser.ConfigParser()
        cfg.read(config_path, encoding="utf-8")

        return cls(
            feishu_app_id=os.environ.get("FEISHU_APP_ID", cfg.get("feishu", "app_id", fallback="")),
            feishu_app_secret=os.environ.get("FEISHU_APP_SECRET", cfg.get("feishu", "app_secret", fallback="")),
            feishu_chat_id=cfg.get("feishu", "chat_id", fallback=""),
            handles=[h.strip() for h in cfg.get("monitor", "handles", fallback="binancezh, binancewallet").split(",") if h.strip()],
            fetch_count=cfg.getint("monitor", "fetch_count", fallback=3),
            max_retries=cfg.getint("retry", "max_retries", fallback=2),
            retry_delay=cfg.getint("retry", "retry_delay", fallback=3),
            proxy=_parse_proxy(cfg.get("chrome", "proxy", fallback=None)),
            user_data_dir=cfg.get("chrome", "user_data_dir", fallback="/tmp/xmonitor-chrome"),
            rss_enabled=cfg.getboolean("rss", "enabled", fallback=False),
            rss_instances=[i.strip() for i in cfg.get("rss", "instances", fallback="").split(",") if i.strip()],
        )


class Cache:
    def __init__(self, path: str):
        self._path = path
        self._data: dict[str, str] = {}

    def load(self) -> None:
        try:
            with open(self._path, "r") as f:
                self._data = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            self._data = {}

    def save(self) -> None:
        with open(self._path, "w") as f:
            json.dump(self._data, f, ensure_ascii=False)

    def get(self, handle: str) -> Optional[str]:
        return self._data.get(handle)

    def update(self, handle: str, tweet_id: str) -> None:
        self._data[handle] = tweet_id


# ── Exceptions ──────────────────────────────────────────────────────


# ── Logging ─────────────────────────────────────────────────────────

def _setup_logger() -> logging.Logger:
    logger = logging.getLogger("x-monitor")
    logger.setLevel(logging.DEBUG)
    _log_dir = os.path.join(_SCRIPT_DIR, "logs")
    os.makedirs(_log_dir, exist_ok=True)
    _today = datetime.now().strftime("%Y%m%d")
    _log_file = os.path.join(_log_dir, f"{_today}.log")
    fmt_ts = logging.Formatter("[%(asctime)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    fmt_flat = logging.Formatter("%(message)s")
    try:
        fh = logging.FileHandler(_log_file, encoding="utf-8")
    except OSError:
        logger.warning("[WARN] Could not create log file %s, falling back to stderr", _log_file)
        fh = None
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(fmt_flat)
    if fh is not None:
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(fmt_ts)
        logger.addHandler(fh)
    logger.addHandler(ch)
    return logger

log = _setup_logger().info


# ── Browser Session ─────────────────────────────────────────────────


def _load_cookies(path: str) -> list[CookieParam]:
    """Load cookies from a Firefox-format cookies.json and convert to CDP CookieParam."""
    try:
        with open(path, "r") as f:
            raw = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []

    cookies: list[CookieParam] = []
    for c in raw:
        name = c.get("name", "").strip()
        value = c.get("value", "").strip()
        if not name or not value:
            continue
        cookies.append(CookieParam(name=name, value=value, domain=c.get("domain", "")))
    return cookies


def _check_port(host: str, port: int, timeout: float = 2.0) -> bool:
    """Check if a TCP port is accepting connections."""
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return True
    except OSError:
        return False


def _launch_chrome() -> None:
    """Prepare Xvfb virtual display for nodriver to use.

    nodriver's uc.start() will auto-detect DISPLAY and use it.
    """
    display_num = ":99"
    xvfb_cmd = f"Xvfb {display_num} -screen 0 1920x1080x24"
    log(f"[CHROME] Starting Xvfb: {xvfb_cmd}")
    subprocess.Popen(
        xvfb_cmd.split(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    # Wait for Xvfb to be ready
    for _ in range(20):
        env = {**os.environ, "DISPLAY": display_num}
        result = subprocess.run(
            ["xdpyinfo", "-display", display_num],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if result.returncode == 0:
            break
        time.sleep(0.5)

    os.environ["DISPLAY"] = display_num
    log(f"[CHROME] DISPLAY={display_num} set for nodriver")


def _unwrap(res):
    """nodriver evaluate 返回值解包（tuple[0] / .value 双形态，全文件唯一一份）。"""
    if isinstance(res, tuple):
        res = res[0]
    if hasattr(res, "value"):
        res = res.value
    return res


def _is_login_url(url) -> bool:
    """登录墙判定统一口径（发帖抓取与回复抓取共用）。"""
    return "login" in (url or "").lower()


async def _evaluate_json(tab, js: str):
    """evaluate JSON 字符串化表达式并解包反序列化；异常上抛由调用方定 FAIL 语义。"""
    return json.loads(_unwrap(await tab.evaluate("JSON.stringify(" + js + ")",
                                                 await_promise=True, return_by_value=True)))


class BrowserSession:
    """Manage nodriver browser connection and tweet extraction."""

    _browser: Optional["uc.Browser"] = None

    # Extract newest N tweets, skipping pinned tweets and deduplicating by link.
    # 置顶标记实盘演进（2026-10-14）：X 移除了 UserPin/tweetWithIntentHeader，
    # 「已置顶」改为 article 内 socialContext 文案；旧选择器保留作回退。
    # 只认文案含置顶/Pinned 的 socialContext，不误伤转推语境行（如「XX 转推了」）。
    TWEET_EXTRACT_JS = """(() => {
        const articles = Array.from(document.querySelectorAll('article[data-testid="tweet"]'));
        const isPinned = (a) => {
            if (a.querySelector('[data-testid="UserPin"]') ||
                a.querySelector('[data-testid="tweetWithIntentHeader"]')) return true;
            const sc = a.querySelector('[data-testid="socialContext"]');
            return !!(sc && /置顶|Pinned/i.test(sc.textContent || ''));
        };
        const normal = articles.filter(a => !isPinned(a));
        const seen = new Set();
        return normal.slice(0, {count}).reduce((acc, article) => {
            let link = '';
            const allLinks = article.querySelectorAll('a[href]');
            for (const a of allLinks) {
                if (a.href && a.href.includes('/status/')) {
                    link = a.href;
                    break;
                }
            }
            if (!link || seen.has(link)) return acc;
            seen.add(link);
            const textEl = article.querySelector('div[lang]');
            const text = textEl ? textEl.textContent : '';
            let pubTime = '';
            const timeEl = article.querySelector('time');
            if (timeEl) {
                pubTime = timeEl.getAttribute('datetime') || timeEl.getAttribute('data-time') || '';
            }
            acc.push({ text: text.trim(), link, pubTime });
            return acc;
        }, []);
    })()"""

    # 搜索页提取器：只取「回复候选行」（自身链接/文本/时间）。
    # 父帖 ID 由 syndication 接口逐候选补齐（见 fetch_tweet_meta）。
    REPLY_EXTRACT_JS = """(() => {
        const parse = (href) => {
            const m = (href || '').match(/x\\.com\\/([^/]+)\\/status\\/(\\d+)/);
            return m ? { handle: m[1], id: m[2] } : { handle: '', id: '' };
        };
        const arts = Array.from(document.querySelectorAll('article[data-testid="tweet"]')).slice(0, 20);
        return arts.map(a => {
            const timeEl = a.querySelector('time');
            const selfA = timeEl ? timeEl.closest('a') : null;
            const selfLink = selfA ? selfA.href.split('?')[0] : '';
            const self = parse(selfLink);
            const textEl = a.querySelector('div[lang]');
            return {
                selfLink, selfHandle: self.handle, selfId: self.id,
                text: textEl ? textEl.textContent.trim() : '',
                pubTime: timeEl ? (timeEl.getAttribute('datetime') || '') : ''
            };
        }).filter(r => r.selfId);
    })()"""

    @classmethod
    async def _get_browser(cls, config: Config) -> "uc.Browser":
        if cls._browser is None:
            if not _check_port("127.0.0.1", 9222) or "DISPLAY" not in os.environ:
                _launch_chrome()
            browser_args = ["--disable-dev-shm-usage", "--no-sandbox"]
            if config.proxy:
                browser_args.append(f"--proxy-server={config.proxy}")
            browser_args.append(f"--user-data-dir={config.user_data_dir}")
            cls._browser = await uc.start(
                sandbox=False,
                port=9222,
                browser_args=browser_args,
            )
        return cls._browser

    @classmethod
    async def _inject_cookies(cls, tab: "uc.Tab") -> None:
        """Inject cookies from cookies.json into the browser via CDP."""
        cookie_file = os.path.join(_SCRIPT_DIR, "cookies.json")
        cookies = _load_cookies(cookie_file)
        if not cookies:
            log("[COOKIE] cookies.json not found or empty, skipping injection")
            return
        try:
            gen = network.set_cookies(cookies=cookies)
            await tab.send(gen)
            current_url = tab.url or "(no url yet)"
            log(f"[COOKIE] Injected {len(cookies)} cookies (current url: {current_url})")
        except Exception as e:
            log(f"[COOKIE] Failed to inject cookies: {e}")

    @classmethod
    async def fetch_tweets(cls, handle: str, config: Config) -> FetchResult:
        browser = await cls._get_browser(config)

        # Find existing tab or open new one
        target = None
        for tab in browser.tabs:
            if tab and tab.url and f"x.com/{handle}" in tab.url:
                target = tab
                break

        if target is None:
            target = await browser.get(f"https://x.com/{handle}")
            # Wait briefly for page context, then inject cookies
            await asyncio.sleep(1)
            await cls._inject_cookies(target)
            # Re-navigate so cookies take effect
            await target.get(f"https://x.com/{handle}")
        else:
            await target.get(f"https://x.com/{handle}")

        # Wait for tweet articles
        try:
            await target.wait_for("article", timeout=20)
        except Exception:
            log(f"[WARN] wait_for article timed out for @{handle}, trying tweetText...")
            try:
                await target.wait_for("[data-testid='tweetText']", timeout=10)
            except Exception:
                log(f"[FAIL] Could not find tweet elements for @{handle}")
                return FetchResult(status=FetchStatus.FAIL)

        # Extract tweets via JS
        js = cls.TWEET_EXTRACT_JS.replace("{count}", str(config.fetch_count))
        try:
            tweets_raw = await _evaluate_json(target, js)
        except Exception as e:
            log(f"[FAIL] evaluate/JSON parse failed for @{handle}: {e}")
            return FetchResult(status=FetchStatus.FAIL)

        if not tweets_raw:
            if _is_login_url(target.url):
                log(f"[EXPIRED] @{handle} redirected to login: {target.url}")
                return FetchResult(status=FetchStatus.EXPIRED)
            log(f"[FAIL] No tweets extracted for @{handle} (page may be empty)")
            return FetchResult(status=FetchStatus.FAIL)

        # Parse tweet data
        tweets = []
        for t in tweets_raw:
            text = t.get("text", "").strip()
            link = t.get("link", "").strip()
            pub_time = t.get("pubTime", "").strip()
            if not text or not link:
                continue
            id_match = re.search(r"/status/(\d+)", link)
            if id_match:
                tweets.append(Tweet(id=id_match.group(1), text=text, link=link, pub_time=pub_time))

        if not tweets:
            log(f"[FAIL] No valid tweets for @{handle}")
            return FetchResult(status=FetchStatus.FAIL)

        log(f"[TWEETS] @{handle}: {len(tweets)} tweets, IDs: {[t.id for t in tweets]}")
        for i, t in enumerate(tweets):
            log(f"  [{i+1}] ID={t.id} | {t.text[:80]}")

        _backup_tweets(handle, tweets)

        return FetchResult(tweets=tweets, status=FetchStatus.OK)

    @classmethod
    async def fetch_replies(cls, handle: str, config: Config) -> "tuple[list[dict], FetchStatus]":
        """抓取账号回复候选：按（作者=handle × 对象=监控账号）逐对查询 from:{h} to:{t}。

        数据源实测（2026-09-08）：with_replies tab / 父帖对话页 / filter:replies /
        带括号 OR 的查询均有漏抓；简单式 from:A to:B 可靠（例子实测居首条）。
        2 账号每轮 4 个搜索页。父帖 ID 由 syndication 逐候选补齐。
        """
        browser = await cls._get_browser(config)
        all_rows: list[dict] = []
        any_ok = False
        for t in config.handles:
            url = f"https://x.com/search?q=from%3A{handle}%20to%3A{t}&f=live"
            rows, status = await cls._fetch_search_rows(browser, url, f"@{handle}->{t}")
            if status == FetchStatus.EXPIRED:
                return all_rows, FetchStatus.EXPIRED
            if status == FetchStatus.OK:
                any_ok = True
            # 一条回复只有一个父帖作者，不同 to:{t} 式互斥，无需跨式去重；
            # selfId 非空由 REPLY_EXTRACT_JS 末尾 filter 保证
            all_rows.extend(rows)
        log(f"[REPLIES] @{handle}: 候选合并 {len(all_rows)} 条（{len(config.handles)} 个查询式）")
        return all_rows, (FetchStatus.OK if any_ok else FetchStatus.FAIL)

    @classmethod
    async def _fetch_search_rows(cls, browser, url: str, tag: str) -> "tuple[list[dict], FetchStatus]":
        """搜索页提取，复用单个常驻 scratch tab。

        要点（均实测）：X 搜索 SPA 同 tab 仅改 URL 可能不重新拉结果 → 用 window
        标记验证文档真实整体替换，未替换判 FAIL（下轮重试）；tab.close() 会打断
        CDP websocket（多次实测崩溃）→ 不关 tab，常驻一个无泄漏；滚动会打断
        Live 列表 → 不滚动；登录墙页面同样无 article → 超时后按 URL 分流。
        """
        target = None
        for tab in browser.tabs:
            if tab and tab.url and "x.com/search" in tab.url:
                target = tab
                break
        if target is None:
            target = await browser.get(url)
            await asyncio.sleep(1.5)
        else:
            try:
                await target.evaluate("window.__xm_stale=1")
            except Exception:
                pass
            await target.get(url)
            replaced = False
            for _ in range(16):
                await asyncio.sleep(0.5)
                try:
                    v = _unwrap(await target.evaluate("window.__xm_stale||0"))
                except Exception:
                    continue
                if not v:
                    replaced = True
                    break
            if not replaced:
                log(f"[FAIL][REPLIES] {tag}: 页面未整体刷新（SPA 拦截）")
                return [], FetchStatus.FAIL
        try:
            await target.wait_for("article", timeout=12)
        except Exception:
            if _is_login_url(target.url):
                log(f"[EXPIRED][REPLIES] {tag}: 搜索页重定向登录")
                return [], FetchStatus.EXPIRED
            log(f"[FAIL][REPLIES] {tag}: 无 article（零结果或渲染慢）")
            return [], FetchStatus.FAIL
        await asyncio.sleep(0.5)  # article 已出现，短暂等待渲染稳定
        try:
            rows = await _evaluate_json(target, cls.REPLY_EXTRACT_JS)
        except Exception as e:
            log(f"[FAIL][REPLIES] {tag}: evaluate/JSON 解析失败: {e}")
            return [], FetchStatus.FAIL
        if not rows and _is_login_url(target.url):
            return [], FetchStatus.EXPIRED
        log(f"[REPLIES] {tag}: 搜索页候选 {len(rows)} 条")
        return rows, FetchStatus.OK


# ── Tweet Backup ──────────────────────────────────────────────────────


def _backup_tweets(handle: str, tweets: list[Tweet]) -> None:
    """Backup fetched tweets as individual JSON files in backup/ directory.

    Each tweet is stored as backup/<tweet_id>.json with full context.
    Existing files are not overwritten. Write failures are logged as warnings.
    """
    _backup_dir = os.path.join(_SCRIPT_DIR, "backup")
    os.makedirs(_backup_dir, exist_ok=True)

    for tweet in tweets:
        _path = os.path.join(_backup_dir, f"{tweet.id}.json")
        if os.path.exists(_path):
            continue
        _data = {
            "id": tweet.id,
            "text": tweet.text,
            "link": tweet.link,
            "pubTime": tweet.pub_time,
            "handle": handle,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }
        if getattr(tweet, "parent_link", ""):
            _data["parent_link"] = tweet.parent_link
        try:
            with open(_path, "w", encoding="utf-8") as f:
                json.dump(_data, f, ensure_ascii=False, indent=2)
        except OSError as e:
            log(f"[BACKUP] Failed to write {tweet.id}: {e}")


# ── Feishu Notifier ─────────────────────────────────────────────────


class FeishuNotifier:
    """Send notifications to Feishu via REST API."""

    _token_cache: dict = {}

    def __init__(self, app_id: str, app_secret: str, chat_id: str):
        self.app_id = app_id
        self.app_secret = app_secret
        self.chat_id = chat_id

    def _get_token(self) -> str:
        now = time.time()
        if "token" in self._token_cache and self._token_cache.get("exp", 0) > now:
            return self._token_cache["token"]
        try:
            payload = json.dumps({"app_id": self.app_id, "app_secret": self.app_secret}).encode()
            req = Request(
                "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
                data=payload,
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            resp = urlopen(req, timeout=10)
            data = json.loads(resp.read().decode())
            token = data.get("tenant_access_token", "")
            expire = data.get("expire", 7200)
            self._token_cache["token"] = token
            self._token_cache["exp"] = now + expire - 60
            log(f"[FEISHU] Token refreshed (expires in {expire}s)")
            return token
        except Exception as e:
            log(f"[FEISHU] Failed to get token: {e}")
            return self._token_cache.get("token", "")

    def _post(self, msg_type: str, content: str) -> bool:
        """Post a message of the given type to the chat. `content` is a JSON string."""
        token = self._get_token()
        if not token:
            log("[FEISHU] No token available, skipping send")
            return False
        try:
            payload = json.dumps({
                "receive_id": self.chat_id,
                "msg_type": msg_type,
                "content": content,
            }).encode()
            req = Request(
                f"https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=chat_id",
                data=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json; charset=utf-8",
                },
                method="POST",
            )
            resp = urlopen(req, timeout=10)
            result = json.loads(resp.read().decode())
            if result.get("code") == 0:
                log(f"[FEISHU] Message sent successfully to {self.chat_id}")
                return True
            else:
                log(f"[FEISHU] Send failed: {result}")
                return False
        except Exception as e:
            log(f"[FEISHU] Exception sending message: {e}")
            return False

    def _send_card(self, card: dict) -> bool:
        """Send an interactive card message."""
        return self._post("interactive", json.dumps(card))

    def send_new_tweets(self, results: list[AccountResult]) -> bool:
        """Send consolidated card notification for multiple accounts."""
        send_time = datetime.now().strftime("%Y-%m-%d %H:%M")
        card = self._build_new_tweets_card(results, send_time)
        return self._send_card(card)

    @staticmethod
    def _build_new_tweets_card(results: list[AccountResult], send_time: str) -> dict:
        """Build a Feishu interactive card for new tweets.

        命中 Alpha 分类的推文，在其区块顶部加一条红色大字号横幅；
        若本批存在命中推文，整条消息顶部再加一条总横幅（header 同步变红）。
        双层折叠「总开子合」：外层总面板初始展开（标题栏即整卡一键收起按钮），
        每条推文/回复各收进默认收起的子面板。
        """
        total_tweets = sum(len(r.tweets) for r in results)
        total_replies = sum(len(r.replies) for r in results)
        # 回复的父帖必为 Alpha → 有回复即视为 Alpha 批次
        has_alpha = total_replies > 0 or any(classify_alpha(t.text) for r in results for t in r.tweets)

        # 摘要区常显（总面板外）：收起明细后卡片只剩这几行，见参考实现
        # ~/work/aihot_daily/aihot_daily_push.py format_daily_report
        elements = []
        if has_alpha:
            elements.append(_md_el(ALPHA_BANNER))
        count_line = f"推送时间：{send_time} (北京时间)\n共 {len(results)} 个账号，{total_tweets} 条新推文"
        if total_replies:
            count_line += f"，{total_replies} 条 Alpha 楼内回复"
        elements.append(_md_el(count_line))

        # 明细区（总面板内）全部用 markdown 元素（div lark_md 不能作为折叠面板子元素）
        inner = []
        for r in results:
            inner.append(_md_el(f"**@{r.handle}**"))
            # 每条推文收进折叠面板：标题=摘要（默认可见），全文与链接展开后可见
            for i, t in enumerate(r.tweets, 1):
                is_alpha = bool(classify_alpha(t.text))
                title = (f"🔴 ALPHA｜{_summarize(t.text)}" if is_alpha
                         else f"{i}. {_summarize(t.text)}")
                banner = f"{ALPHA_BANNER}\n" if is_alpha else ""
                body = (f"{banner}推文时间：{t.beijing_time} (北京时间)\n\n"
                        f"{t.text}\n\n"
                        f"[🔗 查看原帖]({t.link})")
                inner.append(_collapsible_panel(title, [_md_el(body)]))
                log(f"[TWEET] @{r.handle}: {t.link}")
            # Alpha 帖楼内新回复区块（父帖必为 Alpha → 标题带 ALPHA 标记）
            for rp in r.replies:
                quote = (f"> 📌 **被回复的原帖**：{_quote_parent(rp.parent_text)}\n\n"
                         if rp.parent_text else "")
                title = (f"🧵 🔴 Alpha 帖新回复｜@{r.handle} 回复 @{rp.parent_handle}"
                         f"｜{_summarize(rp.text)}")
                body = (f"{ALPHA_BANNER}\n"
                        f"回复时间：{rp.beijing_time} (北京时间)\n\n"
                        f"{rp.text}\n\n"
                        f"{quote}"
                        f"[↩️ 查看被回复原帖]({rp.parent_link}) ｜ [🔗 查看此回复]({rp.link})")
                inner.append(_collapsible_panel(title, [_md_el(body)]))
                log(f"[REPLY] @{r.handle}: {rp.link} ← 父帖 {rp.parent_id}")

        # 外层总面板（「总开子合」，照抄 aihot_daily_push.py 的实测结构）：
        # 初始展开、标题栏置于卡片底部——读到底就地一键收起明细，
        # 收起后上方摘要常显，标题栏即再点展开的按钮（两态通用文案）。
        parts = ([f"{total_tweets} 帖"] if total_tweets else []) + \
                ([f"{total_replies} 回复"] if total_replies else [])
        count_txt = " · ".join(parts) if parts else "无新帖"
        master_title = f"📥 <font color='blue'>**折叠全部**</font> · {count_txt}"
        elements.append({"tag": "hr"})
        elements.append(_collapsible_panel(master_title, inner, expanded=True,
                                           header_position="bottom"))

        # 命中 Alpha 时标题带 ALPHA 字样，便于在飞书消息通知预览中直接分辨
        title = "🔴 ALPHA｜X 新帖提醒" if has_alpha else "🔔 X 新帖提醒"
        # JSON 2.0 结构：折叠面板 header.position="bottom" 仅在 2.0 下生效
        # （骨架见 docs/FEISHU-CARD-COLLAPSE.md §2）
        return {
            "schema": "2.0",
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": "red" if has_alpha else "blue",
            },
            "body": {"elements": elements},
        }

    def send_expired(self) -> bool:
        """Send cookie expired notification as a card."""
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        log("[EXPIRED] X cookie expired")
        card = {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "lark_md", "content": "⚠️ X Cookie 已过期"},
                "template": "orange",
            },
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md",
                                        "content": f"时间：{now} (北京时间)\n\nX 监控脚本检测到 cookie 已过期（页面重定向到登录页）。\n请在浏览器中刷新 X 页面重新登录。"}},
            ],
        }
        return self._send_card(card)

    def send_alert(self, title: str, detail: str) -> bool:
        """橙色通用告警卡（非 cookie 类故障，如抓取链路全灭）。"""
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        log(f"[ALERT] {title}")
        card = {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "lark_md", "content": title},
                "template": "orange",
            },
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md",
                                         "content": f"时间：{now} (北京时间)\n\n{detail}"}},
            ],
        }
        return self._send_card(card)


# ── Monitor Orchestrator ────────────────────────────────────────────


class Monitor:
    """Orchestrate the monitoring loop: fetch, deduplicate, notify, cache."""

    def __init__(self, config: Config, cache: Cache, notifier: FeishuNotifier):
        self.config = config
        self.cache = cache
        self.notifier = notifier

    async def run(self) -> None:
        log("=" * 50)
        log(f"🚀 X Monitor 启动 (nodriver)")

        start_time = time.time()
        cookie_expired = False
        all_results: list[AccountResult] = []
        account_statuses: list[FetchStatus] = []  # 告警判定：全 FAIL = 双通道死

        alpha_parents: Optional[dict] = None  # 懒构建的活跃 Alpha 父帖集合

        for handle in self.config.handles:
            account_result = await self._check_account(handle)

            if account_result.status == FetchStatus.EXPIRED:
                cookie_expired = True
                break

            account_statuses.append(account_result.status)

            if account_result.tweets:
                # 先入卡片队列再推水位：后续回复阶段若 break（EXPIRED），
                # 本账号新帖仍会随本轮发送，不会被水位永久吞掉（code-review 修复）
                all_results.append(account_result)
                self.cache.update(handle, str(max(t.id_numeric for t in account_result.tweets)))

            # ── Alpha 楼内回复监控 ──
            if alpha_parents is None:
                alpha_parents = find_alpha_parents(
                    os.path.join(_SCRIPT_DIR, "backup"), datetime.now(timezone.utc))
                log(f"[REPLIES] 活跃 Alpha 父帖: {len(alpha_parents)} 条")

            if alpha_parents:
                try:
                    rows, rstatus = await self._fetch_reply_rows(handle)
                except Exception as e:
                    log(f"[FAIL][REPLIES] @{handle}: {e}")
                    rows, rstatus = [], FetchStatus.FAIL
                if rstatus == FetchStatus.EXPIRED:
                    cookie_expired = True
                    break
                if rows:
                    key = f"{handle}:replies"
                    wm_raw = self.cache.get(key)
                    wm = int(wm_raw) if wm_raw else None
                    # 候选 = 本人回复且高于水位；逐条查 syndication 补父帖信息
                    candidates = sorted(
                        (r for r in rows if _is_reply_candidate(r, handle, wm)),
                        key=lambda r: int(r["selfId"]))[:SYNDICATION_MAX_LOOKUPS]
                    metas: dict[str, dict] = {}
                    fails = 0
                    for r in candidates:
                        meta = fetch_tweet_meta(r["selfId"], self.config.proxy)
                        if meta is None:
                            fails += 1
                            if fails >= 3:  # 连续失败判接口不可用，剩余候选留缝隙下轮
                                log(f"[REPLIES] @{handle}: syndication 连续失败，本轮跳过剩余候选")
                                break
                        else:
                            metas[r["selfId"]] = meta

                    new_replies = select_new_replies(candidates, handle, alpha_parents, wm, metas)
                    capped = len(new_replies) > MAX_REPLIES_PER_PUSH
                    if capped:
                        new_replies = new_replies[-MAX_REPLIES_PER_PUSH:]
                        log(f"[REPLIES] @{handle}: 命中超过上限 {MAX_REPLIES_PER_PUSH}，"
                            f"保留最新，其余下轮重试")
                    if new_replies:
                        account_result.replies = new_replies
                        _backup_tweets(handle, new_replies)
                        log(f"[REPLIES] @{handle}: {len(new_replies)} 条 Alpha 楼内新回复")
                        if not account_result.tweets:  # 有帖时已提前入队（run 主循环）
                            all_results.append(account_result)

                    # 水位推进：只越过连续已解析前缀；截断时停在已推首条之前，
                    # 宁复推不吞帖（code-review 修复）
                    advance = _resolved_watermark(
                        [int(r["selfId"]) for r in candidates],
                        {int(t) for t in metas}, wm or 0)
                    if capped and new_replies:
                        advance = min(advance, int(new_replies[0].id) - 1)
                    if advance > (wm or 0):
                        self.cache.update(key, str(advance))

        # Send consolidated notification
        send_ok = False
        if all_results:
            send_ok = self.notifier.send_new_tweets(all_results)

        if cookie_expired:
            self.notifier.send_expired()
        elif account_statuses and all(s == FetchStatus.FAIL for s in account_statuses):
            self.notifier.send_alert(
                "⚠️ X 抓取链路失效",
                "RSS 实例与浏览器会话均不可用，本轮未获取到任何时间线数据。\n"
                "请检查代理/网络连通性，以及 X 登录态（cookies.json 是否需重导）。")

        if send_ok:
            self.cache.save()
            log(f"\n💾 Cache: {self.cache._data}")

        total_elapsed = time.time() - start_time
        log(f"\n✅ Done in {total_elapsed:.1f}s")

    async def _check_account(self, handle: str) -> AccountResult:
        log(f"\n{'='*50}")
        log(f"Checking @{handle}...")
        account_start = time.time()

        # RSS 优先（免浏览器）：命中即返回；RSS 数据成功但无新帖属正常，不回退
        if getattr(self.config, "rss_enabled", False) and getattr(self.config, "rss_instances", []):
            rows = fetch_rss_handle(handle, self.config.rss_instances, self.config.proxy)
            if rows is not None:
                cached_id = self.cache.get(handle)
                if cached_id:
                    new_rows = [r for r in rows if int(r["id"]) > int(cached_id)]
                else:
                    new_rows = rows[: self.config.fetch_count]  # 首跑限窗，防历史刷屏
                log(f"   [DEDUP] @{handle}: rss={len(rows)}, new={len(new_rows)}")
                tweets = hydrate_tweets(new_rows, self.config.proxy) if new_rows else []
                if tweets:
                    _backup_tweets(handle, tweets)
                return AccountResult(handle=handle, tweets=tweets)
            log(f"[RSS] @{handle}: 实例全部失败，回退浏览器链路")

        last_status = FetchStatus.OK
        for attempt in range(self.config.max_retries + 1):
            if attempt > 0:
                log(f"   Retry {attempt}/{self.config.max_retries}...")
                await asyncio.sleep(self.config.retry_delay)
            try:
                result = await BrowserSession.fetch_tweets(handle, self.config)
            except Exception as e:
                log(f"   ❌ Exception: {e}")
                last_status = FetchStatus.FAIL
                continue
            if result.status == FetchStatus.FAIL:
                last_status = FetchStatus.FAIL

            if result.expired:
                log(f"❌ Cookie expired for @{handle}")
                return AccountResult(handle=handle, status=FetchStatus.EXPIRED)

            # Deduplicate: keep only tweets newer than cached max ID
            cached_id = self.cache.get(handle)
            if cached_id:
                cached_num = int(cached_id)
                new_tweets = [t for t in result.tweets if t.id_numeric > cached_num]
                log(f"   [DEDUP] @{handle}: cached_id={cached_num}, fetched={len(result.tweets)}, new={len(new_tweets)}")
                result.tweets = new_tweets

            if result.tweets:
                return AccountResult(handle=handle, tweets=result.tweets)
            log(f"   Attempt {attempt+1}: got {len(result.tweets)} tweets")

        log(f"   Skipping @{handle} (elapsed: {time.time()-account_start:.1f}s)")
        return AccountResult(handle=handle, status=last_status)

    async def _fetch_reply_rows(self, handle: str) -> "tuple[list[dict], FetchStatus]":
        """回复候选：RSS with_replies feed 优先，实例全死再走浏览器搜索页。"""
        if getattr(self.config, "rss_enabled", False) and getattr(self.config, "rss_instances", []):
            rrows = fetch_rss_handle(handle, self.config.rss_instances, self.config.proxy,
                                     with_replies=True)
            if rrows is not None:
                return [{"selfId": r["id"], "selfHandle": r["handle"] or handle,
                         "selfLink": r["link"], "text": r["text"], "pubTime": r["pub_time"]}
                        for r in rrows], FetchStatus.OK
            log(f"[RSS] @{handle} 回复：实例不可用，回退浏览器")
        return await BrowserSession.fetch_replies(handle, self.config)


# ── Entry Point ─────────────────────────────────────────────────────


if __name__ == "__main__":
    try:
        config = Config.load()
        cache = Cache(os.path.join(_SCRIPT_DIR, "cache.json"))
        cache.load()
        notifier = FeishuNotifier(config.feishu_app_id, config.feishu_app_secret, config.feishu_chat_id)
        monitor = Monitor(config, cache, notifier)
        asyncio.run(asyncio.wait_for(monitor.run(), timeout=240))
    except asyncio.TimeoutError:
        log("❌ X Monitor 超时（240s），强制退出")
        sys.exit(1)
    except Exception as e:
        import traceback
        log(f"❌ X Monitor 崩溃: {type(e).__name__}: {e}")
        log("".join(traceback.format_exception(type(e), e, e.__traceback__)))
        raise
