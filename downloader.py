#!/usr/bin/env python3
"""
网页图片批量下载工具（浏览器版）
- 使用本地 Chrome，支持 JS 渲染 / 懒加载 / 虚拟滚动 / 渐进式加载
- 两遍滚动：第一遍建目录树，第二遍等懒加载完成后填充图片
- 按页面多级标题生成嵌套目录结构
- 图片文件名体现所属子段落
- 详细日志输出 + 本地日志文件

用法: python downloader.py <网址> [保存目录] [--dry-run]
"""

import os
import re
import sys
import time
import hashlib
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout
    import requests
except ImportError:
    print("缺少依赖，请先运行: pip install playwright requests")
    sys.exit(1)

# Chrome 用户数据目录（用于保持登录状态）
# 如需登录后才能访问的页面，填写已登录的配置目录路径
CHROME_USER_DATA = "/Users/eric/Library/Application Support/Google/Chrome/Default"
# CHROME_USER_DATA = None  # 设为 None 则使用临时目录（不保留登录状态）

# 自动检测标题 class（实验性功能）
# 设为 True 时会自动分析页面中的标题 class）
AUTO_DETECT_HEADINGS = False

CHROME_PATHS = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
]

# 每步滚动像素
SCROLL_STEP_PX = 300

# 第一遍（建目录树）：每步等待网络空闲超时
PASS1_IDLE_TIMEOUT = 2000

# 第二遍（填充图片）：每步等待时间更长，确保懒加载完成
PASS2_IDLE_TIMEOUT = 4000
PASS2_EXTRA_SLEEP  = 0.5   # 每步额外固定等待（秒）

# 到达底部后额外等待时间（秒）
BOTTOM_WAIT = 10

# 网络沉默多少秒后认为图片全部加载完成
SETTLE_SECONDS = 15

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".bmp", ".svg"}
IMAGE_MIME  = {"image/jpeg", "image/png", "image/gif", "image/webp",
               "image/avif", "image/bmp", "image/svg+xml"}

SKIP_DOMAINS = {
    "hm.baidu.com", "res.wx.qq.com", "thirdwx.qlogo.cn",
    "open.weixin.qq.com", "sf1-scmcdn-tos.pstatp.com",
}

# ── 日志 ──────────────────────────────────────────────────────────────────────

logger = logging.getLogger("downloader")

def setup_logging(log_dir: Path) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = log_dir / f"download_{ts}.log"

    fmt = logging.Formatter("[%(asctime)s] %(message)s", datefmt="%H:%M:%S")

    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setFormatter(fmt)

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)

    logger.setLevel(logging.DEBUG)
    logger.addHandler(fh)
    logger.addHandler(sh)

    return log_file


def log(msg: str):
    logger.info(msg)


def logd(msg: str):
    logger.debug(msg)

# ── 工具函数 ──────────────────────────────────────────────────────────────────

def find_chrome() -> Optional[str]:
    for p in CHROME_PATHS:
        if os.path.exists(p):
            return p
    return None


def is_image_response(url: str, content_type: str) -> bool:
    if any(ct in content_type for ct in IMAGE_MIME):
        return True
    path = urlparse(url).path.lower().split("?")[0]
    return any(path.endswith(ext) for ext in IMAGE_EXTS)


def should_skip(url: str) -> bool:
    return urlparse(url).netloc in SKIP_DOMAINS


def sanitize_name(text: str, max_len: int = 40) -> str:
    text = text.strip()
    text = re.sub(r'[\\/:*?"<>|\r\n\t\u200b\u00a0]', " ", text)
    text = re.sub(r'\s+', "_", text).strip("._")
    return text[:max_len] if text else "section"


def safe_stem(url: str) -> str:
    name = os.path.basename(urlparse(url).path.split("?")[0])
    if len(name) < 4 or "." not in name:
        name = hashlib.md5(url.encode()).hexdigest()[:10] + ".jpg"
    return re.sub(r'[\\/:*?"<>|]', "_", name)

# ── JS 片段 ───────────────────────────────────────────────────────────────────

