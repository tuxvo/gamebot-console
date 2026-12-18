"""
🐍 SNAKES & LADDERS cartridge — games/snakes.py
=============================================================================
2–4 players race across a 10×10 emoji board to square 100. The whole game
lives in ONE public message that is edited in place:

    Lobby   ->  [➕ Join] [➖ Leave] [▶️ Start Game] [✖️ Cancel]
    Playing ->  a single [🎲 Roll Dice] button
    Over    ->  final board, no buttons

RULES (all deterministic Python + honest dice)
  * Roll one die and move that many squares. Squares numbered 1-100 zig-zag
    like a real board: 1→10 left-to-right, 11→20 right-to-left, and so on.
  * 🪜 Land on the bottom of a ladder and climb. 🐍 Land on a snake's head
    and slide down.
  * You must land EXACTLY on 100. A roll that would overshoot is wasted.
  * Roll a 6 and you roll again — but three 6s in a row forfeit that turn.

STALE-UI-PROOF
  Every state change swaps in a brand-new View stamped with a fresh token and
  stops the old one. A tap from an out-of-date view is rejected, and the Roll
  button is checked against the real turn order under a lock, so a double-tap
  can never roll twice.

IDLE PLAYERS
  Each turn has a 2-minute clock. If the player doesn't roll, the console rolls
  for them. Three missed turns in a row removes a player; if only one player is
  left they win by forfeit (forfeit wins are never rated).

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

log = logging.getLogger("gamebot.snakes")

GAME_KEY = "snakes"
GAME_NAME = "Snakes & Ladders"

MIN_PLAYERS = 2
MAX_PLAYERS = 4
BOARD_END = 100
MAX_SIXES = 3                   # the 3rd six in a row forfeits the turn
LOBBY_TIMEOUT = 10 * 60         # an unstarted lobby closes after 10 minutes
TURN_TIMEOUT = 120              # seconds a player gets to press Roll
IDLE_STRIKES = 3                # missed turns in a row before a player is removed
LOG_LINES = 6                   # how many recent events the board shows

# Player tokens are animals so they stay visible on every theme's tiles.
TOKENS = ("🦊", "🐼", "🐸", "🐙")

# Classic board layout. Keys are the square you land on, values where you end up.
LADDERS: dict[int, int] = {1: 38, 4: 14, 9: 31, 21: 42, 28: 84, 36: 44, 51: 67, 71: 91, 80: 100}
SNAKES: dict[int, int] = {16: 6, 47: 26, 49: 11, 56: 53, 62: 19, 64: 60, 87: 24, 93: 73, 95: 75, 98: 78}

# Same tile pairs as the Emoji Chess themes, so every cartridge matches the skin.
THEMES: dict[str, dict[str, Any]] = {
    "classic": {"tiles": ("⬜", "⬛"), "color": 0xF1C40F, "label": "Classic Retro"},
    "neon": {"tiles": ("🟦", "🟪"), "color": 0x00E5FF, "label": "Neon Cyber"},
    "midnight": {"tiles": ("🟫", "⬛"), "color": 0x273248, "label": "Midnight Dark"},
}


def get_theme(key: str) -> dict[str, Any]:
    return THEMES.get(key, THEMES["classic"])


# ===========================================================================
# Board geometry
# ===========================================================================
def square_at(row: int, col: int) -> int:
    """Square number at (row, col). Row 0 is the BOTTOM row, col 0 the left edge."""
    base = row * 10
    return base + col + 1 if row % 2 == 0 else base + (9 - col) + 1


def ladder_legend() -> str:
    return " · ".join(f"{a}→{b}" for a, b in sorted(LADDERS.items()))


def snake_legend() -> str:
    return " · ".join(f"{a}→{b}" for a, b in sorted(SNAKES.items()))


# ===========================================================================
# Small UI helpers
# ===========================================================================
async def deny(interaction: discord.Interaction, text: str) -> None:
    """Private one-liner, whether or not the interaction was already answered."""
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except discord.HTTPException:
        pass


class GameView(discord.ui.View):
    """Base view: logs errors and tells the player instead of failing silently."""

    async def on_error(self, interaction: discord.Interaction, error: Exception,
                       item: discord.ui.Item[Any]) -> None:
        log.exception("Snakes view error", exc_info=error)
        await deny(interaction, "⚠️ Something went wrong — please try that again.")


class ActionButton(discord.ui.Button):
    """A button that just awaits `action(interaction)`."""

    def __init__(self, action: Callable[[discord.Interaction], Awaitable[None]], **kwargs: Any):
        super().__init__(**kwargs)
        self._action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._action(interaction)


@dataclass
class Player:
    user_id: int
    name: str
    token: str
    pos: int = 0            # 0 = still off the board
    idle: int = 0           # consecutive turns the player let the clock run out


def clean(name: str) -> str:
    return discord.utils.escape_markdown(name)


# ===========================================================================
# The game session
# ===========================================================================
class SnakesGame:
    def __init__(self, console: Any, launch: Any, channel: Any, host: Any):
        self.console = console
        self.launch = launch
        self.channel = channel
        self.host_id: int = host.id
        self.theme = get_theme(launch.theme)

        self.players: list[Player] = [Player(host.id, host.display_name, TOKENS[0])]
        self.all_players: list[Player] = []        # everyone who started the game
        self.phase = "lobby"                       # lobby | playing | over
        self.message: Optional[discord.Message] = None
        self.view: Optional[discord.ui.View] = None
        self.token = 0                             # bumps on every state change
        self.lock = asyncio.Lock()                 # serialises every state change
        self.turn = 0
        self.sixes = 0
        self.log: deque[str] = deque(maxlen=LOG_LINES)
        self.result_text = ""
        self.elo_line = ""
        self.rng = random.Random()

    # ------------------------------ seats --------------------------------
    @property
    def current(self) -> Optional[Player]:
        if self.phase != "playing" or not self.players:
            return None
        return self.players[self.turn % len(self.players)]

    def find(self, user_id: int) -> Optional[Player]:
        return next((p for p in self.players if p.user_id == user_id), None)

    def free_token(self) -> str:
        used = {p.token for p in self.players}
        return next(t for t in TOKENS if t not in used)

    def note(self, line: str) -> None:
        self.log.append(line)

    def release(self) -> None:
        self.console.release(self.launch.channel_id, self.launch.game_id)

    # ------------------------------ rendering ----------------------------
    def render_board(self) -> str:
        tiles = self.theme["tiles"]
        occupied: dict[int, list[Player]] = {}
        for p in self.players:
            if p.pos > 0:
                occupied.setdefault(p.pos, []).append(p)
        current = self.current
        lines = []
        for row in range(9, -1, -1):
            cells = []
            for col in range(10):
                sq = square_at(row, col)
                here = occupied.get(sq)
                if here:
                    shown = next((p for p in here if p is current), here[0])
                    cells.append(shown.token)
                elif sq == BOARD_END:
                    cells.append("🏆")
                elif sq in SNAKES:
                    cells.append("🐍")
                elif sq in LADDERS:
                    cells.append("🪜")
                else:
                    cells.append(tiles[(row + col) % 2])
            lines.append(f"`{square_at(row, 0):>3}` " + "".join(cells))
        return "\n".join(lines)

    def players_text(self) -> str:
        current = self.current
        lines = []
        for p in self.players:
            where = f"square **{p.pos}**" if p.pos > 0 else "🏁 start"
            pointer = "👉" if p is current else "▫️"
            lines.append(f"{pointer} {p.token} <@{p.user_id}> — {where}")
        return "\n".join(lines) if lines else "—"

    def embed(self) -> discord.Embed:
        e = discord.Embed(title=f"🐍 {GAME_NAME}", color=self.theme["color"])
        footer = f"Theme: {self.theme['label']}"
        if self.phase == "lobby":
            e.description = (
                f"<@{self.host_id}> opened a game — **{MIN_PLAYERS}–{MAX_PLAYERS} players**.\n\n"
                "🎲 Roll the die and race to square **100**.\n"
                "🪜 Ladders lift you up · 🐍 snakes drag you down.\n"
                "🎯 You must land **exactly** on 100.\n"
                "6️⃣ Roll a 6 to roll again (three 6s in a row forfeit the turn).\n\n"
                "Tap **Join** to take a seat. The host taps **Start Game** when everyone is in.")
            roster = "\n".join(
                f"{p.token} <@{p.user_id}>{' · host' if p.user_id == self.host_id else ''}"
                for p in self.players)
            e.add_field(name=f"Players ({len(self.players)}/{MAX_PLAYERS})", value=roster,
                        inline=False)
            footer += f" · lobby closes after {LOBBY_TIMEOUT // 60} minutes"
        else:
            if self.phase == "over":
                e.title = f"🏁 {GAME_NAME} — Game over"
                e.description = f"{self.render_board()}\n\n{self.result_text}{self.elo_line}"
            else:
                e.description = self.render_board()
            e.add_field(name="Players", value=self.players_text(), inline=False)
            if self.phase == "playing":
                cur = self.current
                extra = " — **bonus roll!**" if self.sixes else ""
                e.add_field(name="🎯 Turn",
                            value=f"{cur.token} <@{cur.user_id}>{extra} — tap **🎲 Roll Dice**",
                            inline=False)
            e.add_field(name="Last moves", value="\n".join(self.log) or "—", inline=False)
            e.add_field(name="🪜 Ladders", value=ladder_legend(), inline=False)
            e.add_field(name="🐍 Snakes", value=snake_legend(), inline=False)
            footer += " · left number = first square of each row (rows zig-zag)"
        if self.launch.pro:
            footer += " · ⭐ Pro"
        e.set_footer(text=footer)
        return e

    # ------------------------------ messaging ----------------------------
    async def open(self) -> bool:
        """Post the lobby. Returns False when the channel can't be written to."""
        self.view = LobbyView(self, self.token)
        try:
            self.message = await self.channel.send(embed=self.embed(), view=self.view)
        except discord.HTTPException:
            log.exception("Could not post the Snakes & Ladders lobby")
            return False
        return True

    async def push(self, interaction: Optional[discord.Interaction] = None) -> None:
        """Re-render the one game message. Always swaps in a fresh, token-stamped
        view and stops the old one. `interaction` (if given and unanswered) is
        used to edit, which never expires; otherwise the message is edited
        directly with the bot token."""
        self.token += 1
        old, self.view = self.view, None
        if self.phase == "lobby":
            self.view = LobbyView(self, self.token)
        elif self.phase == "playing":
            self.view = RollView(self, self.token)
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
            log.warning("Could not edit the Snakes & Ladders message", exc_info=True)

    def gone(self) -> None:
        """The game message was deleted — wind the game down quietly."""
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
                await deny(interaction, "You're already seated — wait for the host to start!")
                return
            if len(self.players) >= MAX_PLAYERS:
                await deny(interaction, "🚫 The lobby is full.")
                return
            self.players.append(Player(user.id, user.display_name, self.free_token()))
            await self.push(interaction)

    async def on_leave(self, interaction: discord.Interaction, token: int) -> None:
        async with self.lock:
            if self.phase != "lobby" or token != self.token:
                await deny(interaction, "⌛ That lobby button is out of date.")
                return
            uid = interaction.user.id
            if uid == self.host_id:
                await deny(interaction, "You're the host — tap **Cancel** to close the lobby.")
                return
            player = self.find(uid)
            if player is None:
                await deny(interaction, "You're not in this lobby.")
                return
            self.players.remove(player)
            await self.push(interaction)

    async def on_start(self, interaction: discord.Interaction, token: int) -> None:
        async with self.lock:
            if self.phase != "lobby" or token != self.token:
                await deny(interaction, "⌛ That lobby button is out of date.")
                return
            if interaction.user.id != self.host_id:
                await deny(interaction, "Only the host can start the game.")
                return
            if len(self.players) < MIN_PLAYERS:
                await deny(interaction, f"You need at least {MIN_PLAYERS} players to start.")
                return
            self.rng.shuffle(self.players)            # random turn order
            self.all_players = list(self.players)
            self.phase = "playing"
            self.turn = 0
            self.sixes = 0
            order = " → ".join(f"{p.token} {clean(p.name)}" for p in self.players)
            self.note(f"🎬 Game on! Turn order: {order}")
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
            self.result_text = "⌛ This lobby expired — the game never started."
            self.release()
            await self.push(None)

    # ------------------------------ turns --------------------------------
    def advance(self) -> None:
        self.turn = (self.turn + 1) % len(self.players)
        self.sixes = 0

    def take_turn(self, auto: bool = False) -> bool:
        """Roll for the current player and apply the result. Returns True when
        that player has just reached square 100."""
        p = self.current
        assert p is not None
        roll = self.rng.randint(1, 6)
        who = f"{p.token} **{clean(p.name)}**"
        verb = "auto-rolled" if auto else "rolled"

        self.sixes = self.sixes + 1 if roll == 6 else 0
        if roll == 6 and self.sixes >= MAX_SIXES:
            self.note(f"🎲 {who} {verb} a **6** three times in a row — turn forfeited!")
            self.advance()
            return False

        start = p.pos
        target = start + roll
        if target > BOARD_END:
            self.note(f"🎲 {who} {verb} **{roll}** — needs exactly "
                      f"{BOARD_END - start} to finish, so stays on {start}.")
        else:
            line = f"🎲 {who} {verb} **{roll}** → square {target}"
            p.pos = target
            if target in LADDERS:
                p.pos = LADDERS[target]
                line += f" · 🪜 climbs to **{p.pos}**!"
            elif target in SNAKES:
                p.pos = SNAKES[target]
                line += f" · 🐍 slides to **{p.pos}**!"
            self.note(line)
            if p.pos == BOARD_END:
                return True

        if roll == 6:
            self.note(f"✨ {who} rolled a 6 — roll again!")
        else:
            self.advance()
        return False

    async def on_roll(self, interaction: discord.Interaction, token: int) -> None:
        async with self.lock:
            if self.phase != "playing" or token != self.token:
                await deny(interaction, "⌛ That Roll button is out of date — use the newest board.")
                return
            current = self.current
            assert current is not None
            if interaction.user.id != current.user_id:
                if self.find(interaction.user.id) is None:
                    await deny(interaction, "🚫 You're not in this game.")
                else:
                    await deny(interaction, f"⏳ Not your turn — waiting on {clean(current.name)}.")
                return
            current.idle = 0
            if self.take_turn(auto=False):
                await self.finish(interaction, current)
            else:
                await self.push(interaction)

    async def on_turn_timeout(self, token: int) -> None:
        """The current player let the clock run out."""
        async with self.lock:
            if self.phase != "playing" or token != self.token:
                return
            p = self.current
            assert p is not None
            p.idle += 1
            if p.idle >= IDLE_STRIKES:
                gone = self.players.pop(self.turn % len(self.players))
                self.note(f"💤 {gone.token} **{clean(gone.name)}** was away too long and left the game.")
                self.sixes = 0
                if len(self.players) == 1:
                    await self.finish(None, self.players[0], rated=False,
                                      reason="all the other players left")
                    return
                self.turn %= len(self.players)
                await self.push(None)
                return
            self.note(f"⏰ {p.token} **{clean(p.name)}** ran out of time "
                      f"(strike {p.idle}/{IDLE_STRIKES}) — rolling automatically.")
            if self.take_turn(auto=True):
                await self.finish(None, p)
            else:
                await self.push(None)

    # ------------------------------ game end -----------------------------
    async def finish(self, interaction: Optional[discord.Interaction], winner: Player, *,
                     rated: bool = True, reason: str = "") -> None:
        """End the game. Never takes self.lock (callers already hold it)."""
        self.phase = "over"
        if rated:
            self.result_text = (f"🏆 {winner.token} <@{winner.user_id}> reached square "
                                f"**{BOARD_END}** and **wins**!")
        else:
            self.result_text = (f"🏆 {winner.token} <@{winner.user_id}> wins by forfeit — "
                                f"{reason}. (Unrated)")
        try:
            others = [p.user_id for p in self.all_players if p.user_id != winner.user_id]
            if rated and others:
                ranking = [[winner.user_id], others]
                changes = await self.console.record_match(
                    self.launch.guild_id, self.launch.channel_id, GAME_KEY, ranking,
                    pro=self.launch.pro)
                if changes and self.launch.pro:
                    self.elo_line = "\n📈 **ELO:** " + " · ".join(
                        f"<@{uid}> {old:.0f} → {new:.0f}" for uid, (old, new) in changes.items())
        except Exception:
            log.exception("Could not record the Snakes & Ladders result")
        finally:
            self.release()
        await self.push(interaction)


