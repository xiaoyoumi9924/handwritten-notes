# ✍️ 妙笔工坊


> 将文字，Markdown 和 Word文档转换为真实手写风格的笔记，也可以扫描、整理纸质文档。支持中文、英文和数学公式，可调整书体、纸张和排版，在本地浏览器中预览并导出。

![妙笔工坊文本转换界面](docs/images/workspace-example.png)

## 立即下载

| 系统 | 下载 |
| --- | --- |
| Windows  | [下载 Windows 版](https://github.com/xiaoyoumi9924/handwritten-notes/releases/latest/download/Miaobi-Windows.zip) |
| macOS| [下载 macOS版](https://github.com/xiaoyoumi9924/handwritten-notes/releases/latest/download/Miaobi-macOS-Apple-Silicon.zip) |
| Linux | [下载 Linux 版](https://github.com/xiaoyoumi9924/handwritten-notes/releases/latest/download/Miaobi-Linux.tar.gz) |

## 功能

- **文本转换**：输入或导入 Markdown、Word（DOCX）或直接粘贴文字，完整保留标题、段落、列表、表格与数学公式排版，同时支持将 `chart` / `plot` / `flowchart` / `mermaid` 代码块渲染为手绘风格图表与流程图。
- **手写排版与拟真纸面**：内置「纸间清风体」「游丝细行体」「行云映墨体」「平方韶华体」及英文手写体（Caveat、Kalam）等多种书体；支持调整字号、字距、行距、笔画粗细、随机勾画涂改概率、文字位置凌乱度，提供红线、绿线、纯白、方格及自定义纸张背景，并支持自然光照与纸面质感模拟。
- **页面预览与标记**：右侧实时逐页预览转换结果，支持添加批注、高亮、下划线、撤销、裁剪页面，以及缩放和全屏查看。
- **MD 转换**：将 AI 生成或标准 Markdown 文档直接转换为原生可编辑的 Word（DOCX）、矢量 PDF 或 HTML，保留标题层级、列表、表格、代码块与常见数学公式格式。
- **智能扫描**：导入纸质文档照片（支持 JPG、PNG、HEIC/HEIF、BMP、WebP），自动或手动裁切并矫正纸面透视，支持智能高清、黑白、增亮、灰度、反色等滤镜增强，以及逐页旋转与标记。
- **导出与记录**：文本转换、MD 转换与智能扫描结果均支持按需导出为图片、Word 或 PDF，所有历史任务可在「导出记录」中集中查看与筛选。

## 使用步骤

### 1. 打开程序

解压并打开上方下载的桌面应用。也可以按照[本地部署](#本地部署web可选)从源码启动。

### 2. 转换手写文稿

1. 在「文本转换」中点击上传或拖拽 Markdown / Word 文件，也可以直接粘贴文字。
2. 选择正文书体、输出格式与纸张背景（红线、绿线、纯白、方格或自定义），按需调节「随机勾画涂改概率」「文字位置凌乱度」，展开「更多排版参数」还可微调字号、行距、纸面质感等细节。
3. 点击「开始转换」，在右侧逐页预览效果；需要时使用顶部工具栏添加批注、高亮、下划线或裁剪页面。
4. 确认效果后点击右下角导出，保存为图片、Word 或 PDF。

### 3. Markdown 原生文档转换

1. 切换到「MD 转换」，上传 Markdown 文件或直接粘贴 AI 生成的 Markdown 文本。
2. 选择目标输出格式（原生可编辑 Word、矢量 PDF 或 HTML）并预览排版效果。
3. 确认无误后点击导出，直接获取保留公式与表格结构的电子文档。

### 4. 扫描纸质文档

1. 切换到「智能扫描」，上传一张或多张文档照片，支持 JPG、PNG、HEIC/HEIF、BMP 和 WebP。
2. 调整纸面四角裁切范围，选择智能高清、黑白、增亮、灰度或反色等滤镜效果，点击「开始扫描」。
3. 逐页检查扫描结果，可按需旋转页面或添加标记，最后选择图片、Word 或 PDF 导出。


## 本地部署web（可选）

如果希望在浏览器里使用 Web 版，可以在本地一键部署。先安装 [Node.js](https://nodejs.org/)、[Git](https://git-scm.com/downloads) 和 [Python 3.10+](https://www.python.org/downloads/)，然后在终端运行：

**macOS / Linux**

```bash
curl -fsSL https://github.com/xiaoyoumi9924/handwritten-notes/releases/latest/download/install.sh | bash
```

**Windows PowerShell**

```powershell
irm https://github.com/xiaoyoumi9924/handwritten-notes/releases/latest/download/install.ps1 | iex
```

第一次运行会下载源码、安装依赖并打开页面，同时安装 `miaobi` 命令；以后重新打开终端，运行 `miaobi` 即可启动。
## ✍️ 定制你的笔迹

想让生成的字更接近自己的笔迹？项目提供基于 [SDT](https://github.com/dailenson/SDT) 的个性化笔迹研究工具：收集并整理手写样本后，可使用 SDT 模型生成笔画轨迹，检查效果并探索制作自己的笔迹风格。

1. 准备清晰、无水印的手写样本，并整理成单字参考图。
2. 从 [SDT 项目](https://github.com/dailenson/SDT)获取源码，按其说明准备独立环境、数据和预训练权重；本仓库不包含这些源码、数据和权重。
3. 参考[笔迹研究记录](training/new_chinese_handwriting/README.md)运行样本处理和轨迹生成脚本，再检查生成字形的可读性。

## 许可

项目源代码采用 [MIT License](LICENSE)。字体、笔迹资源和第三方代码的授权信息见 [ASSET_LICENSES.md](ASSET_LICENSES.md)。
