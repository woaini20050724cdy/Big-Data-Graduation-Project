# -*- coding: utf-8 -*-
"""全局配置：路径、模型参数、检索参数、爬虫参数。

所有路径基于项目根目录动态计算，保证可移植；模型存 models/、数据存 data/。
"""
import os
import sys

# 关键：必须在导入 torch / faiss / llama_cpp 之前设置。
# torch 自带 libiomp5md.dll(Intel OpenMP)，与 conda/faiss 的 OpenMP 运行库同进程重复加载时，
# 会导致 c10.dll 初始化失败(WinError 1114) 或 llama.cpp 后端访问违例。此开关容忍重复加载。
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# 内置纯 Python 依赖（jieba），避免离线环境缺包
VENDOR_DIR = os.path.join(BASE_DIR, "vendor")
if VENDOR_DIR not in sys.path:
    sys.path.insert(0, VENDOR_DIR)

MODELS_DIR = os.path.join(BASE_DIR, "models")
DATA_DIR = os.path.join(BASE_DIR, "data")          # 只存学校相关资料
RAW_DIR = os.path.join(DATA_DIR, "raw")            # 采集的学校网页/附件
PROCESSED_DIR = os.path.join(DATA_DIR, "processed")
INDEX_DIR = os.path.join(DATA_DIR, "index")
STRUCTURED_DIR = os.path.join(DATA_DIR, "structured")  # 结构化表格/键值数据

DEV_DIR = os.path.join(BASE_DIR, "dev")            # 开发产物（报告/日志/备份）
REPORT_DIR = os.path.join(DEV_DIR, "reports")      # 评估/测试报告输出
LOG_DIR = os.path.join(DEV_DIR, "logs")            # 运行日志
BACKUP_DIR = os.path.join(DEV_DIR, "backups")      # 索引等备份

RUNTIME_DIR = os.path.join(BASE_DIR, "runtime")    # 运行期用户数据（聊天记录）
CONV_DB_PATH = os.path.join(RUNTIME_DIR, "conversations.db")
CONV_EXPORT_DIR = os.path.join(RUNTIME_DIR, "conversations")

# 实际推理模型：Qwen3-0.6B（Q8_0），适配 8GB 内存 / 纯 CPU。
LLM_MODEL_PATH = os.path.join(MODELS_DIR, "Qwen3-0.6B-Q8_0.gguf")
EMBED_MODEL_PATH = os.path.join(MODELS_DIR, "bge-small-zh-v1.5")

# ---------------- 大模型参数（针对 8GB 内存 / 纯 CPU 的保守值） ----------------
LLM_N_CTX = 8192          # 上下文长度（多轮+检索上下文；0.6B Q8 的 KV cache 很小，8GB 足够）
LLM_N_THREADS = 8         # 推理线程数（8 线程在多数 CPU 上最稳，过高会争用反而变慢）
LLM_N_BATCH = 512         # 批处理大小（预填充批，越大内存占用越高）
LLM_MAX_TOKENS = 320      # 最大输出长度（三段式详细回答够用，且控制时延）
EVAL_MAX_TOKENS = 256     # 评估时限制输出长度（答案通常很短，可显著提速）
EVAL_WORKERS = 1          # 评估并发进程数（>1 需多份模型常驻，内存足够时可用 2）
LLM_TEMPERATURE = 0.0     # 温度：事实问答取 0，降低随机性避免同一问题答案飘移
LLM_TOP_P = 0.9
LLM_TOP_K = 20
LLM_REPEAT_PENALTY = 1.1
LLM_TIMEOUT = 40          # 单次生成超时（秒）：超时保留已生成的部分答案并标注

# ---------------- 检索参数 ----------------
RETRIEVE_TOP_K = 3        # 送入大模型的上下文条数（3 块足够，且能显著缩短 prefill）
RETRIEVE_CANDIDATES = 20  # 两路召回后融合的候选数
CHUNK_SIZE = 420          # 分块长度（字符）
CHUNK_OVERLAP = 80        # 相邻块重叠（字符）
DENSE_WEIGHT = 0.6        # 混合检索中稠密向量的权重（BM25 占 0.4）
# REQ-01：废弃绝对分数阈值（SCORE_THRESHOLD/BM25_MIN_THRESHOLD）——dense 余弦对中文长句
# 几乎没有区分度（无关问题也能到 0.68）。统一用「核心词覆盖率」门控。
GATE_MIN_COVERAGE = 0.6   # 问题核心词在候选块中的覆盖率下限（判别题放宽到 0.5）
SHOW_LOCAL_SOURCE = True   # 附件来源显示本地文件路径（而非网页 URL）
INTENT_MODE = "rule"       # 意图路由模式：rule（纯规则，线上默认）/ hybrid（规则+LLM兜底）/ llm；由 settings.intent_mode 启动时覆盖

