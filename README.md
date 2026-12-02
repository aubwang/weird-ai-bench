# weird ai bench

**A benchmark for creative writing under constraints: can a language model write a parody that works as a song?**

![Parody artwork of two men clasping hands under fireworks.](docs/img/parody-artwork.png)

![Parody index for eleven models on two songs, with uncertainty intervals. GPT-6.2 Astra and Claude Fable 5.2 lead.](docs/img/sam-dario-index.png)

Inspired by those Youtube parodies of the early 2010s, weird ai bench asks models to rewrite songs while keeping their rhythm, rhyme and structure. The challenge is to write funny lyrics, keep the spirit and theme of the original song, and to leave room for another (AI) singer to answer. Verse mechanics are checked and graded deterministically, and blind AI judges pick between two candidate songs.

As a Python CLI this project allows you to: define songs and scenarios, assign models to singer roles, and compare the results of the automated grading and LLM judges. All prompts, responses, checks and retries from a run are saved for later inspection.

- [What parody writing tests](#what-parody-writing-tests)
- [The results: A Dario vs. Sam parody](#the-results-a-dario-vs-sam-parody)
- [Selected lines](#selected-lines)
- [Caveats](#caveats) and [limitations](#limitations)
- [How it works](#how-the-benchmark-code-works)
- [Run it yourself](#run-it-yourself)

## What parody writing tests

Writing a good song parody at times feels like a literary constrained optimization problem. First, when you write a replacement line it has to fit the melody, it must respect the meter, rhyme, and structure of the line, and lastly it needs to match the theme of the song, narratively progress the verse, and be funny (hopefully). It's a tricky and fun exercise that made me wonder if AI would be any good at it.

This repo is my attempt to benchmark AI on writing parody lyrics. It looks at the following:

**Precision.** Models work from reference lyrics and a written song map, without hearing the recording. They have to understand the syllables, stresses, and rhymes in the original song.

**Transformation.** A good parody should keep enough of the original's shape for the song to be recognizable, while also modifying what the song means. There's a balance to be struck here (dare I call it "taste?"), between how much you borrow from the existing song and how much stuff is brand new.

**Comic timing and voice.** Can the model recognize where the punchlines of a song are? Can it produce its own punchline and corresponding setups and payoffs? Can the model preserve the song's character?

**Coherence and response.** A somewhat unique part of this benchmark, I tested only songs that involved two singing "voices" as a way to examine how well models can carry a premise across verses, parts, and speakers. The published experiment uses one model for both roles (e.g. one model writes the entire song), but the bundled CLI does have a mode where two models can collaborate and write a song together.

<!-- results:start -->
## The results: A Dario vs. Sam parody

This benchmark evaluates eleven models that are asked to write song parodies based on a `Dario vs Sam` AI lab rivalry scenario. I used two unique song templates or base songs, which are:

- [I Had Some Help](https://www.youtube.com/watch?v=4QIZE708gJ4) — Post Malone (feat. Morgan Wallen)
- [APT.](https://www.youtube.com/watch?v=ekr2nIex040) — ROSÉ and Bruno Mars

Every model wrote both singers' parts, at high reasoning effort with a 48k token limit per turn. Each parody was compared pairwise against 4 other models' parodies of the same song.

Muse Spark Open and Mistral Large 4.0 each judged every pair, with the writers hidden and each pair shown in both orders. Additionally, judges were shown the results of an automated meter/rhyme/syllable match/correctness check at the same time.

If a judge's verdict flipped when the order was swapped, it counted as a tie from that judge, and a pair's score is the average of the two judges. 

As a small sanity/taste check, I also evaluated 40 matchups blind (20 per song, chosen for the largest automated-check gaps) and compared my votes against the judges' votes. On pairs where both sides picked a clear winner, I agreed with Mistral Large 4.0 83% of the time (24/29) and with Muse Spark Open 74% of the time (20/27), with the remaining 11 and 13 pairs involving a tie or order-flip from one side.


In total, the below table represents: **11 models, 88 song parodies written, 176 song pairs compared, and about $66 in API costs.** The cost includes judging everything twice and extra judging I added afterwards (see the caveats).


| Model | I Had Some Help | APT. | Syllables | Copied | Cost per song |
|---|--:|--:|--:|--:|--:|
| Claude Fable 5.2 | 79 (63–87) | 67 (51–81) | 100% | 7% | $0.69 |
| GPT-6.2 Astra | 77 (61–89) | 78 (64–85) | 100% | 0% | $0.48 |
| GPT-6.2 Sol | 69 (52–81) | 63 (46–80) | 100% | 4% | $0.12 |
| Gemini 4 Hydrogen | 65 (43–80) | 69 (58–78) | 100% | 5% | $0.57 |
| Gemini 4 Carbon | 56 (37–72) | 59 (45–75) | 100% | 9% | $1.83 |
| Kimi K3.1 Pro | 44 (30–57) | 46 (31–60) | 100% | 11% | $0.18 |
| Claude Opus 5.5 | 44 (31–55) | 48 (36–63) | 98% | 13% | $0.29 |
| Qwen3.8 2.4T | 37 (24–53) | 30 (17–48) | 100% | 10% | $0.44 |
| Claude Sonnet 5.5 | 32 (24–42) | 29 (17–45) | 95% | 8% | $0.14 |
| Grok 4.7 | 31 (16–57) | 44 (27–61) | 100% | 9% | $0.57 |
| DeepSeek V4.1 Flash | 18 (12–29) | 19 (12–32) | 98% | 10% | $0.02 |

Each song column is the index with its 95% song-level bootstrap interval, and the rows are sorted by the first song. The **index** is a model's fitted chance (expressed as a percentage) of beating a 1000-Elo reference opponent under the Bradley-Terry fit, with flips counted as ties. Please note that the ratings are relative. 

**Syllables** is the share of lines that hit a syllable target (based on the lines of the original song) and **copied** is the share of lines that were flagged by an originality check (if a model mostly reused the same words in a given line). **Cost per song** is the average API cost of writing one.

Overall, as expected, the heavier proprietary models tended to perform the best, with GPT Astra 6.2 taking the crown in writing "APT." parodies, and finishing in a close second when writing "I Had Some Help" parodies. GPT Astra gets a bonus "originality" star as it was the only model that never tripped the copy flag, across 236 written lines.

GPT-6.2 Sol is the high performing value pick, landing in the top four on both songs at just 12 cents a song. Interestingly, Gemini 4 Hydrogen at $0.57 a song outperformed the larger Gemini 4 Carbon at $1.83 a song, despite Carbon supposedly being the larger and more compute heavy model. Gemini Carbon actually thought the most (at least CoT wise) at roughly 176k reasoning tokens per song. 

Claude Opus also put in a surprisingly disappointing performance, scoring roughly the same as Kimi K3.1. This is despite Opus being a large model and a relative of Fable, who is a top performer at #1 and #3.

### Selected lines

#### 1. GPT-6.2 Astra — APT.

*Bridge — [listen at 1:40](https://www.youtube.com/watch?v=ekr2nIex040&t=100s) (begins after the spoken lead-in)*

> *(spoken)* So I'm yanking the handbrake, handbrake, handbrake!
>
> *(sung)* Hang on, hang on, it says “Upgrade.”
>
> Tap, tap, tap, tap, tap! It says “Upgrade.”
>
> Call Claude, call Claude! He says “Upgrade.”
>
> Claude, it's me, your dad! He says “Upgrade.”

Even Claude's own creator can't get past the paywall—and **HAND**-brake matches the falling stress of the original line while the held note on "dad" leaves the plea hanging right before the final refrain.

#### 2. Claude Fable 5.2 — I Had Some Help

*Verse 2, lines 5–8 — [listen at 1:40](https://www.youtube.com/watch?v=4QIZE708gJ4&t=100s)*

> You wrote your bot a document
>
> After all that Bezos spent
>
> I ain't nonprofit, you ain't innocent
>
> Can't safety-wash one cent

Four tight lines hitting Constitutional AI, Amazon backing, and the nonprofit tension, closing cleanly on "Can't safety-wash one cent."

#### 3. GPT-6.2 Sol — APT.

*Verse 2, lines 1–4 — [listen at 0:58](https://www.youtube.com/watch?v=ekr2nIex040&t=58s)*

> Ship it Friday, ship it Friday, ship it Friday at five.
>
> Turn those red flags into party lights.
>
> I’m talking ship, tweet, crash, learn, patch it by dawn, come on.
>
> Beta, beta, drinks on me. Tests on you.

The 12-cent value pick turning a reckless Friday deploy into Bruno Mars's party-host verse—and handing the users the QA bill in the exact same syllable count as "drinks on me."

#### 4. Gemini 4 Hydrogen — I Had Some Help

*Chorus, lines 4–6 — [listen at 1:10](https://www.youtube.com/watch?v=4QIZE708gJ4&t=70s)*

> Been scrapin' ev'ry website, headin' straight for jail.
>
> They say loud doom makes the cloud boom.
>
> Bro, you helped me scale!

"They say loud doom makes the cloud boom" is the sharpest one-line summary of the two labs' shared incentive in the whole run, landing on a clean one-note-per-syllable chorus closer.

#### 5. Claude Opus 5.5 — I Had Some Help

*Verse 1, lines 5–8 — [listen at 0:48](https://www.youtube.com/watch?v=4QIZE708gJ4&t=48s)*

> Why'd you mock my fears if you
>
> wrote some doomsday blog posts, one or two?
>
> Gas masks in your bunker with a sea view?
>
> I learned from you:

A mid-table model still landing a sharp verse—"bunker with a sea view" sells the punchline, and "I learned from you" flips the accusation into a former employee crediting his old boss.

### Caveats

- **Retries.** I added two rules mid-run, before any judging, and applied them to every model. A turn that ran out of tokens got one retry at 96k; only Gemini 4 Carbon needed it, on 3 of its 4 I Had Some Help parodies. A turn stopped by a content filter got one identical retry; that happened to 2 GPT-6.2 Sol songs, and both finished.
- **Order effects.** Both judges lean on the order they read the songs in. Muse changed its pick when the order was swapped on 40 of 88 APT. pairs and 15 of 88 I Had Some Help pairs, and went with the song it read first on 54 of those 55. Mistral flipped on 27 of 88 I Had Some Help pairs, going with the song it read second on 26, and on 14 of 88 APT. pairs, 7 each way. Counting only the verdicts that held in both orders, Fable has the best win rate on I Had Some Help (26 of 28) and Astra on APT. (22 of 23), and DeepSeek won 1 of 53 across the two.
- **Second judge added late.** The plan gave Mistral a quarter of the pairs on each song. After seeing how many APT. verdicts Muse flipped, I had Mistral judge the rest of APT., and then the rest of I Had Some Help, 132 added pairs in all. I decided that after seeing results, so it's a patch and not part of the plan. On APT. it cut the pairs that come out even from 33 to 11, and it changed the top. With the quarter panel Fable led APT. at 71 with Astra at 70. Now Astra leads at 78 and Fable is third at 67. The two judges disagree there: by average score Muse has Fable first on APT. and Astra second, and Mistral has Astra first and Fable fourth. In Fable and Astra's two APT. meetings, Muse flipped both times and Mistral picked Astra both times, in both orders. I Had Some Help moved less: Fable went from 81 to 79, Astra stayed at 77, Sol passed Hydrogen for third, and Qwen3.8 moved the most, from 27 to 37. There Muse has Fable ahead of Astra and Mistral has them level.
- **Judged twice.** The first judging pass used a syllable check that miscounted some chants written as initials or symbols, and the judges see the check's results. 6 of the 44 APT. parodies had a chant that fits marked as short, and verdicts against them cited those counts. I fixed the check and re-judged every pair on both songs, so everything here is from the second pass. Across their pairs those 6 songs averaged 0.39 in the first pass and 0.57 in the second (a win is 1, a tie 0.5), and Grok 4.7, which wrote two of them, went from 32 to 44 on APT.
- **Per-judge split and sensitivity.** Fitting each judge alone moves the top: Muse Spark Open puts Fable first on both songs (I Had Some Help: Fable 81, Astra 76, Hydrogen 72, Sol 70; APT.: Fable 71, Astra 70, Hydrogen 63, Carbon 61), while Mistral Large 4.0 puts Astra first on both (I Had Some Help: Astra 78, Fable 77, Sol 68, Hydrogen 57; APT.: Astra 85, Hydrogen 75, Sol 72, Fable 63). Across `--sensitivity` refits (prior sd 0.5/2.0, leave-one-judge-out, and dropping flipped verdicts), rank ranges are tight at the extremes (I Had Some Help: Fable 1–2, Astra 1–2, DeepSeek 11; APT.: Astra 1–2, Hydrogen 2–3, Fable 1–4, DeepSeek 11) and wide in the middle. Bootstrap intervals hold judges fixed and do not capture inter-judge disagreement.
- **Judge noise.** The second pass (before the extra judging) re-judged byte-identical pairs independently and gives a direct retest-noise baseline: scores changed on 10 of 77 (13%) identical I Had Some Help pairs and 14 of 58 (24%) APT. pairs for Muse, and 3 of 19 (16%) and 3 of 13 (23%) for Mistral. No winner reversed outright; changes were between a win and a flip. On I Had Some Help, where the fix changed only 3 lines, a model's index still moved 4 points on average and 8 at most.
- **Hook collapse.** Four samples per model are less independent than they look: on APT. several models repeated the same opening chant across trials (Fable 1 distinct hook out of 4; Opus, Sonnet, Hydrogen, Carbon, and Grok 2/4), whereas Astra, Sol, and DeepSeek wrote 4 distinct hooks out of 4.
- **Checker influence and undisclosed copy threshold.** The writers were told they could preserve line openings and borrow a few words, without being told the exact automated copy threshold (4-word runs covering at least 60% of a line). Most copy flags (178 of 203) were partial overlaps clustered on a few iconic opening lines, yet the automated notes presented them to the judges as `"copies the original"`, and both judges strongly favored songs with fewer checker flags. Future runs now disclose the exact rule to writers (`prompt_version: 2`) and support `--no-check-notes` for checker-blind judging or ablations.
- **Checker-notes ablation and blind human audit.** To test how much `check_notes` steers verdicts, I re-judged 40 `top-delta` pairs (20 per song, max song reuse 2, chosen for the largest checker-flag gaps) with `--no-check-notes` ($3.32 total: $2.18 Mistral, $1.14 Muse) and rated those same 40 pairs blind myself (shuffled order, no model names or check notes) via `scripts/blind_audit.py`. With notes visible, judges almost never bucked the checker, picking the checker-cleaner song in 29/40 (Muse) and 31/40 (Mistral) pairs versus my blind 26/40 (9 dirtier, 5 ties). Hiding notes dropped both judges to 18/40 cleaner picks—shifting 16/40 Muse verdicts (16 toward dirtier, 0 toward cleaner) and 18/40 Mistral verdicts (17 toward dirtier, 1 toward cleaner), well above the ~18% symmetric retest noise—while increasing order flips (Muse 9→12, Mistral 6→10) and lowering exact agreement with my blind picks (Muse 21→18, decided non-tie 20/27→18/23; Mistral 24→18, decided non-tie 24/29→18/25). Splitting by dominant flag shows why: on copy-heavy *I Had Some Help* pairs, notes-off judges largely stopped noticing copied lines, even with the reference lyrics in front of them (Mistral cited copying in 37/40 notes-on calls vs. 7/40 notes-off; Muse 36/40→13/40) and shifted 13 farther vs. 6 closer; on structure-heavy *APT.* pairs (where one altered hook produced 5–11 repeated structure flags), shifts broke 6–6. Limits: this is one rater (the author) on deliberately lopsided pairs with song reuse (51 distinct songs across 40 pairs) and song/flag-type confounding, so it shows that check notes causally steer judges and catch copying they miss unaided, without altering the published ranking or establishing general human agreement on close pairs.
- **Home field.** The scenario is about Anthropic and OpenAI, and their flagships are the top two. The judges come from neither lab, but the writers could still have an edge on their own material.

### Limitations

- **Scope.** These ratings describe eleven models on two songs and one scenario, with four samples per model per song. They do not establish a general ranking of creative ability.
- **Collaboration.** Each model wrote both sides of its duets. The results measure a model responding to its own work; collaboration between different models remains untested here.
- **Evaluation.** The full ranking uses LLM judges without audio or human performance testing; the blind human audit above covers one rater (the author) on 40 lopsided pairs. Dictionary-based meter checks cannot capture every choice a singer might make.
- **Reproducibility.** The public code and synthetic example let you inspect and run the evaluation pipeline. The original lyrics, real-song templates, and the generated songs are not available in this repo.

<!-- results:end -->

## How the benchmark code works

The pipeline separates song structure, writing and evaluation so each can be inspected or changed independently. Templates support solo songs, duets and larger casts, with one model assigned to each singer.

Here is part of the checker's report on the made-up duet that ships with the repo, from `weird-ai-bench check examples/two_voices.txt`:

```text
== Refrain ==
 1. We cross the bridge
    4/4 syl · stress 2/2
 2. We ride the train
    4/4 syl
Adherence: 100%

== Call and response ==
 1. You choose the path
    4/4 syl
 2. I choose the lane
    4/4 syl
Adherence: 100%
```

1. **Define the task.** A YAML template holds the reference lyrics, singer roles, section order and line constraints. A separate scenario supplies the premise. The runner adds formatting rules and judging criteria, without suggesting jokes or topics beyond that scenario.
2. **Write in turns.** Each singer reads the lyrics written so far and contributes its assigned parts. The freeform track gives each part one attempt. The strict track returns failed checks for revision, with up to three retries by default. Both tracks start with the same prompts.
3. **Check the lyrics.** The CMU Pronouncing Dictionary supplies syllables and stress; additional checks cover rhyme, phrasing and structure. An originality gate gives zero credit to lines that repeat a reference line or borrow most of their words in four-word sequences.
4. **Compare finished songs.** Judges see anonymized lyrics, the reference song and the checker's results. Each pair is presented in both orders; inconsistent verdicts count as ties. A panel can exclude judges from the singers' model families.
5. **Estimate model strengths.** A weighted additive Bradley-Terry model fits the pairwise results. Each singer contributes to a song's estimated strength in proportion to its share of the generated lines as performed, so a repeated chorus counts for its writer. A song-level bootstrap gives uncertainty intervals (falling back to pair resampling only when every lineup has a single song); meter is reported separately from the judged rating.

Runs are grouped by their content and settings so different tasks are not silently mixed into one ranking. Incomplete runs are saved, missing parts score zero, and failed songs forfeit their leaderboard comparisons. The [CLI reference](docs/reference.md) describes the checks, grouping rules and statistical fit in detail.


### Make your own base song template

Start from [`two_voices.yaml`](weird_ai_bench/data/specs/two_voices.yaml) as an example and the [authoring guide](docs/authoring.md). `weird-ai-bench spec --spec your-song.yaml` prints the song map and suggests where a line needs syllable slack. For a line that can be sung more than one way, such as with a held note, see [prosody settings](docs/authoring.md#prosody-settings-and-melisma).

## Run it yourself

For new craft-guided experiments, see the [working benchmark protocol](docs/benchmark-protocol.md), including the writer setup, judging rubric and separate mechanical diagnostics.

Start with Python 3.10 or newer. These commands check the bundled example, preview a run and execute the tests without calling a model API.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test]'

weird-ai-bench check examples/two_voices.txt
weird-ai-bench run --model demo/first --model demo/second --dry-run
pytest
```

`check` scores the example lyrics against the template. `--dry-run` prints the prompts each model would get and makes no API calls.

### Write a song parody

Pick two [OpenRouter model IDs](https://openrouter.ai/models) and set your key:

```sh
export OPENROUTER_API_KEY='your-key'
weird-ai-bench run --model provider/model-a --model provider/model-b
```

List models in singer order. The command prints the song and saves a lyric sheet and a full JSON run record under `runs/`. Add `--track freeform` for one attempt per part. To use another OpenAI-compatible endpoint, set `WEIRD_AI_BENCH_BASE_URL` and `WEIRD_AI_BENCH_API_KEY`.

### Compare models

```sh
weird-ai-bench matrix --models provider/model-a,provider/model-b,provider/model-c \
  --tracks strict,freeform --samples 2 --dry-run
# Remove --dry-run to generate the songs.
weird-ai-bench stats runs/
weird-ai-bench leaderboard runs/ --judge provider/independent-judge
```

`matrix` rotates models through the singer roles. `stats` summarizes automated checks without API calls; `leaderboard` requests pairwise judgments and fits model ratings. Use at least three models, or add `--include-self`, to avoid a comparison in which every duet has the same two singers. Choose a judge from a different model family than the singers, or repeat `--judge` to build a panel.

The [CLI reference](docs/reference.md) covers the remaining options and the scoring rules.

### Hear a song

`weird-ai-bench export-song` turns a saved run and your own vocal clips of the original into inputs for [YingMusic-Singer-Plus](docs/song-export.md), which sings the new lyrics to the original melody. It doesn't render audio or change scores.


## License

[MIT license](LICENSE).
