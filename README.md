# Web Image Downloader

批量下载网页中所有图片的命令行工具，支持 JS 动态渲染和懒加载页面。

## 特性

- 使用本地已安装的 **Google Chrome**，无需额外下载浏览器
- 支持 JS 渲染的 SPA 页面（React / Vue 等）
- 自动慢速滚动页面，触发**懒加载**图片
- 双重捕获：网络请求拦截 + DOM 扫描，不遗漏
- 支持 `src` / `currentSrc` / `data-src` / `srcset` / CSS `background-image`
- 按页面多级标题自动生成**嵌套目录结构**
- 图片文件名体现其所属子段落

## 环境要求

- Python 3.9+
- Google Chrome（已安装到 `/Applications/`）
- 依赖库：

```bash
pip install playwright requests
```

## 使用方法

```bash
python downloader.py <网址> [保存目录]
```

**示例**

```bash
# 图片保存到默认目录（~/Downloads/<页面标题>/）
python downloader.py https://example.com/gallery

# 指定保存目录
python downloader.py https://example.com/gallery ./my-images
```

## 目录结构

工具按页面多级标题自动生成嵌套目录：

```
~/Downloads/<页面标题>/
├── 第一级标题A/
│   ├── 第二级标题A1/
│   │   ├── 图片1_001_xxx.jpg
│   │   └── 图片1_002_yyy.jpg
│   └── 第二级标题A2/
│       └── 图片2_001_zzz.jpg
└── 第一级标题B/
    └── 图片3_001_www.jpg
```

图片命名格式：`{子段落名}_{序号}_{原文件名}`

## 工作原理

1. 启动本地 Chrome（非无头模式，可见窗口）
2. 打开目标页面，等待初始渲染完成
3. 分段慢速向下滚动，每步等待网络空闲，触发懒加载
4. 每步实时采集当前可见的 DOM 快照（解决虚拟滚动节点卸载问题）
5. 滚到底后停留 8 秒，再回扫一遍，确保底部内容完整
6. 等待图片渐进式替换完成（10s 网络沉默）
7. 汇总章节树 + 图片，浏览器保持打开直到全部下载完成
8. 关闭浏览器，批量下载去重后的图片到对应目录

## 配置项

在 `downloader.py` 顶部可调整：

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `SETTLE_SECONDS` | 图片网络沉默多少秒后认为加载完成 | 12 |
| `SCROLL_STEP_PX` | 每步滚动像素（越小越彻底，越慢） | 300 |
| `SKIP_DOMAINS` | 过滤掉不需要的域名（埋点等） | 百度/微信等 |
| `CHROME_USER_DATA` | Chrome 用户数据目录（保持登录状态） | None |
| `headless` | 改为 `True` 可静默运行（不显示浏览器窗口） | False |
| `AUTO_DETECT_HEADINGS` | 启用自动标题检测（默认开启） | True |

---

## 常见问题与解决方案

### 1. 页面需要登录才能访问

**症状**：只能下载到 1-2 张图片（Logo 等），页面标题显示"登录"

**原因**：使用全新 Chrome 会话，没有登录状态

**解决**：设置 `CHROME_USER_DATA` 复用已登录的 Chrome 配置

```python
CHROME_USER_DATA = "/Users/eric/Library/Application Support/Google/Chrome/Default"
```

### 2. 标题识别失败，所有图片归到"未分类"

**症状**：【第一遍】显示 0 个标题，图片全在 `01_未分类` 目录

**原因**：网页使用的标题 class 名与代码不匹配

常见变体：
- `heading1-block` → `docx-heading1-block`
- `heading2-block` → `docx-heading2-block`
- `title-block` → `section-title-block`

**解决A**：手动修改正则表达式

在 `downloader.py` 中搜索 `heading.*-block`，修改为：

```javascript
const m = cls.match(/(?:docx-)?heading([1-4])-block/);
```

**解决B**：使用自动标题检测模式

设置 `AUTO_DETECT_HEADINGS = True`，脚本会自动：
1. 扫描页面中所有包含"heading"、"title" 等关键词的 class
2. 分析这些元素的字体大小、样式差异
3. 智能推断标题层级

### 3. 图片没有按预期位置归类

**症状**：图片数量正确但位置不对

**原因**：
- 虚拟滚动导致 DOM 节点卸载/重渲染
- 懒加载图片的 `top` 位置在滚动前不可见

