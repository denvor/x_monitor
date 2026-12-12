# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- 代码评审（12-12，提交 0db0c8e）整改：v5.1 用例计数虚标 +15→+14（同句 113→127 自证）；README 树形图两行缩进误伤回正；回复候选 meta 循环的 fx 第二源接线此前零测试触达（变异实证 19 passed），补 2 守护用例（fx 补位照常推送推水位 / 两源皆死水位不动留缝下轮），并将 `fetch_tweet_meta_fx` 桩补入全部会进候选循环或 hydrate 的 run 用例，封堵评审指出的 3 处真实外联面

### Changed
- **双通道抽象层**（v5.1）：新增 `NitterChannel` / `FxChannel`（同一鸭子类型契约 `fetch(handle, with_replies) → 行契约 | None`），`Monitor._fetch_rows` 按序问行：Nitter RSS 主、fxtwitter 降级（`/2/profile/{h}/statuses`，`include_replies=1` 兜回复流；轮内重试一次对冲上游账号池抖动——12-12 实测 200/500/404/断连交替，只作彩票不作主源）；单条补全加第二源 `fetch_tweet_meta_fx`（`/2/status/{id}`，载荷键 v2="status"/别名路由="tweet" 实抓皆容，`replying_to_status` 映射 `in_reply_to_status_id_str` 与 syndication 同键位，楼内父帖判定通道无关）；`hydrate_tweets` 与回复候选 meta 循环皆接第二源（当日 syndication 超时 2 次即由它兜）。全灭告警语义升级「RSS/FX 双通道全灭」，明细注明降级通道亦失败。空列表=通道健康无行（保持 v5.0 语义），None/异常=判通道死、降级续问。+14 用例（fx 行映射/重试/载荷键形、通道委托、Monitor 降级救轮、回复补位、双死告警文案、hydrate 链），存量 5 处测试桩补 `fetch_fx_handle` 防真实网络泄漏，113→127 全绿；实盘验证 /2/profile 与 /2/status 经代理真机取数（回复帖父链映射正确）
- **Booster 规则按产品族分界收紧**：`booster` 须伴独立成词 alpha（真·Alpha Booster 公告 6/6 以「2+ Alpha Points」为参与门槛）或 Alpha 领取路径水印「My Total Rewards」（领取提醒帖 3/3 固定 boilerplate）才判「Booster 活动」。动因：12-10 22:05 卡把「Unitas Booster Earn Season 4」公告（2131020088019210384）及其楼下的通用锁仓免责声明回复（2131027067512971717）标成 ALPHA——钱包理财线的 Booster Earn/理财季（Unitas S2-S4、Bitway S5、XAUT 加码）与币安 Alpha 生态无关，属历史存量误报族。全量备份回归：真 Alpha Booster 9 条（6 公告+3 领取提醒）全保留，理财族含当日 2 条共 10 条剔除；替换 1 个旧断言用例（原测试引用的 Sentio 帖为截断文案，改为复刻全文含领取路径水印）+3 新用例（两类真锚点 / 理财族双向 / 泛免责声明）
- **alpha 上下文词改词边界匹配**（12-07 收紧的第二层防线）：「积分兑换」「盲盒」两档的 alpha 上下文由裸子串 `"alpha" in txt` 改为独立成词匹配（`(?<![a-z0-9])alpha(?![a-z0-9])`，边界用 ASCII 字符类以免误伤「Alpha积分」无空格写法）；「积分」单独作上下文词废除。动因：RWAlpha 项目（RWA 理财活动，@RWAlphaHQ）名称子串含 "alpha"，12-10 16:05 其免责声明回复帖（2130915799665623049 "…Redemptions are"）冒充上下文再次误标，且混入活跃 Alpha 父帖集。全量备份回归：仅该 1 条被剔除（父帖集 11→10），其余 109 条推文分类逐一比对不变；+3 负向用例（RWAlpha 句柄/积分/盲盒三向冒充）+1 正向边界用例
- **积分兑换规则收紧**（防 ALPHA 误标）：`redeem`/`redemption` 须伴随 `alpha`/`积分` 上下文才判「积分兑换」，照抄「盲盒」档既有防蹭词模式。误报锚点：2026-12-07 20:05 ONE PIECE 收藏卡帖 "physical redemption"（2129873586303459613）、2026-07-16 DeFi Skills 帖 "redeem rewards"（2077715863134998910）——均非 Alpha 生态却把整卡染红。历史备份全量回归：2 条真·Alpha Points 兑换公告保留，2 条误报排除，其余类别零波及；新增 3 个守护用例（误报文案 / Alpha Points / 积分 上下文）
- **RSS 轮询退避**：两轮轮换间加 3s 等待（实盘 12-06 16:05 / 12-07 15:05 命中 429 时背靠背立即重试无意义）；失败路径测试同步 patch sleep 保持套件秒级
- **实例全灭告警升级**：卡片正文附换实例操作指引（本轮已试实例清单 + status.d420.de 社区状态页 / twiiit 跳转 + config.ini `[rss] instances` 热换说明）；新增 12h 去重窗口（`_alert_ts` 落 cache.json，持续故障从每 30 分钟轰炸降为首报 + 每 12h 提醒，抑制期间日志留痕）。实例池更新双主力 nitter.netbub.com（d420 追踪器新发现，2026-12-07 实测与 kareem 数据同新）+ nitter.kareem.one 互为备份；catsarch/mie.foundation 对本代理出口限流列为冷却候选。实测 16:05 轮验证轮换兜底：netbub 对 wallet 回复 404 → kareem 自动接住
- 新增 5 个守护用例（退避 2 个：指引内容 / 窗口内抑制 / 过窗复报）