# 从 Element UI Tree 组件中提取目录结构
EXTRACT_TREE_JS = """
() => {
    function extractTree(node, level = 0) {
        const results = [];

        // 获取当前节点的文本
        const content = node.querySelector(':scope > .el-tree-node__content');
        if (content) {
            const textSpan = content.querySelector('.custom-tree-node span:last-child, span[data-v-57ebefe5]:last-child');
            if (textSpan) {
                const text = (textSpan.innerText || '').trim();
                if (text && text.length < 100) {
                    results.push({ level: level + 1, text });
                }
            }
        }

        // 递归子节点
        const children = node.querySelector(':scope > .el-tree-node__children');
        if (children) {
            const childItems = children.querySelectorAll(':scope > div[role="treeitem"]');
            for (const item of childItems) {
                results.push(...extractTree(item, level + 1));
            }
        }

        return results;
    }

    const tree = document.querySelector('.el-tree');
    if (!tree) return [];

    const topNodes = tree.querySelectorAll(':scope > div[role="treeitem"]');
    let all = [];
    for (const node of topNodes) {
        all.push(...extractTree(node));
    }

    return all;
}
"""

# 只采集标题（第一遍用，带垂直位置）
HEADINGS_ONLY_JS = """
() => {
    function asHeading(el) {
        const tag = el.tagName.toLowerCase();
        if (/^h[1-6]$/.test(tag)) {
            const text = (el.innerText || '').trim();
            return text ? { level: parseInt(tag[1]), text } : null;
        }
        const cls = String(el.className || '');
        const m = cls.match(/(?:docx-)?heading([1-4])-block/);
        if (m) {
            const text = (el.innerText || '').trim();
            return text ? { level: parseInt(m[1]), text } : null;
        }
        if (el.getAttribute('role') === 'heading') {
            const level = parseInt(el.getAttribute('aria-level') || '2');
            const text = (el.innerText || '').trim();
            return text ? { level, text } : null;
        }
        return null;
    }
    const result = [];
    const walker = document.createTreeWalker(
        document.body, NodeFilter.SHOW_ELEMENT,
        { acceptNode(n) { return asHeading(n) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP; }}
    );
    let node;
    while ((node = walker.nextNode())) {
        const h = asHeading(node);
        if (h) {
            const top = node.getBoundingClientRect().top + window.scrollY;
            result.push({ type: 'heading', level: h.level, text: h.text, top });
        }
    }
    return result;
}
"""

# 采集标题 + 图片（第二遍用，每张图带垂直位置用于归属判断）
FULL_COLLECT_JS = """
() => {
    function asHeading(el) {
        const tag = el.tagName.toLowerCase();
        if (/^h[1-6]$/.test(tag)) {
            const text = (el.innerText || '').trim();
            return text ? { level: parseInt(tag[1]), text } : null;
        }
        const cls = String(el.className || '');
        const m = cls.match(/(?:docx-)?heading([1-4])-block/);
        if (m) {
            const text = (el.innerText || '').trim();
            return text ? { level: parseInt(m[1]), text } : null;
        }
        if (el.getAttribute('role') === 'heading') {
            const level = parseInt(el.getAttribute('aria-level') || '2');
            const text = (el.innerText || '').trim();
            return text ? { level, text } : null;
        }
        return null;
    }

    function imgSrcs(el) {
        const srcs = new Set();
        ['src','currentSrc','data-src','data-original','data-lazy-src'].forEach(a => {
            const v = el.getAttribute(a) || el[a] || '';
            if (v && typeof v === 'string' && v.startsWith('http')) srcs.add(v);
        });
        (el.getAttribute('srcset') || '').split(',').forEach(part => {
            const u = (part.trim().split(/\\s+/)[0] || '').trim();
            if (u.startsWith('http')) srcs.add(u);
        });
        return [...srcs];
    }

    const result = [];
    const walker = document.createTreeWalker(
        document.body, NodeFilter.SHOW_ELEMENT,
        { acceptNode(n) {
            const t = n.tagName.toLowerCase();
            if (t === 'img') return NodeFilter.FILTER_ACCEPT;
            if (asHeading(n)) return NodeFilter.FILTER_ACCEPT;
            return NodeFilter.FILTER_SKIP;
        }}
    );
    let node;
    while ((node = walker.nextNode())) {
        const rect = node.getBoundingClientRect();
        const top = rect.top + window.scrollY;
        if (node.tagName.toLowerCase() === 'img') {
            const srcs = imgSrcs(node);
            if (srcs.length) result.push({ type: 'img', srcs, top });
        } else {
            const h = asHeading(node);
            if (h) result.push({ type: 'heading', level: h.level, text: h.text, top });
        }
    }
    // background-image
    document.querySelectorAll('[style]').forEach(el => {
        const m = (el.style.backgroundImage || '').match(/url\\(["']?(https?:[^"')]+)["']?\\)/);
        if (m) {
            const rect = el.getBoundingClientRect();
            const top = rect.top + window.scrollY;
            result.push({ type: 'img', srcs: [m[1]], top });
        }
    });
    return result;
}
"""

