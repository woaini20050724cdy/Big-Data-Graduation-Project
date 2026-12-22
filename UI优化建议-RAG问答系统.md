# 南京邮电大学校园信息 RAG 问答系统 · GUI/UX 优化建议

> 审查对象：[gui/app.py](gui/app.py)（QSS 在 :48-90，对话渲染在 :541-557，状态栏在 :316-334）
> 参考截图：数据采集、智能问答、测试评估三页
> 性质：只给分析与建议，不修改代码

---

## 一、总体判断

三页已具备统一雏形（南邮红 `#8B1F34` 主题、引擎子进程隔离、聊天气泡），但当前是"**局部有主题、整体未成体系**"：QSS 只覆盖了常用控件，字体只有 13px 一档、状态栏/提示/表格/滚动条仍有原生残留；对话区把"系统提示"错当成用户消息并标红；来源表编号重复、URL 无链接感；评估页空表格占了大片白。建议先补 6 个设计 token（字体/字号/色板/圆角/间距/高 DPI），再逐组件套用，最后补空状态与交互细节。

---

## 二、先定设计系统（token 化，再逐组件套用）

当前 QSS 的问题是把 `font-size:13px` 挂在 `QWidget` 上、颜色散落各处。建议改为 `app.setFont(...)` 定字体，QSS 只管颜色/边框/圆角。

| Token | 建议值 | 说明 |
|---|---|---|
| 字体族 | `"Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Segoe UI Emoji", sans-serif` | 加 **UI** 变体（字宽更适界面）+ **Emoji** 兜底，避免 🙋/🤖/⚠️ 变豆腐块 |
| 字号层级 | 12 / 13 / 14 / 16 / 20 px | 现在只有 13（全局）+14（对话内联），缺"小节标题/页面标题"两档 |
| 行高 | 1.6（正文）/ 1.4（表格） | 对话已用 1.6，可固化 |
| 主色 | `#8B1F34`（hover `#A52A44`，pressed `#6E1729`） | 沿用，保持 |
| 辅助色 | 背景 `#F4F6F9`、卡片 `#FFFFFF`、分割 `#E1E6EE`、正文 `#1F2D3D`、次要 `#5A6678` | 沿用 |
| 语义色 | 成功 `#2E7D32`、警告 `#B26A00`、错误 `#C0392B`、链接 `#1A73E8` | **当前缺"信息/警告"色**，导致加载提示被当成红色错误 |
| 圆角 | 按钮 8 / 卡片 10 / 输入 8 / 表格 8 | 现在 6/7/8/9/10 混用，收敛到 8/10 |
| 间距 | 4 的倍数：页边距 16、组内 12、控件间 8、行内 4 | 现在靠默认布局间距，不稳定 |
| 控件高 | 按钮 34、输入 36、SpinBox 32、进度条 18 | 现在按钮/输入高度不统一 |

**高 DPI**：在 `QApplication` 构造前加 `QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)`；`app.setFont(QFont("Microsoft YaHei UI", 10))` 而不是依赖 QSS 的 13px（QSS 像素在高分屏上不随系统字号缩放）。当前截图是 ~150% 缩放，13px 实际渲染偏小。

---

## 三、逐组件优化

### 3.1 窗口与标题栏
- **标题过长**：`setWindowTitle` 现在是"南京邮电大学校园信息 RAG 问答系统（本地 Qwen3-0.6B）"，任务栏/标题栏会截断。建议窗口标题缩为"南邮 RAG 问答 · Qwen3-0.6B"，完整名放 `setToolTip` 或"关于"里。
- **无窗口图标**：截图左上角是默认 Qt 图标。补 `setWindowIcon`（16/32/48/256 多尺寸 `.ico`）。
- **最小尺寸**：`960×640` 在 150% 缩放下逻辑像素偏小，评估页三张表会被压扁；建议 `setMinimumSize(1040, 700)`，并给每页内容用 `QScrollArea` 或 `QSplitter` 的 stretch 兜底。

