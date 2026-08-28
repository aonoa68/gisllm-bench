#!/usr/bin/env python3
"""図1: 3層採点の流れ（GISA2026 原稿用）

  python3 docs/figures/fig1_grading.py

出力: fig1_grading.pdf（ベクタ・本番用）, fig1_grading.png（確認用 300dpi）

刷り上がりでの可読性を優先し，配色はグレースケールで判別できる濃淡のみとする．
強調は「黙誤」の箱だけに与える．本稿の主眼がそこにあるため．
説明文は図中に置かず，本文側の図キャプションに記す．
"""
import pathlib

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Polygon

plt.rcParams["font.family"] = "Hiragino Sans"
plt.rcParams["pdf.fonttype"] = 42   # フォントを埋め込む（印刷時の文字化け防止）

OUT = pathlib.Path(__file__).resolve().parent
INK, FILL, ACCENT = "#1a1a1a", "#f2f2f2", "#d5d5d5"

fig, ax = plt.subplots(figsize=(6.8, 3.4))
ax.set_xlim(0, 100); ax.set_ylim(-4, 56); ax.axis("off")


def box(x, y, w, h, text, *, fill=FILL, lw=1.0, bold=False, fs=9):
    ax.add_patch(FancyBboxPatch(
        (x - w / 2, y - h / 2), w, h,
        boxstyle="round,pad=0.5,rounding_size=1.0",
        linewidth=lw, edgecolor=INK, facecolor=fill))
    ax.text(x, y, text, ha="center", va="center", fontsize=fs,
            color=INK, fontweight="bold" if bold else "normal", linespacing=1.45)


def diamond(x, y, w, h, text, fs=9):
    ax.add_patch(Polygon([(x, y + h / 2), (x + w / 2, y), (x, y - h / 2),
                          (x - w / 2, y)], closed=True, linewidth=1.0,
                         edgecolor=INK, facecolor="white"))
    ax.text(x, y, text, ha="center", va="center", fontsize=fs, color=INK)


def arrow(x1, y1, x2, y2):
    ax.add_patch(FancyArrowPatch((x1, y1), (x2, y2), arrowstyle="-|>",
                                 mutation_scale=10, linewidth=1.0,
                                 color=INK, shrinkA=1, shrinkB=1))


def label(x, y, text, fs=8):
    ax.text(x, y, text, ha="center", va="center", fontsize=fs, color=INK,
            bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="none"))


# 左列: 生成 → 実行
box(13, 48, 20, 7, "LLM")
arrow(13, 44.2, 13, 39.8); label(23, 42, "コマンド生成")
box(13, 36, 24, 8, "コンテナ内で実行\n（ネットワーク遮断）", fs=8)

# 中列: 3層判定
arrow(25.5, 36, 36.5, 36)
diamond(48, 36, 23, 11, "L1  実行可否")
arrow(48, 30.2, 48, 24.8); label(43, 27.5, "合格")
diamond(48, 19, 23, 11, "L2  座標系")
arrow(48, 13.2, 48, 7.8); label(43, 10.5, "合格")
diamond(48, 2, 23, 11, "L3  幾何一致")

# 右: 不合格の行き先
arrow(60, 36, 73, 36); label(66, 38.6, "不合格")
box(86, 36, 24, 8, "実行エラー\n終了コード ≠ 0", fs=8)

arrow(60, 19, 70, 19); label(65, 21.6, "不合格")
arrow(60, 2, 70, 7); label(65, 2.6, "不合格")
ax.plot([70, 70], [7, 19], color=INK, linewidth=1.0)
arrow(70, 13, 73.5, 13)
box(87, 13, 27, 12,
    "黙誤（silent wrong result）\n終了コード 0 だが結果が誤り",
    fill=ACCENT, lw=1.8, bold=True, fs=7.5)

# 正答
arrow(36.5, 2, 25.5, 2); label(31, 4.6, "合格")
box(13, 2, 20, 7, "正答")

fig.tight_layout(pad=0.2)
for ext in ("pdf", "png"):
    fig.savefig(OUT / f"fig1_grading.{ext}", dpi=300, bbox_inches="tight",
                facecolor="white")
print("wrote fig1_grading.{pdf,png}")
