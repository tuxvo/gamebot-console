"""
🏙️ PROPERTY TYCOON cartridge — games/tycoon.py        (⭐ Pro cartridge)
=============================================================================
Buy districts, collect rent, build upgrades, trade deals and bankrupt your
rivals. 2–4 players on an 11×11 emoji board of 40 squares.

THE BOARD  (all names are original)
  🏁 START    +$200 every time you pass or land on it.
  🟫🟦🟪🟧🟥🟨🟩⬛  22 districts in 8 colour groups (Old Town → Royal).
  🚇 4 Metro stations — rent grows with how many you own.
  💡🚰 2 utilities — rent is the dice roll × 4 (or × 10 with both).
  ❓ Event squares draw an Event Card (cash, moves, jail, a Get-Out-of-Jail card…).
  💸💎 Taxes · 🚔 Jail · 🅿️ Free Pause · 👮 Go To Jail.

PRIVATE CONTROLS — the turn buttons are never in front of the wrong player
  The board message has ONE button, [🎮 My Controls], the same for everybody. It opens a
  PRIVATE panel (only you can see it) showing your cash, position and deeds. On your
  turn that panel also holds the real controls:
  🎲 Roll Dice      Move, then the square you land on is resolved for you.
                    Doubles = roll again (three doubles in a row = Jail).
  💰 Buy / ⏭ Pass   Land on an unowned square and you may buy it at list price.
  🏗️ Upgrade        Own a whole colour group? Build up to 4 upgrades + a Landmark
                    per district (evenly across the group). Upgrades multiply rent.
  🤝 Trade          Offer properties and/or cash to another player. The offer appears
                    in THEIR private panel with Accept / Decline (others can't see the terms).
  🏳️ Resign         Leave the game.
  🚔 In Jail?       Roll for doubles (3 tries), pay $50, or use a Get-Out card.
  When it isn't your turn the panel just says who you're waiting for. The board shows
  only the most recent turn under "Last turn" — older events disappear.

MONEY TROUBLE  (no menus — it is automatic)
  If you owe more than you hold, upgrades are sold back at half price, then
  properties at half price. If that still isn't enough you are bankrupt and your
  properties pass to whoever you owed (or back to the bank).

HOW IT ENDS
  Last player standing wins — or after 50 rounds the richest net worth wins.

IDLE PLAYERS
  3-minute turn clock. The console plays a sensible default (roll / pay the jail
  fee / pass on buying). Three missed turns in a row removes a player.

CARTRIDGE CONTRACT: see the docstring at the top of main.py.
=============================================================================
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

import discord

log = logging.getLogger("gamebot.tycoon")

GAME_KEY = "tycoon"
GAME_NAME = "Property Tycoon"

MIN_PLAYERS = 2
MAX_PLAYERS = 4
START_CASH = 1500
PASS_START = 200
JAIL_FEE = 50
JAIL_POS = 10
GOTO_JAIL_POS = 30
BOARD_LEN = 40
MAX_ROUNDS = 50
MAX_LEVEL = 5                       # 4 upgrades + a Landmark
UPGRADE_MULT = (1, 5, 15, 45, 80, 125)
LOBBY_TIMEOUT = 10 * 60
TURN_TIMEOUT = 180
PANEL_TIMEOUT = 15 * 60
IDLE_STRIKES = 3
LOG_LINES = 6
TRADE_TIMEOUT = 5 * 60
CASH_STEPS = (0, 25, 50, 100, 200, 300, 500, 750, 1000)

TOKENS = ("🦊", "🐼", "🐸", "🐙")

THEMES: dict[str, dict[str, Any]] = {
    "classic": {"fill": "⬜", "color": 0xF1C40F, "label": "Classic Retro"},
    "neon": {"fill": "🟪", "color": 0x00E5FF, "label": "Neon Cyber"},
    "midnight": {"fill": "⬛", "color": 0x273248, "label": "Midnight Dark"},
}


def get_theme(key: str) -> dict[str, Any]:
    return THEMES.get(key, THEMES["classic"])


# ===========================================================================
# Board data
# ===========================================================================
@dataclass(frozen=True)
class Group:
    name: str
    emoji: str
    upgrade_cost: int


GROUPS: dict[str, Group] = {
    "old": Group("Old Town", "🟫", 50),
    "harbor": Group("Harbor", "🟦", 50),
    "garden": Group("Garden", "🟪", 100),
    "market": Group("Market", "🟧", 100),
    "foundry": Group("Foundry", "🟥", 150),
    "skyline": Group("Skyline", "🟨", 150),
    "uptown": Group("Uptown", "🟩", 200),
    "royal": Group("Royal", "⬛", 200),
}


@dataclass(frozen=True)
class Square:
    idx: int
    name: str
    kind: str            # start|prop|station|utility|event|tax|jail|free|gotojail
    emoji: str
    group: str = ""
    price: int = 0       # purchase price, or the amount owed for a tax
    rent: int = 0        # base rent (properties only)


# (index, name, group, price, base rent)
_PROPS = [
    (1, "Rusty Alley", "old", 60, 2), (3, "Cobble Lane", "old", 60, 4),
    (6, "Lantern Way", "harbor", 100, 6), (8, "Tide Street", "harbor", 100, 6),
    (9, "Pier Plaza", "harbor", 120, 8),
    (11, "Maple Court", "garden", 140, 10), (13, "Willow Walk", "garden", 140, 10),
    (14, "Orchard Row", "garden", 160, 12),
    (16, "Copper Street", "market", 180, 14), (18, "Bazaar Avenue", "market", 180, 14),
    (19, "Spice Square", "market", 200, 16),
    (21, "Ember Road", "foundry", 220, 18), (23, "Forge Lane", "foundry", 220, 18),
    (24, "Anvil Plaza", "foundry", 240, 20),
    (26, "Sunrise Boulevard", "skyline", 260, 22), (27, "Aurora Heights", "skyline", 260, 22),
    (29, "Zenith Terrace", "skyline", 280, 24),
    (31, "Verdant Park", "uptown", 300, 26), (32, "Emerald Court", "uptown", 300, 26),
    (34, "Jade Boulevard", "uptown", 320, 28),
    (37, "Crown Heights", "royal", 350, 35), (39, "Regal Plaza", "royal", 400, 50),
]


def build_squares() -> list[Square]:
    sq: dict[int, Square] = {
        0: Square(0, "START", "start", "🏁"),
        10: Square(10, "Jail (just visiting)", "jail", "🚔"),
        20: Square(20, "Free Pause", "free", "🅿️"),
        30: Square(30, "Go To Jail", "gotojail", "👮"),
        4: Square(4, "Tax Office", "tax", "💸", price=150),
        38: Square(38, "Luxury Levy", "tax", "💎", price=100),
        12: Square(12, "Solar Grid", "utility", "💡", price=150),
        28: Square(28, "Hydro Plant", "utility", "🚰", price=150),
    }
    for i, name in ((5, "North Metro"), (15, "East Metro"), (25, "South Metro"), (35, "West Metro")):
        sq[i] = Square(i, name, "station", "🚇", price=200)
    for i in (2, 7, 17, 22, 33, 36):
        sq[i] = Square(i, "Event Card", "event", "❓")
    for i, name, grp, price, rent in _PROPS:
        sq[i] = Square(i, name, "prop", GROUPS[grp].emoji, group=grp, price=price, rent=rent)
    return [sq[i] for i in range(BOARD_LEN)]


SQUARES: list[Square] = build_squares()
GROUP_SQUARES: dict[str, list[int]] = {g: [s.idx for s in SQUARES if s.group == g] for g in GROUPS}
STATIONS = [s.idx for s in SQUARES if s.kind == "station"]
UTILITIES = [s.idx for s in SQUARES if s.kind == "utility"]

# (text, effect, amount)
CARDS: list[tuple[str, str, int]] = [
    ("Advance to START and collect $200.", "goto", 0),
    ("Bank error in your favour — collect $150.", "cash", 150),
    ("Doctor's bill — pay $50.", "cash", -50),
    ("Go directly to Jail. Do not pass START.", "jail", 0),
    ("Get Out of Jail Free — keep this card until you need it.", "jailcard", 0),
    ("A limo whisks you to Regal Plaza.", "goto", 39),
    ("Express train to North Metro.", "goto", 5),
    ("Birthday! Every player gives you $50.", "collect_each", 50),
    ("Charity gala — pay every player $25.", "pay_each", 25),
    ("Street repairs — pay $25 per upgrade you own.", "repairs", 25),
    ("Go back 3 spaces.", "back", 3),
    ("Lottery win — collect $100.", "cash", 100),
    ("School fees — pay $100.", "cash", -100),
    ("A stroll takes you to Pier Plaza.", "goto", 9),
    ("Garage sale — collect $60.", "cash", 60),
    ("Speeding fine — pay $15.", "cash", -15),
]
JAILCARD_INDEX = 4


def grid_pos(i: int) -> tuple[int, int]:
    """(row, col) of square `i` on the 11×11 ring. START is bottom-right, going left."""
    if i <= 10:
        return 10, 10 - i
    if i <= 20:
        return 10 - (i - 10), 0
    if i <= 30:
        return 0, i - 20
    return i - 30, 10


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
        log.exception("Tycoon view error", exc_info=error)
        await deny(interaction, "⚠️ Something went wrong — please try that again.")


class ActionButton(discord.ui.Button):
    def __init__(self, action: Callable[[discord.Interaction], Awaitable[None]], **kwargs: Any):
        super().__init__(**kwargs)
        self._action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._action(interaction)


def clean(name: str) -> str:
    return discord.utils.escape_markdown(name)


def money(n: int) -> str:
    return f"${n:,}"


@dataclass
class Player:
    user_id: int
    name: str
    token: str
    cash: int = START_CASH
    pos: int = 0
    jailed: bool = False
    jail_turns: int = 0
    jail_cards: int = 0
    doubles: int = 0
    bankrupt: bool = False
    idle: int = 0


@dataclass
class TradeOffer:
    proposer: int
    partner: int
    give_props: list[int]
    get_props: list[int]
    give_cash: int
    get_cash: int
    expires: float = 0.0


# ===========================================================================
# The game session
# ===========================================================================
class TycoonGame:
    def __init__(self, console: Any, launch: Any, channel: Any, host: Any):
        self.console = console
        self.launch = launch
        self.channel = channel
        self.host_id: int = host.id
        self.theme = get_theme(launch.theme)
        self.players: list[Player] = [Player(host.id, host.display_name, TOKENS[0])]
        self.all_players: list[Player] = []
        self.phase = "lobby"                       # lobby | roll | buy | over
        self.message: Optional[discord.Message] = None
        self.view: Optional[discord.ui.View] = None
        self.token = 0
        self.lock = asyncio.Lock()
        self.rng = random.Random()
        self.turn = 0
        self.round = 1
        self.owner: dict[int, int] = {}            # square -> user_id
        self.level: dict[int, int] = {}            # square -> upgrade level 0..5
        self.deck: list[int] = []
        self.last_roll: tuple[int, int] = (0, 0)
        self.pending_buy: Optional[int] = None
        self.again = False                         # rolled doubles: same player rolls again
        self.offer: Optional[TradeOffer] = None
        self.bankrupt_order: list[Player] = []
        self.last_exit_was_forfeit = False
        self.turn_serial = 0
        self.log_serial = 0
        self.log: deque[str] = deque(maxlen=LOG_LINES)
        self.result_text = ""
        self.elo_line = ""

    # ------------------------------ lookups ------------------------------
    @property
    def current(self) -> Optional[Player]:
        if self.phase not in ("roll", "buy") or not self.players:
            return None
        return self.players[self.turn]

    def find(self, user_id: int) -> Optional[Player]:
        return next((p for p in self.players if p.user_id == user_id and not p.bankrupt), None)

    def active(self) -> list[Player]:
        return [p for p in self.players if not p.bankrupt]

    def by_id(self, user_id: int) -> Player:
        return next(p for p in self.players if p.user_id == user_id)

    def note(self, line: str, sticky: bool = False) -> None:
        """Log an event. Only the most recent TURN is ever shown, so the log clears itself
        the first time something is recorded after the turn has changed hands.
        (sticky=True appends without clearing, for out-of-turn events such as trades.)"""
        if not sticky and self.log_serial != self.turn_serial:
            self.log.clear()
            self.log_serial = self.turn_serial
        self.log.append(line[:170])

    def release(self) -> None:
        self.console.release(self.launch.channel_id, self.launch.game_id)

    def owned_by(self, user_id: int) -> list[int]:
        return sorted(s for s, o in self.owner.items() if o == user_id)

    def has_group(self, user_id: int, group: str) -> bool:
        return all(self.owner.get(s) == user_id for s in GROUP_SQUARES[group])

    def group_levels(self, group: str) -> list[int]:
        return [self.level.get(s, 0) for s in GROUP_SQUARES[group]]

    def upgrade_count(self, user_id: int) -> int:
        return sum(self.level.get(s, 0) for s in self.owned_by(user_id))

    def net_worth(self, p: Player) -> int:
        total = p.cash
        for s in self.owned_by(p.user_id):
            sq = SQUARES[s]
            total += sq.price
            if sq.kind == "prop":
                total += self.level.get(s, 0) * GROUPS[sq.group].upgrade_cost
        return total

    def rent_for(self, s: int, dice_total: int) -> int:
        sq = SQUARES[s]
        owner = self.owner[s]
        if sq.kind == "station":
            n = sum(1 for t in STATIONS if self.owner.get(t) == owner)
            return 25 * 2 ** (n - 1)
        if sq.kind == "utility":
            n = sum(1 for t in UTILITIES if self.owner.get(t) == owner)
            return dice_total * (4 if n == 1 else 10)
        lvl = self.level.get(s, 0)
        if lvl == 0:
            return sq.rent * (2 if self.has_group(owner, sq.group) else 1)
        return sq.rent * UPGRADE_MULT[lvl]

    def can_upgrade(self, p: Player, s: int) -> bool:
        sq = SQUARES[s]
        if sq.kind != "prop" or self.owner.get(s) != p.user_id or not self.has_group(p.user_id, sq.group):
            return False
        lvl = self.level.get(s, 0)
        return lvl < MAX_LEVEL and lvl == min(self.group_levels(sq.group))

    def upgradable(self, p: Player) -> list[int]:
        return [s for s in self.owned_by(p.user_id)
                if self.can_upgrade(p, s) and p.cash >= GROUPS[SQUARES[s].group].upgrade_cost]

    def tradable(self, user_id: int) -> list[int]:
        out = []
        for s in self.owned_by(user_id):
            sq = SQUARES[s]
            if sq.kind == "prop" and any(self.group_levels(sq.group)):
                continue                                   # no trading inside built-up groups
            out.append(s)
        return out

    # ------------------------------- money -------------------------------
    def sell_upgrades(self, p: Player, need: int) -> None:
        while p.cash < need:
            ups = [s for s in self.owned_by(p.user_id) if self.level.get(s, 0) > 0]
            if not ups:
                return
            s = max(ups, key=lambda x: (self.level[x], GROUPS[SQUARES[x].group].upgrade_cost))
            self.level[s] -= 1
            p.cash += GROUPS[SQUARES[s].group].upgrade_cost // 2
            self.note(f"🏚️ {p.token} sold an upgrade on **{SQUARES[s].name}** to raise cash.")

    def pay(self, p: Player, amount: int, creditor: Optional[Player]) -> bool:
        """Charge `p`. Auto-sells upgrades, then properties, to cover it. Returns False
        (and bankrupts `p`) if they truly can't pay."""
        if amount <= 0:
            return True
        if p.cash < amount:
            self.sell_upgrades(p, amount)
        if p.cash < amount:
            props = sorted(self.owned_by(p.user_id), key=lambda s: SQUARES[s].price)
            if p.cash + sum(SQUARES[s].price // 2 for s in props) >= amount:
                for s in props:
                    if p.cash >= amount:
                        break
                    p.cash += SQUARES[s].price // 2
                    del self.owner[s]
                    self.level.pop(s, None)
                    self.note(f"🏦 {p.token} sold **{SQUARES[s].name}** back to the bank to raise cash.")
        if p.cash >= amount:
            p.cash -= amount
            if creditor is not None:
                creditor.cash += amount
            return True
        self.go_bankrupt(p, creditor, forfeit=False)
        return False

    def go_bankrupt(self, p: Player, creditor: Optional[Player], *, forfeit: bool) -> None:
        for s in self.owned_by(p.user_id):
            self.level.pop(s, None)
            if creditor is not None:
                self.owner[s] = creditor.user_id
            else:
                del self.owner[s]
        if creditor is not None:
            creditor.cash += p.cash
            creditor.jail_cards += p.jail_cards
        self.deck.extend([JAILCARD_INDEX] * (p.jail_cards if creditor is None else 0))
        p.cash = 0
        p.jail_cards = 0
        p.bankrupt = True
        p.jailed = False
        self.bankrupt_order.append(p)
        self.last_exit_was_forfeit = forfeit
        heir = f" Everything goes to {creditor.token} **{clean(creditor.name)}**." if creditor else ""
        verb = "left the game" if forfeit else "is **BANKRUPT**"
        self.note(f"💀 {p.token} **{clean(p.name)}** {verb}.{heir}")

    # ------------------------------ movement -----------------------------
    def go_to_jail(self, p: Player) -> None:
        p.pos = JAIL_POS
        p.jailed = True
        p.jail_turns = 0
        p.doubles = 0
        self.again = False
        self.note(f"🚔 {p.token} **{clean(p.name)}** goes to Jail!")

    def move_forward(self, p: Player, dest: int) -> None:
        """Move forward to `dest`, collecting START if we pass or land on it."""
        if dest <= p.pos:
            p.cash += PASS_START
            self.note(f"🏁 {p.token} passed START — collect {money(PASS_START)}.")
        p.pos = dest

    def land(self, p: Player, depth: int = 0) -> None:
        sq = SQUARES[p.pos]
        total = sum(self.last_roll)
        if sq.kind in ("prop", "station", "utility"):
            owner_id = self.owner.get(sq.idx)
            if owner_id is None:
                if p.cash >= sq.price:
                    self.pending_buy = sq.idx
                    self.note(f"📍 {p.token} landed on **{sq.name}** {sq.emoji} — for sale at {money(sq.price)}.")
                else:
                    self.note(f"📍 {p.token} landed on **{sq.name}** but can't afford {money(sq.price)}.")
            elif owner_id != p.user_id:
                owner = self.by_id(owner_id)
                rent = self.rent_for(sq.idx, total)
                self.note(f"💸 {p.token} owes {owner.token} **{money(rent)}** rent for **{sq.name}**.")
                self.pay(p, rent, owner)
            else:
                self.note(f"🏠 {p.token} landed on their own **{sq.name}**.")
        elif sq.kind == "event":
            self.draw_event(p, depth)
        elif sq.kind == "tax":
            self.note(f"🧾 {p.token} pays {money(sq.price)} at the **{sq.name}**.")
            self.pay(p, sq.price, None)
        elif sq.kind == "gotojail":
            self.go_to_jail(p)
        elif sq.kind == "free":
            self.note(f"🅿️ {p.token} takes a break at the **Free Pause**.")
        elif sq.kind == "start":
            self.note(f"🏁 {p.token} landed on START.")
        else:
            self.note(f"🚔 {p.token} is just visiting Jail.")

    def draw_event(self, p: Player, depth: int) -> None:
        if not self.deck:
            self.deck = [i for i in range(len(CARDS)) if i != JAILCARD_INDEX or
                         sum(q.jail_cards for q in self.players) == 0]
            self.rng.shuffle(self.deck)
        idx = self.deck.pop()
        text, effect, amount = CARDS[idx]
        self.note(f"❓ {p.token} drew: *{text}*")
        others = [q for q in self.active() if q is not p]
        if effect == "cash":
            if amount >= 0:
                p.cash += amount
            else:
                self.pay(p, -amount, None)
        elif effect == "goto":
            self.move_forward(p, amount)
            if depth < 3:
                self.land(p, depth + 1)
        elif effect == "back":
            p.pos = (p.pos - amount) % BOARD_LEN
            if depth < 3:
                self.land(p, depth + 1)
        elif effect == "jail":
            self.go_to_jail(p)
        elif effect == "jailcard":
            p.jail_cards += 1
        elif effect == "collect_each":
            for q in others:
                if not self.pay(q, amount, p):
                    continue
        elif effect == "pay_each":
            for q in others:
                if p.bankrupt:
                    break
                self.pay(p, amount, q)
        elif effect == "repairs":
            self.pay(p, amount * self.upgrade_count(p.user_id), None)
        if effect != "jailcard":
            self.deck.insert(0, idx)                 # used cards go to the bottom of the deck

    # ------------------------------ turn flow ----------------------------
    def check_end(self) -> Optional[str]:
        if len(self.active()) <= 1:
            return "last"
        if self.round > MAX_ROUNDS:
            return "rounds"
        return None

    def end_turn(self) -> None:
        cur = self.players[self.turn]
        cur.doubles = 0
        self.again = False
        self.pending_buy = None
        n = len(self.players)
        old = self.turn
        for step in range(1, n + 1):
            nxt = (old + step) % n
            if not self.players[nxt].bankrupt:
                if nxt <= old:
                    self.round += 1
                self.turn = nxt
                self.turn_serial += 1
                break
        self.phase = "roll"

    def after_land(self, p: Player) -> None:
        """Decide what happens next once the landing has been resolved."""
        if p.bankrupt:
            self.end_turn()
        elif self.pending_buy is not None:
            self.phase = "buy"
        elif self.again and not p.jailed:
            self.phase = "roll"
            self.note(f"🎲 {p.token} rolled doubles — roll again!")
        else:
            self.end_turn()

    def roll_dice(self) -> tuple[int, int]:
        self.last_roll = (self.rng.randint(1, 6), self.rng.randint(1, 6))
        return self.last_roll

    def do_roll(self, p: Player, *, auto: bool = False) -> None:
        """A normal (not-in-jail) roll: move and resolve the landing."""
        d1, d2 = self.roll_dice()
        double = d1 == d2
        tag = "auto-rolled" if auto else "rolled"
        p.doubles = p.doubles + 1 if double else 0
        if double and p.doubles >= 3:
            self.note(f"🎲 {p.token} {tag} {d1}+{d2} — a third double in a row! 🚨")
            self.go_to_jail(p)
            self.end_turn()
            return
        self.again = double
        new_pos = (p.pos + d1 + d2) % BOARD_LEN
        self.note(f"🎲 {p.token} **{clean(p.name)}** {tag} **{d1}+{d2}={d1 + d2}** → {SQUARES[new_pos].name}")
        self.travel(p, new_pos)
        self.land(p)
        self.after_land(p)

    def travel(self, p: Player, new_pos: int) -> None:
        """Move after a dice roll: wrapping past the end of the board collects START."""
        if new_pos < p.pos:
            self.move_forward(p, new_pos)
        else:
            p.pos = new_pos

    def jail_roll(self, p: Player, *, auto: bool = False) -> None:
        d1, d2 = self.roll_dice()
        tag = "auto-rolled" if auto else "rolled"
        if d1 == d2:
            p.jailed = False
            p.jail_turns = 0
            p.doubles = 0
            self.again = False
            self.note(f"🎲 {p.token} {tag} doubles ({d1}+{d2}) and **breaks out of Jail**!")
            self.finish_jail_move(p, d1 + d2)
            return
        p.jail_turns += 1
        if p.jail_turns >= 3:
            self.note(f"🎲 {p.token} {tag} {d1}+{d2} — third failed try, pays the {money(JAIL_FEE)} fine.")
            p.jailed = False
            p.jail_turns = 0
            if self.pay(p, JAIL_FEE, None):
                self.finish_jail_move(p, d1 + d2)
            else:
                self.end_turn()
            return
        self.note(f"🎲 {p.token} {tag} {d1}+{d2} — no doubles, stays in Jail ({p.jail_turns}/3).")
        self.end_turn()

    def finish_jail_move(self, p: Player, total: int) -> None:
        self.travel(p, (p.pos + total) % BOARD_LEN)
        self.land(p)
        self.after_land(p)

    def pay_fine(self, p: Player) -> bool:
        if not self.pay(p, JAIL_FEE, None):
            return False
        p.jailed = False
        p.jail_turns = 0
        self.note(f"💵 {p.token} **{clean(p.name)}** paid {money(JAIL_FEE)} and left Jail.")
        return True

    # ------------------------------ rendering ----------------------------
    def deeds_summary(self, p: Player) -> str:
        bits = []
        for g, grp in GROUPS.items():
            n = sum(1 for s in GROUP_SQUARES[g] if self.owner.get(s) == p.user_id)
            if n:
                bits.append(grp.emoji * n)
        st = sum(1 for s in STATIONS if self.owner.get(s) == p.user_id)
        ut = sum(1 for s in UTILITIES if self.owner.get(s) == p.user_id)
        if st:
            bits.append(f"🚇×{st}")
        if ut:
            bits.append(f"💡×{ut}")
        ups = self.upgrade_count(p.user_id)
        if ups:
            bits.append(f"🏗️{ups}")
        return " ".join(bits) or "no deeds yet"

    def render_board(self) -> str:
        fill = self.theme["fill"]
        grid = [[fill] * 11 for _ in range(11)]
        occupants: dict[int, list[Player]] = {}
        for p in self.active():
            occupants.setdefault(p.pos, []).append(p)
        cur = self.current
        for sq in SQUARES:
            r, c = grid_pos(sq.idx)
            here = occupants.get(sq.idx)
            if here:
                grid[r][c] = next((p for p in here if p is cur), here[0]).token
            else:
                grid[r][c] = sq.emoji
        return "\n".join("".join(row) for row in grid)

    def square_info(self, p: Player) -> str:
        sq = SQUARES[p.pos]
        text = f"{sq.emoji} **{sq.name}**"
        if sq.kind in ("prop", "station", "utility"):
            owner_id = self.owner.get(sq.idx)
            if owner_id is None:
                text += f" — unowned, {money(sq.price)}"
            else:
                o = self.by_id(owner_id)
                lvl = self.level.get(sq.idx, 0)
                text += f" — owned by {o.token} <@{o.user_id}>" + (f" · Lv {lvl}" if lvl else "")
        return text

    def embed(self) -> discord.Embed:
        e = discord.Embed(title=f"🏙️ {GAME_NAME}", color=self.theme["color"])
        footer = f"Theme: {self.theme['label']}"
        if self.phase == "lobby":
            e.description = (
                f"<@{self.host_id}> opened a game — **{MIN_PLAYERS}–{MAX_PLAYERS} players**.\n\n"
                f"💵 Everyone starts with **{money(START_CASH)}**.\n"
                "🎲 Roll, buy districts, collect rent, build **upgrades** and strike **trades** — all from a private panel.\n"
                "❓ Event cards, 🚔 Jail, 🚇 Metro lines and 💡 utilities are all in play.\n"
                f"🏆 Last tycoon standing wins — or the richest after **{MAX_ROUNDS} rounds**.\n\n"
                "Tap **Join** to take a seat. The host taps **Start Game** when everyone is in.")
            roster = "\n".join(f"{p.token} <@{p.user_id}>{' · host' if p.user_id == self.host_id else ''}"
                               for p in self.players)
            e.add_field(name=f"Players ({len(self.players)}/{MAX_PLAYERS})", value=roster,
                        inline=False)
            footer += f" · lobby closes after {LOBBY_TIMEOUT // 60} minutes"
        else:
            board = self.render_board()
            if self.phase == "over":
                e.title = f"🏁 {GAME_NAME} — Game over"
                e.description = f"{board}\n\n{self.result_text}{self.elo_line}"
            else:
                e.description = board
            cur = self.current
            lines = []
            for p in self.players:
                if p.bankrupt:
                    lines.append(f"💀 {p.token} <@{p.user_id}> — bankrupt")
                    continue
                pointer = "👉" if p is cur else "▫️"
                jail = " 🚔" if p.jailed else ""
                card = f" 🃏×{p.jail_cards}" if p.jail_cards else ""
                lines.append(f"{pointer} {p.token} <@{p.user_id}> — **{money(p.cash)}**{jail}{card} · "
                             f"{self.deeds_summary(p)}")
            e.add_field(name="Players", value="\n".join(lines), inline=False)
            if cur is not None:
                if self.phase == "buy" and self.pending_buy is not None:
                    sq = SQUARES[self.pending_buy]
                    todo = f"deciding whether to buy **{sq.name}** ({money(sq.price)})"
                elif cur.jailed:
                    todo = "in Jail — tap **🎮 My Controls**"
                else:
                    todo = "tap **🎮 My Controls** to roll"
                e.add_field(name="🎯 Turn", value=f"{cur.token} <@{cur.user_id}> at "
                                                  f"{self.square_info(cur)}\n{todo}", inline=False)
            offer = self.live_offer()
            if offer is not None and self.phase in ("roll", "buy"):
                a, b = self.by_id(offer.proposer), self.by_id(offer.partner)
                e.add_field(name="🤝 Trade offer",
                            value=f"{a.token} **{clean(a.name)}** made {b.token} <@{b.user_id}> an offer — "
                                  f"**{clean(b.name)}**: open **🎮 My Controls** to answer.", inline=False)
            e.add_field(name="Last turn", value="\n".join(self.log) or "—", inline=False)
            footer += f" · round {min(self.round, MAX_ROUNDS)}/{MAX_ROUNDS}"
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
            log.exception("Could not post the Property Tycoon lobby")
            return False
        return True

    async def push(self, interaction: Optional[discord.Interaction] = None) -> None:
        self.token += 1
        old, self.view = self.view, None
        if self.phase == "lobby":
            self.view = LobbyView(self, self.token)
        elif self.phase in ("roll", "buy"):
            self.view = TurnView(self, self.token)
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
            log.warning("Could not edit the Property Tycoon message", exc_info=True)

    def gone(self) -> None:
        self.phase = "over"
        if self.view is not None:
            self.view.stop()
            self.view = None
        self.offer = None
        self.release()

    async def commit(self, interaction: Optional[discord.Interaction] = None) -> None:
        """After any state change: finish the game if it is decided, else redraw the board.
        If `interaction` came from a private panel, that panel is rewritten too."""
        outcome = self.check_end()
        if outcome is not None:
            await self.finish(outcome)
        else:
            await self.push(None)
        if interaction is not None:
            await self.update_panel(interaction, "\n".join(self.log))

    # ------------------------------ lobby --------------------------------
    def free_token(self) -> str:
        used = {p.token for p in self.players}
        return next(t for t in TOKENS if t not in used)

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
            self.rng.shuffle(self.players)
            self.all_players = list(self.players)
            self.deck = list(range(len(CARDS)))
            self.rng.shuffle(self.deck)
            self.turn = 0
            self.round = 1
            self.phase = "roll"
            order = " → ".join(f"{p.token} {clean(p.name)}" for p in self.players)
            self.note(f"🎬 Game on! Turn order: {order}")
            self.turn_serial = 1                         # so the first real action replaces this line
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

    # ------------------------------ private panel ------------------------
    def check_turn(self, interaction: discord.Interaction, token: int, phase: str) -> Optional[str]:
        if self.phase != phase or token != self.token:
            return "⌛ That panel was out of date — here's the latest."
        cur = self.current
        assert cur is not None
        if interaction.user.id != cur.user_id:
            return "⏳ It isn't your turn."
        return None

    def deeds_text(self, p: Player) -> str:
        lines = []
        for g, grp in GROUPS.items():
            owned = [s for s in GROUP_SQUARES[g] if self.owner.get(s) == p.user_id]
            if not owned:
                continue
            parts = [SQUARES[s].name + (f" Lv{self.level[s]}" if self.level.get(s) else "") for s in owned]
            full = (" ✅ **full set**" if len(owned) == len(GROUP_SQUARES[g])
                    else f" ({len(owned)}/{len(GROUP_SQUARES[g])})")
            lines.append(f"{grp.emoji} " + ", ".join(parts) + full)
        st = [s for s in STATIONS if self.owner.get(s) == p.user_id]
        if st:
            lines.append(f"🚇 {', '.join(SQUARES[s].name for s in st)} — rent {money(25 * 2 ** (len(st) - 1))}")
        ut = [s for s in UTILITIES if self.owner.get(s) == p.user_id]
        if ut:
            lines.append(f"{'💡' if ut[0] == UTILITIES[0] else '🚰'} {', '.join(SQUARES[s].name for s in ut)} — "
                         f"rent dice × {4 if len(ut) == 1 else 10}")
        return "\n".join(lines) or "You don't own anything yet."

    def panel_for(self, user_id: int, note: str = "") -> tuple[discord.Embed, Optional[discord.ui.View]]:
        """What this person should see in their private panel right now."""
        e = discord.Embed(color=self.theme["color"])
        p = self.find(user_id)
        extra = f"{note}\n\n" if note else ""
        if p is None:
            e.title = f"🏙️ {GAME_NAME}"
            e.description = f"{extra}👀 You're not a player in this game."
            return e, None
        if self.phase == "over":
            e.title = f"🏁 {GAME_NAME} — Game over"
            e.description = f"{extra}{self.result_text}"
            return e, None
        cur = self.current
        assert cur is not None
        mine = cur is p
        status = f"💵 **{money(p.cash)}** · net worth {money(self.net_worth(p))}"
        if p.jailed:
            status += " · 🚔 in Jail"
        if p.jail_cards:
            status += f" · 🃏×{p.jail_cards}"
        if mine:
            e.title = f"{p.token} Your turn, {clean(p.name)}"
            if self.phase == "buy" and self.pending_buy is not None:
                sq = SQUARES[self.pending_buy]
                todo = f"**{sq.name}** {sq.emoji} is for sale at **{money(sq.price)}**. Buy it?"
            elif p.jailed:
                todo = (f"You're in Jail (try {p.jail_turns + 1}/3). Roll for doubles, pay {money(JAIL_FEE)}, "
                        "or use a card.")
            else:
                todo = "Tap **🎲 Roll Dice**. You can also **Upgrade** or **Trade** first."
        else:
            e.title = f"⏳ Waiting for {clean(cur.name)}"
            todo = (f"It's {cur.token} **{clean(cur.name)}**'s turn — your turn buttons appear here "
                    "when it's yours.")
        text = (f"{extra}{status}\n📍 {self.square_info(p)}\n\n{todo}\n\n**📋 Your deeds**\n"
                f"{self.deeds_text(p)}")
        offer = self.live_offer()
        if offer is not None:
            a, b = self.by_id(offer.proposer), self.by_id(offer.partner)
            if offer.partner == p.user_id:
                text += (f"\n\n🤝 **{a.token} {clean(a.name)} offers you a deal**\n"
                         f"**They give:**\n{self.describe_side(offer.give_props, offer.give_cash)}\n"
                         f"**You give:**\n{self.describe_side(offer.get_props, offer.get_cash)}")
            elif offer.proposer == p.user_id:
                text += f"\n\n📨 Your offer to {b.token} **{clean(b.name)}** is waiting for an answer."
        e.description = text[:4000]
        return e, MainPanel(self, self.token, p, mine, offer)

    async def open_panel(self, interaction: discord.Interaction) -> None:
        """Public [My Controls] button: send this person their private panel."""
        if self.phase == "lobby":
            await deny(interaction, "The game hasn't started yet.")
            return
        embed, view = self.panel_for(interaction.user.id)
        kwargs: dict[str, Any] = {"embed": embed, "ephemeral": True}
        if view is not None:
            kwargs["view"] = view
        await interaction.response.send_message(**kwargs)

    async def update_panel(self, interaction: discord.Interaction, note: str = "") -> None:
        embed, view = self.panel_for(interaction.user.id, note)
        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=view)
        else:
            await interaction.response.edit_message(embed=embed, view=view)

    async def on_back(self, interaction: discord.Interaction) -> None:
        await self.update_panel(interaction)

    # ------------------------------ turn actions -------------------------
    async def on_roll(self, interaction: discord.Interaction, token: int) -> None:
        async with self.lock:
            problem = self.check_turn(interaction, token, "roll")
            if problem:
                await self.update_panel(interaction, problem)
                return
            p = self.current
            assert p is not None
            p.idle = 0
            if p.jailed:
                self.jail_roll(p)
            else:
                self.do_roll(p)
            await self.commit(interaction)

    async def on_pay_fine(self, interaction: discord.Interaction, token: int) -> None:
        async with self.lock:
            problem = self.check_turn(interaction, token, "roll")
            if problem:
                await self.update_panel(interaction, problem)
                return
            p = self.current
            assert p is not None
            if not p.jailed:
                await self.update_panel(interaction, "You're not in Jail.")
                return
            if p.cash < JAIL_FEE:
                await self.update_panel(interaction, f"You need {money(JAIL_FEE)} to pay the fine.")
                return
            p.idle = 0
            self.pay_fine(p)
            await self.commit(interaction)

    async def on_use_card(self, interaction: discord.Interaction, token: int) -> None:
        async with self.lock:
            problem = self.check_turn(interaction, token, "roll")
            if problem:
                await self.update_panel(interaction, problem)
                return
            p = self.current
            assert p is not None
            if not p.jailed or p.jail_cards < 1:
                await self.update_panel(interaction, "You don't have a Get-Out-of-Jail card to use right now.")
                return
            p.idle = 0
            p.jail_cards -= 1
            p.jailed = False
            p.jail_turns = 0
            self.deck.insert(0, JAILCARD_INDEX)
            self.note(f"🃏 {p.token} **{clean(p.name)}** used a Get-Out-of-Jail card.")
            await self.commit(interaction)

    async def on_buy(self, interaction: discord.Interaction, token: int, buy: bool) -> None:
        async with self.lock:
            problem = self.check_turn(interaction, token, "buy")
            if problem:
                await self.update_panel(interaction, problem)
                return
            p = self.current
            assert p is not None and self.pending_buy is not None
            p.idle = 0
            self.resolve_buy(p, buy)
            await self.commit(interaction)

    def resolve_buy(self, p: Player, buy: bool) -> None:
        s = self.pending_buy
        assert s is not None
        sq = SQUARES[s]
        if buy and p.cash >= sq.price:
            p.cash -= sq.price
            self.owner[s] = p.user_id
            self.note(f"💰 {p.token} **{clean(p.name)}** bought **{sq.name}** {sq.emoji} for {money(sq.price)}.")
        else:
            self.note(f"⏭ {p.token} passed on **{sq.name}**.")
        self.pending_buy = None
        if self.again and not p.jailed and not p.bankrupt:
            self.phase = "roll"
            self.note(f"🎲 {p.token} rolled doubles — roll again!")
        else:
            self.end_turn()

    # ------------------------------ upgrades -----------------------------
    def upgrade_options(self, p: Player) -> list[discord.SelectOption]:
        out = []
        for s in self.upgradable(p)[:25]:
            sq = SQUARES[s]
            lvl = self.level.get(s, 0)
            cost = GROUPS[sq.group].upgrade_cost
            new_rent = sq.rent * UPGRADE_MULT[lvl + 1]
            goal = "Landmark" if lvl + 1 == MAX_LEVEL else f"{lvl + 1} upgrade{'s' if lvl else ''}"
            out.append(discord.SelectOption(label=f"{sq.name} → {goal}"[:100], value=str(s),
                                            description=f"{money(cost)} · rent becomes {money(new_rent)}"))
        return out

    def upgrade_screen(self, p: Player, note: str = "") -> tuple[discord.Embed, discord.ui.View]:
        e = discord.Embed(title="🏗️ Build an upgrade", color=self.theme["color"],
                          description=f"{note}\nYou have **{money(p.cash)}**. Pick a district — each option shows "
                                      "the cost and the new rent.")
        return e, UpgradeView(self, self.token, self.upgrade_options(p))

    async def on_upgrade_open(self, interaction: discord.Interaction, token: int) -> None:
        problem = self.check_turn(interaction, token, "roll")
        if problem:
            await self.update_panel(interaction, problem)
            return
        p = self.current
        assert p is not None
        if not self.upgrade_options(p):
            await self.update_panel(interaction, "🏗️ Nothing to upgrade right now. You need **every** district of a "
                                                 "colour group, enough cash, and upgrades must stay even across the group.")
            return
        embed, view = self.upgrade_screen(p)
        await interaction.response.edit_message(embed=embed, view=view)

    async def do_upgrade(self, interaction: discord.Interaction, token: int, s: int) -> None:
        async with self.lock:
            problem = self.check_turn(interaction, token, "roll")
            if problem:
                await self.update_panel(interaction, problem)
                return
            p = self.current
            assert p is not None
            if s not in self.upgradable(p):
                await self.update_panel(interaction, "⚠️ That upgrade isn't available any more.")
                return
            sq = SQUARES[s]
            cost = GROUPS[sq.group].upgrade_cost
            p.cash -= cost
            self.level[s] = self.level.get(s, 0) + 1
            what = "a **Landmark**" if self.level[s] == MAX_LEVEL else f"upgrade #{self.level[s]}"
            self.note(f"🏗️ {p.token} **{clean(p.name)}** built {what} on **{sq.name}** ({money(cost)}).")
            await self.push(None)
            if self.upgrade_options(p):
                embed, view = self.upgrade_screen(p, f"✅ Built {what} on **{sq.name}**!")
                await interaction.response.edit_message(embed=embed, view=view)
            else:
                await self.update_panel(interaction, f"✅ Built {what} on **{sq.name}**! Nothing more to upgrade right now.")

    # ------------------------------ trading ------------------------------
    def live_offer(self) -> Optional[TradeOffer]:
        """The pending trade offer, or None. Expired offers disappear on their own."""
        if self.offer is not None and time.monotonic() > self.offer.expires:
            self.offer = None
        return self.offer

    def expire_offer(self) -> None:
        self.offer = None

    async def on_trade_open(self, interaction: discord.Interaction, token: int) -> None:
        problem = self.check_turn(interaction, token, "roll")
        if problem:
            await self.update_panel(interaction, problem)
            return
        if self.live_offer() is not None:
            await self.update_panel(interaction, "🤝 There's already a trade offer waiting for an answer.")
            return
        p = self.current
        assert p is not None
        partners = [q for q in self.active() if q is not p]
        e = discord.Embed(title="🤝 Trade", description="Who do you want to deal with?", color=self.theme["color"])
        await interaction.response.edit_message(embed=e, view=PartnerView(self, token, partners))

    async def on_trade_partner(self, interaction: discord.Interaction, token: int, partner_id: int) -> None:
        problem = self.check_turn(interaction, token, "roll")
        q = self.find(partner_id)
        if problem or q is None:
            await self.update_panel(interaction, problem or "That player has left the game.")
            return
        p = self.current
        assert p is not None
        e = discord.Embed(title=f"🤝 Trade with {q.token} {clean(q.name)}", color=self.theme["color"],
                          description="Choose what each side gives, then **Send Offer**. They'll see it in their "
                                      "own panel with Accept / Decline.")
        await interaction.response.edit_message(embed=e, view=TradeBuilderView(self, token, p, q))

    def validate_offer(self, o: TradeOffer, *, check_turn: bool) -> Optional[str]:
        p, q = self.find(o.proposer), self.find(o.partner)
        if p is None or q is None:
            return "One of the players has left the game."
        if check_turn and (self.phase != "roll" or self.current is not p):
            return "You can only trade at the start of your own turn."
        if not (o.give_props or o.get_props or o.give_cash or o.get_cash):
            return "Pick something to trade first."
        if any(s not in self.tradable(p.user_id) for s in o.give_props):
            return f"{clean(p.name)} no longer has all of those properties (or they're built up)."
        if any(s not in self.tradable(q.user_id) for s in o.get_props):
            return f"{clean(q.name)} no longer has all of those properties (or they're built up)."
        if o.give_cash > p.cash:
            return f"{clean(p.name)} doesn't have {money(o.give_cash)}."
        if o.get_cash > q.cash:
            return f"{clean(q.name)} doesn't have {money(o.get_cash)}."
        return None

    def describe_side(self, props: list[int], cash: int) -> str:
        parts = [f"{SQUARES[s].emoji} {SQUARES[s].name}" for s in props]
        if cash:
            parts.append(f"💵 {money(cash)}")
        return "\n".join(parts) or "—"

    async def send_offer(self, interaction: discord.Interaction, token: int, o: TradeOffer) -> None:
        async with self.lock:
            problem = self.check_turn(interaction, token, "roll")
            if problem:
                await self.update_panel(interaction, problem)
                return
            if self.live_offer() is not None:
                await self.update_panel(interaction, "🤝 There's already a trade offer waiting for an answer.")
                return
            error = self.validate_offer(o, check_turn=True)
            if error:
                await self.update_panel(interaction, f"❌ {error}")
                return
            o.expires = time.monotonic() + TRADE_TIMEOUT
            self.offer = o
            p, q = self.by_id(o.proposer), self.by_id(o.partner)
            self.note(f"🤝 {p.token} **{clean(p.name)}** made {q.token} **{clean(q.name)}** a trade offer.")
            await self.push(None)
            await self.update_panel(interaction, f"📨 Offer sent — it's waiting in **{clean(q.name)}**'s private panel.")

    async def on_offer_answer(self, interaction: discord.Interaction, outcome: str) -> None:
        """outcome: accept | decline | cancel"""
        async with self.lock:
            o = self.live_offer()
            uid = interaction.user.id
            if o is None:
                await self.update_panel(interaction, "⌛ That offer is no longer open.")
                return
            if outcome in ("accept", "decline") and uid != o.partner:
                await self.update_panel(interaction, "Only the player this offer was made to can answer it.")
                return
            if outcome == "cancel" and uid != o.proposer:
                await self.update_panel(interaction, "Only the player who made the offer can withdraw it.")
                return
            p, q = self.by_id(o.proposer), self.by_id(o.partner)
            if outcome == "accept":
                error = self.validate_offer(o, check_turn=False)
                if error:
                    status = f"❌ Deal void — {error}"
                else:
                    for s in o.give_props:
                        self.owner[s] = q.user_id
                    for s in o.get_props:
                        self.owner[s] = p.user_id
                    p.cash += o.get_cash - o.give_cash
                    q.cash += o.give_cash - o.get_cash
                    status = "✅ Deal done!"
                    self.note(f"🤝 {p.token} **{clean(p.name)}** and {q.token} **{clean(q.name)}** made a trade.",
                              sticky=True)
            elif outcome == "decline":
                status = "❌ You declined the offer."
                self.note(f"🤝 {q.token} **{clean(q.name)}** declined {p.token} **{clean(p.name)}**'s offer.",
                          sticky=True)
            else:
                status = "↩️ Offer withdrawn."
            self.offer = None
            if self.phase in ("roll", "buy"):
                await self.push(None)
            await self.update_panel(interaction, status)

    # ------------------------------ resign / idle ------------------------
    async def on_resign_ask(self, interaction: discord.Interaction) -> None:
        if self.phase not in ("roll", "buy") or self.find(interaction.user.id) is None:
            await self.update_panel(interaction, "That game is already over.")
            return
        e = discord.Embed(title="🏳️ Leave the game?", color=0xE74C3C,
                          description="Your properties go back to the bank and you're out.")
        await interaction.response.edit_message(embed=e, view=ResignView(self))

    async def on_resign_yes(self, interaction: discord.Interaction) -> None:
        async with self.lock:
            p = self.find(interaction.user.id)
            if self.phase not in ("roll", "buy") or p is None:
                await self.update_panel(interaction, "That game is already over.")
                return
            self.remove_player(p)
            await self.commit(None)
            e = discord.Embed(title="🏳️ You left the game", color=self.theme["color"])
            await interaction.response.edit_message(embed=e, view=None)

    def remove_player(self, p: Player) -> None:
        was_current = self.current is p
        self.go_bankrupt(p, None, forfeit=True)
        if self.offer is not None and p.user_id in (self.offer.proposer, self.offer.partner):
            self.offer = None
        if was_current and len(self.active()) > 1:
            self.end_turn()

    async def on_turn_timeout(self, token: int) -> None:
        async with self.lock:
            if self.phase not in ("roll", "buy") or token != self.token:
                return
            p = self.current
            assert p is not None
            p.idle += 1
            if p.idle >= IDLE_STRIKES:
                self.note(f"💤 {p.token} **{clean(p.name)}** was away too long.")
                self.remove_player(p)
                await self.commit(None)
                return
            self.note(f"⏰ {p.token} **{clean(p.name)}** ran out of time (strike {p.idle}/{IDLE_STRIKES}) "
                      "— playing automatically.")
            if self.phase == "buy":
                self.resolve_buy(p, False)
            elif p.jailed:
                if p.jail_cards:
                    p.jail_cards -= 1
                    p.jailed = False
                    self.deck.insert(0, JAILCARD_INDEX)
                    self.note(f"🃏 {p.token} used a Get-Out-of-Jail card.")
                    self.do_roll(p, auto=True)
                else:
                    self.jail_roll(p, auto=True)
            else:
                self.do_roll(p, auto=True)
            await self.commit(None)

    # ------------------------------ game end -----------------------------
    async def finish(self, outcome: str) -> None:
        """End the game. Never takes self.lock (callers already hold it)."""
        self.phase = "over"
        self.offer = None
        rated = True
        ranking: list[list[int]] = []
        if outcome == "last":
            survivors = self.active()
            winner = survivors[0] if survivors else None
            if winner is None:
                self.result_text = "🤝 Nobody is left standing."
                rated = False
            else:
                rated = not self.last_exit_was_forfeit
                self.result_text = (f"🏆 {winner.token} <@{winner.user_id}> owns the city and **wins**!"
                                    if rated else
                                    f"🏆 {winner.token} <@{winner.user_id}> wins — everyone else left. (Unrated)")
                ranking = [[winner.user_id]] + [[p.user_id] for p in reversed(self.bankrupt_order)
                                                if p.user_id != winner.user_id]
        else:
            worth = {p.user_id: self.net_worth(p) for p in self.active()}
            groups: dict[int, list[int]] = {}
            for uid, w in worth.items():
                groups.setdefault(w, []).append(uid)
            ranking = [groups[w] for w in sorted(groups, reverse=True)]
            ranking += [[p.user_id] for p in reversed(self.bankrupt_order)]
            top = ranking[0]
            names = ", ".join(f"<@{u}>" for u in top)
            lines = "\n".join(f"{self.by_id(u).token} <@{u}> — {money(w)}"
                              for u, w in sorted(worth.items(), key=lambda kv: -kv[1]))
            self.result_text = (f"⏱️ **{MAX_ROUNDS} rounds are up!** Richest net worth wins: 🏆 {names}\n{lines}")
        try:
            if rated and len(ranking) >= 1 and sum(len(g) for g in ranking) >= 2:
                changes = await self.console.record_match(
                    self.launch.guild_id, self.launch.channel_id, GAME_KEY, ranking,
                    pro=self.launch.pro)
                if changes and self.launch.pro:
                    self.elo_line = "\n📈 **ELO:** " + " · ".join(
                        f"<@{uid}> {old:.0f} → {new:.0f}" for uid, (old, new) in changes.items())
        except Exception:
            log.exception("Could not record the Property Tycoon result")
        finally:
            self.release()
        await self.push(None)


