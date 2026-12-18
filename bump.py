"""
💥 BUMP! cartridge — games/bump.py
=============================================================================
A 4-pawn race for 2–4 players. Draw a card, pick a pawn, bump your rivals
back to Start, and be the first to bring all four pawns Home.

THE TRACK
  A 60-square loop (numbered 1-60, shown 10 per row; after 60 it wraps to 1).
  Every colour has its own Start square. Each pawn travels almost a full lap,
  then turns into its own private 5-square Safe Zone and finishes on Home.
  Nobody can bump a pawn that is in its Safe Zone or Home.

THE DECK (60 cards, reshuffled when empty)
  1–12   Move ONE pawn exactly that many squares forward. You can jump over
         other pawns, but you can't land on your own. Landing on a rival bumps
         it back to ITS Start. Reaching Home needs the exact count.
         (A 2 also lets you draw again.)
  Start  Bring a pawn out of Start onto your Start square (bumping any rival
         standing there). If you can't, move any pawn 1 square instead.
  Swap   Trade places with a rival pawn — both must be out on the main track.
  Bump!  Take a pawn from your Start and drop it right ON a rival pawn,
         sending that pawn back to its Start.
  No legal move? The turn simply passes.

CONTROLS
  Only two kinds of buttons ever exist: [🃏 Draw Card] and the pawn choices for
  the card you drew. Every state change swaps in a brand-new view with a fresh
  token, so a stale tap can never act.

IDLE PLAYERS
  2-minute turn clock. The console plays a random legal move for a player who
  doesn't act; three missed turns in a row removes them (a forfeit win is never
  rated).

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

log = logging.getLogger("gamebot.bump")

GAME_KEY = "bump"
GAME_NAME = "Bump!"

MIN_PLAYERS = 2
MAX_PLAYERS = 4
PAWNS = 4
TRACK = 60                      # squares on the main loop
START_SQ = (4, 19, 34, 49)      # board index of each seat's Start square
LAST_TRACK = 58                 # last progress step that is still on the main loop
SAFE_FIRST = 59                 # progress 59..63 = the five Safe Zone squares
HOME = 64                       # progress 64 = Home
LOBBY_TIMEOUT = 10 * 60
TURN_TIMEOUT = 120
IDLE_STRIKES = 3
LOG_LINES = 6

COLORS = (
    {"name": "Red", "dot": "🔴", "start": "🟥"},
    {"name": "Blue", "dot": "🔵", "start": "🟦"},
    {"name": "Yellow", "dot": "🟡", "start": "🟨"},
    {"name": "Green", "dot": "🟢", "start": "🟩"},
)

THEMES: dict[str, dict[str, Any]] = {
    "classic": {"tiles": ("⬜", "⬛"), "color": 0xF1C40F, "label": "Classic Retro"},
    "neon": {"tiles": ("🟦", "🟪"), "color": 0x00E5FF, "label": "Neon Cyber"},
    "midnight": {"tiles": ("🟫", "⬛"), "color": 0x273248, "label": "Midnight Dark"},
}


def get_theme(key: str) -> dict[str, Any]:
    return THEMES.get(key, THEMES["classic"])


def build_deck() -> list[str]:
    deck = [str(n) for n in range(1, 13) for _ in range(4)]
    deck += ["start"] * 4 + ["swap"] * 4 + ["bump"] * 4
    return deck


def card_label(card: str) -> str:
    return {"start": "Start", "swap": "Swap", "bump": "Bump!"}.get(card, card)


CARD_HELP = {
    "start": "bring a pawn out of Start (or move any pawn 1 square)",
    "swap": "trade places with a rival pawn on the track",
    "bump": "drop a pawn from Start onto a rival pawn and bump it home",
    "2": "move 2 squares, then draw again",
}


def pos_text(seat: int, prog: int) -> str:
    if prog < 0:
        return "Start"
    if prog >= HOME:
        return "Home"
    if prog >= SAFE_FIRST:
        return f"Safe {prog - LAST_TRACK}"
    return f"sq {(START_SQ[seat] + prog) % TRACK + 1}"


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
        log.exception("Bump view error", exc_info=error)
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
    seat: int = 0
    pawns: list[int] = field(default_factory=lambda: [-1] * PAWNS)
    idle: int = 0
    removed: bool = False

    @property
    def color(self) -> dict[str, str]:
        return COLORS[self.seat]

    @property
    def home(self) -> int:
        return sum(1 for p in self.pawns if p == HOME)


@dataclass
class Move:
    kind: str                       # move | enter | swap | bump
    pawn: int                       # which of the mover's pawns
    dest: int                       # the mover's new progress
    target: Optional[tuple[int, int]] = None   # (player index, pawn) for swap / bump
    other: int = 0                  # swap: the rival pawn's new progress


@dataclass
class Option:
    label: str
    action: str                     # move | own | back
    ref: Any = None
    style: discord.ButtonStyle = discord.ButtonStyle.primary


# ===========================================================================
# The game session
# ===========================================================================
class BumpGame:
    def __init__(self, console: Any, launch: Any, channel: Any, host: Any):
        self.console = console
        self.launch = launch
        self.channel = channel
        self.host_id: int = host.id
        self.theme = get_theme(launch.theme)
        self.players: list[Player] = [Player(host.id, host.display_name)]
        self.all_players: list[Player] = []
        self.phase = "lobby"                      # lobby | draw | choose | over
        self.message: Optional[discord.Message] = None
        self.view: Optional[discord.ui.View] = None
        self.token = 0
        self.lock = asyncio.Lock()
        self.rng = random.Random()
        self.deck: list[str] = []
        self.turn = 0
        self.card: Optional[str] = None
        self.moves: list[Move] = []
        self.stage = "pick"                       # pick | swap_own | swap_target
        self.pending_pawn: Optional[int] = None
        self.options: list[Option] = []
        self.log: deque[str] = deque(maxlen=LOG_LINES)
        self.result_text = ""
        self.elo_line = ""

    # ------------------------------ helpers ------------------------------
    @property
    def current(self) -> Optional[Player]:
        if self.phase not in ("draw", "choose") or not self.players:
            return None
        return self.players[self.turn]

    def find(self, user_id: int) -> Optional[Player]:
        return next((p for p in self.players if p.user_id == user_id and not p.removed), None)

    def note(self, line: str) -> None:
        self.log.append(line)

    def release(self) -> None:
        self.console.release(self.launch.channel_id, self.launch.game_id)

    def who(self, p: Player) -> str:
        return f"{p.color['dot']} **{clean(p.name)}**"

    def idx_of(self, p: Player, prog: int) -> int:
        return (START_SQ[p.seat] + prog) % TRACK

    def occupant(self, idx: int) -> Optional[tuple[int, int]]:
        for pi, pl in enumerate(self.players):
            if pl.removed:
                continue
            for wi, prog in enumerate(pl.pawns):
                if 0 <= prog <= LAST_TRACK and self.idx_of(pl, prog) == idx:
                    return pi, wi
        return None

    def victim_at(self, pi: int, prog: int) -> Optional[tuple[int, int]]:
        """The RIVAL pawn that would be bumped by landing on `prog` (or None)."""
        if not 0 <= prog <= LAST_TRACK:
            return None
        occ = self.occupant(self.idx_of(self.players[pi], prog))
        return occ if occ is not None and occ[0] != pi else None

    # ----------------------------- legal moves ---------------------------
    def step_moves(self, pi: int, n: int) -> list[Move]:
        pl = self.players[pi]
        out: list[Move] = []
        for wi, prog in enumerate(pl.pawns):
            if prog < 0 or prog >= HOME:
                continue
            dest = prog + n
            if dest > HOME:
                continue
            if dest <= LAST_TRACK:
                occ = self.occupant(self.idx_of(pl, dest))
                if occ is not None and occ[0] == pi:
                    continue
            elif dest != HOME and dest in pl.pawns:
                continue
            out.append(Move("move", wi, dest))
        return out

    def enter_moves(self, pi: int) -> list[Move]:
        pl = self.players[pi]
        wi = next((i for i, p in enumerate(pl.pawns) if p == -1), None)
        if wi is None:
            return []
        occ = self.occupant(START_SQ[pl.seat])
        if occ is not None and occ[0] == pi:
            return []
        return [Move("enter", wi, 0)]

    def swap_moves(self, pi: int) -> list[Move]:
        pl = self.players[pi]
        out: list[Move] = []
        for wi, prog in enumerate(pl.pawns):
            if not 0 <= prog <= LAST_TRACK:
                continue
            my_idx = self.idx_of(pl, prog)
            for oi, op in enumerate(self.players):
                if oi == pi or op.removed:
                    continue
                for ow, oprog in enumerate(op.pawns):
                    if not 0 <= oprog <= LAST_TRACK:
                        continue
                    t_idx = self.idx_of(op, oprog)
                    mine = (t_idx - START_SQ[pl.seat]) % TRACK
                    theirs = (my_idx - START_SQ[op.seat]) % TRACK
                    if mine > LAST_TRACK or theirs > LAST_TRACK:
                        continue
                    out.append(Move("swap", wi, mine, (oi, ow), theirs))
        return out

    def bump_moves(self, pi: int) -> list[Move]:
        pl = self.players[pi]
        wi = next((i for i, p in enumerate(pl.pawns) if p == -1), None)
        if wi is None:
            return []
        out: list[Move] = []
        for oi, op in enumerate(self.players):
            if oi == pi or op.removed:
                continue
            for ow, oprog in enumerate(op.pawns):
                if not 0 <= oprog <= LAST_TRACK:
                    continue
                mine = (self.idx_of(op, oprog) - START_SQ[pl.seat]) % TRACK
                if mine > LAST_TRACK:
                    continue
                out.append(Move("bump", wi, mine, (oi, ow)))
        return out

    def legal_moves(self, card: str, pi: int) -> list[Move]:
        if card == "start":
            return self.enter_moves(pi) or self.step_moves(pi, 1)
        if card == "swap":
            return self.swap_moves(pi)
        if card == "bump":
            return self.bump_moves(pi)
        return self.step_moves(pi, int(card))

    # ------------------------------- applying ----------------------------
    def apply(self, pi: int, mv: Move) -> str:
        pl = self.players[pi]
        me = self.who(pl)
        if mv.kind == "swap":
            assert mv.target is not None
            oi, ow = mv.target
            op = self.players[oi]
            pl.pawns[mv.pawn], op.pawns[ow] = mv.dest, mv.other
            return f"🔀 {me} swapped places with {self.who(op)}'s pawn #{ow + 1}!"
        victim = mv.target if mv.kind == "bump" else self.victim_at(pi, mv.dest)
        before = pl.pawns[mv.pawn]
        pl.pawns[mv.pawn] = mv.dest
        if mv.kind == "enter":
            text = f"🚪 {me} brought pawn #{mv.pawn + 1} out of Start"
        elif mv.kind == "bump":
            text = f"💥 {me} dropped pawn #{mv.pawn + 1} onto a rival"
        elif mv.dest == HOME:
            text = f"🏁 {me}'s pawn #{mv.pawn + 1} is **Home**"
        elif mv.dest >= SAFE_FIRST:
            text = f"🛡️ {me}'s pawn #{mv.pawn + 1} → {pos_text(pl.seat, mv.dest)}"
        else:
            text = f"➡️ {me}'s pawn #{mv.pawn + 1}: {pos_text(pl.seat, before)} → {pos_text(pl.seat, mv.dest)}"
        if victim is not None:
            vi, vw = victim
            vp = self.players[vi]
            vp.pawns[vw] = -1
            text += f" — **BUMP!** {self.who(vp)}'s pawn #{vw + 1} goes back to Start"
        return text

    # ------------------------------- turn flow ---------------------------
    def active_indices(self) -> list[int]:
        return [i for i, p in enumerate(self.players) if not p.removed]

    def end_turn(self) -> None:
        n = len(self.players)
        for step in range(1, n + 1):
            nxt = (self.turn + step) % n
            if not self.players[nxt].removed:
                self.turn = nxt
                break
        self.phase = "draw"
        self.card = None
        self.moves = []
        self.stage = "pick"
        self.pending_pawn = None

    def begin_draw(self) -> None:
        pi = self.turn
        pl = self.players[pi]
        if not self.deck:
            self.deck = build_deck()
            self.rng.shuffle(self.deck)
            self.note("🔄 The deck ran out and was reshuffled.")
        card = self.deck.pop()
        self.card = card
        moves = self.legal_moves(card, pi)
        self.note(f"🃏 {self.who(pl)} drew **{card_label(card)}**"
                  + (f" — {CARD_HELP[card]}" if card in CARD_HELP else ""))
        if not moves:
            self.note("😶 No legal move — the turn passes.")
            self.end_turn()
            return
        self.moves = moves
        self.phase = "choose"
        self.stage = "swap_own" if card == "swap" else "pick"
        self.pending_pawn = None

    def after_move(self, pi: int, card: str) -> bool:
        """Returns True when the mover has just won."""
        pl = self.players[pi]
        if pl.home == PAWNS:
            return True
        if card == "2":
            self.note(f"🎲 {self.who(pl)} played a 2 — draw again!")
            self.phase = "draw"
            self.card = None
            self.moves = []
            self.stage = "pick"
        else:
            self.end_turn()
        return False

    def build_options(self) -> list[Option]:
        pl = self.players[self.turn]
        opts: list[Option] = []
        if self.stage == "swap_own":
            seen: list[int] = []
            for mv in self.moves:
                if mv.pawn not in seen:
                    seen.append(mv.pawn)
            for wi in seen:
                opts.append(Option(f"#{wi + 1} on {pos_text(pl.seat, pl.pawns[wi])}", "own", wi))
            return opts
        if self.stage == "swap_target":
            for mv in self.moves:
                if mv.pawn == self.pending_pawn and mv.target is not None:
                    oi, ow = mv.target
                    op = self.players[oi]
                    opts.append(Option(f"{op.color['dot']} #{ow + 1} on {pos_text(op.seat, op.pawns[ow])}",
                                       "move", mv, discord.ButtonStyle.danger))
            opts.append(Option("Back", "back", None, discord.ButtonStyle.secondary))
            return opts
        for mv in self.moves:
            if mv.kind == "bump":
                assert mv.target is not None
                oi, ow = mv.target
                op = self.players[oi]
                label = f"💥 {op.color['dot']} #{ow + 1} on {pos_text(op.seat, op.pawns[ow])}"
                opts.append(Option(label, "move", mv, discord.ButtonStyle.danger))
                continue
            frm = pos_text(pl.seat, pl.pawns[mv.pawn])
            label = f"#{mv.pawn + 1}: {frm} → {pos_text(pl.seat, mv.dest)}"
            hit = self.victim_at(self.turn, mv.dest)
            if hit is not None:
                label += " 💥"
            opts.append(Option(label, "move", mv,
                               discord.ButtonStyle.danger if hit is not None
                               else discord.ButtonStyle.success if mv.dest == HOME
                               else discord.ButtonStyle.primary))
        return opts

    # ------------------------------ rendering ----------------------------
    def render_board(self) -> str:
        tiles = self.theme["tiles"]
        occ: dict[int, Player] = {}
        for pl in self.players:
            if pl.removed:
                continue
            for prog in pl.pawns:
                if 0 <= prog <= LAST_TRACK:
                    occ[self.idx_of(pl, prog)] = pl
        marks = {START_SQ[p.seat]: p for p in self.players if not p.removed}
        lines = []
        for row in range(TRACK // 10):
            cells = []
            for col in range(10):
                idx = row * 10 + col
                if idx in occ:
                    cells.append(occ[idx].color["dot"])
                elif idx in marks:
                    cells.append(marks[idx].color["start"])
                else:
                    cells.append(tiles[idx % 2])
            lines.append(f"`{row * 10 + 1:>2}` " + "".join(cells))
        return "\n".join(lines)

    def pawn_line(self, pl: Player) -> str:
        cur = self.current
        pointer = "👉" if pl is cur else "▫️"
        if pl.removed:
            return f"💤 {pl.color['dot']} <@{pl.user_id}> — left the game"
        start = sum(1 for p in pl.pawns if p == -1)
        bits = []
        for wi, prog in enumerate(pl.pawns):
            if 0 <= prog < HOME:
                bits.append(f"#{wi + 1}@{pos_text(pl.seat, prog).replace('sq ', '')}")
        where = " ".join(bits) if bits else "—"
        return (f"{pointer} {pl.color['dot']} <@{pl.user_id}> — 🏠 **{pl.home}/{PAWNS}** · "
                f"Start {start} · {where}")

    def embed(self) -> discord.Embed:
        e = discord.Embed(title=f"💥 {GAME_NAME}", color=self.theme["color"])
        footer = f"Theme: {self.theme['label']}"
        if self.phase == "lobby":
            e.description = (
                f"<@{self.host_id}> opened a game — **{MIN_PLAYERS}–{MAX_PLAYERS} players**.\n\n"
                "🃏 Draw a card, move a pawn, **bump** your rivals back to Start.\n"
                "🛡️ Get all four pawns around the loop, up your Safe Zone and **Home** first.\n"
                "Cards: **1–12**, **Start**, **Swap** and **Bump!**\n\n"
                "Tap **Join** to take a seat. The host taps **Start Game** when everyone is in.")
            roster = "\n".join(
                f"{COLORS[i]['dot']} <@{p.user_id}>{' · host' if p.user_id == self.host_id else ''}"
                for i, p in enumerate(self.players))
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
            e.add_field(name="Players", value="\n".join(self.pawn_line(p) for p in self.players),
                        inline=False)
            cur = self.current
            if cur is not None:
                if self.phase == "draw":
                    todo = "tap **🃏 Draw Card**"
                elif self.stage == "swap_own":
                    todo = "**Swap!** choose which of YOUR pawns to swap"
                elif self.stage == "swap_target":
                    todo = "**Swap!** choose the rival pawn to swap with"
                else:
                    todo = f"you drew **{card_label(self.card or '')}** — choose a pawn"
                e.add_field(name="🎯 Turn", value=f"{cur.color['dot']} <@{cur.user_id}> — {todo}",
                            inline=False)
            e.add_field(name="Last moves", value="\n".join(self.log) or "—", inline=False)
            footer += " · left number = first square of each row · ⬛/⬜ tiles are the track"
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
            log.exception("Could not post the Bump! lobby")
            return False
        return True

    async def push(self, interaction: Optional[discord.Interaction] = None) -> None:
        self.token += 1
        old, self.view = self.view, None
        if self.phase == "lobby":
            self.view = LobbyView(self, self.token)
        elif self.phase == "draw":
            self.view = DrawView(self, self.token)
        elif self.phase == "choose":
            self.options = self.build_options()
            self.view = ChooseView(self, self.token, self.options)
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
            log.warning("Could not edit the Bump! message", exc_info=True)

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
                await deny(interaction, "You're already seated — wait for the host to start!")
                return
            if len(self.players) >= MAX_PLAYERS:
                await deny(interaction, "🚫 The lobby is full.")
                return
            self.players.append(Player(user.id, user.display_name))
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
            self.rng.shuffle(self.players)                       # random turn order
            seats = (0, 2) if len(self.players) == 2 else tuple(range(len(self.players)))
            for pl, seat in zip(self.players, seats):
                pl.seat = seat
            self.all_players = list(self.players)
            self.deck = build_deck()
            self.rng.shuffle(self.deck)
            self.turn = 0
            self.phase = "draw"
            order = " → ".join(self.who(p) for p in self.players)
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

    # ------------------------------ gameplay -----------------------------
    def check_turn(self, interaction: discord.Interaction, token: int, phase: str) -> Optional[str]:
        """Returns a refusal message, or None when the tap is allowed."""
        if self.phase != phase or token != self.token:
            return "⌛ Those buttons are out of date — use the newest board."
        cur = self.current
        assert cur is not None
        if interaction.user.id != cur.user_id:
            if self.find(interaction.user.id) is None:
                return "🚫 You're not in this game."
            return f"⏳ Not your turn — waiting on {clean(cur.name)}."
        return None

    async def on_draw(self, interaction: discord.Interaction, token: int) -> None:
        async with self.lock:
            problem = self.check_turn(interaction, token, "draw")
            if problem:
                await deny(interaction, problem)
                return
            self.players[self.turn].idle = 0
            self.begin_draw()
            await self.push(interaction)

    async def on_pick(self, interaction: discord.Interaction, token: int, k: int) -> None:
        async with self.lock:
            problem = self.check_turn(interaction, token, "choose")
            if problem:
                await deny(interaction, problem)
                return
            if not 0 <= k < len(self.options):
                await deny(interaction, "⌛ That choice is out of date.")
                return
            self.players[self.turn].idle = 0
            opt = self.options[k]
            if opt.action == "own":
                self.pending_pawn = opt.ref
                self.stage = "swap_target"
                await self.push(interaction)
                return
            if opt.action == "back":
                self.pending_pawn = None
                self.stage = "swap_own"
                await self.push(interaction)
                return
            await self.play(interaction, opt.ref)

    async def play(self, interaction: Optional[discord.Interaction], mv: Move) -> None:
        """Apply the chosen move, then advance the game. Caller holds the lock."""
        pi = self.turn
        card = self.card or ""
        self.note(self.apply(pi, mv))
        if self.after_move(pi, card):
            await self.finish(interaction, self.players[pi])
        else:
            await self.push(interaction)

    async def on_turn_timeout(self, token: int) -> None:
        async with self.lock:
            if self.phase not in ("draw", "choose") or token != self.token:
                return
            pi = self.turn
            pl = self.players[pi]
            pl.idle += 1
            if pl.idle >= IDLE_STRIKES:
                pl.removed = True
                pl.pawns = [HOME if p == HOME else -1 for p in pl.pawns]
                self.note(f"💤 {self.who(pl)} was away too long and left the game.")
                left = self.active_indices()
                if len(left) == 1:
                    await self.finish(None, self.players[left[0]], rated=False,
                                      reason="all the other players left")
                    return
                self.end_turn()
                await self.push(None)
                return
            self.note(f"⏰ {self.who(pl)} ran out of time (strike {pl.idle}/{IDLE_STRIKES}) "
                      "— playing automatically.")
            if self.phase == "draw":
                self.begin_draw()
            if self.phase == "choose":
                await self.play(None, self.rng.choice(self.moves))
            else:
                await self.push(None)

    # ------------------------------ game end -----------------------------
    async def finish(self, interaction: Optional[discord.Interaction], winner: Player, *,
                     rated: bool = True, reason: str = "") -> None:
        """End the game. Never takes self.lock (callers already hold it)."""
        self.phase = "over"
        if rated:
            self.result_text = f"🏆 {winner.color['dot']} <@{winner.user_id}> got all four pawns Home and **wins**!"
        else:
            self.result_text = (f"🏆 {winner.color['dot']} <@{winner.user_id}> wins by forfeit — "
                                f"{reason}. (Unrated)")
        try:
            others = [p for p in self.all_players if p.user_id != winner.user_id]
            if rated and others:
                groups: dict[int, list[int]] = {}
                for p in others:
                    groups.setdefault(p.home, []).append(p.user_id)
                ranking = [[winner.user_id]] + [groups[h] for h in sorted(groups, reverse=True)]
                changes = await self.console.record_match(
                    self.launch.guild_id, self.launch.channel_id, GAME_KEY, ranking,
                    pro=self.launch.pro)
                if changes and self.launch.pro:
                    self.elo_line = "\n📈 **ELO:** " + " · ".join(
                        f"<@{uid}> {old:.0f} → {new:.0f}" for uid, (old, new) in changes.items())
        except Exception:
            log.exception("Could not record the Bump! result")
        finally:
            self.release()
        await self.push(interaction)


# ===========================================================================
# Views
# ===========================================================================
class LobbyView(GameView):
    def __init__(self, game: BumpGame, token: int):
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


class DrawView(GameView):
    """The only control while waiting for a card: one Draw button."""

    def __init__(self, game: BumpGame, token: int):
        super().__init__(timeout=TURN_TIMEOUT)
        self.game = game
        self.token = token
        self.add_item(ActionButton(lambda i: game.on_draw(i, token), label="Draw Card",
                                   emoji="🃏", style=discord.ButtonStyle.primary))

    async def on_timeout(self) -> None:
        await self.game.on_turn_timeout(self.token)


class ChooseView(GameView):
    """One button per legal pawn choice for the card that was drawn."""

    def __init__(self, game: BumpGame, token: int, options: list[Option]):
        super().__init__(timeout=TURN_TIMEOUT)
        self.game = game
        self.token = token
        for k, opt in enumerate(options[:20]):
            self.add_item(ActionButton(lambda i, k=k: game.on_pick(i, token, k),
                                       label=opt.label[:80], style=opt.style, row=k // 4))

    async def on_timeout(self) -> None:
        await self.game.on_turn_timeout(self.token)


# ===========================================================================
# Cartridge entry point (see the CARTRIDGE CONTRACT at the top of main.py)
# ===========================================================================
async def start(interaction: discord.Interaction, console: Any, launch: Any,
                **_: Any) -> bool:
    channel = interaction.channel
    if channel is None:
        await console.reply(interaction, content="💥 Bump! needs a server channel.")
        return False
    game = BumpGame(console, launch, channel, interaction.user)
    if not await game.open():
        await console.reply(
            interaction,
            content="⚠️ I couldn't post in this channel. I need **Send Messages** and "
                    "**Embed Links** here.")
        return False
    await console.reply(interaction, content="💥 Lobby posted! Waiting for players to join…")
    return True
