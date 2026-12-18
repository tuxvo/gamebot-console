"""
♟️ EMOJI CHESS cartridge — games/chess_game.py
=============================================================================
Your original Emoji Chess, ported to slash commands, buttons and themes.

PRESERVED 1:1 from the original bot
  * the whole rules layer — legal-move maps, castling / en passant / promotion,
    insufficient-material draws (incl. K+2N vs K), flagging, 3-fold & 50-move
    claims, resignation, mutual draws
  * the emoji pieces, the colour-circle piece picker, the compass of directions,
    numbered step counts and the knight's single numbered L-jump
  * the 3-message dashboard: Live Viewboard / Piece Selection Console /
    Navigation Console — Navigation Console is deleted & re-created at every
    phase so stale controls can never desync the game
  * "nothing illegal is ever offered": every circle, arrow and number is derived
    from board.legal_moves at that exact moment

CHANGED
  * Emoji REACTIONS -> BUTTONS (no privileged intents, no reaction races)
  * !commands -> /chess; !resign / !offerdraw / !acceptdraw / !claimdraw -> buttons
  * Challenge lobby gives each side a real seat (turn enforcement + ELO). The
    host can also pick Hot-seat (play both sides, unrated) like the original.
  * Themes (Classic Retro / Neon Cyber / Midnight Dark) skin the squares.
  * Idle games are closed after an hour so a free channel never stays blocked.

100% deterministic Python — no AI, no external APIs.
=============================================================================
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Any, Awaitable, Callable, Optional

import chess
import discord

log = logging.getLogger("gamebot.chess")

GAME_KEY = "chess"
GAME_NAME = "Emoji Chess"

LOBBY_TIMEOUT = 10 * 60        # an unanswered challenge expires after 10 minutes
IDLE_LIMIT = 60 * 60           # a game with no activity for an hour is closed
WATCH_INTERVAL = 5             # seconds between clock / idle checks

# ===========================================================================
# Emoji assets (preserved from the original)
# ===========================================================================
# King/Queen use masculine/feminine emoji pairs so they're easy to tell apart:
#   WHITE: 🤴 Prince (King) / 👸 Princess (Queen)
#   BLACK: 👴 Old Man (King) / 👵 Old Woman (Queen)
# Black rook is 🏯 (Japanese castle) — a building like white's 🏰 but clearly
# different, and it doesn't blend into the dark squares.
EMOJI_BOARD = {
    'R': '🏰', 'N': '🦄', 'B': '🧙', 'Q': '👸', 'K': '🤴', 'P': '♟️',
    'r': '🏯', 'n': '🐴', 'b': '🧹', 'q': '👵', 'k': '👴', 'p': '🪰',
}

PIECE_LEGEND = (
    "WHITE:  🤴 King · 👸 Queen · 🏰 Rook · 🧙 Bishop · 🦄 Knight · ♟️ Pawn\n"
    "BLACK:  👴 King · 👵 Queen · 🏯 Rook · 🧹 Bishop · 🐴 Knight · 🪰 Pawn"
)

# Unified color pool for tagging selectable pieces (left-to-right on board).
# A color button is ONLY offered for a piece that can legally move right now.
PIECE_COLORS = ['🔴', '🟠', '🟡', '🟢', '🔵', '🟣', '🟤', '⭕', '🟥', '🟦']

# All 8 movement directions (screen-relative: ⬆️ = toward the top of the board).
DIR_VECTORS = {
    '⬆️': (0, 1), '↗️': (1, 1), '➡️': (1, 0), '↘️': (1, -1),
    '⬇️': (0, -1), '↙️': (-1, -1), '⬅️': (-1, 0), '↖️': (-1, 1),
}
DIR_ORDER = ['⬆️', '↗️', '➡️', '↘️', '⬇️', '↙️', '⬅️', '↖️']
# The compass the direction buttons are laid out in (None = the Cancel button).
COMPASS_LAYOUT = [
    ['↖️', '⬆️', '↗️'],
    ['⬅️', None, '➡️'],
    ['↙️', '⬇️', '↘️'],
]

# 1️⃣-7️⃣ covers the longest possible slide; 8️⃣ exists only for knights, which
# can have up to 8 landing squares for their ONE jump per turn.
NUM_EMOJIS = {'1️⃣': 1, '2️⃣': 2, '3️⃣': 3, '4️⃣': 4,
              '5️⃣': 5, '6️⃣': 6, '7️⃣': 7, '8️⃣': 8}
INT_TO_NUM_EMOJI = {v: k for k, v in NUM_EMOJIS.items()}

# Promotion menus (shown ONLY when a pawn move actually reaches the last rank).
PROMO_WHITE = {'👸': chess.QUEEN, '🏰': chess.ROOK, '🧙': chess.BISHOP, '🦄': chess.KNIGHT}
PROMO_BLACK = {'👵': chess.QUEEN, '🏯': chess.ROOK, '🧹': chess.BISHOP, '🐴': chess.KNIGHT}

# ===========================================================================
# Themes — only the board squares / embed colour change; pieces stay readable.
# ===========================================================================
THEMES = {
    "classic": {"light": "⬜", "dark": "⬛", "color": 0xF1C40F, "label": "Classic Retro"},
    "neon": {"light": "🟦", "dark": "🟪", "color": 0x00E5FF, "label": "Neon Cyber"},
    "midnight": {"light": "🟫", "dark": "⬛", "color": 0x273248, "label": "Midnight Dark"},
}


def get_theme(key: str) -> dict[str, Any]:
    return THEMES.get(key, THEMES["classic"])


# ===========================================================================
# Chess engine helpers — everything offered to the user comes straight from
# board.legal_moves, so castling / en passant / promotion (for BOTH sides)
# only ever appear when the engine says they are legal in this exact position.
# ===========================================================================
def moves_from_square(board: chess.Board, square: int) -> list[chess.Move]:
    """Every legal move starting at `square`. Promotion variants are collapsed
    to a single entry per destination; the actual promotion piece is chosen
    later through the promotion menu."""
    moves = []
    for move in board.legal_moves:
        if move.from_square != square:
            continue
        if move.promotion and move.promotion != chess.QUEEN:
            continue
        moves.append(move)
    return moves


def build_move_map(board: chess.Board, square: int) -> dict[str, dict[int, chess.Move]]:
    """{direction_emoji: {step: Move}} built ONLY from real legal moves."""
    move_map: dict[str, dict[int, chess.Move]] = {}
    sf = chess.square_file(square)
    sr = chess.square_rank(square)
    for move in moves_from_square(board, square):
        df = chess.square_file(move.to_square) - sf
        dr = chess.square_rank(move.to_square) - sr
        step = max(abs(df), abs(dr))
        if step == 0:
            continue
        for emoji, (fo, ro) in DIR_VECTORS.items():
            if df == fo * step and dr == ro * step:
                move_map.setdefault(emoji, {})[step] = move
                break
    return move_map


def render_board(board: chess.Board, theme: dict[str, Any],
                 highlight_type: Optional[int] = None) -> tuple[str, list[int]]:
    """Renders the board. Pieces of `highlight_type` that can actually make a
    legal move are replaced by color circles, ordered left-to-right."""
    target_squares: list[int] = []
    if highlight_type is not None:
        legal_origins = {m.from_square for m in board.legal_moves}
        for square in chess.SQUARES:
            piece = board.piece_at(square)
            if (piece and piece.piece_type == highlight_type
                    and piece.color == board.turn
                    and square in legal_origins):
                target_squares.append(square)
        target_squares.sort(key=lambda s: (chess.square_file(s),
                                           chess.square_rank(s)))

    lines = []
    for rank in reversed(range(8)):
        row = ""
        for file in range(8):
            sq = chess.square(file, rank)
            piece = board.piece_at(sq)
            if sq in target_squares:
                idx = target_squares.index(sq)
                row += PIECE_COLORS[idx] if idx < len(PIECE_COLORS) else '❓'
            elif piece:
                row += EMOJI_BOARD.get(piece.symbol(), '❓')
            else:
                row += theme["light"] if (rank + file) % 2 == 0 else theme["dark"]
        lines.append(row)
    return "\n".join(lines), target_squares


def color_legend(squares: list[int]) -> str:
    parts = []
    for i, sq in enumerate(squares):
        if i >= len(PIECE_COLORS):
            break
        parts.append(f"{PIECE_COLORS[i]} = {chess.square_name(sq)}")
    return "   ".join(parts)


def direction_legend(move_map: dict[str, dict[int, chess.Move]]) -> str:
    parts = []
    for d in DIR_ORDER:
        if d in move_map:
            parts.append(f"{d} up to {max(move_map[d])}")
    return "   ".join(parts)


def step_legend(board: chess.Board, steps_map: dict[int, chess.Move]) -> str:
    parts = []
    for step in sorted(steps_map):
        mv = steps_map[step]
        name = chess.square_name(mv.to_square)
        if board.is_castling(mv):
            name += " (castle 🏰)"
        elif board.is_en_passant(mv):
            name += " (en passant!)"
        elif board.is_capture(mv):
            name += " (capture)"
        if mv.promotion:
            name += " (PROMOTES ⭐)"
        parts.append(f"{INT_TO_NUM_EMOJI[step]} → {name}")
    return "   ".join(parts)


def move_button_label(board: chess.Board, mv: chess.Move) -> str:
    """Short label for a step button: destination square plus a tiny tag."""
    name = chess.square_name(mv.to_square)
    if board.is_castling(mv):
        name += " 🏰"
    elif board.is_en_passant(mv):
        name += " e.p."
    elif board.is_capture(mv):
        name += " ⚔️"
    if mv.promotion:
        name += " ⭐"
    return name


# ===========================================================================
# Rules: draws & results
# ===========================================================================
def is_material_draw(board: chess.Board) -> bool:
    """Automatic draw by insufficient material. Covers:
    K vs K, K+B vs K, K+N vs K (python-chess built-in), plus the
    K+2 Knights vs lone K case (forced checkmate is impossible)."""
    if board.is_insufficient_material():
        return True
    for color in (chess.WHITE, chess.BLACK):
        enemy = not color
        has_only_two_knights = (
            len(board.pieces(chess.KNIGHT, color)) == 2
            and not board.pieces(chess.PAWN, color)
            and not board.pieces(chess.BISHOP, color)
            and not board.pieces(chess.ROOK, color)
            and not board.pieces(chess.QUEEN, color))
        enemy_bare_king = not any(
            board.pieces(pt, enemy) for pt in
            (chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN))
        if has_only_two_knights and enemy_bare_king:
            return True
    return False


def evaluate_position(board: chess.Board) -> tuple[bool, str, Optional[bool]]:
    """(game_over, status_text, winner_color) for the position AFTER a move was
    pushed. winner_color is chess.WHITE / chess.BLACK on checkmate, else None."""
    if board.is_checkmate():
        winner_color = not board.turn
        winner = "WHITE" if winner_color == chess.WHITE else "BLACK"
        return True, f"🏆 **CHECKMATE — {winner} WINS!**", winner_color
    if board.is_stalemate():
        return True, ("🤝 **STALEMATE — DRAW!** The player to move has no "
                      "legal moves anywhere, but their king is not in check."), None
    if is_material_draw(board):
        return True, ("🤝 **DRAW — insufficient material!** Neither side can "
                      "force a checkmate with the pieces left."), None
    notes = []
    if board.is_check():
        notes.append("⚠️ **CHECK!**")
    if board.can_claim_threefold_repetition():
        notes.append("📢 Same position 3 times — a draw can be claimed with the **📢 Claim Draw** button.")
    if board.can_claim_fifty_moves():
        notes.append("📢 50 moves with no pawn move or capture — a draw can be claimed with the **📢 Claim Draw** button.")
    return False, ("\n" + "\n".join(notes) if notes else ""), None


def fmt_clock(secs: float) -> str:
    secs = max(0, int(secs))
    return f"{secs // 60}:{secs % 60:02d}"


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
        log.exception("Chess view error", exc_info=error)
        await deny(interaction, "⚠️ Something went wrong — pick a piece class above to continue.")


class ActionButton(discord.ui.Button):
    """A button that just awaits `action(interaction)`."""

    def __init__(self, action: Callable[[discord.Interaction], Awaitable[None]], **kwargs: Any):
        super().__init__(**kwargs)
        self._action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._action(interaction)


# ===========================================================================
# The game session
# ===========================================================================
class ChessGame:
    def __init__(self, console: Any, launch: Any, channel: Any, white_id: int, black_id: int,
                 hotseat: bool, minutes: Optional[float]):
        self.console = console
        self.launch = launch
        self.channel = channel
        self.game_id: str = launch.game_id
        self.guild_id: int = launch.guild_id
        self.pro: bool = launch.pro
        self.host_id: int = launch.host_id
        self.theme = get_theme(launch.theme)
        self.white_id = white_id
        self.black_id = black_id
        self.hotseat = hotseat
        self.rated = (not hotseat) and white_id != black_id
        self.minutes = minutes

        self.board = chess.Board()
        self.result: Optional[str] = None
        self.clock: Optional[dict[str, float]] = None
        if minutes is not None:
            self.clock = {"white": minutes * 60, "black": minutes * 60,
                          "turn_started": time.monotonic()}
        self.draw_offer: Optional[bool] = None       # colour of the side that offered

        self.reset_selection()

        # The three dashboard messages + their views
        self.msg_board: Optional[discord.Message] = None
        self.msg_pieces: Optional[discord.Message] = None
        self.msg_controls: Optional[discord.Message] = None
        self.piece_view: Optional[PieceSelectionView] = None
        self.nav_view: Optional[discord.ui.View] = None
        self.nav_seq = 0
        self.nav_token = 0
        self.draw_msg: Optional[discord.Message] = None
        self.draw_view: Optional[DrawOfferView] = None

        self.lock = asyncio.Lock()           # serialises every state change
        self.last_activity = time.monotonic()
        self.watch_task: Optional[asyncio.Task[None]] = None

    # ------------------------------ seats --------------------------------
    def player_id(self, color: bool) -> int:
        return self.white_id if color == chess.WHITE else self.black_id

    def can_act(self, user_id: int) -> bool:
        """True when `user_id` owns the seat whose turn it is."""
        return user_id == self.player_id(self.board.turn)

    def color_of(self, user_id: int) -> Optional[bool]:
        """Which colour a user controls right now (hot-seat: the side to move)."""
        if user_id not in (self.white_id, self.black_id):
            return None
        if self.hotseat:
            return self.board.turn
        return chess.WHITE if user_id == self.white_id else chess.BLACK

    def not_allowed_text(self, user_id: int) -> str:
        if user_id not in (self.white_id, self.black_id):
            return "🚫 You're not a player in this game."
        return "⏳ It's not your turn yet."

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    # --------------------------- selection state --------------------------
    def reset_selection(self) -> None:
        self.selected_piece_type: Optional[int] = None
        self.active_square: Optional[int] = None
        self.move_map: Optional[dict[str, dict[int, chess.Move]]] = None
        self.numbered_moves: Optional[dict[int, chess.Move]] = None
        self.pending_promotion: Optional[tuple[int, int]] = None
        self.promo_map: Optional[dict[str, int]] = None
        self.highlighted_squares: list[int] = []

    # ------------------------------ rendering -----------------------------
    def clock_text(self) -> str:
        c = self.clock
        if not c:
            return ""
        return f"\n⏱️ White **{fmt_clock(c['white'])}** | Black **{fmt_clock(c['black'])}**"

    def board_embed(self, board_str: str, heading: str, *, over: bool = False,
                    status: str = "") -> discord.Embed:
        turn_str = "WHITE" if self.board.turn == chess.WHITE else "BLACK"
        if self.hotseat:
            seats = f"🪑 Hot-seat (unrated) — <@{self.host_id}> plays both sides"
        else:
            seats = f"⬜ **White:** <@{self.white_id}>  ·  ⬛ **Black:** <@{self.black_id}>"
        lines = [board_str, "", seats]
        if over:
            lines.append(f"🏁 **GAME OVER**{self.clock_text()}")
        else:
            lines.append(f"Next Turn Action: **{turn_str}** — <@{self.player_id(self.board.turn)}>"
                         f"{self.clock_text()}{status}")
        embed = discord.Embed(title=f"♟️ {heading}", description="\n".join(lines),
                              color=self.theme["color"])
        embed.set_footer(text=f"{GAME_NAME} · Theme: {self.theme['label']}")
        return embed

    def pieces_embed(self) -> discord.Embed:
        return discord.Embed(
            title="🎛️ Piece Selection Console",
            description=(f"{PIECE_LEGEND}\n\nSelect the piece class you want to move:\n"
                         "*🏳️ Resign · 🤝 Offer Draw · 📢 Claim Draw (3-fold / 50-move) "
                         "are available to both players at any time.*"),
            color=self.theme["color"])

    def controls_embed(self, text: str) -> discord.Embed:
        return discord.Embed(title="🧭 Navigation Console", description=text,
                             color=self.theme["color"])

    async def edit_board(self, board_str: str, heading: str = "Live Viewboard", *,
                         over: bool = False, status: str = "") -> None:
        if self.msg_board is None:
            return
        try:
            await self.msg_board.edit(embed=self.board_embed(board_str, heading,
                                                             over=over, status=status))
        except discord.HTTPException:
            log.warning("Could not edit the chess board message")

    async def replace_controls(self, text: str, view_cls: Optional[type] = None,
                               **view_kwargs: Any) -> discord.Message:
        """Delete + recreate the Navigation Console so stale controls never
        linger. The old view is stopped and its token invalidated first."""
        old_msg, old_view = self.msg_controls, self.nav_view
        if old_view is not None:
            old_view.stop()
        self.nav_seq += 1
        self.nav_token = self.nav_seq
        view = view_cls(self, self.nav_token, **view_kwargs) if view_cls else None
        send_kwargs: dict[str, Any] = {"embed": self.controls_embed(text)}
        if view is not None:
            send_kwargs["view"] = view
        new_msg = await self.channel.send(**send_kwargs)
        self.msg_controls = new_msg
        self.nav_view = view
        if old_msg is not None:
            try:
                await old_msg.delete()
            except discord.HTTPException:
                pass
        return new_msg

    async def clear_draw_offer(self) -> None:
        view, msg = self.draw_view, self.draw_msg
        self.draw_offer = None
        self.draw_view = None
        self.draw_msg = None
        if view is not None:
            view.stop()
        if msg is not None:
            try:
                await msg.delete()
            except discord.HTTPException:
                pass

    # ------------------------------- startup ------------------------------
    async def launch_board(self) -> None:
        board_str, _ = render_board(self.board, self.theme)
        note = ""
        if self.clock and self.minutes is not None:
            note = (f"\n⏱️ Timed game: **{fmt_clock(self.minutes * 60)}** each. "
                    "Run out of time and you lose (flagging)!")
        self.msg_board = await self.channel.send(
            embed=self.board_embed(board_str, "Live Viewboard", status=note))
        self.piece_view = PieceSelectionView(self)
        self.msg_pieces = await self.channel.send(embed=self.pieces_embed(), view=self.piece_view)
        await self.replace_controls("*Waiting on piece selection above...*")
        if self.clock:
            self.clock["turn_started"] = time.monotonic()
        self.touch()
        self.watch_task = asyncio.create_task(self._watch(), name=f"chess-watch-{self.game_id}")

    # ------------------------- clock + idle watchdog ----------------------
    async def _watch(self) -> None:
        """Replaces the original clock_watcher loop: flags the side to move when
        their clock hits zero, and closes games that have gone idle."""
        try:
            while self.result is None:
                await asyncio.sleep(WATCH_INTERVAL)
                async with self.lock:
                    if self.result is not None:
                        return
                    if self.clock:
                        side = self.board.turn
                        key = "white" if side == chess.WHITE else "black"
                        c = self.clock
                        if c[key] - (time.monotonic() - c["turn_started"]) <= 0:
                            c[key] = 0
                            await self.flag_fall(side)
                            return
                    if time.monotonic() - self.last_activity > IDLE_LIMIT:
                        await self.end_game("⌛ **Game closed — nobody moved for an hour.** (Unrated)",
                                            abandoned=True)
                        return
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Chess watchdog crashed")

    async def flag_fall(self, flagged_color: bool) -> None:
        """Timeout: flagged player loses — UNLESS the opponent doesn't have enough
        material to ever deliver checkmate, in which case it's a draw."""
        loser = "WHITE" if flagged_color == chess.WHITE else "BLACK"
        winner_color = not flagged_color
        if self.board.has_insufficient_material(winner_color):
            await self.end_game(
                f"⏰ **{loser} ran out of time**, but the opponent doesn't have "
                f"enough material to checkmate — **DRAW!**")
        else:
            winner = "WHITE" if winner_color == chess.WHITE else "BLACK"
            await self.end_game(f"⏰ **{loser} FLAGGED — {winner} WINS ON TIME!**",
                                winner=winner_color)

    # ------------------------------ game end ------------------------------
    async def end_game(self, text: str, winner: Optional[bool] = None,
                       abandoned: bool = False) -> None:
        """Finish the game. Never takes self.lock (callers already hold it)."""
        if self.result is not None:
            return
        self.result = text
        self.touch()
        elo_line = ""
        try:
            if self.rated and not abandoned:
                if winner is None:
                    ranking = [[self.white_id, self.black_id]]
                else:
                    ranking = [[self.player_id(winner)], [self.player_id(not winner)]]
                changes = await self.console.record_match(
                    self.guild_id, self.launch.channel_id, GAME_KEY, ranking, pro=self.pro)
                if changes and self.pro:
                    elo_line = "\n📈 **ELO:** " + " · ".join(
                        f"<@{uid}> {old:.0f} → {new:.0f}" for uid, (old, new) in changes.items())
            await self.clear_draw_offer()
            board_str, _ = render_board(self.board, self.theme)
            await self.edit_board(board_str, "Live Viewboard", over=True)
            if self.piece_view is not None:
                self.piece_view.stop()
            if self.msg_pieces is not None:
                try:
                    await self.msg_pieces.edit(view=None)
                except discord.HTTPException:
                    pass
            await self.replace_controls(
                f"🏁 {text}{elo_line}\n\nUse `/chess` (or `/play`) to start a new game.")
        except Exception:
            log.exception("Error while closing a chess game")
        finally:
            self.console.release(self.launch.channel_id, self.game_id)

    async def finish_move(self, move: chess.Move) -> None:
        """Punch the clock, push the (guaranteed legal) move, then either announce
        the result or reset the dashboard for the next turn."""
        board = self.board

        # Clock: subtract the time this player spent, flag if it ran out.
        if self.clock:
            now = time.monotonic()
            key = "white" if board.turn == chess.WHITE else "black"
            self.clock[key] -= (now - self.clock["turn_started"])
            self.clock["turn_started"] = now
            if self.clock[key] <= 0:
                self.clock[key] = 0
                await self.flag_fall(board.turn)
                return

        san = board.san(move)
        board.push(move)
        await self.clear_draw_offer()   # making a move declines any pending draw offer
        self.reset_selection()

        over, status, winner = evaluate_position(board)
        if over:
            await self.end_game(f"Final move: **{san}**\n{status}", winner=winner)
            return

        board_str, _ = render_board(board, self.theme)
        await self.edit_board(board_str, "Live Viewboard", status=status)
        await self.replace_controls(
            f"✅ Move **{san}** played!{status}\n*Waiting on piece selection above...*")

    # ====================== Message 2: piece class buttons =================
    async def on_piece_button(self, interaction: discord.Interaction, piece_type: int,
                              piece_name: str) -> None:
        if self.result is not None:
            await deny(interaction, "🏁 This game is over — use `/chess` to play again.")
            return
        if not self.can_act(interaction.user.id):
            await deny(interaction, self.not_allowed_text(interaction.user.id))
            return
        await interaction.response.defer()
        async with self.lock:
            if self.result is not None:
                return
            self.touch()
            board = self.board
            self.reset_selection()
            self.selected_piece_type = piece_type

            board_str, target_squares = render_board(board, self.theme, piece_type)
            self.highlighted_squares = target_squares

            # No piece of this class has ANY legal move -> no color buttons at all.
            if not target_squares:
                await self.edit_board(board_str, "Live Viewboard")
                await self.replace_controls(
                    f"⚠️ No **{piece_name.upper()}** has a legal move right now! "
                    f"Pick another piece class above.")
                self.selected_piece_type = None
                return

            await self.edit_board(board_str, "Live Viewboard (Selection Active)")
            await self.replace_controls(
                f"Targeting: **{piece_name.upper()}**\n"
                f"{color_legend(target_squares)}\n\n"
                f"👉 *Tap the color of the exact piece you want to move!*",
                ColorPickView, squares=target_squares)

    # ------------------- Phase A: pick the exact piece --------------------
    async def pick_square(self, interaction: discord.Interaction, token: int, idx: int) -> None:
        await interaction.response.defer()
        async with self.lock:
            if self.result is not None or token != self.nav_token:
                return
            if idx >= len(self.highlighted_squares):
                return
            self.touch()
            board = self.board
            square = self.highlighted_squares[idx]
            self.active_square = square
            sq_name = chess.square_name(square)

            # Knights jump in L-shapes: they get a numbered list of landing squares
            # for their ONE jump this turn (a knight never moves twice per turn).
            if self.selected_piece_type == chess.KNIGHT:
                moves = moves_from_square(board, square)
                moves.sort(key=lambda m: (chess.square_file(m.to_square),
                                          chess.square_rank(m.to_square)))
                self.numbered_moves = {i + 1: m for i, m in enumerate(moves[:8])}
                legend = "   ".join(
                    f"{INT_TO_NUM_EMOJI[n]} → {chess.square_name(m.to_square)}"
                    + (" (capture)" if board.is_capture(m) else "")
                    for n, m in self.numbered_moves.items())
                await self.replace_controls(
                    f"Knight on **{sq_name}** locked! 🎯\n"
                    f"Each number = ONE single L-jump this turn (a knight never moves twice):\n"
                    f"{legend}\n\n"
                    f"Tap the **number** of the landing square.",
                    StepView, steps=self.numbered_moves)
                return

            # Every other piece: directions built from real legal moves only.
            self.move_map = build_move_map(board, square)
            await self.replace_controls(
                f"Piece on **{sq_name}** locked! 🎯\n"
                f"Available directions: {direction_legend(self.move_map)}\n\n"
                f"Tap a **direction** below.",
                DirectionView, move_map=self.move_map)

    # ---------------------- Phase B: pick a direction ---------------------
    async def pick_direction(self, interaction: discord.Interaction, token: int,
                             emoji: str) -> None:
        await interaction.response.defer()
        async with self.lock:
            if self.result is not None or token != self.nav_token:
                return
            if self.active_square is None or not self.move_map:
                return
            steps_map = self.move_map.get(emoji)
            if not steps_map:
                return                      # direction wasn't offered; ignore
            self.touch()
            self.numbered_moves = dict(steps_map)
            await self.replace_controls(
                f"Direction confirmed: {emoji}\n"
                f"{step_legend(self.board, steps_map)}\n\n"
                f"Tap a **step count** — only squares that are legal right now are listed.",
                StepView, steps=self.numbered_moves)

    # --------------- Phase C: pick a number -> execute / promote ----------
    async def pick_step(self, interaction: discord.Interaction, token: int, number: int) -> None:
        await interaction.response.defer()
        async with self.lock:
            if self.result is not None or token != self.nav_token:
                return
            if not self.numbered_moves:
                return
            move = self.numbered_moves.get(number)
            if move is None:
                return                      # number wasn't offered; ignore
            self.touch()
            board = self.board

            # Pawn reached the last rank -> let the player pick the promotion piece.
            if move.promotion:
                self.pending_promotion = (move.from_square, move.to_square)
                self.promo_map = PROMO_WHITE if board.turn == chess.WHITE else PROMO_BLACK
                self.numbered_moves = None
                menu = "   ".join(f"{e} = {chess.piece_name(pt).capitalize()}"
                                  for e, pt in self.promo_map.items())
                await self.replace_controls(
                    f"⭐ **PAWN PROMOTION!** Your pawn reaches the last rank.\n"
                    f"{menu}\n\n"
                    f"Tap the piece you want your pawn to become!",
                    PromotionView, promo_map=self.promo_map)
                return

            await self.finish_move(move)

    # ---------------------- Phase D: promotion piece ----------------------
    async def pick_promotion(self, interaction: discord.Interaction, token: int,
                             emoji: str) -> None:
        await interaction.response.defer()
        async with self.lock:
            if self.result is not None or token != self.nav_token:
                return
            if not self.pending_promotion or not self.promo_map or emoji not in self.promo_map:
                return
            self.touch()
            board = self.board
            frm, to = self.pending_promotion
            move = chess.Move(frm, to, promotion=self.promo_map[emoji])
            self.pending_promotion = None
            self.promo_map = None
            if move not in board.legal_moves:   # safety net; shouldn't happen
                self.reset_selection()
                await self.replace_controls(
                    "⚠️ That promotion is no longer valid — pick a piece class above "
                    "to restart your selection.")
                return
            await self.finish_move(move)

    # ----------------------- Cancel / go back one step --------------------
    async def cancel_selection(self, interaction: discord.Interaction, token: int) -> None:
        await interaction.response.defer()
        async with self.lock:
            if self.result is not None or token != self.nav_token:
                return
            self.touch()
            self.reset_selection()
            board_str, _ = render_board(self.board, self.theme)
            await self.edit_board(board_str, "Live Viewboard")
            await self.replace_controls("↩️ Selection cleared.\n*Waiting on piece selection above...*")

    # ====================== Resign / draw buttons (Msg 2) ==================
    async def on_resign_button(self, interaction: discord.Interaction) -> None:
        if self.result is not None:
            await deny(interaction, "🏁 This game is already over.")
            return
        color = self.color_of(interaction.user.id)
        if color is None:
            await deny(interaction, "🚫 Only the players can resign.")
            return
        side = "WHITE" if color == chess.WHITE else "BLACK"
        await interaction.response.send_message(
            f"🏳️ Really resign as **{side}**? This ends the game.",
            view=ResignConfirmView(self, color, interaction.user.id), ephemeral=True)

    async def resign(self, color: bool) -> None:
        async with self.lock:
            if self.result is not None:
                return
            loser = "WHITE" if color == chess.WHITE else "BLACK"
            winner = "BLACK" if color == chess.WHITE else "WHITE"
            await self.end_game(f"🏳️ **{loser} RESIGNS — {winner} WINS!**", winner=not color)

    async def on_offer_draw_button(self, interaction: discord.Interaction) -> None:
        if self.result is not None:
            await deny(interaction, "🏁 This game is already over.")
            return
        color = self.color_of(interaction.user.id)
        if color is None:
            await deny(interaction, "🚫 Only the players can offer a draw.")
            return
        await interaction.response.defer(ephemeral=True)
        async with self.lock:
            if self.result is not None:
                await deny(interaction, "🏁 This game is already over.")
                return
            if self.draw_offer is not None:
                await deny(interaction, "🤝 A draw offer is already on the table.")
                return
            self.touch()
            offerer = "WHITE" if color == chess.WHITE else "BLACK"
            self.draw_offer = color
            self.draw_view = DrawOfferView(self, color)
            self.draw_msg = await self.channel.send(
                content=f"<@{self.player_id(not color)}>",
                embed=discord.Embed(
                    title="🤝 Draw offer",
                    description=(f"**{offerer}** offers a draw. Opponent: accept or decline below — "
                                 f"or simply make a move to decline."),
                    color=self.theme["color"]),
                view=self.draw_view)
        await deny(interaction, "🤝 Draw offer sent.")

    async def on_claim_draw_button(self, interaction: discord.Interaction) -> None:
        """Claimable draws: threefold repetition & the 50-move rule."""
        if self.result is not None:
            await deny(interaction, "🏁 This game is already over.")
            return
        if self.color_of(interaction.user.id) is None:
            await deny(interaction, "🚫 Only the players can claim a draw.")
            return
        await interaction.response.defer(ephemeral=True)
        async with self.lock:
            if self.result is not None:
                await deny(interaction, "🏁 This game is already over.")
                return
            board = self.board
            if board.can_claim_threefold_repetition():
                await self.end_game("🤝 **DRAW CLAIMED — threefold repetition!** "
                                    "The exact same position (same turn, same rights) occurred 3 times.")
                await deny(interaction, "🤝 Draw claimed.")
            elif board.can_claim_fifty_moves():
                await self.end_game("🤝 **DRAW CLAIMED — 50-move rule!** "
                                    "50 consecutive moves passed with no pawn move and no capture.")
                await deny(interaction, "🤝 Draw claimed.")
            else:
                await deny(interaction,
                           "❌ No draw claim available: the position hasn't repeated 3 times, "
                           "and there haven't been 50 moves without a pawn move or capture.")

    async def accept_draw(self, offered_by: bool) -> None:
        async with self.lock:
            if self.result is not None or self.draw_offer != offered_by:
                return
            await self.end_game("🤝 **DRAW BY MUTUAL AGREEMENT!**")

    async def decline_draw(self, offered_by: bool, decliner_id: int) -> None:
        async with self.lock:
            if self.result is not None or self.draw_offer != offered_by:
                return
            await self.clear_draw_offer()
            try:
                await self.channel.send(f"❌ <@{decliner_id}> declined the draw offer.",
                                        delete_after=10)
            except discord.HTTPException:
                pass


