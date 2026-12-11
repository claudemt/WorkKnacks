# WorkKnacks 帮助

## 快速开始

点「打开文件夹」选择项目目录。左侧是文件管理，右侧默认是 AI 对话；阅读 Markdown 和 PDF 时，它们会作为独立分栏直接打开在主区域。

每个分栏右上角都可以：

- 点 `×` 关闭当前分栏；顶部对应图标可重新打开文件管理或 AI 对话。
- 点最大化图标合并显示当前分栏，再点一次还原。
- 拖动分栏之间的分隔条调整宽度。

## 阅读与 Markdown

- 点击 Markdown 文件，在右侧分栏中打开源码与实时预览；左侧源码带行号并自动换行。
- 源码编辑时，光标放在源码中按 `Ctrl+Alt+→` 定位预览；点击预览段落后按 `Ctrl+Alt+←` 回到对应源码。
- PDF 会直接在分栏中预览；`Ctrl+P` 仍可在 Markdown 编辑器中打开 PDF 预览，`Alt+Shift` 加左右方向键用于跳转。
- 分栏右上角的外开按钮可在新窗口打开当前文件。

## 文件管理

文件列表会显示项目里的全部文件（隐藏目录和 `.workknacks` 除外）。点击文件夹进入，点击文件打开；右键或悬停文件行可使用编辑、识别、解析、翻译、全量复现、重命名、删除等操作。

| 快捷键 | 作用 |
| --- | --- |
| `↑` / `↓` | 选择上一个 / 下一个文件或文件夹 |
| `Ctrl+F` | 聚焦文件搜索框 |
| `Ctrl+C` | 复制选中的文件或文件夹 |
| `Ctrl+X` | 剪切选中的文件或文件夹 |
| `Ctrl+V` | 粘贴到当前文件夹（`Ctrl+X` 后为移动） |
| `F2` | 重命名选中项 |
| `Delete` | 删除选中项 |
| `Ctrl+Z` | 撤回上一步文件操作 |
| `Backspace` | 返回上一级文件夹 |
| `Esc` | 关闭菜单、弹窗或取消合并显示 |

## 文献处理

1. 把 PDF 放进当前文献文件夹，点文件右侧的「信息」并点「自动识别」，核对题名、作者、年份与 DOI；必要时手动修改，确认后会归档 PDF 并保存 `citation.bib`。扫描件或老论文可用「AI复核」辅助识别。要更换主 PDF，在文献文件夹上点「编辑」；补充材料放在主文献文件夹后可在「信息」中确认附件关系。
2. 在「设置」里填写 MinerU Token 并选择默认翻译服务。点 PDF 右侧的「解析」，选择「arXiv 源码」或「MinerU」开始解析：解析稿保存在论文旁的 `parsed/`，英文入口为 `parsed_en.tex`，配图为 `figures/`。随后点「翻译」选择语言和服务，PDF 译文写入 `parsed/parsed_zh.tex` 与 `parsed_zh.pdf`（依赖文件带 `_zh` 后缀，英文原稿保持不变）；非 PDF 或直接 TeX 译文仍在 `translations/`。
3. 论文目录遵循 PaperReader 组织方式：`<论文名>.pdf`、`citation.bib`、正式补充材料、`parsed/`、`read/`。项目根目录的 `preamble.tex` 与 `preamble.py` 是程序释放的两个统一只读模板：LaTeX 文档在 `\documentclass` 后按相对路径 `\input{.../preamble.tex}`，绘图脚本 `from preamble import ...`，排版统一走 `python -B preamble.py <read目录>`；不要手动修改。临时编译、绘图缓存和日志都在 `.workknacks/tmp/`。
4. 需要全量复现时，点 PDF 的「复现」按钮（或把 PDF 发给 AI 并使用 `reproduce` Skill）。AI 会复用已有 `parsed/` 解析稿和 `parsed_zh.tex` 译文，按论文顺序推导理论图并生成 `read/read.tex`、`read/intro.md` 与 `read/figures/` 下的 Python 生成入口和原图裁片脚本。确认写回 diff 后，WorkKnacks 会自动运行 `read/figures/` 中非 `_` 开头的生成脚本，并用 XeLaTeX 两遍编译 `read/read.tex` 得到 `read/read.pdf`；脚本或编译失败不会回滚已写回文本，失败输出会显示在提示和界面中。编译 LaTeX 需要本机安装 TeX Live 或 MiKTeX（XeLaTeX）；Markdown、TXT、TeX 可以直接选择翻译。

## AI 工作台

先安装并登录 Claude Code CLI，再打开右侧 AI 面板。点文件旁的「AI」即可把文件加入对话，也可以在输入框用 `@file "相对路径"` 引用项目文件。历史记录中可继续旧对话，并查看解析校对、翻译校对、总结和元数据复核结果。AI 提议修改文件时会先展示差异预览，确认后再写回；若改动涉及 `read/` 复现目录，写回后会自动运行生成脚本并编译读稿。
