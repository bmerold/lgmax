# Working in this repo

LeafGreen Maximizer: a Python pipeline that turns the pret/pokefirered decompilation into a static
page, `app.html`, and the data files it fetches (`app-data/`). Read `README.md` for the domain and the pipeline table; this file is
the working contract for changing the code.

## Cardinal rules

1. **Every fact comes from the decompilation, never a wiki.** Base stats, learnsets, evolutions,
   trainer parties, encounter tables, map geometry, item scripts, mechanics — all parsed from
   `$LGMAX_POKEFIRERED` (default `~/pokefirered`). If the ROM disagrees with received wisdom, the
   ROM wins, and a comment should cite the source file (e.g. `src/data/…` or a map's `scripts.inc`).
2. **`verify.py` is the safety net — it must print all OKs after every rebuild.** It encodes 90+
   executable invariants (route coverage/continuity, no illegal party, sight-line/aggro legality,
   Fly/Teleport/Dig legality,
   move/TM/HM legality, Moon-Stone accounting, prize-money/affordability, Teleport-carrier
   legality, double-battle flag round-trip and two-mon modeling, …). A new guard is the right way
   to lock in any bug a playthrough uncovers. Never
   weaken a guard to make it pass; fix the cause.
3. **Change → rebuild → verify → then commit.** Most edits require the full pipeline. Run
   `./build.sh` (on 7 workers a version takes about 35 min to solve and 20 for the rest; an unchanged solve is skipped; runs the stages below and ends with `verify.py`). Commit and push only
   when the user asks; deploy the live site with `./deploy.sh`.

## Pipeline order (build.sh)

`extract.py` → (once, both versions) `wild_matchups.py` → `training.py` → per version: `build_graph.py` → `tour.py` → `evo_timing.py` → `sections.py` → `league_sets.py` → `league_picked.py` → `optimize.py` → `economy.py` → `render_maps.py` →
`compact.py` → `verify.py`; then once, `merge_versions.py` → `inject.py` (`app_template.html` → `app.html`,
and `split_payload.py` → `app-data/`). Each stage reads the previous stage's
JSON in `data/`. `tour.py` runs before `sections.py`, so `sections.py` may read `data/route.json`.

## Conventions the code already follows — keep them

- **Comments say *why*, and cite the decomp.** Never restate what the code does; explain the game
  mechanic or the source it encodes. This is the house style — match it.
- **Name for intent** (`steps_per_encounter`, `reach_tile`, `dex_evolutions`). Magic numbers get a
  named constant with a comment (`OFF_ROUTE_PENALTY`, `DIG_COST`).
- **One job per module** (the pipeline stages). Prefer a small pure helper over widening a hot
  function; the fragile bugs this session hid in the longest functions.

## Fragile spots — handle with care

- **The payload is positional arrays.** `compact.py` packs each record as a bare list
  (`[kind, what, map, x, y, …]`) and `app_template.html` reads it by index (`s[11]`, `s[13]`).
  This is an implicit contract across two files and two languages: when you add a field, append it
  at the **end** of the packer AND update every reader index, and re-check the field-map comment
  above each packer. Off-by-one here is silent.
- **The page fetches its data; it isn't inlined.** `split_payload.py` lists the parts (shared, each
  version, its core sixes per trading choice, its League sixes) and names each by content hash;
  `app.html` carries those names, which is what keeps an old page off new positional arrays. Never
  fetch a part by a fixed name. The boot waits for `shared` + the version (+ the sixes on a core
  run, which may fail alone); a version that can't load falls back to a stored one, and `savedVer`
  keeps the player's choice so the fallback is never saved or synced. Fetch a version or the sixes
  before saving the pick. `ensureCore()` runs after anything that changes `approach` or `trading`;
  the League loads when its tab opens. `deploy.sh` keeps the previous build's files for one more
  deploy; a 404 means the page is older still (offer a reload), anything else offers a retry.
  `pwa/sw.js` `store()` swaps the stored page and its data as a set. Index + boot data must stay
  under 20 MB raw. The page needs a server: `file://` can't fetch.
- **`sections.py` is the largest module and does the most** (moveset choice, HM assignment, the
  section simulator, dex/wild plans). Add to it carefully; a new concern probably wants its own
  function, and the `assign_hms` loop mutates a shared `uncovered` list — guard every `.remove`.
