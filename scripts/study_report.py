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
from weird_ai_bench.leaderboard import _score as rec_score, fit_additive_bt, singer_weights, to_elo  # noqa: E402
from weird_ai_bench.verify import norm_text  # noqa: E402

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
    cost = defaultdict(list)
    copied, copy_total = defaultdict(int), defaultdict(int)
    syl_pass, syl_total = defaultdict(int), defaultdict(int)
    index = defaultdict(dict)
    for song in songs:
        for run in song["runs"]:
            cost[run["config"]["models"][0]].append(run["usage"]["cost"])
        for row in song["lb"]["table"]:
            index[row["model"]][song["slug"]] = (f"{preference(row['elo']):.0f} "
                                                 f"({preference(row['elo_lo']):.0f}–{preference(row['elo_hi']):.0f})")
            copied[row["model"]] += row["metrics"]["copied"]
            copy_total[row["model"]] += row["metrics"]["copy_checked"]
            syl_pass[row["model"]] += row["metrics"]["syllables"]["passed"]
            syl_total[row["model"]] += row["metrics"]["syllables"]["total"]
    out = ["| Model | " + " | ".join(s["title"] for s in songs) + " | Syllables | Copied | Cost per song |",
           "|---|" + "--:|" * (len(songs) + 3)]
    for row in sorted(songs[0]["lb"]["table"], key=lambda r: -r["elo"]):
        m = row["model"]
        syl = f"{syl_pass[m] / syl_total[m]:.0%}" if syl_total[m] else "–"
        cpy = f"{copied[m] / copy_total[m]:.0%}" if copy_total[m] else "–"
        out.append(f"| {label(m)} | " + " | ".join(index[m][s["slug"]] for s in songs)
                   + f" | {syl} | {cpy} | ${sum(cost[m]) / len(cost[m]):.2f} |")
    return "\n".join(out)


def per_judge_rankings(song):
    """Fit each judge's resolved verdicts separately on the same prior."""
    lb = song["lb"]
    prior_sd = (lb.get("analysis") or {}).get("prior_sd", 1.0)
    weights_of = {r["id"]: singer_weights(r) for r in song["runs"]}
    by_judge = defaultdict(list)
    for rec in lb["records"]:
        if rec.get("status") == "unresolved" or rec.get("judge") == "forfeit":
            continue
        wa, wb = weights_of.get(rec["a"]), weights_of.get(rec["b"])
        if wa and wb and wa != wb:
            by_judge[rec["judge"]].append((wa, wb, float(rec_score(rec))))
    out = {}
    for judge, comps in by_judge.items():
        fit = fit_additive_bt(comps, prior_sd=prior_sd)
        out[judge] = [(m, preference(to_elo(v))) for m, v in sorted(fit.items(), key=lambda kv: -kv[1])]
    return out


def hook_distinctiveness(song):
    """Unique normalized generated hook (or opening chorus) lines per model across its trials."""
    by_model = defaultdict(list)
    for run in song["runs"]:
        spec = run["spec_snapshot"]
        hook = None
        hook_author = None
        for key in spec["generation_order"]:
            part = run["parts"].get(key) or {}
            if part.get("author") in ("fixed", "original"):
                continue
            lines = part.get("lines") or []
            for ls, text in zip(spec["sections"][key]["lines"], lines):
                if ls.get("hook"):
                    hook = norm_text(text)
                    hook_author = part.get("author")
                    break
            if hook is not None:
                break
        if hook is None:
            for key in spec["generation_order"]:
                sec = spec["sections"][key]
                part = run["parts"].get(key) or {}
                if part.get("author") in ("fixed", "original"):
                    continue
                lines = part.get("lines") or []
                if sec.get("sung_by") and lines:
                    hook = norm_text(lines[0])
                    hook_author = part.get("author")
                    break
        if hook is not None:
            models = run["config"]["models"]
            model = (models[hook_author - 1]
                     if isinstance(hook_author, int) and 1 <= hook_author <= len(models)
                     else models[0])
            by_model[model].append(hook)
    return {m: (len(set(hs)), len(hs)) for m, hs in by_model.items()}


def retest_noise(study, slug, judging="judging", baseline="judging-first-pass"):
    """Share of byte-identical judge-pair inputs whose score changed between independent passes."""
    p1 = study / baseline / slug / "judgments.jsonl"
    p2 = study / judging / slug / "judgments.jsonl"
    if not (p1.exists() and p2.exists()) or p1.resolve() == p2.resolve():
        return {}

    def load_cache(path):
        rows = {}
        for line in path.read_text().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("status") == "unresolved" or not r.get("a_input_sha256"):
                continue
            x, y = sorted(((r["a"], r["a_input_sha256"]), (r["b"], r["b_input_sha256"])))
            score = float(rec_score(r)) if r["a"] == x[0] else 1.0 - float(rec_score(r))
            rows[(r["judge"], r.get("judge_version"), x, y)] = (score, r.get("responses"))
        return rows

    first, second = load_cache(p1), load_cache(p2)
    stats = defaultdict(lambda: [0, 0])  # judge -> [changed, identical]
    for key, (s1, resp1) in first.items():
        if key in second:
            s2, resp2 = second[key]
            # Skip copied cache entries with identical response payloads rather than independent reruns.
            if resp1 and resp1 == resp2:
                continue
            judge = key[0]
            stats[judge][1] += 1
            if abs(s1 - s2) > 1e-9:
                stats[judge][0] += 1
    return {j: tuple(v) for j, v in sorted(stats.items())}


