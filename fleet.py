"""
🚢 FLEET COMMAND cartridge — games/fleet.py              (free)
=============================================================================
A two-player naval hide-and-seek game on a 10×10 grid. Hide your fleet, hunt
your opponent's, and sink every ship before they sink yours.

THE FLEET  (each admiral secretly places 5 ships, straight lines, no overlap)
  🟥 Carrier 5    🟧 Battleship 4    🟨 Cruiser 3    🟩 Submarine 3    ⬜ Destroyer 2

PRIVACY — you only ever see YOUR OWN fleet
  The board message in the channel never shows ships. It has one button,
  [🎯 My Fleet], the same for both players, that opens a PRIVATE panel (only you
  can see it) with two grids:
      🛡️ Your fleet      your ships and where the enemy has shot at them
      🎯 Enemy waters    where YOU have fired and what happened
  Only hits, misses and sunk ships are ever made public — never positions.

DEPLOYING  (both players at once)
  Tap [🛠️ Deploy Fleet]. You start with a random fleet. Tap 🎲 Randomize for another,
  or ✏️ Place Ship to move one ship (a small pop-up asks: which ship, its first
  square like B3, and H = across / V = down). Tap ✅ Ready when you like it.
  The battle starts when both admirals are ready.

FIRING  (no typing)
  On your turn, open [🎯 My Fleet]. Choose a row (A–J) and a column (1–10) from the
  two menus — a 🎯 shows where you're aiming — then tap 🔥 Fire!. The result goes
  on the board message: 💥 hit, ⚪ miss, or 🔥 SUNK (with the ship's name).
  Turns always alternate. When it isn't your turn the panel just says you're waiting,
  so the firing controls are never in front of the wrong player.

WINNING  Sink all 5 enemy ships first. At the end both fleets are revealed.

IDLE PLAYERS
  Deploying: a game where someone never gets ready is cancelled after 10 minutes.
  Battle: 5-minute turn clock; the console then fires a sensible shot for the idle
  player. Three missed turns in a row forfeits (a forfeit is never rated).

CARTRIDGE CONTRACT: see the docstring at the top of main.py.
=============================================================================
"""
from __future__ import annotations

import asyncio
import logging
import random
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

import discord

log = logging.getLogger("gamebot.fleet")

GAME_KEY = "fleet"
GAME_NAME = "Fleet Command"

SIZE = 10
LOBBY_TIMEOUT = 10 * 60
DEPLOY_TIMEOUT = 10 * 60
TURN_TIMEOUT = 5 * 60
PANEL_TIMEOUT = 15 * 60
IDLE_STRIKES = 3
LOG_LINES = 4
TOKENS = ("🦊", "🐼")

Cell = tuple[int, int]


@dataclass(frozen=True)
class ShipType:
    key: str
    name: str
    size: int
    emoji: str
    letter: str


SHIPS: tuple[ShipType, ...] = (
    ShipType("carrier", "Carrier", 5, "🟥", "C"),
    ShipType("battleship", "Battleship", 4, "🟧", "B"),
    ShipType("cruiser", "Cruiser", 3, "🟨", "R"),
    ShipType("submarine", "Submarine", 3, "🟩", "S"),
    ShipType("destroyer", "Destroyer", 2, "⬜", "D"),
)
SHIP_BY_KEY = {s.key: s for s in SHIPS}
KEYCAPS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]

THEMES: dict[str, dict[str, Any]] = {
    "classic": {"label": "Classic Retro", "color": 0xF1C40F, "water": "🟦", "fog": "⬛"},
    "neon": {"label": "Neon Cyber", "color": 0x00E5FF, "water": "🟪", "fog": "⬛"},
    "midnight": {"label": "Midnight Dark", "color": 0x273248, "water": "⬛", "fog": "🟫"},
}


def get_theme(key: str) -> dict[str, Any]:
    return THEMES.get(key, THEMES["classic"])


# ===========================================================================
# Pure game engine (no Discord in here — fully unit-testable)
# ===========================================================================
Fleet = dict[str, list[Cell]]


def coord(cell: Cell) -> str:
    """(row, col) -> 'B7' (row letter, column number)."""
    return f"{chr(ord('A') + cell[0])}{cell[1] + 1}"


