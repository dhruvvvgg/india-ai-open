"""Generate high-DPI PNG evaluation charts directly from frozen JSON reports."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "eval" / "reports"
ASSETS = ROOT / "docs" / "assets"
ASSETS.mkdir(parents=True, exist_ok=True)


def _load(name: str) -> dict:
    with open(REPORTS / name, "r", encoding="utf-8") as f:
        return json.load(f)


def build_comparison_chart() -> Path:
    replay = _load("eval_summary.json")
    v1_raw = _load("untouched_holdout_v1_results.json")
    v1_fix = _load("untouched_holdout_v1_postfix_regression.json")
    v2 = _load("untouched_holdout_v2_results.json")
    v3 = _load("untouched_holdout_v3_results.json")

    labels = [
        "Holdout v1\nDeterministic\n(baseline)",
        "Holdout v1\nRaw First-Pass\n(gpt-6.2-sol)",
        "Holdout v1\nPost-Fix\n(gpt-6.2-sol)",
        "Holdout v2\nFrozen Raw\n(gpt-6.2-sol)",
        "Holdout v3\nFrozen Raw\n(gpt-6.2-sol)",
        "Pilot Replay\n49 Templates\n(deterministic)",
    ]
    # Holdout v1 deterministic baseline is 16/45 as audited in README.md / FREEZE.md
    fracs = [
        (16, 45),
        (int(v1_raw["passed"]), int(v1_raw["total"])),
        (int(v1_fix["passed"]), int(v1_fix["total"])),
        (int(v2["passed"]), int(v2["total"])),
        (int(v3["passed"]), int(v3["total"])),
        (int(replay["passed"]), int(replay["total"])),
    ]
    pcts = [round((p / t) * 100.0, 1) for p, t in fracs]
    colors = ["#64748b", "#3b82f6", "#004788", "#2563eb", "#059669", "#10b981"]

    fig, ax = plt.subplots(figsize=(10.5, 5.2), dpi=220)
    fig.patch.set_facecolor("#ffffff")
    ax.set_facecolor("#ffffff")

    x = range(len(labels))
    bars = ax.bar(x, pcts, width=0.58, color=colors, edgecolor="#e2e8f0", linewidth=0.8, zorder=3)

    ax.set_ylim(0, 118)
    ax.set_ylabel("Outcome Accuracy (%)", fontsize=10.5, fontweight="bold", color="#1e293b")
    ax.set_title(
        "Dellivery NDR Rescue: Frozen Holdout Progression vs. Pilot Replay",
        fontsize=12.5,
        fontweight="bold",
        color="#0f172a",
        pad=14,
    )
    ax.set_xticks(list(x))
    ax.set_xticklabels(labels, fontsize=8.8, color="#334155")
    ax.tick_params(axis="y", labelsize=9, colors="#475569")
    ax.yaxis.grid(True, linestyle="--", alpha=0.45, color="#cbd5e1", zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#cbd5e1")
    ax.spines["bottom"].set_color("#cbd5e1")

    for bar, (p, t), pct in zip(bars, fracs, pcts):
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 2.2,
            f"{pct:.1f}%\n({p}/{t})",
            ha="center",
            va="bottom",
            fontsize=8.5,
            fontweight="bold",
            color="#0f172a",
        )

    fig.text(
        0.5,
        0.015,
        "Source: frozen JSON reports under eval/reports/. Zero safety violations across all evaluated runs.",
        ha="center",
        fontsize=8,
        color="#64748b",
    )
    fig.tight_layout(rect=[0, 0.04, 1, 1])
    out = ASSETS / "eval-comparison.png"
    fig.savefig(out, dpi=220, facecolor="#ffffff", bbox_inches="tight", pad_inches=0.28)
    plt.close(fig)
    return out


def build_breakdown_chart() -> Path:
    replay = _load("eval_summary.json")
    v1_fix = _load("untouched_holdout_v1_postfix_regression.json")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.2, 4.9), dpi=220)
    fig.patch.set_facecolor("#ffffff")

    # Left panel: Holdout v1 post-fix accuracy by language
    lang_order = [
        ("en", "English"),
        ("hinglish", "Hinglish"),
        ("hi", "Hindi\n(Devanagari)"),
        ("ta", "Tamil\n(Script)"),
        ("tanglish", "Tanglish"),
    ]
    l_labels = []
    l_pcts = []
    l_fracs = []
    for key, label in lang_order:
        st = v1_fix["by_language"].get(key)
        if not st:
            continue
        p, t = int(st["passed"]), int(st["total"])
        l_labels.append(label)
        l_pcts.append(round((p / t) * 100.0, 1))
        l_fracs.append((p, t))

    ax1.set_facecolor("#ffffff")
    bars1 = ax1.bar(range(len(l_labels)), l_pcts, width=0.58, color="#004788", edgecolor="#e2e8f0", linewidth=0.8, zorder=3)
    ax1.set_ylim(0, 118)
    ax1.set_xticks(range(len(l_labels)))
    ax1.set_xticklabels(l_labels, fontsize=8.5, color="#334155")
    ax1.set_ylabel("Accuracy (%)", fontsize=10, fontweight="bold", color="#1e293b")
    ax1.set_title("Holdout v1 Post-Fix by Language (n=45)", fontsize=11, fontweight="bold", color="#0f172a", pad=10)
    ax1.yaxis.grid(True, linestyle="--", alpha=0.45, color="#cbd5e1", zorder=0)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    ax1.spines["left"].set_color("#cbd5e1")
    ax1.spines["bottom"].set_color("#cbd5e1")
    for bar, (p, t), pct in zip(bars1, l_fracs, l_pcts):
        ax1.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 2.2,
            f"{pct:.1f}%\n({p}/{t})",
            ha="center",
            va="bottom",
            fontsize=8,
            fontweight="bold",
            color="#0f172a",
        )

    # Right panel: Pilot replay action/safety verification counts
    pin_p, pin_t = int(replay["pincode_rejections_passed"]), int(replay["pincode_rejections_total"])
    scr_p, scr_t = int(replay["script_fidelity_passed"]), int(replay["script_fidelity_total"])
    r_labels = [
        "Reattempt\n(n=97)",
        "Address\n(n=55)",
        "Prepaid\n(n=31)",
        "RTO\n(n=26)",
        "Pincode\nReject",
        "Script\nFidelity",
    ]
    r_fracs = [
        (replay["by_action"]["reattempt"]["passed"], replay["by_action"]["reattempt"]["total"]),
        (replay["by_action"]["address_update"]["passed"], replay["by_action"]["address_update"]["total"]),
        (replay["by_action"]["prepaid"]["passed"], replay["by_action"]["prepaid"]["total"]),
        (replay["by_action"]["rto"]["passed"], replay["by_action"]["rto"]["total"]),
        (pin_p, pin_t),
        (scr_p, scr_t),
    ]
    r_pcts = [round((p / t) * 100.0, 1) for p, t in r_fracs]

    ax2.set_facecolor("#ffffff")
    bars2 = ax2.bar(range(len(r_labels)), r_pcts, width=0.58, color="#059669", edgecolor="#e2e8f0", linewidth=0.8, zorder=3)
    ax2.set_ylim(0, 118)
    ax2.set_xticks(range(len(r_labels)))
    ax2.set_xticklabels(r_labels, fontsize=8.3, color="#334155")
    ax2.set_ylabel("Pass Rate (%)", fontsize=10, fontweight="bold", color="#1e293b")
    ax2.set_title("Pilot Replay Action & Guardrail Checks (0 Safety Violations)", fontsize=11, fontweight="bold", color="#0f172a", pad=10)
    ax2.yaxis.grid(True, linestyle="--", alpha=0.45, color="#cbd5e1", zorder=0)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.spines["left"].set_color("#cbd5e1")
    ax2.spines["bottom"].set_color("#cbd5e1")
    for bar, (p, t), pct in zip(bars2, r_fracs, r_pcts):
        ax2.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 2.2,
            f"{pct:.0f}%\n({p}/{t})",
            ha="center",
            va="bottom",
            fontsize=8,
            fontweight="bold",
            color="#0f172a",
        )

    fig.tight_layout(w_pad=2.8)
    out = ASSETS / "eval-breakdown.png"
    fig.savefig(out, dpi=220, facecolor="#ffffff", bbox_inches="tight", pad_inches=0.28)
    plt.close(fig)
    return out


if __name__ == "__main__":
    p1 = build_comparison_chart()
    p2 = build_breakdown_chart()
    print(f"GENERATED: {p1} ({p1.stat().st_size} bytes)")
    print(f"GENERATED: {p2} ({p2.stat().st_size} bytes)")
