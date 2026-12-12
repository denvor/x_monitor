#!/usr/bin/env python3
"""
Monitor X accounts: @binancezh, @binancewallet.
Notify via Feishu when new tweets are published.

v5.0 起仅使用 Nitter RSS（免登录、零账号暴露）+ syndication 单推接口；
浏览器抓取栈已整体退役（历史见 CHANGELOG）。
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
import time
import urllib.request
from xml.etree import ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Optional

from urllib.request import Request, urlopen

# ── Module Constants ────────────────────────────────────────────────

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# ── Data Models ─────────────────────────────────────────────────────


class FetchStatus(Enum):
    OK = "ok"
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


def _has_alpha(txt: str) -> bool:
    """判断（已小写）正文中是否存在独立成词的 "alpha"。

    裸子串匹配会被项目名冒充：RWAlpha/@RWAlphaHQ 含 "alpha" 子串
    （12-10 误报锚点：2130915799665623049 免责声明回复帖）。
    边界用 ASCII 字符类而非 \\b——后者按 Unicode 词义会误伤「Alpha积分」这类无空格中接写法。
    """
    return re.search(r"(?<![a-z0-9])alpha(?![a-z0-9])", txt) is not None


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
    # 「booster」须伴独立成词的 alpha（参与公告皆以「2+ Alpha Points」为门槛）或
    # Alpha Booster 领取路径水印「My Total Rewards」（领取提醒帖固定 boilerplate）。
    # 钱包理财线的「Booster Earn/理财第X季」及活动楼下泛称免责声明不得蹭词
    # （误报锚点：2026-12-10 Unitas Booster Earn S4 帖 2131020088019210384、
    #  通用锁仓声明回复 2131027067512971717；历史同族误报共 11 条）
    if "booster" in txt and (_has_alpha(txt) or "my total rewards" in txt):
        return AlphaCategory.BOOSTER
    # 「盲盒」须伴随独立成词的 alpha 上下文，防活动文案蹭词误报
    # （如 referral 礼品的"惊喜盲盒"；RWAlpha 项目名不算，见 _has_alpha）
    if _has_alpha(txt) and ("alpha box" in txt or "盲盒" in txt):
        return AlphaCategory.ALPHA_BOX
    # 「redeem」须伴随独立成词的 alpha 上下文，防泛活动文案蹭词误报
    # （误报锚点：2026-12-07 ONE PIECE "physical redemption"、2026-07-16 DeFi Skills "redeem rewards"、
    #  2026-12-10 RWAlpha 项目帖 "积分"/"@RWAlphaHQ" 冒充上下文）
    if ("redemption" in txt or "redeem" in txt) and _has_alpha(txt):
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
ALERT_SUPPRESS_SECONDS = 12 * 3600  # 链路失效告警去重窗口（持续故障=首日一告、12h 一提醒）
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


def _rss_get(url: str, proxy: Optional[str], timeout: int = RSS_GET_TIMEOUT,
             tag: str = "RSS") -> Optional[str]:
    """GET 单个公开 API/RSS 页（可走代理）。任何失败返回 None，由调用方轮换/降级。"""
    try:
        handlers = []
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        opener = urllib.request.build_opener(*handlers)
        req = Request(url, headers={"User-Agent": RSS_UA})
        with opener.open(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")
    except Exception as e:
        log(f"[{tag}] 请求失败 {url}: {e}")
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

    返回候选行列表（新→旧）；两轮轮换后仍无数据返回 None（调用方记账号 FAIL，
    全 FAIL 轮触发失效告警）。
    """
    suffix = "/with_replies" if with_replies else ""
    for rnd in range(2):  # 偶发 503/429（实例账号池限流）靠二轮重试兜（实盘 2026-12-06）
        if rnd:
            time.sleep(3)  # 429 背靠背立即重试无效（实盘 12-06 16:05、12-07 15:05）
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
        if not (meta and meta.get("text")):
            meta = fetch_tweet_meta_fx(r["id"], proxy)  # 实盘 12-12：syndication 连超两次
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


# ── FXTwitter Channel ──────────────────────────────────────────────
# fxtwitter（FxEmbed，MIT 开源，api.fxtwitter.com）：服务端以自有账号池免登录读 X 的
# JSON 网关。公共实例上游抖动大（实盘 2026-12-12：200/500/404/断连交替），不任主通道，
# 定位两条：Nitter 全灭轮的降级时间线；syndication 单条失败时的第二补全源。

FX_BASE = "https://api.fxtwitter.com"
FX_TIMEOUT = 20


def _fx_get_json(url: str, proxy: Optional[str], timeout: int) -> Optional[dict]:
    body = _rss_get(url, proxy, timeout=timeout, tag="FX")
    try:
        return json.loads(body) if body else None
    except ValueError:
        return None