# ── 目录树构建 ────────────────────────────────────────────────────────────────

class TreeBuilder:
    """
    从标题事件流构建目录树。
    同名同级的标题全局唯一（合并），避免虚拟滚动重渲染产生重复节点。
    """
    def __init__(self):
        self.root: list[dict] = []
        self._registry: dict[str, dict] = {}   # key -> node
        self._root_idx = [0]
        self._stack: list[dict] = []

    def _top(self) -> Optional[dict]:
        return self._stack[-1] if self._stack else None

    def _new_root_node(self, name: str, reg_key: str) -> dict:
        self._root_idx[0] += 1
        node = {"name": name, "images": [], "children": [],
                "level": 1, "_idx": self._root_idx[0], "_child_count": 0,
                "_top": 0, "_key": reg_key}
        self._registry[reg_key] = node
        self.root.append(node)
        return node

    @staticmethod
    def _reg_key(level: int, name: str, top_px: float) -> str:
        # 仅用于一级标题去重：同名同级但位置相差 >5000px 视为不同节点
        # 改为精确位置，避免不同章节被错误合并
        return f"{level}|{name}|{int(top_px)}"

    def _ensure_child(self, parent: dict, name: str, level: int, top_px: float) -> dict:
        # 子节点去重 key 基于父节点：同名但父节点不同 → 一定是不同节点
        # 同名且父节点相同 → 虚拟滚动重渲染，直接复用已有节点
        parent_key = parent.get("_key", "root")
        key = f"{parent_key}>{level}|{name}"
        if key in self._registry:
            return self._registry[key]
        parent["_child_count"] = parent.get("_child_count", 0) + 1
        node = {"name": name, "images": [], "children": [],
                "level": level, "_idx": parent["_child_count"],
                "_child_count": 0, "_top": top_px, "_key": key}
        self._registry[key] = node
        parent["children"].append(node)
        return node

    def feed_heading(self, level: int, name: str, top_px: float = 0):
        key = self._reg_key(level, name, top_px)

        if level == 1:
            if key not in self._registry:
                self._new_root_node(name, key)
            node = self._registry[key]
            self._stack = [node]
        else:
            parent = self._top()
            if parent is None:
                vkey = "虚拟根"
                if vkey not in self._registry:
                    self._new_root_node("未分类", vkey)
                self._stack = [self._registry[vkey]]
                parent = self._top()

            while self._stack and self._stack[-1]["level"] >= level:
                self._stack.pop()
            parent = self._top()

            child = self._ensure_child(parent, name, level, top_px)
            self._stack.append(child)

    def add_image(self, url: str):
        parent = self._top()
        if parent is None:
            vkey = "虚拟未分类"
            if vkey not in self._registry:
                self._new_root_node("未分类", vkey)
                self._stack = [self._registry[vkey]]
            parent = self._registry[vkey]
        if url not in parent["images"]:
            parent["images"].append(url)

    def node_for_top(self, top_px: float) -> Optional[dict]:
        """返回垂直位置 top_px 之前最近的叶节点（用于按位置归属图片）"""
        best = None
        best_top = -1

        def walk(nodes):
            nonlocal best, best_top
            for n in nodes:
                t = n.get("_top", 0)
                if t <= top_px and t > best_top:
                    best_top = t
                    best = n
                walk(n["children"])

        walk(self.root)
        return best


# ── 滚动逻辑 ──────────────────────────────────────────────────────────────────

