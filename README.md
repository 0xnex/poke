# poke

Study tool for Texas hold'em. Enter hands **after they finish** and it checks each decision you made.
It isn't for use during play: Replay Poker's terms (6.2.3) ban AI tools in play.

Needs Python 3.9+, nothing to install. Run from this folder:

    python3 -m poke web                       # do all of this from a page in your browser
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
- The bots fold, call and raise as often as real players did in each situation (see below). Every run
  also retests the result with the parts the data can't settle changed.
- They never adapt, and their bluffing is only measured on the river, with two players, after a check.
- Treat the changes it finds as ideas to study. The bb/100 figures are not a forecast.
- It isn't connected to any site and doesn't improve GTOpen's solver, which is already near-exact.

## Opponent model
`profile` counts what opponents did each time they had the chance, then blends it with a prior:

    estimate = (20 x prior + times done) / (20 + chances)

The prior is how loose players acted in real hands. It is a stand-in, not a measurement of Replay Poker.
Enter every hand from a session, not only big pots, or the numbers will be skewed.

## Practice against bots
On the page, **Play** deals six-player hands against five bots that fold, call and raise as often as the
real players described below. After each hand every decision is graded: the tool deals out hidden cards
that fit what the bots did, tries each option, and lets a coach finish the hand. **My style** shows
your habits, your repeated mistakes and what they cost. Practice hands stay in `practice/`, apart from the
real hands in `hands/`.

Tick **Show suggestions** to see the model's choice on each turn at this practice table. Those hands are left
out of **My style**. There is no suggestion mode for games against people, on purpose.

The coach follows a fixed chart before the flop. After it, small decision trees in `poke/coach.json` choose.
They learned from about a million simulated decisions, trying every option on the same deal. The first round used only
the practice bots. On new deals it won 19-27 bb/100 more than the earlier rules at the mixed, loose and tight tables,
and 25-54 more against four kinds of opponent not used in training.

Two more rounds played half their hands against Talibus (below). On 40,000 new deals per table, they added 43 (+/-9)
bb/100 against five Talibus, 25 (+/-7) at a table of both kinds and 15 (+/-9) against five wild bots, with no
measurable change at the other tables. All of this is against bots, not people.

`python3 tools/train.py` tries another round and keeps it only if it wins on unseen deals. Add `--talibus FOLDER` to
train against Talibus too; then a round must win against it and not lose noticeably to the practice bots.

### Watch the bots

The **Watch** page shows six bots playing each other with every card face up. Each starts with 2,000 points, the
blinds are 4 and 8, and the game ends when one bot has all the points. That usually takes a few thousand hands, so
there are buttons to skip ahead. One bot is our coach; it was trained with 100 big blinds, not the 250 used here.

### Play with other people and their bots

`python3 -m poke net` runs a separate site with two tables: one where invited people play with bots, and one for bots
only, with a leaderboard. See [docs/network.md](docs/network.md) and the example in [examples/bot.py](examples/bot.py).

### Against another model

`tools/rival.py` plays the coach against [Talibus](https://github.com/Taliwanmli/Talibus-Deep-CFR-Poker-AI), a
neural network for the same game. Its weights are read as data; none of its code is run. Over 30,000 deals each:

| Table | Ours, bb/100 | Talibus, bb/100 |
|---|---|---|
| One of us against five Talibus | +65 (+/-17) | |
| One Talibus against five of us | | -89 (+/-18) |
| Either one against the practice bots | +61 (+/-15) | -125 (+/-26) |

Talibus plays without its optional search here, which makes it weaker. Its inputs were rebuilt from its source and
not compared with its own program. Our coach was trained against both Talibus and the practice
bots, while Talibus never trained against either of ours, so every row favours our coach. Before training against Talibus, the first two rows
were +23 (+/-16) and -2 (+/-17).

The bots never adapt, and their bluffing is partly assumed, so the grades say what works against them.

## Open the page from your other devices
With [Tailscale](https://tailscale.com), using this computer's own Tailscale name:

    python3 -m poke web --no-open --shared-as NAME.ts.net
    tailscale serve --bg --set-path /poke http://127.0.0.1:8093

Then open `https://NAME.ts.net/poke`. There is no password: anyone who can reach this computer on your
tailnet can read and change your hands. Don't use `tailscale funnel`, which makes the page public.

## Where the learned habits come from
`poke/learned.json` holds rates for loose, tight and wild players, learned by `tools/learn.py` from 7.1
million real 25NL and 50NL hands (PokerStars and PartyPoker, July 2009). The source is
[A Dataset of Poker Hand Histories](https://doi.org/10.5281/zenodo.10796885), CC BY 4.0. Only totals are
stored here, no hands or names. One player in five was held out: on their 7.6 million decisions the
situation-by-situation rates predict better than plain street averages for all three groups.

To learn from other PHH files: `python3 tools/learn.py FOLDER`.

## Limits
- `review` doesn't use the opponent model yet.
- Equity is only as good as the ranges. Defaults are rough guesses and don't narrow by street.
- `!!` marks likely mistakes, using pot odds against raw equity with a 5-point margin. It doesn't
  model future betting, so treat it as a prompt to think, not a solver answer.
- Preflop opens aren't judged yet.
