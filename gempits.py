"""
💎 GEM PITS cartridge — games/gempits.py                (free)
=============================================================================
A two-player sowing-and-capturing strategy game from the mancala family.
There are NO dice and no luck: every move is a decision, and the best players
plan several turns ahead.

THE BOARD
  Each player owns 6 pits and one STORE.   (the store is the big pit at the end)

        Top player's pits (numbered 6 … 1 from left to right)
       ╔════╦════╦════╦════╦════╦════╦════╦════╗
       ║    ║ 04 ║ 04 ║ 04 ║ 04 ║ 04 ║ 04 ║    ║
       ║ 00 ╠════╬════╬════╬════╬════╬════╣ 00 ║
       ║    ║ 04 ║ 04 ║ 04 ║ 04 ║ 04 ║ 04 ║    ║
       ╚════╩════╩════╩════╩════╩════╩════╩════╝
        Bottom player's pits (numbered 1 … 6 from left to right)

  Every pit starts with 4 gems. The bottom player's store is on the RIGHT, the
  top player's store is on the LEFT. Gems always travel counter-clockwise.

ON YOUR TURN
  Pick one of your pits. Pick up ALL its gems and drop them one by one into the
  next pits, going around the board. You drop a gem into your own store every
  time you pass it, but you skip your opponent's store.

  ✨ EXTRA TURN  If your last gem lands in YOUR store, you move again.
  💥 CAPTURE     If your last gem lands in an EMPTY pit on YOUR side and the pit
                 straight across has gems, you capture them all (plus your last
                 gem) into your store.

GAME END
  The game ends when one side has no gems left. The other player sweeps the
  gems still on their side into their own store. Most gems in the store wins.

HOW IT'S PLAYED  (everything is private-panel buttons — no typing)
  The board message has ONE button, [💎 My Move], the same for everybody. On
  your turn it opens a private panel with a menu of your pits; each entry shows
  what that move would do (extra turn, capture, how many gems it feeds your
  opponent). When it isn't your turn the panel just says you're waiting, so the
  move menu is never in front of the wrong player.

IDLE PLAYERS
  3-minute turn clock; the console then plays the best-looking move for the idle
  player. Three missed turns in a row forfeits the game (a forfeit is never rated).

CARTRIDGE CONTRACT: see the docstring at the top of main.py.
=============================================================================
"""
from __future__ import annotations

import asyncio
import logging
import random
from collections import deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

import discord

log = logging.getLogger("gamebot.gempits")

GAME_KEY = "gempits"
GAME_NAME = "Gem Pits"

PITS = 6
START_STONES = 4
STORE = (6, 13)                 # board index of each side's store
LOBBY_TIMEOUT = 10 * 60
TURN_TIMEOUT = 3 * 60
PANEL_TIMEOUT = 15 * 60
IDLE_STRIKES = 3
LOG_LINES = 4
TOKENS = ("🦊", "🐼")

# box characters: top-left, top-right, bottom-left, bottom-right, horizontal, vertical,
#                 tee-down, tee-up, tee-right, tee-left, cross
THEMES: dict[str, dict[str, Any]] = {
    "classic": {"label": "Classic Retro", "color": 0xF1C40F, "gem": "💎", "box": "╔╗╚╝═║╦╩╠╣╬"},
    "neon": {"label": "Neon Cyber", "color": 0x00E5FF, "gem": "🔮", "box": "┌┐└┘─│┬┴├┤┼"},
    "midnight": {"label": "Midnight Dark", "color": 0x273248, "gem": "🌑", "box": "┏┓┗┛━┃┳┻┣┫╋"},
}


def get_theme(key: str) -> dict[str, Any]:
    return THEMES.get(key, THEMES["classic"])


# ===========================================================================
# Pure game engine (no Discord in here — fully unit-testable)
# ===========================================================================
def side_pits(side: int) -> range:
    return range(0, PITS) if side == 0 else range(PITS + 1, 2 * PITS + 1)


