# -*- coding: utf-8 -*-
"""检索模块：BM25（自实现，jieba 分词）+ 稠密向量(faiss) 的混合检索。

- 稠密向量：bge-small-zh-v1.5 编码 + faiss 内积索引（归一化后等价余弦）；
- 词法检索：Okapi BM25 + jieba 中文分词；
- 混合：分数归一化后加权融合（DENSE_WEIGHT 控制权重）；
- 索引持久化到 data/index/，离线可加载。
"""
import os
import math
import json
import pickle
from collections import defaultdict

import numpy as np

import config

try:
    import jieba
    for w in ["南京邮电大学", "南邮", "综合评价", "招生章程", "生师比", "教务处",
              "图书馆", "本科教学", "专任教师", "外聘教师", "折合教师", "学费",
              "住宿费", "实验教学中心", "录取", "专业", "学院", "校区",
              # 学生制度/政策领域词：避免“转专业”“综测”等被 jieba 切碎导致门控误拒
              "转专业", "学籍异动", "缓考", "重修", "补考", "免修", "推免", "保研",
              "综测", "综合素质测评", "德育考评", "智育测评", "奖助", "评优",
              "奖学金", "助学金", "学业奖学金", "国家奖学金", "励志奖学金",
              "助学贷款", "勤工助学", "绿色通道", "困难认定", "困难补助",
              "学分认定", "选课", "学分", "实验楼", "示范中心", "一流本科专业",
              "学生手册", "学籍管理", "学位授予", "违纪处分", "转专业管理办法"]:
        jieba.add_word(w)
except ImportError:
    jieba = None


def embed_text(doc: dict) -> str:
    """稠密编码输入：标题 + 正文。标题常含主题与年份（统计/名单/办法），
    正文往往只有表格数字，不拼标题时这类页面向量得分极低、检索不到。"""
    title = (doc.get("title") or "").strip()
    body = doc.get("text") or ""
    return (title + "\n" + body).strip() if title and title not in body[:40] else body


def tokenize(text: str):
    """中文分词（jieba），退化为字符 bigram。"""
    text = text.lower()
    if jieba is not None:
        return [t for t in jieba.lcut(text) if t.strip()]
    # 无 jieba 时：字符 bigram
    chars = [c for c in text if not c.isspace()]
    return ["".join(chars[i:i + 2]) for i in range(len(chars) - 1)] + chars


# 口语化提问的同义词扩展（提升 BM25 召回）
_SYNONYMS = {
    # 口语/简称/模糊问法 → 补全为可检索的词
    "南邮": ["南京邮电大学"],
    "是什么": ["简介", "概况", "介绍"],
    "怎么样": ["简介", "概况", "评价"],
    "介绍": ["简介", "概况"],
    "简单说说": ["简介", "概况"],
    "建立": ["成立", "创办", "创建", "建校"],
    "成立": ["建立", "创办", "创建", "建校"],
    "建校": ["成立", "创办", "建立"],
    "创办": ["成立", "建立", "创建"],
    "创建": ["成立", "建立", "创办"],
    "时间": ["年份", "哪一年", "何时"],
    "时候": ["时间", "年份"],
    "在哪": ["哪里", "地址", "位置", "校区"],
    "多少": ["几人", "数量", "几个"],
    "保研": ["推免", "推荐免试", "免试攻读"],
    "推免": ["推荐免试", "免试攻读", "推免生"],
}


_SCHOOL_NAMES = ("南京邮电大学", "南邮", "南邮大", "学校", "我校", "贵校")
_SCHOOL_TOPICS = ("校训", "校史", "校区", "招生", "学费", "住宿", "专业", "教师", "学生",
                  "图书", "就业", "考研", "章程", "录取", "分数", "计划", "宿舍", "食堂",
                  "课程", "教务", "实验", "学院", "校长", "领导", "精神", "校歌", "校徽",
                  "综合评价", "生师比", "外聘", "实验室", "面积")


def normalize_query(query: str) -> str:
    """主语省略补全：问题未提“南京邮电大学/南邮/学校”，但含校园主题词时补全主语。"""
    q = (query or "").strip()
    if not q:
        return q
    if any(n in q for n in _SCHOOL_NAMES):
        return q
    if any(t in q for t in _SCHOOL_TOPICS):
        return "南京邮电大学 " + q
    return q