- **`app_template.html` is authored, not generated.** `app.html`/`app-data/`/`data/` are build outputs and are
  gitignored; commit source (`app_template.html`, the `.py` files), never the built artifacts.
- **Abilities: `abilities.py` is the registry; `engine.base_damage` owns the stat mults.** Every
  ability is a function in `abilities.py`, and the engine reads its effects through consumer helpers
  (`negates_damage`, `blocks_crit`, `accuracy_mult`, `immune_to_status`, …). The order-sensitive
  CalculateBaseDamage Attack/Defense mults (Huge/Pure Power, Hustle, Guts, Marvel Scale, Thick Fat,
  the Overgrow line) stay transcribed inline in `base_damage` — do **not** also route them through a
  helper, or they double-apply. New ability effect that fits the 1v1 model → add a consumer helper
  and call it from the engine; effect outside the model → still give the ability a documented
  `unmodeled` descriptor so the registry stays complete (`verify.py` checks that).
- **The per-starter solve runs in parallel, so its caches must not leak.**
  `sections.py` forks one worker per `(starter, mode)` solve (`_run_starters`; the
  three starters are independent — pass 1 compares them on even footing, pass 2
  gives each its own TM plan). The memoization that depends on that per-starter
  context — `_profile_cache`, `_threat_cache`, and optimize's move-pool/mon caches
  — is cleared at the top of every worker via `reset_solve_caches()`. Do **not**
  remove that reset or add a new solve cache that outlives one starter without
  clearing it there: a value cached under one starter must never be reused for
  another (this was a real bug the parallel port surfaced). Builds pin
  `PYTHONHASHSEED=0` and are byte-reproducible; `LGMAX_WORKERS` caps the pool and
  `LGMAX_REUSE_ROUTE=1` reuses `data/route.json` (skip `tour.py` only when routing
  inputs are unchanged).
