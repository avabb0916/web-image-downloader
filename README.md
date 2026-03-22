# Web Image Downloader

批量下载网页中所有图片的命令行工具，支持 JS 动态渲染和懒加载页面。

## 特性

- 使用本地已安装的 **Google Chrome**，无需额外下载浏览器
- 支持 JS 渲染的 SPA 页面（React / Vue 等）
- 自动慢速滚动页面，触发**懒加载**图片
- 双重捕获：网络请求拦截 + DOM 扫描，不遗漏
- 支持 `src` / `currentSrc` / `data-src` / `srcset` / CSS `background-image`
- 支持标准 `<h1>`–`<h6>` 标签及自定义 `.heading1-block` 等类名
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
| `SKIP_DOMAINS` | 过滤掉不需要下载的域名（埋点等） | 百度/微信等 |
| `headless` | 改为 `True` 可静默运行（不显示浏览器窗口） | False |
