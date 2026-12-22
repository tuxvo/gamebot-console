"""
🔤 WORD GRID cartridge — games/wordgrid.py            (⭐ Pro cartridge)
=============================================================================
A crossword-building tile game for 2–4 players on a 15×15 bonus grid.

THE BOARD
  Premium squares: 2L / 3L double & triple LETTER, 2W / 3W double & triple WORD.
  The board is drawn as a real image (colours follow your /theme skin). The
  centre square (H8) is a double-word square and the first word must cover it.

PRIVATE PANELS — no turn buttons in front of the wrong player
  The board message has ONE button, [🔤 My Rack & Moves], the same for everybody.
  It opens a PRIVATE panel (only you can see it) with your rack. On your turn that
  panel also holds [📝 Play Word], [🔄 Exchange] and [⏭ Pass]; when it isn't your
  turn it just says who you're waiting for. Only the board's most recent turn is
  shown under "Last turn" — older plays disappear.

PLAYING A WORD  (the only place anything is typed)
  Tap [📝 Play Word] and fill in the pop-up (it shows your rack too):
     Word       the WHOLE word you are building, including letters already on
                the board that it runs through   e.g.  QUIZ
     Start      the square its first letter sits on                 e.g.  H8
     Direction  A = across (→) or D = down (↓)
  Rules: every word formed — the main word AND every crossword — must be in the
  built-in dictionary; after the first move your word must touch a tile already
  on the board; you may only use tiles from your rack. Blank tiles (?) are used
  automatically when you are missing a letter (a blank scores 0).
  Using all 7 tiles in one turn is a BINGO: +50.

OTHER TURN OPTIONS
  🔄 Exchange   swap tiles for new ones (needs 7+ tiles left in the bag)
  ⏭ Pass       skip your turn
  🏳️ Resign    leave the game (in your panel)

GAME END
  The game ends when a player empties their rack with the bag empty, or after
  six scoreless turns in a row. Leftover tiles are subtracted from each score
  (and added to the player who went out). Highest score wins.

IDLE PLAYERS
  10-minute turn clock; a missed turn is an automatic pass, and three misses in a
  row remove the player (a forfeit win is never rated).

DICTIONARY
  games/words.txt is the ENABLE word list (public domain, ~173k words).

CARTRIDGE CONTRACT: see the docstring at the top of main.py.
=============================================================================
"""
from __future__ import annotations

import asyncio
import io
import logging
import random
import re
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import discord

log = logging.getLogger("gamebot.wordgrid")

GAME_KEY = "wordgrid"
GAME_NAME = "Word Grid"

MIN_PLAYERS = 2
MAX_PLAYERS = 4
SIZE = 15
RACK_SIZE = 7
BINGO_BONUS = 50
SCORELESS_LIMIT = 6
LOBBY_TIMEOUT = 10 * 60
TURN_TIMEOUT = 10 * 60
PANEL_TIMEOUT = 15 * 60
IDLE_STRIKES = 3
LOG_LINES = 5
WORDS_PATH = Path(__file__).with_name("words.txt")

LETTER_VALUES = {
    "A": 1, "B": 3, "C": 3, "D": 2, "E": 1, "F": 4, "G": 2, "H": 4, "I": 1, "J": 8,
    "K": 5, "L": 1, "M": 3, "N": 1, "O": 1, "P": 3, "Q": 10, "R": 1, "S": 1, "T": 1,
    "U": 1, "V": 4, "W": 4, "X": 8, "Y": 4, "Z": 10, "?": 0,
}
DISTRIBUTION = {
    "A": 9, "B": 2, "C": 2, "D": 4, "E": 12, "F": 2, "G": 3, "H": 2, "I": 9, "J": 1,
    "K": 1, "L": 4, "M": 2, "N": 6, "O": 8, "P": 2, "Q": 1, "R": 6, "S": 4, "T": 6,
    "U": 4, "V": 2, "W": 2, "X": 1, "Y": 2, "Z": 1, "?": 2,
}

_TRIPLE_WORD = [(0, 0), (0, 7), (0, 14), (7, 0), (7, 14), (14, 0), (14, 7), (14, 14)]
_DOUBLE_WORD = [(i, i) for i in (1, 2, 3, 4, 10, 11, 12, 13)] + \
               [(i, 14 - i) for i in (1, 2, 3, 4, 10, 11, 12, 13)] + [(7, 7)]
_TRIPLE_LETTER = [(1, 5), (1, 9), (5, 1), (5, 5), (5, 9), (5, 13),
                  (9, 1), (9, 5), (9, 9), (9, 13), (13, 5), (13, 9)]
_DOUBLE_LETTER = [(0, 3), (0, 11), (2, 6), (2, 8), (3, 0), (3, 7), (3, 14), (6, 2), (6, 6),
                  (6, 8), (6, 12), (7, 3), (7, 11), (8, 2), (8, 6), (8, 8), (8, 12), (11, 0),
                  (11, 7), (11, 14), (12, 6), (12, 8), (14, 3), (14, 11)]
PREMIUM: dict[tuple[int, int], str] = {}
for _sq in _TRIPLE_WORD:
    PREMIUM[_sq] = "3W"
for _sq in _DOUBLE_WORD:
    PREMIUM[_sq] = "2W"
for _sq in _TRIPLE_LETTER:
    PREMIUM[_sq] = "3L"