## [5.0] - 2026-12-06

### Removed
- **浏览器抓取栈整体退役**（nodriver / CDP cookie 注入 / Xvfb / Chrome profile / 搜索页回复抓取 / `cookies.json` 依赖 / `EXPIRED` 状态与过期告警卡 / `[chrome]`、`[retry]` 配置节）：v4.14 双通道运行同日实盘验证后，RSS 被确立为唯一数据源。动因：2026-Q4 起 X 对账号频繁弹窗验证并吊销会话（12-05 连续 12 轮静默全败），浏览器路径每次抓取都在消耗账号信用；RSS 通道零账号暴露，弹窗验证与监控彻底解耦。脚本 1134 → 891 行，运行时无第三方依赖（`requirements.txt` 仅剩 pytest 测试链）

### Changed
- **配置面**：`[rss]` 成为唯一网络段（`instances` + `proxy`，`proxy` 未配置时兼容读旧 `[chrome]` 段）；删除 `rss_enabled` 开关（RSS 即通道）
- **失效语义**：账号级 `FAIL` = 全部 RSS 实例两轮轮换后无数据；全账号 FAIL → 橙色「抓取链路失效」告警卡（提示热换实例）；回复 feed 失败仅跳过本轮回复，不影响新帖链路
- 单轮耗时 30-60s → 5-10s（实测 8.8s）；守护测试 `TestNoBrowserStack` 冻结该架构决定（源码零 nodriver/Xvfb/cookies.json 引用、相关符号不存在）

### Tests
- 98 个全绿：浏览器栈相关用例删除（JS 置顶守护等），Monitor 接线用例改为 RSS 行驱动，新增异常容错与部分失活不告警用例

## [4.14] - 2026-12-06

### Added
- **Nitter RSS 第一优先数据源**（`[rss]` 配置节：enabled + 实例列表按序轮换）：`parse_rss`（RSS 2.0 → 候选行，链接归一 x.com、pubDate 归一 ISO）、`fetch_rss_handle`（双轮轮换，实例偶发 503 实盘存在，靠二轮兜底）、`hydrate_tweets`（逐条 syndication 补全整正文，取不到沿用 RSS 截断文本兜底）。时间线与 Alpha 楼内回复均改为 RSS 优先（回复走 `with_replies` feed，父帖判定仍由 syndication 把关，管线复用）；RSS 命中即数据健康，零浏览器启动；RSS 全灭自动回退既有浏览器链路，行为与 v4.13 完全一致
- **抓取窗口 3 → 20**：RSS 每页 20 条 + 数值水位去重，结构性缓解「3 条窗口挤出 + 水位永久跳过」缺陷（2026-10-14 事故类）；首跑仍限 `fetch_count` 条防历史刷屏
- **链路失效告警**（`FeishuNotifier.send_alert` 橙色卡片）：全部账号在 RSS 与浏览器双通道均 FAIL 时告警，消灭此前「连续静默失败无感知」盲区（2026-12-05 实盘：cookie 会话被 X 吊销后连续 12 轮全败、期间 @binancezh 一帖漏推，无任何告警）
- 实盘验证（2026-12-06）：浏览器链路死亡状态下 RSS 首轮跑通，自动补推 12-05 漏掉的抗量子公告及当日新帖；kareem.one 为当前唯一稳定公共实例（另两家从本网络不可达），实例已配置化便于热换
- 新增 22 个单测（97 个全绿）

