---
name: reproduce
description: 按 WorkKnacks/PaperReader 规范为论文建立 read/ 全量复现读稿：先读懂图和公式，从基本方程推导，编写可重算 Python 入口，并排核对原图并产出 read.tex、read.pdf 与 intro.md。
allowed-tools: Read,Write,Edit,Glob,Grep
---
# 论文全量复现与读稿

面向学过大学物理和微积分的读者，把论文的理论图逐面板算出来并写成可读的中文读稿。复现以验证对理论公式的理解为目的：先弄明白图在画什么，再从定义、守恒律或场方程推到图中每条曲线、色片与色标。读者读完应能说清作者研究了什么，自己从基本公式推出关键结果，并运行 Python 得到可与原图并排核对的结果。

## 统一 preamble（强制）

- 项目根目录的 `preamble.tex` 与 `preamble.py` 是只读共享模板，可 Read 参考，禁止修改、复制或另建模板。
- 所有 LaTeX 文档在 `\documentclass` 后按相对路径 `\input{.../preamble.tex}`（`read/read.tex` 按实际深度用 `\input{../../preamble.tex}`，`parsed/parsed_en.tex` 用 `\input{../preamble.tex}`），不另写导言区。
- `read/figures/*.py` 使用根目录 `preamble.py`：`from preamble import figure_style, new_figure, polish_axes, add_legend, add_colorbar, save_pdf, COLORS, LINE_STYLES, COLORMAPS`。脚本在 `read/figures/` 运行时项目根目录已在 `PYTHONPATH` 中；独立运行时可在开头向上找到含 `preamble.py` 的目录加入 `sys.path`。
- 编译统一由根目录 `preamble.py` 完成（写回后程序自动调用 `compile_report` 两遍 XeLaTeX），不要手写 `xelatex`/`latexmk`；临时文件、缓存与日志留在 `.workknacks/tmp/`。

## 输入与目录

- 先确认论文文件、正式补充材料、已有解析稿与读稿。PDF 与图片只读，不要 Write/Edit 或声称修改。
- 复用已有 `parsed/parsed_en.tex`、`parsed/parsed_zh.tex`、`parsed/figures/` 与 PDF 元信息定位正文公式、图注、方法和补充材料，节省重复 OCR 与阅读。译文只作辅助，物理量定义、符号和参数以英文主文及正式补充材料为准。
- 没有解析稿而只有 PDF 时，可依据可读 PDF 文本工作，但须在 `read/intro.md` 记明缺失输入；不要编造看不清的公式或参数。需要 MinerU 时提示用户先在界面执行“解析”。
- `citation.bib`、主文 PDF 和正式补充材料保留在论文根目录，不要移动或覆盖。

```text
<论文目录>/
├── <论文名>.pdf
├── citation.bib
├── supplement_material.pdf        # 有则保留
├── parsed/                        # 程序/既有流程生成
│   ├── parsed_en.tex / parsed_en.pdf
│   ├── parsed_zh.tex / parsed_zh.pdf
│   └── figures/
└── read/
    ├── read.tex
    ├── read.pdf                   # 写回后由程序构建
    ├── intro.md
    └── figures/
        ├── *.py                   # 生成重算图的入口
        ├── _*.py                  # 可选公共模型/工具，不自动运行
        └── *.pdf / *_source.pdf   # 重算图、原图裁片
```

## 先弄明白图在画什么

1. 核对主文版本与书目信息，通读正文、图注、方法、附录和正式补充材料；标明主文、补充材料、引用论文和推断各自提供什么，冲突时核查版本、符号与单位并记入 `intro.md`。
2. 逐面板列出范围：编号、曲线/图层、可观测量、计算式、参数来源以及轴/色标的物理量、单位、归一化、轴型、固定量、扫描量、初态、边界和探测条件。先把映射表写入 `read/intro.md`，再动手计算。
3. 复现正文、Extended Data 与正式补充材料中的**理论面板**：解析/数值曲线、谱、分布、相图、热图、场图，以及混合图的理论部分；复合面板逐层拆开。
4. 装置图、实验照片、纯实测数据图不独立重画，只解释其论证作用；混合图的实测部分仅作参照。模型对实测数据做拟合或反演时，复现算法的理论输出，并写清观测量与模型角色。
5. 原图展示与并排核对：从正式 PDF 保留矢量或至少 300 dpi 的有效裁片，保留坐标、刻度、子图标识、图例、色标和比例尺。可用 `read/figures/00_sources.py` 按明确裁切框生成 `read/figures/<id>_source.pdf`，裁完检查是否切掉内容。原图只用于展示与定性核对。

## 从基本公式算到每个面板