for _sq in _DOUBLE_LETTER:
    PREMIUM[_sq] = "2L"
CENTER = (7, 7)

# Board skins — they follow the /theme choice of whoever opened the game.
THEMES: dict[str, dict[str, Any]] = {
    "classic": {
        "label": "Classic Retro", "color": 0xF1C40F,
        "bg": "#3b2a14", "empty": "#e9dfc3", "grid": "#b7a67c", "2L": "#9fd0ee", "3L": "#3f8ecb",
        "2W": "#f3aaaa", "3W": "#d9453a", "tile": "#f0d28c", "tile_edge": "#9c7428",
        "tile_text": "#2a1b05", "blank_text": "#b3261e", "new_edge": "#ff8a00",
        "label_text": "#f3e9d0", "bonus_text": "#3a2e1a"},
    "neon": {
        "label": "Neon Cyber", "color": 0x00E5FF,
        "bg": "#07071a", "empty": "#14143a", "grid": "#2b2b6b", "2L": "#00a8d6", "3L": "#3b5bff",
        "2W": "#c2278f", "3W": "#ff2d6f", "tile": "#1f1f55", "tile_edge": "#00f0ff",
        "tile_text": "#8dfff0", "blank_text": "#ff7bd5", "new_edge": "#fff200",
        "label_text": "#8dfff0", "bonus_text": "#07071a"},
    "midnight": {
        "label": "Midnight Dark", "color": 0x273248,
        "bg": "#0b0f19", "empty": "#18202f", "grid": "#2a3550", "2L": "#2f5a94", "3L": "#4478c4",
        "2W": "#8a3f63", "3W": "#b5364e", "tile": "#cfd8e6", "tile_edge": "#7d8aa3",
        "tile_text": "#0b0f19", "blank_text": "#b5364e", "new_edge": "#ffd24a",
        "label_text": "#aab6cc", "bonus_text": "#e8edf7"},
}


def get_theme(key: str) -> dict[str, Any]:
    return THEMES.get(key, THEMES["classic"])


# ===========================================================================
# Dictionary
# ===========================================================================
_WORDS: Optional[frozenset[str]] = None


def load_words() -> frozenset[str]:
    """Load (once) and return the built-in word set, upper-cased."""
    global _WORDS
    if _WORDS is None:
        if not WORDS_PATH.exists():
            raise RuntimeError(f"Word list not found at {WORDS_PATH}. Keep games/words.txt "
                               "next to wordgrid.py.")
        with WORDS_PATH.open(encoding="utf-8") as fh:
            _WORDS = frozenset(w for w in (line.strip().upper() for line in fh)
                               if len(w) >= 2 and w.isalpha())
    return _WORDS


# ===========================================================================
# Pure game engine (no Discord in here — fully unit-testable)
# ===========================================================================
@dataclass(frozen=True)
class Tile:
    letter: str
    blank: bool = False

    @property
    def points(self) -> int:
        return 0 if self.blank else LETTER_VALUES[self.letter]


Board = list[list[Optional[Tile]]]


class PlayError(Exception):
    """A move was rejected; the message is shown to the player."""


def new_board() -> Board:
    return [[None] * SIZE for _ in range(SIZE)]


def new_bag(rng: random.Random) -> list[str]:
    bag = [letter for letter, n in DISTRIBUTION.items() for _ in range(n)]
    rng.shuffle(bag)
    return bag


def coord(row: int, col: int) -> str:
    return f"{chr(ord('A') + col)}{row + 1}"


def parse_square(text: str) -> tuple[int, int]:
    """'H8' / 'h 8' / '8H' -> (row, col). Raises PlayError."""
    t = text.strip().upper().replace(" ", "")
    m = re.fullmatch(r"([A-O])(\d{1,2})", t) or re.fullmatch(r"(\d{1,2})([A-O])", t)
    if not m:
        raise PlayError("I couldn't read that start square — use a column letter A–O and a "
                        "row number 1–15, like **H8**.")
    a, b = m.groups()
    letter, number = (a, b) if a.isalpha() else (b, a)
    row = int(number) - 1
    if not 0 <= row < SIZE:
        raise PlayError("Row numbers run from 1 to 15.")
    return row, ord(letter) - ord("A")


def parse_direction(text: str) -> bool:
    """True = across, False = down. Raises PlayError."""
    t = text.strip().upper()
    if t[:1] in ("A", "R", "H", "→"):
        return True
    if t[:1] in ("D", "V", "↓"):
        return False
    raise PlayError("Direction must be **A** (across →) or **D** (down ↓).")


@dataclass
class PlayResult:
    placed: list[tuple[int, int, Tile]]
    words: list[tuple[str, int]]            # every word formed, with its score
    score: int
    bingo: bool
    rack_after: list[str]


def _inb(r: int, c: int) -> bool:
    return 0 <= r < SIZE and 0 <= c < SIZE