def parse_cell(text: str) -> Cell:
    """'B7' / 'b 7' / '7B' -> (row, col). Raises ValueError with a friendly message."""
    t = text.strip().upper().replace(" ", "")
    letter = digits = ""
    if t[:1].isalpha():
        letter, digits = t[:1], t[1:]
    elif t[-1:].isalpha():
        letter, digits = t[-1:], t[:-1]
    if not (letter and digits.isdigit() and "A" <= letter <= "J" and 1 <= int(digits) <= SIZE):
        raise ValueError("I couldn't read that square — use a row letter A–J and a column "
                         "number 1–10, like **B7**.")
    return ord(letter) - ord("A"), int(digits) - 1


def ship_cells(start: Cell, size: int, horizontal: bool) -> Optional[list[Cell]]:
    """The squares a ship would cover, or None if it would leave the grid."""
    r, c = start
    cells = [(r, c + i) if horizontal else (r + i, c) for i in range(size)]
    if any(not (0 <= a < SIZE and 0 <= b < SIZE) for a, b in cells):
        return None
    return cells


def ship_at(fleet: Fleet, cell: Cell) -> Optional[str]:
    for key, cells in fleet.items():
        if cell in cells:
            return key
    return None


def valid_fleet(fleet: Fleet) -> bool:
    if set(fleet) != set(SHIP_BY_KEY):
        return False
    seen: set[Cell] = set()
    for key, cells in fleet.items():
        size = SHIP_BY_KEY[key].size
        if len(cells) != size or any(not (0 <= r < SIZE and 0 <= c < SIZE) for r, c in cells):
            return False
        rows, cols = {r for r, _ in cells}, {c for _, c in cells}
        if not (len(rows) == 1 or len(cols) == 1):
            return False
        if len(cells) > 1:
            axis = sorted(cols) if len(rows) == 1 else sorted(rows)
            if axis != list(range(axis[0], axis[0] + size)):
                return False
        if seen & set(cells):
            return False
        seen |= set(cells)
    return True


def random_fleet(rng: random.Random) -> Fleet:
    fleet: Fleet = {}
    taken: set[Cell] = set()
    for ship in SHIPS:
        while True:
            horizontal = rng.random() < 0.5
            start = (rng.randrange(SIZE), rng.randrange(SIZE))
            cells = ship_cells(start, ship.size, horizontal)
            if cells is not None and not taken & set(cells):
                fleet[ship.key] = cells
                taken |= set(cells)
                break
    return fleet


def place_ship(fleet: Fleet, key: str, start: Cell, horizontal: bool) -> tuple[Optional[Fleet], str]:
    """Move one ship. Returns (new fleet, '') or (None, reason)."""
    ship = SHIP_BY_KEY[key]
    cells = ship_cells(start, ship.size, horizontal)
    if cells is None:
        return None, f"A {ship.name} ({ship.size} squares) doesn't fit there — it would leave the grid."
    others = {c for k, cs in fleet.items() if k != key for c in cs}
    clash = others & set(cells)
    if clash:
        return None, f"That would overlap another ship at **{coord(sorted(clash)[0])}**."
    new = {k: list(v) for k, v in fleet.items()}
    new[key] = cells
    return new, ""


def parse_ship(text: str) -> Optional[str]:
    t = text.strip().lower()
    if not t:
        return None
    for s in SHIPS:
        if t == s.letter.lower() or s.name.lower().startswith(t) or t.startswith(s.name.lower()):
            return s.key
    return None


def is_sunk(fleet: Fleet, shots: dict[Cell, str], key: str) -> bool:
    return all(shots.get(c) == "hit" for c in fleet[key])


def afloat(fleet: Fleet, shots: dict[Cell, str]) -> list[str]:
    return [s.key for s in SHIPS if not is_sunk(fleet, shots, s.key)]


def auto_target(shots: dict[Cell, str], foe_fleet: Fleet, rng: random.Random) -> Cell:
    """A rule-based shot for idle players: finish wounded ships first, else a checkerboard."""
    hunt: list[Cell] = []
    for (r, c), res in shots.items():
        if res != "hit":
            continue
        key = ship_at(foe_fleet, (r, c))
        if key is None or is_sunk(foe_fleet, shots, key):
            continue
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            n = (r + dr, c + dc)
            if 0 <= n[0] < SIZE and 0 <= n[1] < SIZE and n not in shots:
                hunt.append(n)
    if hunt:
        return rng.choice(hunt)
    free = [(r, c) for r in range(SIZE) for c in range(SIZE) if (r, c) not in shots]
    parity = [x for x in free if (x[0] + x[1]) % 2 == 0]
    return rng.choice(parity or free)


# ----------------------------- rendering ------------------------------------
def row_label(r: int) -> str:
    return chr(0x1F1E6 + r)                    # regional-indicator letter A..J