### 3.2 QTabWidget / QTabBar
- 当前选中态"白底 + 顶部 3px 红条 + 红字"方向对，但 **pane 的 10px 圆角与 tab 的 9px 圆角不衔接**，选中 tab 与 pane 交界处有 1px 缝。建议 tab 圆角统一为 `10px 10px 0 0`，pane `top: 0`，并把 tab 底边改为与 pane 同色过渡。
- 未选中 tab 目前是透明底 + `#46546B`，hover 才出现灰底，**默认可点性弱**。建议未选中给极浅底 `#F7F9FC`，或加 1px 透明下边框，hover 时下边框变 `#C9D2DE`。
- tab 字号建议 14px/600（现在 13px/600，偏小），padding 提到 `10px 26px`。

### 3.3 数据采集页（截图 1）

**QGroupBox「爬取设置」**
- 标题 `#8B1F34` 可以，但**标题与内容区留白偏大**（`margin-top:12px` + 默认 title 间距），组框在单行内容下显得又高又空。建议 `margin-top: 14px; padding: 16px 14px 12px;`，并让标题左对齐 `left: 14px`。
- 组框内目前只有一行，右侧大量留白。建议**重排为两行**：第一行"最大页数 + SpinBox + 开始采集 + 构建索引"，第二行放一句说明（"种子站点 9 个，限 njupt.edu.cn 域名"）或把种子列表做成可折叠只读列表。

**QLabel「最大页数：」/「种子站点（限 njupt.edu.cn 域名）：」**
- 两个 QLabel 都是 13px 深色，未设 `padding`/`alignment`。建议统一 `color:#46546B`，与正文区分。
- **"种子站点…"这个 label 是悬空的**：它后面直接接 `addStretch`，右边什么都没有，语义上像是"种子列表在右边"，但实际种子在下方日志里。建议删除该 label，改成按钮 tooltip，或改成真正的"种子站点：9 个（点击查看）"可点标签。

**QSpinBox**
- 原生上下箭头与圆角主题不搭（截图里箭头是系统样式）。建议 `QSpinBox::up-button/down-button { width:22px; border:none; background:transparent }` + 自绘箭头，或干脆换成 `QLineEdit + QIntValidator + 手写 ± 按钮`。
- `min-width:56px` 偏窄，计数器双箭头占位后数字区只剩 ~30px；建议 72px，并加 `QSpinBox:focus` 红框（已有）。

**QPushButton「开始采集」「构建索引」**
- 两个都是白色次级样式，**主次不分**。建议：`开始采集` 用 primary（红底），`构建索引` 用次级；或反过来——索引缺失时把 `构建索引` 设 primary 并加 `setDefault`。
- 补图标（爬虫/数据库/播放）与 `setIconSize(16)`；两个按钮加 `setMinimumHeight(34)`。
- **互斥**：采集进行中 `btn_index` 仍可点，会与写 manifest 并发。建议采集时禁用 `btn_index`，建索引时禁用 `btn_crawl`。

**QProgressBar**
- 现在是一条全宽灰色药丸，0% 时无任何文字。建议：`height:18px`，`text-align:center`，`color:#5A6678`，`setFormat("%p%")`；`chunk` 保持红色，但**0% 时加 1px 内描边**避免"空条"看不出是进度条。
- 上方加一个 `QLabel` 显示"已采集 12 / 80 页"，比把 [d/t] 塞进日志更可读。

**QPlainTextEdit（日志）**
- **字体是比例字体**（微软雅黑），URL/种子对齐差。建议日志专用 `font-family:"Cascadia Mono","Consolas",monospace; font-size:12px; line-height:1.5`，并 `setWordWrapMode(QTextOption.NoWrap)` + 横向滚动条。
- 日志占据整页大部分高度且默认空白。建议放进 `QSplitter`（上组框/下日志），或给日志加浅色占位提示"采集日志将显示在这里"。
- 种子列表在 init 时一次性打进日志，和采集日志混在一起。建议分成"种子站点"只读区 + "运行日志"区，或至少加一条分隔线。

