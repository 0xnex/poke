# poke

Study tool for Texas hold'em. Enter hands **after they finish** and it checks each decision you made.
It isn't for use during play: Replay Poker's terms (6.2.3) ban AI tools in play.

Needs Python 3.9+, nothing to install. Run from this folder:

    python3 -m poke new                       # type in a hand, save and review it
    python3 -m poke review hands/example.txt  # review hand files
    python3 -m poke stats                     # results by seat, repeated mistakes
    python3 -m poke solve hands/example.txt   # compare your play with GTOpen's solver
    python3 -m poke export                    # write saved hands for GTOpen
    python3 -m poke arena                     # improve a strategy against simulated opponents
    python3 -m poke profile                   # how your opponents play
    python3 -m unittest discover              # tests

## Hand files
See `hands/example.txt`. Files named `hand-*.txt` count in stats.

- Actions: `fold`, `check`, `call`, `bet N`, `raise N`, `allin` (or `f x c b r a`).
- `raise N` is the total you raise **to**.
- Seats: `UTG UTG1 UTG2 MP LJ HJ CO BTN SB BB`. Always list `SB` and `BB`; heads-up, `BTN` and `BB`.
- List everyone who was dealt in, and write actions in the order they happened.
- `players: CO=joe, BB=fish22` names opponents so `profile` can track them.
- Seats with no preflop action count as folded.
- `range CO: 22+, ATs+` sets your read; `range CO river: ...` changes it for one street.

## Checking hands with GTOpen
`solve` needs [GTOpen](https://github.com/MatthewPDingle/GTOpen) built in a folder next to this one
(or set `GTOPEN_DIR`) and Node.js. It starts a private GTOpen, solves the flop with your real bet sizes
and shows what each decision after the flop gave up. Results are kept in `solved/`, so repeats are instant.

- Only pots with exactly two players on the flop can be solved. Preflop play isn't checked.
- It uses whole-hand ranges (`range CO: ...`). One-street reads such as `range CO river: ...` are only
  used by `review`, because the solver works out for itself which hands reach the river.
- The solver assumes the opponent plays well from there. Against someone who rarely bluffs, a call it
  likes can still lose, and `review` with your read may be the better guide.

`export` writes `exports/gtopen.txt`, which [GTOpen](https://github.com/MatthewPDingle/GTOpen)'s
My Hands tab can read. Opponents are exported by seat only, never by name.

## Arena
`python3 -m poke arena` plays a simple rule-based strategy against bots with your opponents' habits,
including pots with many players, which `solve` can't handle. It tries random changes for a minute,
keeps one only if it also wins on fresh deals, and saves the best in `arena/`. Run it again to continue.
`--table loose|tight|wild|mine`, `--players 2-9`, `--seconds N` and `--hands N` change the setup.

- Both strategies get identical cards and opponents, so most of the luck cancels out. The final score
  uses deals that were never used for searching.
- The bots match the published habits, but some of their behaviour is assumed: how they react to bet
  sizes, that a quarter of their bets ignore hand strength, and that they never adapt.
- Treat the changes it finds as ideas to study. The bb/100 figures are not a forecast.
- It isn't connected to any site and doesn't improve GTOpen's solver, which is already near-exact.

## Opponent model
`profile` counts what opponents did each time they had the chance, then blends it with a prior:

    estimate = (20 x prior + times done) / (20 + chances)

The prior is the "loose-passive fish" full-ring average in GTOpen's `docs/preflop_modeling_research.md`
(2009 real-money online games). It is a stand-in, not a measurement of Replay Poker.
Enter every hand from a session, not only big pots, or the numbers will be skewed.

## Limits
- `review` doesn't use the opponent model yet.
- Equity is only as good as the ranges. Defaults are rough guesses and don't narrow by street.
- `!!` marks likely mistakes, using pot odds against raw equity with a 5-point margin. It doesn't
  model future betting, so treat it as a prompt to think, not a solver answer.
- Preflop opens aren't judged yet.