def scroll_pass1_headings(page, builder: TreeBuilder) -> int:
    """第一遍：快速滚动，采集所有标题，建立目录树（不用等待懒加载）。"""
    log("【第一遍】开始滚动，采集标题结构...")
    pos = 0
    step = 0
    seen_heading_keys: set[str] = set()

    while True:
        total_h = page.evaluate("document.body.scrollHeight")
        if pos > total_h:
            break

        page.evaluate(f"window.scrollTo(0, {pos})")
        try:
            page.wait_for_load_state("networkidle", timeout=PASS1_IDLE_TIMEOUT)
        except PlaywrightTimeout:
            pass

        try:
            raw = page.evaluate(HEADINGS_ONLY_JS)
            for evt in raw:
                top_px = evt.get("top", pos)
                key = TreeBuilder._reg_key(evt["level"], evt["text"], top_px)
                if key not in seen_heading_keys:
                    seen_heading_keys.add(key)
                    builder.feed_heading(evt["level"], evt["text"], top_px)
        except Exception as e:
            logd(f"  [警告] 第一遍 DOM 采集异常: {e}")

        step += 1
        if step % 50 == 0:
            n_nodes = len(seen_heading_keys)
            logd(f"  第一遍 {pos:,}/{total_h:,} px | 标题 {n_nodes} 个")

        pos += SCROLL_STEP_PX

    n_nodes = len(seen_heading_keys)
    log(f"【第一遍】完成，{step} 步，共采集 {n_nodes} 个唯一标题")
    return step


def scroll_pass2_images(page, builder: TreeBuilder):
    """
    第二遍：慢速滚动，等待懒加载，采集所有图片 URL + top 位置，
    采集完毕后统一按位置归入已建好的目录树（避免图片先于标题出现而漏归）。
    """
    log("【第二遍】开始滚动，等待懒加载并采集图片...")
    pos = 0
    step = 0
    seen_img_urls: set[str] = set()
    # 暂存：url -> top（不去重，后面统一分配）
    img_candidates: list[tuple[str, float]] = []

    while True:
        total_h = page.evaluate("document.body.scrollHeight")
        if pos > total_h:
            break

        page.evaluate(f"window.scrollTo(0, {pos})")
        try:
            page.wait_for_load_state("networkidle", timeout=PASS2_IDLE_TIMEOUT)
        except PlaywrightTimeout:
            pass
        time.sleep(PASS2_EXTRA_SLEEP)

        try:
            raw = page.evaluate(FULL_COLLECT_JS)
            for evt in raw:
                if evt["type"] != "img":
                    continue
                top_px = evt.get("top", pos)
                for url in evt["srcs"]:
                    if url in seen_img_urls or should_skip(url):
                        continue
                    seen_img_urls.add(url)
                    img_candidates.append((url, top_px))
        except Exception as e:
            logd(f"  [警告] 第二遍 DOM 采集异常: {e}")

        step += 1
        if step % 30 == 0:
            logd(f"  第二遍 {pos:,}/{total_h:,} px | 已采集图片 {len(seen_img_urls)} 张")

        pos += SCROLL_STEP_PX

    # ── 到底后多段加强扫描 ──────────────────────────────────────────
    bottom_h = page.evaluate("document.body.scrollHeight")

    def extra_scan(label=""):
        n_before = len(seen_img_urls)
        try:
            raw = page.evaluate(FULL_COLLECT_JS)
            for evt in raw:
                if evt["type"] != "img":
                    continue
                top_px = evt.get("top", pos)
                for url in evt["srcs"]:
                    if url in seen_img_urls or should_skip(url):
                        continue
                    seen_img_urls.add(url)
                    img_candidates.append((url, top_px))
        except Exception:
            pass
        added = len(seen_img_urls) - n_before
        if added > 0:
            logd(f"  额外扫描{label}: +{added} 张（累计 {len(seen_img_urls)}）")

    page.evaluate(f"window.scrollTo(0, {bottom_h})")
    log(f"  已到页面底部，等待 {BOTTOM_WAIT}s 让懒加载完成...")
    time.sleep(BOTTOM_WAIT)
    try:
        page.wait_for_load_state("networkidle", timeout=BOTTOM_WAIT * 1000)
    except PlaywrightTimeout:
        pass
    extra_scan("（底部第1次）")

    time.sleep(10)
    extra_scan("（底部第2次）")

    # 中间段扫描
    for pct in [0.75, 0.5, 0.25]:
        mid_pos = int(bottom_h * pct)
        page.evaluate(f"window.scrollTo(0, {mid_pos})")
        time.sleep(6)
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except PlaywrightTimeout:
            pass
        raw = page.evaluate(FULL_COLLECT_JS)
        n_before = len(seen_img_urls)
        for evt in raw:
            if evt["type"] != "img":
                continue
            top_px = evt.get("top", pos)
            for url in evt["srcs"]:
                if url in seen_img_urls or should_skip(url):
                    continue
                seen_img_urls.add(url)
                img_candidates.append((url, top_px))
        added = len(seen_img_urls) - n_before
        if added > 0:
            logd(f"  中段{int(pct*100):02d}%扫描: +{added} 张")

    page.evaluate(f"window.scrollTo(0, {bottom_h})")
    time.sleep(10)
    extra_scan("（底部第3次）")

    # ── 统一按位置分配图片到目录树 ────────────────────────────────
    # 此时目录树已完整建立，所有 top 均有效，归属必然正确
    log(f"  统一分配 {len(img_candidates)} 张图片到目录树...")
    for url, top_px in img_candidates:
        node = builder.node_for_top(top_px)
        if node is not None:
            if url not in node["images"]:
                node["images"].append(url)
        else:
            builder.add_image(url)

    log(f"【第二遍】完成，{step} 步，共采集图片 {len(seen_img_urls)} 张")
    return seen_img_urls