def grid_text(cell_fn: Callable[[int, int], str]) -> str:
    lines = ["🔸" + "".join(KEYCAPS)]
    for r in range(SIZE):
        lines.append(row_label(r) + "".join(cell_fn(r, c) for c in range(SIZE)))
    return "\n".join(lines)


LEGEND = ("🟥Carrier 5 · 🟧Battleship 4 · 🟨Cruiser 3 · 🟩Sub 3 · ⬜Destroyer 2\n"
          "💥 hit · ⚪ miss · 🔥 sunk · 🎯 aim")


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
        log.exception("Fleet Command view error", exc_info=error)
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
    ships: Fleet = field(default_factory=dict)
    ready: bool = False
    shots: dict[Cell, str] = field(default_factory=dict)     # shots I have FIRED
    idle: int = 0


Aim = tuple[Optional[int], Optional[int]]


# ===========================================================================
# The game session
# ===========================================================================
class FleetGame:
    def __init__(self, console: Any, launch: Any, channel: Any, host: Any):
        self.console = console
        self.launch = launch
        self.channel = channel
        self.host_id: int = host.id
        self.theme = get_theme(launch.theme)
        self.players: list[Player] = [Player(host.id, host.display_name, TOKENS[0])]
        self.phase = "lobby"                       # lobby | deploy | battle | over
        self.message: Optional[discord.Message] = None
        self.view: Optional[discord.ui.View] = None
        self.token = 0
        self.lock = asyncio.Lock()
        self.rng = random.Random()
        self.turn = 0
        self.turn_serial = 0
        self.log_serial = 0
        self.log: deque[str] = deque(maxlen=LOG_LINES)
        self.result_text = ""
        self.elo_line = ""
        self.forfeit = False

    # ------------------------------ helpers ------------------------------
    @property
    def current(self) -> Optional[Player]:
        return self.players[self.turn] if self.phase == "battle" else None

    def find(self, user_id: int) -> Optional[Player]:
        return next((p for p in self.players if p.user_id == user_id), None)

    def foe_of(self, p: Player) -> Player:
        return self.players[1 - self.players.index(p)]

    def note(self, line: str) -> None:
        """Only the most recent TURN is ever shown: the log clears itself the first time
        something is recorded after the turn has changed hands."""
        if self.log_serial != self.turn_serial:
            self.log.clear()
            self.log_serial = self.turn_serial
        self.log.append(line)

    def release(self) -> None:
        self.console.release(self.launch.channel_id, self.launch.game_id)

    # ------------------------------ rendering ----------------------------
    def own_grid(self, me: Player) -> str:
        foe = self.foe_of(me)
        water = self.theme["water"]

        def cell(r: int, c: int) -> str:
            key = ship_at(me.ships, (r, c))
            shot = foe.shots.get((r, c))
            if key:
                if shot == "hit":
                    return "🔥" if is_sunk(me.ships, foe.shots, key) else "💥"
                return SHIP_BY_KEY[key].emoji
            return "⚪" if shot == "miss" else water
        return grid_text(cell)

    def track_grid(self, me: Player, aim: Aim = (None, None)) -> str:
        foe = self.foe_of(me)
        fog = self.theme["fog"]
        aim_cell = (aim[0], aim[1]) if aim[0] is not None and aim[1] is not None else None

        def cell(r: int, c: int) -> str:
            shot = me.shots.get((r, c))
            if shot == "hit":
                key = ship_at(foe.ships, (r, c))
                return "🔥" if key and is_sunk(foe.ships, me.shots, key) else "💥"
            if shot == "miss":
                return "⚪"
            return "🎯" if aim_cell == (r, c) else fog
        return grid_text(cell)

    def final_grid(self, p: Player) -> str:
        """A fleet with every shot taken — shown publicly once the game is over."""
        return self.own_grid(p)

    def fleet_line(self, p: Player) -> str:
        foe = self.foe_of(p)
        alive = set(afloat(p.ships, foe.shots)) if p.ships else set()
        icons = "".join(s.emoji if s.key in alive else "💀" for s in SHIPS)
        hits = sum(1 for v in p.shots.values() if v == "hit")
        return (f"{icons} **{len(alive)}/5** afloat · 🎯 {len(p.shots)} shots · "
                f"💥 {hits} hit{'s' if hits != 1 else ''}")

    def embed(self) -> discord.Embed:
        e = discord.Embed(title=f"🚢 {GAME_NAME}", color=self.theme["color"])
        footer = f"Theme: {self.theme['label']}"
        if self.phase == "over" and len(self.players) < 2:
            e.description = self.result_text
        elif self.phase == "lobby":
            e.description = (
                f"<@{self.host_id}> is looking for an opponent — **2 players**.\n\n"
                "🛠️ Each admiral secretly deploys a fleet of 5 ships.\n"
                "🎯 Take turns firing at the other player's grid.\n"
                "🔒 You only ever see **your own** fleet — your panel is private.\n"
                "🏆 Sink all 5 enemy ships first.\n\nTap **Join** to play.")
            e.add_field(name="Players (1/2)", value=f"{self.players[0].token} <@{self.host_id}> · host",
                        inline=False)
            footer += f" · lobby closes after {LOBBY_TIMEOUT // 60} minutes"
        elif self.phase == "deploy":
            e.description = ("🛠️ **Deployment!** Both admirals tap **Deploy Fleet** to place their ships in "
                             "private. The battle begins when both are ready.")
            for p in self.players:
                e.add_field(name=f"{p.token} {clean(p.name)}",
                            value="✅ Ready" if p.ready else "🛠️ Deploying…", inline=True)
            footer += f" · cancelled if not ready within {DEPLOY_TIMEOUT // 60} minutes"
        else:
            if self.phase == "over":
                e.title = f"🏁 {GAME_NAME} — Game over"
                reveal = "\n".join(f"**{p.token} {clean(p.name)}'s fleet**\n{self.final_grid(p)}"
                                   for p in self.players)
                e.description = f"{self.result_text}{self.elo_line}\n\n{reveal}\n{LEGEND}"
            else:
                e.description = ("⚔️ **Battle!** Tap **My Fleet** for your private panel. "
                                 "Positions are never shown here — only the results.")
            for p in self.players:
                e.add_field(name=f"{p.token} {clean(p.name)}", value=self.fleet_line(p), inline=False)
            cur = self.current
            if cur is not None:
                e.add_field(name="🎯 Turn", value=f"{cur.token} <@{cur.user_id}> — tap **🎯 My Fleet** to fire",
                            inline=False)
            e.add_field(name="Last turn", value="\n".join(self.log) or "—", inline=False)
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
            log.exception("Could not post the Fleet Command lobby")
            return False
        return True

    async def push(self, interaction: Optional[discord.Interaction] = None) -> None:
        """Redraw the public board message. Always installs a fresh, token-stamped view."""
        self.token += 1
        old, self.view = self.view, None
        if self.phase == "lobby":
            self.view = LobbyView(self, self.token)
        elif self.phase == "deploy":
            self.view = DeployView(self, self.token)
        elif self.phase == "battle":
            self.view = BattleView(self, self.token)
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
            log.warning("Could not edit the Fleet Command message", exc_info=True)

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
            self.players.append(Player(user.id, user.display_name, TOKENS[1]))
            for p in self.players:
                p.ships = random_fleet(self.rng)
                p.ready = False
                p.shots = {}
            self.phase = "deploy"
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

    async def on_deploy_timeout(self, token: int) -> None:
        async with self.lock:
            if self.phase != "deploy" or token != self.token:
                return
            self.phase = "over"
            self.result_text = "⌛ Cancelled — both admirals weren't ready in time. (Unrated)"
            self.release()
            await self.push(None)

    # ------------------------------ private panels -----------------------
    def panel_for(self, user_id: int, note: str = "",
                  aim: Aim = (None, None)) -> tuple[discord.Embed, Optional[discord.ui.View]]:
        """What this person should see in their private panel right now."""
        e = discord.Embed(color=self.theme["color"])
        me = self.find(user_id)
        extra = f"{note}\n\n" if note else ""
        if me is None or self.phase == "lobby":
            e.title = f"🚢 {GAME_NAME}"
            e.description = ("👀 You're spectating — only the two admirals have a private panel."
                             if me is None else "The game hasn't started yet.")
            return e, None
        if self.phase == "over":
            e.title = f"🏁 {GAME_NAME} — Game over"
            e.description = f"{extra}{self.result_text}"
            return e, None
        if self.phase == "deploy":
            e.title = "🛠️ Deploy your fleet"
            status = ("✅ **You're ready.** Waiting for your opponent… (tap **Change fleet** to adjust)"
                      if me.ready else "Not ready yet — adjust your fleet, then tap **Ready**.")
            e.description = (f"{extra}{status}\n\n**🛡️ Your fleet** (only you can see this)\n"
                             f"{self.own_grid(me)}\n{LEGEND}")
            return e, DeployPanel(self, me)
        foe = self.foe_of(me)
        cur = self.current
        assert cur is not None
        mine = cur is me
        if mine:
            e.title = "🎯 Your turn, Admiral"
            tip = "Pick a **row** and a **column**, then tap **🔥 Fire!**"
        else:
            e.title = f"⏳ Waiting for {clean(cur.name)}"
            tip = f"It's {cur.token} **{clean(cur.name)}**'s turn — your firing menu appears here when it's yours."
        e.description = (f"{extra}{tip}\n\n**🎯 Enemy waters** (your shots)\n{self.track_grid(me, aim)}\n\n"
                         f"**🛡️ Your fleet** (only you can see this)\n{self.own_grid(me)}\n{LEGEND}")
        e.add_field(name="You", value=self.fleet_line(me), inline=False)
        e.add_field(name=f"{foe.token} {clean(foe.name)}", value=self.fleet_line(foe), inline=False)
        return e, FirePanel(self, self.token, me, aim, mine)

    async def open_panel(self, interaction: discord.Interaction) -> None:
        """Public [My Fleet] / [Deploy Fleet] button: send this person their private panel."""
        embed, view = self.panel_for(interaction.user.id)
        kwargs: dict[str, Any] = {"embed": embed, "ephemeral": True}
        if view is not None:
            kwargs["view"] = view
        await interaction.response.send_message(**kwargs)

    async def update_panel(self, interaction: discord.Interaction, note: str = "",
                           aim: Aim = (None, None)) -> None:
        embed, view = self.panel_for(interaction.user.id, note, aim)
        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=view)
        else:
            await interaction.response.edit_message(embed=embed, view=view)

    # ------------------------------ deployment ---------------------------
    def _deploy_guard(self, interaction: discord.Interaction) -> Optional[Player]:
        p = self.find(interaction.user.id)
        return p if p is not None and self.phase == "deploy" else None

    async def on_randomize(self, interaction: discord.Interaction) -> None:
        async with self.lock:
            p = self._deploy_guard(interaction)
            if p is None:
                await self.update_panel(interaction, "⌛ Deployment is over — here's the latest.")
                return
            if p.ready:
                await self.update_panel(interaction, "You're ready — tap **Change fleet** first.")
                return
            p.ships = random_fleet(self.rng)
            await self.update_panel(interaction, "🎲 New random fleet!")

    async def on_place_open(self, interaction: discord.Interaction) -> None:
        p = self._deploy_guard(interaction)
        if p is None:
            await self.update_panel(interaction, "⌛ Deployment is over — here's the latest.")
            return
        if p.ready:
            await self.update_panel(interaction, "You're ready — tap **Change fleet** first.")
            return
        await interaction.response.send_modal(PlaceModal(self))

    async def submit_place(self, interaction: discord.Interaction, ship: str, start: str,
                           direction: str) -> None:
        async with self.lock:
            p = self._deploy_guard(interaction)
            if p is None or p.ready:
                await deny(interaction, "⌛ You can't move ships right now.")
                return
            key = parse_ship(ship)
            if key is None:
                await deny(interaction, "❌ Which ship? Use **C**arrier, **B**attleship, c**R**uiser, "
                                        "**S**ubmarine or **D**estroyer.")
                return
            try:
                cell = parse_cell(start)
            except ValueError as exc:
                await deny(interaction, f"❌ {exc}")
                return
            d = direction.strip().upper()[:1]
            if d not in ("H", "V", "A", "D", "R"):
                await deny(interaction, "❌ Direction must be **H** (across →) or **V** (down ↓).")
                return
            new, why = place_ship(p.ships, key, cell, d in ("H", "A", "R"))
            if new is None:
                await deny(interaction, f"❌ {why}")
                return
            p.ships = new
            await self.update_panel(interaction, f"✏️ Moved your **{SHIP_BY_KEY[key].name}** to {coord(cell)}.")

    async def on_ready(self, interaction: discord.Interaction) -> None:
        async with self.lock:
            p = self._deploy_guard(interaction)
            if p is None:
                await self.update_panel(interaction, "⌛ Deployment is over — here's the latest.")
                return
            if p.ready:                                    # "Change fleet"
                p.ready = False
                await self.push(None)
                await self.update_panel(interaction, "✏️ You can adjust your fleet again.")
                return
            if not valid_fleet(p.ships):
                await self.update_panel(interaction, "⚠️ Your fleet isn't valid — tap 🎲 Randomize.")
                return
            p.ready = True
            if all(q.ready for q in self.players):
                self.turn = self.rng.randint(0, 1)
                self.phase = "battle"
                first = self.players[self.turn]
                self.note(f"⚔️ Battle stations! {first.token} **{clean(first.name)}** fires first.")
                self.turn_serial = 1
                await self.push(None)
                await self.update_panel(interaction, "⚔️ Both fleets are ready — the battle has begun!")
                return
            await self.push(None)
            await self.update_panel(interaction)

    # ------------------------------ battle -------------------------------
    async def on_aim(self, interaction: discord.Interaction, token: int, kind: str, value: int,
                     aim: Aim) -> None:
        async with self.lock:
            me = self.find(interaction.user.id)
            if me is None or self.phase != "battle" or token != self.token or self.current is not me:
                await self.update_panel(interaction, "⌛ That menu was out of date — here's the latest.")
                return
            new_aim: Aim = (value, aim[1]) if kind == "row" else (aim[0], value)
            await self.update_panel(interaction, aim=new_aim)

    async def on_fire(self, interaction: discord.Interaction, token: int, aim: Aim) -> None:
        async with self.lock:
            me = self.find(interaction.user.id)
            if me is None:
                await deny(interaction, "🚫 You're not in this game.")
                return
            if self.phase != "battle" or token != self.token:
                await self.update_panel(interaction, "⌛ That menu was out of date — here's the latest.")
                return
            if self.current is not me:
                await self.update_panel(interaction, "⏳ It isn't your turn.")
                return
            if aim[0] is None or aim[1] is None:
                await self.update_panel(interaction, "Pick a row **and** a column first.", aim)
                return
            cell = (aim[0], aim[1])
            if cell in me.shots:
                await self.update_panel(interaction, f"You already fired at **{coord(cell)}** — pick another square.")
                return
            me.idle = 0
            over = self.shoot(me, cell)
            if over:
                await self.finish(winner=me)
            else:
                await self.push(None)
            await self.update_panel(interaction, self.shot_summary(me, cell))

    def shot_summary(self, shooter: Player, cell: Cell) -> str:
        res = shooter.shots[cell]
        if res == "miss":
            return f"⚪ You fired at **{coord(cell)}** — **miss**."
        foe = self.foe_of(shooter)
        key = ship_at(foe.ships, cell)
        assert key is not None
        if is_sunk(foe.ships, shooter.shots, key):
            return f"🔥 You fired at **{coord(cell)}** — **SUNK** their {SHIP_BY_KEY[key].name}!"
        return f"💥 You fired at **{coord(cell)}** — **HIT!**"

    def shoot(self, shooter: Player, cell: Cell) -> bool:
        """Resolve a shot. Returns True when the enemy fleet is destroyed."""
        foe = self.foe_of(shooter)
        key = ship_at(foe.ships, cell)
        who = f"{shooter.token} **{clean(shooter.name)}**"
        if key is None:
            shooter.shots[cell] = "miss"
            self.note(f"{who} fired at **{coord(cell)}** — ⚪ miss.")
        else:
            shooter.shots[cell] = "hit"
            if is_sunk(foe.ships, shooter.shots, key):
                self.note(f"{who} fired at **{coord(cell)}** — 🔥 **SUNK** {foe.token} {clean(foe.name)}'s "
                          f"{SHIP_BY_KEY[key].name}!")
            else:
                self.note(f"{who} fired at **{coord(cell)}** — 💥 **HIT!**")
        if not afloat(foe.ships, shooter.shots):
            self.note(f"💥 {foe.token} {clean(foe.name)}'s fleet has been destroyed!")
            return True
        self.turn = 1 - self.turn
        self.turn_serial += 1
        return False

    async def on_turn_timeout(self, token: int) -> None:
        async with self.lock:
            if self.phase != "battle" or token != self.token:
                return
            p = self.current
            assert p is not None
            p.idle += 1
            foe = self.foe_of(p)
            if p.idle >= IDLE_STRIKES:
                self.note(f"💤 {p.token} **{clean(p.name)}** was away too long and forfeits.")
                self.forfeit = True
                await self.finish(winner=foe)
                return
            self.note(f"⏰ {p.token} **{clean(p.name)}** ran out of time (strike {p.idle}/{IDLE_STRIKES}) "
                      "— firing automatically.")
            if self.shoot(p, auto_target(p.shots, foe.ships, self.rng)):
                await self.finish(winner=p)
            else:
                await self.push(None)

    # ------------------------------ resigning ----------------------------
    async def on_resign_ask(self, interaction: discord.Interaction) -> None:
        if self.find(interaction.user.id) is None or self.phase not in ("deploy", "battle"):
            await deny(interaction, "That game is already over.")
            return
        what = "Cancel this game?" if self.phase == "deploy" else "Surrender?"
        e = discord.Embed(title=f"🏳️ {what}", color=0xE74C3C,
                          description="Really give up? " + ("The game will be cancelled (unrated)."
                                                            if self.phase == "deploy" else "Your opponent wins."))
        await interaction.response.edit_message(embed=e, view=ResignView(self))

    async def on_resign_back(self, interaction: discord.Interaction) -> None:
        await self.update_panel(interaction)

    async def on_resign_yes(self, interaction: discord.Interaction) -> None:
        async with self.lock:
            p = self.find(interaction.user.id)
            if p is None or self.phase not in ("deploy", "battle"):
                await deny(interaction, "That game is already over.")
                return
            if self.phase == "deploy":
                self.phase = "over"
                self.result_text = f"✖️ {p.token} **{clean(p.name)}** cancelled the game before the battle. (Unrated)"
                self.release()
                await self.push(None)
            else:
                self.note(f"🏳️ {p.token} **{clean(p.name)}** surrendered.")
                await self.finish(winner=self.foe_of(p), surrendered=True)
            await self.update_panel(interaction)

    # ------------------------------ game end -----------------------------
    async def finish(self, *, winner: Player, surrendered: bool = False) -> None:
        """End the game. Never takes self.lock (callers already hold it)."""
        self.phase = "over"
        loser = self.foe_of(winner)
        if self.forfeit:
            self.result_text = f"🏆 {winner.token} <@{winner.user_id}> wins by forfeit. (Unrated)"
        elif surrendered:
            self.result_text = f"🏆 {winner.token} <@{winner.user_id}> wins — {clean(loser.name)} surrendered."
        else:
            self.result_text = (f"🏆 {winner.token} <@{winner.user_id}> sank the entire enemy fleet in "
                                f"**{len(winner.shots)}** shots and **wins**!")
        try:
            if not self.forfeit:
                changes = await self.console.record_match(
                    self.launch.guild_id, self.launch.channel_id, GAME_KEY,
                    [[winner.user_id], [loser.user_id]], pro=self.launch.pro)
                if changes and self.launch.pro:
                    self.elo_line = "\n📈 **ELO:** " + " · ".join(
                        f"<@{uid}> {old:.0f} → {new:.0f}" for uid, (old, new) in changes.items())
        except Exception:
            log.exception("Could not record the Fleet Command result")
        finally:
            self.release()
        await self.push(None)