def pit_index(side: int, number: int) -> int:
    """Board index of a player's pit `number` (1-6, counted from that player's left→right)."""
    return number - 1 if side == 0 else PITS + number


def pit_number(side: int, idx: int) -> int:
    return idx + 1 if side == 0 else idx - PITS


def new_pits() -> list[int]:
    pits = [START_STONES] * 14
    pits[STORE[0]] = pits[STORE[1]] = 0
    return pits


@dataclass
class Sow:
    pits: list[int]
    landed: list[int]
    last: int
    extra: bool
    captured: int
    stones: int


def sow(pits: list[int], side: int, idx: int) -> Sow:
    """Play pit `idx` for `side`. Returns the new position without touching the input."""
    pits = list(pits)
    stones = pits[idx]
    n = stones
    pits[idx] = 0
    skip = STORE[1 - side]
    pos = idx
    landed: list[int] = []
    while n:
        pos = (pos + 1) % 14
        if pos == skip:
            continue
        pits[pos] += 1
        landed.append(pos)
        n -= 1
    extra = pos == STORE[side]
    captured = 0
    if not extra and pos in side_pits(side) and pits[pos] == 1 and pits[12 - pos] > 0:
        captured = pits[12 - pos] + 1
        pits[STORE[side]] += captured
        pits[pos] = 0
        pits[12 - pos] = 0
    return Sow(pits, landed, pos, extra, captured, stones)


def legal_moves(pits: list[int], side: int) -> list[int]:
    return [i for i in side_pits(side) if pits[i] > 0]


def sweep_if_over(pits: list[int]) -> bool:
    """If either side is empty, each side banks its remaining gems. Returns True if over."""
    if any(pits[i] for i in side_pits(0)) and any(pits[i] for i in side_pits(1)):
        return False
    for side in (0, 1):
        for i in side_pits(side):
            pits[STORE[side]] += pits[i]
            pits[i] = 0
    return True


def describe_move(pits: list[int], side: int, idx: int) -> str:
    r = sow(pits, side, idx)
    opp = set(side_pits(1 - side))
    to_store = sum(1 for p in r.landed if p == STORE[side])
    to_opp = sum(1 for p in r.landed if p in opp)
    bits = []
    if r.extra:
        bits.append("✨ EXTRA TURN")
    elif r.captured:
        bits.append(f"💥 CAPTURE +{r.captured}")
    if to_store and not r.extra:
        bits.append(f"+{to_store} to store")
    if to_opp:
        bits.append(f"feeds opponent {to_opp}")
    if not bits:
        bits.append("stays on your side")
    return " · ".join(bits)[:100]


def auto_choice(pits: list[int], side: int, rng: random.Random) -> int:
    """A simple, deterministic-rules pick for idle players: extra turns, then captures."""
    best, best_score = -1, -1e9
    opp = set(side_pits(1 - side))
    for idx in legal_moves(pits, side):
        r = sow(pits, side, idx)
        score = (100 if r.extra else 0) + r.captured * 10
        score += sum(1 for p in r.landed if p == STORE[side]) * 3
        score -= sum(1 for p in r.landed if p in opp)
        score += rng.random()
        if score > best_score:
            best, best_score = idx, score
    return best


def render_board(pits: list[int], theme: dict[str, Any], landed: set[int] = frozenset(),  # type: ignore[assignment]
                 source: Optional[int] = None) -> str:
    """The board as a monospace block. [nn] = received a gem last move, (nn) = pit just played."""
    tl, tr, bl, br, h, v, td, tu, tr_, tl_, cross = theme["box"]

    def cell(i: int) -> str:
        n = pits[i]
        if i == source:
            return f"({n:>2})"
        if i in landed:
            return f"[{n:>2}]"
        return f" {n:>2} "

    seg = h * 4
    top = tl + seg + td + td.join([seg] * PITS) + td + seg + tr
    top_row = v + "    " + v + v.join(cell(12 - k) for k in range(PITS)) + v + "    " + v
    mid = v + cell(13) + tr_ + cross.join([seg] * PITS) + tl_ + cell(6) + v
    bottom_row = v + "    " + v + v.join(cell(k) for k in range(PITS)) + v + "    " + v
    bottom = bl + seg + tu + tu.join([seg] * PITS) + tu + seg + br
    pad = " " * 8
    top_labels = pad + "".join(f"{n}    " for n in range(PITS, 0, -1)).rstrip()
    bottom_labels = pad + "".join(f"{n}    " for n in range(1, PITS + 1)).rstrip()
    return "```\n" + "\n".join([top_labels, top, top_row, mid, bottom_row, bottom, bottom_labels]) + "\n```"