def judge_lines(songs, study=None, judging="judging"):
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
        for judge, ranked in per_judge_rankings(song).items():
            top = ", ".join(f"{label(m)} {score:.0f}" for m, score in ranked[:4])
            out.append(f"{song['title']} ({label(judge)} alone): {top}")
        if lb.get("sensitivity"):
            ranges = ", ".join(f"{label(m)} {lo}-{hi}" for m, (lo, hi) in lb["sensitivity"]["rank_range"].items())
            out.append(f"{song['title']} sensitivity rank ranges: {ranges}")
        hooks = hook_distinctiveness(song)
        if hooks:
            summary = ", ".join(f"{label(m)} {u}/{n}" for m, (u, n) in sorted(hooks.items()))
            out.append(f"{song['title']} distinct hooks: {summary}")
        if study is not None:
            for judge, (changed, total) in retest_noise(study, song["slug"], judging).items():
                out.append(f"{song['title']} retest noise ({label(judge)}): {changed}/{total} "
                           f"({changed / total:.0%}) identical pairs changed score")
    return out


def render(plan, songs, out, title, bar_stickers=None):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch, Polygon, Rectangle
    from PIL import Image

    stickers = {}
    if bar_stickers is not None:
        with Image.open(bar_stickers[1]) as asset:
            pair = asset.convert("RGBA")
        midpoint = pair.width // 2
        for provider, left, right in (("openai", 0, midpoint), ("anthropic", midpoint, pair.width)):
            sticker = pair.crop((left, 0, right, pair.height))
            alpha = sticker.getchannel("A").point(lambda value: 255 if value >= 128 else 0)
            box = alpha.getbbox()
            if box is not None:
                x0, y0, x1, y1 = box
                stickers[provider] = sticker.crop((x0 - 8, y0 - 8, x1 + 8, y1 + 8))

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
        panel_stickers = stickers.copy() if bar_stickers and song["slug"] == bar_stickers[0] else {}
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
            bar = FancyBboxPatch((i - .36, 0), .72, score, boxstyle="round,pad=0,rounding_size=0.1",
                                 facecolor=COLORS.get(provider, "#777d88"), edgecolor="none", zorder=3)
            ax.add_patch(bar)
            # The number sits at the foot of the bar so the whisker never crosses it.
            ax.text(i, 2.2, f"{score:.0f}", ha="center", va="bottom", color="white", fontsize=13,
                    weight="bold", zorder=6)
            ax.vlines(i, lo, hi, color="#333333", linewidth=1.15, zorder=5)
            ax.hlines([lo, hi], i - .09, i + .09, color="#333333", linewidth=1.15, zorder=5)
            sticker = panel_stickers.pop(provider, None)
            if sticker is not None:
                # Fit between the score label and the lower whisker cap.
                height_available = min(33, min(lo, score) - 17)
                if height_available > 0:
                    # Clip the staggered bolts above the score, leaving the bar fill visible.
                    footer = 10
                    field = Rectangle((i - .36, footer), .72, score - footer, transform=ax.transData)
                    # Size the bolt in physical units so the narrow, stepped silhouette
                    # keeps its proportions as the model count changes.
                    dx, dy = ax.transData.transform((1, 1)) - ax.transData.transform((0, 0))
                    bolt_height = .45 * dx / dy
                    bolt = ((.64, 1), (.52, .54), (1, .56), (.24, 0), (.44, .38), (0, .36))
                    band = 0
                    bottom = footer - bolt_height * .48
                    while bottom < score:
                        for col in range(3):
                            left = i - .49 + .50 * col - .25 * (band % 2)
                            points = [(left + .45 * .42 * u, bottom + bolt_height * v) for u, v in bolt]
                            flash = Polygon(points, facecolor="white", edgecolor="none", zorder=4)
                            ax.add_patch(flash)
                            flash.set_clip_path(field)
                        band += 1
                        bottom += bolt_height * 1.16
                    artwork = ax.inset_axes([i - .31, 14, .62, height_available], transform=ax.transData)
                    artwork.imshow(sticker, interpolation="lanczos")
                    artwork.set_axis_off()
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
    ap.add_argument("--bar-stickers", nargs=2, metavar=("SONG_SLUG", "IMAGE"),
                    help="place a transparent sticker pair in the top OpenAI (left) and Anthropic (right) bars")
    args = ap.parse_args()
    plan, songs = load(args.study, args.judging)
    if args.bar_stickers and args.bar_stickers[0] not in {song["slug"] for song in songs}:
        ap.error(f"no panel for song slug {args.bar_stickers[0]!r}")
    print(table(songs), "\n")
    print("\n".join(judge_lines(songs, args.study, args.judging)))
    if args.out:
        try:
            print(render(plan, songs, args.out, args.title, args.bar_stickers))
        except ImportError:
            ap.error("install plotting support with: uv sync --extra plot")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