def _fx_row(t: dict) -> Optional[dict]:
    """fxtwitter status 对象 → 行契约（与 parse_rss 输出同形，新→旧序由上游保证）。"""
    rid = str(t.get("id") or "")
    if not rid.isdigit():
        return None
    handle = ((t.get("author") or {}).get("screen_name") or "").lower()
    pub = ""
    try:  # created_timestamp（epoch 秒字符串）优先，created_at RFC1123 兜底
        pub = datetime.fromtimestamp(int(t["created_timestamp"]), timezone.utc).isoformat()
    except (KeyError, TypeError, ValueError, OSError, OverflowError):
        try:
            pub = email.utils.parsedate_to_datetime(t.get("created_at") or "").isoformat()
        except (TypeError, ValueError):
            pass
    return {"id": rid, "handle": handle, "text": t.get("text") or "",
            "link": t.get("url") or (f"https://x.com/{handle}/status/{rid}" if handle else ""),
            "pub_time": pub}


def fetch_fx_handle(handle: str, proxy: Optional[str] = None,
                    with_replies: bool = False) -> Optional[list[dict]]:
    """fxtwitter 时间线 /2/profile/{handle}/statuses，降级通道。

    空结果 / 非 200 / 网络失败判通道失败（与 fetch_rss_handle 语义一致）；
    轮内重试一次对冲上游账号池抖动（12-12 实测 500/404 间歇复现）。
    """
    url = f"{FX_BASE}/2/profile/{handle.lower()}/statuses"
    if with_replies:
        url += "?include_replies=1"
    for rnd in (1, 2):
        if rnd == 2:
            time.sleep(2)
        d = _fx_get_json(url, proxy, FX_TIMEOUT)
        if d and d.get("code") == 200:
            rows = [row for row in (_fx_row(t) for t in d.get("results", [])
                                    if t.get("type") == "status") if row]
            if rows:
                log(f"[FX] @{handle}{' 回复' if with_replies else ''}: {len(rows)} 条（fxtwitter 降级）")
                return rows
    return None


def fetch_tweet_meta_fx(tweet_id: str, proxy: Optional[str] = None) -> Optional[dict]:
    """fxtwitter 单条 /2/status/{id} → syndication 同款元数据键（in_reply_to_* 供父帖判定）。

    载荷键 v2 为 "status"、别名路由为 "tweet"（12-12 实抓两键并存），皆容。"""
    d = _fx_get_json(f"{FX_BASE}/2/status/{tweet_id}", proxy, 8) or {}
    t = d.get("status") or d.get("tweet") or {}
    if not t.get("text"):
        return None
    meta = {"text": t["text"]}
    try:
        meta["created_at"] = datetime.fromtimestamp(int(t["created_timestamp"]), timezone.utc).isoformat()
    except (KeyError, TypeError, ValueError, OSError, OverflowError):
        meta["created_at"] = ""
    if t.get("replying_to_status"):
        meta["in_reply_to_status_id_str"] = str(t["replying_to_status"])
        meta["in_reply_to_screen_name"] = (t.get("replying_to") or "").lower()
    return meta


# ── Channel Abstraction ────────────────────────────────────────────
# 通道 = 「fetch(handle, with_replies) → 行契约列表 | None」的鸭子类型；
# Monitor 按列表序依次问行（Nitter 主、FX 降级），新通道在此注册。


class NitterChannel:
    log_tag = "RSS"

    def __init__(self, instances: list[str], proxy: Optional[str]):
        self.instances = instances
        self.proxy = proxy

    def fetch(self, handle: str, with_replies: bool = False) -> Optional[list[dict]]:
        return fetch_rss_handle(handle, self.instances, self.proxy, with_replies=with_replies)


class FxChannel:
    log_tag = "FX"

    def __init__(self, proxy: Optional[str]):
        self.proxy = proxy

    def fetch(self, handle: str, with_replies: bool = False) -> Optional[list[dict]]:
        return fetch_fx_handle(handle, self.proxy, with_replies=with_replies)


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
    proxy: Optional[str] = None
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
            proxy=_parse_proxy(cfg.get("rss", "proxy",
                                       fallback=cfg.get("chrome", "proxy", fallback=None))),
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
    """import 期仅控制台 Handler——测试进程 import 不得写生产 logs/（守护用例冻结）。"""
    logger = logging.getLogger("x-monitor")
    logger.setLevel(logging.DEBUG)
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(ch)
    return logger


def _attach_file_logging() -> None:
    """入口专用：挂载按日文件 Handler；失败回退纯 stderr。"""
    logger = logging.getLogger("x-monitor")
    _log_dir = os.path.join(_SCRIPT_DIR, "logs")
    os.makedirs(_log_dir, exist_ok=True)
    _log_file = os.path.join(_log_dir, datetime.now().strftime("%Y%m%d") + ".log")
    try:
        fh = logging.FileHandler(_log_file, encoding="utf-8")
    except OSError:
        logger.warning("[WARN] Could not create log file %s, falling back to stderr", _log_file)
        return
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
    logger.addHandler(fh)