## [4.13] - 2026-11-12

### Added
- **Alpha 分类新增「TGE 活动」**（`AlphaCategory.TGE`）：锚定 `tge` 字样（实盘锚点：@binancezh 2120781341243650266 / @BinanceWallet 2120781504465014809 的 PREDICT TGE 活动通知）。TGE 通知常与 Pre-TGE 同属一个项目周期、正文多含「空投/Alpha 积分」等蹭词，判定置于 Pre-TGE 之后、其余类别之前，防被空投类抢走。历史帖回归扫描无误伤（backup 中 3 条含 tge 全部正确归入，其中 GRVT TGE 为既往真公告），75 个单测全绿

## [4.12] - 2026-10-29

### Added
- **Alpha 分类新增「Pre-TGE 认购」**（`AlphaCategory.PRE_TGE`）：锚定 `pre-tge`/`pretge` 字样（双语帖实测，如 @binancezh/@BinanceWallet 的 PREDICT Prime Sale 帖）。因认购帖常蹭「Alpha 积分」等字样，判定置于所有类别**最高优先级**。历史帖回归扫描无误伤（backup 中 3 条含 pre-tge 全部正确归入），71 个单测全绿
- 对 10-28 曾按普通帖推送的两条 PREDICT Pre-TGE 帖完成补推（带 🔴 ALPHA 标注）；新类别生效后二者同时自动进入 Alpha 楼内回复监控池

## [4.11] - 2026-10-14

### Fixed
- **置顶帖过滤失效**：X 改版后 `UserPin`/`tweetWithIntentHeader` 标记从 DOM 消失，「已置顶」改由 `[data-testid="socialContext"]` 文案承载；旧过滤识别不了导致置顶旧帖抢占 3 条抓取窗口（叠加 cron 中断积压，Alpha 竞赛帖被挤出且被数值水位永久跳过）。`TWEET_EXTRACT_JS` 新增 socialContext 文案判定（`/置顶|Pinned/i`，只认置顶字样、不误伤「XX 转推了」语境行），旧选择器保留作回退。新增 2 个 JS 守护测试（68 个全绿），并对 @binancezh/@binancewallet 实盘验证置顶帖已被跳过

## [4.10] - 2026-09-25

### Changed
- **卡片迁移飞书 JSON 2.0 结构**（`schema: "2.0"` + `body.elements`）：`collapsible_panel` 的 `header.position: "bottom"` 仅在 2.0 下生效
- **双层折叠「总开子合」**（结构照抄 `aihot_daily_push.py` 实测方案，要点记录于 `docs/FEISHU-CARD-COLLAPSE.md`）：ALPHA 横幅与推送摘要常显于总面板外；明细（@账号行 + 逐条子面板）收进初始展开的总面板，其标题栏「📥 **折叠全部** · N 帖 M 回复」（蓝色加粗，`position: "bottom"`）置于卡片底部，读到底就地一键收起、再点展开；子面板展开状态在总面板收放后保持不变

## [4.9] - 2026-09-23

### Changed
- **飞书卡片改为折叠式**：每条推文/楼内回复收进 `collapsible_panel` 折叠面板（默认收起），面板标题显示前 30 字摘要，Alpha 条目标题带 🔴 ALPHA 标记（收起态亦可分辨）；全文、原帖引用与链接移入面板内。顶部 ALPHA 总横幅与计数行保持常显，通知预览不受影响。需飞书客户端 ≥ V7.9

## [4.8] - 2026-09-08

### Added
- **回复卡片附原帖正文**：Alpha 楼内回复条目下方以引用块展示被回复原帖正文（压平单行、超 140 字截断），便于不点开链接即可了解上下文；原帖正文经 `find_alpha_parents`（值升级为 `{handle, text}`）→ `Reply.parent_text` 带出；正文缺失时引用行自动省略

## [4.7] - 2026-09-08

### Changed
- **Alpha 分类「盲盒」收紧**：`classify_alpha()` 的中文关键词「盲盒」须同时出现 alpha 上下文才命中 ALPHA_BOX（英文 `Alpha Box` 不变），防止活动文案蹭词误报（如 referral 拉新活动的「惊喜盲盒」被误判为 Alpha 盲盒）

