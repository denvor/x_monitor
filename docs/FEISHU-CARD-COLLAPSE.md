# 飞书卡片长内容折叠 —— 实战经验笔记

> 来源：AI HOT 日报推送项目（纯 urllib 手写卡片 JSON，无 SDK）。
> 所有结论都经真机/真 API 验证，验证日期 2026-09。

## TL;DR

长内容（如 24 条资讯日报）推送到飞书，推荐的零服务端方案：

**JSON 2.0 卡片 + 双层 `collapsible_panel`，最终形态是"总开子合"**：外层"总面板"初始**展开**——用户第一眼看到摘要 + 各版块一行标题条；内层版块子面板初始**收起**——点哪个版块看哪个；总面板标题配合未写进官方枚举的 `"position": "bottom"` 渲染在卡片**最底部**，读完全文就地一键收起，回到只剩摘要的干净卡片，不用滚回顶部。

## 1. 消息类型选择

| 方式 | 结论 |
|---|---|
| `msg_type: "text"` | ❌ 不适合长文。`**`、`\n` 不渲染（`\n` 需自己转义），内容挤成一团 |
| `msg_type: "post"`（富文本） | 一般 |
| `msg_type: "interactive"`（卡片） | ✅ 推荐。markdown 元素原生支持 `**加粗**`、`[文字](url)`、换行 |

## 2. 卡片 JSON 2.0 基本骨架（折叠面板必须用 2.0）

```json
{
  "schema": "2.0",
  "config": { "wide_screen_mode": true },
  "header": {
    "template": "blue",
    "title": { "tag": "plain_text", "content": "卡片标题" }
  },
  "body": {
    "elements": [ ...组件... ]
  }
}
```

发送：`POST /open-apis/im/v1/messages?receive_id_type=chat_id`，`content` 为上面 JSON 的字符串。

## 3. 折叠面板 collapsible_panel

```json
{
  "tag": "collapsible_panel",
  "expanded": false,
  "header": {
    "title": { "tag": "markdown", "content": "**面板标题**" },
    "position": "bottom",
    "vertical_align": "center",
    "icon": {
      "tag": "standard_icon",
      "token": "down-small-ccm_outlined",
      "size": "16px 16px"
    },
    "icon_position": "right",
    "icon_expanded_angle": -180
  },
  "border": { "color": "grey", "corner_radius": "5px" },
  "padding": "8px 8px 8px 8px",
  "elements": [
    { "tag": "markdown", "content": "面板内容，可以是长文本" }
  ]
}
```

要点：

- `expanded: false` 默认收起；`header` 必填
- **`header.position: "bottom"`**：官方文档只给了示例值 `"top"`，枚举表没写全，但实测 `"bottom"` 有效——展开状态下标题栏渲染在内容**末尾**，收起后标题栏仍可见可点。这是"读到底部就地收起"的关键技巧
- 折叠/展开是**纯客户端行为**，不需要任何服务端/回调
- 子面板状态**保持**：总面板收起再展开后，子面板维持各自展开/折叠状态（实测）
- 容器最多嵌套 5 层；面板内不能放 form 组件
- 仅支持手写 JSON，卡片搭建工具不支持

### 双层结构模板（最终形态：总开子合）

**总面板 `expanded: true` + 子面板 `expanded: false`** 是实测后选定的最终形态：

- 打开卡片第一眼：摘要 + 各版块标题条（紧凑的目录感），不是一面长文墙，也不是光秃秃一行
- 点某个版块标题 → 只看该版块明细
- 读完滚到底部 → 总面板标题栏（`position: "bottom"`）就在那，点一下全部收回，只剩摘要

```jsonc
"body": { "elements": [
  { "tag": "markdown", "content": "📅 摘要 · 共 N 条" },
  { "tag": "hr" },
  // 总面板：初始展开，标题栏在底部（收起快捷键）
  { "tag": "collapsible_panel", "expanded": true,
    "header": { "title": {...,"content":"📖 日报全文 · 共 N 条"}, "position": "bottom" },
    "elements": [
      // 子面板：各自收起，按需点开
      { "tag": "collapsible_panel", "expanded": false, "header": {"title":{"content":"🚀 版块A（8 条）"}}, "elements": [/* markdown */] },
      { "tag": "collapsible_panel", "expanded": false, "header": {"title":{"content":"🔥 版块B（4 条）"}}, "elements": [/* markdown */] }
    ] }
] }
```

两个细节：

- 总面板初始是展开的，标题文案别写"展开全文"（词不达意），用中性的"日报全文"之类的说法；收起/展开状态靠右侧箭头的旋转角度（`icon_expanded_angle: -180`）传达
- 总面板收起后只剩标题栏一行，`position: "bottom"` 在收起态下无位置差异，展开/收起两种状态共用一个按钮位置，符合直觉

## 4. 常见误区 / 不存在的功能

| 想当然的功能 | 现实 |
|---|---|
| markdown 元素有 `fold: true` 参数 | ❌ 不存在，字段被静默忽略（发送不报错但无效果） |
| 卡片有原生"全部折叠"按钮 | ❌ 无纯客户端方案；按钮点击改卡片内容必须走回传交互 |
| 折叠面板可以互相联动 | ❌ 每个面板独立切换，想"一键收所有"就套一层总面板 |

## 5. 如果真需要"按钮点击更新卡片"

必须订阅 **`card.action.trigger` 回传交互回调**：

- 需要常驻服务端接收回调，**3 秒内**返回新卡片 JSON（可用 WebSocket 长连接模式，无需公网 IP）
- 需在开发者后台：事件与回调 → 连接模式选"长连接" → 添加 `card.action.trigger`
- 一次性 cron 脚本架构不适用，等于新增守护进程——能用第 3 节的纯 JSON 方案就别走这条路

## 6. 硬限制备忘

- 卡片消息请求体 ≤ **30KB**（文本消息 ≤150KB）
- `collapsible_panel` 要求飞书客户端 V7.9+（低版本显示升级占位提示）
- 消息接口限频：单应用 5 QPS，同群共享
- markdown 元素里 `##` 标题渲染不稳定，版块标题用 emoji + 分隔线或折叠面板标题代替
- 交互卡片有效期 30 天，超期不可交互（折叠面板是本地行为，不受此影响，但按钮会失效）
