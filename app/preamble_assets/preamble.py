"""WorkKnacks shared preamble: plotting style and XeLaTeX report build.

One provisioned file at the project root serves both as the plotting toolkit
(``import preamble``) and as the report compiler
(``python -B preamble.py <read_dir>``).  Temporary files stay under
``<project>/.workknacks/tmp``.
"""
from __future__ import annotations

from contextlib import contextmanager
import glob
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Iterable, Optional

_HERE = Path(__file__).resolve()
ROOT = _HERE.parents[2] if _HERE.parent.name == 'preamble_assets' else _HERE.parent
_WORKSPACE_TMP = ROOT / '.workknacks' / 'tmp'
if 'MPLCONFIGDIR' not in os.environ:
    _cache = _WORKSPACE_TMP / 'matplotlib'
    _cache.mkdir(parents=True, exist_ok=True)
    os.environ['MPLCONFIGDIR'] = str(_cache)

import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib import rcParams
from matplotlib import font_manager as _fm


def _ensure_latin_modern() -> None:
    """Register TeXLive-shipped Latin Modern Roman OTFs with matplotlib."""
    candidates = []
    for root in (r"D:\texlive", r"C:\texlive", r"/usr/local/texlive"):
        candidates.extend(sorted(glob.glob(os.path.join(
            root, "*", "texmf-dist", "fonts", "opentype", "public", "lm",
        ))))
    env = os.environ.get("WORKKNACKS_LM_FONT_DIR")
    if env and os.path.isdir(env):
        candidates.insert(0, env)
    for directory in candidates:
        for filename in (
            "lmroman10-regular.otf", "lmroman10-bold.otf",
            "lmroman10-italic.otf", "lmroman10-bolditalic.otf",
        ):
            path = os.path.join(directory, filename)
            if os.path.exists(path):
                try:
                    _fm.fontManager.addfont(path)
                except Exception:
                    pass


_ensure_latin_modern()

COLORS = [
    "#1f77b4", "#ff7f0e", "#2ca02c", "#d62728",
    "#9467bd", "#8c564b", "#e377c2", "#7f7f7f",
]

LINE_STYLES = ["-", "--", "-.", ":"]

COLORMAPS = {
    "field": "viridis",
    "amplitude": "magma",
    "signed_field": "coolwarm",
    "probability": "YlOrRd",
    "phase": "bwr",
    "phase_cyclic": "twilight",
    "category": "Pastel1",
}

FIGURE_DPI = 300

_CORNER_LOC = {
    "upper left": "upper left",
    "upper right": "upper right",
    "lower left": "lower left",
    "lower right": "lower right",
    "center left": "center left",
    "center right": "center right",
}

_STYLE_KEYS = (
    "font.family", "font.serif", "font.size",
    "axes.titlesize", "axes.labelsize", "axes.linewidth", "axes.prop_cycle",
    "axes.grid", "axes.axisbelow",
    "xtick.labelsize", "ytick.labelsize",
    "xtick.direction", "ytick.direction",
    "xtick.top", "ytick.right",
    "xtick.major.width", "ytick.major.width",
    "xtick.minor.visible", "ytick.minor.visible",
    "grid.color", "grid.linestyle", "grid.linewidth", "grid.alpha",
    "legend.fontsize", "legend.title_fontsize",
    "lines.linewidth", "lines.markersize",
    "mathtext.fontset", "mathtext.rm", "mathtext.it", "mathtext.bf",
    "savefig.dpi", "figure.dpi",
    "figure.facecolor", "axes.facecolor",
    "figure.figsize",
    "figure.constrained_layout.w_pad", "figure.constrained_layout.h_pad",
)


def figure_style():
    """Apply shared style now; ``with figure_style()`` also restores on exit."""
    saved = {key: rcParams[key] for key in _STYLE_KEYS if key in rcParams}
    rcParams.update({
        "font.family": "serif",
        "font.serif": [
            "Latin Modern Roman", "LM Roman 10",
            "CMU Serif", "DejaVu Serif", "Times New Roman",
        ],
        "font.size": 11.0,
        "axes.titlesize": 16.0,
        "axes.labelsize": 13.0,
        "axes.linewidth": 1.0,
        "axes.prop_cycle": mpl.cycler(color=COLORS),
        "xtick.labelsize": 12.0,
        "ytick.labelsize": 12.0,
        "xtick.major.width": 1.0,
        "ytick.major.width": 1.0,
        "xtick.direction": "out",
        "ytick.direction": "out",
        "xtick.top": True,
        "ytick.right": True,
        "xtick.minor.visible": False,
        "ytick.minor.visible": False,
        "axes.grid": False,
        "axes.axisbelow": True,
        "grid.color": "0.85",
        "grid.linestyle": "--",
        "grid.linewidth": 0.7,
        "grid.alpha": 1.0,
        "legend.fontsize": 11.0,
        "legend.title_fontsize": 11.0,
        "lines.linewidth": 1.6,
        "lines.markersize": 5.5,
        "mathtext.fontset": "cm",
        "mathtext.rm": "Latin Modern Roman",
        "mathtext.it": "Latin Modern Roman:italic",
        "mathtext.bf": "Latin Modern Roman:bold",
        "savefig.dpi": FIGURE_DPI,
        "figure.dpi": 110,
        "figure.facecolor": "white",
        "axes.facecolor": "white",
        "figure.figsize": [8.0, 5.0],
        "figure.constrained_layout.w_pad": 0.12,
        "figure.constrained_layout.h_pad": 0.12,
    })

    @contextmanager
    def scoped():
        try:
            yield
        finally:
            rcParams.update(saved)
            plt.close("all")

    return scoped()