# ===========================================================================
# Views
# ===========================================================================
class LobbyView(GameView):
    def __init__(self, game: FleetGame, token: int):
        super().__init__(timeout=LOBBY_TIMEOUT)
        self.game = game
        self.token = token
        self.add_item(ActionButton(lambda i: game.on_join(i, token), label="Join", emoji="➕",
                                   style=discord.ButtonStyle.success))
        self.add_item(ActionButton(lambda i: game.on_cancel(i, token), label="Cancel", emoji="✖️",
                                   style=discord.ButtonStyle.danger))

    async def on_timeout(self) -> None:
        await self.game.on_lobby_timeout(self.token)


class DeployView(GameView):
    """Both admirals deploy at once, so this one button is for both of them."""

    def __init__(self, game: FleetGame, token: int):
        super().__init__(timeout=DEPLOY_TIMEOUT)
        self.game = game
        self.token = token
        self.add_item(ActionButton(game.open_panel, label="Deploy Fleet", emoji="🛠️",
                                   style=discord.ButtonStyle.primary))

    async def on_timeout(self) -> None:
        await self.game.on_deploy_timeout(self.token)


class BattleView(GameView):
    """The board message's ONLY control: the same [My Fleet] button for everybody."""

    def __init__(self, game: FleetGame, token: int):
        super().__init__(timeout=TURN_TIMEOUT)
        self.game = game
        self.token = token
        self.add_item(ActionButton(game.open_panel, label="My Fleet", emoji="🎯",
                                   style=discord.ButtonStyle.primary))

    async def on_timeout(self) -> None:
        await self.game.on_turn_timeout(self.token)