# ===========================================================================
# Views
# ===========================================================================
class PieceSelectionView(GameView):
    """Message 2 — the persistent piece-class console (plus resign / draw)."""

    def __init__(self, game: ChessGame):
        super().__init__(timeout=None)
        self.game = game
        pieces = [("♟️ Pawn", chess.PAWN, "pawn", 0), ("🐴 Knight", chess.KNIGHT, "knight", 0),
                  ("🧙 Bishop", chess.BISHOP, "bishop", 0), ("🏰 Rook", chess.ROOK, "rook", 1),
                  ("👸 Queen", chess.QUEEN, "queen", 1), ("🤴 King", chess.KING, "king", 1)]
        for label, ptype, name, row in pieces:
            self.add_item(ActionButton(
                lambda i, p=ptype, n=name: game.on_piece_button(i, p, n),
                label=label, style=discord.ButtonStyle.primary, row=row))
        self.add_item(ActionButton(game.on_resign_button, label="Resign", emoji="🏳️",
                                   style=discord.ButtonStyle.danger, row=2))
        self.add_item(ActionButton(game.on_offer_draw_button, label="Offer Draw", emoji="🤝",
                                   style=discord.ButtonStyle.secondary, row=2))
        self.add_item(ActionButton(game.on_claim_draw_button, label="Claim Draw", emoji="📢",
                                   style=discord.ButtonStyle.secondary, row=2))