def _iter_axes(ax) -> Iterable:
    try:
        import numpy as np
        for item in np.atleast_1d(ax).ravel():
            yield item
    except Exception:
        yield ax


def polish_axes(ax, grid: bool = True, minor_ticks: bool = False) -> None:
    """Apply shared spine, tick and grid polish to one Axes or an array."""
    for item in _iter_axes(ax):
        for side in ("top", "right", "bottom", "left"):
            item.spines[side].set_visible(True)
            item.spines[side].set_linewidth(1.0)
            item.spines[side].set_color("black")
        item.tick_params(
            axis="both", which="major", direction="out",
            top=True, right=True, length=4.0, width=1.0,
        )
        if minor_ticks:
            item.minorticks_on()
            item.tick_params(
                axis="both", which="minor", direction="out",
                length=2.0, width=0.8,
            )
        else:
            item.tick_params(
                axis="both", which="minor", bottom=False, top=False,
                left=False, right=False,
            )
            try:
                item.minorticks_off()
            except Exception:
                pass
        if grid:
            item.grid(True, which="major", linestyle="--", linewidth=0.7, color="0.85")
            item.set_axisbelow(True)
        else:
            item.grid(False)


def add_legend(ax, loc: Optional[str] = None, corner: Optional[str] = None,
               frameon: bool = True, ncol: int = 1, fontsize=None,
               framealpha: float = 0.95, edgecolor: str = "0.80",
               **kwargs):
    """Place an inside legend in a chosen corner."""
    if corner is not None and loc is None:
        loc = _CORNER_LOC.get(corner, "best")
    legend = ax.legend(
        loc=loc or "best", frameon=frameon, ncol=ncol, fontsize=fontsize,
        framealpha=framealpha, edgecolor=edgecolor, fancybox=True,
        borderpad=0.55, labelspacing=0.4, **kwargs,
    )
    if frameon and legend is not None:
        legend.get_frame().set_linewidth(0.9)
    return legend


def save_pdf(fig, source_path) -> Path:
    """Save vector PDF beside the calling script at the shared DPI."""
    target = Path(source_path).with_suffix(".pdf")
    target.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(target, dpi=FIGURE_DPI)
    return target


def new_figure(nrows=1, ncols=1, polish=True, **kwargs):
    """Create a figure and axes array with constrained layout."""
    kwargs.setdefault("layout", "constrained")
    kwargs.setdefault("squeeze", nrows * ncols == 1)
    fig, axes = plt.subplots(nrows, ncols, **kwargs)
    if polish:
        for item in _iter_axes(axes):
            try:
                if item.name not in ("3d", "polar"):
                    polish_axes(item)
            except Exception:
                pass
    return fig, axes


def add_colorbar(mappable, ax, label="", **kwargs):
    """Attach a shared colorbar to one Axes or an array of Axes."""
    axes = list(_iter_axes(ax))
    if not axes:
        raise ValueError("add_colorbar requires at least one axes")
    fig = axes[0].figure
    if any(item.figure is not fig for item in axes):
        raise ValueError("Colorbar axes must belong to the same figure")
    target = axes[0] if hasattr(ax, "figure") else axes
    colorbar = fig.colorbar(mappable, ax=target, **kwargs)
    if label:
        colorbar.set_label(label)
    colorbar.ax.tick_params(direction="out", width=0.9, length=3.5)
    return colorbar


def _root_for_path(path):
    current = Path(path).resolve()
    if current.is_file():
        current = current.parent
    for parent in (current, *current.parents):
        if (parent / '.workknacks').is_dir():
            return parent
    for parent in (current, *current.parents):
        if (parent / 'preamble.py').is_file():
            return parent
    return ROOT


def _workspace_tmp(root=None):
    base = Path(root).resolve() if root is not None else ROOT
    return base / '.workknacks' / 'tmp'


def _work_root(root=None):
    base = _workspace_tmp(root) / 'reader-builds'
    base.mkdir(parents=True, exist_ok=True)
    return base


def new_reader_work(prefix, root=None):
    work_root = _work_root(root)
    if work_root.resolve() != work_root:
        raise ValueError('Temporary workspace must be local to the project: ' + str(work_root))
    return Path(tempfile.mkdtemp(prefix=prefix, dir=work_root))