def evaluate_play(board: Board, rack: list[str], raw_word: str, row: int, col: int,
                  across: bool, wordset: frozenset[str]) -> PlayResult:
    """Validate and score a move WITHOUT changing the board. Raises PlayError."""
    word = raw_word.strip().upper()
    if not word.isalpha() or not word.isascii():
        raise PlayError("Words can only contain the letters A–Z.")
    if len(word) < 2:
        raise PlayError("A word needs at least 2 letters.")
    dr, dc = (0, 1) if across else (1, 0)
    end_r, end_c = row + dr * (len(word) - 1), col + dc * (len(word) - 1)
    if not (_inb(row, col) and _inb(end_r, end_c)):
        raise PlayError("That word runs off the edge of the board.")
    if _inb(row - dr, col - dc) and board[row - dr][col - dc] is not None:
        raise PlayError("There's already a tile right before your word — include it in the word.")
    if _inb(end_r + dr, end_c + dc) and board[end_r + dr][end_c + dc] is not None:
        raise PlayError("There's already a tile right after your word — include it in the word.")

    placed_cells: list[tuple[int, int, str]] = []
    anchored = False
    for i, ch in enumerate(word):
        r, c = row + dr * i, col + dc * i
        cell = board[r][c]
        if cell is None:
            placed_cells.append((r, c, ch))
        elif cell.letter != ch:
            raise PlayError(f"Square **{coord(r, c)}** already holds **{cell.letter}**, not {ch}.")
        else:
            anchored = True
    if not placed_cells:
        raise PlayError("You must place at least one new tile from your rack.")

    board_empty = all(cell is None for line in board for cell in line)
    if board_empty:
        if CENTER not in {(r, c) for r, c, _ in placed_cells}:
            raise PlayError("The first word must cover the centre square **H8**.")
    elif not anchored:
        touching = any(
            _inb(r + a, c + b) and board[r + a][c + b] is not None
            for r, c, _ in placed_cells for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1)))
        if not touching:
            raise PlayError("Your word must connect to a tile that's already on the board.")

    # Which rack tiles are spent? Real tiles first, blanks only when a letter is missing.
    avail = Counter(rack)
    new: dict[tuple[int, int], Tile] = {}
    used: list[str] = []
    for r, c, ch in placed_cells:
        if avail[ch] > 0:
            avail[ch] -= 1
            new[(r, c)] = Tile(ch, False)
            used.append(ch)
        elif avail["?"] > 0:
            avail["?"] -= 1
            new[(r, c)] = Tile(ch, True)
            used.append("?")
        else:
            raise PlayError(f"You don't have a **{ch}** tile (or a spare blank) for that word.")
    rack_after = list(rack)
    for u in used:
        rack_after.remove(u)

    def get(r: int, c: int) -> Optional[Tile]:
        return new.get((r, c)) or (board[r][c] if _inb(r, c) else None)

    def score_run(cells: list[tuple[int, int]]) -> int:
        total, mult = 0, 1
        for r, c in cells:
            tile = get(r, c)
            assert tile is not None
            pts = tile.points
            if (r, c) in new:
                kind = PREMIUM.get((r, c))
                if kind == "2L":
                    pts *= 2
                elif kind == "3L":
                    pts *= 3
                elif kind == "2W":
                    mult *= 2
                elif kind == "3W":
                    mult *= 3
            total += pts
        return total * mult

    main_cells = [(row + dr * i, col + dc * i) for i in range(len(word))]
    words: list[tuple[str, int]] = [(word, score_run(main_cells))]
    pdr, pdc = dc, dr                                   # perpendicular direction
    for r, c, _ in placed_cells:
        sr, sc = r, c
        while _inb(sr - pdr, sc - pdc) and get(sr - pdr, sc - pdc) is not None:
            sr, sc = sr - pdr, sc - pdc
        cells = [(sr, sc)]
        while _inb(cells[-1][0] + pdr, cells[-1][1] + pdc) and \
                get(cells[-1][0] + pdr, cells[-1][1] + pdc) is not None:
            cells.append((cells[-1][0] + pdr, cells[-1][1] + pdc))
        if len(cells) >= 2:
            text = "".join(get(a, b).letter for a, b in cells)         # type: ignore[union-attr]
            words.append((text, score_run(cells)))

    bad = [w for w, _ in words if w not in wordset]
    if bad:
        shown = ", ".join(f"**{w}**" for w in dict.fromkeys(bad))
        raise PlayError(f"Not in the dictionary: {shown}.")

    bingo = len(placed_cells) == RACK_SIZE
    total = sum(s for _, s in words) + (BINGO_BONUS if bingo else 0)
    placed = [(r, c, new[(r, c)]) for r, c, _ in placed_cells]
    return PlayResult(placed, words, total, bingo, rack_after)


# ===========================================================================
# Board rendering (Pillow image, with a plain-text fallback)
# ===========================================================================
CELL = 44
MARGIN = 34


def _font(size: int):
    from PIL import ImageFont
    try:
        return ImageFont.load_default(size=size)          # Pillow >= 10.1 (scalable)
    except TypeError:
        pass
    for name in ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf", "Arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _centered(draw: Any, cx: float, cy: float, text: str, font: Any, fill: str) -> None:
    l, t, r, b = draw.textbbox((0, 0), text, font=font)
    draw.text((cx - (r - l) / 2 - l, cy - (b - t) / 2 - t), text, font=font, fill=fill)