def wait_until_settled(last_img_time: list):
    log(f"  等待网络图片请求沉默 {SETTLE_SECONDS}s...")
    while True:
        elapsed = time.time() - last_img_time[0]
        if elapsed >= SETTLE_SECONDS:
            break
        logd(f"    距上次图片请求 {elapsed:.1f}s，还需 {SETTLE_SECONDS - elapsed:.1f}s")
        time.sleep(2)
    log("  网络已稳定")


# ── 树统计 & 打印 ──────────────────────────────────────────────────────────────

def count_subtree_images(node: dict) -> int:
    total = len(node.get("images", []))
    for child in node.get("children", []):
        total += count_subtree_images(child)
    return total


def count_tree(tree: list[dict]):
    n_sec = n_img = 0
    for node in tree:
        n_sec += 1
        n_img += len(node["images"])
        s, i = count_tree(node["children"])
        n_sec += s
        n_img += i
    return n_sec, n_img


def print_tree(tree: list[dict], parent_prefix: str = "", indent: int = 0):
    for node in tree:
        pfx = f"{parent_prefix}{node['_idx']:02d}_"
        total_imgs = count_subtree_images(node)
        own_imgs   = len(node.get("images", []))
        tag = "📷" if total_imgs > 0 else "  "
        own_str = f" ({own_imgs}直属)" if own_imgs else ""
        log(f"{'  ' * indent}{tag} {pfx}{node['name'][:46]}{own_str}")
        print_tree(node["children"], pfx, indent + 1)


# ── 下载 ──────────────────────────────────────────────────────────────────────