# ===========================================================================
# Small UI helpers
# ===========================================================================
async def deny(interaction: discord.Interaction, text: str) -> None:
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except discord.HTTPException:
        pass


class GameView(discord.ui.View):
    async def on_error(self, interaction: discord.Interaction, error: Exception,
                       item: discord.ui.Item[Any]) -> None:
        log.exception("Gem Pits view error", exc_info=error)
        await deny(interaction, "⚠️ Something went wrong — please try that again.")


class ActionButton(discord.ui.Button):
    def __init__(self, action: Callable[[discord.Interaction], Awaitable[None]], **kwargs: Any):
        super().__init__(**kwargs)
        self._action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._action(interaction)


def clean(name: str) -> str:
    return discord.utils.escape_markdown(name)


@dataclass
class Player:
    user_id: int
    name: str
    token: str
    side: int
    idle: int = 0


# ===========================================================================
# The game session
# ===========================================================================
class GemPitsGame:
    def __init__(self, console: Any, launch: Any, channel: Any, host: Any):
        self.console = console
        self.launch = launch
        self.channel = channel
        self.host_id: int = host.id
        self.theme = get_theme(launch.theme)
        self.players: list[Player] = [Player(host.id, host.display_name, TOKENS[0], 0)]
        self.phase = "lobby"                       # lobby | playing | over
        self.message: Optional[discord.Message] = None
        self.view: Optional[discord.ui.View] = None
        self.token = 0
        self.lock = asyncio.Lock()
        self.rng = random.Random()
        self.pits: list[int] = new_pits()
        self.turn = 0                              # side to move (0 = bottom, 1 = top)
        self.last_landed: set[int] = set()
        self.last_source: Optional[int] = None
        self.turn_serial = 0
        self.log_serial = 0
        self.log: deque[str] = deque(maxlen=LOG_LINES)
        self.result_text = ""
        self.elo_line = ""
        self.forfeit = False

    # ------------------------------ helpers ------------------------------
    @property
    def current(self) -> Optional[Player]:
        if self.phase != "playing":
            return None
        return self.players[self.turn]

    def find(self, user_id: int) -> Optional[Player]:
        return next((p for p in self.players if p.user_id == user_id), None)

    def note(self, line: str) -> None:
        """Log an event. Only the most recent TURN is ever shown, so the log clears itself
        the first time something is recorded after the turn has changed hands."""
        if self.log_serial != self.turn_serial:
            self.log.clear()
            self.log_serial = self.turn_serial
        self.log.append(line)

    def release(self) -> None:
        self.console.release(self.launch.channel_id, self.launch.game_id)

    def score(self, side: int) -> int:
        return self.pits[STORE[side]]

    # ------------------------------ rendering ----------------------------
    def board_text(self) -> str:
        return render_board(self.pits, self.theme, self.last_landed, self.last_source)

    def stores_line(self) -> str:
        top, bottom = self.players[1], self.players[0]
        return (f"{top.token} **{clean(top.name)}** (top) store **{self.score(1)}**   ·   "
                f"{bottom.token} **{clean(bottom.name)}** (bottom) store **{self.score(0)}**")

    def embed(self) -> discord.Embed:
        gem = self.theme["gem"]
        e = discord.Embed(title=f"{gem} {GAME_NAME}", color=self.theme["color"])
        footer = f"Theme: {self.theme['label']}"
        if self.phase == "over" and len(self.players) < 2:       # closed before anyone joined
            e.description = self.result_text
        elif self.phase == "lobby":
            e.description = (
                f"<@{self.host_id}> is looking for an opponent — **2 players**.\n\n"
                f"{gem} Every pit starts with **{START_STONES} gems**. Pick a pit, pick up all its gems and "
                "sow them round the board, one per pit.\n"
                "✨ End in **your store** → take another turn.\n"
                "💥 End in an **empty pit on your side** → capture the gems across from it.\n"
                "🏆 When one side runs out, the other banks what's left — most gems wins.\n"
                "No dice, no luck: pure strategy.\n\n"
                "Tap **Join** to play.")
            e.add_field(name="Players (1/2)", value=f"{self.players[0].token} <@{self.host_id}> · host",
                        inline=False)
            footer += f" · lobby closes after {LOBBY_TIMEOUT // 60} minutes"
        else:
            body = f"{self.stores_line()}\n{self.board_text()}"
            if self.phase == "over":
                e.title = f"🏁 {GAME_NAME} — Game over"
                e.description = f"{body}\n{self.result_text}{self.elo_line}"
            else:
                e.description = body
                cur = self.current
                assert cur is not None
                e.add_field(name="🎯 Turn",
                            value=f"{cur.token} <@{cur.user_id}> — tap **{gem} My Move**", inline=False)
            e.add_field(name="Last turn", value="\n".join(self.log) or "—", inline=False)
            footer += " · [ ] got a gem · ( ) pit just played"
        if self.launch.pro:
            footer += " · ⭐ Pro"
        e.set_footer(text=footer)
        return e

    # ------------------------------ messaging ----------------------------
    async def open(self) -> bool:
        self.view = LobbyView(self, self.token)
        try:
            self.message = await self.channel.send(embed=self.embed(), view=self.view)
        except discord.HTTPException:
            log.exception("Could not post the Gem Pits lobby")
            return False
        return True

    async def push(self, interaction: Optional[discord.Interaction] = None) -> None:
        """Redraw the public board message. Always installs a fresh, token-stamped view."""
        self.token += 1
        old, self.view = self.view, None
        if self.phase == "lobby":
            self.view = LobbyView(self, self.token)
        elif self.phase == "playing":
            self.view = PlayView(self, self.token)
        if old is not None:
            old.stop()
        embed = self.embed()
        try:
            if interaction is not None and not interaction.response.is_done():
                await interaction.response.edit_message(embed=embed, view=self.view)
            elif self.message is not None:
                await self.message.edit(embed=embed, view=self.view)
        except discord.NotFound:
            self.gone()
        except discord.HTTPException:
            log.warning("Could not edit the Gem Pits message", exc_info=True)

    def gone(self) -> None:
        self.phase = "over"
        if self.view is not None:
            self.view.stop()
            self.view = None
        self.release()

    # ------------------------------ lobby --------------------------------
    async def on_join(self, interaction: discord.Interaction, token: int) -> None:
        async with self.lock:
            if self.phase != "lobby" or token != self.token:
                await deny(interaction, "⌛ That lobby button is out of date.")
                return
            user = interaction.user
            if self.find(user.id) is not None:
                await deny(interaction, "You're already in — wait for an opponent!")
                return
            self.players.append(Player(user.id, user.display_name, TOKENS[1], 1))
            self.pits = new_pits()
            self.turn = self.rng.randint(0, 1)
            self.phase = "playing"
            first = self.players[self.turn]
            self.note(f"🎬 Game on! {first.token} **{clean(first.name)}** goes first.")
            self.turn_serial = 1                       # so the first real move replaces this line
            await self.push(interaction)

    async def on_cancel(self, interaction: discord.Interaction, token: int) -> None:
        async with self.lock:
            if self.phase != "lobby" or token != self.token:
                await deny(interaction, "⌛ That lobby button is out of date.")
                return
            if interaction.user.id != self.host_id:
                await deny(interaction, "Only the host can cancel this game.")
                return
            self.phase = "over"
            self.result_text = "✖️ The host cancelled this game."
            self.release()
            await self.push(interaction)

    async def on_lobby_timeout(self, token: int) -> None:
        async with self.lock:
            if self.phase != "lobby" or token != self.token:
                return
            self.phase = "over"
            self.result_text = "⌛ This lobby expired — nobody joined."
            self.release()
            await self.push(None)

    # ------------------------------ private panel ------------------------
    def move_options(self, p: Player) -> list[discord.SelectOption]:
        out = []
        for idx in legal_moves(self.pits, p.side):
            n = self.pits[idx]
            out.append(discord.SelectOption(
                label=f"Pit {pit_number(p.side, idx)} · {n} gem{'s' if n != 1 else ''}",
                value=str(idx), description=describe_move(self.pits, p.side, idx),
                emoji=self.theme["gem"]))
        return out

    def where_text(self, p: Player) -> str:
        if p.side == 0:
            return "Your pits are the **bottom** row, numbered 1–6 from left to right. Your store is on the **right**."
        return "Your pits are the **top** row, numbered 1–6 from **right to left**. Your store is on the **left**."

    def panel_for(self, user_id: int, note: str = "") -> tuple[discord.Embed, Optional[discord.ui.View]]:
        """What this person should see in their private panel right now."""
        gem = self.theme["gem"]
        e = discord.Embed(color=self.theme["color"])
        p = self.find(user_id)
        if p is None:
            e.title = f"{gem} {GAME_NAME}"
            e.description = f"👀 You're spectating — only the two players have a panel.\n{self.board_text()}"
            return e, None
        extra = f"{note}\n\n" if note else ""
        if self.phase == "over":
            e.title = f"🏁 {GAME_NAME} — Game over"
            e.description = f"{extra}{self.result_text}\n{self.board_text()}"
            return e, None
        cur = self.current
        assert cur is not None
        if cur is not p:
            e.title = f"⏳ Waiting for {clean(cur.name)}"
            e.description = (f"{extra}It's {cur.token} **{clean(cur.name)}**'s turn — your move menu appears "
                             f"here when it's yours.\n{self.stores_line()}\n{self.board_text()}")
            return e, PanelView(self, self.token, None)
        e.title = f"{gem} Your move, {clean(p.name)}"
        e.description = (f"{extra}{self.where_text(p)}\n{self.stores_line()}\n{self.board_text()}\n"
                         "Pick a pit below — each entry shows what the move would do.")
        return e, PanelView(self, self.token, self.move_options(p))

    async def open_panel(self, interaction: discord.Interaction) -> None:
        """Public [My Move] button: send this person their private panel."""
        if self.phase == "lobby":
            await deny(interaction, "The game hasn't started yet.")
            return
        embed, view = self.panel_for(interaction.user.id)
        kwargs: dict[str, Any] = {"embed": embed, "ephemeral": True}
        if view is not None:
            kwargs["view"] = view
        await interaction.response.send_message(**kwargs)

    async def update_panel(self, interaction: discord.Interaction, note: str = "") -> None:
        """Rewrite the private panel the person just used, from the current state."""
        embed, view = self.panel_for(interaction.user.id, note)
        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=view)
        else:
            await interaction.response.edit_message(embed=embed, view=view)

    # ------------------------------ moves --------------------------------
    async def on_pick(self, interaction: discord.Interaction, token: int, idx: int) -> None:
        async with self.lock:
            p = self.find(interaction.user.id)
            if p is None:
                await deny(interaction, "🚫 You're not in this game.")
                return
            if self.phase != "playing" or token != self.token:
                await self.update_panel(interaction, "⌛ That menu was out of date — here's the latest.")
                return
            if p is not self.current:
                await self.update_panel(interaction, "⏳ It isn't your turn.")
                return
            if idx not in legal_moves(self.pits, p.side):
                await self.update_panel(interaction, "⚠️ That pit is empty.")
                return
            p.idle = 0
            ended = self.play(p, idx)
            if ended:
                await self.finish(None)
            else:
                await self.push(None)
            nxt = "✨ Extra turn — go again!" if (not ended and self.current is p) else "✅ Move played."
            await self.update_panel(interaction, nxt)

    def play(self, p: Player, idx: int) -> bool:
        """Apply a move for `p`. Returns True when the game has ended."""
        r = sow(self.pits, p.side, idx)
        k = pit_number(p.side, idx)
        self.pits = r.pits
        self.last_landed = set(r.landed)
        self.last_source = idx
        text = f"{p.token} **{clean(p.name)}** sowed pit **{k}** ({r.stones} gem{'s' if r.stones != 1 else ''})"
        if r.extra:
            text += " — last gem in the store: **extra turn!** ✨"
        elif r.captured:
            text += f" — **CAPTURE!** +{r.captured} gems 💥"
        self.note(text)
        if sweep_if_over(self.pits):
            self.note("🧹 One side is empty — the remaining gems are banked.")
            return True
        if not r.extra:
            self.turn = 1 - self.turn
            self.turn_serial += 1
        return False

    async def on_turn_timeout(self, token: int) -> None:
        async with self.lock:
            if self.phase != "playing" or token != self.token:
                return
            p = self.current
            assert p is not None
            p.idle += 1
            if p.idle >= IDLE_STRIKES:
                other = self.players[1 - p.side]
                self.note(f"💤 {p.token} **{clean(p.name)}** was away too long and forfeits.")
                self.forfeit = True
                await self.finish(winner=other)
                return
            self.note(f"⏰ {p.token} **{clean(p.name)}** ran out of time (strike {p.idle}/{IDLE_STRIKES}) "
                      "— playing automatically.")
            ended = self.play(p, auto_choice(self.pits, p.side, self.rng))
            if ended:
                await self.finish(None)
            else:
                await self.push(None)

    # ------------------------------ resigning ----------------------------
    async def on_resign_ask(self, interaction: discord.Interaction) -> None:
        if self.find(interaction.user.id) is None or self.phase != "playing":
            await deny(interaction, "That game is already over.")
            return
        e = discord.Embed(title="🏳️ Resign?", color=0xE74C3C,
                          description="Really give up this game? Your opponent wins.")
        await interaction.response.edit_message(embed=e, view=ResignView(self))

    async def on_resign_back(self, interaction: discord.Interaction) -> None:
        await self.update_panel(interaction)

    async def on_resign_yes(self, interaction: discord.Interaction) -> None:
        async with self.lock:
            p = self.find(interaction.user.id)
            if p is None or self.phase != "playing":
                await deny(interaction, "That game is already over.")
                return
            self.note(f"🏳️ {p.token} **{clean(p.name)}** resigned.")
            await self.finish(winner=self.players[1 - p.side], resigned=True)
            await self.update_panel(interaction)

    # ------------------------------ game end -----------------------------
    async def finish(self, interaction: Optional[discord.Interaction] = None, *,
                     winner: Optional[Player] = None, resigned: bool = False) -> None:
        """End the game. Never takes self.lock (callers already hold it)."""
        self.phase = "over"
        rated = not self.forfeit
        a, b = self.score(0), self.score(1)
        if winner is None:                                  # normal ending: compare stores
            if a == b:
                self.result_text = f"🤝 **Draw!** {a} gems each."
                ranking = [[self.players[0].user_id, self.players[1].user_id]]
            else:
                winner = self.players[0] if a > b else self.players[1]
                ranking = None
        else:
            ranking = None
            if resigned:
                self.result_text = f"🏆 {winner.token} <@{winner.user_id}> wins — the other player resigned."
            else:
                self.result_text = f"🏆 {winner.token} <@{winner.user_id}> wins by forfeit. (Unrated)"
        if winner is not None and not self.result_text:
            hi, lo = max(a, b), min(a, b)
            self.result_text = (f"🏆 {winner.token} <@{winner.user_id}> wins **{hi} – {lo}**!")
        if winner is not None and ranking is None:
            loser = self.players[1 - winner.side]
            ranking = [[winner.user_id], [loser.user_id]]
        try:
            if rated and ranking:
                changes = await self.console.record_match(
                    self.launch.guild_id, self.launch.channel_id, GAME_KEY, ranking,
                    pro=self.launch.pro)
                if changes and self.launch.pro:
                    self.elo_line = "\n📈 **ELO:** " + " · ".join(
                        f"<@{uid}> {old:.0f} → {new:.0f}" for uid, (old, new) in changes.items())
        except Exception:
            log.exception("Could not record the Gem Pits result")
        finally:
            self.release()
        await self.push(interaction)