# ===========================================================================
# Views
# ===========================================================================
class LobbyView(GameView):
    def __init__(self, game: TycoonGame, token: int):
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


class TurnView(GameView):
    """The board message's ONLY control: the same [My Controls] button for everybody."""

    def __init__(self, game: TycoonGame, token: int):
        super().__init__(timeout=TURN_TIMEOUT)
        self.game = game
        self.token = token
        self.add_item(ActionButton(game.open_panel, label="My Controls", emoji="🎮",
                                   style=discord.ButtonStyle.primary))

    async def on_timeout(self) -> None:
        await self.game.on_turn_timeout(self.token)


class MainPanel(GameView):
    """Private panel. Turn buttons exist ONLY when it is your turn; offer buttons only for
    the two people involved in a pending trade."""

    def __init__(self, game: TycoonGame, token: int, p: Player, mine: bool, offer: Optional[TradeOffer]):
        super().__init__(timeout=PANEL_TIMEOUT)
        if mine:
            if game.phase == "buy" and game.pending_buy is not None:
                sq = SQUARES[game.pending_buy]
                self.add_item(ActionButton(lambda i: game.on_buy(i, token, True),
                                           label=f"Buy {sq.name} — {money(sq.price)}"[:80], emoji="💰",
                                           style=discord.ButtonStyle.success, disabled=p.cash < sq.price, row=0))
                self.add_item(ActionButton(lambda i: game.on_buy(i, token, False), label="Pass",
                                           emoji="⏭️", style=discord.ButtonStyle.secondary, row=0))
            else:
                if p.jailed:
                    self.add_item(ActionButton(lambda i: game.on_roll(i, token), label="Roll for Doubles",
                                               emoji="🎲", style=discord.ButtonStyle.primary, row=0))
                    self.add_item(ActionButton(lambda i: game.on_pay_fine(i, token),
                                               label=f"Pay {money(JAIL_FEE)}", emoji="💵",
                                               style=discord.ButtonStyle.secondary,
                                               disabled=p.cash < JAIL_FEE, row=0))
                    self.add_item(ActionButton(lambda i: game.on_use_card(i, token), label="Use Card",
                                               emoji="🃏", style=discord.ButtonStyle.secondary,
                                               disabled=p.jail_cards < 1, row=0))
                else:
                    self.add_item(ActionButton(lambda i: game.on_roll(i, token), label="Roll Dice",
                                               emoji="🎲", style=discord.ButtonStyle.primary, row=0))
                self.add_item(ActionButton(lambda i: game.on_upgrade_open(i, token), label="Upgrade",
                                           emoji="🏗️", style=discord.ButtonStyle.secondary, row=1))
                self.add_item(ActionButton(lambda i: game.on_trade_open(i, token), label="Trade",
                                           emoji="🤝", style=discord.ButtonStyle.secondary, row=1))
        if offer is not None:
            if offer.partner == p.user_id:
                self.add_item(ActionButton(lambda i: game.on_offer_answer(i, "accept"), label="Accept offer",
                                           emoji="✅", style=discord.ButtonStyle.success, row=2))
                self.add_item(ActionButton(lambda i: game.on_offer_answer(i, "decline"), label="Decline",
                                           emoji="❌", style=discord.ButtonStyle.danger, row=2))
            elif offer.proposer == p.user_id:
                self.add_item(ActionButton(lambda i: game.on_offer_answer(i, "cancel"), label="Withdraw offer",
                                           emoji="↩️", style=discord.ButtonStyle.secondary, row=2))
        self.add_item(ActionButton(game.on_resign_ask, label="Resign", emoji="🏳️",
                                   style=discord.ButtonStyle.secondary, row=3))