class NavView(GameView):
    """Base for Navigation Console views. Every phase gets a fresh token; a view
    whose token is no longer current is dead, so a stale tap can never act."""

    def __init__(self, game: ChessGame, token: int):
        super().__init__(timeout=None)
        self.game = game
        self.token = token

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        g = self.game
        if g.result is not None:
            await deny(interaction, "🏁 This game is over.")
            return False
        if self.token != g.nav_token:
            await deny(interaction, "⌛ Those controls are out of date — use the newest console.")
            return False
        if not g.can_act(interaction.user.id):
            await deny(interaction, g.not_allowed_text(interaction.user.id))
            return False
        return True

    def cancel_button(self, row: int) -> ActionButton:
        game, token = self.game, self.token
        return ActionButton(lambda i: game.cancel_selection(i, token), label="Cancel",
                            emoji="↩️", style=discord.ButtonStyle.secondary, row=row)


class ColorPickView(NavView):
    """Phase A — one coloured button per piece that can legally move."""

    def __init__(self, game: ChessGame, token: int, squares: list[int]):
        super().__init__(game, token)
        shown = squares[:len(PIECE_COLORS)]
        for idx, sq in enumerate(shown):
            self.add_item(ActionButton(
                lambda i, k=idx: game.pick_square(i, token, k),
                emoji=PIECE_COLORS[idx], label=chess.square_name(sq),
                style=discord.ButtonStyle.secondary, row=idx // 5))
        self.add_item(self.cancel_button(row=(len(shown) + 4) // 5))


class DirectionView(NavView):
    """Phase B — the 8-way compass; only directions with legal moves are lit."""

    def __init__(self, game: ChessGame, token: int,
                 move_map: dict[str, dict[int, chess.Move]]):
        super().__init__(game, token)
        for r, row in enumerate(COMPASS_LAYOUT):
            for emoji in row:
                if emoji is None:
                    self.add_item(self.cancel_button(row=r))
                    continue
                available = emoji in move_map
                self.add_item(ActionButton(
                    lambda i, e=emoji: game.pick_direction(i, token, e),
                    emoji=emoji, disabled=not available, row=r,
                    style=discord.ButtonStyle.primary if available
                    else discord.ButtonStyle.secondary))


class StepView(NavView):
    """Phase C — numbered buttons (1️⃣..8️⃣), each labelled with its landing square."""

    def __init__(self, game: ChessGame, token: int, steps: dict[int, chess.Move]):
        super().__init__(game, token)
        numbers = sorted(steps)
        for pos, n in enumerate(numbers):
            self.add_item(ActionButton(
                lambda i, k=n: game.pick_step(i, token, k),
                emoji=INT_TO_NUM_EMOJI[n], label=move_button_label(game.board, steps[n]),
                style=discord.ButtonStyle.success, row=pos // 5))
        self.add_item(self.cancel_button(row=(len(numbers) + 4) // 5))


class PromotionView(NavView):
    """Phase D — the four promotion choices."""

    def __init__(self, game: ChessGame, token: int, promo_map: dict[str, int]):
        super().__init__(game, token)
        for emoji, ptype in promo_map.items():
            self.add_item(ActionButton(
                lambda i, e=emoji: game.pick_promotion(i, token, e),
                emoji=emoji, label=chess.piece_name(ptype).capitalize(),
                style=discord.ButtonStyle.primary, row=0))
        self.add_item(self.cancel_button(row=1))


class ResignConfirmView(GameView):
    """Private 'are you sure?' so a mis-tap can't end the game."""

    def __init__(self, game: ChessGame, color: bool, user_id: int):
        super().__init__(timeout=60)
        self.game = game
        self.color = color
        self.user_id = user_id
        self.add_item(ActionButton(self.confirm, label="Yes, resign", emoji="🏳️",
                                   style=discord.ButtonStyle.danger))
        self.add_item(ActionButton(self.keep, label="Keep playing",
                                   style=discord.ButtonStyle.secondary))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.user_id

    async def confirm(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(content="🏳️ Resignation submitted.", view=None)
        self.stop()
        await self.game.resign(self.color)

    async def keep(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(content="👍 Good luck — game on!", view=None)
        self.stop()


class DrawOfferView(GameView):
    """Public Accept / Decline prompt — only the opponent may answer."""

    def __init__(self, game: ChessGame, offered_by: bool):
        super().__init__(timeout=None)
        self.game = game
        self.offered_by = offered_by
        self.add_item(ActionButton(self.accept, label="Accept Draw", emoji="🤝",
                                   style=discord.ButtonStyle.success))
        self.add_item(ActionButton(self.decline, label="Decline", emoji="❌",
                                   style=discord.ButtonStyle.danger))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        g = self.game
        if g.result is not None or g.draw_offer != self.offered_by:
            await deny(interaction, "⌛ This draw offer is no longer active.")
            return False
        if interaction.user.id != g.player_id(not self.offered_by):
            await deny(interaction, "🚫 Only the opponent can answer a draw offer.")
            return False
        return True

    async def accept(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        await self.game.accept_draw(self.offered_by)

    async def decline(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        await self.game.decline_draw(self.offered_by, interaction.user.id)


# ===========================================================================
# Lobby — a challenge anyone can accept (or Hot-seat for solo play)
# ===========================================================================
class ChessLobby:
    def __init__(self, console: Any, launch: Any, channel: Any, host: Any,
                 opponent_id: Optional[int], minutes: Optional[float]):
        self.console = console
        self.launch = launch
        self.channel = channel
        self.host_id: int = host.id
        self.opponent_id = opponent_id
        self.minutes = minutes
        self.message: Optional[discord.Message] = None
        self.view: Optional[LobbyView] = None
        self.started = False
        self.closed = False
        self.lock = asyncio.Lock()

    def embed(self) -> discord.Embed:
        theme = get_theme(self.launch.theme)
        opp = (f"<@{self.opponent_id}> (challenged)" if self.opponent_id
               else "🔓 Open — anyone can accept")
        clock = (f"⏱️ {fmt_clock(self.minutes * 60)} per side" if self.minutes is not None
                 else "♾️ Untimed")
        embed = discord.Embed(
            title="♟️ Emoji Chess — Challenge",
            description=(f"<@{self.host_id}> wants to play chess!\n\n"
                         f"**Opponent:** {opp}\n**Clock:** {clock}\n"
                         f"**Colors:** assigned randomly when the game starts\n\n"
                         "Tap **Accept Challenge** to play a rated game, or the host can tap "
                         "**Hot-seat** to play both sides alone (unrated)."),
            color=theme["color"])
        embed.set_footer(text=f"Theme: {theme['label']} · expires in {LOBBY_TIMEOUT // 60} minutes")
        return embed

    async def begin(self, opponent_id: Optional[int]) -> bool:
        """Start the game. opponent_id=None means hot-seat."""
        async with self.lock:
            if self.started or self.closed:
                return False
            self.started = True
        hotseat = opponent_id is None
        if hotseat:
            white = black = self.host_id
        else:
            seats = [self.host_id, int(opponent_id)]
            random.shuffle(seats)
            white, black = seats
        game = ChessGame(self.console, self.launch, self.channel, white, black, hotseat,
                         self.minutes)
        if self.view is not None:
            self.view.stop()
        if self.message is not None:
            try:
                await self.message.delete()
            except discord.HTTPException:
                pass
        try:
            await game.launch_board()
        except discord.HTTPException:
            log.exception("Could not post the chess dashboard")
            self.console.release(self.launch.channel_id, self.launch.game_id)
            try:
                await self.channel.send("⚠️ I couldn't post the chess board here. I need **Send Messages** "
                                        "and **Embed Links** in this channel.")
            except discord.HTTPException:
                pass
            return False
        return True

    async def close(self, text: str) -> None:
        async with self.lock:
            if self.started or self.closed:
                return
            self.closed = True
        if self.view is not None:
            self.view.stop()
        if self.message is not None:
            try:
                await self.message.edit(
                    embed=discord.Embed(title="♟️ Emoji Chess — Challenge", description=text,
                                        color=get_theme(self.launch.theme)["color"]),
                    view=None)
            except discord.HTTPException:
                pass
        self.console.release(self.launch.channel_id, self.launch.game_id)


class LobbyView(GameView):
    def __init__(self, lobby: ChessLobby):
        super().__init__(timeout=LOBBY_TIMEOUT)
        self.lobby = lobby
        self.add_item(ActionButton(self.on_accept, label="Accept Challenge", emoji="⚔️",
                                   style=discord.ButtonStyle.success))
        self.add_item(ActionButton(self.on_hotseat, label="Hot-seat (unrated)", emoji="🪑",
                                   style=discord.ButtonStyle.primary))
        self.add_item(ActionButton(self.on_cancel, label="Cancel", emoji="✖️",
                                   style=discord.ButtonStyle.danger))

    async def on_timeout(self) -> None:
        await self.lobby.close("⌛ This challenge expired — nobody accepted in time.")

    async def on_accept(self, interaction: discord.Interaction) -> None:
        lobby = self.lobby
        uid = interaction.user.id
        if uid == lobby.host_id:
            await deny(interaction, "You can't accept your own challenge — tap **Hot-seat** "
                                    "to play both sides yourself.")
            return
        if lobby.opponent_id is not None and uid != lobby.opponent_id:
            await deny(interaction, f"This challenge is reserved for <@{lobby.opponent_id}>.")
            return
        await interaction.response.defer()
        await lobby.begin(uid)

    async def on_hotseat(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.lobby.host_id:
            await deny(interaction, "Only the host can start a hot-seat game.")
            return
        await interaction.response.defer()
        await self.lobby.begin(None)

    async def on_cancel(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.lobby.host_id:
            await deny(interaction, "Only the host can cancel this challenge.")
            return
        await interaction.response.defer()
        await self.lobby.close("✖️ The host cancelled this challenge.")


# ===========================================================================
# Cartridge entry point (see the CARTRIDGE CONTRACT at the top of main.py)
# ===========================================================================
async def start(interaction: discord.Interaction, console: Any, launch: Any,
                minutes: Optional[float] = None,
                opponent: Optional[discord.abc.User] = None, **_: Any) -> bool:
    host = interaction.user
    channel = interaction.channel
    if channel is None:
        await console.reply(interaction, content="♟️ Chess needs a server channel.")
        return False
    if opponent is not None:
        if opponent.bot:
            await console.reply(interaction, content="🤖 Bots can't play chess — challenge a human!")
            return False
        if opponent.id == host.id:
            await console.reply(interaction, content="You can't challenge yourself — leave "
                                                     "**opponent** empty and use **Hot-seat** instead.")
            return False
    if minutes is not None:
        minutes = max(1.0, min(180.0, float(minutes)))

    lobby = ChessLobby(console, launch, channel, host,
                       opponent.id if opponent is not None else None, minutes)
    view = LobbyView(lobby)
    lobby.view = view
    try:
        lobby.message = await channel.send(
            content=f"<@{opponent.id}> you've been challenged!" if opponent is not None else None,
            embed=lobby.embed(), view=view)
    except discord.HTTPException as exc:
        await console.reply(
            interaction,
            content=f"⚠️ I couldn't post in this channel (HTTP {exc.status}). "
                    "I need **Send Messages** and **Embed Links** here.")
        return False
    await console.reply(interaction, content="♟️ Challenge posted! Waiting for an opponent…")
    return True