class DeployPanel(GameView):
    def __init__(self, game: FleetGame, me: Player):
        super().__init__(timeout=PANEL_TIMEOUT)
        self.add_item(ActionButton(game.on_randomize, label="Randomize", emoji="🎲",
                                   style=discord.ButtonStyle.secondary, disabled=me.ready, row=0))
        self.add_item(ActionButton(game.on_place_open, label="Place Ship", emoji="✏️",
                                   style=discord.ButtonStyle.secondary, disabled=me.ready, row=0))
        self.add_item(ActionButton(game.on_ready, label="Change fleet" if me.ready else "Ready",
                                   emoji="↩️" if me.ready else "✅",
                                   style=discord.ButtonStyle.secondary if me.ready else discord.ButtonStyle.success,
                                   row=0))
        self.add_item(ActionButton(game.on_resign_ask, label="Cancel game", emoji="🏳️",
                                   style=discord.ButtonStyle.danger, row=1))


class AimSelect(discord.ui.Select):
    def __init__(self, game: FleetGame, token: int, kind: str, aim: Aim, taken: set[Cell]):
        if kind == "row":
            options = [discord.SelectOption(label=f"Row {chr(ord('A') + r)}", value=str(r),
                                            default=(aim[0] == r)) for r in range(SIZE)]
            placeholder = "Choose a row (A–J)…"
        else:
            options = [discord.SelectOption(label=f"Column {c + 1}", value=str(c),
                                            default=(aim[1] == c)) for c in range(SIZE)]
            placeholder = "Choose a column (1–10)…"
        super().__init__(placeholder=placeholder, options=options, row=0 if kind == "row" else 1)
        self.game, self.token, self.kind, self.aim = game, token, kind, aim

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.game.on_aim(interaction, self.token, self.kind, int(self.values[0]), self.aim)