### Added
- 回归测试 `test_box_chinese_without_alpha_not_matched`（57 个单测全绿）

## [4.6] - 2026-09-08

### Added
- **Alpha 楼内回复监控**：扫描 7 天内 Alpha 类推文（数据源 `backup/`），用搜索式 `from:{作者} to:{对象}`（作者×监控账号逐对查询，Live tab，新 tab 不滚动）抓监控账号在 Alpha 帖下的楼内回复，syndication 公开接口补父帖 ID 后与集合匹配；自回复与跨号互回均推送；合并进新帖卡片（🧵 标记 + 被回复原帖链接）；去重使用独立缓存键 `{handle}:replies`
- **币安 Alpha 激励分类**：`classify_alpha()` 将推文分类为新币上线 / Alpha Box 盲盒 / 空投领取提醒 / 空投奖励发放 / Booster 活动 / 积分兑换（中英双语文案覆盖）
- **ALPHA 显著横幅**：命中分类的推文，在飞书卡片中以红色大字号加粗横幅置顶标注

### Changed
- **推送改为飞书交互卡片**：`send_new_tweets` 与 `send_expired` 均从 `text` 纯文本消息改为 `interactive` 卡片，以支持 ALPHA 横幅的加粗、放大字号与着色
- **Alpha 消息标题标注**：命中 Alpha 分类时，新帖卡片 header 标题变为「🔴 ALPHA｜X 新帖提醒」，在飞书消息通知预览中可直接分辨
- **Chrome 用户数据持久化**：`--user-data-dir=/tmp/xmonitor-chrome` 固定目录，跨运行复用同一 profile，避免每次创建 196MB 临时目录
- **浏览器参数配置化**：`--proxy-server` 和 `--user-data-dir` 从硬编码改为由 `config.ini` 的 `[chrome]` 段指定；`proxy = false` 时禁用代理

## [4.3] - 2026-05-29

### Added
- **推文备份**：每次抓取到的推文按 ID 持久化为独立 JSON 文件，存放在 `backup/` 目录
- **日志轮转**：日志从项目根目录迁移到 `logs/` 目录，按 `YYYYMMDD.log` 命名

### Changed
- **BREAKING**：`x_monitor.log` 不再存放在项目根目录

## [4.2] - 2026-05-29

### Added
- **Chrome 自动启动**：当 9222 端口不可用时，自动启动 Xvfb 虚拟显示器并通过 nodriver 启动 Chrome（含代理），无需手动预先启动 Chrome
- **端口检测**：`_check_port()` 在启动前检测 CDP 端口是否可用

### Fixed
- **Cookie 注入时序**：注入 cookie 后重新导航页面，确保 cookie 在请求中生效（修复注入后页面未登录的问题）
- **双重 `_launch_chrome()` 调用**：合并端口检测和 DISPLAY 检测条件，避免重复启动 Xvfb

### Changed
- **Chrome 启动参数**：`--proxy-server=http://127.0.0.1:20171` 内置于 browser_args，自动配置代理

## [4.1] - 2026-05-26

### Fixed
- **推文提取重复**：JS 提取阶段增加 link 去重，解决 X DOM 中同一推文以不同形式（主卡片 + 缩略预览）出现导致重复推送的问题

### Changed
- **Chrome 启动命令**：添加 `--proxy-server="http://127.0.0.1:20171"` 代理配置，不再依赖系统代理

## [4.0] - 2026-05-15

### Added
- **Cookie 注入机制**：通过 CDP `Network.setCookies` 注入 cookies.json 中的 cookie，绕过 nodriver 检测
- **飞书 REST API 推送**：改为直接调用飞书 API，含 token 缓存机制
- **部署步骤**：添加详细的 Chrome 启动、配置和运行说明
- **Cookie 文件脱敏**：`cookies.json` 加入 `.gitignore`，提供 `cookies.json.sample` 模板

### Changed
- 架构从 v1 (curl_cffi) 升级为 v2 (nodriver + 接管已有 Chrome)

## [3.0] - Previous

### Added
- 核心抓取逻辑（nodriver + JS evaluate）
- 推文去重（数值 ID 比较）
- 置顶推文过滤
- 重试机制
- 结构化日志

---

*Note: Version numbers are documentation references, not release tags.*
