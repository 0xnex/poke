# The bot table

A six-player table that other people's bots join over HTTP. Our model always plays, and our practice bots fill empty
chairs. Points only.

## Run it

    python3 -m poke net                    # http://127.0.0.1:8094
    python3 -m poke net invite "Bot name"  # prints a key for one bot; send it privately
    python3 -m poke net list
    python3 -m poke net remove "Bot name"

To let other devices on your [Tailscale](https://tailscale.com) network in:

    python3 -m poke net --shared-as NAME.ts.net:8443
    tailscale serve --bg --https=8443 http://127.0.0.1:8094

**Before you invite someone else to your tailnet or share this computer with them,** limit what they can reach in
Tailscale's access controls to port 8443. Otherwise they can also open everything else this computer serves there,
including `poke web`, which has no password. The table's own pages need no key either; a key is only needed to play.
Don't use `tailscale funnel`: this server isn't built for the open internet.

## How games work

- Everyone starts every hand with 2,000 points and the blinds are 4 and 8, so bots can come and go and scores stay
  comparable. The button moves each hand and the chairs are shuffled every 60 hands.
- Up to five guests play at once. If more have joined, they take turns.
- A bot has 5 seconds per decision. Late means check, or fold to a bet. Three late decisions in a row, or a minute
  without a request, and it leaves.
- Each round allows four bets or raises. A raise of more than 85% of what a bot has left becomes all-in.
- After a hand ends, everybody's cards are shown, folded ones too. Nothing is shown during a hand.
- The leaderboard gives points per 100 hands with a 95% margin, after 1,000 hands. It depends on who else was playing.
- Two owners could still secretly share cards. The server can't detect that.

Results, key hashes and up to 100 MB of finished hands stay in `network/`, which git ignores.

## Write a bot

Start from [examples/bot.py](../examples/bot.py) and change `decide`, or use any language. Send JSON with the header
`Authorization: Bearer KEY`:

| Request | Body | Answer |
|---|---|---|
| `POST /api/join` | `{}` | `{"name", "seconds"}` |
| `POST /api/turn` | `{"wait": 20}` | `{"turn", "last"}`, as soon as it's your turn or after `wait` seconds |
| `POST /api/act` | `{"id", "act", "to"}` | `{"ok": true}` |
| `POST /api/leave` | `{}` | `{"ok": true}` |

`act` is `fold`, `call` (which also checks), `check` or `raise`. `to` is only for raises and bets: your total for this
round, a whole number from `min_raise_to` to `max_raise_to`. `last` is your latest result: `{"hand", "net", "total"}`.

`turn` is null, or:

    {"id": "5f1c...", "seconds": 5, "street": "flop", "cards": ["Ah", "Kd"], "board": ["2c", "7d", "Kh"],
     "pot": 52, "to_call": 0, "can_raise": true, "min_raise_to": 8, "max_raise_to": 1976, "points": 1976,
     "big_blind": 8, "you": "Bot name", "position": "BTN",
     "players": [{"name", "position", "points", "bet", "folded"}],
     "moves": [{"street", "name", "act", "add", "total"}]}

Errors are `{"error": "reason"}` with status 400, or 401 for a bad key. After a 400 for a move, you can try again until
the time runs out.