class FirePanel(GameView):
    """Private battle panel. The firing controls exist ONLY when it is your turn."""

    def __init__(self, game: FleetGame, token: int, me: Player, aim: Aim, mine: bool):
        super().__init__(timeout=PANEL_TIMEOUT)
        if mine:
            self.add_item(AimSelect(game, token, "row", aim, set(me.shots)))
            self.add_item(AimSelect(game, token, "col", aim, set(me.shots)))
            ready = aim[0] is not None and aim[1] is not None and (aim[0], aim[1]) not in me.shots
            label = "Fire!" if ready else "Fire! (choose a fresh square)"
            self.add_item(ActionButton(lambda i: game.on_fire(i, token, aim), label=label, emoji="🔥",
                                       style=discord.ButtonStyle.danger, disabled=not ready, row=2))
        self.add_item(ActionButton(game.on_resign_ask, label="Surrender", emoji="🏳️",
                                   style=discord.ButtonStyle.secondary, row=2 if mine else 0))


class ResignView(GameView):
    def __init__(self, game: FleetGame):
        super().__init__(timeout=120)
        self.add_item(ActionButton(game.on_resign_yes, label="Yes", emoji="🏳️",
                                   style=discord.ButtonStyle.danger))
        self.add_item(ActionButton(game.on_resign_back, label="Back", emoji="↩️",
                                   style=discord.ButtonStyle.secondary))