def render_board_png(board: Board, theme_key: str,
                     highlight: set[tuple[int, int]]) -> bytes:
    from PIL import Image, ImageDraw
    th = get_theme(theme_key)
    side = SIZE * CELL + 2 * MARGIN
    img = Image.new("RGB", (side, side), th["bg"])
    d = ImageDraw.Draw(img)
    f_tile, f_pts = _font(27), _font(12)
    f_bonus, f_label = _font(14), _font(15)
    for i in range(SIZE):
        pos = MARGIN + i * CELL + CELL / 2
        for text, x, y in ((chr(ord("A") + i), pos, MARGIN / 2), (chr(ord("A") + i), pos, side - MARGIN / 2),
                           (str(i + 1), MARGIN / 2, pos), (str(i + 1), side - MARGIN / 2, pos)):
            _centered(d, x, y, text, f_label, th["label_text"])
    for r in range(SIZE):
        for c in range(SIZE):
            x0, y0 = MARGIN + c * CELL, MARGIN + r * CELL
            box = (x0, y0, x0 + CELL - 1, y0 + CELL - 1)
            tile = board[r][c]
            kind = PREMIUM.get((r, c))
            if tile is None:
                d.rectangle(box, fill=th[kind] if kind else th["empty"], outline=th["grid"])
                if (r, c) == CENTER:
                    cx, cy, ro, ri = x0 + CELL / 2, y0 + CELL / 2, 15, 6.5
                    import math
                    pts = [(cx + (ro if k % 2 == 0 else ri) * math.sin(k * math.pi / 5),
                            cy - (ro if k % 2 == 0 else ri) * math.cos(k * math.pi / 5))
                           for k in range(10)]
                    d.polygon(pts, fill=th["bonus_text"])
                elif kind:
                    _centered(d, x0 + CELL / 2, y0 + CELL / 2, kind, f_bonus, th["bonus_text"])
            else:
                edge = th["new_edge"] if (r, c) in highlight else th["tile_edge"]
                d.rounded_rectangle((x0 + 2, y0 + 2, x0 + CELL - 3, y0 + CELL - 3), radius=7,
                                    fill=th["tile"], outline=edge,
                                    width=4 if (r, c) in highlight else 2)
                color = th["blank_text"] if tile.blank else th["tile_text"]
                _centered(d, x0 + CELL / 2 - 1, y0 + CELL / 2 - 2, tile.letter, f_tile, color)
                if not tile.blank:
                    _centered(d, x0 + CELL - 11, y0 + CELL - 11, str(tile.points), f_pts, color)
    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


def render_board_text(board: Board) -> str:
    """Fallback used if Pillow is unavailable: a monospace grid."""
    lines = ["   " + " ".join(f"{chr(ord('A') + c):<2}" for c in range(SIZE))]
    for r in range(SIZE):
        cells = []
        for c in range(SIZE):
            tile = board[r][c]
            if tile is not None:
                cells.append(f"{tile.letter.lower() if tile.blank else tile.letter} ")
            elif (r, c) == CENTER:
                cells.append("* ")
            else:
                cells.append(PREMIUM.get((r, c), ". "))
        lines.append(f"{r + 1:>2} " + " ".join(cells))
    return "```\n" + "\n".join(lines) + "\n```"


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
        log.exception("Word Grid view error", exc_info=error)
        await deny(interaction, "⚠️ Something went wrong — please try that again.")


class ActionButton(discord.ui.Button):
    def __init__(self, action: Callable[[discord.Interaction], Awaitable[None]], **kwargs: Any):
        super().__init__(**kwargs)
        self._action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._action(interaction)


def clean(name: str) -> str:
    return discord.utils.escape_markdown(name)


def rack_text(rack: list[str]) -> str:
    if not rack:
        return "*(empty)*"
    return "  ".join(f"`{'★' if t == '?' else t}{LETTER_VALUES[t]}`" for t in rack)


@dataclass
class Player:
    user_id: int
    name: str
    rack: list[str] = field(default_factory=list)
    score: int = 0
    idle: int = 0
    removed: bool = False