def download_all(tree: list[dict], intercepted: set, seen_img_urls: set,
                 save_path: Path, referer: str):
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        ),
        "Referer": referer,
    }

    # 孤儿：网络拦截到但未被 DOM 采集的
    orphans = [u for u in intercepted if u not in seen_img_urls and not should_skip(u)]

    total_ok = total_fail = 0

    def make_dir_name(node: dict, parent_prefix: str) -> str:
        return f"{parent_prefix}{node['_idx']:02d}_{sanitize_name(node['name'])}"

    def download_node(node: dict, dir_path: Path, parent_prefix: str):
        nonlocal total_ok, total_fail

        my_images = [u for u in node["images"] if not should_skip(u)]
        has_child_imgs = count_subtree_images(node) - len(my_images) > 0

        if my_images or has_child_imgs:
            dir_name = make_dir_name(node, parent_prefix)
            node_dir = dir_path / dir_name
            node_dir.mkdir(parents=True, exist_ok=True)
            cur_prefix = dir_name + "_"
        else:
            node_dir = dir_path
            cur_prefix = make_dir_name(node, parent_prefix) + "_"

        if my_images:
            log(f"  下载 {len(my_images)} 张 → {cur_prefix.rstrip('_')}")
            for local_idx, url in enumerate(my_images, 1):
                filename = f"{cur_prefix}{local_idx:03d}_{safe_stem(url)}"
                dest = node_dir / filename
                try:
                    r = requests.get(url, headers=headers, timeout=30, stream=True)
                    r.raise_for_status()
                    with open(dest, "wb") as f:
                        for chunk in r.iter_content(8192):
                            f.write(chunk)
                    kb = dest.stat().st_size / 1024
                    logd(f"    ✓ {filename[:60]}  ({kb:.1f} KB)")
                    total_ok += 1
                except Exception as e:
                    logd(f"    ✗ {url[:70]}  失败: {e}")
                    total_fail += 1
                time.sleep(0.15)

        for child in node["children"]:
            download_node(child, node_dir, cur_prefix)

    log("\n【下载】开始...")
    for node in tree:
        download_node(node, save_path, "")

    if orphans:
        orphan_dir = save_path / "zz_未分类_网络拦截"
        orphan_dir.mkdir(parents=True, exist_ok=True)
        log(f"  孤儿图片 {len(orphans)} 张 → {orphan_dir.name}")
        for local_idx, url in enumerate(orphans, 1):
            filename = f"{local_idx:03d}_{safe_stem(url)}"
            dest = orphan_dir / filename
            try:
                r = requests.get(url, headers=headers, timeout=30, stream=True)
                r.raise_for_status()
                with open(dest, "wb") as f:
                    for chunk in r.iter_content(8192):
                        f.write(chunk)
                kb = dest.stat().st_size / 1024
                logd(f"    ✓ {filename[:60]}  ({kb:.1f} KB)")
                total_ok += 1
            except Exception as e:
                logd(f"    ✗ {url[:70]}  失败: {e}")
                total_fail += 1
            time.sleep(0.15)

    log(f"\n{'='*60}")
    log(f"下载完成：成功 {total_ok} 张 | 失败 {total_fail} 张")
    log(f"保存位置: {save_path.resolve()}")


# ── 主流程 ────────────────────────────────────────────────────────────────────

def get_page_title(page) -> str:
    try:
        title = page.title().strip()
    except Exception:
        title = ""
    if not title:
        title = urlparse(page.url).netloc or "downloaded_images"
    return sanitize_name(title, max_len=60)


# 自动检测页面中的标题 class（实验性）
def detect_heading_classes(page) -> list[str]:
    """扫描页面中可能的标题 class，返回正则模式列表"""
    result = page.evaluate("""() => {
        const candidates = [];
        const keywords = ['heading', 'title', 'section', 'chapter', 'h1', 'h2', 'h3'];

        // 扫描所有 div 和可能标记的元素的 class
        const all = document.querySelectorAll('div, section, article, aside');
        const counts = {};

        for (const el of all) {
            const cls = el.className || '';
            if (!cls || typeof cls !== 'string') continue;

            for (const kw of keywords) {
                if (cls.includes(kw)) {
                    // 提取可能的 heading pattern
                    const match = cls.match(/([a-z]+-)?heading([0-9]+)-block/);
                    if (match) {
                        const base = match[0];
                        counts[base] = (counts[base] || 0) + 1;
                    }
                    // 也尝试 title-block 等
                    const match2 = cls.match(/([a-z]+-)?title([0-9]*)-block/);
                    if (match2) {
                        const base = match2[0];
                        counts[base] = (counts[base] || 0) + 1;
                    }
                }
            }
        }

        // 也检查已有的 ARIA role
        const roleEls = document.querySelectorAll('[role="heading"]');
        if (roleEls.length > 0) {
            candidates.push('role=heading');
        }

        // 返回出现次数最多的 class
        return Object.entries(counts)
            .sort((a, b) => b[1] - a[1])
            .slice(0, 10)
            .map(x => x[0]);
    }""")

    log(f"  检测到标题 class: {result if result else '无（使用默认）'}")
    return result