### 3.4 智能问答页（截图 2）

**对话区 QTextBrowser + 气泡**
- **最大问题：系统提示被当成用户消息且标红**。`_append_system_note` 把 `q="（系统提示）"` 塞进 history，渲染时走"🙋 你"气泡；同时 `error=True` 让它用 `#fdecea` 红底。结果截图里出现"🧑 你：（系统提示）"+ 红框"引擎仍在加载中"。**建议新增第三种气泡类型 `system`**：居中、中性灰/浅琥珀底、无"你/助手"前缀、斜体小字，与错误气泡区分。错误才用红色。
- **气泡全左对齐、无最大宽度**，长回答会横跨整行，阅读眼动距离大。建议：用户气泡右对齐（`margin-left:auto` 在 Qt 富文本里不生效，可用 `<table width="78%">` 或改成 QListWidget 自定义 delegate），助手气泡左对齐且限宽 ~78%；两者加圆角 10px + 1px 边框区分层级。
- **emoji 兜底**：QSS 字体栈加 `"Segoe UI Emoji"`，否则 🙋/🤖/⚠️/⏳ 在部分机器发虚或豆腐块。更稳的做法是用 `QIcon`/自绘圆形头像替代 emoji。
- **流式时整段重绘**：`_render_history` 每秒重建整页 HTML 并强制滚到底，历史长了会闪、且用户上翻会被拽回底部。建议：只追加当前气泡的尾部 HTML；滚动前判断 `sb.value() >= sb.maximum()-4` 再自动滚底。
- 对话区顶部/底部无内边距，第一条气泡贴着 tab pane。建议 `document().setDocumentMargin(14)`。

**来源 QGroupBox + QTableWidget**
- **编号重复**：截图里最左列是 `verticalHeader` 的行号 1/2/3/4，紧挨着又有一列"编号"也是 1/2/3/4。建议 `self.src_table.verticalHeader().setVisible(False)`；保留"编号"列（它对应答案里的 `[1][2]`），并把单元格渲染成 `[1]` 形式，与引用一致。
- **URL 列无链接感**：现在是普通深色文本，只有双击才打开。建议 URL 列 `color:#1A73E8`、`text-decoration:underline`（hover 时）、`setToolTip(完整URL)`、`setCursor(Qt.PointingHandCursor)`；并把双击改为单击打开（双击容易误触）。
- **相似度**：`0.8673` 四位小数太长。建议 `%.3f` 或百分比 `86.7%`；按区间着色（≥0.75 绿、0.5–0.75 琥珀、<0.5 红），让"来源是否可信"一眼可见。
- **来源只保留"最近一次"**：多轮对话后上一轮来源丢失。建议点击历史助手气泡时，把该轮 `sources` 回填到表格；或在气泡内折叠展示 `[n] 标题`。
- 表头/行高：建议 `verticalHeader().setDefaultSectionSize(36)`、`setAlternatingRowColors(True)` + `alternate-background-color:#FAFBFD`，并给"来源/URL"列 `setSectionResizeMode(Stretch/Interactive)` 组合（现在 1 列内容自适应、2 列 Stretch，长标题会把 URL 挤没）。

**ChatInput（QTextEdit）**
- `setFixedHeight(72)` 在 150% 缩放下偏矮；建议 `setMinimumHeight(72)` + `setMaximumHeight(140)`，让它随内容微调。
- placeholder 颜色默认偏浅，建议显式 `QTextEdit { color:#1F2D3D }` + `QTextEdit[placeholderText]` 用 `palette(placeholder-text)` 设为 `#9AA7B8`。
- 已有 Enter 发送/Shift+Enter 换行，很好；建议再补 `Ctrl+Enter` 发送与 `Esc` 清空焦点，并在输入框下方放一行 `QLabel` 快捷键提示（现在提示只在 placeholder 里，输入后消失）。