# ===========================================================================
# The game session
# ===========================================================================
class WordGridGame:
    def __init__(self, console: Any, launch: Any, channel: Any, host: Any):
        self.console = console
        self.launch = launch
        self.channel = channel
        self.host_id: int = host.id
        self.theme_key: str = launch.theme if launch.theme in THEMES else "classic"
        self.theme = get_theme(self.theme_key)
        self.players: list[Player] = [Player(host.id, host.display_name)]
        self.all_players: list[Player] = []
        self.phase = "lobby"                      # lobby | playing | over
        self.message: Optional[discord.Message] = None
        self.view: Optional[discord.ui.View] = None
        self.token = 0
        self.lock = asyncio.Lock()
        self.rng = random.Random()
        self.words: frozenset[str] = frozenset()
        self.board: Board = new_board()
        self.bag: list[str] = []
        self.turn = 0
        self.scoreless = 0
        self.last_cells: set[tuple[int, int]] = set()
        self.turn_serial = 0
        self.log_serial = 0
        self.log: deque[str] = deque(maxlen=LOG_LINES)
        self.went_out: Optional[Player] = None
        self.result_text = ""
        self.elo_line = ""

    # ------------------------------ helpers ------------------------------
    @property
    def current(self) -> Optional[Player]:
        if self.phase != "playing" or not self.players:
            return None
        return self.players[self.turn]

    def find(self, user_id: int) -> Optional[Player]:
        return next((p for p in self.players if p.user_id == user_id and not p.removed), None)

    def active(self) -> list[Player]:
        return [p for p in self.players if not p.removed]

    def note(self, line: str) -> None:
        """Log an event. Only the most recent TURN is ever shown, so the log clears itself
        the first time something is recorded after the turn has changed hands."""
        if self.log_serial != self.turn_serial:
            self.log.clear()
            self.log_serial = self.turn_serial
        self.log.append(line)

    def release(self) -> None:
        self.console.release(self.launch.channel_id, self.launch.game_id)

    def refill(self, p: Player) -> None:
        while len(p.rack) < RACK_SIZE and self.bag:
            p.rack.append(self.bag.pop())

    def advance(self) -> None:
        n = len(self.players)
        for step in range(1, n + 1):
            nxt = (self.turn + step) % n
            if not self.players[nxt].removed:
                self.turn = nxt
                self.turn_serial += 1
                return

    # ------------------------------ rendering ----------------------------
    def players_text(self) -> str:
        cur = self.current
        lines = []
        for p in self.players:
            if p.removed:
                lines.append(f"💤 <@{p.user_id}> — left · {p.score} pts")
                continue
            pointer = "👉" if p is cur else "▫️"
            lines.append(f"{pointer} <@{p.user_id}> — **{p.score}** pts · 🔤 {len(p.rack)}")
        return "\n".join(lines)

    def embed(self, with_image: bool) -> discord.Embed:
        e = discord.Embed(title=f"🔤 {GAME_NAME}", color=self.theme["color"])
        footer = f"Theme: {self.theme['label']}"
        if self.phase == "lobby":
            e.description = (
                f"<@{self.host_id}> opened a game — **{MIN_PLAYERS}–{MAX_PLAYERS} players**.\n\n"
                "🧩 Build crossing words on a 15×15 grid of **2L / 3L / 2W / 3W** bonus squares.\n"
                "🔤 Every player gets a **private rack** of 7 tiles — your panel is only visible to you.\n"
                "📖 Every word is checked against a built-in dictionary.\n"
                "🎯 Use all 7 tiles in one turn for a **+50 bingo**.\n\n"
                "Tap **Join** to take a seat. The host taps **Start Game** when everyone is in.")
            roster = "\n".join(f"<@{p.user_id}>{' · host' if p.user_id == self.host_id else ''}"
                               for p in self.players)
            e.add_field(name=f"Players ({len(self.players)}/{MAX_PLAYERS})", value=roster,
                        inline=False)
            footer += f" · lobby closes after {LOBBY_TIMEOUT // 60} minutes"
        else:
            if self.phase == "over":
                e.title = f"🏁 {GAME_NAME} — Game over"
                e.description = f"{self.result_text}{self.elo_line}"
            elif with_image:
                e.description = ("Tap **🔤 My Rack & Moves** for your private rack and turn buttons. "
                                 "Play Word pop-up: the whole word · start square (like `H8`) · "
                                 "**A**cross or **D**own.")
            if with_image:
                e.set_image(url="attachment://board.png")
            else:
                e.description = (e.description or "") + "\n" + render_board_text(self.board)
            e.add_field(name="Scores", value=self.players_text(), inline=False)
            cur = self.current
            if cur is not None:
                e.add_field(name="🎯 Turn",
                            value=f"<@{cur.user_id}> — tap **🔤 My Rack & Moves** to play",
                            inline=False)
            e.add_field(name="Last turn", value="\n".join(self.log) or "—", inline=False)
            footer += f" · 🎒 {len(self.bag)} tiles in the bag"
        if self.launch.pro:
            footer += " · ⭐ Pro"
        e.set_footer(text=footer)
        return e

    async def board_file(self) -> Optional[discord.File]:
        try:
            png = await asyncio.to_thread(render_board_png, self.board, self.theme_key,
                                          self.last_cells)
        except Exception:
            log.warning("Pillow board render failed — using the text board", exc_info=True)
            return None
        return discord.File(io.BytesIO(png), filename="board.png")

    # ------------------------------ messaging ----------------------------
    async def open(self) -> bool:
        self.view = LobbyView(self, self.token)
        try:
            self.message = await self.channel.send(embed=self.embed(False), view=self.view)
        except discord.HTTPException:
            log.exception("Could not post the Word Grid lobby")
            return False
        return True

    async def push(self, interaction: Optional[discord.Interaction] = None) -> None:
        self.token += 1
        old, self.view = self.view, None
        if self.phase == "lobby":
            self.view = LobbyView(self, self.token)
        elif self.phase == "playing":
            self.view = TurnView(self, self.token)
        if old is not None:
            old.stop()
        kwargs: dict[str, Any] = {"view": self.view}
        if self.phase == "lobby":
            kwargs["embed"] = self.embed(False)
        else:
            file = await self.board_file()
            kwargs["embed"] = self.embed(file is not None)
            # Always set attachments: a new board replaces the old one, and [] clears a
            # stale image when we have to fall back to the text board.
            kwargs["attachments"] = [file] if file is not None else []
        try:
            if interaction is not None and not interaction.response.is_done():
                await interaction.response.edit_message(**kwargs)
            elif self.message is not None:
                await self.message.edit(**kwargs)
        except discord.NotFound:
            self.gone()
        except discord.HTTPException:
            log.warning("Could not edit the Word Grid message", exc_info=True)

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
            try:
                self.words = await asyncio.to_thread(load_words)
            except Exception as exc:
                log.exception("Could not load the word list")
                await deny(interaction, f"⚠️ {exc}")
                return
            self.rng.shuffle(self.players)
            self.all_players = list(self.players)
            self.bag = new_bag(self.rng)
            for p in self.players:
                self.refill(p)
            self.turn = 0
            self.phase = "playing"
            order = " → ".join(f"**{clean(p.name)}**" for p in self.players)
            self.note(f"🎬 Game on! Turn order: {order}")
            self.turn_serial = 1                         # so the first real play replaces this line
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

    # ------------------------------ turn checks --------------------------
    def check_turn(self, interaction: discord.Interaction, token: int) -> Optional[str]:
        if self.phase != "playing" or token != self.token:
            return "⌛ That panel was out of date — here's the latest."
        cur = self.current
        assert cur is not None
        if interaction.user.id != cur.user_id:
            return "⏳ It isn't your turn."
        return None

    # ------------------------------ private panel ------------------------
    def panel_for(self, user_id: int, note: str = "") -> tuple[discord.Embed, Optional[discord.ui.View]]:
        """What this person should see in their private panel right now."""
        e = discord.Embed(color=self.theme["color"])
        p = self.find(user_id)
        extra = f"{note}\n\n" if note else ""
        if p is None:
            e.title = f"🔤 {GAME_NAME}"
            e.description = f"{extra}👀 You're not holding a rack in this game.\n\n{self.players_text()}"
            return e, None
        if self.phase == "over":
            e.title = f"🏁 {GAME_NAME} — Game over"
            e.description = f"{extra}{self.result_text}"
            return e, None
        cur = self.current
        assert cur is not None
        mine = cur is p
        total = sum(LETTER_VALUES[t] for t in p.rack)
        e.title = "📝 Your turn" if mine else f"⏳ Waiting for {clean(cur.name)}"
        todo = ("Choose **Play Word**, **Exchange** or **Pass**." if mine else
                f"**{clean(cur.name)}** is playing — your move buttons appear here when it's your turn.")
        e.description = (f"{extra}🔤 **Your rack** (★ = blank)\n{rack_text(p.rack)}\n\n"
                         f"Score **{p.score}** · tiles worth {total} · 🎒 {len(self.bag)} in the bag\n\n{todo}")
        return e, RackPanel(self, self.token, mine)

    async def open_panel(self, interaction: discord.Interaction) -> None:
        """Public [My Rack & Moves] button: send this person their private panel."""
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

    # ------------------------------ turn actions -------------------------
    async def on_play(self, interaction: discord.Interaction, token: int) -> None:
        problem = self.check_turn(interaction, token)
        if problem:
            await self.update_panel(interaction, problem)
            return
        cur = self.current
        assert cur is not None
        await interaction.response.send_modal(PlayModal(self, token, cur))

    async def submit_play(self, interaction: discord.Interaction, token: int,
                          word: str, start: str, direction: str) -> None:
        async with self.lock:
            problem = self.check_turn(interaction, token)
            if problem:
                await self.update_panel(interaction, problem)
                return
            cur = self.current
            assert cur is not None
            try:
                row, col = parse_square(start)
                across = parse_direction(direction)
                res = evaluate_play(self.board, cur.rack, word, row, col, across, self.words)
            except PlayError as exc:
                await deny(interaction, f"❌ {exc}\n🔤 Your rack: {rack_text(cur.rack)}")
                return
            cur.idle = 0
            for r, c, tile in res.placed:
                self.board[r][c] = tile
            cur.rack = res.rack_after
            cur.score += res.score
            self.refill(cur)
            self.last_cells = {(r, c) for r, c, _ in res.placed}
            self.scoreless = 0
            parts = " + ".join(f"{w} {s}" for w, s in res.words)
            bingo = f" 🎉 **BINGO +{BINGO_BONUS}!**" if res.bingo else ""
            self.note(f"📝 **{clean(cur.name)}** played **{res.words[0][0]}** "
                      f"for **{res.score}** ({parts}){bingo}")
            summary = f"✅ **{res.words[0][0]}** scored **{res.score}**!"
            if not cur.rack and not self.bag:
                self.went_out = cur
                await self.finish()
            else:
                self.advance()
                await self.push(None)
            await self.update_panel(interaction, summary)

    async def on_pass(self, interaction: discord.Interaction, token: int) -> None:
        async with self.lock:
            problem = self.check_turn(interaction, token)
            if problem:
                await self.update_panel(interaction, problem)
                return
            cur = self.current
            assert cur is not None
            cur.idle = 0
            self.note(f"⏭ **{clean(cur.name)}** passed.")
            await self.scoreless_turn()
            await self.update_panel(interaction, "⏭ You passed.")

    async def scoreless_turn(self) -> None:
        """A turn that scored nothing (pass / exchange / timeout). Caller holds the lock."""
        self.scoreless += 1
        self.last_cells = set()
        if self.scoreless >= SCORELESS_LIMIT:
            self.note(f"🛑 {SCORELESS_LIMIT} scoreless turns in a row — the game is over.")
            await self.finish()
            return
        self.advance()
        await self.push(None)

    async def on_exchange_open(self, interaction: discord.Interaction, token: int) -> None:
        problem = self.check_turn(interaction, token)
        if problem:
            await self.update_panel(interaction, problem)
            return
        if len(self.bag) < RACK_SIZE:
            await self.update_panel(interaction, f"🎒 The bag only has {len(self.bag)} tiles — you can't "
                                                 f"exchange when it has fewer than {RACK_SIZE}.")
            return
        cur = self.current
        assert cur is not None
        e = discord.Embed(title="🔄 Exchange tiles", color=self.theme["color"],
                          description=f"Pick the tiles to throw back — this ends your turn.\n\n"
                                      f"🔤 {rack_text(cur.rack)}")
        await interaction.response.edit_message(embed=e, view=ExchangeView(self, token, cur))

    async def on_exchange_back(self, interaction: discord.Interaction) -> None:
        await self.update_panel(interaction)

    async def do_exchange(self, interaction: discord.Interaction, token: int,
                          picks: list[int]) -> None:
        async with self.lock:
            problem = self.check_turn(interaction, token)
            if problem:
                await self.update_panel(interaction, problem)
                return
            cur = self.current
            assert cur is not None
            if len(self.bag) < RACK_SIZE or not picks or any(not 0 <= k < len(cur.rack) for k in picks):
                await self.update_panel(interaction, "⚠️ That exchange isn't possible any more.")
                return
            cur.idle = 0
            thrown = [cur.rack[k] for k in picks]
            cur.rack = [t for k, t in enumerate(cur.rack) if k not in set(picks)]
            self.refill(cur)
            self.bag.extend(thrown)
            self.rng.shuffle(self.bag)
            self.note(f"🔄 **{clean(cur.name)}** exchanged {len(thrown)} tile(s).")
            await self.scoreless_turn()
            await self.update_panel(interaction, f"🔄 Exchanged {len(thrown)} tile(s).")

    async def on_resign_ask(self, interaction: discord.Interaction) -> None:
        if self.phase != "playing" or self.find(interaction.user.id) is None:
            await self.update_panel(interaction, "That game is already over.")
            return
        e = discord.Embed(title="🏳️ Leave the game?", color=0xE74C3C,
                          description="Your tiles go back in the bag and you're out.")
        await interaction.response.edit_message(embed=e, view=ResignView(self))

    async def on_resign_back(self, interaction: discord.Interaction) -> None:
        await self.update_panel(interaction)

    async def on_resign_yes(self, interaction: discord.Interaction) -> None:
        async with self.lock:
            p = self.find(interaction.user.id)
            if self.phase != "playing" or p is None:
                await self.update_panel(interaction, "That game is already over.")
                return
            self.note(f"🏳️ **{clean(p.name)}** resigned.")
            await self.remove_player(p, forfeit_reason="the other players resigned")
            await self.update_panel(interaction, "🏳️ You left the game.")

    async def remove_player(self, p: Player, forfeit_reason: str) -> None:
        """Take a player out of the game. Caller holds the lock."""
        was_current = self.current is p
        self.bag.extend(p.rack)
        self.rng.shuffle(self.bag)
        p.rack = []
        p.removed = True
        left = self.active()
        if len(left) == 1:
            await self.finish(winner=left[0], rated=False, reason=forfeit_reason)
            return
        if was_current:
            self.advance()
        await self.push(None)

    async def on_turn_timeout(self, token: int) -> None:
        async with self.lock:
            if self.phase != "playing" or token != self.token:
                return
            cur = self.current
            assert cur is not None
            cur.idle += 1
            if cur.idle >= IDLE_STRIKES:
                self.note(f"💤 **{clean(cur.name)}** was away too long and left the game.")
                await self.remove_player(cur, forfeit_reason="all the other players left")
                return
            self.note(f"⏰ **{clean(cur.name)}** ran out of time "
                      f"(strike {cur.idle}/{IDLE_STRIKES}) — turn passed.")
            await self.scoreless_turn()

    # ------------------------------ game end -----------------------------
    async def finish(self, *, winner: Optional[Player] = None, rated: bool = True,
                     reason: str = "") -> None:
        """End the game. Never takes self.lock (callers already hold it)."""
        self.phase = "over"
        self.last_cells = set()
        if winner is not None:                                   # forfeit
            self.result_text = (f"🏆 <@{winner.user_id}> wins by forfeit — {reason}. (Unrated)\n\n"
                                + self.final_scores())
        else:
            leftover = {p.user_id: sum(LETTER_VALUES[t] for t in p.rack) for p in self.active()}
            for p in self.active():
                p.score -= leftover[p.user_id]
            if self.went_out is not None:
                self.went_out.score += sum(v for uid, v in leftover.items()
                                           if uid != self.went_out.user_id)
            best = max(p.score for p in self.all_players)
            champs = [p for p in self.all_players if p.score == best]
            if len(champs) == 1:
                head = f"🏆 <@{champs[0].user_id}> wins with **{best}** points!"
            else:
                head = "🤝 Tie for first on **%d** points: %s" % (
                    best, ", ".join(f"<@{p.user_id}>" for p in champs))
            self.result_text = head + "\n\n" + self.final_scores()
        try:
            if rated and winner is None:
                groups: dict[int, list[int]] = {}
                for p in self.all_players:
                    groups.setdefault(p.score, []).append(p.user_id)
                ranking = [groups[s] for s in sorted(groups, reverse=True)]
                if len(self.all_players) >= 2:
                    changes = await self.console.record_match(
                        self.launch.guild_id, self.launch.channel_id, GAME_KEY, ranking,
                        pro=self.launch.pro)
                    if changes and self.launch.pro:
                        self.elo_line = "\n📈 **ELO:** " + " · ".join(
                            f"<@{uid}> {old:.0f} → {new:.0f}" for uid, (old, new) in changes.items())
        except Exception:
            log.exception("Could not record the Word Grid result")
        finally:
            self.release()
        await self.push(None)

    def final_scores(self) -> str:
        ordered = sorted(self.all_players, key=lambda p: -p.score)
        return "\n".join(f"{'🥇' if i == 0 else '▫️'} <@{p.user_id}> — **{p.score}**"
                         for i, p in enumerate(ordered))


