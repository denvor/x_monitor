# X-Monitor 产品方案

> 币安相关 X 账号推文监控与飞书推送

---

## 1. 产品概述

### 1.1 目标

实时监控币安（Binance）相关 X（Twitter）账号的新推文，发现新帖后通过飞书（Feishu）即时推送通知用户。

### 1.2 核心价值

- **时效性**：每 30 分钟检查一次（08:00-22:30），新帖 30 分钟内推送
- **低噪音**：基于推文 ID 去重，每条推文只推一次
- **自动化**：全自动运行，无需人工干预
- **Cookie 注入**：通过 CDP 注入 cookie 绕过 nodriver 检测，确保 X 正常认证
- **智能推送**：首次运行推送最近 3 条历史推文，后续只推送新增推文（最多 3 条）
- **Alpha 识别**：自动分类币安 Alpha 激励推文（TGE 活动 / Pre-TGE 认购 / 新币上线 / 盲盒 / 空投 / Booster / 积分兑换），推送卡片以红色大字号横幅与标题显著标注
- **楼内追踪**：自动监控 7 天内 Alpha 推文下监控账号的楼内回复（含自回复与跨号互回；公告链接常藏在楼内），命中即以 ALPHA 卡片提醒并附上被回复原帖正文
- **多渠道容错**（v4.14）：Nitter RSS 免登录优先（20 条窗口）→ 浏览器会话回退 → 双通道全灭发橙色告警卡

### 1.3 监控账号

| 账号 | 说明 |
|------|------|
| @binancezh | 币安中文官方账号 |
| @binancewallet | 币安钱包官方账号 |

### 1.4 运行周期

- **频率**：每 30 分钟
- **时段**：08:00 - 22:30（北京时间，每天）
- **触发方式**：Hermes Agent Cron 定时任务

---

## 2. 系统架构

```
┌─────────────┐     ┌──────────────┐     ┌──────────────┐     ┌──────────┐
│  Cron 调度器 │ ──▶ │  x-monitor   │ ──▶ │  nodriver    │ ──▶ │  x.com   │
│  (每30分钟)  │     │  主脚本      │     │  Chrome 自启  │     │  (X)     │
│  Hermes Agent│     │  (Python)    │     │  + Xvfb :99  │     │          │
└─────────────┘     └──────┬───────┘     └──────────────┘     └──────────┘
                           │
                   ┌──────────────┐     ┌──────────────┐     ┌──────────┐
                   │ cache.json   │     │ cookies.json │     │ backup/  │
                   │ (推文ID缓存)  │     │ (登录态注入)  │     │ (推文备份) │
                   └──────────────┘     └──────────────┘     └──────────┘
                   ┌──────────────┐
                   │ logs/        │
                   │ (按日日志)    │
                   └──────────────┘
```

### 2.1 消息投递机制

脚本通过 Feishu REST API 直接向飞书群聊发送**交互卡片**（interactive，JSON 2.0 结构）消息，包含 token 缓存机制。所有消息均为卡片格式。新帖卡片为**双层折叠「总开子合」**（需飞书 ≥ V7.9）：顶部 ALPHA 横幅与摘要计数行常显；明细收进初始展开的总面板（标题栏「📥 折叠全部」置于卡片底部，一键收起全部明细）；每条推文/回复再各收进默认收起的子面板，标题显示摘要与 🔴 ALPHA 标记，点开看全文与链接：

| 消息 | 卡片样式 |
|------|---------|
| 新推文（普通） | 蓝色标题「🔔 X 新帖提醒」 |
| 新推文（命中 Alpha 分类） | 红色标题「🔴 ALPHA｜X 新帖提醒」+ 正文顶部及命中推文区块的红色大字号 ALPHA 横幅 |
| Alpha 帖楼内新回复 | 并入上行卡片：账号发帖条目后附「🧵 Alpha 帖新回复」条目，回复下方引用被回复原帖正文（超长截断），带被回复原帖链接，计数行含「N 条 Alpha 楼内回复」 |
| Cookie 过期提醒 | 橙色标题「⚠️ X Cookie 已过期」 |

```
脚本 ──▶ Feishu API (tenant_access_token) ──▶ 飞书群聊（交互卡片）
```

### 2.2 与 v1 的架构差异