- **The grind simulator runs once for both versions**, before the per-version loop
  (`sections.py` prices training from its output). Its fights come from the version-free wild
  tables; a version is only a filter (its areas, availability, trades), and an area both
  versions share is searched once. It writes `data/training_<v>.json` and skips itself when
  its inputs are unchanged; `LGMAX_TRAINING=1` forces a re-run. It must not read
  `build_graph` outputs from `data/` (they don't exist yet on a fresh build) — it gets them
  from a per-version subprocess.
- **Parties are chosen for least training** (`sections.OBJECTIVE`, default `"training"`;
  `LGMAX_OBJECTIVE=turns` restores fewest-turns). Each member is billed the grind turns
  (`training_cost.py`: obtain level from the map scripts, turns/level from the cached
  `data/training_<v>.json`) for the levels it is behind; a member that fought in the last
  section with a fight pays nothing, and neither does one this section sends into no fight (an HM
  carrier, a core member sitting out: `run_section`'s `fought`, `Member.sits`, team `idle`): it is
  shown at its real level, with moves it can know there, and a later bill starts from that level.
  In the League the replays count too (`replayUse`). Pass 2 re-solves each run `LOOKAHEAD_PASSES` times, spreading a line's bill over the
  sections the previous solve used it in, and keeps the cheapest run. Who owes what lives in one
  place, `training_cost.Roster` (solver, guide and the verify guard's rule all match it). Faints
  stay a veto (pricing them in turns caused wipes); a stage that wipes is re-solved ranking by
  battles alone (`_solve_run`'s fallback). Pass 1 always runs the fewest-turns rule, so the
  one-time choices (fossil, Eevee, TM owners) never drift with the party objective.
  The maximalist solve also bills the walk back to a PC (`pc_walk.py`, `sections.pc_detour`,
  section field `pcWalk`): once per section, when more newcomers are needed before the
  section's first PC than the last party left seats free. It is `strip.swap_at`'s GO_BACK
  rule read before the solve; flights and the core approach are not billed.
- **Two approaches, one curve each.** The guide ships the maximalist solve (every section's
  best party, on the shared curve) and the **core approach** (`core.py`, sections.py pass 3,
  `sections.json["core"]["options"]`, payload `coreOptions`, the app's Approach picker + "Pick
  your six"). Each run offers up to `CORE_OPTIONS` distinct sixes that clear the League, picked
  backwards from it with every route HM learnable inside each and no legendary bird; each makes
  its own Eevee/fossil/Dojo choice (`core_commitments`) and is solved in full, and the player
  picks one (app `approach` = `"max"` or `"core:"` plus the six's names, never its position; synced as an opaque string). A core is seated in every section once held (`solve_section(core=…)` — never pruned,
  swapped, or evicted for an HM carrier; it gives up a move instead). Its levels come from
  `core.CoreLedger` (XP actually earned: a trainer's Pokémon pays whoever was sent out against it,
  `core.battle_shares`, with half to the Exp. Share's holder; and the partner's half of each lead-and-switch evolution
  grind, `core.dex_grinds`), not the curve. The guide runs from every wild battle of a walk
  (`flee.py`: who goes in front is who loses least running, `sections.flee_loss`), so none pays
  experience: wild Pokémon are fought only in a grind the plan asks for, or where an ability holds the lead there. A
  section the six can't clear at that level gets the cheaper of a specialist or a grind, and
  nothing else. On the route the levels rise fight by fight (`core.FightLevels`, set as
  `sections.LEVELLING` for one solve): each trainer's XP is in before the next fight, a level-up
  move lands where a slot is free, the form stays the section's, and a grind is billed at the
  fight that needs it (a training row with `before`). The League is entered at one level
  (its replays are keyed without levelling). Each log row carries the `levels` it was fought at;
  verify.py replays them from `approach.exp`. Fly is required only once a core member can carry it;
  before that `standin.py` names a bird the route has caught to make the flights (annotation only,
  after the solve: it never fights, so it must not change a party, level or battle). The user approved
  "one curve per approach"; the maximalist curve stays shared across all its combinations.
  The evolution grinds are the player's to skip, so a second ledger without
  them runs alongside: a section only clearable with their XP carries `approach.needsGrinds` (each
  one's level without it), and the page says so.
  The core's League level is set by real-roll replays (`core.league_replays`: the lowest level
  winning `LEAGUE_RATE` of 200 and holding above it), not the typical run; where that run isn't a
  win the guide shows a winning replay. A replay that ends with the last of both sides down is a loss (`sections.league_drawn`), as in the
  game; the League tab still counts it as a win until its next rerun (issue 231). Where a six wins but
  one of them never lands a KO, the search stops `PASSENGER_RAISE` levels on and the next spare is offered.
  A field move nobody can make counts as uncleared, and a line a few levels short of a form that
  learns it is raised first (`grown_for`).
  `core.PICKED_SIXES` adds sixes the player chose from the
  League tab: solved and guarded like the rest, but helpers may carry the HMs they can't learn.
  `LGMAX_APPROACHES="max"` skips pass 3. The core guards live in verify.py
  ("the core approach" block); core runs also pass every party guard as `core/<mode>/<starter>`.
- **A core six earns its XP by fighting** (`core._Walk.choose`). Before each of a foe's Pokémon it weighs
  letting somebody behind win alone, or lead and be switched out, against the quickest answer: the
  XP is worth the grind it saves (`training_cost.turns_per_xp`, real time), a switch costs the turn the
  foe gets. Nobody ends a fight outside the League under `field_bag.HP_FLOOR` (25%, the owner's choice)
  where a Potion, somebody else or a heal can prevent it; what couldn't be helped is counted in
  `bagUse.low`. `field_bag.Bag` holds only what the route has picked up or a Mart on the way sells by
  then, and `healing.py`'s shopping list plays the same uses. Ethers left over go between the League's
  rooms (`between_rooms`; `LEAGUE_PP`, part of the replay key). The League's levels are found per
  member (`trimmed`): each is lowered as far as `LEAGUE_RATE` allows. `candies.py` then gives the Rare
  Candies to the dearest last levels: annotation, the levels don't move. Log row slots 9-11
  (`bagUse`, `expShare`, `ppUse`), step slot 19 (`leadFor`), `tr` slot 8 and Mart slot 19's sales
  carry it to the page. What is sold where is `economy.sales`; it was always counted as income.
- **Teleport is one hop, added to the finished route** (`tour.teleport_back`): back to the Center last
  healed at, from the open air, only between the Abra catch and Fly, and never with another Center
  passed in between. The pickups of the way back move to the way out. `sections.assign_hms` treats it
  like an HM where the route uses it: somebody always carries it.
- **Dig and Escape Ropes come out at the last door walked in by from the open air**
  (`UpdateEscapeWarp`), whatever caves followed. `tour.solve` prices one-door caves only;
  `tour.dig_out` then follows the finished route, sets every hop down at the real door and adds
  one wherever it beats the walk. The note says how many found ropes are left. verify.py replays the doors.
- **The matchup space is standalone (not in build.sh yet).** `matchups.py` tabulates every
  one-on-one fight (species × level × move vs every trainer Pokémon, plus the foe's four moves
  back) independent of version/starter/trades into `data/matchups.bin.gz` (~90 s). `mq.py`
  rebuilds `sections.profile`/`threat` from it — `python3 mq.py validate` must report 0
  mismatches after any engine change — and answers queries (`mq.py solo <species>`).
  The wild half (in build.sh, skipped when unchanged): `wild_matchups.py` →
  `data/wild_matchups.bin.gz` (~100–180 s), queried by
  `grind_space.py` (`validate` must report 0 mismatches). `training.py` reads its fights from
  it when present (it re-checks a sample against the engine first and refuses stale tables;
  `LGMAX_GRIND_ENGINE=1` forces the engine). Engine changes rebuild the wild tables (input hash).
  `best_grind` visits areas by an exact floor (1 turn per fight, no heal trips) and stops
  when none can win; keep that bound true if the time model changes.
- **An unchanged solve is not solved again** (`solved.py`). `sections.py` keeps what it wrote in
  `data/.solved/<v>` under a hash of every module it imports, the data files it reads, the
  decompilation and the `LGMAX_` settings, and puts it back when they are all the same, so a change to
  the page, `compact.py` or a guard skips the longest step. A data file the solver newly reads goes in
  `ball_pool.INPUTS`; a setting that can't change a result goes in `ball_pool.NO_SETTING`.
  `LGMAX_FORCE_SOLVE=1` solves anyway.
- **What a run's solves share** (all exact: a result must come out byte for byte the same).
  `budget.settle` solves a run several times, so `sections.SOLVED` remembers each section under
  `_section_key`: whatever a section solve newly reads that can differ between two solves of one run
  must be in that key. `LGMAX_CHECK_SOLVED=1` solves each remembered section again and stops on a
  difference; run it after changing what a section reads. `sections._REPLAYED` holds each seeded League
  game once for `league_replays`, `league_holds` and `league_throws`, and `_AIMS` the best move against
  each foe; `reset_solve_caches()` clears both. A ball plan is the dearest part of a budget round, so
  `budget.py` prices a try only once it would be kept. Pass 2 and the core sixes run in one pool
  (`_solve_runs`).
- **The build checkpoints per step** (`data/.ckpt/<v>.<n>.<step>`). `./build.sh --resume`
  continues after the last finished step; a plain `./build.sh` starts fresh. Resume
  only when no code a finished step depends on has changed since.
- **The sync bundle shape is a second cross-file contract.** `app_template.html`'s `syncBundle`
  (`{v, done, play, starter, trading, approach, dex, ts}`) and `sync/worker.js`'s `merge` must agree. The
  rules that keep two devices from clobbering each other: `done` is always **unioned**, `dex`
  (manual Dex overrides, `{species: bool}`) is a **per-key union with the newer `ts` winning a
  conflict**, and `play`/`starter`/`trading`/`approach` are taken from the **newer `ts`**. Change one side and
  change the other — and adding a field means redeploying the Worker (`cd sync && npx wrangler
  deploy`), or the server drops it. `syncTouch` is gated by `syncReady`/`syncApplying` so boot and
  merge-driven re-renders don't bump the clock — don't remove those guards.
  KV writes are the scarce resource (1,000 a day, shared by every visitor): pushes go through
  `syncSchedule` (debounce, 429 backoff) and `syncFlush` (leaving the page, which may send only the
  stops the server lacks, so `done` must stay a union), and the Worker skips a `put` when nothing
  changed, where a newer `ts` counts as a change. Worker tests: `node --test sync/worker.test.mjs`.

- **Playthroughs are storage namespaces.** Each owns its own `RUN_FIELDS` in localStorage (picks,
  done, play, dex, ts and its sync key); the first keeps the old unsuffixed names, so don't rename
  them. Go through `runGet`/`runSet`, and add any new per-run field to `RUN_FIELDS`. Switching
  reloads the page: `RUN` never changes under live state. One playthrough = one sync key, so the
  Worker knows nothing about them.

- **Level grinding is a stop of the walk.** `train_stops.py` turns each `training` row a section
  bills into a `train` stop, added by `compact.py` after the solve like the leg-end heals (it
  changes no party, level or battle): before the first trainer the row's Pokémon is sent into, or
  the fight a core row's `before` names, and only where the Pokémon is in the party. Who is in
  the party is read from the packed party lines by `playthrough.Player.held`, so `pack_run`
  packs each run twice (the second pass places the stops; they must not change the party).
  A Pokémon that only comes out of a PC on the walk to its fight gets the stop with that town
  (slot 18's third field). It names the grind itinerary's areas, kept to those the player has
  reached. Its tick is a `stopKey` like any other (`train|Train <name> to Lv <n>|map|x|y`), so
  it is in `done`. Lines for a section's start go on `firstStop(d)` in the page, not stop 0.

- **Evolution timing is opt-in per stage.** `evo_timing.py` decides which evolutions to hold
  back for a pre-evolution move (weighing the weaker form's boss fights against the move) and
  writes `data/evo_timing_<v>.json`; `progression.use_evo_timing()` adopts it. `sections.py`,
  `economy.py`, `compact.py` and `verify.py` call it; the route and the grind simulator must not
  (they run before the plan exists). Read LEVEL evolutions through `P.evolve_level`, never the raw
  `param`, or a held line evolves early. A held evolution is the line's source even where the
  evolved form is catchable (`full_availability`).
- **Moves a Pokémon learns itself are never TM-gated.** `optimize.own_moves` (level-up as it
  actually levelled, plus tutors) bypasses the one-copy TM owner rule; an Alakazam's level-up
  Psychic must not depend on who holds TM29. A pre-evolution learns its evolution-level moves
  before evolving (`_levelup_pool`'s `in_battle`).
- **A dropped one-copy TM move is gone.** `optimize.TAUGHT` carries each line's single-use TM
  moves from section to section (`sections.remember_party` after every solved section), and
  `tm_allowed` never offers one the line has dropped again. `optimize.FORM` carries the form the
  same way: `candidates` offers no earlier form of a line already fielded evolved. `optimize.FORGOT`
  does it for level-up moves: `own_moves` leaves out what a fielded line had learnt and was not shown
  with (a free slot pushes nothing out: `keep_known` fills it; a TM can still bring one back,
  labelled and billed as the TM). The Move Maniac isn't used: the route finds one mushroom. All are
  per-run state: `reset_hm_held` clears them and `_solve_run`'s snapshots restore them. Pass 1 and the core's
  measuring run have no owner plan, so they record nothing.
- **Evolution grind plans are an annotation in the maximalist run, part of the solve in a core run.** `evo_grind.py` (called by `compact.py`, about a
  minute a version) gives every level-up row of `de` a plan in the section's `gp` rows: which form
  to raise (a wild Kakuna or Metapod knows Harden alone), where, alone or leading and switching to a
  partner of that section's party (experience split per `Cmd_getexp`), the heal spot and the time
  with the walk. For the maximalist run it reads the solve and changes none of it: the solver's bills and `de[4]`
  stay `training_cost`'s. A core solve makes the same plans on its way through `evo_grind.Raiser`
  (`core.dex_grinds`, section field `evoGrinds`), credits the partner and hands them on as made, so
  the page shows the grinds the levels count on. So `evo_grind.py` now moves core levels. `evo_grind.pack` has the field map; the page reads it in `evoPlanHtml`.
- **A level is not ground where a later catch is quicker.** `dex_source.py` prices raising a form
  against hunting it. The route asks it once (`tour.harvest`), so `data/route.json` decides what is
  caught: what it raises instead is `progression.RAISED`, and an in-game trade that waits for a caught
  form is in `TRADE_WAITS`. Both come from `use_route_sources`, opt-in like the timing plan.
  Per run, `sections.run_dex_rows` then drops the Pokédex row of any form the route catches later,
  unless the run's own fights bring one there (`grows_free`) or a section fields it. Those are
  `dexWaits` (payload `dw`: "don't raise it, catch it there"). A row belongs to the first section that
  fields the evolved form; one marked `fights` is paid for by that section's training and bills no
  grind of its own. A member that fights nobody is shown in the form it really has (`as_held`).
  In the lines, a Pokémon may have grown since its catch (`field_moves.grown_as`), and the plan's own
  one and a spare of its line are told apart: `spares.py` renames the spare only for a row that the
  plan's own does not make.
- **Nothing fights before the route hands it over.** An in-game trade waits for the Pokémon it asks
  for (`progression.trade_availability`), and `sections.line_joins` gives the trainer ordinal of the
  first stop (catch, gift, trade, fossil lab) that hands a line over, read from `data/route.json`.
  A catch that finds six along goes to the PC until the walk's next one (`sections.crowds`,
  `finds_full`; `verify.py` uses the same function): along are the members in hand at that stop,
  whatever else was handed over since the last PC and, before the stage's first PC, the party the
  last section ended with (`optimize.PARTY`, per-run state that travels with `O.memory()`). A stop
  that lists two forms of a line hands over the one `standin.caught_as` says, for the bill and the
  page alike.
  A trade evolution takes no battle: one along is traded as the section that fields it starts
  (`strip._traded`), one in the PC only once it is out. verify.py follows every Pokémon in and out of
  the PC and fails on a name no Pokédex row gave it (`_renamed_in_pc`).
  The page says to make that trade: `trade_lines.py` words the trades `playthrough.Player` makes
  (`Player.trades`, section rows' `tv`) as a line at the PC the walk passes with the Pokémon
  along, or on the Train stop that first raises it to the form that is traded. Annotation only;
  verify.py checks each against the solve.
- **Poké Balls are planned per run, and come before its TMs and stones.** `balls.plan_run` throws
  under the plan the run has for each catch (`weaken.py`: real moves at real levels, used by what the foe's HP
  bar shows (`GetHPBarLevel`: once, until yellow, until red, or False Swipe to 1 HP; one step or
  two), a step offered only where its top roll against the weakest specimen, with full EVs and the
  stage's badge boosts, is under every HP the bar lets it be used at (where nobody has one and
  another can be met, a single hit that knocks it out at most `RISK_MAX` of the time, with the
  re-find priced: `weaken._risked`); priced over the damage rolls with the
  boosts the stage really has, the wild Pokémon's own HP IV, the spread of its defense IV and the
  ROM's integer odds (`weaken._policy`); a wild one's paralysing move on whoever stands in front, and
  a paralysed wild one's lost turns, are priced; a sleep lasts 2-5 turns; the status user and whoever hits may faint and the
  plan is priced over that (`weaken._chain`; verify.py plays the battle out); a move has the PP for
  its uses, two a use against Pressure; a wild set that flees is thrown at at once, and one that heals is weakened again each time
  its bar fills up, never with a status: `weaken._mending`). Who moves first goes by Speed
  (`outruns`), but a Protect goes before either. The
  weakening and the ball are chosen together, per ball. The buys take the money in hand at the marts
  the walk passes, and `balls.held_for` (the plan's own buys) comes out of `economy.earned`, so
  `budget.py` plans the TMs on what is left. A catch is short only where the run had not the price
  of a ball at the last shop, over the price of that stop's healing items (`healing.py`) where the
  catch can be made any day; one whose Pokémon a later catch fetches (`feeds`) takes everything. A
  trade's or such a catch's balls are kept back only from the last shop before it, so the first
  catches of the game are not left short. A catcher evolved for the Pokédex is in the form the page's rows give
  it (`stones.dex_rows`: a stone evolution waits for its stone), not the solve's `dexEvos`. A scripted battle (the birds, each Snorlax) is `once`: bought for with
  enough balls over the endings its weakening really has (`balls.stock`, `missed`), and its balls kept
  for it. A Snorlax gets a reserve (`balls.SURE`, 85 times in 100), a bird about its average
  (`balls.BIRDS_SURE`, 63), the owner's choice, since running short costs only a trip. A Snorlax is gone
  however its battle ends (`once` 1); a bird is lost only if it is knocked out, and is there again at full
  HP after a run, once the area is left and entered again (`once` 2). verify.py reads which from the map's
  script.
  Each buy is a Mart stop (stop slot 19, like a Train stop: no route step), each catch a `cb` row.
  `mart_paths.split` cuts the next route step's walk in two at the shop's door, in the payload only; a
  flight or Dig stays in that step's slots, and `playNodes` shows it before the shop.
  A leg-end heal does the same (`to_heal`, `resume`): the next stop's walk comes back from the
  Center, over ground already walked or won, through doors open by then. verify.py fails on any
  drawn walk that doesn't set off where the last one ended.
  The ball is a money-plus-time choice (`balls.YEN_PER_SECOND`), and the Master Ball is never
  thrown on the route (`balls.RESERVED`). One owner's rule stands outside that choice: Moltres
  is thrown at with Ultra Balls first (`balls.ULTRAS_FOR`), as many as the money left over after
  every TM, stone and other ball buys, and Poké Balls after them, those already in the
  bag first, the two together enough for `BIRDS_SURE` (no Poké Balls bought where the Ultra Balls hold it alone). `balls.with_ultras` adds it after the TMs are placed, so it is never in `held_for`. Who can weaken is `inhand.py`'s answer, which must stay
  computable before the party lines exist (the money is settled in `economy.py`, the lines are
  written in `compact.py`): the section's team where it is surely along, the Fly stand-in, and
  one fetched from the PC between two PCs where that pays for the visit: a kept Pokémon, or a
  catcher (as caught, as its Pokédex evolutions left it with the moves it really learnt, or raised
  to the level it learns a sleep or paralysis move at; the grind is `training_cost.grind_seconds`,
  said in the catch line). Where it has learnt more moves than it holds, its evolution row and
  its line say which to keep. It is an annotation like `standin.py`: no party, level or
  battle changes. verify.py checks every name against `playthrough.Player.held`, and the seat a
  fetch takes against the section's own log, wild leads, field moves and catch lines.
  For the three birds only (`balls.BIRDS`) a core run leaves one of the six (or the Fly stand-in) in
  the PC past trainers, so the catcher has a seat (`inhand.Hand.bench`): one that no fight, wild lead,
  field move or catch line there needs. The XP it misses is replayed to the League on the ledger, and the
  bench is made only if nobody goes into a fight below its simulated level and the levels shown are
  level again by the next section; otherwise the bird is caught without the catcher. Packed as
  `bw` (the seat, `strip.benched` and the page's `benchSeats`), two `bx` lines (the PC visits) and the
  log rows' levels.
- **Healing items are bought with the balls, one list a shop visit** (`healing.py`, an annotation too:
  no party, level or battle changes). It plays the run's own fights, the runs from wild battles (`flee.py`) and shorter catches
  `TRIALS` times with real rolls between the route's heals, uses the bag as a player would (pickups
  first), and at each section's first shop of a kind buys what is enough up to the next in `SURE` of
  the plays; the League's own bag (`leagueKit`) is bought at the last shop with each thing, or one as
  good (the Plateau's Max Potions, when no TM needs the money), less what is left over. Whose money comes first is in `balls._plan_run`: catches that can't be had again or
  that another catch or a trade needs, healing items, other catches, then TMs and stones (both plans' buys are in
  `held_for`), then Moltres's Ultra Balls. A buy the money cut makes the plan again with what was
  bought (`balls.plan_run`). Everything bought at one door on one walk is one Mart stop: slot 19's rows
  are the balls, then the items, then the League's. verify.py walks the bag again with dice of its own.
- **Ball plans are made side by side, before they are asked for** (`ball_pool.py`). A run's plan takes
  about 50 seconds and depends on no other run, so `economy.py`, `compact.py` and `verify.py` each call
  `prepare` with every run first, and `balls.ready` holds the results by the identity of the route and the
  run: pass the very objects the plans will be asked for. `economy.py` leaves its plans in
  `data/.ball_plans_<v>.pkl` for `compact.py`, under a hash of the code and inputs; `verify.py` must keep
  making its own, or a stale file would check itself. A module or data file a plan newly reads goes in
  `ball_pool.INPUTS` (every `.py` is hashed already). `verify.py` also plays its catch battles in forked helpers
  (`_replays_shared_out`), which only fill the replays' memos: the loop itself still runs over every run, so a
  new replay it calls needs a seed, a memo keyed by all it depends on, and a place in that list.
- **Trainers who walk up are in the drawn walks only** (`spotted.py`, the last thing `compact.py` does
  to a run). A trainer who sees the player comes to the tile beside them and is a wall there until the
  map is loaded again (`src/trainer_see.c`; `LoadObjEventTemplatesFromHeader`, `src/overworld.c`), so a
  walk to a fight ends where the player is seen, the next one sets off there and goes round whoever
  moved. Being seen from another tile is taken where that makes the two walks shorter. Who looks around
  is taken to see the player on the first tile of a line (they turn to a running player), or, where that
  leaves no way on, the stop says to wait. It is a correction to the payload (stop slots 5 and 7, the
  leg's `st` and `mp`, and `up` = `[stop, x, y, last stop they still stand there]`, which `standsAt`
  in the page reads): the route, the order of stops, the parties and the wild-battle counts stay. Whoever
  a map's script stands somewhere (`npcs.in_the_way`) is walked round too, and a trainer who leaves after
  their fight or their stop is in nobody's way and has no arrow from then on. A new
  kind of drawn walk goes in before `spotted.redraw`. verify.py replays every run with its own code.
- **Everybody is on the maps** (`npcs.py`, read by `render_maps.py` into the payload's `people`): each
  person and Pokémon of `map.json`, there from one stop and until another. The times come from the
  scripts that set or clear their hide flag; what no stop's own script does is in `BY_STORY`, who only
  comes in for a scene in `SCENES`, and who a map's script stands elsewhere in `MOVED`, each with its
  source. A stop is named `[stage, name, map, x, y]` as in the stop rows, so renaming one needs a rebuild
  of the maps too. The page draws whoever is at a pin of the leg with the pin,
  while they are there (`peopleOn`'s `others` and `gone`), and draws a red
  arrow from each trainer's place to where `up` says they stop (`svgApproach`).
- **Game Corner TMs are a store** (`tms.GAME_CORNER_STORE`): the prize room sets no flag, so
  Thunderbolt, Ice Beam, Flamethrower, Shadow Ball and Iron Tail are unlimited from Celadon;
  `economy.py` prices each copy. A section buys one only if it uses it (`drop_idle_buys`): the freed
  slot keeps the move the Pokémon arrived with.
- **The League tab** (`league_sets.py`, ~3 h/version, cached on an inputs hash;
  `LGMAX_FORCE_LEAGUE=1` reruns, `LGMAX_LEAGUE=0` skips) lists legal sixes that clear the Elite
  Four: a generous 1v1 screen (best learnable move, pre-evolution moves, birds allowed, one-copy TMs
  handed out once) then the full League sim raised until it clears. Payload `leagueSets` rows are
  positional (`[names, clearLevel, faints, turns, screenLevel, tms, flags, team, clearRate,
  trials, combos, pickedCombos, pickedModes]`, see compact.py) and read by index in `renderLeague`. Each of the eight yes/no
  filter combinations (trades, must hold the starter, birds) shows its 100 lowest clears; `combos`
  is the bitmask of the ones a row is in. It is League-only: a six there need not be route-viable.
  `league_picked.py` measures `core.PICKED_SIXES` the same way on its own cache (a new file, because
  editing `league_sets.py` reruns the League), and `compact.py` adds them: a picked six shows under every
  filter it meets (`pickedCombos`), marked, and never counts towards a combination's 100.

## Quality workflow

- Before pushing a non-trivial change, run **`/code-review`** on the diff.
- Keep functions small and the `verify.py` guards green; those two habits carry most of the load.

## Backlog

Issues follow the shared `brett-skills:issue-standard` skill (installed for this project from
[bmerold/claude-skills](https://github.com/bmerold/claude-skills) via `.claude/settings.json`):
one `type:`, one `size:` (XS/S/M; bigger is a `type: pitch`), one of `p1`/`p2`/`p3`, and an `area:`.
File follow-ups "for later" as issues with the skill rather than leaving them in chat.
Every issue also goes on the cross-repo board, and `brett-skills:work-graph` sets its priority
and order from the board's Value field and the issue's blocked-by links (don't set `p1`–`p3` by hand).
The current goal is sharing the site on Reddit: the **Reddit launch** milestone.

Areas: `area: league` (League tab, `league_sets.py`), `area: app` (`app_template.html`, UI),
`area: sync` (`sync/worker.js` and the app's sync), `area: pipeline` (the Python build and solver),
`area: repo` (hygiene, tooling).
