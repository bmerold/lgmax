# LeafGreen Maximizer

### ▶ Play it live: **https://lgmax.arcane-collectibles.com/**

*Fan project, not affiliated with Nintendo, Game Freak or The Pokémon Company.*

A step-by-step companion for an efficient, 100%-completion playthrough of Pokémon
LeafGreen. Open it on your phone beside the game: it tells you exactly where to walk,
which fights are next, the smallest party that clears each stretch, who to teach the
game's one-copy TMs, and — for every species — where to grind it fastest. Nothing is
hand-authored trivia; it's all computed from the game itself.

It's for the kind of player who wants to move through the whole game deliberately — no
backtracking, no wasted grinding, nothing missed — and for anyone curious what falls out
when you treat a 20-year-old cartridge as a dataset and a solver problem.

One installable page that loads the version you play (about 3.5 MB over the network), works offline, and syncs your progress
across devices with no account.

---

## What makes it interesting

**It's compiled, not written.** Every fact comes from parsing the
[pret/pokefirered](https://github.com/pret/pokefirered) decompilation — base stats,
learnsets, TM/HM compatibility, evolutions, the type chart, trainer rosters, wild-encounter
tables, item and evolution scripts, healing spots, and the map layouts down to per-tile
collision, warps and encounter ground. The guide is a *build artifact of the ROM's own
source*, so it can't drift from the game. Where a wiki disagreed with the ROM — Bulbapedia
lists Harden on Brock's Onix; the ROM doesn't — the ROM won.

**A from-scratch Gen 3 battle engine.** `engine.py` reimplements the Game Boy Advance's own
`CalculateBaseDamage`: the type-based physical/special split, badge stat boosts, the exact
`gStatStageRatios` table, Gen 3's crit rule, per-ability multipliers, the obedience roll,
and the capture and encounter-rate math. Every one of the 923 encounters is solved with the
cartridge's arithmetic and an exact turn-by-turn DP, not an approximation — then the smallest
party that clears each section is found by simulating it end to end with HP and PP carried
across the whole stretch.

**The whole game as one gated graph, then routed.** `world.py` builds a tile-level model of
Kanto and the Sevii Islands — collision, ledges, spin floors, water currents, warps, map
connections, HM obstacles, every gate that a badge or story flag opens — and `tour.py` runs a
travelling-salesman pass over it (nearest-neighbour seed, 2-opt/Or-opt, story-precedence
constraints) to produce one continuous ~33,000-step walk that collects every item ball and
hidden item, fights every trainer, and catches every newly available species, drawn back onto
the rendered maps.

**An executable specification.** `verify.py` encodes **86 invariants the guide must satisfy**
— route coverage and continuity, no illegal party, line-of-sight/aggro legality, HM/TM and
Fly/Teleport legality, in-game-trade sequencing, wild-lead legality, Moon-Stone accounting,
prize-money affordability — and the build fails loudly if any one breaks. Every bug a real
playthrough surfaces becomes a new guard, so the output only gets more correct over time. It's
the discipline of a compiler's test suite pointed at a game guide.

**A time model grounded in the ROM.** The training planner estimates *real minutes*, not
hand-waved "levels," by reading the game's own mechanics: the per-step wild-encounter dice roll
and its ramping pity buff (`src/wild_encounter.c`), the fishing minigame's state machine — a
flat 50% bite chance and dot-game rounds that scale by rod, timed in frames
(`src/field_player_avatar.c`) — walking distance at running speed, and Pokémon-Center
round-trips found by BFS on the same tile graph. Spots are gated by whether a mon actually
survives there, so a frail catch is never sent somewhere it faints.

**Reproducible, parallel, self-contained.** The three starter solves fork across processes
with strictly isolated memoization caches and a pinned hash seed, so the build is byte-for-byte
reproducible. The result packs into array-encoded data files and ships as a static,
offline-capable page with cross-device sync through a tiny Cloudflare Worker — an
anonymous key, a conflict-resolving merge, no account and no tracking.

---

## What it does

| | |
|---|---|
| **Encounters** | 923 encounters (gym leaders, the Elite Four and Champion fought twice, 566 trainer battles including VS Seeker rematches, 319 wild areas), each solved for which level-appropriate Pokémon clears it fastest, with per-opponent counters |
| **Section parties** | the smallest party that clears each section, simulated end to end **with no items** (a core six may use a Potion or an Ether where the guide says so) — HP and PP spent across the whole stretch, HMs carried, and a running list of what to keep levelled for later. Sections are cut at every full heal (a Pokémon Center walked past, or an in-dungeon healing spot), so a PP bar never quietly spans a heal |
| **TM plan** | 43 of the 49 TMs exist in exactly one copy; this decides who gets each one, judged over the whole run rather than the first fight it helps |
| **Choices** | starter, fossil, Fighting Dojo, Eevee stone, Game Corner prize — each ranked over whole evolution lines |
| **Training** | per species, where to grind it fastest at every level to 100, and which move to use against each wild Pokémon there — effective time modelled down to walking, fishing casts and Center trips. Two itineraries: **in-journey** (only what you've reached) and **post-game** (everything unlocked) |
| **Play mode** | the default screen: one viewport, no scrolling — the current objective on top, the party (game sprites, tap for moves and PP), the current map fitted to fill the view with the walk and numbered stops, and this step's battle plan below; floor changes, doors, ferries and flights are their own steps |
| **The route** | one continuous ~33,000-step walk through the whole game — every item ball, hidden item, trainer, one-off and first-catch, ordered by a travelling-salesman pass over the real tile graph and drawn onto the maps |
| **Catching & Dex** | the GBA's own capture math per target (catch rate, ball, HP, status) and legendary playbooks, plus a National Dex that registers each species only when you check its own obtain step — catch, evolve or gift — so completion reflects what you've actually done, not an auto-chain |
| **Cross-device sync** | check-off progress and play position follow you between devices via an anonymous **sync key** — no account, no personal data. Backed by a free Cloudflare Worker (see [`sync/`](sync/README.md)); an offline copy-paste **sync code** works with no backend at all |
| **Money** | income over the whole run (prize money at Gen 3's `4 × last-mon level × class value`, the Amulet Coin, sold finds) vs what the chosen approach buys — Celadon stones and every TM copy — in section order, with the money left after each purchase, what to skip when it runs out, and the shortfall |

Toggles for **starter** and **trading on/off** re-solve the recommendations rather than
filtering them.

## The ruleset

- **Objective:** no wipes, then fewest faints, then the least training plus the fewest expected
  turns (training priced in turns; see "Least training"), tie-broken by damage taken.
- **Levels:** one player level per section. A Pokémon that fought the previous section has kept
  pace; a newcomer or one back from the bench is ground up, and the guide lists that grind.
- **No in-battle items** on the player's side outside the League (X items, heals and Revives
  between Elite Four members). Trainer Full Restores *are* counted.
- Player specimen: 15 IVs, 0 EVs, neutral nature.
- LeafGreen only. Trade evolutions are available behind the trading toggle.

## Running it

```sh
git clone https://github.com/pret/pokefirered ~/pokefirered
export LGMAX_POKEFIRERED=~/pokefirered      # optional; this is the default
./build.sh
```

Python 3.10+, no third-party packages. `build.sh` runs the whole pipeline and finishes with
`verify.py`, which must print **87 OKs**. The output is `app.html` plus the data files
it fetches, `app-data/`. The page needs a web server, because browsers block fetches on `file://`:
run `python3 -m http.server` in the repo and open <http://localhost:8000/app.html>.
(`./deploy.sh --stage DIR` lays out the site as deployed, service worker included.) The per-starter solves run in parallel (one process each) and the build pins
`PYTHONHASHSEED=0`, so it's byte-reproducible. The map-geometry TSP skips with
`LGMAX_REUSE_ROUTE=1` (set it only when `tour.py`/`world.py`/routing inputs are unchanged). The
grind simulator (`training.py`) runs once for both versions from the wild matchup tables,
and both it and the tables skip themselves when their inputs are unchanged
(`LGMAX_TRAINING=1` forces a re-run).

The build checkpoints after every step (`data/.ckpt/`). Stop it any way you like and
`./build.sh --resume` re-runs only the interrupted step and what follows; a plain `./build.sh`
clears the checkpoints and starts fresh. Resume trusts the checkpoints, so after editing code a
finished step depends on, do a fresh build.

`./deploy.sh` publishes the current `app.html` and `app-data/` to
**https://lgmax.arcane-collectibles.com/** (GitHub Pages, `gh-pages` branch, kept at a single
amended commit so the page never piles up in history).

## Pipeline

| File | Role |
|---|---|
| `extract.py` | decomp → normalized JSON in `data/` |
| `engine.py` | Gen 3 stat + damage engine, trainer party realization, the turn DP, obedience |
| `abilities.py` | every Gen 3 ability as a function; damage immunities, crit block, accuracy and status immunities the engine consults |
| `progression.py` | story-stage model, map→section gating, species availability |
| `build_graph.py` | encounter graph, TM/HM availability by section |
| `route_order.py` | the order you actually meet trainers, from map geometry |
| `walking.py` | wild-battle load: the grass/cave tiles a path really enters → encounters fought |
| `capture.py` | the ROM capture formula (shakes, ball and status multipliers) |
| `tms.py` | TM supply from the item scripts; which moves are one-copy-only |
| `hms.py` | field obstacles per map → which HMs each section demands |
| `constraints.py` | evolution lines, one-of groups, run-wide commitments, outgrown forms |
| `optimize.py` | per-encounter optimizer (scalar screen → exact turn DP), double-battle model |
| `stones.py` | which evolution stones a run must buy, and which found ones its other evolutions wait for |
| `celadon.py` | when the route is in Celadon before a section needs something, and the money in hand there |
| `field_bag.py` | the bag a core six uses on the route: when a Potion or an Ether is worth it, and which are in hand by then |
| `candies.py` | where the Rare Candies found on the way go: the dearest last levels before the League |
| `healing.py` | the Potions, Antidotes and League items to buy at each shop on the way, from the run's own fights played out with real rolls |
| `economy.py` | income by stage, per run, vs the run's purchases, each at the Celadon visit that makes it |
| `world.py` | the game as one walkable graph: every tile, ledge, spin floor, warp, ferry and elevator, stage-gated |
| `tour.py` | the completionist route: a gated travelling-salesman pass that collects every item, fights every trainer, catches every new species |
| `wild_matchups.py` | every fight against a wild Pokémon, version-free (with and without badge boosts) |
| `grind_space.py` | the per-area grind sweep rebuilt from the wild tables |
| `training.py` | the grind calculator: fastest wild spot per species per level, real-time-modelled, survival-gated, in-journey and post-game; one pass for both versions |
| `render_maps.py` | renders each section's maps to PNG from the decomp's tilesets/layouts, and pins every trainer and interacted NPC to the tile its object event stands on; everyone else on a map comes from `npcs.py`, which reads from the scripts when the story brings them in or takes them away |
| `sections.py` | two-pass per-section party optimizer + choice evaluation; pass 3 solves the core approach |
| `core.py` | the core approach: one fixed six chosen backwards from the League, levelled by an XP ledger, specialists only where it can't clear |
| `league_sets.py` | the League tab: which sixes clear the Elite Four, and at what shared level (hours; cached) |
| `league_picked.py` | the same measurement for the sixes picked by hand, so the tab always shows them |
| `standin.py` | who flies in a core run until one of the six can: a caught bird, and whose party slot it takes |
| `field_moves.py` | who uses a field move until the route hands the section's own carrier over, or where the section has none |
| `strip.py` | what each seat of Play's party strip holds at every stop, and the PC visit that changes the party between sections |
| `spares.py` | where the Pokédex-only catches go, so the seats the strip promises are open: whom to put in the PC and when |
| `playthrough.py` | a player who does only what the packed page says, for `verify.py`'s check on the party lines |
| `aides.py` | how many caught species each of Oak's aides asks for, and how many the route and a run have by his stop |
| `amulet.py` | who holds the Amulet Coin in each battle after its pickup, when to pass it on, and which battles pay the normal prize |
| `compact.py` | array-encoded payload, one per version |
| `merge_versions.py` | folds the two versions' payloads into one, sharing the map art |
| `split_payload.py` | splits it into the files the page fetches: shared art, each version, its core sixes, its League sixes |
| `inject.py` | writes `app.html` (CSP script hashes, data file names) and `app-data/` |
| `verify.py` | **87 guard rails; all must pass after every rebuild** |
| `tools/setup_study.py` | standalone: does setting up beat hit-and-switch? (it does not) |
| `tools/measure_overlap.py` | standalone: how much solving a `LGMAX_MEASURE=1` build repeats (recorded by `measure.py`) |

`sections.py` runs before `optimize.py` because it writes `data/commitments.json`, which the
encounter rankings read so the two agree about the run's one-time choices.

## Least training

The guide assumes a Pokémon that fought last section has kept pace, but a newcomer, or one
coming back off the bench, has to be ground up. Each section's party is chosen to minimise
battle turns plus that grind (in the same turns, priced by the grind simulator's best wild
spots), so a new Pokémon joins only when it pays for its training, and every section lists
exactly who to train and from what level.

## The matchup space (experimental)

`matchups.py` computes every one-on-one fight in the game once: each obtainable species
(both versions) at each level in a band around each trainer Pokémon, with each damaging
move it can ever learn, plus each of the foe's moves back at it. An entry is the two
integers the damage formula yields before the random roll (normal and critical), from
which the 16 rolls are exact. Version, starter and trades are filters over this table,
not separate simulations.

```bash
python3 matchups.py                 # build data/matchups.bin.gz (~90 s, all cores)
python3 mq.py validate              # the table reproduces the simulator, cell for cell
python3 mq.py solo rattata --version lg   # min level for one line to clear each stage
```

The wild half (`wild_matchups.py`) does the same for every wild slot in both versions: each
species × level × move against each wild Pokémon at the level the grind simulator fights it,
and its moves back. A wild foe has no story stage, so each entry stores the damage with and
without the badge boost, and the query picks by the run's badges and the move's category.
`grind_space.py` rebuilds the grind simulator's per-area sweep from it, and `training.py`
prices both versions in one pass from these tables (a version only filters which areas
exist, when each species can be held and which are trades) (checking a sample against the engine
first). It also skips any area whose floor (every fight one turn, no Center trips) can't
beat the best found so far, which keeps the same winner. Together these turn the grind
simulation from hours into minutes.

```bash
python3 wild_matchups.py            # build data/wild_matchups.bin.gz (~100 s, all cores)
python3 grind_space.py validate     # the table sweep == optimize._weighted_sweep
```

## Some things the ROM settled

- **Gen 3 splits physical/special by TYPE**, not by move. Jynx's Ice Punch runs off Special Attack.
- **Obedience only applies to traded Pokémon**, capped at 10/30/50/70 by badges 2/4/6/8. It bites
  in exactly one place: Erika's gym, level 31 against a cap of 30.
- **TMs are consumed on teach**; HMs are not. 43 TMs have exactly one copy.
- **An HM cannot be overwritten** — the Move Deleter in Fuchsia is the only way out of the slot, so
  HMs taught before then stay stuck.
- **A Kanto Pokémon whose evolution is a Johto-or-later form** (Crobat, Blissey…) cannot evolve
  until Prof. Oak upgrades the Pokédex to National after the Elite Four — the model gates them there.
- **All four trade-evolution items** (Metal Coat, Dragon Scale, King's Rock, Up-Grade) are
  post-game Sevii item balls, so Porygon2, Steelix, Kingdra, Politoed and Slowking are post-game.
- **Route 3 does not touch Mt. Moon** — it runs up into the west end of Route 4, where both the
  Pokémon Center and the cave mouth are.
- **A caught Pokémon only knows its last four moves in learn order**, per the game's own capture
  routine — so a wild Dugtrio's level-1 Tri Attack, and an evolved form's level-1-only moves
  (Gyarados's Thrash), are both crowded out and exist only through the Two Island Move Maniac.

See `docs/` for the working notes behind each of these.

## Known, deliberate limitations

- Stat stages ARE modelled in the damage calc on both sides — the exact `gStatStageRatios` table,
  with Gen 3's crit rule (a crit ignores the attacker's own Attack drops and the defender's Defense
  boosts). **Intimidate** is applied at fight entry. What's not yet modelled: the planner doesn't
  proactively *use* setup moves (Swords Dance, Calm Mind…), and the opponent AI doesn't throw stat
  moves (Leer, Screech) — both sides open at neutral stages unless an entry ability says otherwise.
  The setup-on-your-side payoff was measured at about one turn across the whole game
  (`docs/setup-moves-study.md`).
- Secondary effects of damaging moves ARE folded in, as expected value on both sides: flinch (only
  when faster), freeze with its 20% thaw, paralysis's 25% full-para, burn's attack halving and chip,
  poison chip, and confusion. Deliberate status *moves* (Thunder Wave, Sleep Powder) are still not
  used or faced. No held items.
- Abilities are modeled where they touch a 1v1 damage/turn calc: type immunities and absorptions,
  crit prevention, accuracy (Compound Eyes, Hustle), the CalculateBaseDamage stat mults (Huge/Pure
  Power, Guts, Thick Fat, Marvel Scale, the Overgrow line) and status immunities. `abilities.py`
  implements every Gen 3 ability as a function; the ones outside this model — weather, switch-in
  tricks (Intimidate, Trace), contact effects (Static, Flame Body), Pressure — are present and
  documented but not simulated. Lightning Rod is correctly a no-op in single battles.
- Thrash, Outrage and Petal Dance are never recommended: the 2–3-turn lock-in and the confusion
  after are not modeled, and a plan can't steer a move that refuses orders.
- Trainer AI is "their single best damaging move", close to but not identical to
  `AI_SCRIPT_CHECK_BAD_MOVE`.
- **Double battles** (the 26 paired-NPC fights the ROM flags with `.doubleBattle = TRUE`) are
  recognized and given a two-vs-two recommendation: the encounter card names the **pair** to lead
  with, each with the foe it answers, scored by a round-based model where all four Pokémon resolve
  in speed order (`optimize.double_plan`). Out of scope for now: spread moves (Surf/Earthquake
  hitting both), the exact turn distribution, and the section simulator's HP/PP ledger, which still
  walks a double's two foes one at a time under Gen 3's free Shift switches.
- Handovers are searched two segments deep; the party builder is greedy, so individual section
  numbers are not monotonic in the size of the candidate pool.
- **Teleport is used only to return to the Center last healed at**, where the route has just
  walked away from it (back to Cerulean from Bill's house). The party always has an Abra for it.

## How the page loads

`index.html` is ~0.3 MB and carries the names of its data files. At boot it fetches the shared
art and your version's guide; the core sixes load when you pick that approach, and the League
sixes when you open that tab. Each name includes a hash of the file's content, so a page can
only read the data it was built with. A deploy keeps the previous build's files for one more
deploy, because the CDN can serve the old page for a while, and removes older ones. A page that
old asks you to reload.

After the page opens, the service worker stores the rest in the background (both versions, the
core sixes and the League), so all of it works offline once that finishes. With the browser's
Data Saver on it stores only what you open.

## License

The code is MIT-licensed (see [LICENSE](LICENSE)). Pokémon names, game data and the map art
the build renders belong to Nintendo, Game Freak and The Pokémon Company; the pipeline reads them
from your own checkout of the pret/pokefirered decompilation and the repo does not include them.