class UpgradeSelect(discord.ui.Select):
    def __init__(self, game: TycoonGame, token: int, options: list[discord.SelectOption]):
        super().__init__(placeholder="Choose a district to upgrade…", options=options)
        self.game = game
        self.token = token

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.game.do_upgrade(interaction, self.token, int(self.values[0]))


class UpgradeView(GameView):
    def __init__(self, game: TycoonGame, token: int, options: list[discord.SelectOption]):
        super().__init__(timeout=PANEL_TIMEOUT)
        self.add_item(UpgradeSelect(game, token, options))
        self.add_item(ActionButton(game.on_back, label="Back", emoji="↩️",
                                   style=discord.ButtonStyle.secondary, row=1))


class PartnerSelect(discord.ui.Select):
    def __init__(self, game: TycoonGame, token: int, partners: list[Player]):
        options = [discord.SelectOption(label=f"{p.name}"[:100], value=str(p.user_id), emoji=p.token,
                                        description=f"{money(p.cash)} · {len(game.owned_by(p.user_id))} deeds")
                   for p in partners]
        super().__init__(placeholder="Pick a trading partner…", options=options)
        self.game = game
        self.token = token

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.game.on_trade_partner(interaction, self.token, int(self.values[0]))


class PartnerView(GameView):
    def __init__(self, game: TycoonGame, token: int, partners: list[Player]):
        super().__init__(timeout=PANEL_TIMEOUT)
        self.add_item(PartnerSelect(game, token, partners))
        self.add_item(ActionButton(game.on_back, label="Back", emoji="↩️",
                                   style=discord.ButtonStyle.secondary, row=1))