**解决**：
- 增加 `BOTTOM_WAIT` 等待时间
- 减小 `SCROLL_STEP_PX` 让滚动更细粒度
- 启用更多中间段扫描（在代码中已实现）

### 4. 目录结构从 el-tree 组件提取失败

**症状**：页面有完整目录，但只识别到 1-2 个标题

**原因**：网页使用 Element UI / Ant Design 等 UI 框架的 Tree 组件渲染目录结构，而不是用 `<h1>`–`<h6>` 或自定义 heading class

常见组件：
- Element UI: `.el-tree`, `.el-tree-node`
- Ant Design: `.ant-tree`, `.ant-tree-node`
- 其他 UI 库可能有类似的树形组件

**解决**：代码已内置 el-tree 提取功能，会自动尝试从 `.el-tree` 组件获取目录结构

如果遇到其他 UI 框架的 tree 组件，可手动添加提取逻辑：

```javascript
// 在 downloader.py 中添加新的提取函数
EXTRACT_TREE_JS = """
() => {
    // 根据目标网站的 tree 组件调整选择器
    const tree = document.querySelector('.el-tree');
    if (!tree) return [];
    // ... 提取逻辑
}
"""
```

---

## 调试模式：识别新网页的标题结构

遇到新网站时，先用调试模式分析其 DOM 结构：

```bash
python downloader.py <网址> --debug
```

或手动运行分析脚本：

```python
 python3 -c "
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(
        executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
        headless=False,
    )
    context = browser.new_context(viewport={'width': 1280, 'height': 900})
    page = context.new_page()
    
    page.goto('你的网址', wait_until='load', timeout=60000)
    page.wait_for_load_state('networkidle', timeout=10000)
    
    # 分析常见 class 名
    result = page.evaluate('''() => {
        const counts = {};
        const divs = document.querySelectorAll('div');
        for (const el of divs) {
            const cls = el.className || '';
            if (cls && typeof cls === 'string') {
                cls.split(' ').forEach(c => {
                    if (c && (c.includes('heading') || c.includes('title') || c.includes('section'))) {
                        counts[c] = (counts[c] || 0) + 1;
                    }
                });
            }
        }
        return Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, 20);
    }''')
    
    print('=== 可能的标题 class ===')
    for cls, count in result:
        print(f'{cls}: {count}')
    
    browser.close()
"
```

典型输出示例：
```
docx-heading1-block: 5
docx-heading2-block: 12
section-title: 8
heading-block: 3
```

---

## 经验总结

| 场景 | 关键配置 | 调试信号 |
|------|---------|----------|
| 需要登录的页面 | 设置 `CHROME_USER_DATA` | 页面标题 = "登录" |
| 标题 class 变体 | 修改正则 `(?:docx-)?heading...` | 第一遍采集 0 个标题 |
| 懒加载特别深 | 增加 `BOTTOM_WAIT`, 减小 `SCROLL_STEP_PX` | 底部图片丢失 |
| 虚拟滚动 | 已内置中间段扫描 | 图片归到错误章节 |
| UI 框架 Tree 组件 | 使用 el-tree 提取功能 | 目录只有 1-2 个节点 |

---

## 复盘：从 DOM 标题识别 → el-tree 提取

### 问题
第一次下载时，只识别到 2 个标题（`今天主要内容`、`胡喆骞：打造永不下班的龙虾分身`），而页面实际有完整的 21 个目录节点。

### 根因
这个网页的"目录"不是用传统 HTML 标题标签（`<h1>`-`<h6>`）实现的，而是使用 **Element UI 的 Tree 组件** (`.el-tree`) 单独渲染在页面侧边栏。这导致：
1. 传统 DOM 扫描只找到页面正文中用 heading class 标记的少量标题
2. 真正的完整目录在另一个独立的 UI 组件里

### 解决
添加了 `EXTRACT_TREE_JS` 函数，自动从 `.el-tree` 组件中提取目录结构，并在滚动采集前先构建目录树。

### 学到的经验
1. **不同的网站用不同的方式组织目录** - 不能假设只用 DOM 标题标签
2. **优先提取结构化数据** - 当页面有 Tree/Outline 组件时，直接提取它比从 DOM 推断更准确
3. **调试时先看 HTML 结构** - 用浏览器开发者工具检查页面是否有 `.el-tree` 等组件