- 从定义、守恒律、哈密顿量或场方程写起，写出近似、初态和边界，保留决定峰位、宽度、相位、符号、斜率、归一化和比例因子的中间步骤；补充材料中影响读图的公式接回正文推导。
- 核对约定：傅里叶符号与 `2π`、角频率与普通频率、相干振幅求和与概率相加、连续积分测度、投影与归一化、坐标与偏振顺序、原子单位换算；用极限、量纲、对称性、守恒或已知特例自查。
- 参数优先用论文明确给出的值；缺失时从相关文献、可独立确定的物理量或明确假设出发，并在 `intro.md` 说明来源与灵敏度。先查单位、定义、归一化和求解误差，再考虑拟合或改动模型；尽量用同一组有物理含义的参数解释同组曲线与多个面板。
- **禁止从原图取数**：位图采样、颜色反演、OCR、PDF 矢量路径提取、按刻度估读都不得用于设置参数、生成曲线、拟合或算误差；禁止为贴近原图逐条平移、缩放、平滑或补造数据。
- 没有公开数值表时，用解析极限、守恒/对称性、网格收敛或独立算法验证，如实记录核对范围与缺口，不虚报逐点吻合或全量覆盖。

## 生成脚本与图件

- 每张重算图配同名或编号对应的 Python 入口，能从论文参数或公开数值附件独立重算；输出文件名与 `read/read.tex` 引用一致。共用模型放少量 `_*.py`。
- 用统一 `preamble.py` 的 `figure_style()`、`new_figure()`、`polish_axes()`、`add_legend()`、`add_colorbar()`、`save_pdf()` 输出矢量 PDF 到 `read/figures/`；注释交代参数、随机种子和收敛设置。原图只作参照，理论入口不得依赖从原图裁出的文件才能运行。
- 视觉核对轴量与单位、刻度范围、线型对应、色图、色条、轴型、等值线和几何比例；图例、标记和文字避开曲线与极值。显示调整不得改动数据和物理标度；形状对上但绝对标度不符时如实记录，不整体缩放贴图。

## 读稿 read.tex 与 intro.md

- `read/read.tex` 用 `\documentclass[11pt]{article}` 和统一 preamble，面向本科二年级读者，按原论文论证顺序用中文精简重写，标题写物理主题；首段缩进，参考文献标题写“参考文献”，任意单位写 `a.u.`，正文统一符号和 SI 单位（可保留原图印刷单位并在正文换算）。
- 术语首次出现用一句话解释；符号首次出现说明含义、量纲和单位。公式前说清算什么，公式后说哪一项控制图中变化。每组复算图旁写出从方程到图的推导：输入、初值/边界、至少一个关键中间步骤、取样/积分/投影/归一化对象，以及横纵轴、颜色和叠加层对应的数学量。
- 正文只谈数学物理。路径、脚本、JSON、哈希、命令、验证表、残差、复现过程和待补面板不进 PDF，集中写入 `read/intro.md`。
- 用 `\readerpair{pair01}{01_model.pdf}` 并排原图与重算图（对应 `figures/pair01_source.pdf` 与 `figures/01_model.pdf`）；单图可用 `\readerplot{...}` 或 `\readerpanel`。图注自足，说明量、单位、参数条件和曲线/面板的物理含义。
- `read/intro.md` 给后继工作者：主文版本与补充材料来源、面板到复算图与脚本的映射、参数来源与推断、完整运行/重算命令、依赖、数值验证与收敛、覆盖情况（`target_scope_reproduced` / `partial_reproduction` / `mechanism_demo`）和仍缺输入。
- 中文表达用清楚承接和具体动词，删空话、模板句和重复，保留事实、限定、归因和确定程度。

## 交付前自查

- [ ] 覆盖：每个理论面板都有原图对应、公式推导、生成入口和验证依据；纯实测/装置面板已说明。
- [ ] 计算：理论入口在原图裁片缺席时也能从方程重跑；检查量纲、归一化、极限与收敛；正文数字随计算结果更新。
- [ ] 排版：LaTeX 引用根目录 `preamble.tex`，脚本使用根目录 `preamble.py`；无复制模板内容或自建导言区。
- [ ] 文档：`read/intro.md` 记录映射、参数、命令、验证与缺口；正文没有泄露过程记录。

## 写回后的自动流程

确认 diff 后，程序会写回论文目录（PDF/二进制/敏感路径/根目录 preamble 会被拒绝），运行本次改动涉及的 `read/figures/*.py`（非 `_` 开头的入口），并用统一 `preamble.py` 两遍编译 `read/read.tex` 得到 `read/read.pdf`；失败不会破坏已写回文本。脚本必须非交互运行，只读项目内文件和论文正式 PDF，只写 `read/figures/` 下自己的图件及 `.workknacks/tmp`，不联网、不弹窗、不修改项目外文件。