# ---------------- 对话历史 ----------------
# 路径已在文件顶部统一定义（RUNTIME_DIR 下），此处只保留行为参数
MAX_TURNS_PER_CONVERSATION = 30   # 每个会话最大提问数
MAX_HISTORY_TURNS = 4             # 送入模型的历史轮数（滑动窗口）
MAX_QUESTION_CHARS = 500          # 单次问题长度上限
MAX_PROMPT_CHARS = 5000           # system+history+context+question 总字符预算
HISTORY_ANSWER_CHARS = 140        # 历史答案回灌时的截断长度
HISTORY_REWRITE = True            # 追问是否拼接上一问做检索改写
MAX_CONVERSATIONS = 200           # 本地最多保留会话数（超出归档最旧）

# ---------------- 爬虫参数 ----------------
CRAWL_MAX_PAGES = 80      # 单次爬取页面上限（可控、不失控）
CRAWL_MAX_DEPTH = 2       # BFS 深度
CRAWL_DELAY = 0.4         # 礼貌延时（秒）
CRAWL_TIMEOUT = 15        # 单页/单文件超时（秒）
ALLOWED_DOMAINS = ("njupt.edu.cn",)  # 仅限校内域名，防止外链失控

CRAWL_MAX_PAGES_PER_SITE = 40   # 每个站点最多抓取页数（避免只深挖一两个站点）
CRAWL_MAX_FILES_PER_PAGE = 5    # 单页最多下载附件数（防止附件多的页面卡死）
CRAWL_MAX_FILES = 120           # 全局附件下载上限
CRAWL_MAX_PDF_MB = 20           # 超过该大小的 PDF 跳过解析，防止卡死
CRAWL_DOWNLOAD_FILES = True     # 是否下载附件（用户可改）

# 下载文件扩展名（可公开下载文件）
DOWNLOAD_EXTS = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".csv", ".rtf")

# ---------------- 爬虫种子（按主题） ----------------
SEED_URLS = [
    # 学校概况 / 信息公开
    ("https://www.njupt.edu.cn/", "学校主页"),
    ("https://xxgk.njupt.edu.cn/", "学校概况"),
    # 本科教学 / 教务处
    ("https://jwc.njupt.edu.cn/", "本科教学"),
    # 招生（本科 + 研究生）
    ("https://zs.njupt.edu.cn/", "招生"),
    ("https://yzb.njupt.edu.cn/", "招生"),
    # 图书馆服务
    ("https://lib.njupt.edu.cn/", "图书馆"),
    # 学生事务
    ("https://xsc.njupt.edu.cn/", "学生事务"),
    # 办事指南 / 规章制度
    ("https://gzzd.njupt.edu.cn/", "办事指南"),
    # 本科教学评估 / 质量报告
    ("https://pg.njupt.edu.cn/", "本科教学"),
]

# ---------------- 多源采集（REQ-10/11/15） ----------------
# 数据源分层：L1 学校官网 > L2 省考试院 > L3 阳光高考 > L4 新职业网 > L5 其他。
# 冲突仲裁按层级优先；外部源默认关闭（enabled=False），按需显式开启，
# 且强制 robots 检查、限速 ≥1.0s、单站 ≤20 页、配额日志、失败隔离。
SOURCE_SITES = [
    {"domain": "njupt.edu.cn", "name": "南京邮电大学官网", "level": "L1",
     "category": "学校官方", "enabled": True,
     "max_pages": CRAWL_MAX_PAGES, "delay": CRAWL_DELAY,
     "seeds": SEED_URLS, "link_keywords": []},
    {"domain": "jseea.cn", "name": "江苏省教育考试院", "level": "L2",
     "category": "招生数据", "enabled": False,
     "max_pages": 20, "delay": 1.5,
     "seeds": [("https://www.jseea.cn/", "招生数据")],
     "link_keywords": ["录取", "分数线", "投档", "普通高考", "本科"]},
    {"domain": "gaokao.chsi.com.cn", "name": "阳光高考", "level": "L3",
     "category": "招生数据", "enabled": False,
     "max_pages": 20, "delay": 1.5,
     "seeds": [("https://gaokao.chsi.com.cn/", "招生数据")],
     "link_keywords": ["南京邮电", "分数线", "录取", "院校库"]},
    {"domain": "ncss.cn", "name": "全国高校毕业生生源信息网", "level": "L4",
     "category": "就业数据", "enabled": False,
     "max_pages": 20, "delay": 1.5,
     "seeds": [("https://www.ncss.cn/", "就业数据")],
     "link_keywords": ["生源", "毕业生", "南京邮电", "就业质量"]},
]


def source_level_of(url: str) -> str:
    """按 SOURCE_SITES 判定 URL 的权威层级（未收录域 → L5）。"""
    from urllib.parse import urlparse
    host = (urlparse(url or "").hostname or "").lower()
    for s in SOURCE_SITES:
        if host == s["domain"] or host.endswith("." + s["domain"]):
            return s["level"]
    return "L5"


def enabled_source_domains() -> tuple:
    """当前启用采集的域名列表（供爬虫限域）。"""
    return tuple(s["domain"] for s in SOURCE_SITES if s.get("enabled"))