| 组件 | v1 (curl_cffi) | v2 (nodriver) |
|------|----------------|---------------|
| 请求方式 | HTTP POST + TLS 指纹伪装 | 接管已登录 Chrome 浏览器 |
| 登录态 | cookies.json 手动注入 | CDP 注入 cookie + 浏览器自管理 |
| 解析方式 | HTML 正则 + 嵌入式 JSON | JS evaluate + DOM query |
| Cloudflare | 可能触发拦截 | 不会（真实浏览器） |
| Cookie 文件 | 需要维护 cookies.json | 需要 cookies.json（首次打开页面时注入） |

---

## 3. 核心流程

### 3.1 完整流程图

```
开始
 │
 ▼
加载缓存 (cache.json) + 加载 cookies (cookies.json)
日志输出到 logs/YYYYMMDD.log
 │
 ▼
遍历监控账号列表 [binancezh, binancewallet]
 │
 ├─▶ RSS 优先（v4.14）：GET {nitter实例}/{handle}/rss 与 /with_replies/rss
 │     ├─ 命中 → 数值水位去重（20 条窗口）→ syndication 补全整正文 → 跳过浏览器
 │     └─ 实例全败 → 回退下述浏览器链路
 │
 ├─▶ 检测 9222 端口 + DISPLAY 环境变量
 │     │
 │     ├─ 端口不可用或 DISPLAY 未设 → 自动启动 Xvfb 虚拟显示器
 │     │
 │     ├─ nodriver 自动启动 Chrome（含代理 --proxy-server）
 │     │
 │     ├─ 未找到 x.com tab → 打开新页面 + CDP 注入 cookies
 │     │
 │     ├─ 导航至 x.com/{handle}
 │     │
 │     ├─ 等待推文元素出现（article / tweetText，30s）
 │     │
 │     ├─ 提取推文列表（JS evaluate）
 │     │   ├─ 跳过置顶推文（socialContext「已置顶」文案；旧版 UserPin/tweetWithIntentHeader 作回退）
 │     │   ├─ 取前 3 条普通推文
 │     │   ├─ 推文 ID（从 /status/ 提取）
 │     │   ├─ 推文内容
 │     │   ├─ 推文链接
 │     │   └─ 发布时间（<time datetime="...">）
 │     │
 │     └─ 已有 x.com tab → 复用，不重新注入 cookie
 │
 ├─▶ 重试机制（最多 3 次，间隔 3 秒）
 │
 ├─▶ 对比缓存 ID（数值比较）
 │   ├─ 首次运行 → 推送最近 3 条
 │   ├─ 有新推文 → 推送新增推文（最多 3 条）
 │   └─ 无新推文 → 跳过
 │
 ├─▶ Alpha 分类（classify_alpha）
 │   └─ 命中 → 卡片标题带 ALPHA + 红色横幅标注
 │
 ├─▶ Alpha 楼内回复监控（backup 中 7 天内 Alpha 帖 → 搜索式 from:A to:B 逐对抓取）
 │   └─ 监控账号的回复且父帖命中集合 → 并入新帖卡片（🧵 Alpha 帖新回复 + 原帖链接）
 │
 ├─▶ 飞书 API 发送交互卡片通知
 │
 ├─▶ 更新缓存
 │
 ▼
遍历下一个账号（或结束）
 │
 ▼
页面重定向到登录页 → 发送过期通知
 │
 ▼
结束
```

### 3.2 关键参数

| 参数 | 当前值 | 说明 |
|------|--------|------|
| 页面等待超时 | 30s | article 选择器 + tweetText 回退 |
| 抓取上限 | 3 条 | 每次抓取 3 条非置顶推文 |
| 推送上限 | 3 条 | 每次最多推送 3 条推文 |
| MAX_RETRIES | 2 | 单账号最大重试次数（共 3 次尝试） |
| RETRY_DELAY | 3s | 重试间隔 |
| 置顶过滤 | 全部检查 | 过滤 socialContext「已置顶」/ 旧版 UserPin / tweetWithIntentHeader |

---

## 4. 数据模型

### 4.1 缓存文件 (cache.json)

存储每个账号最近抓到的最大推文 ID，用于去重检测。

```json
{
  "binancezh": "2054474363454541889",
  "binancewallet": "2054176242380034129"
}
```

### 4.2 Cookie 文件 (cookies.json)