# ===========================================================================
# Views & modals
# ===========================================================================
class LobbyView(GameView):
    def __init__(self, game: WordGridGame, token: int):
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
    """The board message's ONLY control: the same [My Rack & Moves] button for everybody."""

    def __init__(self, game: WordGridGame, token: int):
        super().__init__(timeout=TURN_TIMEOUT)
        self.game = game
        self.token = token
        self.add_item(ActionButton(game.open_panel, label="My Rack & Moves", emoji="🔤",
                                   style=discord.ButtonStyle.primary))

    async def on_timeout(self) -> None:
        await self.game.on_turn_timeout(self.token)


class RackPanel(GameView):
    """Private panel: the turn buttons exist ONLY when it is your turn."""

    def __init__(self, game: WordGridGame, token: int, mine: bool):
        super().__init__(timeout=PANEL_TIMEOUT)
        if mine:
            self.add_item(ActionButton(lambda i: game.on_play(i, token), label="Play Word", emoji="📝",
                                       style=discord.ButtonStyle.primary, row=0))
            self.add_item(ActionButton(lambda i: game.on_exchange_open(i, token), label="Exchange",
                                       emoji="🔄", style=discord.ButtonStyle.secondary, row=0))
            self.add_item(ActionButton(lambda i: game.on_pass(i, token), label="Pass", emoji="⏭️",
                                       style=discord.ButtonStyle.secondary, row=0))
        self.add_item(ActionButton(game.on_resign_ask, label="Resign", emoji="🏳️",
                                   style=discord.ButtonStyle.danger, row=1 if mine else 0))


