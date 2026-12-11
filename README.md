<p align="center">
  <img src="https://img.shields.io/badge/Windows-支持-blue?logo=windows" alt="Windows">
  <img src="https://img.shields.io/badge/Web-本地工作台-2ea44f" alt="Local">
  <img src="https://img.shields.io/badge/AI-Claude%20Code-D97757" alt="Claude Code">
  <img src="https://img.shields.io/badge/PR-welcome-brightgreen" alt="PR welcome">
</p>

<h1 align="center">📚 WorkKnacks</h1>
<p align="center"><b>面向文件夹的本地论文管理、解析与翻译工作台</b></p>

---

## ✨ 功能

| 功能 | 说明 |
|------|------|
| 📚 **文献管理** | 直接操作项目文件夹，参照 Zotero 元数据识别、重命名归档、BibTeX 导出 |
| 🧾 **文献信息** | 读取已有条目、数据库自动识别、中文文献联网补全 |
| 🔍 **解析翻译** | 基于免费 MinerU api 或 arXiv 源码，以及免密钥 DeepL 接口翻译解析稿，解析 PDF 中英文源码 |
| 🧪 **全量复现** | 内置 Skill 来让 AI 全量复现论文理论图并生成总结报告 |
| 💬 **AI 对话** | 内置 AI 对话组件（默认 Claude Code CLI） |

---

## 🚀 快速上手

**Windows：**

```bash
git clone https://github.com/claudemt/WorkKnacks.git
cd WorkKnacks
install.bat
start.bat
```

首次双击 `install.bat` 会自动创建 `runtime/.venv` 并安装依赖；之后双击 `start.bat` 启动本地服务，就绪后自动打开 `http://127.0.0.1:8758/`。再次启动会先停掉占用端口的旧服务。

- **终端命令：** 可以直接注册命令，运行一次 [`app/register.workknacks.cmd`](app/register.workknacks.cmd)，之后在任意终端：

```bash
workknacks            # 启动/复用本地服务，并打开当前文件夹
workknacks D:\papers  # 打开指定文件夹
```
- **解析**：需要 MinerU api Token（[mineru-open-api auth](https://github.com/opendatalab/MinerU) 或设置页填写 `MINERU_TOKEN`）
- **翻译**：内置免密钥 DeepL 接口，无需 API Key；自动从 App Store 刷新客户端版本画像，默认即可使用
- **AI 对话**：需要本机可用的 Claude Code CLI
- **排版**：需要 LaTeX（`latexmk` / XeLaTeX）；Markdown 导出 PDF 需要本机 Chrome 或 Edge
- **统一 preamble**：打开项目时会把内置的 
- **编辑器**：项目自带 Markdown 编辑器和 PDF 预览器，如果喜欢，可通过 [`app/register.markdown.cmd`](app/register.markdown.cmd) 以及 [`app/register.pdf.cmd`](app/register.pdf.cmd) 注册为 `.md/.pdf` 全局打开方式，代码安装到 `%LOCALAPPDATA%\WorkKnacks\`。

---

## 🤝 贡献

欢迎提 Issue 和 PR！如果你有想法，欢迎来聊：

- 新的文献管理功能需求？
- 更好的解析、翻译或 AI 提示词方案？

---

<p align="center">
  <b>如果这个项目对你有帮助，欢迎 ⭐ Star ⭐ 让更多人看到</b>
</p>
