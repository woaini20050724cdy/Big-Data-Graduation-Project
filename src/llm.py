# -*- coding: utf-8 -*-
"""本地大模型封装：Qwen3-0.6B（llama.cpp / llama_cpp_python，纯 CPU）。

- 懒加载单例，控制 n_ctx / max_tokens / 线程数，适配 8GB 内存；
- 关闭 Qwen3 思考模式（/no_think），并剥离残余 <think> 块；
- 提供流式生成接口供 GUI 实时刷新；
- 完全不依赖外部模型服务，断网可运行。
"""
import os
import re
import threading

import config

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
# 冗余引导语：“因此，答案是：…” / “所以，答案为：…”（冒号可能缺失）
_LEAD_RE = re.compile(r"(因此|所以|综上|由此|故而|故)[，,]?\s*(答案是|答案为|回答是|答案就是)[：:]?\s*")
# 行首或句首的“答案：”“回答：”（去掉标签、保留内容）
_ANSWER_RE = re.compile(r"(^|[\n。.；;])\s*(答案|回答)\s*[：:]\s*")
# “引用资料[1]和[4]。这类多余引用话术
_REF_RE = re.compile(r"引用资料\s*(\[\d+\]\s*[和与,，、]?\s*)+[。.]?")
# 尾部孤立引用：“。[1][2]。” 或 “ [1].”
_TAIL_CITE_RE = re.compile(r"[\s。.；;]*(\[\d+\]\s*)+[。.]?\s*$")
# 答案前缀套话：“根据现有公开资料，…”（兼容开头空白/冒号/“显示”等变体）
_PREFIX_RE = re.compile(
    r"^\s*(?:根据现有公开资料|根据公开资料|根据现有资料|根据资料)(?:显示)?\s*[，,：:]?\s*")


def clean_answer(text: str) -> str:
    """清洗生成结果：剥离 think 块、前缀套话、冗余引导语、多余引用话术、尾部孤立引用。"""
    if not text:
        return text
    t = _THINK_RE.sub("", text)
    t = re.sub(r"</?think>", "", t)
    t = t.strip()
    t = _PREFIX_RE.sub("", t).lstrip("，,：: ")
    t = _LEAD_RE.sub("", t)
    t = _ANSWER_RE.sub(r"\1", t)
    t = _REF_RE.sub("", t)
    t2 = _TAIL_CITE_RE.sub("", t).strip()
    if t2:  # 避免把整段只有引用的答案清空
        t = t2
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


class LLM:
    def __init__(self, model_path=None):
        self.model_path = model_path or config.LLM_MODEL_PATH
        self._llm = None
        self._lock = threading.Lock()
        # 生成互斥：llama_context 不是线程安全的，任何时刻只允许一个生成
        self._gen_lock = threading.Lock()

    def load(self):
        if self._llm is None:
            with self._lock:
                if self._llm is None:
                    if not os.path.exists(self.model_path):
                        raise FileNotFoundError(
                            f"模型文件不存在：{self.model_path}\n"
                            f"请先运行 python scripts/download_models.py 下载模型。")
                    from llama_cpp import Llama
                    self._llm = Llama(
                        model_path=self.model_path,
                        n_ctx=config.LLM_N_CTX,
                        n_threads=config.LLM_N_THREADS,
                        n_batch=getattr(config, "LLM_N_BATCH", 512),
                        verbose=False,
                    )
        return self._llm

    @property
    def loaded(self):
        return self._llm is not None

    def _clean(self, text: str) -> str:
        return clean_answer(text)

    def generate_messages(self, messages, stream=False, max_tokens=None):
        """用完整 messages 生成（多轮对话用）。`/no_think` 只拼到最后一条 user 前。"""
        llm = self.load()
        msgs = [{"role": m.get("role", "user"), "content": m.get("content", "")}
                for m in messages]
        for i in range(len(msgs) - 1, -1, -1):
            if msgs[i]["role"] == "user":
                msgs[i]["content"] = "/no_think\n" + msgs[i]["content"]
                break
        kwargs = dict(
            messages=msgs,
            temperature=config.LLM_TEMPERATURE,
            top_p=config.LLM_TOP_P,
            top_k=config.LLM_TOP_K,
            repeat_penalty=config.LLM_REPEAT_PENALTY,
            max_tokens=max_tokens or config.LLM_MAX_TOKENS,
        )
        if stream:
            def gen():
                # 生成互斥：保证同一时刻只有一个 create_chat_completion 在跑
                with self._gen_lock:
                    # 流式过滤 Qwen3 的 <think>...</think> 思考块，只输出最终答案
                    pending = ""
                    in_think = False
                    for chunk in llm.create_chat_completion(stream=True, **kwargs):
                        delta = chunk["choices"][0].get("delta", {})
                        piece = delta.get("content", "")
                        if not piece:
                            continue
                        pending += piece
                        out = []
                        while pending:
                            if not in_think:
                                i = pending.find("<think>")
                                if i == -1:
                                    out.append(pending)
                                    pending = ""
                                else:
                                    if i > 0:
                                        out.append(pending[:i])
                                    pending = pending[i + len("<think>"):]
                                    in_think = True
                            else:
                                j = pending.find("</think>")
                                if j == -1:
                                    pending = ""
                                else:
                                    pending = pending[j + len("</think>"):]
                                    in_think = False
                        if out:
                            yield "".join(out)
            return gen()
        with self._gen_lock:
            out = llm.create_chat_completion(**kwargs)
        return self._clean(out["choices"][0]["message"]["content"])

    def generate(self, system, user, stream=False, max_tokens=None):
        """单轮薄封装（保持向后兼容）。"""
        return self.generate_messages(
            [{"role": "system", "content": system},
             {"role": "user", "content": user}],
            stream=stream, max_tokens=max_tokens)


_llm = None
_llm_lock = threading.Lock()


def get_llm():
    global _llm
    if _llm is None:
        with _llm_lock:
            if _llm is None:
                _llm = LLM()
    return _llm


def memory_usage_mb():
    """当前进程内存占用(MB)。psutil 优先，Windows 回退 ctypes。"""
    try:
        import psutil
        return psutil.Process().memory_info().rss / 1e6
    except Exception:
        pass
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]

        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        ctypes.windll.psapi.GetProcessMemoryInfo(
            ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
        return pmc.WorkingSetSize / 1e6
    except Exception:
        return 0.0