class PlaceModal(discord.ui.Modal):
    """Pop-up used to move one ship while deploying."""

    def __init__(self, game: FleetGame):
        super().__init__(title="Place a ship", timeout=PANEL_TIMEOUT)
        self.game = game
        self.ship = discord.ui.TextInput(label="Ship: C, B, R, S or D", placeholder="C = Carrier, "
                                         "B = Battleship, R = Cruiser, S = Sub, D = Destroyer",
                                         min_length=1, max_length=12, required=True)
        self.start = discord.ui.TextInput(label="First square (row letter + column)", placeholder="e.g. B3",
                                          min_length=2, max_length=3, required=True)
        self.direction = discord.ui.TextInput(label="Direction: H = across, V = down", placeholder="H or V",
                                              min_length=1, max_length=10, required=True)
        for item in (self.ship, self.start, self.direction):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.game.submit_place(interaction, self.ship.value, self.start.value, self.direction.value)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("Fleet Command modal error", exc_info=error)
        await deny(interaction, "⚠️ Something went wrong — please try that again.")


# ===========================================================================
# Cartridge entry point (see the CARTRIDGE CONTRACT at the top of main.py)
# ===========================================================================
async def start(interaction: discord.Interaction, console: Any, launch: Any,
                **_: Any) -> bool:
    channel = interaction.channel
    if channel is None:
        await console.reply(interaction, content="🚢 Fleet Command needs a server channel.")
        return False
    game = FleetGame(console, launch, channel, interaction.user)
    if not await game.open():
        await console.reply(
            interaction,
            content="⚠️ I couldn't post in this channel. I need **Send Messages** and "
                    "**Embed Links** here.")
        return False
    await console.reply(interaction, content="🚢 Lobby posted! Waiting for an opponent to join…")
    return True