class TradeBuilderView(GameView):
    """Up to four select menus (properties + cash for each side) and Send / Back."""

    def __init__(self, game: TycoonGame, token: int, p: Player, q: Player):
        super().__init__(timeout=PANEL_TIMEOUT)
        self.game = game
        self.token = token
        self.p, self.q = p, q
        self.give_props: list[int] = []
        self.get_props: list[int] = []
        self.give_cash = 0
        self.get_cash = 0
        row = 0
        for owner, attr, label in ((p, "give_props", "Properties YOU give"),
                                   (q, "get_props", f"Properties {q.name} gives")):
            props = game.tradable(owner.user_id)[:25]
            if props:
                self.add_item(PropSelect(self, attr, label[:100], props, row))
                row += 1
        for owner, attr, label in ((p, "give_cash", "Cash YOU give"), (q, "get_cash", f"Cash {q.name} gives")):
            self.add_item(CashSelect(self, attr, label[:100], owner.cash, row))
            row += 1
        self.add_item(ActionButton(self.send, label="Send Offer", emoji="📨",
                                   style=discord.ButtonStyle.success, row=min(row, 4)))
        self.add_item(ActionButton(game.on_back, label="Back", emoji="↩️",
                                   style=discord.ButtonStyle.secondary, row=min(row, 4)))

    async def send(self, interaction: discord.Interaction) -> None:
        offer = TradeOffer(self.p.user_id, self.q.user_id, list(self.give_props), list(self.get_props),
                           self.give_cash, self.get_cash)
        await self.game.send_offer(interaction, self.token, offer)


