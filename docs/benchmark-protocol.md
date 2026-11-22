# Working benchmark protocol

This is the working profile for evaluating how models handle creative writing under constraints: following musical structure, transforming meaning, sustaining a premise, and responding to another singer. It measures capabilities on this task, not general intelligence. It does not change the published leaderboard or establish singing quality from text alone.

Give every model the same reviewed musical guidance. Guidance defines the task; comparing guidance against no guidance is optional research, not a prerequisite for the benchmark. Keep older templates and results available as historical baselines.

## Writer setup

- Use a reviewed template with explicit line counts, rhyme groups, source reference, and score-derived rhythm where available. Describe omissions or rearrangements; an excerpt is not a full performance.
- Use `--track freeform --guidance full --rhythm beats --retries 0`. There is one writing attempt per turn. Keep declared template gates and tolerances unchanged across comparisons.
- Put source-device descriptions in `craft_notes`. Notes describe rhetorical or musical structure, not new jokes or proposed answers. Any one cue may change, but enough other features should keep the lyrics recognizable as a transformation of the source.
- Hold singer roles, scenario, guidance, effort, token limit, temperature and sampling policy fixed across the models being compared. To measure each model's own performance, give it every singer role; treat mixed-model collaboration as a separate experiment.
- Keep calibration examples and human-written answers out of writer prompts. Inspect and save the actual prompts before generation.

A free, synthetic prompt preview:

```sh
uv run weird-ai-bench run \
  --spec examples/rhythm.yaml --scenario none \
  --model provider/model --names assigned --persona 'Singer 1' \
  --track freeform --guidance full --rhythm beats --retries 0 \
  --effort medium --max-tokens 32000 --dry-run
```

The example has one singer. For a two-singer template, supply two `--model` and two `--persona` arguments. The provider/model placeholder is suitable for this offline preview only.

## Judge setup

The rubric belongs inside the judge prompt. Feedback explains the judgment; it is not a second numerical score. Keep humor, recognizable transformation, coherence, and the applicable melody-fit/interplay criteria explicit. A funny rewrite may receive weak craft credit if it loses the source's identity; retaining source phrases without changing their point should also earn weak craft credit.

Compare complete songs blindly with judges from different model families than the writers. Show each pair in both orders. Opposite winners contribute a tie. A win and an explicit tie give the preferred song 0.75. Report each judge separately; any consensus rule must be declared before collecting judgments.

For the Sam/Dario experiment, use the leaderboard option `--held-out-panel --judge meta/muse-spark-open --judge mistralai/mistral-large-4-0`. Writer labels are hidden and lyrics are shown verbatim. Muse reads every completed pair and Mistral reads a quarter selected by pair ID before verdicts. Each shared pair contributes the mean of its resolved judge scores to the fit. Report order reversals separately from explicit ties. Use a fresh schedule for this experiment and save it with `--schedule`. Each writing turn starts with a 48,000-token limit at high effort.

During batch one, after Carbon exhausted that limit and before judging, the owner amended the protocol for every writer. A turn that reaches the limit without returning an answer gets one retry with the same model and prompt at 96,000 tokens. Later turns start at 48,000 again. Preserve completed turns and record available usage for both attempts. Report completion counts for all models. The quality chart uses scheduled pairs where both songs completed, so it measures preference conditional on completion. Report the number of eligible comparisons alongside it.

After judging, the syllable check turned out to miscount spelled-out chants and a few other words, and judges had cited the wrong counts. The owner fixed the check (scoring version 7), rescored every song offline, and re-judged every scheduled pair on both templates with the same judges, judge prompt, schedule and both orders. No writer saw checker output, so the lyrics stand. The first pass is kept whole beside the second. Rankings use the second pass, the cost total includes both, and the write-up says so.

The two-template study uses four fresh self-duets per model and template. Schedule four distinct opponents for each output within its template. Interpret the two template-specific charts separately. The local study plan freezes model IDs, inputs, pairings and judge assignments before writing begins. Run `scripts/paired_study.py PLAN check` for an offline prompt preview, then `batch-one` for one output per model and template. Review reported costs before `remaining`. Run `judge` after writing is complete. The launcher resumes completed slots and caches both judge orders together per judge and pair.

For an experiment with two judges on every pair, use the panel cap (`--max-judges-per-pair 2`). When the judges are also contestants, that takes a panel of at least four families: with three, each pairing of two judge families has one eligible judge, and the leaderboard warns about it. Before trusting a judge, read its order flips by direction. A judge that flips mostly toward the first-shown song is following the order, and its verdicts on the pairs only it may judge decide those matchups. Keep invalid or missing responses unresolved rather than silently counting them as valid ties. Save failed generation attempts and apply the declared forfeit policy.

Use the normal within-group leaderboard to compare different models under the same setup. Inspect saved explanations and lyrics for concrete successes and failures as well as reporting the rating.

If separately studying a guidance treatment, use one common judging endpoint for both arms and document it. The standard mixed-comparison path preserves each song's original criteria, and the model leaderboard skips pairs with identical model contributions; it is not a treatment-effect analysis. Do not silently replace saved template snapshots to force content groups together.

## Report separate outcomes

- **Judged preference:** pair outcomes, order sensitivity, inter-judge disagreement and concrete explanations. These are opinions under a declared rubric.
- **Mechanical adherence:** counts and denominators for syllables, stress, rhyme, structure and copying flags. These checks retain their configured gate roles; calling them diagnostics does not switch gates off. They do not prove singability.
- **Human agreement:** before publishing a ranking, have a person vote blind on a sample of the judged pairs, chosen without looking at the verdicts, and report how often each judge leaned the same way. Until then the ranking says what these judges prefer, not what is funny.
- **Human recognition, when available:** the exact question and yes/no/unsure responses. Keep unsure separate. A chorus recognition rating is not an overall full-song preference or permission to copy.
- **Cost, effort and failures:** all attempted jobs, saved partial outputs, successful-call costs and any missing usage information. Report output and reasoning tokens per song from `stats`: the same `--effort` setting is not the same amount of thinking across providers.

Do not blend judged preference with mechanical adherence into an arbitrary 50/50 result. The judge already sees the diagnostics. The legacy per-song rubric mode can emit a `singability_blended` side field; this working profile uses pairwise preferences and does not rank on that field. Preserve existing originality checks and report increased source overlap as a trade-off, not automatically as successful recognition.

## Reproducibility

Freeze the templates, scenario, criteria text, source-code revision or hashes, dependency lockfile, model IDs, full settings, initial prompts, pair schedule, and analysis rules before paid calls. A content hash identifies that packet; saved snapshots preserve what a run used. Refuse a mismatched packet and create a new version when the setup changes. This reproduces inputs and offline analysis, not stochastic provider responses.

Keep private song assets, exact private run manifests and human feedback in the gitignored local folders described in `AGENTS.md`. Public examples must remain synthetic. Do not publish the exploratory results as a stable ranking or pool different songs and treatment groups without an explicit analysis design.

After the second pass, Muse had reversed with the presentation order on 40 of 88 pairs on one template, every time toward the song shown first. On 2026-11-22 the owner gave every scheduled pair on that template the second judge (Mistral) as well, reusing every existing verdict and judging only Mistral's 66 added pairs, and later that day did the same for the other template. Both were decided after seeing results and are disclosed as post-hoc amendments. The quarter-panel results are kept in `judging-quarter-panel/` and the change is recorded in the plan's `panel_amendment`.