# 口语/简称别名 → 官方用词（dense 与 BM25 同步归一；如 保研→推免/推荐免试）
_ALIASES = (
    ("保研", "推免 推荐免试"),
    ("综测", "综合素质测评"),
    ("大创", "大学生创新创业训练计划"),
)


def alias_query(query: str) -> str:
    """别名归一查询（供稠密编码与 BM25 共用）：原词保留，后接官方同义表述。"""
    q = query or ""
    extra = []
    for a, f in _ALIASES:
        if a in q:
            for w in f.split():
                if w not in q and w not in extra:
                    extra.append(w)
    return (q + " " + " ".join(extra)).strip() if extra else q


# “是什么/介绍/怎么样”会被扩成“简介/概况”，但制度类问题（条件/流程/名额…）不应扩：
# 否则 BM25 把“学院简介/学校简介”顶到最前，压掉真正的办法/名单页。
_OVERVIEW_SYN_KEYS = {"是什么", "怎么样", "介绍", "简单说说"}
_OVERVIEW_STOP = ("条件", "流程", "规定", "办法", "政策", "标准", "名额", "名单", "人数",
                  "多少", "时间", "材料", "申请", "要求", "怎么", "如何", "哪些", "程序",
                  "比例", "资格", "评审", "测评", "认定", "统计", "分数", "计划")


def expand_query(query: str) -> str:
    """对问题做主语补全 + 同义词扩展，返回扩展后的查询串（用于检索）。"""
    query = normalize_query(query)
    query = alias_query(query)
    skip_overview = any(k in query for k in _OVERVIEW_STOP)
    extra = []
    for k, syns in _SYNONYMS.items():
        if k in query:
            if k in _OVERVIEW_SYN_KEYS and skip_overview:
                continue
            for s in syns:
                if s not in query and s not in extra:
                    extra.append(s)
    return query + (" " + " ".join(extra) if extra else "")


class BM25:
    """Okapi BM25。"""

    def __init__(self, corpus_tokens, k1=1.5, b=0.75):
        self.k1 = k1
        self.b = b
        self.corpus_tokens = corpus_tokens
        self.doc_len = [len(d) for d in corpus_tokens]
        self.avgdl = sum(self.doc_len) / max(1, len(self.doc_len))
        self.df = defaultdict(int)
        for doc in corpus_tokens:
            for term in set(doc):
                self.df[term] += 1
        n = max(1, len(corpus_tokens))
        self.idf = {t: math.log(1 + (n - df + 0.5) / (df + 0.5))
                    for t, df in self.df.items()}
        # 词频表（构建时填充）
        self.freq = [defaultdict(int) for _ in corpus_tokens]
        for i, toks in enumerate(corpus_tokens):
            for t in toks:
                self.freq[i][t] += 1

    def scores(self, query_tokens):
        scores = np.zeros(len(self.corpus_tokens), dtype="float32")
        qtf = defaultdict(int)
        for t in query_tokens:
            qtf[t] += 1
        n = len(self.corpus_tokens)
        for t, qf in qtf.items():
            idf = self.idf.get(t, 0.0)
            if idf == 0.0:
                continue
            for i in range(n):
                f = self.freq[i].get(t, 0)
                if f:
                    denom = f + self.k1 * (1 - self.b + self.b * self.doc_len[i] / self.avgdl)
                    scores[i] += idf * qf * (f * (self.k1 + 1)) / denom
        return scores


