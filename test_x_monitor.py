"""Tests for x_monitor_nodriver.py configuration and browser args."""

import configparser
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from typing import Optional

# Ensure the script directory is on the path
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPT_DIR)

from x_monitor_nodriver import (
    _parse_proxy,
    BrowserSession,
    Config,
    classify_alpha,
    AlphaCategory,
    ALPHA_BANNER,
    AccountResult,
    Tweet,
    FeishuNotifier,
)


def _md_contents(card):
    """卡片全部可见文本（div lark_md、折叠面板标题及面板内 markdown），共用。"""
    out = []

    def walk(elements):
        for el in elements:
            if el.get("tag") == "div":
                out.append(el.get("text", {}).get("content", ""))
            elif el.get("tag") == "markdown":
                out.append(el.get("content", ""))
            elif el.get("tag") == "collapsible_panel":
                out.append(el.get("header", {}).get("title", {}).get("content", ""))
                walk(el.get("elements", []))

    walk(_root_el(card))
    return out


def _root_el(card):
    """卡片根 elements（兼容 1.0 顶层 elements 与 2.0 body.elements）。"""
    return card.get("body", {}).get("elements", card.get("elements", []))


# ── _parse_proxy ────────────────────────────────────────────────────


class TestParseProxy:
    def test_none_returns_none(self):
        """None input should return None (no proxy)."""
        assert _parse_proxy(None) is None

    def test_empty_string_returns_none(self):
        """Empty string should return None."""
        assert _parse_proxy("") is None

    def test_false_string_returns_none(self):
        """"false" should return None (proxy disabled)."""
        assert _parse_proxy("false") is None

    def test_false_uppercase_returns_none(self):
        """"FALSE" should return None (case insensitive)."""
        assert _parse_proxy("FALSE") is None

    def test_false_mixed_case_returns_none(self):
        """"False" should return None (case insensitive)."""
        assert _parse_proxy("False") is None

    def test_proxy_url_returns_url(self):
        """A valid proxy URL should be returned as-is."""
        url = "http://127.0.0.1:20171"
        assert _parse_proxy(url) == url

    def test_proxy_url_strips_whitespace(self):
        """Whitespace around the proxy URL should be stripped."""
        assert _parse_proxy("  http://proxy:8080  ") == "http://proxy:8080"


# ── Config [chrome] section ─────────────────────────────────────────


class TestConfigChromeSection:
    def _write_ini(self, content: str) -> str:
        """Write content to a temp ini file and return its path."""
        tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".ini", delete=False, encoding="utf-8")
        tmp.write(content)
        tmp.close()
        return tmp.name

    def test_loads_proxy_and_user_data_dir(self):
        """[chrome] section should populate proxy and user_data_dir."""
        ini_path = self._write_ini(
            "[chrome]\n"
            "proxy = http://my-proxy:8888\n"
            "user_data_dir = /tmp/custom-chrome\n"
            "[feishu]\n"
            "app_id = \napp_secret = \nchat_id = \n"
            "[monitor]\n"
            "handles = test\n"
        )
        try:
            config = Config.load(ini_path)
            assert config.proxy == "http://my-proxy:8888"
            assert config.user_data_dir == "/tmp/custom-chrome"
        finally:
            os.unlink(ini_path)

    def test_proxy_false_disables_proxy(self):
        """proxy = false should result in proxy=None."""
        ini_path = self._write_ini(
            "[chrome]\n"
            "proxy = false\n"
            "user_data_dir = /tmp/xmonitor-chrome\n"
            "[feishu]\n"
            "app_id = \napp_secret = \nchat_id = \n"
            "[monitor]\n"
            "handles = test\n"
        )
        try:
            config = Config.load(ini_path)
            assert config.proxy is None
        finally:
            os.unlink(ini_path)

    def test_missing_chrome_section_uses_defaults(self):
        """No [chrome] section should use default values."""
        ini_path = self._write_ini(
            "[feishu]\n"
            "app_id = \napp_secret = \nchat_id = \n"
            "[monitor]\n"
            "handles = test\n"
        )
        try:
            config = Config.load(ini_path)
            assert config.proxy is None
            assert config.user_data_dir == "/tmp/xmonitor-chrome"
        finally:
            os.unlink(ini_path)


# ── classify_alpha ───────────────────────────────────────────────────