log = _setup_logger().info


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
        # 通道优先级序：Nitter RSS 主，fxtwitter 降级（v5.1 双通道抽象）
        self.channels = [NitterChannel(config.rss_instances, config.proxy),
                         FxChannel(config.proxy)]

    async def run(self) -> None:
        log("=" * 50)
        log("🚀 X Monitor 启动 (RSS→FX 双通道)")

        start_time = time.time()
        all_results: list[AccountResult] = []
        account_statuses: list[FetchStatus] = []  # 告警判定：全 FAIL = 双通道死

        alpha_parents: Optional[dict] = None  # 懒构建的活跃 Alpha 父帖集合

        for handle in self.config.handles:
            account_result = await self._check_account(handle)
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
                            meta = fetch_tweet_meta_fx(r["selfId"], self.config.proxy)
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

        if account_statuses and all(s == FetchStatus.FAIL for s in account_statuses):
            now_ts = time.time()
            raw_last = self.cache.get("_alert_ts")
            try:
                last_ts = float(raw_last) if raw_last else None
            except (TypeError, ValueError):
                last_ts = None
            if last_ts and now_ts - last_ts < ALERT_SUPPRESS_SECONDS:
                log(f"[ALERT] 距上次告警 {(now_ts - last_ts) / 3600:.1f}h"
                    f"（<{ALERT_SUPPRESS_SECONDS // 3600}h 窗口），本次抑制")
            else:
                detail = (
                    "Nitter RSS 全部实例两轮轮换失败，fxtwitter 降级通道（含一次重试）亦未取到时间线，"
                    "本轮无任何数据。\n"
                    f"已试实例：{', '.join(self.config.rss_instances) or '(未配置)'}\n\n"
                    "处理指引：\n"
                    "1. 确认代理连通（经代理 curl https://{实例}/binancezh/rss 是否出条目）\n"
                    "2. 找新实例：https://status.d420.de 社区状态页，或 https://twiiit.com 自动跳转\n"
                    "3. 更新 config.ini `[rss] instances`（逗号分隔轮换）——下一轮即生效，无需重启")
                if self.notifier.send_alert("⚠️ X 抓取链路失效（RSS/FX 双通道全灭）", detail):
                    self.cache.update("_alert_ts", str(now_ts))
                    self.cache.save()

        if send_ok:
            self.cache.save()
            log(f"\n💾 Cache: {self.cache._data}")

        total_elapsed = time.time() - start_time
        log(f"\n✅ Done in {total_elapsed:.1f}s")

    async def _check_account(self, handle: str) -> AccountResult:
        log(f"\n{'='*50}")
        log(f"Checking @{handle}...")
        ch, rows = self._fetch_rows(handle)
        if rows is None:
            log(f"[FEED] @{handle}: RSS/FX 双通道均取行失败")
            return AccountResult(handle=handle, status=FetchStatus.FAIL)

        cached_id = self.cache.get(handle)
        if cached_id:
            new_rows = [r for r in rows if int(r["id"]) > int(cached_id)]
        else:
            new_rows = rows[: self.config.fetch_count]  # 首跑限窗，防历史刷屏
        log(f"   [DEDUP] @{handle}: feed={len(rows)}({ch.log_tag}), new={len(new_rows)}")
        tweets = hydrate_tweets(new_rows, self.config.proxy) if new_rows else []
        if tweets:
            _backup_tweets(handle, tweets)
        return AccountResult(handle=handle, tweets=tweets)

    def _fetch_rows(self, handle: str, with_replies: bool = False):
        """按通道序取行（RSS 主、FX 降级）。返回 (通道, 行)；全失败 (None, None)。

        通道返回 None 判该通道死（空列表视为成功但无行，保持 v5.0 健康空轮语义）；
        通道抛异常记日志后继续降级。
        """
        for ch in self.channels:
            try:
                rows = ch.fetch(handle, with_replies=with_replies)
            except Exception as e:
                log(f"[{ch.log_tag}] @{handle}: 异常 {e}")
                rows = None
            if rows is not None:
                return ch, rows
        return None, None

    async def _fetch_reply_rows(self, handle: str) -> "tuple[list[dict], FetchStatus]":
        """回复候选：with_replies feed（RSS 主、FX 降级；皆挂仅本轮跳过，不拖垮新帖链路）。"""
        _ch, rrows = self._fetch_rows(handle, with_replies=True)
        if rrows is None:
            log(f"[REPLIES] @{handle} 回复：RSS/FX 均不可用，本轮跳过")
            return [], FetchStatus.FAIL
        return [{"selfId": r["id"], "selfHandle": r["handle"] or handle,
                 "selfLink": r["link"], "text": r["text"], "pubTime": r["pub_time"]}
                for r in rrows], FetchStatus.OK


# ── Entry Point ─────────────────────────────────────────────────────


if __name__ == "__main__":
    _attach_file_logging()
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
