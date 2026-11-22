"""Chart and results table for a finished paired study, one panel per song.

    uv run --extra plot python scripts/study_report.py runs/sam-dario-final --out docs/img/sam-dario-index

Reads STUDY/plan.json and STUDY/judging/<song>/leaderboard.json (--judging names another pass, such
as judging-first-pass). Songs are fitted separately, so each gets its own panel on a shared scale.
Prints the Markdown table and the facts the write-up quotes; makes no API calls.
"""
import argparse
import json
from collections import defaultdict
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from weird_ai_bench.chart import COLORS, preference  # noqa: E402

LABELS = {
    "anthropic/claude-fable-5.2": "Claude Fable 5.2", "anthropic/claude-opus-5.5": "Claude Opus 5.5",
    "anthropic/claude-sonnet-5.5": "Claude Sonnet 5.5", "openai/gpt-6.2-astra": "GPT-6.2 Astra",
    "openai/gpt-6.2-sol": "GPT-6.2 Sol", "google/gemini-4-carbon": "Gemini 4 Carbon",
    "google/gemini-4-hydrogen": "Gemini 4 Hydrogen", "x-ai/grok-4.7": "Grok 4.7",
    "moonshotai/kimi-k3.1-pro": "Kimi K3.1 Pro", "qwen/qwen3.8-2.4t-a95b": "Qwen3.8 2.4T",
    "deepseek/deepseek-v4.1-flash-1017": "DeepSeek V4.1 Flash",
    "meta/muse-spark-open": "Muse Spark Open", "mistralai/mistral-large-4-0": "Mistral Large 4.0",
}
INK, MUTED = "#252525", "#6b6b6b"


def label(model):
    return LABELS.get(model) or model.split("/", 1)[-1]


def load(study, judging="judging"):
    """Each song's leaderboard and the songs that were judged, in the plan's order."""
    plan = json.loads((study / "plan.json").read_text())
    songs = []
    for slug in plan["songs"]:
        folder = study / judging / slug
        runs = [json.loads(p.read_text()) for p in sorted(folder.glob("2026*.json"))]
        songs.append({"slug": slug, "title": runs[0]["spec_snapshot"]["title"], "runs": runs,
                      "lb": json.loads((folder / "leaderboard.json").read_text())})
    return plan, songs


def table(songs):
    """One row per model, sorted by the first song's index. Checks and cost pool both songs."""
    cost, copied, lines, fit = defaultdict(list), defaultdict(int), defaultdict(int), defaultdict(int)
    index = defaultdict(dict)
    for song in songs:
        for run in song["runs"]:
            cost[run["config"]["models"][0]].append(run["usage"]["cost"])
        for row in song["lb"]["table"]:
            index[row["model"]][song["slug"]] = (f"{preference(row['elo']):.0f} "
                                                 f"({preference(row['elo_lo']):.0f}–{preference(row['elo_hi']):.0f})")
            copied[row["model"]] += row["metrics"]["copied"]
            lines[row["model"]] += row["metrics"]["copy_checked"]
            fit[row["model"]] += row["metrics"]["syllables"]["passed"]
    out = ["| Model | " + " | ".join(s["title"] for s in songs) + " | Syllables | Copied | Cost per song |",
           "|---|" + "--:|" * (len(songs) + 3)]
    for row in sorted(songs[0]["lb"]["table"], key=lambda r: -r["elo"]):
        m = row["model"]
        out.append(f"| {label(m)} | " + " | ".join(index[m][s["slug"]] for s in songs)
                   + f" | {fit[m] / lines[m]:.0%} | {copied[m] / lines[m]:.0%} | ${sum(cost[m]) / len(cost[m]):.2f} |")
    return "\n".join(out)


def judge_lines(songs):
    out = []
    for song in songs:
        lb = song["lb"]
        first, second = (r["model"] for r in sorted(lb["table"], key=lambda r: -r["elo"])[:2])
        ahead = next(a for a in lb["adjacent"] if a["higher"] == first)
        model = {r["id"]: r["config"]["models"][0] for r in song["runs"]}
        direct = [float(r["score_a"]) if model[r["a"]] == first else 1 - float(r["score_a"])
                  for r in lb["records"] if {model[r["a"]], model[r["b"]]} == {first, second}]
        out.append(f"{song['title']}: {label(first)} stays ahead of {label(second)} in {ahead['ahead_share']:.0%} "
                   f"of resamples; direct verdicts for {label(first)}: {direct}")
        cost = sum(r.get("known_cost") or 0 for r in lb["records"])
        out.append(f"{song['title']}: {len(lb['records'])} judge records, ${cost:.2f}; warnings: {lb['warnings'] or 'none'}")
        for judge, j in song["lb"]["by_judge"].items():
            out.append(f"{song['title']}: {label(judge)} judged {j['resolved']} pairs and reversed with "
                       f"the order on {j['order_flips']} ({j['flips_to_first_shown']} toward the song shown first)")
        for jp in song["lb"]["judge_pairs"]:
            out.append(f"{song['title']}: both judges leaned the same way on {jp['agree']:.0%} of "
                       f"{jp['pairs']} shared pairs")
    return out