class TestClassifyAlpha:
    def test_pre_tge_chinese(self):
        # 实盘 2115345515898675233 @binancezh（Pre-TGE Prime Sale，含「Alpha 积分」字样也须归 PreTGE）
        assert classify_alpha(
            "预告预告！#币安钱包 Prime Sale Pre-TGE 来了 - 上线 @predictdotfun (PREDICT)！"
            "认购资格：符合资格的用户须使用币安 Alpha 积分参与"
        ) is AlphaCategory.PRE_TGE

    def test_pre_tge_english(self):
        # 实盘 2115345773865181458 @BinanceWallet
        assert classify_alpha(
            "Join the Pre-TGE Prime Sale Edition on #BinanceWallet with @predictdotfun (PREDICT). "
            "Eligible users need Binance Alpha Points to participate"
        ) is AlphaCategory.PRE_TGE

    def test_pre_tge_variant_without_hyphen(self):
        assert classify_alpha("Get in early: PreTGE round opens tomorrow.") is AlphaCategory.PRE_TGE

    def test_tge_chinese(self):
        # 实盘 2120781341243650266 @binancezh（PREDICT TGE 活动通知）
        assert classify_alpha(
            ".@predictdotfun（PREDICT）TGE 活动将于 2026 年 11 月 18 日 17:00（UTC+8）开始。"
            "已成功领取 Prime Sale Key 的用户，届时可前往币安 Alpha 账户查看 PREDICT 代币余额并进行交易。"
        ) is AlphaCategory.TGE

    def test_tge_english(self):
        # 实盘 2120781504465014809 @BinanceWallet
        assert classify_alpha(
            "The @predictdotfun (PREDICT) TGE event will resume at 9:00 AM (UTC) on November 18, 2026. "
            "Users who have claimed Prime Sale Keys can check their balance and start trading "
            "PREDICT tokens on Binance Alpha as soon as the token goes live."
        ) is AlphaCategory.TGE

    def test_tge_anchor_only(self):
        # 仅「TGE」字样、无 pre-tge 前缀，也应归入 TGE 活动
        assert classify_alpha("The TGE is scheduled for next Tuesday, stay tuned.") is AlphaCategory.TGE

    def test_tge_with_airdrop_context_not_misrouted(self):
        # 含 airdrop/积分等蹭词时仍须归 TGE（防止被空投类抢走）
        assert classify_alpha("TGE 活动开始，届时可领取币安 Alpha 空投并交易") is AlphaCategory.TGE

    def test_non_incentive_returns_none(self):
        """A general news post should not be classified."""
        assert classify_alpha("币安发布 8 月季度报告，业绩创新高。") is None

    def test_listing_english(self):
        assert classify_alpha("Binance Alpha will be the first platform to feature Teller (DEBIT) on August 26.") is AlphaCategory.LISTING

    def test_listing_chinese(self):
        assert classify_alpha("币安 Alpha 将在 8 月 25 日成为首个上线 TermMax（TMX）的平台！") is AlphaCategory.LISTING

    def test_box(self):
        assert classify_alpha("The Binance Alpha Box is now live!") is AlphaCategory.ALPHA_BOX

    def test_box_chinese(self):
        assert classify_alpha("本次活动采用升级版的“Alpha 盲盒”模式") is AlphaCategory.ALPHA_BOX

    def test_box_chinese_without_alpha_not_matched(self):
        # referral 活动文案蹭「盲盒」一词（无 Alpha 上下文）不应误报
        assert classify_alpha("完成任务即可解锁，更多惊喜盲盒等你开") is None

    def test_airdrop_reminder_english(self):
        assert classify_alpha("Please get ready to claim the Binance Alpha airdrop and trade today") is AlphaCategory.AIRDROP_REMINDER

    def test_airdrop_reminder_chinese(self):
        assert classify_alpha("请大家准备今天 19:00（UTC+8）领取币安 Alpha 空投并交易！") is AlphaCategory.AIRDROP_REMINDER

    def test_airdrop_wave(self):
        assert classify_alpha("Binance Alpha's third wave of ChainOpera AI (COAI) airdrop rewards are here!") is AlphaCategory.AIRDROP_WAVE

    def test_booster(self):
        assert classify_alpha("The Phase 3 & 4 Sentio Booster Campaign rewards are now available to claim!") is AlphaCategory.BOOSTER

    def test_points_redemption(self):
        assert classify_alpha("The first Binance Alpha Points Redemption Event is now live!") is AlphaCategory.POINTS_REDEMPTION

    def test_marker_is_prominent(self):
        """ALPHA 横幅须为大字号(标题) + 着色 + 含 ALPHA 字样。"""
        assert "ALPHA" in ALPHA_BANNER
        assert "font color" in ALPHA_BANNER      # 颜色
        assert ALPHA_BANNER.startswith("#")       # 标题级大字号(且加粗)


# ── 卡片构建 ────────────────────────────────────────────────────────


class TestBuildNewTweetsCard:
    def _tweet(self, text):
        return Tweet(id="1", text=text, link="https://x.com/binancezh/status/1", pub_time="2026-08-26T07:14:57.000Z")

    def test_has_alpha_top_banner_and_red_header(self):
        results = [AccountResult(handle="binancezh", tweets=[self._tweet("币安 Alpha 将成为首个上线 X 的平台！")])]
        card = FeishuNotifier._build_new_tweets_card(results, "2026-08-26 15:00")
        assert card["header"]["template"] == "red"
        # 标题含 ALPHA，通知预览可直接分辨
        assert "ALPHA" in card["header"]["title"]["content"]
        # 首个可见文本是常显的总横幅（摘要区在总面板外，收起明细后仍可见）
        assert ALPHA_BANNER in _md_contents(card)[0]
        # 总横幅在卡片内（现位于总面板中），命中推文区块顶部也含横幅
        assert any(ALPHA_BANNER in c for c in _md_contents(card))
        assert any(ALPHA_BANNER in c and "上线" in c for c in _md_contents(card))

    def test_no_alpha_no_banner_blue_header(self):
        results = [AccountResult(handle="binancezh", tweets=[self._tweet("币安发布季度报告，业绩创新高。")])]
        card = FeishuNotifier._build_new_tweets_card(results, "2026-08-26 15:00")
        assert card["header"]["template"] == "blue"
        assert "ALPHA" not in card["header"]["title"]["content"]
        assert all(ALPHA_BANNER not in c for c in _md_contents(card))

    def _panels(self, card):
        """推位子面板（收起态的那些，不含展开的总面板）。"""
        return [el for el in _root_el(card)[-1]["elements"]
                if el.get("tag") == "collapsible_panel" and el.get("expanded") is False]

    def test_master_panel_expanded_and_wraps_all(self):
        """总开子合：唯一顶层元素是初始展开的总面板，标题带条数与 ALPHA 标记。"""
        results = [AccountResult(handle="binancezh", tweets=[self._tweet("币安 Alpha 盲盒已上线！")])]
        card = FeishuNotifier._build_new_tweets_card(results, "2026-08-26 15:00")
        master = _root_el(card)[-1]  # 摘要区之后跟一个总面板
        assert master["tag"] == "collapsible_panel" and master["expanded"] is True
        assert master["header"]["position"] == "bottom"  # 读到底就地收起
        title = master["header"]["title"]["content"]
        assert "折叠全部" in title and "blue" in title  # 蓝字大字号
        assert "1 帖" in title

    def test_master_panel_title_counts_replies(self):
        rp = Reply(id="900", text="👉 链接", link="https://x.com/binancezh/status/900",
                   pub_time="2026-09-01T08:00:00.000Z", parent_id="100",
                   parent_link="https://x.com/binancezh/status/100",
                   parent_handle="binancezh", parent_text="原帖")
        results = [AccountResult(handle="binancezh", tweets=[], replies=[rp])]
        card = FeishuNotifier._build_new_tweets_card(results, "2026-09-08 21:00")
        title = _root_el(card)[-1]["header"]["title"]["content"]
        assert "1 回复" in title and "帖" not in title.split("·")[-1]  # 纯回复批次不显示帖数

    def test_each_tweet_wrapped_in_collapsed_panel(self):
        results = [AccountResult(handle="binancezh", tweets=[self._tweet("币安发布季度报告，业绩创新高。")])]
        card = FeishuNotifier._build_new_tweets_card(results, "2026-08-26 15:00")
        panels = self._panels(card)
        assert len(panels) == 1
        assert panels[0]["expanded"] is False
        assert "季度报告" in panels[0]["header"]["title"]["content"]
        body = panels[0]["elements"][0]["content"]
        assert "业绩创新高" in body and "x.com/binancezh/status/1" in body  # 全文+链接在面板内

    def test_panel_title_summary_truncated(self):
        long_text = "开" * 60
        results = [AccountResult(handle="binancezh", tweets=[self._tweet(long_text)])]
        card = FeishuNotifier._build_new_tweets_card(results, "2026-08-26 15:00")
        title = self._panels(card)[0]["header"]["title"]["content"]
        assert "开" * 30 + "…" in title and "开" * 31 not in title
        assert "开" * 60 in self._panels(card)[0]["elements"][0]["content"]  # 面板内全文

    def test_alpha_tweet_panel_title_marked(self):
        results = [AccountResult(handle="binancezh", tweets=[self._tweet("币安 Alpha 将成为首个上线 X 的平台！")])]
        card = FeishuNotifier._build_new_tweets_card(results, "2026-08-26 15:00")
        title = self._panels(card)[0]["header"]["title"]["content"]
        assert "ALPHA" in title  # 收起状态下也能分辨 Alpha

    def test_reply_panel_title_marks_alpha_thread(self):
        rp = Reply(id="900", text="👉 领取链接在此", link="https://x.com/binancezh/status/900",
                   pub_time="2026-09-01T08:00:00.000Z", parent_id="100",
                   parent_link="https://x.com/binancezh/status/100",
                   parent_handle="binancezh", parent_text="原帖正文")
        results = [AccountResult(handle="binancezh", tweets=[], replies=[rp])]
        card = FeishuNotifier._build_new_tweets_card(results, "2026-09-08 21:00")
        panels = self._panels(card)
        assert len(panels) == 1
        assert "Alpha 帖新回复" in panels[0]["header"]["title"]["content"]
        body = panels[0]["elements"][0]["content"]
        assert "领取链接在此" in body and "被回复的原帖" in body

    def test_mixed_only_matching_tweet_marked(self):
        results = [AccountResult(handle="binancezh", tweets=[
            self._tweet("币安 Alpha 盲盒已上线！"),
            self._tweet("普通资讯，无关激励。"),
        ])]
        card = FeishuNotifier._build_new_tweets_card(results, "2026-08-26 15:00")
        contents = _md_contents(card)
        marked = [c for c in contents if "盲盒" in c or "普通资讯" in c]
        assert len([c for c in marked if ALPHA_BANNER in c]) == 1  # 只有盲盒那条


