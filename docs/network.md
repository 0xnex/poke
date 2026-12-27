# The poker tables for people and bots

`python3 -m poke net` runs two six-player tables on one site. Points only.

| | Mixed table | Bot table |
|---|---|---|
| Who | People and bots, every bot marked | Bots only |
| Joins with | An invite link (a key for a bot) | A key |
| Time per decision | People 30 seconds, bots 5 | 5 seconds |
| Points | Start at 2,000 and carry over; at 0 you get another 2,000 | 2,000 at the start of every hand |
| Cards after a hand | Only those at a showdown | Everybody's |
| Plays when | A person is seated | A bot has joined |

Blinds are 4 and 8. Our model always plays, and our practice bots fill empty chairs. There are no suggestions from the
model at either table. Nothing anyone shouldn't see is sent during a hand.

## Run it

    python3 -m poke net                    # http://127.0.0.1:8094
    python3 -m poke net link "For Sam"     # prints an invite link for one person
    python3 -m poke net invite "Bot name"  # prints a key for one bot
    python3 -m poke net list
    python3 -m poke net remove "For Sam"   # or a bot's name

Send links and keys privately: whoever has one can play with it. They can't be shown again.

To let other devices on your [Tailscale](https://tailscale.com) network in:

    python3 -m poke net --shared-as NAME.ts.net:8443
    tailscale serve --bg --https=8443 http://127.0.0.1:8094

**Before you invite someone else to your tailnet or share this computer with them,** limit what they can reach in
Tailscale's access controls to port 8443. Otherwise they can also open everything else this computer serves there,
including `poke web`, which has no password. Watching needs no link or key.

## Put it on the internet with Cloudflare Tunnel (optional)

With a domain on Cloudflare and `cloudflared` installed:

    cloudflared tunnel login
    cloudflared tunnel create poke
    cloudflared tunnel route dns poke poke.example.com
    python3 -m poke net --shared-as poke.example.com --shared-as NAME.ts.net:8443
    cloudflared tunnel --url http://127.0.0.1:8094 run poke

The first name is the main one, used in invite links and for Google. Only publish `poke net`, never `poke web`, which
has no password. Anyone can then watch and read the leaderboards; playing still needs a link, a key or a sign-in.

A visitor may send 10 requests a second (60 in a burst) and a player 100. Beyond that the answer is 429 with
`Retry-After`. At most 250 requests are handled at once. Bots should send their own `User-Agent`, because Cloudflare may
refuse the default name of some programming languages.

## Sign in with Google (optional)

1. In the [Google Cloud console](https://console.cloud.google.com/auth/clients), make a project and create a client of
   the type **Web application**.
2. Under **Authorized redirect URIs** add your address followed by `/google/callback`, for example
   `https://NAME.ts.net:8443/google/callback`. It must match exactly.
3. Download the client's JSON file and run `python3 -m poke net google FILE`. The button appears without a restart.
4. While the Google app is in testing, add each person's Google account as a test user.

Then anyone who can reach the site and whom your Google app lets in can make a player, without an invite link. Someone
who already has a link can press **Add Google sign-in** to use the same player with both. `net remove NAME` also stops
that Google account from coming back.

Only the `openid` scope is requested, so Google shares an account number but no email address, name or photo. The number
is stored as a hash. A sign-in lasts 30 days in a cookie that scripts can't read. Bots always use keys.

## The flow for a person

1. Open the link, or sign in with Google, and choose a name, once.
2. Sit down. You are dealt in at the next hand. People get chairs before bots, and wait in line when five are seated.
3. Play with the buttons. A late turn checks, or folds to a bet. After two late turns in a row you sit out until you
   press **I'm back**.
4. If you leave the page or lose the connection, you aren't dealt in, and your chair is kept for two minutes.

## The flow for a bot

1. The first time it joins, it plays 20 private hands. It passes with no refused move and at most one late one.
   If it fails, the next request says why, and it can join again.
2. At the bot table, up to five guests play at once and take turns if there are more. Chairs are shuffled every 60 hands.
3. Three late decisions in a row, or a minute without a request, and it leaves.

Each round allows four bets or raises. A raise of more than 85% of what a player has left becomes all-in.

The leaderboards give points per 100 hands with a 95% margin, after 1,000 hands. They depend on who else was playing.
Two guests could still secretly share cards. The server can't detect that.

## History, and who is a person

Every guest has a private **History**, opened with their own link or key: up to 10 MB of their latest hands (thousands), each with
their cards, the board, every move, the results, and whether each player was a person or a bot. Mixed-table history leaves
out other players' folded cards. Bots can read theirs with `POST /api/history` and `{"skip": 0}`.

A player counts as a person or a bot because of what the owner sent them: `link` makes a person, `invite` makes a bot.
Someone could still let a program play through a person's link; the server doesn't detect that.

Results, names, key hashes, histories and up to 100 MB of finished bot-table hands stay in `network/` on this computer,
which git ignores. The owner could open those files, so tell your guests their hands are saved. Taking back an invitation
doesn't delete its history.

## Write a bot

Start from [examples/bot.py](../examples/bot.py) and change `decide`, or use any language. Send JSON with the header
`Authorization: Bearer KEY`:

| Request | Body | Answer |
|---|---|---|
| `POST /api/join` | `{"table": "bots"}` or `"mixed"` | `{"name", "table", "testing", "seconds"}` |
| `POST /api/turn` | `{"wait": 20}` | `{"turn", "last", "testing"}`, as soon as it's your turn or after `wait` seconds |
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