class PropSelect(discord.ui.Select):
    def __init__(self, builder: TradeBuilderView, attr: str, label: str, props: list[int], row: int):
        options = [discord.SelectOption(label=SQUARES[s].name[:100], value=str(s), emoji=SQUARES[s].emoji,
                                        description=(GROUPS[SQUARES[s].group].name if SQUARES[s].group
                                                     else SQUARES[s].kind.title()))
                   for s in props]
        super().__init__(placeholder=label, options=options, min_values=0, max_values=len(options), row=row)
        self.builder = builder
        self.attr = attr

    async def callback(self, interaction: discord.Interaction) -> None:
        setattr(self.builder, self.attr, [int(v) for v in self.values])
        await interaction.response.defer()


class CashSelect(discord.ui.Select):
    def __init__(self, builder: TradeBuilderView, attr: str, label: str, cash: int, row: int):
        amounts = [a for a in CASH_STEPS if a <= cash] or [0]
        options = [discord.SelectOption(label=money(a), value=str(a), default=(a == 0)) for a in amounts]
        super().__init__(placeholder=f"{label}: $0", options=options, row=row)
        self.builder = builder
        self.attr = attr

    async def callback(self, interaction: discord.Interaction) -> None:
        setattr(self.builder, self.attr, int(self.values[0]))
        await interaction.response.defer()


class ResignView(GameView):
    def __init__(self, game: TycoonGame):
        super().__init__(timeout=120)
        self.add_item(ActionButton(game.on_resign_yes, label="Yes, leave the game", emoji="🏳️",
                                   style=discord.ButtonStyle.danger))
        self.add_item(ActionButton(game.on_back, label="Back", emoji="↩️",
                                   style=discord.ButtonStyle.secondary))


# ===========================================================================
# Cartridge entry point (see the CARTRIDGE CONTRACT at the top of main.py)
# ===========================================================================
async def start(interaction: discord.Interaction, console: Any, launch: Any,
                **_: Any) -> bool:
    channel = interaction.channel
    if channel is None:
        await console.reply(interaction, content="🏙️ Property Tycoon needs a server channel.")
        return False
    game = TycoonGame(console, launch, channel, interaction.user)
    if not await game.open():
        await console.reply(
            interaction,
            content="⚠️ I couldn't post in this channel. I need **Send Messages** and "
                    "**Embed Links** here.")
        return False
    await console.reply(interaction, content="🏙️ Lobby posted! Waiting for players to join…")
    return True