def _find_xelatex():
    configured = os.environ.get('TEX_BIN_DIR', '').strip()
    candidates = []
    if configured:
        base = Path(configured).expanduser()
        candidates.extend((base / 'xelatex.exe', base / 'xelatex'))
    found = shutil.which('xelatex')
    if found:
        candidates.insert(0, Path(found))
    for drive in ('D:', 'C:', 'E:'):
        base = Path(drive + '/texlive')
        try:
            if base.is_dir():
                for year_dir in sorted(base.iterdir(), reverse=True):
                    for sub in (
                        'bin/windows/xelatex.exe', 'bin/win32/xelatex.exe',
                        'bin/x86_64-linux/xelatex',
                    ):
                        candidate = year_dir / sub
                        if candidate.is_file():
                            candidates.append(candidate)
        except OSError:
            pass
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def compile_report(read_dir, passes=2, *, work_dir=None, source_name=None):
    read_dir = Path(read_dir).resolve()
    name = source_name or 'read.tex'
    if Path(name).name != name or Path(name).suffix != '.tex':
        raise ValueError('A TeX source name must be a single .tex file in the report directory.')
    source = read_dir / name
    if not source.is_file():
        raise FileNotFoundError(source)
    engine = _find_xelatex()
    if engine is None:
        raise RuntimeError('XeLaTeX is required; install TeX Live and add xelatex to PATH.')
    project_root = _root_for_path(read_dir)
    workspace_tmp = _workspace_tmp(project_root)
    owned_temp = work_dir is None
    work = new_reader_work('reader-build-', project_root) if owned_temp else Path(work_dir).resolve()
    if work == workspace_tmp or not work.is_relative_to(workspace_tmp):
        raise ValueError('Use a task directory under ' + str(workspace_tmp) + ' for compilation.')
    work.mkdir(parents=True, exist_ok=True)
    stem = source.stem
    for suffix in ('.aux', '.out', '.toc', '.lof', '.lot'):
        (work / (stem + suffix)).write_text(
            '\\relax\n' if suffix == '.aux' else '', encoding='utf-8',
        )
    env = os.environ.copy()
    env['TEXINPUTS'] = str(read_dir) + os.pathsep + env.get('TEXINPUTS', '')
    env['openin_any'] = 'r'
    env['openout_any'] = 'p'
    for leaf, names in (
        ('tmp', ('TEMP', 'TMP', 'TMPDIR')),
        ('texvar', ('TEXMFVAR', 'TEXMFCACHE')),
        ('texconfig', ('TEXMFCONFIG',)),
    ):
        directory = work / leaf
        directory.mkdir(exist_ok=True)
        env.update(dict.fromkeys(names, str(directory)))
    env['HOME'] = str(work)
    env['USERPROFILE'] = str(work)
    try:
        for number in range(max(1, int(passes))):
            try:
                result = subprocess.run(
                    [
                        engine, '-no-shell-escape', '-interaction=nonstopmode',
                        '-halt-on-error', '-file-line-error',
                        '-output-directory=' + str(work), source.name,
                    ],
                    cwd=read_dir, env=env, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, timeout=600,
                )
            except subprocess.TimeoutExpired:
                raise RuntimeError('XeLaTeX compilation timed out after 600s; diagnostics: ' + str(work))
            (work / ('pass_%d.log' % (number + 1))).write_bytes(result.stdout)
            if result.returncode:
                raise RuntimeError(
                    'XeLaTeX failed; diagnostics: ' + str(work) + '\n' +
                    result.stdout.decode('utf-8', errors='replace')[-7000:]
                )
        output = source.with_suffix('.pdf')
        pending = work / f'{stem}-publish.pdf'
        shutil.copy2(work / (stem + '.pdf'), pending)
        os.replace(pending, output)
        log = (work / (stem + '.log')).read_text(encoding='utf-8', errors='replace')
        warnings = [
            line for line in log.splitlines()
            if any(word in line for word in ('Warning', 'Overfull', 'Missing character'))
        ]
        if warnings:
            print('\n'.join(warnings))
        print('Compiled', output)
    except BaseException:
        print('Temporary compilation files retained at', work)
        raise
    else:
        if owned_temp:
            shutil.rmtree(work)
    return output


def main(argv=None):
    """Build a paper's read/read.tex with output under .workknacks/tmp."""
    import argparse

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("read_dir", type=Path, help="existing paper's read directory")
    args = parser.parse_args(argv)
    directory = args.read_dir.resolve()
    project_root = _root_for_path(directory)
    if not directory.is_relative_to(project_root):
        parser.error("The read directory must be inside the current project.")
    if directory.name != "read":
        parser.error("Specify the read directory of a paper in this project.")
    if not (directory / "read.tex").is_file():
        parser.error("The directory does not contain read.tex.")
    compile_report(directory, source_name="read.tex")


if __name__ == "__main__":
    main()
