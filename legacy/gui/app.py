# -*- coding: utf-8 -*-
"""PySide6 桌面 GUI：数据采集 / 智能问答 / 测试评估。

- 检索 / 词向量 / 大模型 / 索引 / 评估都在 engine.py 子进程，
  GUI 进程只加载 Qt（绝不 import torch/faiss/llama，避免 DLL 冲突）；
- 问答支持流式输出、停止/超时、对话历史与引用来源；
- 数据采集日志、测试评估结果展示。

本文件只做界面与交互层，业务逻辑全部通过 EngineClient 的信号驱动。
"""
import os
import sys
import json
import html
import re
import threading
import subprocess
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config

from src.llm import memory_usage_mb, clean_answer
from src import conversation as conv_store

from PySide6.QtCore import (
    Qt, QThread, Signal, QUrl, QTimer, QObject, QSize, QPointF, QRectF,
)
from PySide6.QtGui import (
    QFont, QDesktopServices, QColor, QIcon, QPixmap, QPainter, QPen, QPolygonF,
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QTabWidget,
    QLabel, QPushButton, QTextEdit, QTextBrowser, QTableWidget, QTableWidgetItem,
    QProgressBar, QSpinBox, QGroupBox, QSplitter, QMessageBox, QHeaderView,
    QPlainTextEdit, QFrame, QCheckBox, QListWidget, QListWidgetItem, QLineEdit,
    QInputDialog, QScrollArea, QSizePolicy, QFileDialog,
)

# 语义色（供对话气泡与表格着色复用）
C_LINK = "#1A73E8"
C_OK = "#2E7D32"
C_WARN = "#B26A00"
C_ERR = "#C0392B"
C_SYS_BG = "#FBF6E9"
C_SYS_FG = "#8A6D3B"
C_USER_BG = "#E8F0FE"
C_BOT_BG = "#F4F6F8"

# 轮次占位/收尾文案（占位符绝不能写进数据库）
TURN_PLACEHOLDER = "⏳ 正在检索并生成…"
TURN_CANCELLED_EMPTY = "（该轮已取消，未生成回答）"
TURN_CANCELLED_PARTIAL = "（该轮已取消，答案可能不完整）"
TURN_UNFINISHED = "（该轮未完成）"


def _is_placeholder(text):
    t = (text or "").strip()
    return (not t) or (t == TURN_PLACEHOLDER) or t.startswith("⏳")

# 官方校徽资源（缺失时回退到程序化绘制的徽标）
LOGO_ASSET = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "njupt_logo.png")


class ChatInput(QTextEdit):
    """多行输入框：Enter 发送，Shift+Enter 换行。"""

    submit = Signal()
    focus_changed = Signal(bool)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.focus_changed.emit(True)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.focus_changed.emit(False)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not (
                event.modifiers() & Qt.ShiftModifier):
            event.accept()
            self.submit.emit()
            return
        super().keyPressEvent(event)


class ProportionalTable(QTableWidget):
    """列边界可拖动：未手动调整前按比例铺满；手动拖动后保留用户列宽（双击表头重置）。"""

    def __init__(self, ratios, parent=None):
        super().__init__(0, len(ratios), parent)
        self._ratios = list(ratios)
        self._applying = False
        self._user_adjusted = False
        h = self.horizontalHeader()
        h.setStretchLastSection(False)
        h.setSectionsClickable(True)
        for i in range(self.columnCount()):
            h.setSectionResizeMode(i, QHeaderView.Interactive)
        h.sectionResized.connect(self._on_section_resized)
        h.sectionDoubleClicked.connect(lambda _idx: self.reset_widths())

    def _on_section_resized(self, index, old, new):
        # 只有真实鼠标拖动才视为“用户调整”，避免初始化/布局阶段被误判
        if self._applying:
            return
        if QApplication.mouseButtons() & Qt.LeftButton:
            self._user_adjusted = True

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.apply_widths()

    def showEvent(self, event):
        super().showEvent(event)
        # 首次显示/切换 Tab 时等布局稳定后再铺满
        QTimer.singleShot(0, self.apply_widths)

    def apply_widths(self, force=False):
        if self._applying or (self._user_adjusted and not force):
            return
        avail = self.viewport().width()
        if avail < 80:
            return
        self._applying = True
        total = sum(self._ratios)
        widths = [max(40, int(avail * r / total)) for r in self._ratios]
        for i in range(len(widths) - 1):
            self.setColumnWidth(i, widths[i])
        self.setColumnWidth(len(widths) - 1, max(40, avail - sum(widths[:-1])))
        self._applying = False

    def reset_widths(self):
        self._user_adjusted = False
        self.apply_widths(force=True)