def render(plan, songs, out, title):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch

    plt.rcParams.update({"font.family": "DejaVu Sans", "svg.fonttype": "none"})
    n = len(songs)
    height = 3.2 + 5.1 * n
    fig = plt.figure(figsize=(14, height), facecolor="white")
    y = lambda inches: 1 - inches / height  # noqa: E731  (measure down from the top edge)
    fig.text(.06, y(.72), title, fontsize=30, fontfamily="DejaVu Serif", weight="bold")
    fig.text(.06, y(1.16), "Creative preference in constrained songwriting", fontsize=15)
    lb = songs[0]["lb"]
    main, second = (label(j) for j in lb["judges"][:2])
    fig.text(.06, y(1.6), f"Judges: {main} + {second}  ·  "
             f"{lb['pairs'] - lb.get('forfeits', 0)} judged pairs per song  ·  "
             f"{sum(s['lb'].get('forfeits', 0) for s in songs)} forfeits", fontsize=11, color=MUTED)
    fig.text(.95, y(1.6), "weird ai bench", ha="right", color="#777777", fontsize=11, weight="bold")
    for k, song in enumerate(songs):
        top = 2.25 + 5.1 * k
        ax = fig.add_axes([.06, y(top + 3.25), .89, 3.0 / height])
        rows = sorted(song["lb"]["table"], key=lambda r: -r["elo"])
        fig.text(.06, y(top), song["title"], fontsize=17, weight="bold", color=INK)
        # The second judge's coverage can differ by song, so each panel states its own.
        by_judge = song["lb"]["by_judge"]
        judges = song["lb"]["judges"]
        covered = by_judge[judges[1]]["scheduled"]
        every = by_judge[judges[0]]["scheduled"]
        fig.text(.95, y(top), "Both judges on every pair" if covered == every else
                 f"{label(judges[0])} on every pair, {label(judges[1])} on {covered} of {every}",
                 ha="right", fontsize=11, color=MUTED)
        ax.set_ylim(0, 100)
        ax.set_xlim(-.65, len(rows) - .35)
        ax.set_yticks([0, 25, 50, 75, 100])
        ax.tick_params(axis="both", length=0, labelsize=10, colors="#666666")
        ax.grid(axis="y", linestyle=(0, (2, 4)), color="#d5d5d5", zorder=0)
        for spine in ax.spines.values():
            spine.set_visible(False)
        names = []
        for i, row in enumerate(rows):
            provider = row["model"].split("/")[0]
            score = preference(row["elo"])
            lo, hi = preference(row["elo_lo"]), preference(row["elo_hi"])
            ax.add_patch(FancyBboxPatch((i - .36, 0), .72, score, boxstyle="round,pad=0,rounding_size=0.1",
                                        facecolor=COLORS.get(provider, "#777d88"), edgecolor="none", zorder=3))
            # The number sits at the foot of the bar so the whisker never crosses it.
            ax.text(i, 2.2, f"{score:.0f}", ha="center", va="bottom", color="white", fontsize=13,
                    weight="bold", zorder=6)
            ax.vlines(i, lo, hi, color="#333333", linewidth=1.15, zorder=5)
            ax.hlines([lo, hi], i - .09, i + .09, color="#333333", linewidth=1.15, zorder=5)
            names.append(label(row["model"]) + "\n" + provider)
        ax.set_xticks(range(len(rows)), names, rotation=40, ha="right", color=INK, fontsize=10)
    per = len(songs[0]["runs"]) // len(plan["models"])
    notes = ["Index = estimated win probability (%) against a 1000-Elo reference opponent. "
             "Each song is fitted on its own.",
             "Whiskers: 95% bootstrap intervals, conditional on the tested songs.",
             f"{len(plan['models'])} models x {n} songs x 1 scenario x {per} trials; neither judge's lab has "
             "a model in the field. A verdict that flips with the order counts as a tie."]
    for k, note in enumerate(notes):
        fig.text(.06, (.92 - .26 * k) / height, note, fontsize=10, color="#666666")
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out.with_suffix(".png"), dpi=180, facecolor="white")
    plt.close(fig)
    return out.with_suffix(".png")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("study", type=Path)
    ap.add_argument("--out", type=Path, help="output stem for the PNG; omit to print the table only")
    ap.add_argument("--title", default="weird ai bench parody index: Dario vs. Sam")
    ap.add_argument("--judging", default="judging", help="folder under STUDY holding the judging pass")
    args = ap.parse_args()
    plan, songs = load(args.study, args.judging)
    print(table(songs), "\n")
    print("\n".join(judge_lines(songs)))
    if args.out:
        try:
            print(render(plan, songs, args.out, args.title))
        except ImportError:
            ap.error("install plotting support with: uv sync --extra plot")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
