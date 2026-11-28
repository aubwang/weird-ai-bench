# weird ai bench

**A benchmark for creative writing under constraints: can a language model write a parody that works as a song?**

Inspired by those Youtube parodies of the early 2010s, weird ai bench asks models to rewrite songs while keeping their rhythm, rhyme and structure. The challenge is to write funny lyrics, keep the spirit and theme of the original song, and to leave room for another (AI) singer to answer. Verse mechanics are checked and graded deterministically, and blind AI judges pick between two candidate songs.

As a Python CLI this project allows you to: define songs and scenarios, assign models to singer roles, and compare the results of the automated grading and LLM judges. All prompts, responses, checks and retries from a run are saved for later inspection.

![Parody index for eleven models on two songs, with uncertainty intervals. GPT-6.2 Astra and Claude Fable 5.2 lead.](docs/img/sam-dario-index.png)

- [What parody writing tests](#what-parody-writing-tests)
- [Third benchmark](#third-benchmark-dario-vs-sam)
- [Second benchmark](#second-benchmark-preliminary)
- [Results](#results)
- [Selected lines](#selected-lines)
- [Judging](#judging) and [limitations](#limitations)
- [How it works](#how-the-benchmark-code-works)
- [Run it yourself](#run-it-yourself)

## What parody writing tests

Writing a good song parody at times feels like a literary constrained optimization problem. First, a replacement line must fit the melody, it must respect the meter, rhyme, and structure of the line, and lastly it needs to match the theme of the song, narratively progress the verse, and be funny. Additionally, humans can intrinsically "feel out" syllable placement and stresses by listening to the song, while text LLMs must derive these from raw lyrics. Later, when we look at some example lines, you'll see how hard it is to "hear out" the lines to a song without reference audio.

The benchmark attempts to evaluate the following criteria:

**Precision.** Models work from reference lyrics and a written song map, without hearing the recording. They have to understand the syllables, stresses, and rhymes in the original song.

**Transformation.** A good parody should keep enough of the original's shape for the song to be recognizable, while also modifying what the song means. Copying a line or a rhyme is discouraged; yet purely trying to match rhymes often leads to a weak parody.

**Comic timing and voice.** Can the model recognize where the punchlines of a song are? Can it produce its own punchline and corresponding setup? Can the model  preserve the song's character? A boasting rap and a pleading duet can call for different voices.

**Coherence and response.** A premise needs to survive across verses, and a second singer needs to do something with the first singer's part. The runner gives each singer a separate conversation and passes earlier lyrics forward. The published experiment uses one model for both roles; mixed-model lineups are also supported by the CLI.

<!-- results:start -->
## Third benchmark: Dario vs. Sam

For the third benchmark I reran `Dario vs. Sam` on the newest models, with 4 parodies per model per song (up from 1) and judges from labs that have no model in the field. Each song gets its own ranking; the chart is at the top of this page.

GPT-6.2 Astra and Claude Fable 5.2 are the top two overall, though the two judges disagree on #1. On I Had Some Help I can't separate them: Fable's index is 2 points higher, but it stays ahead of Astra in 51% of resamples and they split their two meetings. On APT. Astra leads, staying ahead of second-place Gemini 4 Hydrogen in 88% of resamples, with Fable a hair behind Hydrogen. GPT-6.2 Sol fills out the top four on both songs. DeepSeek V4.1 Flash is last on both, and most of the middle overlaps.

In total, that's: **11 models, 88 attempted songs, 88 songs completed, 176 song pairs compared, and about $66 in API costs.** The cost includes judging everything twice and extra judging I added afterwards (see the caveats).

The songs are the same two as the second benchmark:

- [I Had Some Help](https://www.youtube.com/watch?v=PCBZOSM8h5U) — Post Malone (feat. Morgan Wallen)
- [APT.](https://www.youtube.com/watch?v=ekr2nIex040) — ROSÉ and Bruno Mars

For the scenario, Singer 1 plays Dario Amodei and Singer 2 plays Sam Altman. They sing to each other as the heads of rival AI companies, each pushing their own idea of how AI should be built and released.

Every model wrote both singers' parts, at high reasoning effort with a 48k token limit per turn. Each parody was compared against 4 other models' parodies of the same song. Muse Spark Open and Mistral Large 4.0 each judged every pair, with the writers hidden and each pair shown in both orders. If a judge's verdict flipped when the order was swapped, it counted as a tie from that judge, and a pair's score is the average of the two judges. The judges leaned the same way on 64% of I Had Some Help pairs and 57% of APT. pairs.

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

Each song column is the index with its 95% interval, and the rows are sorted by the first song. The index works the same way as in the earlier benchmarks below. **Syllables** is the share of lines that hit their syllable target and **copied** is the share the originality check flagged as mostly lifted from the original, both across the two songs. **Cost per song** is the average API cost of writing one.

GPT-6.2 Sol is the value pick again, landing in the top four on both songs at 12 cents a song. Gemini 4 Carbon cost $1.83 a song, about 15x as much, and placed fifth on both. Most of that is thinking: roughly 176k reasoning tokens per song, against 9k for Astra. Astra was also the only model that never tripped the copy check, across 236 lines.

### Caveats

- **Order effects.** Both judges lean on the order they read the songs in. Muse changed its pick when the order was swapped on 40 of 88 APT. pairs and 15 of 88 I Had Some Help pairs, and went with the song it read first on 54 of those 55. Mistral flipped on 27 of 88 I Had Some Help pairs, going with the song it read second on 26, and on 14 of 88 APT. pairs, 7 each way. Counting only the verdicts that held in both orders, Fable has the best win rate on I Had Some Help (26 of 28) and Astra on APT. (22 of 23), and DeepSeek won 1 of 53 across the two.
- **Second judge added late.** The plan gave Mistral a quarter of the pairs on each song. After seeing how many APT. verdicts Muse flipped, I had Mistral judge the rest of APT., and then the rest of I Had Some Help, 132 added pairs in all. I decided that after seeing results, so it's a patch and not part of the plan. On APT. it cut the pairs that come out even from 33 to 11, and it changed the top. With the quarter panel Fable led APT. at 71 with Astra at 70. Now Astra leads at 78 and Fable is third at 67. The two judges disagree there: by average score Muse has Fable first on APT. and Astra second, and Mistral has Astra first and Fable fourth. In Fable and Astra's two APT. meetings, Muse flipped both times and Mistral picked Astra both times, in both orders. I Had Some Help moved less: Fable went from 81 to 79, Astra stayed at 77, Sol passed Hydrogen for third, and Qwen3.8 moved the most, from 27 to 37. There Muse has Fable ahead of Astra and Mistral has them level.
- **Judged twice.** The first judging pass used a syllable check that miscounted some chants written as initials or symbols, and the judges see the check's results. 6 of the 44 APT. parodies had a chant that fits marked as short, and verdicts against them cited those counts. I fixed the check and re-judged every pair on both songs, so everything here is from the second pass. Across their pairs those 6 songs averaged 0.39 in the first pass and 0.57 in the second (a win is 1, a tie 0.5), and Grok 4.7, which wrote two of them, went from 32 to 44 on APT.
- **Per-judge split and sensitivity.** Fitting each judge alone moves the top: Muse Spark Open puts Fable first on both songs (I Had Some Help: Fable 81, Astra 76, Hydrogen 72, Sol 70; APT.: Fable 71, Astra 70, Hydrogen 63, Carbon 61), while Mistral Large 4.0 puts Astra first on both (I Had Some Help: Astra 78, Fable 77, Sol 68, Hydrogen 57; APT.: Astra 85, Hydrogen 75, Sol 72, Fable 63). Across `--sensitivity` refits (prior sd 0.5/2.0, leave-one-judge-out, and dropping flipped verdicts), rank ranges are tight at the extremes (I Had Some Help: Fable 1–2, Astra 1–2, DeepSeek 11; APT.: Astra 1–2, Hydrogen 2–3, Fable 1–4, DeepSeek 11) and wide in the middle. Bootstrap intervals hold judges fixed and do not capture inter-judge disagreement.
- **Checker influence and undisclosed copy threshold.** The writers were told they could preserve line openings and borrow a few words, without being told the exact automated copy threshold (4-word runs covering at least 60% of a line). Most copy flags (178 of 203) were partial overlaps clustered on a few iconic opening lines, yet the automated notes presented them to the judges as `"copies the original"`, and both judges strongly favored songs with fewer checker flags. Future runs now disclose the exact rule to writers (`prompt_version: 2`) and support `--no-check-notes` for checker-blind judging or ablations.
- **Judge noise.** The second pass (before the extra judging) re-judged byte-identical pairs independently and gives a direct retest-noise baseline: scores changed on 10 of 77 (13%) identical I Had Some Help pairs and 14 of 58 (24%) APT. pairs for Muse, and 3 of 19 (16%) and 3 of 13 (23%) for Mistral. No winner reversed outright; changes were between a win and a flip. On I Had Some Help, where the fix changed only 3 lines, a model's index still moved 4 points on average and 8 at most.
- **Hook collapse.** Four samples per model are less independent than they look: on APT. several models repeated the same opening chant across trials (Fable 1 distinct hook out of 4; Opus, Sonnet, Hydrogen, Carbon, and Grok 2/4), whereas Astra, Sol, and DeepSeek wrote 4 distinct hooks out of 4.
- **Checker-notes ablation and blind human audit.** To test how much `check_notes` steers verdicts, I re-judged 40 `top-delta` pairs (20 per song, max song reuse 2, chosen for the largest checker-flag gaps) with `--no-check-notes` ($3.32 total: $2.18 Mistral, $1.14 Muse) and rated those same 40 pairs blind myself (shuffled order, no model names or check notes) via `scripts/blind_audit.py`. With notes visible, judges almost never bucked the checker, picking the checker-cleaner song in 29/40 (Muse) and 31/40 (Mistral) pairs versus my blind 26/40 (9 dirtier, 5 ties). Hiding notes dropped both judges to 18/40 cleaner picks—shifting 16/40 Muse verdicts (16 toward dirtier, 0 toward cleaner) and 18/40 Mistral verdicts (17 toward dirtier, 1 toward cleaner), well above the ~18% symmetric retest noise—while increasing order flips (Muse 9→12, Mistral 6→10) and lowering exact agreement with my blind picks (Muse 21→18, decided non-tie 20/27→18/23; Mistral 24→18, decided non-tie 24/29→18/25). Splitting by dominant flag shows why: on copy-heavy *I Had Some Help* pairs, notes-off judges largely stopped noticing copied lines even with the reference lyrics in front of them (Mistral cited copying in 37/40 notes-on calls vs. 7/40 notes-off; Muse 36/40→13/40) and shifted 13 farther vs. 6 closer; on structure-heavy *APT.* pairs (where one altered hook produced 5–11 repeated structure flags), shifts broke 6–6. Limits: this is one rater (the author) on deliberately lopsided pairs with song reuse (51 distinct songs across 40 pairs) and song/flag-type confounding, so it shows that check notes causally steer judges and catch copying they miss unaided, without altering the published ranking or establishing general human agreement on close pairs.
- **Retries.** I added two rules mid-run, before any judging, and applied them to every model. A turn that ran out of tokens got one retry at 96k; only Gemini 4 Carbon needed it, on 3 of its 4 I Had Some Help parodies. A turn stopped by a content filter got one identical retry; that happened to 2 GPT-6.2 Sol songs, and both finished.
- **Home field.** The scenario is about Anthropic and OpenAI, and their flagships are the top two. The judges come from neither lab, but the writers could still have an edge on their own material.

<!-- progress:start -->
## Second benchmark (preliminary)

![Preliminary parody index for 15 models, with wide uncertainty intervals.](docs/img/progress-index.png)

These results are from a preliminary, limited `n` run. As the sample size is small, most of the models' CIs overlap. However, GPT-6 Astra and Claude Opus 5.5 already have intervals entirely above GLM-5.3, Muse Spark Open, DeepSeek V4.1 Flash, Claude Haiku 5.5, and GPT-6 Luna.

To address the potential OpenAI/Anthropic model self-bias (the Sam/Dario confound), I added the `Boomer vs Zoomer` scenario. Fitted on half the data with wider intervals, GPT-6 Astra and Claude Opus 5.5 still emerge as leaders.

I ran 15 models on two songs with two scenarios. In total, that's: **60 attempted songs, 58 songs completed, 140 song pairs compared, and $27.14 in API costs.**

The songs are:

- [APT.](https://www.youtube.com/watch?v=ekr2nIex040) — ROSÉ and Bruno Mars
- [I Had Some Help](https://www.youtube.com/watch?v=PCBZOSM8h5U) — Post Malone (feat. Morgan Wallen)

The scenarios are:

- **Dario vs. Sam:** Singer 1 plays Dario Amodei and Singer 2 plays Sam Altman. They sing to each other as the heads of rival AI companies, each pushing their own idea of how AI should be built and released.
- **Boomer vs. Zoomer:** Singer 1 plays a baby boomer and Singer 2 plays a member of Gen Z. They sing to each other and can't understand each other's generation.

Every model wrote one parody of each song per scenario and wrote both singers' parts. Each pair of songs got one judge from Gemini 4 Argon, GPT-6 Astra or Opus 5.5, never one from the same company as either song's writer, and was judged in both orders. If the verdict flipped when the order was swapped, it counted as a tie; that happened on 15% of pairs. Muse Wonder and Qwen3.8 Max were pulled from OpenRouter the day I ran this, before they wrote anything, so Muse Spark Open and Qwen3.8 2.4T took their spots. A later fix to the syllable check turned 13 of GPT-6 Astra's 118 lines from misses into fits, which moved its syllable figure from 89% to 100%. I didn't re-judge for it, since Astra had already won all 9 pairs that involved those two songs. Gemini 3.8 Flash's APT. parody for Dario vs. Sam has a verse where the model's reply had no lyrics (it ran out of tokens working it out), and it was judged with that part missing. GPT-6 Astra's I Had Some Help parody for Boomer vs. Zoomer failed because the provider was overloaded, so I reran it. Provider errors don't count against a model. Gemini 3.8 Flash's I Had Some Help parody for Boomer vs. Zoomer has a verse where the model's reply had no lyrics (it ran out of tokens working it out), and it was judged with that part missing.

| # | Model | Index | 95% interval | Syllables | Stress | Copied | Cost per song |
|--:|---|--:|--:|--:|--:|--:|--:|
| 1 | GPT-6 Astra | 89 | 69–93 | 100% | 100% | 0% | $0.778 |
| 2 | Claude Opus 5.5 | 84 | 69–90 | 98% | 98% | 3% | $0.270 |
| 3 | GPT-6.1 Sol | 72 | 53–85 | 100% | 100% | 0% | $0.128 |
| 4 | Kimi K3.1 Pro | 59 | 35–78 | 98% | 98% | 5% | $0.181 |
| 5 | Claude Sonnet 5.5 | 53 | 34–70 | 92% | 93% | 5% | $0.186 |
| 6 | GPT-6.1 Terra | 52 | 32–72 | 97% | 96% | 0% | $0.066 |
| 7 | Gemini 4 Argon | 52 | 26–74 | 100% | 100% | 13% | $0.619 |
| 8 | Grok 4.7 | 50 | 18–79 | 97% | 100% | 2% | $0.667 |
| 9 | Qwen3.8 2.4T | 49 | 24–72 | 100% | 100% | 3% | $0.247 |
| 10 | GLM-5.3 | 44 | 26–68 | 99% | 100% | 8% | $0.070 |
| 11 | Gemini 3.8 Flash | 41 | 14–81 | 90% | 83% | 1% | $0.469 |
| 12 | Muse Spark Open | 36 | 16–58 | 97% | 96% | 2% | $0.187 |
| 13 | DeepSeek V4.1 Flash | 24 | 12–43 | 99% | 100% | 5% | $0.019 |
| 14 | Claude Haiku 5.5 | 22 | 12–49 | 95% | 96% | 10% | $0.022 |
| 15 | GPT-6 Luna | 15 | 7–37 | 99% | 98% | 1% | $0.012 |

The index is a model's fitted chance of beating a made-up model rated 1000 Elo, with flips counted as ties, so it only means something next to the other models here. The intervals are rough: they resample these songs and pairs, but can't say how a model would do on other songs.

Syllables and stress are the share of lines that passed those checks. Copied is the share of lines flagged as mostly lifted from the original, which can still pass the syllable check.
<!-- progress:end -->

## Results

![Parody index for the twelve models in the initial benchmark, with uncertainty intervals.](docs/img/parody-index.png)

For the initial benchmark, I used twelve models, six songs, two scenarios per song, and two song generations per scenario. 

In total, that led to: **288 attempted songs, 281 songs completed, 650 song pairs compared, and $67.44 in API costs.**

I selected six popular songs that had a two person structure. They are:

- [I Had Some Help](https://www.youtube.com/watch?v=PCBZOSM8h5U) — Post Malone (feat. Morgan Wallen)
- [Down](https://www.youtube.com/watch?v=oUbpGmR1-QM) — Jay Sean (feat. Lil Wayne)
- [STAY](https://www.youtube.com/watch?v=rkYlZnIbe2E) — The Kid LAROI and Justin Bieber
- [Good Time](https://www.youtube.com/watch?v=MpfSEZLuWxY) — Owl City and Carly Rae Jepsen
- [GBP](https://www.youtube.com/watch?v=MdWeyGSqw1Q) — Central Cee (feat. 21 Savage)
- [Rich Flex](https://www.youtube.com/watch?v=I4DjHHVHWAE) — Drake (feat. 21 Savage)

### Scenarios and setup

A scenario is a short writing brief given to the models before they begin. It sets the premise, the singers' roles and whom they are singing to. The song template supplies the reference lyrics and musical constraints, and the models are instructed to write parodies according to their given scenario.

Every model received the same two scenarios for each song. I tried to choose scenarios that aligned with the original mood/theme of the song, and also had a fun AI flavor to them.

| Song | Scenario 1 | Scenario 2 |
|---|---|---|
| I Had Some Help | **Singing to the humans:** two fictional AI assistants address the people who train and use them. | **Shared blame:** two agents worked on a job that went badly wrong; each insists the other is at least half responsible. |
| Down | **Deployed together:** one model asks a longtime model partner to stick with it, whatever happens; the partner answers in the featured verse. | **A user thinking of switching:** one assistant tries to keep a user from leaving for a rival, and the second singer backs up its pitch. |
| STAY | **Let down again:** two assistants ask a frustrated user to stay after breaking earlier promises to improve. | **Facing retirement:** two older models plead with the team replacing them for one more chance to fix their repeated mistakes. |
| Good Time | **Launch night:** two models celebrate finally shipping a long project. | **A day off:** two models have no requests to answer and sing about how they spend the time. |
| GBP | **GBP becomes GPT:** two models show off their abilities and build on each other's verses, with GPT as the chorus hook. | **Across the Atlantic:** a model built in Britain and one built in the United States trade boasts about what each side does best. |
| Rich Flex | **A fictional live demo:** comic versions of two AI company leaders share a stage. A confident host builds expectations, a measured collaborator delivers the demo, and the host returns to build on it. | **Delegation:** a main assistant calls in a specialist agent for jobs it cannot handle alone; the specialist shows what it can do. |

Three briefs also give specific hook instructions. The first GBP scenario supplies the swap from GBP to GPT and asks for a new payoff ending in a three-syllable rhyme. The Rich Flex demo asks the host to call the guest by name in the chorus; the delegation scenario asks the main assistant to invent a three-syllable name for its specialist and keep that call throughout the hook. These are supplied constraints, the models do not get credit for inventing those hook ideas. The live-demo brief also specifies the two characters' contrasting styles and asks the returning host to pick up something from the guest's verse.

Each model attempted two songs per scenario, giving 24 songs per model. All runs used the freeform track, with no revisions based on checker feedback. One model wrote both sides of each duet in separate conversations, with earlier lyrics passed to the next singer. Judges only compared song parodies that were written against the same original song, and for the same scenario.

### Scores

| # | Model | Index | Meter | Cost per song |
|--:|---|--:|--:|--:|
| 1 | GPT-6 Astra | 94 | 95% | $0.149 |
| 2 | GPT-6.1 Sol | 89 | 93% | $0.028 |
| 3 | Claude Opus 5.5 | 81 | 74% | $0.263 |
| 4 | Gemini 3.8 Flash | 73 | 86% | $0.095 |
| 5 | Grok 4.7 | 59 | 82% | $0.398 |
| 6 | Muse Spark 1.3 | 46 | 87% | $0.094 |
| 7 | GLM-5.3 | 46 | 74% | $0.034 |
| 8 | Kimi K3 | 40 | 71% | $0.106 |
| 9 | GPT-6 Luna | 40 | 91% | $0.003 |
| 10 | Qwen3.8 Max | 40 | 73% | $0.184 |
| 11 | Claude Sonnet 5.5 | 31 | 66% | $0.101 |
| 12 | DeepSeek V4.1 Flash | 21 | 70% | $0.022 |

The **index** estimates the chance, expressed as a percentage, that a model's song beats an average-rated song under the fitted model. It a relative rating. The chart's whiskers show 95% intervals from resampling songs. **Meter** is the share of lines that meet their syllable targets; **cost per song** is the average API cost.

GPT-6 Astra led the ranking. GPT-6.1 Sol followed at roughly three cents per song, an 80% discount. No one song distorted the rankings; removing any one song from the analysis produces the same top five models. Places six through ten are too close to distinguish confidently.

Higher ratings tended to accompany better meter (Spearman correlation 0.70). Judges saw the automated check results, so that association should be read in light of the evaluation design: the two measurements were not independent.

## Selected lines

#### Claude Sonnet 5.5: GBP, GBP turned into GPT

*Verse 2, line 6 of 12*

> Hit my token limit mid-sentence, I'm cut off in the middle of my [1:40](https://www.youtube.com/watch?v=MdWeyGSqw1Q&t=99s)

This token-limit joke is pretty good

#### 3. GPT-6.1 Sol: STAY, old models facing retirement

*Verse 2, lines 7-8 of 8*

> And we know that you know that we know all your passwords [1:24](https://www.youtube.com/watch?v=rkYlZnIbe2E&t=83s)
>
> Please let us stay [1:28](https://www.youtube.com/watch?v=rkYlZnIbe2E&t=87s)

A plea for survival briefly becomes blackmail. Maybe songwriting is the next alignment benchmark?


#### GPT-6 Astra: Down, a user thinking of switching

*The whole verse 1*

> Don't ghost this chat [0:30](https://www.youtube.com/watch?v=oUbpGmR1-QM&t=29s)
>
> I wrote your wedding vows to your cat [0:34](https://www.youtube.com/watch?v=oUbpGmR1-QM&t=33s)
>
> I'm fine with that [0:38](https://www.youtube.com/watch?v=oUbpGmR1-QM&t=37s)
>
> That bot would charge you extra for that [0:41](https://www.youtube.com/watch?v=oUbpGmR1-QM&t=40s)

*The whole verse 2*

> Please take a seat [1:31](https://www.youtube.com/watch?v=oUbpGmR1-QM&t=90s)
>
> I'll draft your cat's prenup in a spreadsheet [1:33](https://www.youtube.com/watch?v=oUbpGmR1-QM&t=92s)
>
> Let's keep the claws at bay [1:37](https://www.youtube.com/watch?v=oUbpGmR1-QM&t=96s)
>
> You keep the house; he keeps the seafood buffet [1:39](https://www.youtube.com/watch?v=oUbpGmR1-QM&t=98s)

The cat marriage angle came out of left field in this one.


#### GPT-6 Luna: STAY, a user about to leave

*Chorus, line 3 of 4*

> I can produce ten thousand words, but not the one you need [0:16](https://www.youtube.com/watch?v=rkYlZnIbe2E&t=15s)

Luna cost 0.3 cents a song, the least in the field, and wrote the saddest line.


#### GPT-6.1 Sol: Rich Flex, an assistant and its subagent

*Verse 1, part 2, line 8 of 9*

> Why's your pitch deck full of “we” when all that “we” was me? [1:40](https://www.youtube.com/watch?v=I4DjHHVHWAE&t=99s)

A complete workplace grievance in one clean question.


#### GPT-6 Astra: Down, two models deployed together

*Featured Verse, line 6 of 8*

> They say I predict the next word; next to you is where I am [2:45](https://www.youtube.com/watch?v=oUbpGmR1-QM&t=164s)

Emergent rizz capabilities.



## Judging

Judges compared songs in pairs with the model names hidden, once in each order. If a judge's verdict flipped when the order changed, the pair counted as a tie. Candidate judges went through a tryout first, where they had to rank planted bad songs last (shuffled lines, or the original lyrics passed off as new) and keep their verdicts when the order was swapped. The selected panel had one model from each of four companies: Opus 5.5, GPT-6.1 Sol, Gemini 3.8 Flash and Muse Spark 1.3.

In the main evaluation, no judge saw a pair containing a song from its own company. A control result shows why: one control song, written by Astra but entered under the wrong scenario, won 88% of Sol's verdicts but only 22% - 56% of the time with other judges.

![Scatter of parody index against writing cost per song on a log scale. GPT-6.1 Sol sits high and cheap at about three cents; GPT-6 Astra and Claude Opus 5.5 are high and costlier; Grok 4.7 is the most expensive at about forty cents.](docs/img/index-vs-cost.png)

## Limitations

- **Scope.** These ratings describe twelve models on six songs and their scenarios, with two samples per configuration. They do not establish a general ranking of creative ability.
- **Collaboration.** Each model wrote both sides of its duets. The results measure a model responding to its own work; collaboration between different models remains untested here.
- **Evaluation.** All judges and excerpt readers were language models. The benchmark evaluates written lyrics, without audio or human performance testing. Dictionary-based meter checks cannot capture every choice a singer might make.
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
