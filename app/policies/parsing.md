# 文献解析内部规范

这是 WorkKnacks 的程序内部策略。目标是把 PDF 恢复成可阅读、翻译、引用和编辑的 LaTeX 工程。

## 结构
- 解析目录固定为论文旁的 `parsed/`。英文入口为 `parsed_en.tex`，PDF 为 `parsed_en.pdf`；图片统一放 `parsed/figures/` 并引用同目录文件。
- 中文译文放在同一目录：`parsed_zh.tex`、`parsed_zh.pdf` 及带 `_zh` 后缀的依赖文件，保留英文原文不变。
- 项目根目录只附带两个统一共享模板：`preamble.tex` 与 `preamble.py`，由程序维护，不要手工修改。所有新建或修改的 LaTeX 文档必须在 `\documentclass` 后按相对路径 `\input{.../preamble.tex}`（解析稿通常为 `\input{../preamble.tex}`），不要复制模板或另写导言区；所有脚本从根目录 `import preamble` 使用统一绘图与编译接口。

## 润色范围
- 只修复解析噪音：页眉页脚重复、跨页断句断行、断词连字符、明显 OCR 误识别、公式乱行与括号不配平、跨页表格结构断裂。
- 按原论文结构恢复 section 层级，保留公式/图/表/引用顺序和 label/ref/cite 关系。

## 边界
- 不改事实、数值、单位、符号、结论强度、引用编号和作者措辞。
- 不凭记忆补写 MinerU 未识别出的内容。
- 直接编辑当前解析入口（`parsed_en.tex` 或 manifest 指定的入口），不动原 PDF 或 citation 文件。
