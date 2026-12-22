# -*- coding: utf-8 -*-
"""独立引擎进程：加载索引/词向量/大模型并在独立进程中应答查询。

由 GUI 通过 QProcess 以子进程启动，进程内**不加载 Qt**，从根本上规避
Windows 上 Qt 与 torch/llama 原生库的冲突；重计算隔离在独立进程，GUI 不再卡顿。

通信协议：stdin / stdout 逐行 JSON。
  请求: {"cmd":"query","id":1,"text":"..."} / {"cmd":"quit"}
  响应: {"ev":"ready","dense":bool,"llm":bool,"index":int}
        {"ev":"chunk","id":1,"text":"..."}
        {"ev":"sources","id":1,"sources":[...]}
        {"ev":"done","id":1,"insufficient":bool,"extractive":bool}
        {"ev":"error","id":1,"message":"..."}
        {"ev":"fatal","message":"..."}
"""
import os
import sys
import json
import threading

# 项目根（config.py / src/ 所在目录）：legacy/ 的上一级
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

# 统一 UTF-8，避免中文 Windows 下 stdout 默认 GBK 导致乱码
for _s in (sys.stdout, sys.stdin):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def run_eval(pipe, path, emit):
    """在引擎进程内执行测试集评估与对照实验（避免 GUI 进程加载 torch/llama）。"""
    import config
    from src.evaluate import load_testset, evaluate, run_comparison
    path = path or os.path.join(config.BASE_DIR, "tests", "testset.json")
    testset = load_testset(path)
    emit({"ev": "eval_log", "text": f"测试集 {len(testset)} 题，开始主评估..."})
    ev = evaluate(pipe, testset,
                  progress=lambda i, n, q: emit({"ev": "eval_log",
                                                 "text": f"[{i + 1}/{n}] {q}"}))
    emit({"ev": "eval_summary", "summary": ev["summary"]})
    emit({"ev": "eval_rows", "rows": ev["rows"]})
    if pipe.llm is not None:
        emit({"ev": "eval_log", "text": "主评估完成，运行对照实验..."})
        cmp = run_comparison(pipe.retriever, pipe.llm, testset)
        emit({"ev": "eval_comparison", "summary": cmp["summary"]})
    else:
        emit({"ev": "eval_log", "text": "（大模型不可用，跳过对照实验）"})
    emit({"ev": "eval_done"})


def run_index(pipe, emit):
    """在引擎进程内重建检索索引（同样避免 GUI 进程加载 torch）。"""
    from src.preprocess import build_documents, load_documents
    from src.embedding import get_embedder
    from src.retriever import Retriever

    emit({"ev": "index_log", "text": "数据分块中..."})
    build_documents(progress=lambda i, t, u: emit({"ev": "index_log",
                                                   "text": f"[{i}/{t}] {u}"}))
    docs = load_documents()
    emit({"ev": "index_log", "text": f"共 {len(docs)} 个分块，加载词向量模型并编码..."})
    emb = get_embedder()
    ret = Retriever().build(docs, embedder=emb)
    ret.save()
    # 新索引立即替换到当前流水线，后续提问即可使用
    pipe.retriever = ret
    emit({"ev": "index_done", "count": ret.size})


def main():
    from src.rag import get_pipeline, dense_available, llm_available
    try:
        pipe = get_pipeline()
    except Exception as e:
        emit({"ev": "fatal", "message": str(e)})
        return
    emit({"ev": "ready", "dense": bool(dense_available()),
          "llm": bool(llm_available()), "index": pipe.retriever.size})

    emit_lock = threading.Lock()
    cur = {"cancel": None, "context_id": None, "thread": None}

    def emit_locked(obj):
        with emit_lock:
            emit(obj)

    def run_query(qid, text, cancel_ev, context_id=None, history=None):
        try:
            res = pipe.answer(text, stream=True, cancel_event=cancel_ev, history=history)
            if "stream" in res:
                stream = res["stream"]
                try:
                    for piece in stream:
                        if cancel_ev.is_set():
                            break
                        emit_locked({"ev": "chunk", "id": qid, "context_id": context_id,
                                     "text": piece})
                finally:
                    # 关键：取消/提前结束时显式关闭生成器，释放 llama 上下文，
                    # 否则下一条请求会与它并发，导致回答被截断
                    try:
                        stream.close()
                    except Exception:
                        pass
                st = res.get("state") or {}
                emit_locked({"ev": "sources", "id": qid, "context_id": context_id,
                             "sources": res.get("sources", [])})
                emit_locked({"ev": "done", "id": qid, "context_id": context_id,
                             "insufficient": not st.get("faithful", True),
                             "answer": st.get("final"),
                             "faithful": st.get("faithful", True),
                             "cancelled": st.get("cancelled", False) or cancel_ev.is_set(),
                             "timeout": st.get("timeout", False)})
            else:
                emit_locked({"ev": "chunk", "id": qid, "context_id": context_id,
                             "text": res["answer"]})
                emit_locked({"ev": "sources", "id": qid, "context_id": context_id,
                             "sources": res.get("sources", [])})
                emit_locked({"ev": "done", "id": qid, "context_id": context_id,
                             "insufficient": res.get("insufficient", False),
                             "answer": res.get("answer"),
                             "extractive": res.get("extractive", False),
                             "faithful": True})
        except Exception as e:
            emit_locked({"ev": "error", "id": qid, "context_id": context_id,
                         "message": str(e)})

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        cmd = req.get("cmd")
        if cmd == "quit":
            break
        if cmd == "cancel":
            cid = req.get("context_id")
            if cur["cancel"] is not None and (not cid or cid == cur.get("context_id")):
                cur["cancel"].set()
            continue
        if cmd == "eval":
            try:
                run_eval(pipe, req.get("path"), emit_locked)
            except Exception as e:
                emit_locked({"ev": "eval_error", "message": str(e)})
            continue
        if cmd == "index":
            try:
                run_index(pipe, emit_locked)
            except Exception as e:
                emit_locked({"ev": "index_error", "message": str(e)})
            continue
        if cmd != "query":
            continue
        qid = req.get("id")
        text = req.get("text", "")
        context_id = req.get("context_id") or f"ctx_{qid}"
        history = req.get("history") or None
        # 若有上一个查询在跑：先取消，并等待它真正收尾（释放 llama 上下文），
        # 再启动新查询；否则两条请求会并发共用同一个 Llama 实例，回答会被截断。
        if cur["cancel"] is not None:
            cur["cancel"].set()
        old = cur.get("thread")
        if old is not None and old.is_alive():
            old.join(timeout=8)
        ev = threading.Event()
        cur["cancel"] = ev
        cur["context_id"] = context_id
        t = threading.Thread(target=run_query,
                             args=(qid, text, ev, context_id, history), daemon=True)
        cur["thread"] = t
        t.start()


if __name__ == "__main__":
    main()