class Retriever:
    def __init__(self, index_dir=None):
        self.index_dir = index_dir or config.INDEX_DIR
        self.docs = []
        self.bm25 = None
        self.faiss_index = None
        self.dense_matrix = None
        self.emb = None

    # ---------- 构建 ----------
    def build(self, docs, embedder=None, progress=None):
        self.docs = docs
        texts = [embed_text(d) for d in docs]
        # BM25 语料含标题：办法/统计/名单类问题常靠标题命中（正文多是表格与数字）
        corpus_tokens = [tokenize((d.get("title") or "") + " " + (d.get("text") or ""))
                         for d in docs]

        # BM25
        self.bm25 = BM25(corpus_tokens)

        # 稠密向量 + faiss
        if embedder is not None and texts:
            import faiss
            self.emb = embedder
            self.dense_matrix = embedder.encode_documents(texts, show_progress=False)
            dim = self.dense_matrix.shape[1]
            self.faiss_index = faiss.IndexFlatIP(dim)
            self.faiss_index.add(self.dense_matrix)
        if progress:
            progress(len(docs), len(docs), "索引构建完成")
        return self

    # ---------- 持久化 ----------
    def save(self):
        os.makedirs(self.index_dir, exist_ok=True)
        with open(os.path.join(self.index_dir, "docs.jsonl"), "w", encoding="utf-8") as f:
            for d in self.docs:
                f.write(json.dumps(d, ensure_ascii=False) + "\n")
        with open(os.path.join(self.index_dir, "bm25.pkl"), "wb") as f:
            pickle.dump(self.bm25, f)
        if self.faiss_index is not None:
            # faiss 的 C++ 文件 IO 在 Windows 中文路径下会失败，
            # 故只持久化稠密矩阵，加载时用 IndexFlatIP 快速重建（开销可忽略）。
            np.save(os.path.join(self.index_dir, "dense.npy"), self.dense_matrix)

    def load(self, embedder=None):
        """加载索引。embedder 为 None 时只加载 BM25(纯词法)，不触碰 faiss/torch。"""
        docs_path = os.path.join(self.index_dir, "docs.jsonl")
        if not os.path.exists(docs_path):
            return False
        self.docs = []
        with open(docs_path, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    self.docs.append(json.loads(line))
        bm25_path = os.path.join(self.index_dir, "bm25.pkl")
        if os.path.exists(bm25_path):
            with open(bm25_path, "rb") as f:
                self.bm25 = pickle.load(f)
        if embedder is not None:
            dense_path = os.path.join(self.index_dir, "dense.npy")
            if os.path.exists(dense_path):
                import faiss
                self.dense_matrix = np.load(dense_path)
                self.faiss_index = faiss.IndexFlatIP(self.dense_matrix.shape[1])
                self.faiss_index.add(self.dense_matrix)
        self.emb = embedder
        return True

    @property
    def size(self):
        return len(self.docs)

    # ---------- 检索 ----------
    def search(self, query, top_k=None):
        """返回 [(doc, score), ...]，score 为融合分（0~1，越高越相关）。

        采用“关键词(BM25)同义扩展 + 稠密语义”加权融合：
        查询先做同义扩展（如 建立≈成立），再分别用 BM25 与 bge 向量召回，
        各自按最大值归一化后加权，兼顾关键词精确匹配与语义泛化。
        """
        top_k = top_k or config.RETRIEVE_TOP_K
        if not self.docs:
            return []

        n = len(self.docs)
        qtokens = tokenize(expand_query(query))
        bm25_scores = self.bm25.scores(qtokens) if self.bm25 else np.zeros(n)
        bm25_norm = _normalize(bm25_scores)

        if self.faiss_index is not None and self.emb is not None:
            qv = self.emb.encode_queries([normalize_query(alias_query(query))])[0:1]
            k = min(n, config.RETRIEVE_CANDIDATES)
            dense_scores, dense_indices = self.faiss_index.search(qv, k)
            full_dense = np.zeros(n, dtype="float32")
            for rank in range(dense_scores.shape[1]):
                idx = int(dense_indices[0][rank])
                if 0 <= idx < n:
                    full_dense[idx] = dense_scores[0][rank]
            dense_norm = _normalize(full_dense)
        else:
            dense_norm = np.zeros(n, dtype="float32")

        fused = config.DENSE_WEIGHT * dense_norm + (1 - config.DENSE_WEIGHT) * bm25_norm

        # 标题命中加权：办法/统计/名单类页面主题全在标题里（正文多是表格/数字），
        # 仅靠正文 BM25 会被长文政策压住；按查询实词在标题中的命中数小幅加分。
        _title_stop = {"的", "了", "是", "和", "与", "在", "有", "多少", "什么", "怎么",
                       "如何", "哪些", "吗", "呢", "年", "人", "个", "几", "介绍", "是什么",
                       "怎么样", "简单说说", "几人", "数量", "几个"}
        q_title_terms = {t for t in qtokens if len(t) >= 2 and t not in _title_stop}
        if q_title_terms:
            for i, d in enumerate(self.docs):
                title = d.get("title") or ""
                if not title:
                    continue
                hit = sum(1 for t in q_title_terms if t in title)
                if hit:
                    fused[i] += min(hit, 4) * 0.08

        # 概述类模糊问题（简介/介绍/是什么/怎么样），且主体是学校时：
        # 把“学校简介/概况”页排到最前，避免被“南邮”命中的校歌/新闻页带偏。
        # 但若问题里带有明确主题词（校训/校区/招生...），说明是具体问题，不能强路由。
        _topic = ("校训", "校史", "校区", "招生", "学费", "住宿", "专业", "教师",
                  "学生", "图书", "就业", "考研", "章程", "录取", "分数", "计划",
                  "宿舍", "食堂", "课程", "教务", "实验", "学院", "校长", "领导",
                  "排名", "地址", "电话", "邮箱", "精神", "校歌", "校徽", "类型")
        # “推免的条件和流程是什么”不是“学校是什么”：制度/办事类实词出现时不做概述路由
        _detail = ("条件", "流程", "规定", "办法", "政策", "名额", "名单", "人数", "多少",
                   "时间", "材料", "申请", "要求", "怎么", "如何", "哪些", "程序", "比例",
                   "资格", "评审", "测评", "认定", "统计", "分数", "推免", "保研", "转专业",
                   "奖学金", "助学金", "选课", "学籍")
        _overview = (any(m in query for m in
                         ("是什么", "介绍", "怎么样", "概况", "简介", "简单说说", "简单介绍"))
                     and not any(t in query for t in _topic)
                     and not any(t in query for t in _detail))
        _about_school = any(k in query for k in ("南邮", "南京邮电大学", "学校", "我校", "贵校"))
        if _overview and _about_school:
            hi = float(fused.max()) + 0.05
            for i, d in enumerate(self.docs):
                title = d.get("title", "") or ""
                if "学校简介" in title or "学校概况" in title:
                    fused[i] = hi

        # 学校级指标问题（专任教师/招生专业/校区/在校生…）：提升「学校简介」权重，
        # 避免被「学院简介/新闻页」抢走上下文（如“专任教师”被学院简介命中）。
        _school_metrics = ("专任教师", "教职工", "招生专业", "在校生", "校区", "占地",
                           "建筑面积", "博士", "硕士", "一流学科")
        if any(m in query for m in _school_metrics) and _about_school:
            for i, d in enumerate(self.docs):
                title = d.get("title", "") or ""
                if "学校简介" in title or "学校概况" in title:
                    fused[i] += 0.30

        # 校训类问题：优先含完整校训正文的块，避免只命中导航里的“校标校训”链接
        if "校训" in query:
            for i, d in enumerate(self.docs):
                txt = d.get("text") or ""
                if "厚德" in txt and ("求是" in txt or "笃行" in txt):
                    fused[i] += 0.35

        order = np.argsort(-fused)[:top_k]
        results = []
        for idx in order:
            if fused[idx] <= 0:
                continue
            results.append((self.docs[idx], float(fused[idx])))
        return results

    def top_score(self, query):
        r = self.search(query, top_k=1)
        return r[0][1] if r else 0.0

    def raw_confidence(self, query):
        """返回原始(未归一化)置信度，用于“信息不足”判断。

        dense：top-1 稠密余弦相似度（归一化向量内积，天然落在 0~1，绝对置信度）；
        bm25：top-1 BM25 原始分（尺度非 [0,1]，仅作参考）；
        dense_enabled：是否启用了稠密检索（词向量/faiss 可用）。
        """
        if not self.docs:
            return {"dense": 0.0, "bm25": 0.0, "dense_enabled": False}
        qtokens = tokenize(expand_query(query))
        bm25_top = float(self.bm25.scores(qtokens).max()) if self.bm25 else 0.0
        dense_top = 0.0
        if self.faiss_index is not None and self.emb is not None:
            qv = self.emb.encode_queries([query])[0:1]
            s, _ = self.faiss_index.search(qv, 1)
            dense_top = float(s[0][0]) if s.shape[1] else 0.0
        return {"dense": dense_top, "bm25": bm25_top,
                "dense_enabled": self.faiss_index is not None and self.emb is not None}


def _normalize(scores: np.ndarray):
    """归一化到 [0,1]。"""
    if scores.size == 0:
        return scores
    mx = float(scores.max())
    if mx <= 0:
        return scores
    return scores / mx