class ChatView(QScrollArea):
    """聊天式消息区：用户右对齐椭圆气泡，助手左对齐无气泡纯文本。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("chatScroll")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._bubbles = []
        self._last_assistant = None

        self._container = QWidget()
        self._container.setObjectName("chatContainer")
        self._vbox = QVBoxLayout(self._container)
        self._vbox.setContentsMargins(18, 16, 18, 16)
        self._vbox.setSpacing(12)
        self._vbox.addStretch(1)
        self.setWidget(self._container)

        self._empty = QLabel("输入问题后回车或点击发送，对话会显示在这里。")
        self._empty.setObjectName("emptyHint")
        self._empty.setAlignment(Qt.AlignCenter)
        self._empty.setWordWrap(True)
        self._vbox.insertWidget(0, self._empty)

    def _max_width(self, ratio):
        return max(220, int(self.viewport().width() * ratio))

    def _label(self, text, obj, ratio):
        lab = QLabel(text or "…")
        lab.setObjectName(obj)
        lab.setWordWrap(True)
        lab.setTextFormat(Qt.PlainText)
        lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lab.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        maxw = self._max_width(ratio)
        natural = lab.fontMetrics().horizontalAdvance(text or "…") + 56
        lab.setMinimumWidth(min(maxw, max(180, natural)))
        lab.setMaximumWidth(maxw)
        self._bubbles.append(lab)
        return lab

    def _insert(self, row):
        self._vbox.insertWidget(self._vbox.count() - 1, row)
        self._empty.hide()
        self.scroll_to_bottom()

    def add_user(self, text):
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addStretch(1)
        h.addWidget(self._label(text, "bubbleUser", 0.72))
        self._insert(row)

    def add_assistant(self, text, error=False, sources=None, on_sources=None,
                      on_delete=None):
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        col = QWidget()
        v = QVBoxLayout(col)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        lab = self._label(text, "msgError" if error else "msgAI", 0.82)
        lab.adjustSize()
        v.addWidget(lab, 0, Qt.AlignLeft)
        # 历史轮次：每轮回答下挂“查看来源 / 删除该轮”链接
        if sources or on_delete:
            btn_row = QHBoxLayout()
            btn_row.setContentsMargins(0, 0, 0, 0)
            btn_row.setSpacing(10)
            if sources:
                btn = QPushButton(f"查看来源（{len(sources)}）")
                btn.setObjectName("link")
                btn.setCursor(Qt.PointingHandCursor)
                btn.setFlat(True)
                btn.clicked.connect(
                    lambda _=False, s=list(sources), f=on_sources: (f(s) if f else None))
                btn_row.addWidget(btn)
            if on_delete:
                del_btn = QPushButton("删除该轮")
                del_btn.setObjectName("link")
                del_btn.setCursor(Qt.PointingHandCursor)
                del_btn.setFlat(True)
                del_btn.clicked.connect(lambda _=False, f=on_delete: (f() if f else None))
                btn_row.addWidget(del_btn)
            btn_row.addStretch(1)
            v.addLayout(btn_row)
        h.addWidget(col)
        h.addStretch(1)
        self._insert(row)
        self._last_assistant = lab

    def add_system(self, text):
        lab = QLabel(text)
        lab.setObjectName("systemNote")
        lab.setWordWrap(True)
        lab.setAlignment(Qt.AlignCenter)
        lab.setMaximumWidth(self._max_width(0.8))
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addStretch(1)
        h.addWidget(lab)
        h.addStretch(1)
        self._insert(row)

    def update_last_assistant(self, text):
        if self._last_assistant is None:
            return
        sb = self.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 4
        self._last_assistant.setText(text or "…")
        # 关键：QLabel 更新文本后不会自动重算高度，必须 adjustSize，否则长答案会被裁断
        self._last_assistant.adjustSize()
        self._last_assistant.updateGeometry()
        self._container.adjustSize()
        if at_bottom:
            self.scroll_to_bottom()

    def clear_messages(self):
        while self._vbox.count() > 2:
            item = self._vbox.takeAt(1)
            w = item.widget()
            if w is not None and w is not self._empty:
                w.deleteLater()
        self._bubbles.clear()
        self._last_assistant = None
        self._empty.show()
        self.scroll_to_bottom()

    def scroll_to_bottom(self):
        sb = self.verticalScrollBar()
        QTimer.singleShot(0, lambda: sb.setValue(sb.maximum()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        w_user = self._max_width(0.72)
        w_ai = self._max_width(0.82)
        for lab in self._bubbles:
            lab.setMaximumWidth(w_user if lab.objectName() == "bubbleUser" else w_ai)
        self._empty.setMaximumWidth(self._max_width(0.8))


# 全局 QSS 主题：南邮红(#8B1F34) + 浅灰底 + 圆角卡片
# 字号层级：12(状态/说明/日志) / 13(正文) / 14(小节标题/Tab) / 16(页面标题)
QSS = """
* { font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Segoe UI Emoji", sans-serif; }
QWidget { font-size: 13px; color: #1F2D3D; }
QMainWindow { background: #F4F6F9; }
QLabel#pageTitle { font-size: 16px; font-weight: 700; color: #1F2D3D; }
QLabel#caption { font-size: 12px; color: #5A6678; }
QLabel#sectionTitle { font-size: 14px; font-weight: 600; color: #1F2D3D;
    border-left: 3px solid #8B1F34; padding-left: 8px; }
QLabel#emptyHint { font-size: 12px; color: #8A96A8; }
QFrame#accentLine { background: #8B1F34; border: none; border-radius: 1px; }
QGroupBox { border: 1px solid #E1E6EE; border-radius: 10px; margin-top: 14px;
    padding: 16px 14px 12px 14px; background: #FFFFFF; font-weight: 600; }
QGroupBox::title { subcontrol-origin: margin; left: 14px; padding: 0 6px; color: #8B1F34; }
QTabWidget::pane { border: 1px solid #DCE1E8; border-radius: 10px; background: #FFFFFF; top: 0; }
QTabBar::tab { background: #F7F9FC; padding: 10px 26px; margin-right: 4px;
    border-radius: 10px 10px 0 0; color: #46546B; font-weight: 600; font-size: 14px; }
QTabBar::tab:selected { background: #FFFFFF; color: #8B1F34; border-top: 3px solid #8B1F34; }
QTabBar::tab:hover:!selected { background: #EAEFF5; }
QPushButton { background: #FFFFFF; border: 1px solid #CBD3DE; border-radius: 8px;
    padding: 8px 16px; color: #1F2D3D; }
QPushButton:hover { background: #F0F4FA; border-color: #9AA7B8; }
QPushButton:pressed { background: #E2E9F2; }
QPushButton:focus { border: 1px solid #8B1F34; }
QPushButton:disabled { background: #F1F3F6; color: #8A96A8; border-color: #E1E5EC; }
QPushButton#primary { background: #8B1F34; color: #FFFFFF; border: none; font-weight: 600; }
QPushButton#primary:hover { background: #A52A44; }
QPushButton#primary:pressed { background: #6E1729; }
QPushButton#primary:focus { border: 2px solid #6E1729; }
QPushButton#primary:disabled { background: #D9B9C2; color: #F5F0F2; }
QPushButton#primary[generating="true"] { background: #6E1729; }
QPushButton#primary[generating="true"]:hover { background: #571320; }
QPushButton#primary[generating="true"]:pressed { background: #4A0F1A; }
QPushButton#primary[generating="true"]:disabled { background: #D9B9C2; }
QGroupBox#sourceBox { margin-top: 16px; padding: 12px 10px 10px 10px; }
QGroupBox#sourceBox::title { font-size: 13px; padding: 0 6px; }
QPushButton#link { background: transparent; border: none; color: #1A73E8;
    padding: 4px 6px; font-weight: 400; }
QPushButton#link:hover { color: #0F5BD0; text-decoration: underline; }
QTextEdit, QTextBrowser { background: #FFFFFF; border: 1px solid #DCE1E8;
    border-radius: 10px; padding: 8px; }
QTextEdit:focus, QTextBrowser:focus { border: 1px solid #8B1F34; }
QTextBrowser { font-size: 14px; }
QScrollArea#chatScroll { background: #FFFFFF; border: 1px solid #DCE1E8; border-radius: 10px; }
QWidget#chatContainer { background: transparent; }
QLabel#bubbleUser { background: #E8F0FE; color: #1F2D3D; border-radius: 18px;
    padding: 9px 14px; font-size: 14px; }
QLabel#msgAI { background: transparent; color: #1F2D3D; padding: 4px 2px; font-size: 14px; }
QLabel#msgError { background: transparent; color: #C0392B; padding: 4px 2px; font-size: 14px; }
QLabel#systemNote { background: #FBF6E9; color: #8A6D3B; border-radius: 8px;
    padding: 6px 12px; font-size: 12px; font-style: italic; }
QLabel#emptyHint { color: #8A96A8; font-size: 13px; }
QFrame#inputBox { background: #FFFFFF; border: 1px solid #DCE1E8; border-radius: 10px; }
QFrame#inputBox[focused="true"] { border: 1px solid #8B1F34; }
QTextEdit#chatInput { border: none; background: transparent; padding: 0; font-size: 14px; }
QTextEdit#chatInput:focus { border: none; }
QPlainTextEdit { background: #FFFFFF; border: 1px solid #DCE1E8; border-radius: 10px;
    padding: 8px; font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
    font-size: 12px; }
QPlainTextEdit:focus { border: 1px solid #8B1F34; }
QTableWidget { background: #FFFFFF; border: 1px solid #E1E6EE; border-radius: 8px;
    gridline-color: #E1E6EE; alternate-background-color: #FAFBFD;
    selection-background-color: #EAF0F8; selection-color: #1F2D3D; }
QTableWidget:focus { border: 1px solid #8B1F34; }
QTableWidget::item { padding: 6px 8px; }
QHeaderView::section { background: #F3F6FA; color: #46546B; font-weight: 600;
    padding: 8px 10px; border: none; border-right: 1px solid #AEBACB;
    border-bottom: 1px solid #D5DCE6; }
QHeaderView::section:hover { background: #E4EBF4; }
QProgressBar { background: #EDF1F6; border: 1px solid #E1E6EE; border-radius: 9px;
    height: 18px; text-align: center; color: #5A6678; font-size: 12px; }
QProgressBar::chunk { background: #8B1F34; border-radius: 8px; }
QSplitter::handle { background: #C9D2DE; }
QSplitter::handle:vertical { height: 5px; }
QSplitter::handle:horizontal { width: 5px; }
QSplitter::handle:hover { background: #A9B6C6; }
QSplitter::handle:pressed { background: #8B1F34; }
QStatusBar { background: #F0F3F8; color: #5A6678; border-top: 1px solid #E1E6EE;
    padding: 4px 12px; font-size: 12px; min-height: 26px; }
QSpinBox { background: #FFFFFF; border: 1px solid #CBD3DE; border-radius: 8px;
    padding: 4px 6px; min-width: 72px; min-height: 32px; }
QSpinBox:focus { border: 1px solid #8B1F34; }
QSpinBox::up-button, QSpinBox::down-button { width: 22px; border: none; background: transparent; }
QToolTip { background: #1F2D3D; color: #FFFFFF; border: none; border-radius: 6px;
    padding: 6px 8px; font-size: 12px; }
QMenu { background: #FFFFFF; border: 1px solid #DCE1E8; border-radius: 8px; padding: 4px; }
QMenu::item { padding: 6px 18px; border-radius: 6px; }
QMenu::item:selected { background: #EAF0F8; color: #1F2D3D; }
QMessageBox { background: #FFFFFF; }
QMessageBox QLabel { color: #1F2D3D; font-size: 13px; }
QMessageBox QPushButton { min-width: 88px; min-height: 32px; }
QScrollBar:vertical { background: #F4F6F9; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #C9D2DE; border-radius: 5px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #A9B6C6; }
QScrollBar:horizontal { background: #F4F6F9; height: 10px; margin: 0; }
QScrollBar::handle:horizontal { background: #C9D2DE; border-radius: 5px; min-width: 24px; }
QScrollBar::handle:horizontal:hover { background: #A9B6C6; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

/* ---------------- 会话侧栏 ---------------- */
QWidget#convSidebar { background: #F7F9FC; border-right: 1px solid #E1E6EE; }
QListWidget#convList { background: transparent; border: none; outline: none; }
QListWidget#convList::item { border-radius: 8px; margin: 2px 4px; border: none; }
QListWidget#convList::item:hover { background: #EAF0F8; }
QListWidget#convList::item:selected { background: #F4E9EC; }
QWidget#convItem { background: transparent; }
QLabel#convTitle { font-size: 13px; font-weight: 600; color: #1F2D3D; background: transparent; }
QLabel#convMeta { font-size: 11px; color: #8A96A8; background: transparent; }
QLineEdit#convSearch { border: 1px solid #DCE1E8; border-radius: 8px; padding: 6px 10px;
    background: #FFFFFF; }
QLineEdit#convSearch:focus { border: 1px solid #8B1F34; }
QPushButton#convNew { background: #8B1F34; color: #FFFFFF; border: none; font-weight: 600;
    border-radius: 8px; padding: 7px 12px; }
QPushButton#convNew:hover { background: #A52A44; }
QPushButton#convNew:pressed { background: #6E1729; }
QPushButton#convNew[attention="true"] { background: #A52A44; font-weight: 700; }
QPushButton#iconBtn { background: transparent; border: 1px solid transparent; border-radius: 8px;
    padding: 6px 8px; color: #46546B; }
QPushButton#iconBtn:hover { background: #EAF0F8; border-color: #DCE1E8; }
QPushButton#iconBtn:pressed { background: #E2E9F2; }
"""


class CrawlWorker(QThread):
    progress = Signal(int, int, str)
    log = Signal(str)
    done = Signal(int)
    error = Signal(str)

    def __init__(self, max_pages, per_site=40, depth=2, download_files=True):
        super().__init__()
        self.max_pages = max_pages
        self.per_site = per_site
        self.depth = depth
        self.download_files = download_files
        self._crawler = None

    def stop(self):
        if self._crawler is not None:
            self._crawler.stop()

    def run(self):
        try:
            from src.crawler import Crawler
            self._crawler = Crawler()
            n = self._crawler.crawl(
                config.SEED_URLS, max_pages=self.max_pages,
                max_depth=self.depth, max_pages_per_site=self.per_site,
                download_files=self.download_files,
                progress=lambda d, t, u: self.progress.emit(d, t, u))
            self.done.emit(n)
        except Exception as e:
            self.error.emit(str(e))


class EngineClient(QObject):
    """GUI 与独立引擎子进程的通信客户端（subprocess + 读取线程 + JSON 行协议）。

    引擎进程内加载 torch/faiss/llama 并做重计算，GUI 进程只保留 Qt，
    因此既不冲突，也不会因 GIL 被占而卡顿。
    """

    ready = Signal(dict)
    chunk = Signal(str, str)          # context_id, text
    sources = Signal(str, list)       # context_id, sources
    done = Signal(dict)               # dict 含 context_id
    failed = Signal(str)        # 引擎级故障（进程退出/启动失败）
    query_error = Signal(str, str)   # context_id, message
    eval_log = Signal(str)
    eval_summary = Signal(dict)
    eval_comparison = Signal(dict)
    eval_rows = Signal(list)
    eval_done = Signal()
    eval_failed = Signal(str)
    index_log = Signal(str)
    index_done = Signal(int)
    index_error = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._qid = 0
        self._stopping = False
        self._lock = threading.Lock()
        self._proc = None
        self._start()

    def _start(self):
        engine = os.path.join(config.BASE_DIR, "legacy", "engine.py")
        errlog = os.path.join(config.LOG_DIR, "engine_stderr.log")
        try:
            os.makedirs(config.LOG_DIR, exist_ok=True)
            self._err_fh = open(errlog, "wb")
        except Exception:
            self._err_fh = subprocess.DEVNULL
        try:
            self._proc = subprocess.Popen(
                [sys.executable, engine],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=self._err_fh, bufsize=0,
            )
        except Exception as e:
            self.failed.emit(f"引擎启动失败：{e}")
            return
        threading.Thread(target=self._reader, daemon=True).start()

    def _close_err_fh(self):
        fh = getattr(self, "_err_fh", None)
        if fh is not None and fh is not subprocess.DEVNULL:
            try:
                fh.close()
            except Exception:
                pass

    def _reader(self):
        proc = self._proc
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", "ignore").strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                ev = obj.get("ev")
                if ev == "ready":
                    self.ready.emit(obj)
                elif ev == "chunk":
                    self.chunk.emit(obj.get("context_id", ""), obj.get("text", ""))
                elif ev == "sources":
                    self.sources.emit(obj.get("context_id", ""), obj.get("sources", []))
                elif ev == "done":
                    self.done.emit(obj)
                elif ev == "error":
                    self.query_error.emit(obj.get("context_id", ""),
                                          obj.get("message", "查询出错"))
                elif ev == "fatal":
                    self.failed.emit(obj.get("message", "引擎启动失败"))
                elif ev == "eval_log":
                    self.eval_log.emit(obj.get("text", ""))
                elif ev == "eval_summary":
                    self.eval_summary.emit(obj.get("summary", {}))
                elif ev == "eval_comparison":
                    self.eval_comparison.emit(obj.get("summary", {}))
                elif ev == "eval_rows":
                    self.eval_rows.emit(obj.get("rows", []))
                elif ev == "eval_done":
                    self.eval_done.emit()
                elif ev == "eval_error":
                    self.eval_failed.emit(obj.get("message", "评估出错"))
                elif ev == "index_log":
                    self.index_log.emit(obj.get("text", ""))
                elif ev == "index_done":
                    self.index_done.emit(int(obj.get("count", 0)))
                elif ev == "index_error":
                    self.index_error.emit(obj.get("message", "索引构建出错"))
        except Exception as e:
            if not self._stopping:
                self.failed.emit(f"引擎读取异常：{e}")
        if not self._stopping:
            self.failed.emit("引擎进程已退出")

    def ask(self, text, conversation_id=None, context_id=None, history=None):
        with self._lock:
            self._qid += 1
            qid = self._qid
            context_id = context_id or f"ctx_{qid}"
            req = {"cmd": "query", "id": qid, "text": text,
                   "conversation_id": conversation_id,
                   "context_id": context_id,
                   "history": history or []}
            try:
                self._proc.stdin.write(
                    (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
                self._proc.stdin.flush()
            except Exception as e:
                self.query_error.emit(context_id, f"发送失败：{e}")
            return context_id

    def run_eval(self, path=None):
        with self._lock:
            try:
                msg = json.dumps({"cmd": "eval", "path": path}, ensure_ascii=False) + "\n"
                self._proc.stdin.write(msg.encode("utf-8"))
                self._proc.stdin.flush()
            except Exception as e:
                self.eval_failed.emit(f"评估启动失败：{e}")

    def run_index(self):
        with self._lock:
            try:
                self._proc.stdin.write(b'{"cmd":"index"}\n')
                self._proc.stdin.flush()
            except Exception as e:
                self.index_error.emit(f"索引构建启动失败：{e}")

    def cancel(self, context_id=None):
        """请求引擎停止当前生成（可指定 context_id，避免误杀新请求）。"""
        with self._lock:
            try:
                req = {"cmd": "cancel"}
                if context_id:
                    req["context_id"] = context_id
                self._proc.stdin.write(
                    (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
                self._proc.stdin.flush()
            except Exception:
                pass

    def stop(self):
        self._stopping = True
        try:
            self._proc.stdin.write(b'{"cmd":"quit"}\n')
            self._proc.stdin.flush()
        except Exception:
            pass
        try:
            self._proc.terminate()
        except Exception:
            pass
        self._close_err_fh()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("南邮 RAG 问答 · Qwen3-0.6B")
        self.resize(1120, 760)
        self.setMinimumSize(1040, 700)

        self._history = []          # [{type?, q, a, sources, error, streaming, done}]
        # 会话状态（持久化由 src.conversation 负责）
        self.current_conv_id = None
        self._current_context_id = None
        self._turn_count = 0
        # context_id -> {"conv_id": 会话, "turn": 轮次 dict}；切换会话后仍保留，
        # 让迟到的 chunk/done 能按 context_id 落回原会话的那一轮
        self._turn_index = {}
        self._generating = False    # 发送/停止按钮的当前状态
        self._crawl_worker = None
        # 引擎子进程上报的检索/生成能力（None=未知）
        self._engine_dense = None
        self._engine_llm = None
        self._engine_ready = False
        self._idx_size = self._read_idx_size()

        # 流式渲染节流：最多约 12 次/秒重绘对话，避免界面卡顿
        self._render_timer = QTimer(self)
        self._render_timer.setInterval(80)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._flush_stream)

        # 回答安全超时（GUI 侧兜底；引擎侧已有生成超时）
        self._answer_timer = QTimer(self)
        self._answer_timer.setSingleShot(True)
        self._answer_timer.setInterval(int((config.LLM_TIMEOUT + 15) * 1000))
        self._answer_timer.timeout.connect(self._on_answer_timeout)

        # 页面标题（校徽 + 标题 + 装饰线）
        hrow = QHBoxLayout()
        hrow.setSpacing(10)
        logo = QLabel()
        logo_pix = self._logo_pixmap(52)
        logo.setPixmap(logo_pix)
        logo.setFixedSize(logo_pix.width() + 2, logo_pix.height() + 2)
        logo.setAlignment(Qt.AlignCenter)
        logo.setToolTip("南京邮电大学校徽")
        hrow.addWidget(logo)
        header = QLabel(
            "南京邮电大学校园信息 RAG 问答系统"
            "<span style='font-size:12px;color:#5A6678;font-weight:400;'>"
            "（本地 Qwen3-0.6B）</span>")
        header.setObjectName("pageTitle")
        header.setTextFormat(Qt.RichText)
        hrow.addWidget(header)
        hrow.addStretch(1)

        central = QWidget()
        cl = QVBoxLayout(central)
        cl.setContentsMargins(14, 10, 14, 10)
        cl.setSpacing(8)
        cl.addLayout(hrow)
        accent = QFrame()
        accent.setObjectName("accentLine")
        accent.setFixedHeight(2)
        cl.addWidget(accent)
        self.setWindowIcon(self._logo_icon())

        tabs = QTabWidget()
        tabs.addTab(self._build_qa_tab(), "智能问答")
        tabs.addTab(self._build_collect_tab(), "数据采集")
        tabs.addTab(self._build_eval_tab(), "测试评估")
        cl.addWidget(tabs, 1)
        self.setCentralWidget(central)

        self.status = self.statusBar()
        self.status.setSizeGripEnabled(False)
        self._refresh_status()
        # 状态栏每 2s 刷新（内存/索引实时变化）
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(2000)
        self._status_timer.timeout.connect(self._refresh_status)
        self._status_timer.start()

        # 启动独立引擎子进程：模型在子进程后台加载，GUI 不被阻塞
        self.engine = EngineClient(self)
        self.engine.ready.connect(self._on_engine_ready)
        self.engine.chunk.connect(self._on_chunk)
        self.engine.sources.connect(self._on_sources)
        self.engine.done.connect(self._on_answer_done)
        self.engine.query_error.connect(self._on_answer_error)
        self.engine.failed.connect(self._on_engine_failed)
        self.engine.eval_log.connect(self.eval_log.appendPlainText)
        self.engine.eval_summary.connect(self._show_summary)
        self.engine.eval_comparison.connect(self._show_comparison)
        self.engine.eval_rows.connect(self._show_rows)
        self.engine.eval_done.connect(self._on_eval_done)
        self.engine.eval_failed.connect(self._on_eval_failed)
        self.engine.index_log.connect(self.log.appendPlainText)
        self.engine.index_done.connect(self._on_index_done)
        self.engine.index_error.connect(self._on_index_failed)

        # 启动恢复最近会话（引擎未就绪也能浏览历史）
        self._restore_last_conversation()

    # ---------------- 状态 ----------------
    @staticmethod
    def _make_logo_pixmap(size=64):
        """用 QPainter 绘制南邮校徽风格徽标（离线、无外部图片依赖）。"""
        pix = QPixmap(size, size)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        m = max(2, size // 12)
        ring = max(2, size // 14)
        # 外圈 + 白底
        p.setPen(QPen(QColor("#8B1F34"), ring))
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(m, m, size - 2 * m, size - 2 * m)
        # “南邮”（小尺寸只放这两个字，保证清晰）
        f1 = QFont("Microsoft YaHei UI")
        f1.setPixelSize(max(10, int(size * 0.34)))
        f1.setBold(True)
        p.setFont(f1)
        p.setPen(QColor("#8B1F34"))
        dy = int(size * 0.06) if size >= 96 else 0
        p.drawText(pix.rect().adjusted(0, -dy, 0, -dy),
                   Qt.AlignHCenter | Qt.AlignVCenter, "南邮")
        # 大尺寸时补 “NJUPT”
        if size >= 96:
            f2 = QFont("Segoe UI")
            f2.setPixelSize(max(7, int(size * 0.11)))
            f2.setBold(True)
            p.setFont(f2)
            p.drawText(pix.rect().adjusted(0, int(size * 0.30), 0, int(size * 0.30)),
                       Qt.AlignHCenter | Qt.AlignVCenter, "NJUPT")
        p.end()
        return pix

    @staticmethod
    def _logo_pixmap(height=46):
        """优先加载官方校徽；资源缺失时回退到程序化徽标。"""
        if os.path.exists(LOGO_ASSET):
            pix = QPixmap(LOGO_ASSET)
            if not pix.isNull():
                return pix.scaledToHeight(height, Qt.SmoothTransformation)
        return MainWindow._make_logo_pixmap(height)

    @staticmethod
    def _logo_icon():
        """窗口图标：优先官方校徽。"""
        if os.path.exists(LOGO_ASSET):
            pix = QPixmap(LOGO_ASSET)
            if not pix.isNull():
                return QIcon(pix)
        return QIcon(MainWindow._make_logo_pixmap(64))

    @staticmethod
    def _send_icon(size=36):
        """发送图标：白色纸飞机（与主色按钮搭配，无需外部资源）。"""
        pix = QPixmap(size, size)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        s = float(size)
        pts = [QPointF(s * 0.90, s * 0.50), QPointF(s * 0.10, s * 0.14),
               QPointF(s * 0.46, s * 0.50), QPointF(s * 0.10, s * 0.86)]
        p.drawPolygon(QPolygonF(pts))
        p.end()
        return QIcon(pix)

    @staticmethod
    def _stop_icon(size=36):
        """停止图标：白色圆角方块。"""
        pix = QPixmap(size, size)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        s = float(size)
        p.drawRoundedRect(QRectF(s * 0.30, s * 0.30, s * 0.40, s * 0.40),
                          s * 0.07, s * 0.07)
        p.end()
        return QIcon(pix)

    @staticmethod
    def _read_idx_size():
        docs_path = os.path.join(config.INDEX_DIR, "docs.jsonl")
        if not os.path.exists(docs_path):
            return 0
        try:
            with open(docs_path, "r", encoding="utf-8") as f:
                return sum(1 for _ in f)
        except Exception:
            return 0

    def _refresh_status(self):
        if not self._engine_ready:
            mode, gen = "引擎加载中…", "引擎加载中…"
        else:
            mode = "混合检索" if self._engine_dense else "仅BM25(降级)"
            gen = "Qwen3就绪" if self._engine_llm else "抽取式(降级)"
        mem = memory_usage_mb()
        self.status.showMessage(
            f"离线可运行  ·  检索：{mode}  ·  生成：{gen}"
            f"  ·  索引：{self._idx_size} 块{'（未构建）' if not self._idx_size else ''}"
            f"  ·  内存：{mem:.0f} MB")

    def _on_engine_ready(self, meta):
        self._engine_ready = True
        self._engine_dense = bool(meta.get("dense"))
        self._engine_llm = bool(meta.get("llm"))
        self._set_generating(False)
        self._enable_input()
        self._refresh_status()
        if not self._engine_llm:
            self._append_system_note("⚠️ 本地大模型未能加载，已降级为抽取式回答。")

    def _on_engine_failed(self, msg):
        self._engine_ready = False
        self._set_generating(False)
        self._append_system_note(f"⚠️ 引擎异常：{msg}")
        self._refresh_status()

    def _append_system_note(self, text):
        """系统提示：独立的 system 气泡（中性浅琥珀、居中、斜体小字），
        与“助手出错”的红色气泡区分开。"""
        self._history.append({"type": "system", "text": text, "done": True})
        self._render_history(force_bottom=True)

    def _show_error(self, msg):
        QMessageBox.critical(self, "运行出错", msg)
        for b in (self.btn_crawl, self.btn_eval):
            b.setEnabled(True)
        self.btn_ask.setEnabled(self._engine_ready)
        self.btn_stop_crawl.setEnabled(False)
        self._refresh_status()

    # ---------------- Tab1 数据采集 ----------------
    def _build_collect_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)

        # 上半区：爬取设置 + 进度条；下半区：日志。中间边界可上下拖动。
        top = QWidget()
        tl = QVBoxLayout(top)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(8)

        g = QGroupBox("爬取设置")
        gl = QVBoxLayout(g)

        r1 = QHBoxLayout()
        r1.addWidget(QLabel("最大页数："))
        self.sp_pages = QSpinBox()
        self.sp_pages.setRange(1, 500)
        self.sp_pages.setValue(config.CRAWL_MAX_PAGES)
        r1.addWidget(self.sp_pages)
        r1.addWidget(QLabel("每站点页数："))
        self.sp_per_site = QSpinBox()
        self.sp_per_site.setRange(5, 200)
        self.sp_per_site.setValue(config.CRAWL_MAX_PAGES_PER_SITE)
        r1.addWidget(self.sp_per_site)
        r1.addWidget(QLabel("深度："))
        self.sp_depth = QSpinBox()
        self.sp_depth.setRange(1, 3)
        self.sp_depth.setValue(config.CRAWL_MAX_DEPTH)
        r1.addWidget(self.sp_depth)
        self.cb_files = QCheckBox("下载附件")
        self.cb_files.setChecked(config.CRAWL_DOWNLOAD_FILES)
        self.cb_files.setToolTip("下载 PDF / Word / Excel 等附件并抽取文本")
        r1.addWidget(self.cb_files)
        r1.addStretch(1)
        self.btn_crawl = QPushButton("开始采集")
        self.btn_crawl.setObjectName("primary")
        self.btn_crawl.setMinimumHeight(34)
        self.btn_crawl.clicked.connect(self._start_crawl)
        r1.addWidget(self.btn_crawl)
        self.btn_stop_crawl = QPushButton("停止采集")
        self.btn_stop_crawl.setMinimumHeight(34)
        self.btn_stop_crawl.setEnabled(False)
        self.btn_stop_crawl.clicked.connect(self._stop_crawl)
        r1.addWidget(self.btn_stop_crawl)
        # 构建索引按钮：界面禁用（避免误覆盖现有索引），需在命令行运行 scripts/build_index.py
        self.btn_index = QPushButton("构建索引")
        self.btn_index.setMinimumHeight(34)
        self.btn_index.setEnabled(False)
        self.btn_index.setToolTip("界面已禁用索引重建；如需重建请在命令行运行 python scripts/build_index.py")
        self.btn_index.clicked.connect(self._start_index)
        r1.addWidget(self.btn_index)
        gl.addLayout(r1)

        hint = QLabel(f"种子站点：{len(config.SEED_URLS)} 个（限 njupt.edu.cn 域名），采集日志见下方")
        hint.setObjectName("caption")
        gl.addWidget(hint)
        tl.addWidget(g)

        self.pb = QProgressBar()
        self.pb.setRange(0, 100)
        self.pb.setValue(0)
        self.pb.setFormat("%p%")
        tl.addWidget(self.pb)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setPlaceholderText("采集日志将显示在这里…")

        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        split.addWidget(top)
        split.addWidget(self.log)
        split.setSizes([180, 380])
        lay.addWidget(split, 1)

        seeds = "\n".join(f"{u}  ({c})" for u, c in config.SEED_URLS)
        self.log.appendPlainText("种子站点：\n" + seeds + "\n")
        return w

    def _start_crawl(self):
        self.btn_crawl.setEnabled(False)
        self.btn_stop_crawl.setEnabled(True)
        self.pb.setValue(0)
        self._crawl_worker = CrawlWorker(
            self.sp_pages.value(),
            per_site=self.sp_per_site.value(),
            depth=self.sp_depth.value(),
            download_files=self.cb_files.isChecked())
        self._crawl_worker.progress.connect(
            lambda d, t, u: (self.pb.setValue(int(d * 100 / max(1, t))),
                             self.log.appendPlainText(f"[{d}/{t}] {u}")))
        self._crawl_worker.done.connect(self._on_crawl_done)
        self._crawl_worker.error.connect(self._show_error)
        self._crawl_worker.start()

    def _stop_crawl(self):
        self.btn_stop_crawl.setEnabled(False)
        self.log.appendPlainText("正在停止采集（当前页面处理完即退出）...")
        if self._crawl_worker is not None:
            self._crawl_worker.stop()

    def _on_crawl_done(self, n):
        self.btn_stop_crawl.setEnabled(False)
        self.log.appendPlainText(
            f"采集结束，共抓取 {n} 页。如需重建索引，请在命令行运行 python scripts/build_index.py")
        self.btn_crawl.setEnabled(True)
        self.pb.setValue(100)

    def _start_index(self):
        # 界面已禁用索引重建：避免误点覆盖现有索引
        self._append_system_note(
            "界面已禁用索引重建，避免误覆盖现有索引；如需重建请在命令行运行 "
            "python scripts/build_index.py")

    def _on_index_done(self, n):
        self.log.appendPlainText(f"索引构建完成：{n} 个分块。")
        self._idx_size = n
        self.btn_crawl.setEnabled(True)
        self._refresh_status()

    def _on_index_failed(self, msg):
        self.log.appendPlainText(f"索引构建出错：{msg}")
        self.btn_crawl.setEnabled(True)

    # ---------------- Tab2 智能问答（聊天式 + 会话栏） ----------------
    def _build_qa_tab(self):
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        hsplit = QSplitter(Qt.Horizontal)
        hsplit.setChildrenCollapsible(False)

        # ---------------- 左侧：会话栏 ----------------
        left = QWidget()
        left.setObjectName("convSidebar")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(6, 6, 6, 6)
        ll.setSpacing(6)

        tb = QHBoxLayout()
        tb.setSpacing(4)
        self.btn_new_conv = QPushButton("＋ 新建")
        self.btn_new_conv.setObjectName("convNew")
        self.btn_new_conv.setToolTip("新建对话")
        self.btn_new_conv.setMinimumHeight(32)
        self.btn_new_conv.clicked.connect(self._new_conversation)
        tb.addWidget(self.btn_new_conv)
        self.btn_rename_conv = QPushButton("重命名")
        self.btn_rename_conv.setObjectName("iconBtn")
        self.btn_rename_conv.setToolTip("重命名当前对话")
        self.btn_rename_conv.clicked.connect(self._rename_conversation)
        tb.addWidget(self.btn_rename_conv)
        self.btn_del_conv = QPushButton("删除")
        self.btn_del_conv.setObjectName("iconBtn")
        self.btn_del_conv.setToolTip("删除当前对话")
        self.btn_del_conv.clicked.connect(self._delete_conversation)
        tb.addWidget(self.btn_del_conv)
        self.btn_export_conv = QPushButton("导出")
        self.btn_export_conv.setObjectName("iconBtn")
        self.btn_export_conv.setToolTip("导出为 Markdown")
        self.btn_export_conv.clicked.connect(self._export_conversation)
        tb.addWidget(self.btn_export_conv)
        ll.addLayout(tb)

        self.conv_search = QLineEdit()
        self.conv_search.setObjectName("convSearch")
        self.conv_search.setPlaceholderText("搜索对话…")
        self.conv_search.setClearButtonEnabled(True)
        self.conv_search.textChanged.connect(lambda _: self._refresh_conv_list())
        ll.addWidget(self.conv_search)

        self.conv_list = QListWidget()
        self.conv_list.setObjectName("convList")
        self.conv_list.setSpacing(1)
        self.conv_list.itemSelectionChanged.connect(self._on_conv_selected)
        ll.addWidget(self.conv_list, 1)

        self.lbl_turn_info = QLabel("")
        self.lbl_turn_info.setObjectName("caption")
        ll.addWidget(self.lbl_turn_info)
        hsplit.addWidget(left)

        # ---------------- 右侧：对话区 ----------------
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(4, 4, 4, 4)
        rl.setSpacing(6)

        self.chat = ChatView()
        rl.addWidget(self.chat, 1)

        # 引用来源：默认整栏隐藏，仅在点击某轮“查看来源”时打开
        self.src_box = QGroupBox("本轮引用来源")
        self.src_box.setObjectName("sourceBox")
        self.src_box.setCheckable(True)
        self.src_box.setChecked(False)
        gl = QVBoxLayout(self.src_box)
        gl.setContentsMargins(10, 8, 10, 10)
        self.src_table = QTableWidget(0, 4)
        self.src_table.setHorizontalHeaderLabels(["编号", "来源", "URL", "相似度"])
        self.src_table.verticalHeader().setVisible(False)
        self.src_table.verticalHeader().setDefaultSectionSize(34)
        self.src_table.setAlternatingRowColors(True)
        self.src_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.src_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.src_table.setMouseTracking(True)
        self.src_table.setMinimumHeight(110)
        self.src_table.setTextElideMode(Qt.ElideMiddle)
        hdr = self.src_table.horizontalHeader()
        hdr.setStretchLastSection(False)
        hdr.setSectionsClickable(True)
        hdr.setSectionResizeMode(0, QHeaderView.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.Interactive)
        hdr.setSectionResizeMode(2, QHeaderView.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.Interactive)
        self.src_table.setColumnWidth(0, 44)
        self.src_table.setColumnWidth(1, 130)
        self.src_table.setColumnWidth(3, 60)
        self.src_table.cellClicked.connect(self._on_src_click)
        self.src_table.cellEntered.connect(self._on_src_enter)
        gl.addWidget(self.src_table)
        self.src_box.toggled.connect(self.src_table.setVisible)
        self.src_table.setVisible(False)
        self.src_box.setVisible(False)   # 默认隐藏整栏
        rl.addWidget(self.src_box)

        # 输入框：圆角边框内包含文本区 + 发送/新建按钮
        self.input_box = QFrame()
        self.input_box.setObjectName("inputBox")
        box_lay = QVBoxLayout(self.input_box)
        box_lay.setContentsMargins(10, 8, 10, 8)
        box_lay.setSpacing(4)

        self.q_input = ChatInput()
        self.q_input.setObjectName("chatInput")
        self.q_input.setFrameShape(QFrame.NoFrame)
        self.q_input.setPlaceholderText("输入问题，回车发送；Shift+回车换行")
        self.q_input.setMinimumHeight(52)
        self.q_input.setMaximumHeight(110)
        self.q_input.submit.connect(self._ask)
        self.q_input.focus_changed.connect(self._on_input_focus)
        box_lay.addWidget(self.q_input, 1)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.addStretch(1)
        self.btn_ask = QPushButton()
        self.btn_ask.setObjectName("primary")
        self.btn_ask.setFixedSize(46, 36)
        self.btn_ask.setIcon(self._send_icon())
        self.btn_ask.setIconSize(QSize(18, 18))
        self.btn_ask.setToolTip("发送（Enter）")
        self.btn_ask.setAccessibleName("发送")
        self.btn_ask.setEnabled(False)
        self.btn_ask.clicked.connect(self._on_send_stop)
        btn_row.addWidget(self.btn_ask)
        self.btn_clear = QPushButton("删除对话")
        self.btn_clear.setMinimumWidth(88)
        self.btn_clear.setMinimumHeight(36)
        self.btn_clear.clicked.connect(self._delete_conversation)
        btn_row.addWidget(self.btn_clear)
        box_lay.addLayout(btn_row)
        rl.addWidget(self.input_box)

        hsplit.addWidget(right)
        hsplit.setSizes([250, 850])
        hsplit.setStretchFactor(0, 0)
        hsplit.setStretchFactor(1, 1)
        lay.addWidget(hsplit, 1)
        return w

    # ---------------- 会话管理 ----------------
    def _restore_last_conversation(self):
        try:
            convs = conv_store.list_conversations()
        except Exception:
            convs = []
        if convs:
            self._switch_conversation(convs[0]["id"])
        else:
            self._new_conversation()
        self._refresh_conv_list()

    def _refresh_conv_list(self):
        kw = self.conv_search.text().strip() if hasattr(self, "conv_search") else ""
        try:
            convs = (conv_store.search_conversations(kw) if kw
                     else conv_store.list_conversations())
        except Exception:
            convs = []
        self.conv_list.blockSignals(True)
        self.conv_list.clear()
        if not convs:
            hint = QListWidgetItem("暂无对话，点「＋ 新建」开始")
            hint.setFlags(Qt.NoItemFlags)
            self.conv_list.addItem(hint)
            self.conv_list.blockSignals(False)
            return
        for c in convs:
            item = QListWidgetItem()
            item.setData(Qt.UserRole, c["id"])
            widget = QWidget()
            widget.setObjectName("convItem")
            wl = QVBoxLayout(widget)
            wl.setContentsMargins(10, 7, 10, 7)
            wl.setSpacing(2)
            title = QLabel(c["title"])
            title.setObjectName("convTitle")
            title.setWordWrap(False)
            meta = QLabel(f"{c['turn_count']} 轮 · {str(c['updated_at'])[5:16]}")
            meta.setObjectName("convMeta")
            wl.addWidget(title)
            wl.addWidget(meta)
            item.setSizeHint(widget.sizeHint())
            self.conv_list.addItem(item)
            self.conv_list.setItemWidget(item, widget)
            if c["id"] == self.current_conv_id:
                item.setSelected(True)
        self.conv_list.blockSignals(False)

    def _on_conv_selected(self):
        items = self.conv_list.selectedItems()
        if not items:
            return
        cid = items[0].data(Qt.UserRole)
        if cid and cid != self.current_conv_id:
            self._switch_conversation(cid)

    def _register_turn(self, conv_id, turn):
        cid = turn.get("context_id")
        if cid:
            self._turn_index[cid] = {"conv_id": conv_id, "turn": turn}

    def _find_turn(self, context_id):
        """按 context_id 找到轮次及其所属会话（切换会话后仍可用）。"""
        entry = self._turn_index.get(context_id)
        if entry is not None:
            return entry["conv_id"], entry["turn"]
        if self._history and self._history[-1].get("context_id") == context_id:
            return self.current_conv_id, self._history[-1]
        return None, None

    def _finalize_pending(self, turn, reason="cancelled"):
        """把未完成的轮次明确收尾；占位符绝不写进数据库。"""
        if turn is None or turn.get("done"):
            return
        a = (turn.get("a") or "").strip()
        if _is_placeholder(a):
            a = TURN_CANCELLED_EMPTY if reason == "cancelled" else TURN_UNFINISHED
        else:
            a = a + (TURN_CANCELLED_PARTIAL if reason == "cancelled" else TURN_UNFINISHED)
        turn["a"] = a
        turn["streaming"] = False
        turn["done"] = True
        turn["cancelled"] = (reason == "cancelled")
        cid = turn.get("context_id")
        if cid:
            try:
                conv_store.finish_turn(cid, a,
                                       sources=turn.get("sources", []),
                                       cancelled=(reason == "cancelled"))
            except Exception:
                pass

    def _cancel_inflight(self):
        """取消在途请求并明确收尾该轮（切换/新建/删除会话前统一调用）。"""
        cid = self._current_context_id
        if cid:
            try:
                self.engine.cancel(cid)
            except Exception:
                pass
            _, turn = self._find_turn(cid)
            self._finalize_pending(turn, "cancelled")
        self._answer_timer.stop()
        self._current_context_id = None
        self._set_generating(False)

    def _switch_conversation(self, cid):
        """切换会话。

        不打断在途生成：正在生成的轮次在后台继续跑，chunk/done 按 context_id
        落回原会话那一轮；切回时能直接看到完整答案。
        """
        self.current_conv_id = cid
        turns = conv_store.load_turns(cid)
        self._history = []
        for t in turns:
            if t.get("status") == "superseded":
                continue
            ctx = t.get("id")
            existing = self._turn_index.get(ctx)
            if existing is not None and not existing["turn"].get("done"):
                # 该轮仍在生成：复用内存里的同一 dict，保留已收到的部分答案
                turn = existing["turn"]
            else:
                a = t.get("answer", "") or ""
                # 占位符/空答案统一显示为明确状态，避免永远“正在检索并生成…”
                if _is_placeholder(a):
                    a = (TURN_CANCELLED_EMPTY if t.get("status") == "cancelled"
                         else TURN_UNFINISHED)
                turn = {
                    "type": "turn",
                    "q": t.get("question", ""), "a": a,
                    "sources": t.get("sources", []),
                    "error": t.get("status") == "error",
                    "cancelled": t.get("status") == "cancelled",
                    "streaming": False, "done": True,
                    "context_id": ctx,
                }
            self._history.append(turn)
            self._register_turn(cid, turn)
        conv = conv_store.get_conversation(cid)
        self._turn_count = conv["turn_count"] if conv else len(self._history)
        self._render_history(force_bottom=True)
        # 切换会话后回填最后一轮的来源，便于直接点开查看
        last_src = self._history[-1].get("sources") if self._history else []
        self._fill_sources(last_src or [])
        # 恢复“本会话”自己的生成状态（别的会话在生成不影响这里）
        inflight = None
        for t in reversed(self._history):
            if not t.get("done"):
                inflight = t
                break
        self._current_context_id = inflight.get("context_id") if inflight else None
        self._set_generating(bool(inflight))
        self._update_turn_info()
        self._enable_input()

    def _new_conversation(self):
        # 新建会话同样不打断其他会话的生成
        cid = conv_store.create_conversation("新对话")
        self._switch_conversation(cid)
        self._refresh_conv_list()
        if hasattr(self, "q_input"):
            self.q_input.setFocus()

    def _rename_conversation(self):
        if not self.current_conv_id:
            return
        conv = conv_store.get_conversation(self.current_conv_id)
        old = conv["title"] if conv else "新对话"
        title, ok = QInputDialog.getText(self, "重命名对话", "新标题：", text=old)
        if ok and title.strip():
            conv_store.rename_conversation(self.current_conv_id, title.strip())
            self._refresh_conv_list()

    def _delete_conversation(self):
        if not self.current_conv_id:
            return
        ans = QMessageBox.question(self, "删除对话", "确定删除当前对话？此操作不可恢复。")
        if ans != QMessageBox.Yes:
            return
        self._cancel_inflight()
        conv_store.delete_conversation(self.current_conv_id)
        convs = conv_store.list_conversations()
        if convs:
            self._switch_conversation(convs[0]["id"])
        else:
            self._new_conversation()
        self._refresh_conv_list()

    def _export_conversation(self):
        if not self.current_conv_id:
            return
        try:
            path = conv_store.export_markdown(self.current_conv_id)
            QMessageBox.information(self, "导出成功", f"已导出到：\n{path}")
        except Exception as e:
            QMessageBox.warning(self, "导出失败", str(e))

    def _delete_turn(self, turn):
        """删除单个轮次（用于清理“已取消/未完成”的轮次）。"""
        cid = (turn or {}).get("context_id")
        if not cid:
            return
        if QMessageBox.question(self, "删除该轮", "确定删除这一轮问答？") != QMessageBox.Yes:
            return
        try:
            conv_store.delete_turn(cid)
        except Exception:
            pass
        self._turn_index.pop(cid, None)
        self._switch_conversation(self.current_conv_id)

    def _update_turn_info(self):
        if not hasattr(self, "lbl_turn_info"):
            return
        self.lbl_turn_info.setText(
            f"本对话 {self._turn_count}/{config.MAX_TURNS_PER_CONVERSATION} 轮")

    def _enable_input(self):
        if not hasattr(self, "q_input"):
            return
        over = self._turn_count >= config.MAX_TURNS_PER_CONVERSATION
        self.q_input.setEnabled(not over)
        self.q_input.setPlaceholderText(
            "已达本对话轮数上限，请点「＋ 新建」开启新对话" if over
            else "输入问题，回车发送；Shift+回车换行")
        self.btn_ask.setEnabled(bool(self._engine_ready) and not over)
        # 达到上限时高亮“新建”按钮，引导用户开新对话
        if hasattr(self, "btn_new_conv"):
            self.btn_new_conv.setProperty("attention", bool(over))
            self.btn_new_conv.style().unpolish(self.btn_new_conv)
            self.btn_new_conv.style().polish(self.btn_new_conv)

    def _on_send_stop(self):
        """单一按钮：空闲时发送，生成中时停止。"""
        if self._generating:
            self._stop_answer()
        else:
            self._ask()

    def _on_input_focus(self, focused):
        """输入框获得/失去焦点时，给外层圆角容器切换高亮边框。"""
        self.input_box.setProperty("focused", focused)
        self.input_box.style().unpolish(self.input_box)
        self.input_box.style().polish(self.input_box)

    def _set_generating(self, on):
        """切换发送/停止图标与按钮状态。"""
        self._generating = on
        self.btn_ask.setProperty("generating", on)
        self.btn_ask.style().unpolish(self.btn_ask)
        self.btn_ask.style().polish(self.btn_ask)
        self.btn_ask.setIcon(self._stop_icon() if on else self._send_icon())
        self.btn_ask.setToolTip("停止生成" if on else "发送（Enter）")
        self.btn_ask.setAccessibleName("停止" if on else "发送")
        self.btn_ask.setEnabled(bool(self._engine_ready))

    def _ask(self):
        q = self.q_input.toPlainText().strip()
        if not q:
            return
        if self._generating:
            return  # 生成中回车不新开一轮，避免旧轮卡在 streaming
        if not self._engine_ready:
            self._append_system_note("引擎仍在加载中，请稍候再提问…")
            return
        if len(q) > config.MAX_QUESTION_CHARS:
            self._append_system_note(
                f"问题过长（{len(q)} 字），请控制在 {config.MAX_QUESTION_CHARS} 字以内。")
            return
        if not self.current_conv_id:
            self._new_conversation()
        if self._turn_count >= config.MAX_TURNS_PER_CONVERSATION:
            self._append_system_note("已达本对话轮数上限，请点「＋ 新建」开启新对话。")
            return
        context_id = conv_store.new_context_id()
        seq = conv_store.append_turn(self.current_conv_id, q, context_id)
        if seq is None:
            self._append_system_note("已达本对话轮数上限，请点「＋ 新建」开启新对话。")
            return
        history = conv_store.get_history(self.current_conv_id)
        self._turn_count += 1
        self.q_input.clear()  # 发送后立即清空输入框
        turn = {"type": "turn", "q": q, "a": TURN_PLACEHOLDER,
                "sources": [], "error": False,
                "streaming": True, "done": False,
                "context_id": context_id}
        self._history.append(turn)
        self._register_turn(self.current_conv_id, turn)
        self._current_context_id = context_id
        self._render_history(force_bottom=True)
        self._set_generating(True)
        self._clear_sources()
        self._answer_timer.start()  # 安全超时兜底
        self._update_turn_info()
        self.engine.ask(q, self.current_conv_id, context_id, history)

    def _stop_answer(self):
        """用户点击“停止”：请求引擎中止当前生成。"""
        self.engine.cancel(self._current_context_id)
        self.btn_ask.setEnabled(False)
        # 保留 _answer_timer 作为兜底：若引擎未回 done，超时后自动复位按钮
        self._answer_timer.start()

    def _on_answer_timeout(self):
        """GUI 侧安全超时：引擎长时间无响应时强制收尾。"""
        cid = self._current_context_id
        if cid:
            try:
                self.engine.cancel(cid)
            except Exception:
                pass
            conv_id, turn = self._find_turn(cid)
            if turn is not None and not turn.get("done"):
                turn["error"] = True
                turn["streaming"] = False
                turn["done"] = True
                turn["a"] = "⚠️ 回答超时，已停止。请重试或换个问法。"
                try:
                    conv_store.fail_turn(cid, "timeout")
                except Exception:
                    pass
                if conv_id == self.current_conv_id:
                    self._render_history()
        self._answer_timer.stop()
        self._current_context_id = None
        self._set_generating(False)
        self._refresh_status()

    def _on_chunk(self, context_id, piece):
        conv_id, turn = self._find_turn(context_id)
        if turn is None:
            return
        if turn.get("done"):
            return  # 已收尾（取消/完成）的轮次不再追加迟到的 chunk
        if turn.get("streaming"):
            turn["a"] = ""
            turn["streaming"] = False
        turn["a"] += piece
        # 只有该轮属于当前会话且是最后一条时才刷新界面
        if (conv_id == self.current_conv_id
                and self._history and self._history[-1] is turn):
            if not self._render_timer.isActive():
                self._render_timer.start()

    def _fill_sources(self, sources, show=False):
        """把一组来源渲染到可点击的来源表。

        show=False（默认）：只填充、不打开面板（回答完成/切换会话时保持隐藏）；
        show=True：由“查看来源”按钮触发，填充并展开面板。
        """
        sources = sources or []
        self.src_table.setRowCount(len(sources))
        for i, s in enumerate(sources):
            sid = QTableWidgetItem(f"[{s.get('id', i + 1)}]")
            sid.setTextAlignment(Qt.AlignCenter)
            title = s.get("title", "")
            title_item = QTableWidgetItem(title)
            title_item.setToolTip(title)
            url = s.get("url", "")
            local = s.get("local_path", "") or ""
            is_file = bool(s.get("is_file"))
            use_local = bool(config.SHOW_LOCAL_SOURCE and is_file and local)
            disp = local if use_local else url
            tip = (f"本地文件：{os.path.abspath(os.path.join(config.RAW_DIR, local))}\n原网页：{url}"
                   if use_local else url)
            url_item = QTableWidgetItem(disp)
            url_item.setForeground(QColor(C_LINK))
            url_item.setToolTip(tip)
            url_item.setData(Qt.UserRole, ("file", local) if use_local else ("url", url))
            try:
                sc = float(s.get("score", 0))
            except (TypeError, ValueError):
                sc = 0.0
            score_item = QTableWidgetItem(f"{sc:.3f}")
            if sc >= 0.75:
                score_item.setForeground(QColor(C_OK))
            elif sc >= 0.5:
                score_item.setForeground(QColor(C_WARN))
            else:
                score_item.setForeground(QColor(C_ERR))
            score_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.src_table.setItem(i, 0, sid)
            self.src_table.setItem(i, 1, title_item)
            self.src_table.setItem(i, 2, url_item)
            self.src_table.setItem(i, 3, score_item)
        if hasattr(self, "src_box"):
            if show and sources:
                self.src_box.setVisible(True)
                self.src_box.setChecked(True)
                self.src_table.setVisible(True)
            else:
                self.src_box.setChecked(False)
                self.src_table.setVisible(False)
                self.src_box.setVisible(False)

    def _on_sources(self, context_id, sources):
        conv_id, turn = self._find_turn(context_id)
        if turn is None and self._history:
            conv_id, turn = self.current_conv_id, self._history[-1]
        if turn is not None:
            turn["sources"] = sources
        if conv_id == self.current_conv_id:
            self._fill_sources(sources)

    def _on_src_click(self, row, col):
        if col != 2:
            return
        it = self.src_table.item(row, col)
        if not it:
            return
        data = it.data(Qt.UserRole)
        if data and data[0] == "file" and data[1]:
            path = data[1] if os.path.isabs(data[1]) else os.path.join(config.RAW_DIR, data[1])
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        elif it.text():
            QDesktopServices.openUrl(QUrl(it.text()))

    def _on_src_enter(self, row, col):
        if col == 2:
            self.src_table.viewport().setCursor(Qt.PointingHandCursor)
        else:
            self.src_table.viewport().unsetCursor()

    def _on_answer_done(self, meta):
        self._render_timer.stop()
        self._answer_timer.stop()
        cid = meta.get("context_id")
        conv_id, turn = self._find_turn(cid)
        if turn is None:
            return
        final = meta.get("answer")
        faithful = meta.get("faithful", True)
        # 优先用引擎回传的完整答案；否则保留已流式文本；占位符绝不保留
        if final:
            turn["a"] = final
        elif _is_placeholder(turn.get("a")):
            turn["a"] = (TURN_CANCELLED_EMPTY if meta.get("cancelled")
                         else TURN_UNFINISHED)
        else:
            turn["a"] = clean_answer(turn.get("a", ""))
        if not faithful and "已拦截" not in turn["a"]:
            turn["a"] += "（注：生成内容缺乏资料依据，已拦截）"
        if meta.get("cancelled") and "已取消" not in turn["a"] and "已停止" not in turn["a"]:
            turn["a"] += "（已停止）"
        turn["streaming"] = False
        turn["done"] = True
        turn["cancelled"] = bool(meta.get("cancelled"))
        turn["insufficient"] = meta.get("insufficient", False)
        turn["extractive"] = meta.get("extractive", False)
        # 落库：用该轮自己的 context_id，落到它所属会话的那一轮
        if cid:
            try:
                conv_store.finish_turn(
                    cid, turn["a"],
                    sources=turn.get("sources", []),
                    insufficient=meta.get("insufficient", False),
                    faithful=faithful,
                    extractive=meta.get("extractive", False),
                    top_score=meta.get("top_score"),
                    cancelled=meta.get("cancelled", False))
            except Exception:
                pass
        self._maybe_set_title(turn.get("q", ""), conv_id)
        if conv_id == self.current_conv_id:
            self._render_history()
            self._set_generating(False)
            self._update_turn_info()
        self._refresh_status()
        self._refresh_conv_list()

    def _maybe_set_title(self, q, conv_id=None):
        conv_id = conv_id or self.current_conv_id
        try:
            conv = conv_store.get_conversation(conv_id)
            if conv and (conv.get("title") in ("新对话", "", None)):
                conv_store.rename_conversation(conv_id, (q or "新对话")[:20])
        except Exception:
            pass

    def _on_answer_error(self, context_id, msg):
        self._render_timer.stop()
        self._answer_timer.stop()
        conv_id, turn = self._find_turn(context_id)
        if turn is not None:
            turn["error"] = True
            turn["streaming"] = False
            turn["done"] = True
            turn["a"] = f"⚠️ 出错：{msg}"
        if context_id:
            try:
                conv_store.fail_turn(context_id, msg)
            except Exception:
                pass
        if conv_id == self.current_conv_id:
            self._render_history()
            self._set_generating(False)
        self._refresh_status()

    def _clean_for_display(self, text):
        text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL)
        return re.sub(r"</?think>", "", text).strip()

    def _render_history(self, force_bottom=False):
        sb = self.chat.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 4
        self.chat.clear_messages()
        for t in self._history:
            if t.get("type") == "system":
                self.chat.add_system(t.get("text", ""))
                continue
            self.chat.add_user(t.get("q", ""))
            a = self._clean_for_display(t.get("a", ""))
            # 占位符/空答案：生成中显示“正在检索…”，已收尾则显示明确状态
            if _is_placeholder(a):
                a = "正在检索并生成…" if t.get("streaming") else TURN_UNFINISHED
            # 历史轮次带上来源，便于点开
            self.chat.add_assistant(a, error=bool(t.get("error")),
                                    sources=t.get("sources"),
                                    on_sources=lambda s: self._fill_sources(s, show=True),
                                    on_delete=(lambda tt=t: self._delete_turn(tt)))
        if force_bottom or at_bottom:
            self.chat.scroll_to_bottom()

    def _flush_stream(self):
        if not self._history:
            return
        self.chat.update_last_assistant(
            self._clean_for_display(self._history[-1].get("a", "")))

    def _clear_history(self):
        self._render_timer.stop()
        self._answer_timer.stop()
        self._history = []
        self.chat.clear_messages()
        self._clear_sources()
        self.q_input.clear()
        if self._generating:
            self.engine.cancel()
        self._set_generating(False)

    def _clear_sources(self):
        self.src_table.setRowCount(0)
        if hasattr(self, "src_box"):
            self.src_box.setChecked(False)
            self.src_table.setVisible(False)
            self.src_box.setVisible(False)

    def closeEvent(self, event):
        try:
            self.engine.stop()
        except Exception:
            pass
        super().closeEvent(event)

    # ---------------- Tab3 测试评估 ----------------
    def _build_eval_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)

        row = QHBoxLayout()
        self._last_eval_summary = {}
        self._last_eval_comparison = {}
        self._last_eval_rows = []
        self.btn_eval = QPushButton("开始评估")
        self.btn_eval.setObjectName("primary")
        self.btn_eval.setMinimumHeight(34)
        self.btn_eval.setToolTip("运行测试集主评估 + 对照实验")
        self.btn_eval.clicked.connect(self._run_eval)
        row.addWidget(self.btn_eval)

        self.btn_export_eval = QPushButton("导出 Excel")
        self.btn_export_eval.setMinimumHeight(34)
        self.btn_export_eval.setEnabled(False)
        self.btn_export_eval.setToolTip("将主评估、对照实验与逐题结果导出为 Excel，便于写入报告")
        self.btn_export_eval.clicked.connect(self._export_eval_excel)
        row.addWidget(self.btn_export_eval)
        row.addStretch(1)
        lay.addLayout(row)

        # 日志 / 主评估 / 对照实验 / 逐题结果 四段，边界均可上下拖动
        self.eval_log = QPlainTextEdit()
        self.eval_log.setReadOnly(True)
        self.eval_log.setMaximumBlockCount(2000)
        self.eval_log.setPlaceholderText("评估日志将显示在这里…")

        self.summary_hint = self._empty_hint()
        self.summary_table = QTableWidget(0, 2)
        self.summary_table.setHorizontalHeaderLabels(["指标", "数值"])
        self._setup_eval_table(self.summary_table)
        self._make_columns_resizable(self.summary_table, [320, 160])

        self.cmp_hint = self._empty_hint()
        self.cmp_table = QTableWidget(0, 3)
        self.cmp_table.setHorizontalHeaderLabels(["方案", "分词F1均值", "来源命中率"])
        self._setup_eval_table(self.cmp_table)
        self._make_columns_resizable(self.cmp_table, [320, 260, 260])

        self.qa_hint = self._empty_hint()
        self.qa_table = ProportionalTable([28, 24, 38, 10])
        self.qa_table.setHorizontalHeaderLabels(["问题", "参考答案", "生成答案", "F1"])
        self._setup_eval_table(self.qa_table)
        self.qa_table.setWordWrap(True)
        self.qa_table.apply_widths()

        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        split.addWidget(self.eval_log)
        split.addWidget(self._eval_pane("主评估指标（混合 RAG）", self.summary_hint, self.summary_table))
        split.addWidget(self._eval_pane("对照实验", self.cmp_hint, self.cmp_table))
        split.addWidget(self._eval_pane("逐题结果", self.qa_hint, self.qa_table))
        split.setSizes([150, 180, 150, 280])
        lay.addWidget(split, 1)
        return w

    @staticmethod
    def _eval_pane(title, hint, table):
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(4)
        bl.addWidget(MainWindow._section_label(title))
        bl.addWidget(hint)
        bl.addWidget(table, 1)
        return box

    @staticmethod
    def _section_label(text):
        lab = QLabel(text)
        lab.setObjectName("sectionTitle")
        return lab

    @staticmethod
    def _empty_hint(text="点击上方按钮运行评估，结果将显示在这里"):
        lab = QLabel(text)
        lab.setObjectName("emptyHint")
        lab.setAlignment(Qt.AlignCenter)
        return lab

    @staticmethod
    def _setup_eval_table(table):
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(36)
        table.setAlternatingRowColors(True)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)

    @staticmethod
    def _make_columns_resizable(table, widths):
        """列边界可拖动：全部 Interactive，末列拉伸填满，其余给初始宽度。"""
        h = table.horizontalHeader()
        h.setSectionsClickable(True)
        h.setStretchLastSection(True)
        for i in range(table.columnCount()):
            h.setSectionResizeMode(i, QHeaderView.Interactive)
        for i, w in enumerate(widths[:table.columnCount()]):
            table.setColumnWidth(i, w)

    def _set_eval_hints(self, visible, text=None):
        for lab in (self.summary_hint, self.cmp_hint, self.qa_hint):
            if text:
                lab.setText(text)
            lab.setVisible(visible)

    def _run_eval(self):
        if not self._engine_ready:
            self._append_system_note("引擎仍在加载中，请稍候再评估…")
            return
        self.btn_eval.setEnabled(False)
        self.btn_eval.setText("评估中…")
        self.btn_export_eval.setEnabled(False)
        self._last_eval_summary = {}
        self._last_eval_comparison = {}
        self._last_eval_rows = []
        self.eval_log.clear()
        for t in (self.summary_table, self.cmp_table, self.qa_table):
            t.setRowCount(0)
        self._set_eval_hints(True, "评估进行中，请稍候…")
        self.engine.run_eval()

    def _on_eval_done(self):
        self.btn_eval.setEnabled(True)
        self.btn_eval.setText("开始评估")
        self.btn_export_eval.setEnabled(bool(self._last_eval_rows or self._last_eval_summary))
        self._set_eval_hints(False)
        self._refresh_status()

    def _on_eval_failed(self, msg):
        self.btn_eval.setEnabled(True)
        self.btn_eval.setText("开始评估")
        self.btn_export_eval.setEnabled(False)
        self._set_eval_hints(True)
        self.eval_log.appendPlainText(f"评估出错：{msg}")
        self._refresh_status()

    def _export_eval_excel(self):
        """把当前评估结果导出为 Excel（汇总/逐题/对照/说明）。"""
        if not self._last_eval_summary and not self._last_eval_rows:
            QMessageBox.information(self, "暂无结果", "请先运行一次测试评估，再导出 Excel。")
            return
        default = os.path.join(
            config.REPORT_DIR, f"测试评估_{time.strftime('%Y%m%d_%H%M')}.xlsx")
        path, _ = QFileDialog.getSaveFileName(
            self, "导出测试评估 Excel", default, "Excel 工作簿 (*.xlsx)")
        if not path:
            return
        try:
            from src.evaluate import export_excel
            out = export_excel(
                {"summary": self._last_eval_summary, "rows": self._last_eval_rows},
                path,
                comparison=self._last_eval_comparison or None,
                meta={
                    "生成时间": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "测试集": "tests/testset.json（16 题）",
                    "样本数": len(self._last_eval_rows),
                    "模型": "Qwen3-0.6B Q8_0 + bge-small-zh-v1.5",
                },
            )
            self.eval_log.appendPlainText(f"已导出 Excel：{out}")
            QMessageBox.information(self, "导出完成", f"已导出：\n{out}")
        except Exception as e:
            QMessageBox.critical(self, "导出失败", f"Excel 导出失败：\n{e}")

    @staticmethod
    def _score_text(v):
        try:
            return f"{float(v):.3f}"
        except (TypeError, ValueError):
            return str(v)

    def _show_summary(self, s):
        self._last_eval_summary = dict(s or {})
        self.summary_hint.setVisible(False)
        self.summary_table.setRowCount(len(s))
        for i, (k, v) in enumerate(s.items()):
            self.summary_table.setItem(i, 0, QTableWidgetItem(str(k)))
            item = QTableWidgetItem(self._score_text(v))
            item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.summary_table.setItem(i, 1, item)

    def _show_comparison(self, c):
        self._last_eval_comparison = dict(c or {})
        self.cmp_hint.setVisible(False)
        labels = {"norag": "无检索（纯LLM）", "bm25": "仅BM25", "dense": "仅稠密向量", "hybrid": "混合RAG"}
        self.cmp_table.setRowCount(len(c))
        for i, (k, v) in enumerate(c.items()):
            self.cmp_table.setItem(i, 0, QTableWidgetItem(labels.get(k, k)))
            for col, key in ((1, "f1_avg"), (2, "source_hit_avg")):
                item = QTableWidgetItem(self._score_text(v.get(key, "")))
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.cmp_table.setItem(i, col, item)

    def _show_rows(self, rows):
        self._last_eval_rows = list(rows or [])
        self.qa_hint.setVisible(False)
        self.qa_table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            q = QTableWidgetItem(r.get("question", ""))
            g = QTableWidgetItem(r.get("gold", ""))
            p = QTableWidgetItem(r.get("pred", ""))
            p.setToolTip(r.get("pred", ""))
            f = QTableWidgetItem(self._score_text(r.get("f1", "")))
            f.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.qa_table.setItem(i, 0, q)
            self.qa_table.setItem(i, 1, g)
            self.qa_table.setItem(i, 2, p)
            self.qa_table.setItem(i, 3, f)
        self.qa_table.resizeRowsToContents()
        self.qa_table.apply_widths()


def main():
    app = QApplication(sys.argv)
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyleSheet(QSS)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