# ===========================================================================
# Views
# ===========================================================================
class LobbyView(GameView):
    def __init__(self, game: GemPitsGame, token: int):
        super().__init__(timeout=LOBBY_TIMEOUT)
        self.game = game
        self.token = token
        self.add_item(ActionButton(lambda i: game.on_join(i, token), label="Join", emoji="➕",
                                   style=discord.ButtonStyle.success))
        self.add_item(ActionButton(lambda i: game.on_cancel(i, token), label="Cancel", emoji="✖️",
                                   style=discord.ButtonStyle.danger))

    async def on_timeout(self) -> None:
        await self.game.on_lobby_timeout(self.token)


class PlayView(GameView):
    """The board message's ONLY control: the same [My Move] button for everybody."""

    def __init__(self, game: GemPitsGame, token: int):
        super().__init__(timeout=TURN_TIMEOUT)
        self.game = game
        self.token = token
        self.add_item(ActionButton(game.open_panel, label="My Move", emoji=game.theme["gem"],
                                   style=discord.ButtonStyle.primary))

    async def on_timeout(self) -> None:
        await self.game.on_turn_timeout(self.token)


class PitSelect(discord.ui.Select):
    def __init__(self, game: GemPitsGame, token: int, options: list[discord.SelectOption]):
        super().__init__(placeholder="Choose a pit to sow…", options=options)
        self.game = game
        self.token = token

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.game.on_pick(interaction, self.token, int(self.values[0]))