**QPushButton「发送」「清空对话」**
- `发送` primary 红底正确；`清空对话` 用次级白底，但**破坏性操作无确认**。建议清空前 `QMessageBox.question`，或改"清空对话"为文字链接样式（`QPushButton#link`）。
- 两按钮 `setMinimumWidth(88)` 可以，但高度未设；建议 `setMinimumHeight(34)` 与输入框 `setMinimumHeight` 对齐。
- 发送按钮在引擎加载中 `setEnabled(False)` + tooltip 已有，很好；建议再加 `setToolTip("引擎加载中，约需数秒")` 并在按钮文字旁显示一个小 spinner/"加载中…"。

### 3.5 测试评估页（截图 3）

**QPushButton「运行测试集评估与对照实验」**
- 文字太长（截图里按钮 ~270px），且是页面唯一主操作。建议改为"开始评估"+ tooltip 说明"含主评估 + 对照实验"，或保留长文但加图标。
- 运行时只禁用按钮、无进度反馈。建议按钮进入 `busy` 态（文字变"评估中…"+ 禁用），并在上方加一条**不确定进度条**（`setRange(0,0)`）或 spinner。

**QPlainTextEdit（eval_log）**
- 同日志区：换等宽字体 12px；`setMaximumBlockCount` 已有，但空态时是一整块白。建议加占位提示。
- 建议把它和下方表格放进 `QSplitter(Qt.Vertical)`，并设 `setStretchFactor`（日志 1、表格 2），避免日志吃掉一半高度。

**QLabel「主评估指标（混合 RAG）：」「对照实验：」「逐题结果：」**
- 现在是普通 13px 深色，和正文无层级差。建议定义为"小节标题"样式：14px/600/`#1F2D3D`，左侧加 3px 红色竖条（`border-left:3px solid #8B1F34; padding-left:8px`），并用 `addSpacing(12)` 与前文拉开。

**三张 QTableWidget**
- **空态是整片白**：运行前 summary/cmp/qa 三张表都是空行，视觉上像未完成。建议：`QStackedWidget`（空态页 = 居中灰字"点击上方按钮运行评估"）或给表 `setMinimumHeight(120)` + 表内一行灰字提示。
- **列宽全 Stretch**：`qa_table` 4 列等宽，问题/参考答案/生成答案互相挤。建议按内容分配：问题 28%、参考答案 24%、生成答案 38%、F1 10%，并 `setWordWrap(True)` + `resizeRowsToContents()`；`F1` 列右对齐、保留 3 位小数。
- 表头/隔行/行高同 3.4 建议；`summary_table` 只有两列，建议右列数值右对齐。
- 逐题 `pred` 很长，建议单元格 `setToolTip(全文)`，双击弹出完整对比（QDialog）。

### 3.6 状态栏 QStatusBar
- 截图 1、3 里状态栏文字**贴着窗口底边、下半截被裁**。QSS 只设了背景/上边框，没有 `padding`。建议 `padding: 4px 12px; font-size:12px;`，并 `statusBar().setSizeGripEnabled(False)`，避免右下角拖拽柄与文字挤。
- 文案用 `|` 分隔且中英文冒号混用（`检索：` vs `内存：` 一致，但截图 1 里是 `检索: `）。建议统一全角"："，分隔符改 `·` 或带 `color:#C9D2DE` 的 `|`。
- **内存不自动刷新**：只在事件后 `_refresh_status()`。建议加 `QTimer(2000ms)` 仅刷新内存字段，或整条状态栏。
- "索引：609 块（未构建）"逻辑可读，但 0 块时建议把状态点染成琥珀色，与"引擎加载中"一致。

