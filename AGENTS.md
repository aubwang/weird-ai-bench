# weird ai bench: agent notes

The README covers usage. This file covers how the repo is kept and why it's
shaped the way it is. `CLAUDE.md` is a symlink to this file.

## Private material stays local

This repo is public. Real songs, their lyrics, parody lyrics, and anything that
names them live only in gitignored folders:

- `songs/local/`: song templates with original lyrics
- `presets/local/`: prewritten sections
- `scenarios/local/`: scenario files
- `tests/local/`: tests that use the files above
- `docs/local/`: private notes and the scripts that build the README results
- `lyrics_*.txt` at the root: raw lyric files

Don't put private files under `weird_ai_bench/data/`, even gitignored ones: hiding
them there means naming them in `.gitignore` or `pyproject.toml`, and those
names are public. Public examples and tests use synthetic text only (the
`two_voices` template). Audio, video and model weights stay untracked. Before
committing, check that nothing staged names a private song outside the results
write-up: `git diff --cached` and `git grep` over the staged tree.

## The published results

The one exception is the results write-up in `README.md`, between the
`<!-- results:start -->` and `<!-- results:end -->` markers, with its charts in
`docs/img/`. weird ai bench is the benchmark's public name. The write-up may
name the real songs and quote lines the models wrote. It never shows the
original lyrics: each parody line links to the moment in the official recording
instead, and lines the originality check flags as close to the original are left
out. Profanity and slurs are starred out.

Inside it, the in-progress block between `<!-- progress:start -->` and
`<!-- progress:end -->` is generated: `docs/local/build_readme.py <run dir>`
fills `docs/local/readme_progress.md` with the run's numbers, table and chart,
and takes its prose from `docs/local/progress_prose.md`, which the owner writes
(`docs/local/draft_prose.py` can ask a model for a first draft to edit). Rebuild
that block rather than editing it. The initial benchmark's results below it are
hand-edited; the generator that first wrote them is gone, so don't regenerate
them. Keep the whole section plain Markdown with no raw HTML, and keep the
original-lyrics rule. The rest of the README is written by hand.

## Tests

```sh
uv run --extra test pytest            # public tests (tests/)
uv run --extra test pytest tests/local  # private tests, when the local files exist
```

Tests use `ScriptedClient`, so they don't need the network.

## Design decisions

- **Content comes from the models.** Prompts give structure only: no roast
  guidance and no topic hints. The only framing is the scenario file the run
  selects. The runner adds the singer list, the output-format rules, the
  song's reference lyrics, and the judge's criteria (melody fit, humor, parody
  craft, coherence, interplay), so writers aren't scored on goals they were
  never told.
- **Songs set their own singer count.** A template has `singers: N`, a run
  gives one model per singer, and one template covers one singer count.
- **Tracks share prompts.** `strict` retries failed checks and `freeform` is
  one shot but still scored, so any difference between them comes from the
  feedback loop.
- **Guidance is its own setting, not a track.** `--guidance none` drops the
  song map from the prompts but keeps the reference lyrics and line counts, so
  it measures whether a model hears the meter instead of following it. It's
  freeform only, since retry feedback would leak the map, and the leaderboard
  never groups guided and unguided songs together.
- **Presets are context, not model output.** They're verified but never
  credited to a model or retried.
- **Prosody settings are discrete.** A line can list several ways to sing it
  (`note_spans`, with their own stress and split), and must fit one of them
  completely under one pronunciation. Only templates that use settings get the
  extra prompt and judge text, so other songs keep their earlier prompts.
- **Copying the original earns nothing.** A generated line made mostly of
  4-grams from the reference lyrics fails the `originality` gate and scores 0,
  since the reference lines pass the meter checks by construction.
- **Judging is blind.** The judge sees "Singer 1", "Singer 2", and so on, and
  model, persona, and family names inside the lyrics are redacted to match. In
  a pair, both songs are redacted the same way: company names of either song's
  family become `[AI name]` on both sides, since redacting "Google" only in
  Google's own song would garble it and hint at its author. It should come from
  a different model family than the singers. The judge also sees the reference
  lyrics, since it rates parody craft, and the automated check results, since a
  model can't count syllables reliably. Every judge gets each criterion's
  definition, not only its name, so judges differ in taste rather than in what
  they think "parody craft" means. Names the setup itself gives every singer
  stay in every song, whichever families are in the pair. The leaderboard judges each pair twice
  with the order swapped. Opposite wins (a flip) count as a tie; a win and a tie
  count 0.75, since that verdict still leans one way. When every family is also a contestant, use a panel of judges from
  several families: each pair skips the judges from its singers' families.
  That exclusion ties some family pairings to one judge, so with one judge per
  pair a share of pairs gets a second judge, covering every family pairing, to
  measure how much the choice of judge matters. A pairing the exclusion leaves
  with a single eligible judge is reported, and so is a judge whose order flips
  run one way; a ranking meant for publication wants two judges on every pair. A schedule saves each pair's
  judges, so a later stage or a bigger panel never moves a paid verdict.
  Meter is reported beside the judged rating, not blended into it. Cached
  judgments are keyed by a hash of what the judge saw, so a rescored run is
  judged again.
- **The fit is weighted additive Bradley-Terry.** A song's strength is its
  singers' model strengths weighted by each singer's share of the generated
  lines as performed, so a repeated chorus counts for its writer and a
  self-duet's strength is its model's. It's a MAP fit with a N(0, 1) prior. The
  intervals use a song-level dyadic bootstrap (falling back to pair resampling
  only when every compared lineup has a single fixed song). The song is the unit,
  since one song sits in several pairs: repeats of a configuration are redrawn
  among themselves, and a song with no repeat is redrawn among its lineup's
  other unrepeated songs, so one sample per configuration still gets an honest
  width. They hold the judges and the set of templates fixed, so they're rough
  and don't speak for other songs. Claims that one model beats another use the share of resamples where
  it stays ahead, not overlapping intervals, and `--sensitivity` shows how
  the ranking moves with the prior, each judge, each song, and each scenario.
- **Model failures count; provider failures don't.** A song whose model
  refused, spent every token before answering, or replied with no lyrics (empty,
  or working that never reached an answer) is saved with what was written; it scores 0 on the missing parts and forfeits
  its leaderboard pairs. When the service fails instead (overload, 5xx, rate
  limits that outlast the retries, network errors, a model that's been pulled),
  the song is saved with `failed.kind: provider`, left out of `stats` and
  `leaderboard`, and can be rerun. The client decides the kind where the error
  happens; older runs without one count against the model unless their error
  text is a recognisable service error.
- **Grouping is by content.** Leaderboard groups compare the template,
  scenario text, reference lyrics, and supplied sections by content, never by
  file name or id. Settings that change outcomes (tolerance, temperature,
  effort, and on the strict track, gates, retries, and the scoring version the
  retry feedback came from) are part of the group. `stats` and `leaderboard`
  refuse runs scored under different rules until they're rescored.

## Open questions

- Is CMUdict stress too noisy to use as a hard gate?
- How many samples per configuration make a ranking stable?
- Should retry feedback name the exact failure, or only the failing line?