class PanelView(GameView):
    """Private panel: the move menu (only on your turn) and Resign."""

    def __init__(self, game: GemPitsGame, token: int, options: Optional[list[discord.SelectOption]]):
        super().__init__(timeout=PANEL_TIMEOUT)
        if options:
            self.add_item(PitSelect(game, token, options))
        self.add_item(ActionButton(game.on_resign_ask, label="Resign", emoji="🏳️",
                                   style=discord.ButtonStyle.secondary, row=1))


class ResignView(GameView):
    def __init__(self, game: GemPitsGame):
        super().__init__(timeout=120)
        self.add_item(ActionButton(game.on_resign_yes, label="Yes, resign", emoji="🏳️",
                                   style=discord.ButtonStyle.danger))
        self.add_item(ActionButton(game.on_resign_back, label="Back", emoji="↩️",
                                   style=discord.ButtonStyle.secondary))


# ===========================================================================
# Cartridge entry point (see the CARTRIDGE CONTRACT at the top of main.py)
# ===========================================================================
async def start(interaction: discord.Interaction, console: Any, launch: Any,
                **_: Any) -> bool:
    channel = interaction.channel
    if channel is None:
        await console.reply(interaction, content="💎 Gem Pits needs a server channel.")
        return False
    game = GemPitsGame(console, launch, channel, interaction.user)
    if not await game.open():
        await console.reply(
            interaction,
            content="⚠️ I couldn't post in this channel. I need **Send Messages** and "
                    "**Embed Links** here.")
        return False
    await console.reply(interaction, content="💎 Lobby posted! Waiting for an opponent to join…")
    return True
