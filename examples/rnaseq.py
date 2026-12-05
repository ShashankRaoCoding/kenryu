"""A small bulk RNA-seq workflow, as plain functions.

Nothing here imports nagare: type hints are enough. Settings (int, float,
bool, str, Literal) become widgets; DataFrame and Figure become sockets.
"""

from __future__ import annotations

from typing import Literal

import numpy as np
import pandas as pd
from matplotlib.figure import Figure
from scipy import stats


def simulate_counts(n_genes: int = 2000, per_group: int = 6, changed_genes: int = 150,
                    fold_change: float = 3.0, seed: int = 1) -> pd.DataFrame:
    """Toy count matrix: genes × samples, groups A and B, some genes changed."""
    rng = np.random.default_rng(seed)
    base = rng.lognormal(mean=3, sigma=1.5, size=n_genes)
    effect = np.ones(n_genes)
    hit = rng.choice(n_genes, size=min(changed_genes, n_genes), replace=False)
    effect[hit] = np.where(rng.random(len(hit)) < 0.5, fold_change, 1 / fold_change)
    cols, data = [], []
    for g, scale in (("A", np.ones(n_genes)), ("B", effect)):
        for i in range(per_group):
            depth = rng.uniform(0.7, 1.3)
            mu = base * scale * depth
            # negative binomial with dispersion 0.1
            data.append(rng.negative_binomial(n=10, p=10 / (10 + mu)))
            cols.append(f"{g}{i + 1}")
    return pd.DataFrame(np.array(data).T, index=[f"gene{i:05d}" for i in range(n_genes)], columns=cols)


def load_counts(path: str = "counts.csv") -> pd.DataFrame:
    """Read a genes × samples count table (first column: gene IDs)."""
    return pd.read_csv(path, index_col=0)


def filter_low_counts(counts: pd.DataFrame, min_total: int = 10) -> pd.DataFrame:
    """Keep genes with at least min_total reads across all samples."""
    return counts[counts.sum(axis=1) >= min_total]


def normalise_cpm(counts: pd.DataFrame, log: bool = True) -> pd.DataFrame:
    """Counts per million, optionally log2(CPM + 1)."""
    cpm = counts / counts.sum(axis=0) * 1e6
    return np.log2(cpm + 1) if log else cpm


def pca(data: pd.DataFrame, n_components: int = 2, scale: Literal["none", "zscore"] = "none") -> pd.DataFrame:
    """Principal components of the samples (columns)."""
    x = data.T.to_numpy(dtype=float)
    x = x - x.mean(axis=0)
    if scale == "zscore":
        sd = x.std(axis=0)
        x = x / np.where(sd == 0, 1, sd)
    u, s, _ = np.linalg.svd(x, full_matrices=False)
    k = max(1, min(n_components, len(s)))
    explained = s**2 / (s**2).sum()
    cols = [f"PC{i + 1} ({explained[i] * 100:.0f}%)" for i in range(k)]
    return pd.DataFrame(u[:, :k] * s[:k], index=data.columns, columns=cols)


def plot_pca(pcs: pd.DataFrame) -> Figure:
    """Samples on the first two components, coloured by group (first letter)."""
    fig = Figure(figsize=(4.2, 3.4))
    ax = fig.add_subplot()
    groups = pcs.index.str[0]
    y = pcs.iloc[:, 1] if pcs.shape[1] > 1 else np.zeros(len(pcs))
    for g in sorted(set(groups)):
        m = groups == g
        ax.scatter(pcs.iloc[:, 0][m], np.asarray(y)[m], label=g, s=40)
    for name, xv, yv in zip(pcs.index, pcs.iloc[:, 0], y):
        ax.annotate(name, (xv, yv), fontsize=7, xytext=(3, 3), textcoords="offset points")
    ax.set_xlabel(pcs.columns[0])
    ax.set_ylabel(pcs.columns[1] if pcs.shape[1] > 1 else "")
    ax.legend(frameon=False)
    fig.tight_layout()
    return fig


def differential_expression(data: pd.DataFrame, group_a: str = "A", group_b: str = "B") -> pd.DataFrame:
    """Welch t-test per gene between columns starting with group_a and group_b (on log data)."""
    a = data.loc[:, data.columns.str.startswith(group_a)]
    b = data.loc[:, data.columns.str.startswith(group_b)]
    if a.shape[1] < 2 or b.shape[1] < 2:
        raise ValueError(f"need at least two samples per group; found {a.shape[1]} ({group_a}) and {b.shape[1]} ({group_b})")
    t, p = stats.ttest_ind(b, a, axis=1, equal_var=False)
    p = np.nan_to_num(p, nan=1.0)
    order = np.argsort(p)
    ranked = p[order] * len(p) / (np.arange(len(p)) + 1)
    padj = np.empty_like(p)
    padj[order] = np.minimum.accumulate(ranked[::-1])[::-1].clip(max=1)  # Benjamini-Hochberg
    out = pd.DataFrame({"log2fc": b.mean(axis=1) - a.mean(axis=1), "t": t, "p": p, "padj": padj}, index=data.index)
    return out.sort_values("p")


def volcano_plot(de: pd.DataFrame, padj_cutoff: float = 0.05, lfc_cutoff: float = 1.0) -> Figure:
    """log2 fold change against -log10 p, significant genes highlighted."""
    fig = Figure(figsize=(4.2, 3.4))
    ax = fig.add_subplot()
    sig = (de["padj"] < padj_cutoff) & (de["log2fc"].abs() >= lfc_cutoff)
    y = -np.log10(de["p"].clip(lower=1e-300))
    ax.scatter(de["log2fc"][~sig], y[~sig], s=4, c="#9a9a9a", alpha=.5, label="n.s.")
    ax.scatter(de["log2fc"][sig], y[sig], s=6, c="#d1495b", label=f"padj < {padj_cutoff}, |lfc| ≥ {lfc_cutoff} ({int(sig.sum())})")
    for x in (-lfc_cutoff, lfc_cutoff):
        ax.axvline(x, lw=.6, ls="--", c="#666")
    ax.set_xlabel("log2 fold change")
    ax.set_ylabel("-log10 p")
    ax.legend(frameon=False, fontsize=7, loc="upper left")
    fig.tight_layout()
    return fig


def top_genes(de: pd.DataFrame, n: int = 20, direction: Literal["both", "up", "down"] = "both") -> pd.DataFrame:
    """The n most significant genes, optionally only up- or down-regulated."""
    if direction == "up":
        de = de[de["log2fc"] > 0]
    elif direction == "down":
        de = de[de["log2fc"] < 0]
    return de.head(n)


def split_groups(data: pd.DataFrame, group_a: str = "A") -> tuple[pd.DataFrame, pd.DataFrame]:
    """Two outputs: the columns of group_a, and the rest."""
    m = data.columns.str.startswith(group_a)
    return data.loc[:, m], data.loc[:, ~m]
