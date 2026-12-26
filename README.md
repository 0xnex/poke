# poke

Study tool for Texas hold'em. Enter hands **after they finish** and it checks each decision you made.
It isn't for use during play: Replay Poker's terms (6.2.3) ban AI tools in play.

Needs Python 3.9+, nothing to install. Run from this folder:

    python3 -m poke new                       # type in a hand, save and review it
    python3 -m poke review hands/example.txt  # review hand files
    python3 -m poke stats                     # results by seat, repeated mistakes
    python3 -m unittest discover tests        # tests

## Hand files
See `hands/example.txt`. Files named `hand-*.txt` count in stats.

- Actions: `fold`, `check`, `call`, `bet N`, `raise N`, `allin` (or `f x c b r a`).
- `raise N` is the total you raise **to**.
- Seats are any names, but the blinds must be `SB` and `BB`. Heads-up, use `BTN` and `BB`.
- Seats with no preflop action count as folded.
- `range CO: 22+, ATs+` sets your read; `range CO river: ...` changes it for one street.

## Limits
- Equity is only as good as the ranges. Defaults are rough guesses and don't narrow by street.
- `!!` marks likely mistakes, using pot odds against raw equity with a 5-point margin. It doesn't
  model future betting, so treat it as a prompt to think, not a solver answer.
- Preflop opens aren't judged yet.