class PlayModal(discord.ui.Modal):
    """The pop-up where a word is typed. Stale submissions are rejected."""

    def __init__(self, game: WordGridGame, token: int, player: Player):
        super().__init__(title="Play a word", timeout=TURN_TIMEOUT)
        self.game = game
        self.token = token
        shown = " ".join("?" if t == "?" else t for t in player.rack)
        self.word = discord.ui.TextInput(label=f"Word — rack: {shown}"[:45], placeholder="e.g. QUIZ",
                                         min_length=2, max_length=15, required=True)
        self.start = discord.ui.TextInput(label="Start square (letter + number)",
                                          placeholder="e.g. H8", min_length=2, max_length=3,
                                          required=True)
        self.direction = discord.ui.TextInput(label="Direction: A = across, D = down",
                                              placeholder="A or D", min_length=1, max_length=10,
                                              required=True)
        for item in (self.word, self.start, self.direction):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.game.submit_play(interaction, self.token, self.word.value,
                                    self.start.value, self.direction.value)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("Word Grid modal error", exc_info=error)
        await deny(interaction, "⚠️ Something went wrong — please try that again.")


class ExchangeSelect(discord.ui.Select):
    def __init__(self, game: WordGridGame, token: int, player: Player):
        options = [discord.SelectOption(label=f"{'Blank' if t == '?' else t}  ({LETTER_VALUES[t]} pts)",
                                        value=str(k), description=f"Tile {k + 1} of your rack")
                   for k, t in enumerate(player.rack)]
        super().__init__(placeholder="Choose the tiles to exchange…", options=options,
                         min_values=1, max_values=len(options))
        self.game = game
        self.token = token

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.game.do_exchange(interaction, self.token, [int(v) for v in self.values])


class ExchangeView(GameView):
    def __init__(self, game: WordGridGame, token: int, player: Player):
        super().__init__(timeout=PANEL_TIMEOUT)
        self.add_item(ExchangeSelect(game, token, player))
        self.add_item(ActionButton(game.on_exchange_back, label="Back", emoji="↩️",
                                   style=discord.ButtonStyle.secondary, row=1))


class ResignView(GameView):
    def __init__(self, game: WordGridGame):
        super().__init__(timeout=120)
        self.add_item(ActionButton(game.on_resign_yes, label="Yes, leave the game", emoji="🏳️",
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
        await console.reply(interaction, content="🔤 Word Grid needs a server channel.")
        return False
    try:
        await asyncio.to_thread(load_words)
    except Exception as exc:
        log.exception("Word Grid cannot start")
        await console.reply(interaction, content=f"⚠️ {exc}")
        return False
    game = WordGridGame(console, launch, channel, interaction.user)
    if not await game.open():
        await console.reply(
            interaction,
            content="⚠️ I couldn't post in this channel. I need **Send Messages**, **Embed Links** "
                    "and **Attach Files** here.")
        return False
    await console.reply(interaction, content="🔤 Lobby posted! Waiting for players to join…")
    return True
