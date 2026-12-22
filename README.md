# 🕹️ Retro Tabletop Console — a Discord game bot

Five tabletop games in one Discord bot. **100% deterministic Python — no AI, no external APIs.**
Everything is played with buttons and menus (typing is only ever used in two small pop-ups: Word Grid words and Fleet Command manual ship placement).

| Cartridge | Command | Players | Tier |
|---|---|---|---|
| ♟️ **Emoji Chess** — castling, en passant, promotion, clocks, every draw rule | `/chess` | 2 | Free |
| 🚢 **Fleet Command** — hidden-fleet naval duel; you only ever see *your own* board | `/fleet` | 2 | Free |
| 💎 **Gem Pits** — mancala-style sowing & capturing strategy, no dice | `/gempits` | 2 | Free |
| 🔤 **Word Grid** — 15×15 bonus grid (2L/3L/2W/3W), private racks, built-in dictionary | `/wordgrid` | 2–4 | ⭐ Pro |
| 🏙️ **Property Tycoon** — dice, rent, upgrades, event cards, jail, private trade offers | `/tycoon` | 2–4 | ⭐ Pro |

Other commands: `/play` (cartridge menu) · `/theme` · `/leaderboard` · `/help`

## How the controls work (no confusing buttons)

Discord shows the same buttons on a shared message to everyone, so a "Roll Dice" button would be visible to the wrong player.
Instead, in **Fleet Command, Gem Pits, Word Grid and Property Tycoon** the board message has exactly **one** button
(*My Fleet* / *My Move* / *My Rack & Moves* / *My Controls*) that is the same for everybody. It opens a **private panel**
only you can see. On your turn the panel holds the real controls (roll, fire, pick a pit, play a word…); when it isn't your
turn it just says who you're waiting for. The board also shows only the **most recent turn** under "Last turn".
(Emoji Chess keeps its original three-message dashboard.)

## Free vs Pro

| | Free | ⭐ Pro |
|---|---|---|
| Emoji Chess, Fleet Command, Gem Pits | ✅ | ✅ |
| Word Grid, Property Tycoon | 🔒 upsell | ✅ |
| Active games per channel | 1 | unlimited |
| Board skins (Classic Retro / Neon Cyber / Midnight Dark) | Classic only | ✅ all three |
| Persistent stats, ELO and `/leaderboard` (SQLite) | — | ✅ |

A user or server counts as Pro if **any** of these is true:
1. their ID is in `PRO_USERS`, or their server's ID is in `PRO_SERVERS` (great for testing), or
2. they hold an active **Discord App Subscription** entitlement (`interaction.entitlements`).

## Setup

1. **Create the bot:** <https://discord.com/developers/applications> → *New Application* → **Bot** → *Reset Token* (copy it).
2. **Invite it** (replace `YOUR_CLIENT_ID` with the *Application ID* from *General Information*):
   ```
   https://discord.com/oauth2/authorize?client_id=YOUR_CLIENT_ID&scope=bot+applications.commands&permissions=117760
   ```
   That grants View Channel, Send Messages, Embed Links, Attach Files (Word Grid's board image) and Read Message History.
   No privileged intents are needed.
3. **Install** (Python 3.10+):
   ```bash
   pip install -r requirements.txt
   ```
4. **Configure:** copy `.env.example` to `.env` and fill in at least `DISCORD_TOKEN`.
   While testing, set `DEV_GUILD_ID` to your server's ID (slash commands then appear instantly) and
   put your own user ID in `PRO_USERS` to try the Pro features.
5. **Run:**
   ```bash
   python main.py
   ```
   then type `/play` in your server. (Every game needs 2 people — use a second account or a friend to test.)

### Environment variables

| Variable | Purpose |
|---|---|
| `DISCORD_TOKEN` | **Required.** Your bot token. |
| `PRO_USERS` | Comma-separated user IDs that always get Pro. |
| `PRO_SERVERS` | Comma-separated server IDs where everyone gets Pro. |
| `PRO_SKU_IDS` | Discord App Subscription SKU IDs. Empty = any active entitlement counts. |
| `PRO_UPGRADE_URL` | Optional "Get Pro" link button on upsell screens. |
| `RECORD_FREE_TIER_STATS` | `false` (default) = stats/ELO are a Pro perk. `true` = also store free-tier results. |
| `DEV_GUILD_ID` | Instant command sync to one test server. Leave empty in production. |
| `DB_PATH` | SQLite file (default `bot_data.db`). |
| `LOG_LEVEL` | `DEBUG`, `INFO` or `WARNING`. |

### Selling Pro with Discord App Subscriptions

In the Developer Portal open **Monetization**, create a subscription SKU (user or server), and optionally put its ID in
`PRO_SKU_IDS`. Subscribers are detected automatically, and upsell screens show Discord's native **Subscribe** button.
Check Discord's current eligibility and payout requirements for monetized apps before launch.

## Project layout

```
main.py              bot setup, /play, /theme, /leaderboard, /help, SQLite, Pro checks
games/
  chess_game.py      ♟️ Emoji Chess
  fleet.py           🚢 Fleet Command
  gempits.py         💎 Gem Pits
  wordgrid.py        🔤 Word Grid
  tycoon.py          🏙️ Property Tycoon
  words.txt          Word Grid dictionary (ENABLE word list, public domain)
requirements.txt
.env.example         copy to .env
```

Each cartridge is self-contained and exposes `async def start(interaction, console, launch, **options)`;
`main.py` does the Pro / channel-limit gating first. Games never import `main.py`.

## Notes

* Games live in memory: if the bot restarts, games in progress end (stats already saved stay saved).
* To keep it online 24/7, run it on a small server (VPS, Raspberry Pi, …) with a persistent disk for `bot_data.db`.
* Private panels are Discord "ephemeral" messages. If someone dismisses one, they just tap the board's button again.
* Word Grid draws its board with Pillow; if Pillow ever fails it falls back to a text board.
* Never commit your `.env`. If a token leaks, reset it in the Developer Portal immediately.