Firefox 格式的 cookie 导出文件，包含 x.com 的登录态 cookie。通过 CDP `Network.setCookies` 注入到浏览器。

- **敏感文件**，已加入 `.gitignore`，不提交到仓库
- 使用 `cookies.json.sample` 作为模板填充实际值

### 4.3 日志文件 (x_monitor.log)

结构化日志，包含：
- `[COOKIE]` - cookie 注入状态
- `[EXPIRED]` - 页面重定向到登录页
- `[TWEETS]` - 推文抓取结果
- `[DEDUP]` - 去重统计
- `[FEISHU]` - 飞书推送状态
- `[FAIL]` - 抓取失败
- 运行状态和时间戳

### 4.4 浏览器会话

- 启动时检测 `127.0.0.1:9222` 端口和 `DISPLAY` 环境变量
- 端口不可用或缺少 `DISPLAY` 时，自动启动 Xvfb 虚拟显示器（:99, 1920x1080x24）
- nodriver 自动启动 Chrome 实例（`--remote-debugging-port=9222`），含代理配置
- 首次打开 x.com 页面时，通过 CDP `Network.setCookies` 注入 cookies.json 中的 cookie
- Cookie 注入后重新导航页面，确保登录态生效
- 后续运行若已有 x.com tab，则复用该 tab（不重新注入 cookie）

### 4.5 备份文件 (backup/)

每次成功抓取到的推文按 ID 存储为独立的 JSON 文件，存放在 `backup/` 目录下。

每个文件包含：
- `id`: 推文 ID（从 /status/ 提取）
- `text`: 推文内容
- `link`: 推文链接
- `pubTime`: 发布时间（ISO 8601）
- `handle`: 账号名
- `fetched_at`: 抓取时间（ISO 8601 UTC）

已存在的文件不会被覆盖。目录不存在时自动创建。

### 4.6 日志文件 (logs/)

日志按日期轮转，存放在 `logs/` 目录下，每天一个 `YYYYMMDD.log` 文件。
目录不存在时自动创建。写入失败时回退到 stderr 输出。

---

## 5. 技术栈

| 组件 | 技术 | 说明 |
|------|------|------|
| 浏览器自动化 | nodriver (async) | 接管已有 Chrome 实例 |
| CDP 协议 | nodriver.cdp.network | Cookie 注入（Network.setCookies） |
| 消息推送 | Feishu REST API | 直接调用飞书 API，含 token 缓存 |
| 调度器 | Hermes Agent Cron | 系统级定时任务 |
| 日志 | Python logging | 文件 + 控制台双输出 |
| 异步运行时 | asyncio | `asyncio.run()` |

---

## 6. 文件清单

| 文件 | 用途 |
|------|------|
| `x_monitor_nodriver.py` | 主脚本 |
| `x_nodriver.py` | 独立抓取测试脚本 |
| `config.ini` | 配置文件（飞书凭证、监控账号等） |
| `cache.json` | 推文 ID 缓存 |
| `cookies.json` | Cookie 文件（登录态，不在仓库中） |
| `cookies.json.sample` | Cookie 文件模板 |
| `x_monitor.log` | 运行日志 |
| `CHANGELOG.md` | 变更记录 |

---

## 7. 部署步骤

### 7.1 前置条件

- Python 3.12+
- Google Chrome 已安装
- Xvfb 已安装：`apt install xvfb`
- nodriver 已安装：`pip install nodriver`

### 7.2 配置

1. 复制 `cookies.json.sample` 为 `cookies.json`，填入实际的 cookie 值（从浏览器开发者工具获取）
2. 编辑 `config.ini`，填入飞书 app_id、app_secret、chat_id 等信息

### 7.3 运行

```bash
python3 x_monitor_nodriver.py
```

> **注意**：脚本会自动检测 9222 端口状态，如未启动则自动启动 Xvfb 虚拟显示器和 Chrome 浏览器（含代理 `--proxy-server=http://127.0.0.1:20171`）。无需手动预先启动 Chrome。
>
> 抓取结果自动备份到 `backup/` 目录，日志自动轮转到 `logs/` 目录。

---

## 8. 当前状态

### 8.1 已完成