### 3.7 通用控件补全（当前 QSS 缺失）
- `QScrollBar:horizontal`：只写了 vertical，表格横向滚动时会出现原生粗滚动条。补一条横向同款。
- `QToolTip`：未设样式，默认系统黄底黑字。建议 `background:#1F2D3D; color:#FFF; border-radius:6px; padding:6px 8px;`。
- `QMenu` / `QMessageBox`：未设样式，右键菜单/弹窗仍是原生金属感。补 `QMenu::item`、`QMessageBox QLabel`。
- `QSplitter::handle`：现在透明、只在 hover 变灰，用户不知道可拖。建议 `width:6px; background:transparent` + 中间 1px `#E1E6EE` 分隔线，hover 变 `#8B1F34`。
- **禁用态对比度不足**：`#9AA7B8 on #EDEFF3` 约 2.3:1，低于 WCAG AA 4.5:1。建议禁用文字 `#8A96A8`、禁用底 `#F1F3F6`。
- **焦点可见性**：目前只有 `QTextEdit/QSpinBox` 有红色 focus 边框；`QPushButton`、`QTableWidget` 键盘 Tab 聚焦时无指示。建议补 `:focus` 外描边。

---

## 四、截图暴露的"具体 bug 级"问题（按图对照）

| 图 | 现象 | 根因（对应代码） | 建议 |
|---|---|---|---|
| 图 1 | 状态栏文字被窗口底边裁掉 | `QStatusBar` 无 padding，窗口 760 高时贴边 | 加 `padding:4px 12px`，关闭 size grip |
| 图 1 | "种子站点（限 njupt.edu.cn 域名）："右侧空白 | `gl.addStretch(1)` 后无内容 | 删 label 或改成可点"查看种子" |
| 图 1 | 进度条 0% 时是一条空灰条 | `chunk` 在 0 宽时不显示，无文字 | 加 `setFormat("%p%")` + 0% 描边 |
| 图 2 | "🧑 你：（系统提示）"+ 红框"引擎加载中" | `_append_system_note` 用 `q="（系统提示）"`、`error=True`（gui/app.py:352-355, 546-551） | 新增 `system` 气泡类型，中性色 |
| 图 2 | 来源表最左"1/2/3/4"与"编号"列重复 | `QTableWidget` verticalHeader 未隐藏（:438-444） | `verticalHeader().setVisible(False)` |
| 图 2 | URL 列无链接样式、无 tooltip | 单元格直接 `QTableWidgetItem(url)`（:501） | 设 `#1A73E8` + tooltip + 单击打开 |
| 图 2 | 相似度 0.8673 四位小数 | `str(s.get("score"))`（:502） | `%.3f` 或百分比 + 区间着色 |
| 图 2 | 多轮对话后来源只剩最后一轮 | `_on_sources` 只写 `self._history[-1]`（:503-504） | 点历史气泡回填对应来源 |
| 图 3 | 三张表空态占满整页 | 无空态占位（:601-618） | 空态提示或折叠 |
| 图 3 | 逐题表 4 列等宽，长文本挤 | `QHeaderView.Stretch`（:615） | 按内容分配列宽 + 换行 |
| 图 3 | 评估无进度、按钮只变灰 | `_run_eval` 仅 `setEnabled(False)`（:620-626） | busy 文案 + 不确定进度条 |

---

## 五、优先级排序（投入产出比）

**P0（截图可见、影响观感，半天内可改）**
1. 系统提示气泡类型 + 红色误用（图 2 最刺眼）。
2. 来源表隐藏 verticalHeader、URL 链接化、相似度格式化。
3. 状态栏 padding / 裁切、进度条 0% 可读。
4. 日志与表格统一等宽字体 12px。

**P1（体系化，1~2 天）**
5. 字体 token 化（`Microsoft YaHei UI` + Emoji 兜底）+ 字号层级 12/13/14/16/20。
6. 补 QScrollBar:horizontal、QToolTip、QMenu、QMessageBox、QSplitter、`:focus`。
7. 空态（评估页三表 + 对话区 + 日志）。
8. 按钮主次/互斥/图标、清空确认。

**P2（体验打磨）**
9. 气泡左右对齐 + 最大宽度 + 点击引用回填来源。
10. 流式增量渲染 + 智能滚底（不打断上翻）。
11. 高 DPI 策略 + 最小尺寸 + 响应式 stretch。
12. 窗口图标、短标题、快捷键提示条。

---

*配套文档：《审查报告-RAG问答系统.md》《修复执行方案-RAG问答系统.md》。*