# ── find_alpha_parents ──────────────────────────────────────────────

from x_monitor_nodriver import ALPHA_REPLY_WINDOW_DAYS, find_alpha_parents


class TestFindAlphaParents:
    ALPHA_TEXT = "币安 Alpha 将在 8 月 26 日成为首个上线 Teller（DEBIT）的平台！"
    PLAIN_TEXT = "币安发布季度报告，业绩创新高。"

    def _mk(self, tmp_path, tid, handle, text, pub_dt):
        data = {"id": tid, "handle": handle, "text": text,
                "link": f"https://x.com/{handle}/status/{tid}",
                "pubTime": pub_dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")}
        (tmp_path / f"{tid}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_only_alpha_within_window_selected(self, tmp_path):
        now = datetime.now(timezone.utc)
        self._mk(tmp_path, "100", "binancezh", self.ALPHA_TEXT, now - timedelta(days=1))
        self._mk(tmp_path, "101", "binancezh", self.PLAIN_TEXT, now - timedelta(days=1))
        self._mk(tmp_path, "102", "binancezh", self.ALPHA_TEXT, now - timedelta(days=8))
        parents = find_alpha_parents(str(tmp_path), now)
        assert set(parents.keys()) == {"100"}
        assert parents["100"]["handle"] == "binancezh"
        assert parents["100"]["text"] == self.ALPHA_TEXT  # 原帖正文随集合带出，供卡片引用

    def test_window_boundary(self, tmp_path):
        now = datetime.now(timezone.utc)
        self._mk(tmp_path, "200", "binancezh", self.ALPHA_TEXT,
                 now - timedelta(days=ALPHA_REPLY_WINDOW_DAYS, minutes=1))
        self._mk(tmp_path, "201", "binancezh", self.ALPHA_TEXT,
                 now - timedelta(days=ALPHA_REPLY_WINDOW_DAYS - 0.01))
        parents = find_alpha_parents(str(tmp_path), now)
        assert "200" not in parents and "201" in parents

    def test_corrupt_and_foreign_files_tolerated(self, tmp_path):
        now = datetime.now(timezone.utc)
        (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
        (tmp_path / "note.txt").write_text("ignore", encoding="utf-8")
        self._mk(tmp_path, "300", "binancezh", self.ALPHA_TEXT, now)
        parents = find_alpha_parents(str(tmp_path), now)
        assert set(parents.keys()) == {"300"}

    def test_missing_dir_returns_empty(self, tmp_path):
        assert find_alpha_parents(str(tmp_path / "nope"), datetime.now(timezone.utc)) == {}

    def test_reply_backups_never_become_parents(self, tmp_path):
        """楼内回复的备份记录不得成为父帖（杜绝楼中楼第三层监控，code-review 修复）。"""
        now = datetime.now(timezone.utc)
        self._mk(tmp_path, "100", "binancezh", self.ALPHA_TEXT, now)
        data = {"id": "101", "handle": "binancezh", "text": self.ALPHA_TEXT,
                "link": "https://x.com/binancezh/status/101",
                "pubTime": now.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "parent_link": "https://x.com/binancezh/status/100"}
        (tmp_path / "101.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        parents = find_alpha_parents(str(tmp_path), now)
        assert set(parents.keys()) == {"100"}


# ── Reply 数据类与备份 ───────────────────────────────────────────────

from x_monitor_nodriver import Reply, _backup_tweets


class TestReplyModel:
    def _reply(self, tid="900"):
        return Reply(id=tid, text="👉 领取链接", link=f"https://x.com/binancezh/status/{tid}",
                     pub_time="2026-09-01T08:00:00.000Z",
                     parent_id="100", parent_link="https://x.com/binancezh/status/100")

    def test_reply_is_tweet_and_carries_parent(self):
        r = self._reply()
        assert isinstance(r, Tweet)
        assert r.id_numeric == 900 and r.parent_id == "100"

    def test_account_result_replies_default_empty(self):
        a = AccountResult(handle="binancezh", tweets=[])
        assert a.replies == []

    def test_backup_writes_parent_link_for_replies(self, tmp_path, monkeypatch):
        monkeypatch.setattr("x_monitor_nodriver._SCRIPT_DIR", str(tmp_path))
        _backup_tweets("binancezh", [self._reply()])
        saved = json.loads((tmp_path / "backup" / "900.json").read_text(encoding="utf-8"))
        assert saved["parent_link"] == "https://x.com/binancezh/status/100"

    def test_backup_unchanged_for_plain_tweets(self, tmp_path, monkeypatch):
        monkeypatch.setattr("x_monitor_nodriver._SCRIPT_DIR", str(tmp_path))
        _backup_tweets("binancezh", [Tweet(id="901", text="hi", link="l", pub_time="")])
        saved = json.loads((tmp_path / "backup" / "901.json").read_text(encoding="utf-8"))
        assert "parent_link" not in saved


# ── select_new_replies ───────────────────────────────────────────────

from x_monitor_nodriver import select_new_replies


class TestSelectNewReplies:
    P = {"100": {"handle": "binancezh", "text": "币安 Alpha 上线 TMRW，空投等你领"}}
    # 父帖信息来自 syndication 接口（DOM 对自回复不渲染父帖，实测）
    M = {"200": {"in_reply_to_status_id_str": "100", "in_reply_to_screen_name": "binancezh"}}

    def _row(self, **kw):
        base = {"selfLink": "https://x.com/binancezh/status/200", "selfHandle": "binancezh",
                "selfId": "200", "text": "👉 补充链接", "pubTime": "2026-09-01T08:00:00.000Z"}
        base.update(kw)
        return base

    def test_self_reply_to_alpha_parent_selected(self):
        out = select_new_replies([self._row()], "binancezh", self.P, watermark=100, metas=self.M)
        assert [r.id for r in out] == ["200"]
        assert out[0].parent_id == "100"
        assert out[0].parent_link == "https://x.com/binancezh/status/100"
        assert out[0].parent_text == "币安 Alpha 上线 TMRW，空投等你领"

    def test_foreign_author_filtered(self):
        # 搜索页结果混入他人推文（selfHandle != handle）
        out = select_new_replies([self._row(selfHandle="SomeUser", selfId="201")],
                                 "binancezh", self.P, 100, self.M)
        assert out == []

    def test_cross_account_reply_selected(self):
        # 范围修订（2026-09-08）：A 回 B 的 Alpha 帖也要推；
        # 父帖链接必须指向父帖作者（P 里 100 的作者是 binancezh）
        row = self._row(selfHandle="binancewallet",
                        selfLink="https://x.com/binancewallet/status/200")
        m = {"200": {"in_reply_to_status_id_str": "100", "in_reply_to_screen_name": "binancezh"}}
        out = select_new_replies([row], "binancewallet", self.P, None, m)
        assert [r.id for r in out] == ["200"]
        assert out[0].parent_handle == "binancezh"
        assert out[0].parent_link == "https://x.com/binancezh/status/100"

    def test_non_alpha_parent_filtered(self):
        m = {"200": {"in_reply_to_status_id_str": "999", "in_reply_to_screen_name": "binancezh"}}
        out = select_new_replies([self._row()], "binancezh", self.P, 100, m)
        assert out == []

    def test_missing_meta_skipped(self):
        out = select_new_replies([self._row()], "binancezh", self.P, None, {})
        assert out == []

    def test_watermark_dedup_and_none_means_all(self):
        rows = [self._row(selfId="200"), self._row(selfId="300")]
        m = dict(self.M, **{"300": {"in_reply_to_status_id_str": "100", "in_reply_to_screen_name": "binancezh"}})
        assert [r.id for r in select_new_replies(rows, "binancezh", self.P, 200, m)] == ["300"]
        assert len(select_new_replies(rows, "binancezh", self.P, None, m)) == 2

    def test_duplicate_selfid_dropped_and_sorted(self):
        rows = [self._row(selfId="300"), self._row(selfId="300"), self._row(selfId="200")]
        m = {"200": {"in_reply_to_status_id_str": "100", "in_reply_to_screen_name": "binancezh"},
             "300": {"in_reply_to_status_id_str": "100", "in_reply_to_screen_name": "binancezh"}}
        out = select_new_replies(rows, "binancezh", self.P, None, m)
        assert [r.id for r in out] == ["200", "300"]

    def test_missing_selfid_tolerated(self):
        out = select_new_replies([self._row(selfId="", selfLink="")], "binancezh", self.P, None, self.M)
        assert out == []


# ── syndication 接口封装 ─────────────────────────────────────────────

import re as _re
from x_monitor_nodriver import _syndication_token, fetch_tweet_meta


class TestSyndication:
    def test_token_format_matches_js_rule(self):
        """token = ((id/1e15)*Math.PI).toString(36) 去掉 0 和点。"""
        t = _syndication_token(2095814403870564760)
        assert t and _re.fullmatch(r"[1-9a-z]+", t)  # 小写字母数字且无 0（被剥掉）
        # 确定性
        assert t == _syndication_token(2095814403870564760)

    def test_fetch_tweet_meta_parses_json(self, monkeypatch):
        payload = json.dumps({"in_reply_to_status_id_str": "100",
                              "in_reply_to_screen_name": "binancezh"}).encode()

        class FakeResp:
            def read(self_inner): return payload
            def __enter__(self_inner): return self_inner
            def __exit__(self_inner, *a): return False

        class FakeOpener:
            def open(self_inner, req, timeout=None): return FakeResp()

        monkeypatch.setattr("urllib.request.build_opener", lambda *h: FakeOpener())
        meta = fetch_tweet_meta("200", None)
        assert meta["in_reply_to_status_id_str"] == "100"

    def test_fetch_tweet_meta_error_returns_none(self, monkeypatch):
        def boom(*h):
            raise OSError("net down")
        monkeypatch.setattr("urllib.request.build_opener", boom)
        assert fetch_tweet_meta("200", None) is None


# ── 卡片渲染：回复区块 ───────────────────────────────────────────────

class TestCardWithReplies:
    def _reply(self, parent_text="币安 Alpha 上线 TMRW，空投等你领"):
        return Reply(id="900", text="👉 领取链接在此", link="https://x.com/binancezh/status/900",
                     pub_time="2026-09-01T08:00:00.000Z",
                     parent_id="100", parent_link="https://x.com/binancezh/status/100",
                     parent_handle="binancezh", parent_text=parent_text)

    def test_replies_alone_still_marked_alpha_with_parent_link(self):
        results = [AccountResult(handle="binancezh", tweets=[], replies=[self._reply()])]
        card = FeishuNotifier._build_new_tweets_card(results, "2026-09-08 21:00")
        contents = "\n".join(_md_contents(card))
        assert card["header"]["template"] == "red"
        assert "ALPHA" in card["header"]["title"]["content"]
        assert "Alpha 帖新回复" in contents
        assert "https://x.com/binancezh/status/100" in contents   # 原帖链接
        assert "Alpha 楼内回复" in contents                        # 计数行

    def test_card_quotes_parent_text(self):
        results = [AccountResult(handle="binancezh", tweets=[], replies=[self._reply()])]
        card = FeishuNotifier._build_new_tweets_card(results, "2026-09-08 21:00")
        contents = "\n".join(_md_contents(card))
        assert "被回复的原帖" in contents
        assert "币安 Alpha 上线 TMRW，空投等你领" in contents

    def test_parent_quote_flattened_and_truncated(self):
        long_text = "第一段\n第二段\n" + "啊" * 200
        results = [AccountResult(handle="binancezh", tweets=[],
                                 replies=[self._reply(parent_text=long_text)])]
        card = FeishuNotifier._build_new_tweets_card(results, "2026-09-08 21:00")
        contents = "\n".join(_md_contents(card))
        assert "第一段 第二段 " + "啊" * 132 + "…" in contents   # 压平 + 截断 140（140-8 前缀=132 个「啊」）
        assert "啊" * 141 not in contents

    def test_no_quote_line_when_parent_text_missing(self):
        results = [AccountResult(handle="binancezh", tweets=[],
                                 replies=[self._reply(parent_text="")])]
        card = FeishuNotifier._build_new_tweets_card(results, "2026-09-08 21:00")
        contents = "\n".join(_md_contents(card))
        assert "被回复的原帖" not in contents
        assert "Alpha 帖新回复" in contents  # 回复条目本身不受影响

    def test_normal_push_unchanged_when_no_replies(self):
        results = [AccountResult(handle="binancezh",
                                 tweets=[Tweet(id="1", text="普通资讯", link="l", pub_time="")])]
        card = FeishuNotifier._build_new_tweets_card(results, "2026-09-08 21:00")
        contents = "\n".join(_md_contents(card))
        assert "Alpha 帖新回复" not in contents
        assert "Alpha 楼内回复" not in contents


# ── Monitor 回复接线（异步假件） ─────────────────────────────────────

import asyncio
from types import SimpleNamespace
from x_monitor_nodriver import Cache, FetchStatus, Monitor, BrowserSession, FetchResult


def _async(value):
    async def _coro(*a, **kw):
        return value
    return _coro


class TestMonitorReplyWiring:
    def _run(self, tmp_path, monkeypatch, *, cache_data, reply_rows, meta_parent="100"):
        config = SimpleNamespace(handles=["binancezh"], max_retries=0, retry_delay=0,
                                 fetch_count=3, proxy=None)
        cache = Cache(str(tmp_path / "cache.json"))
        cache._data = dict(cache_data)
        sent = []
        notifier = FeishuNotifier("id", "secret", "chat")
        notifier._post = lambda msg_type, content: sent.append(content) or True

        monkeypatch.setattr(BrowserSession, "fetch_tweets",
                            classmethod(_async(FetchResult(tweets=[], status=FetchStatus.OK))))
        monkeypatch.setattr(BrowserSession, "fetch_replies",
                            classmethod(_async((reply_rows, FetchStatus.OK))))
        monkeypatch.setattr("x_monitor_nodriver.find_alpha_parents",
                            lambda backup_dir, now: {"100": {"handle": "binancezh", "text": "Alpha 主推文"}})
        monkeypatch.setattr("x_monitor_nodriver._backup_tweets", lambda handle, items: None)
        monkeypatch.setattr("x_monitor_nodriver.fetch_tweet_meta",
                            lambda tid, proxy: {"in_reply_to_status_id_str": meta_parent,
                                                "in_reply_to_screen_name": "binancezh"})
        asyncio.run(Monitor(config, cache, notifier).run())
        return cache, sent

    def _reply_row(self, sid="200"):
        return {"selfLink": f"https://x.com/binancezh/status/{sid}", "selfHandle": "binancezh",
                "selfId": sid, "text": "👉 补充链接", "pubTime": "2026-09-01T08:00:00.000Z"}

    def test_first_run_pushes_matching_replies(self, tmp_path, monkeypatch):
        # 无水位时不静默种子：父帖过滤已压制历史噪音，命中即推（设计变更，见 spec §5）
        cache, sent = self._run(tmp_path, monkeypatch, cache_data={}, reply_rows=[self._reply_row()])
        assert cache.get("binancezh:replies") == "200"
        assert len(sent) == 1
        card = json.loads(sent[0])
        contents = "\n".join(_md_contents(card))
        assert "Alpha 帖新回复" in contents

    def test_new_reply_above_watermark_pushed_and_watermark_moved(self, tmp_path, monkeypatch):
        cache, sent = self._run(tmp_path, monkeypatch,
                                cache_data={"binancezh:replies": "150"}, reply_rows=[self._reply_row("200")])
        assert len(sent) == 1
        # _send_card 的 JSON 序列化会转义非 ASCII，先解析再断言
        card = json.loads(sent[0])
        contents = "\n".join(_md_contents(card))
        assert "Alpha 帖新回复" in contents
        assert card["header"]["template"] == "red"
        assert cache.get("binancezh:replies") == "200"

    def test_reply_below_watermark_silent(self, tmp_path, monkeypatch):
        cache, sent = self._run(tmp_path, monkeypatch,
                                cache_data={"binancezh:replies": "250"}, reply_rows=[self._reply_row("200")])
        assert sent == [] and cache.get("binancezh:replies") == "250"

    def test_cap_keeps_oldest_for_retry(self, tmp_path, monkeypatch):
        """命中超上限：推最新 5 条，水位停在已推首条之前——丢弃的最旧 2 条下轮重试（修复永久吞帖）。"""
        rows = [self._reply_row(str(201 + i)) for i in range(7)]  # 201..207，parent=100
        cache, sent = self._run(tmp_path, monkeypatch,
                                cache_data={"binancezh:replies": "150"}, reply_rows=rows)
        assert len(sent) == 1
        card = json.loads(sent[0])
        contents = "\n".join(_md_contents(card))
        assert "status/207" in contents and "status/201" not in contents  # 推了最新 5 条(203-207)
        # 水位 ≤ 202（203-1）：201、202 下轮仍会被选
        assert int(cache.get("binancezh:replies")) <= 202

    def test_reply_expired_after_tweets_still_sends_tweets(self, tmp_path, monkeypatch):
        """回复阶段 EXPIRED break 时，本账号已抓新帖必须照常入卡发送（修复水位吞帖）。"""
        # wallet 在前：先入账新帖，再到 zh 的回复阶段触发 EXPIRED break
        config = SimpleNamespace(handles=["binancewallet", "binancezh"], max_retries=0,
                                 retry_delay=0, fetch_count=3, proxy=None)
        cache = Cache(str(tmp_path / "cache.json")); cache._data = {"binancezh:replies": "10"}
        sent = []
        notifier = FeishuNotifier("id", "secret", "chat")
        notifier._post = lambda msg_type, content: sent.append((msg_type, content)) or True

        async def fake_tweets(cls, handle, config):
            if handle == "binancewallet":
                return FetchResult(tweets=[Tweet(id="500", text="新帖", link=f"https://x.com/binancewallet/status/500", pub_time="")])
            return FetchResult(tweets=[])
        async def fake_replies(cls, handle, config):
            return [], FetchStatus.EXPIRED
        monkeypatch.setattr(BrowserSession, "fetch_tweets", classmethod(fake_tweets))
        monkeypatch.setattr(BrowserSession, "fetch_replies", classmethod(fake_replies))
        monkeypatch.setattr("x_monitor_nodriver.find_alpha_parents",
                            lambda d, now: {"100": {"handle": "binancezh", "text": "Alpha 主推文"}})
        asyncio.run(Monitor(config, cache, notifier).run())
        # wallet 的 tweet 卡片已发（interactive），且发了过期提醒
        assert any(m == "interactive" and "status/500" in c for m, c in sent)
        assert any(m == "interactive" and "Cookie" in json.loads(c)["header"]["title"]["content"]
                   for m, c in sent)

    def test_resolved_nonmatching_candidate_advances_watermark(self, tmp_path, monkeypatch):
        # 候选已查过 meta 但不是 Alpha 父帖 → 不推送，但水位前移（避免下轮重复查询）
        cache, sent = self._run(tmp_path, monkeypatch,
                                cache_data={"binancezh:replies": "150"},
                                reply_rows=[self._reply_row("200")], meta_parent="999")
        assert sent == [] and cache.get("binancezh:replies") == "200"


# ── 水位前缀推进纯函数 ───────────────────────────────────────────────

from x_monitor_nodriver import _resolved_watermark


class TestResolvedWatermark:
    def test_all_resolved(self):
        assert _resolved_watermark([201, 202, 203], {201, 202, 203}, 200) == 203

    def test_gap_stops_at_prefix(self):
        assert _resolved_watermark([201, 202, 203], {201, 203}, 200) == 201

    def test_head_unresolved_no_advance(self):
        assert _resolved_watermark([201, 202], {202}, 200) == 200

    def test_empty(self):
        assert _resolved_watermark([], set(), 200) == 200


class TestTweetExtractJsPinFilter:
    """置顶过滤守护。2026-10-14 实盘：X 移除 UserPin/tweetWithIntentHeader，
    「已置顶」改由 socialContext 承载，旧过滤整体失效致置顶帖抢占抓取窗口。"""

    def test_skips_social_context_pin(self):
        js = BrowserSession.TWEET_EXTRACT_JS
        assert "socialContext" in js
        assert "置顶" in js
        assert "Pinned" in js

    def test_keeps_legacy_pin_selectors(self):
        # 保留旧标记检测作为回退（X 可能改回或双语环境差异）
        js = BrowserSession.TWEET_EXTRACT_JS
        assert "UserPin" in js
        assert "tweetWithIntentHeader" in js


# ── Nitter RSS 抓取（v4.14）──────────────────────────────────────────

from x_monitor_nodriver import parse_rss, fetch_rss_handle, hydrate_tweets

RSS_FIXTURE = '''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel>
  <title>币安Binance华语 (@binancezh) | Nitter</title>
  <item>
    <title>请大家准备今天下午 18:00（UTC+8）领取币安 Alpha 空投并交易！</title>
    <dc:creator>@binancezh</dc:creator>
    <description><![CDATA[<p>请大家准备今天下午 18:00（UTC+8）领取币安 Alpha 空投并交易！</p><p>本次活动采用升级版的"Alpha 盲盒"模式，空投奖池包含多个项目的代币。</p>]]></description>
    <pubDate>Thu, 04 Dec 2026 07:46:13 GMT</pubDate>
    <guid isPermaLink="false">2128757752088699212</guid>
    <link>https://nitter.kareem.one/binancezh/status/2128757752088699212#m</link>
  </item>
  <item>
    <title>GM 翻过眼前的山，前方自有万丈光芒</title>
    <dc:creator>@binancezh</dc:creator>
    <description><![CDATA[<p>GM 翻过眼前的山，前方自有万丈光芒</p>]]></description>
    <pubDate>Wed, 03 Dec 2026 22:07:00 GMT</pubDate>
    <guid isPermaLink="false">2128655650532270539</guid>
    <link>https://nitter.kareem.one/binancezh/status/2128655650532270539#m</link>
  </item>
</channel></rss>'''


class TestParseRss:
    def test_extracts_rows_newest_first(self):
        rows = parse_rss(RSS_FIXTURE)
        assert [r["id"] for r in rows] == ["2128757752088699212", "2128655650532270539"]
        r0 = rows[0]
        assert r0["handle"] == "binancezh"
        assert r0["link"] == "https://x.com/binancezh/status/2128757752088699212"
        assert r0["pub_time"] == "2026-12-04T07:46:13+00:00"
        assert "盲盒" in r0["text"]  # 正文取 description 的 <p> 段拼接

    def test_text_falls_back_to_title_without_paragraphs(self):
        xml = RSS_FIXTURE.replace("<p>GM 翻过眼前的山，前方自有万丈光芒</p>", "无段落容器")
        rows = parse_rss(xml)
        assert rows[1]["text"].startswith("GM 翻过眼前的山")

    def test_invalid_xml_returns_empty(self):
        assert parse_rss("<rss>broken") == []

    def test_empty_channel_returns_empty(self):
        assert parse_rss("<rss><channel></channel></rss>") == []


class TestFetchRssHandle:
    def test_first_instance_success(self, monkeypatch):
        seen = []
        def fake_get(url, proxy, timeout=15):
            seen.append(url)
            return RSS_FIXTURE
        monkeypatch.setattr("x_monitor_nodriver._rss_get", fake_get)
        rows = fetch_rss_handle("binancezh", ["nitter.kareem.one"], proxy=None)
        assert rows is not None and len(rows) == 2
        assert seen == ["https://nitter.kareem.one/binancezh/rss"]

    def test_rotates_to_next_instance_on_failure(self, monkeypatch):
        def fake_get(url, proxy, timeout=15):
            if "dead.example" in url:
                return None
            return RSS_FIXTURE
        monkeypatch.setattr("x_monitor_nodriver._rss_get", fake_get)
        rows = fetch_rss_handle("binancezh", ["dead.example", "nitter.kareem.one"], proxy=None)
        assert rows is not None and len(rows) == 2

    def test_all_instances_fail_returns_none(self, monkeypatch):
        monkeypatch.setattr("x_monitor_nodriver._rss_get", lambda url, proxy, timeout=15: None)
        assert fetch_rss_handle("binancezh", ["a.example", "b.example"], proxy=None) is None

    def test_empty_feed_treated_as_instance_failure(self, monkeypatch):
        monkeypatch.setattr("x_monitor_nodriver._rss_get",
                            lambda url, proxy, timeout=15: "<rss><channel></channel></rss>")
        assert fetch_rss_handle("binancezh", ["a.example"], proxy=None) is None

    def test_with_replies_uses_replies_feed(self, monkeypatch):
        seen = []
        def fake_get(url, proxy, timeout=15):
            seen.append(url)
            return RSS_FIXTURE
        monkeypatch.setattr("x_monitor_nodriver._rss_get", fake_get)
        fetch_rss_handle("binancezh", ["nitter.kareem.one"], proxy=None, with_replies=True)
        assert seen == ["https://nitter.kareem.one/binancezh/with_replies/rss"]


class TestHydrateTweets:
    def test_syndication_text_wins(self, monkeypatch):
        monkeypatch.setattr("x_monitor_nodriver.fetch_tweet_meta",
                            lambda tid, proxy: {"text": "完整正文" * 10,
                                                "created_at": "2026-12-04T07:46:13.000Z"})
        row = {"id": "1", "handle": "h", "text": "截断", "link": "https://x.com/h/status/1",
               "pub_time": "x"}
        tweets = hydrate_tweets([row], proxy=None)
        assert tweets[0].text == "完整正文" * 10
        assert tweets[0].pub_time == "2026-12-04T07:46:13+00:00"

    def test_meta_failure_falls_back_to_rss_row(self, monkeypatch):
        monkeypatch.setattr("x_monitor_nodriver.fetch_tweet_meta", lambda tid, proxy: None)
        row = {"id": "7", "handle": "h", "text": "RSS 文本", "link": "https://x.com/h/status/7",
               "pub_time": "2026-12-04T07:46:13+00:00"}
        tweets = hydrate_tweets([row], proxy=None)
        assert tweets[0].text == "RSS 文本" and tweets[0].id == "7"


class TestConfigRss:
    def test_defaults_disabled_without_section(self, tmp_path):
        p = tmp_path / "config.ini"
        p.write_text("[feishu]\napp_id = x\n", encoding="utf-8")
        cfg = Config.load(str(p))
        assert cfg.rss_enabled is False and cfg.rss_instances == []

    def test_parses_rss_section(self, tmp_path):
        p = tmp_path / "config.ini"
        p.write_text("[feishu]\napp_id = x\n[rss]\nenabled = true\ninstances = a.example, b.example\n",
                     encoding="utf-8")
        cfg = Config.load(str(p))
        assert cfg.rss_enabled is True
        assert cfg.rss_instances == ["a.example", "b.example"]


class TestMonitorRssWiring:
    """RSS 优先 → 浏览器回退的接线，以及全链路失效告警。"""

    def _cfg(self, **kw):
        base = dict(handles=["binancezh"], max_retries=1, retry_delay=0,
                    fetch_count=3, proxy=None, rss_enabled=True,
                    rss_instances=["nitter.kareem.one"])
        base.update(kw)
        return SimpleNamespace(**base)

    def _mk(self, tmp_path, monkeypatch, cache_data, *, rows_by_kind=None,
            browser_tweets=None, browser_status=None):
        cache = Cache(str(tmp_path / "cache.json")); cache._data = dict(cache_data)
        sent = []
        notifier = FeishuNotifier("id", "secret", "chat")
        notifier._post = lambda mt, c: sent.append((mt, c)) or True

        def fake_rss(handle, instances, proxy=None, with_replies=False):
            if rows_by_kind is None:
                return None
            return rows_by_kind.get("replies" if with_replies else "timeline")
        monkeypatch.setattr("x_monitor_nodriver.fetch_rss_handle", fake_rss)
        monkeypatch.setattr("x_monitor_nodriver.find_alpha_parents",
                            lambda d, now: {"100": {"handle": "binancezh", "text": "Alpha 主推文"}})
        monkeypatch.setattr("x_monitor_nodriver._backup_tweets", lambda h, items: None)

        async def fake_fetch_tweets(cls, handle, config):
            if browser_tweets is None and browser_status in (None, FetchStatus.OK):
                return FetchResult(tweets=[], status=FetchStatus.OK)
            return FetchResult(tweets=browser_tweets or [], status=browser_status or FetchStatus.OK)
        monkeypatch.setattr(BrowserSession, "fetch_tweets", classmethod(fake_fetch_tweets))
        async def fake_fetch_replies(cls, handle, config):
            return [], FetchStatus.OK
        monkeypatch.setattr(BrowserSession, "fetch_replies", classmethod(fake_fetch_replies))
        monkeypatch.setattr("x_monitor_nodriver.fetch_tweet_meta",
                            lambda tid, proxy: {"in_reply_to_status_id_str": "100",
                                                "in_reply_to_screen_name": "binancezh",
                                                "text": "完整正文", "created_at": "2026-12-04T07:46:13.000Z"})
        return cache, sent, notifier

    def _row(self, sid):
        return {"id": str(sid), "handle": "binancezh", "text": f"帖子{sid}",
                "link": f"https://x.com/binancezh/status/{sid}",
                "pub_time": "2026-12-04T07:46:13+00:00"}

    def _run(self, tmp_path, monkeypatch, **kw):
        cfg = self._cfg(**kw.pop("cfg", {}))
        cache, sent, notifier = self._mk(tmp_path, monkeypatch, **kw)
        asyncio.run(Monitor(cfg, cache, notifier).run())
        return cache, sent

    def test_rss_success_skips_browser_entirely(self, tmp_path, monkeypatch):
        # 时间线 RSS 命中（500 > 水位 400）→ 不得触碰浏览器路径
        def boom(cls, handle, config):
            raise AssertionError("浏览器路径不应被调用")
        cache, sent, notifier = self._mk(tmp_path, monkeypatch, cache_data={"binancezh": "400"},
                                         rows_by_kind={"timeline": [self._row(500), self._row(300)]})
        monkeypatch.setattr(BrowserSession, "fetch_tweets", classmethod(boom))
        monkeypatch.setattr(BrowserSession, "fetch_replies", classmethod(boom))
        asyncio.run(Monitor(self._cfg(), cache, notifier).run())
        card = json.loads(sent[0][1])
        contents = "\n".join(_md_contents(card))
        assert "status/500" in contents and "status/300" not in contents
        assert cache.get("binancezh") == "500"

    def test_rss_no_new_is_healthy_silence(self, tmp_path, monkeypatch):
        def boom(cls, handle, config):
            raise AssertionError("RSS 成功即数据通道健康，不得回退浏览器")
        cache, sent, notifier = self._mk(tmp_path, monkeypatch, cache_data={"binancezh": "400"},
                                         rows_by_kind={"timeline": [self._row(400)]})
        monkeypatch.setattr(BrowserSession, "fetch_tweets", classmethod(boom))
        monkeypatch.setattr(BrowserSession, "fetch_replies", classmethod(boom))
        asyncio.run(Monitor(self._cfg(), cache, notifier).run())
        assert sent == [] and cache.get("binancezh") == "400"

    def test_rss_dead_falls_back_to_browser(self, tmp_path, monkeypatch):
        tw = Tweet(id="600", text="浏览器新帖", link="https://x.com/binancezh/status/600",
                   pub_time="2026-12-04T09:00:00+00:00")
        cache, sent = self._run(tmp_path, monkeypatch, cache_data={"binancezh": "400"},
                                rows_by_kind=None, browser_tweets=[tw])
        contents = "\n".join(_md_contents(json.loads(sent[0][1])))
        assert "浏览器新帖" in contents and cache.get("binancezh") == "600"

    def test_reply_rows_flow_from_rss_with_replies(self, tmp_path, monkeypatch):
        # 时间线全部低于水位（无新帖），with_replies 命中 Alpha 父帖 → 回复照常推送
        cache, sent = self._run(
            tmp_path, monkeypatch, cache_data={"binancezh": "400", "binancezh:replies": "150"},
            rows_by_kind={"timeline": [self._row(400)], "replies": [self._row(200)]})
        assert len(sent) == 1
        card = json.loads(sent[0][1])
        contents = "\n".join(_md_contents(card))
        assert "Alpha 帖新回复" in contents and "status/200" in contents
        assert cache.get("binancezh:replies") == "200"

    def test_both_channels_dead_sends_orange_alert(self, tmp_path, monkeypatch):
        cache, sent = self._run(tmp_path, monkeypatch, cache_data={"binancezh": "400"},
                                rows_by_kind=None,
                                browser_status=FetchStatus.FAIL)
        assert len(sent) == 1
        card = json.loads(sent[0][1])
        assert card["header"]["template"] == "orange"
        assert "链路" in card["header"]["title"]["content"]
        assert cache.get("binancezh") == "400"  # 无新帖水位不动

    def test_browser_ok_empty_no_alert(self, tmp_path, monkeypatch):
        # RSS 死 + 浏览器活但 0 帖（OK 态）→ 属正常静默，不告警
        cache, sent = self._run(tmp_path, monkeypatch, cache_data={"binancezh": "400"},
                                rows_by_kind=None, browser_status=FetchStatus.OK)
        assert sent == []

    def test_first_run_rss_limits_to_fetch_count(self, tmp_path, monkeypatch):
        rows = [self._row(3), self._row(2), self._row(1), self._row(0)]
        cache, sent, notifier = self._mk(tmp_path, monkeypatch, cache_data={},
                                         rows_by_kind={"timeline": rows})
        asyncio.run(Monitor(self._cfg(), cache, notifier).run())
        assert cache.get("binancezh") == "3"
        card = json.loads(sent[0][1])
        contents = "\n".join(_md_contents(card))
        assert "status/1" in contents and "status/0" not in contents  # 首跑限 fetch_count=3


class TestFetchRssTransientRetry:
    def test_second_round_recovers_transient_failure(self, monkeypatch):
        """实例偶发 503（账号池限流）：单轮全败后应再扫一轮，而非立即放弃。"""
        calls = {"n": 0}
        def fake_get(url, proxy, timeout=15):
            calls["n"] += 1
            return None if calls["n"] == 1 else RSS_FIXTURE
        monkeypatch.setattr("x_monitor_nodriver._rss_get", fake_get)
        rows = fetch_rss_handle("binancezh", ["nitter.kareem.one"], proxy=None)
        assert rows is not None and len(rows) == 2
        assert calls["n"] == 2

    def test_still_dead_after_two_rounds_returns_none(self, monkeypatch):
        monkeypatch.setattr("x_monitor_nodriver._rss_get", lambda url, proxy, timeout=15: None)
        assert fetch_rss_handle("binancezh", ["a.example", "b.example"], proxy=None) is None