- ✅ 核心抓取逻辑（nodriver + JS evaluate）
- ✅ Chrome 自动启动（Xvfb 虚拟显示器 + nodriver 自启 Chrome）
- ✅ Cookie 注入（CDP Network.setCookies，绕过 nodriver 检测）
- ✅ 推文去重（数值 ID 比较）
- ✅ 置顶推文过滤（2026-10 起 X 改用 socialContext「已置顶」标记；旧版 UserPin / tweetWithIntentHeader 保留回退）
- ✅ 重试机制（3 次尝试，3 秒间隔）
- ✅ 结构化日志（文件 + 控制台）
- ✅ 飞书消息推送（REST API + token 缓存，全部为交互卡片）
- ✅ 币安 Alpha 激励分类（TGE 活动 / Pre-TGE 认购 / 新币上线 / Alpha Box 盲盒 / 空投领取提醒 / 空投奖励发放 / Booster 活动 / 积分兑换，中英双语；Pre-TGE 先于 TGE 判定，二者均优先于其余类别）
- ✅ ALPHA 显著标注（卡片标题 + 红色大字号横幅，通知预览可直接分辨）
- ✅ Alpha 楼内回复监控（搜索式 from:A to:B 逐对抓取、syndication 补父帖 ID、独立水位 `{handle}:replies` 去重）
- ✅ 双层折叠卡片（JSON 2.0「总开子合」：底部「折叠全部」一键收起明细，每条推文/回复子面板默认收起）
- ✅ 推文时间显示（从 `<time datetime="...">` 读取，北京时间）
- ✅ 首次运行推送历史推文（最近 3 条）
- ✅ 代理自动配置（`--proxy-server=http://127.0.0.1:20171`）
- ✅ Nitter RSS 第一优先数据源（`[rss]` 配置节，实例列表双轮轮换；时间线 + with_replies 回复；syndication 补全整正文；RSS 命中零浏览器启动，全灭自动回退）
- ✅ 抓取链路失效告警（双通道 FAIL → 橙色卡片，消灭静默退化盲区）

### 8.2 运行状态

- Cron 任务：`last_status: "ok"`，`next_run_at` 由调度器管理
- Chrome：脚本自动启动，无需手动干预（端口检测 + Xvfb + nodriver）

---

## 9. 已知限制

| 限制 | 说明 | 影响 |
|------|------|------|
| 仅抓取主页时间线 | 不进入单条推文详情页 | 无法获取评论/转发数 |
| 抓取窗口依赖通道 | RSS 通道每页 20 条（v4.14 起优先）；浏览器回退通道仍 3 条 | RSS 通道下「窗口挤出+水位跳过」基本消除；浏览器回退时保留旧限制（2026-10-14 事故类） |
| Nitter 公共实例脆弱 | X 对 Nitter 有法律绞杀（2026-08 C&D），实例随时可能出现/消失/限流（偶发 503） | 实例列表配置化热换 + 双轮重试 + 浏览器回退 + 全灭告警 |
| 需要 Xvfb | 无图形界面环境需要安装 Xvfb | xvfb 包依赖 |
| X 反爬风险 | X 可能变更 DOM 结构或反爬策略 | 选择器可能失效 |
| Cookie 过期 | cookies.json 中的 cookie 会过期 | 需定期从浏览器更新 cookie |
| 备份目录增长 | `backup/` 和 `logs/` 会随运行时间增长 | 可定期清理或归档 |

---

## 10. 风险与依赖

| 风险 | 影响 | 缓解 |
|------|------|------|
| X 反爬策略变更 | 选择器失效，无法抓取 | 多选择器回退 + 定期维护 |
| Chrome 启动失败 | 无法抓取推文 | 自动重试 + 日志记录 |
| 推送失败 | 用户收不到通知 | 日志记录 + 脚本崩溃时输出 traceback |
| Cookie 泄露 | cookies.json 包含敏感登录态 | 已加入 .gitignore，不提交到仓库 |

---

*文档版本: v4.14*
*最后更新: 2026-12-06*
*上次更新说明: 新增 Nitter RSS 第一优先数据源（免登录 20 条窗口，实例轮换+双轮重试，全灭自动回退浏览器链路）；双通道全 FAIL 发橙色告警卡；背景：12-05 X 吊销 cookie 会话致浏览器链路连续 12 轮静默全败、漏推一帖，公共 Nitter 实测仅 nitter.kareem.one 稳定可用*