def run(page_url: str, save_dir: Optional[str] = None, dry_run: bool = False):
    chrome_path = find_chrome()
    if not chrome_path:
        log("✗ 未找到 Chrome，请确认已安装到 /Applications/")
        sys.exit(1)

    log(f"使用浏览器: {chrome_path}")
    log(f"目标页面: {page_url}")
    if dry_run:
        log("模式: dry-run（只采集，不下载）")

    intercepted: set[str] = set()
    last_img_time = [time.time()]
    builder = TreeBuilder()

    with sync_playwright() as p:
        # 如设置了用户数据目录则复用，保持登录状态
        if CHROME_USER_DATA:
            log(f"  使用已有 Chrome 配置: {CHROME_USER_DATA}")
            context = p.chromium.launch_persistent_context(
                CHROME_USER_DATA,
                executable_path=chrome_path,
                headless=False,
                args=["--disable-blink-features=AutomationControlled"],
                user_agent=(
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
                ),
                viewport={"width": 1280, "height": 900},
            )
            browser = context.browser
            page = context.new_page()
        else:
            browser = p.chromium.launch(
                executable_path=chrome_path,
                headless=False,
                args=["--disable-blink-features=AutomationControlled"],
            )
            context = browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
                ),
                viewport={"width": 1280, "height": 900},
            )
            page = context.new_page()

        def on_response(resp):
            url = resp.url
            ct = resp.headers.get("content-type", "")
            if is_image_response(url, ct) and not should_skip(url):
                intercepted.add(url)
                last_img_time[0] = time.time()

        page.on("response", on_response)

        log("▶ 打开页面...")
        page.goto(page_url, wait_until="load", timeout=60000)
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except PlaywrightTimeout:
            pass
        time.sleep(2)
        log("  页面初始加载完成")

        # ── 提取目录树（优先从 el-tree 组件获取）────
        try:
            tree_data = page.evaluate(EXTRACT_TREE_JS)
            if tree_data and len(tree_data) > 0:
                log(f"  从 el-tree 提取到 {len(tree_data)} 个目录节点")
                for item in tree_data:
                    # 将 tree 节点转换为 heading 事件格式
                    level = item.get("level", 1)
                    text = item.get("text", "")
                    if text:
                        builder.feed_heading(level, text, 0)
        except Exception as e:
            logd(f"  el-tree 提取失败，使用 DOM 扫描: {e}")

        # ── 第一遍：建目录树 ──
        scroll_pass1_headings(page, builder)

        # 回到顶部
        page.evaluate("window.scrollTo(0, 0)")
        time.sleep(1)

        # ── 第二遍：填充图片 ──
        seen_img_urls = scroll_pass2_images(page, builder)

        # 等待图片渐进式加载完成
        wait_until_settled(last_img_time)

        # 获取页面标题
        page_title = get_page_title(page)
        log(f"  页面标题: {page_title}")

        # 确定保存路径（始终以页面标题为根目录）
        if save_dir:
            base = Path(save_dir) / page_title
        else:
            base = Path.home() / "Downloads" / page_title
        save_path = base
        if save_path.exists():
            counter = 2
            while (base.parent / f"{base.name}_{counter}").exists():
                counter += 1
            save_path = base.parent / f"{base.name}_{counter}"

        # 汇总
        tree = builder.root
        n_sec, n_img = count_tree(tree)
        n_orphan = len([u for u in intercepted if u not in seen_img_urls and not should_skip(u)])

        log(f"\n{'='*60}")
        log(f"页面标题: {page_title}")
        log(f"保存路径: {save_path}")
        log(f"章节结构（{n_sec} 个节点）:")
        print_tree(tree)
        log(f"\n图片统计:")
        log(f"  · DOM 采集     {n_img} 张")
        log(f"  · 网络拦截     {len(intercepted)} 张（去重前）")
        log(f"  · 孤儿 URL     {n_orphan} 张（仅网络拦截）")
        log(f"{'='*60}")

        if dry_run:
            log("（dry-run 模式，跳过下载，关闭浏览器）")
            browser.close()
            return

        save_path.mkdir(parents=True, exist_ok=True)
        download_all(tree, intercepted, seen_img_urls, save_path, page_url)

        log("▶ 下载完成，关闭浏览器")
        browser.close()

    log(f"\n✓ 全部完成！图片保存在: {save_path.resolve()}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python downloader.py <网址> [保存目录] [--dry-run]")
        print("      --dry-run  只打印目录结构，不下载")
        sys.exit(1)

    args = sys.argv[1:]
    dry = "--dry-run" in args
    args = [a for a in args if a != "--dry-run"]

    # 先用临时日志目录，等拿到标题后再确定
    _log_dir = Path.home() / "Downloads" / "downloader_logs"
    log_file = setup_logging(_log_dir)
    log(f"日志文件: {log_file}")

    run(args[0], args[1] if len(args) > 1 else None, dry_run=dry)