# ===========================================================================
# Views
# ===========================================================================
class LobbyView(GameView):
    def __init__(self, game: SnakesGame, token: int):
        super().__init__(timeout=LOBBY_TIMEOUT)
        self.game = game
        self.token = token
        count = len(game.players)
        self.add_item(ActionButton(lambda i: game.on_join(i, token), label="Join", emoji="➕",
                                   style=discord.ButtonStyle.success,
                                   disabled=count >= MAX_PLAYERS, row=0))
        self.add_item(ActionButton(lambda i: game.on_leave(i, token), label="Leave", emoji="➖",
                                   style=discord.ButtonStyle.secondary, row=0))
        self.add_item(ActionButton(lambda i: game.on_start(i, token), label="Start Game",
                                   emoji="▶️", style=discord.ButtonStyle.primary,
                                   disabled=count < MIN_PLAYERS, row=0))
        self.add_item(ActionButton(lambda i: game.on_cancel(i, token), label="Cancel", emoji="✖️",
                                   style=discord.ButtonStyle.danger, row=0))

    async def on_timeout(self) -> None:
        await self.game.on_lobby_timeout(self.token)


class RollView(GameView):
    """The one and only in-game control: a single Roll Dice button."""

    def __init__(self, game: SnakesGame, token: int):
        super().__init__(timeout=TURN_TIMEOUT)
        self.game = game
        self.token = token
        self.add_item(ActionButton(lambda i: game.on_roll(i, token), label="Roll Dice",
                                   emoji="🎲", style=discord.ButtonStyle.primary))

    async def on_timeout(self) -> None:
        await self.game.on_turn_timeout(self.token)


# ===========================================================================
# Cartridge entry point (see the CARTRIDGE CONTRACT at the top of main.py)
# ===========================================================================
async def start(interaction: discord.Interaction, console: Any, launch: Any,
                **_: Any) -> bool:
    channel = interaction.channel
    if channel is None:
        await console.reply(interaction, content="🐍 Snakes & Ladders needs a server channel.")
        return False
    game = SnakesGame(console, launch, channel, interaction.user)
    if not await game.open():
        await console.reply(
            interaction,
            content="⚠️ I couldn't post in this channel. I need **Send Messages** and "
                    "**Embed Links** here.")
        return False
    await console.reply(interaction, content="🐍 Lobby posted! Waiting for players to join…")
    return True
