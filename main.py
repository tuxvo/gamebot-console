"""
🎮 GAMEBOT CONSOLE — main.py
=============================================================================
A 100% pure-Python, zero-AI retro tabletop console for Discord.
No external APIs. No AI. Every rule, dice roll and board is deterministic
Python (plus honest random dice).

Cartridges (one module each, lazily loaded from games/):
    ♟️  Emoji Chess        games/chess_game.py   FREE
    🚢  Fleet Command      games/fleet.py        FREE   (hidden-fleet naval duel)
    💎  Gem Pits           games/gempits.py      FREE   (mancala-style strategy)
    🔤  Word Grid          games/wordgrid.py     PRO
    🏙️  Property Tycoon    games/tycoon.py       PRO

CARTRIDGE CONTRACT
------------------
Every cartridge module exposes exactly one entry point:

    async def start(interaction, console, launch, **options) -> bool

  * interaction  The slash-command / select-menu interaction that launched it.
                 main.py has ALREADY deferred it, so answer with
                 `await console.reply(interaction, content=..., embed=...)`.
  * console      The shared `Console` service (SQLite stats, Pro checks, the
                 per-channel game-slot registry).
  * launch       A `LaunchContext` (game_id, game_key, theme, pro, host_id,
                 guild_id, channel_id).
  * returns      True  -> a lobby/game was created. The cartridge now OWNS the
                          channel slot and MUST call
                          `console.release(launch.channel_id, launch.game_id)`
                          when that game ends, is cancelled or times out.
                 False -> nothing was started; main.py frees the slot for you.

Cartridges never import main.py (no circular imports); everything they need
arrives through `console` and `launch`.
=============================================================================
"""
from __future__ import annotations

import asyncio
import importlib
import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Optional

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
log = logging.getLogger("gamebot")

# ===========================================================================
# CONFIG
# ===========================================================================
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = os.getenv("DB_PATH", "").strip() or str(BASE_DIR / "bot_data.db")

STATUS_TEXT = "🎮 /play | Chess · Fleet Command · Gem Pits · Word Grid · Tycoon"
FREE_CHANNEL_LIMIT = 1          # free tier: concurrent active games per channel
MAX_GAME_AGE = 12 * 60 * 60     # safety net: a slot older than this is reclaimed


def _parse_ids(raw: str) -> set[int]:
    """'123, 456;789' -> {123, 456, 789} (anything that isn't digits is ignored)."""
    ids: set[int] = set()
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))
    return ids


# --- Local Pro grants (you can also hard-code IDs here: PRO_USERS |= {123}) ---
PRO_USERS: set[int] = _parse_ids(os.getenv("PRO_USERS", ""))
PRO_SERVERS: set[int] = _parse_ids(os.getenv("PRO_SERVERS", ""))
# --- Discord App Subscriptions (Developer Portal -> Monetization -> SKUs) ---
PRO_SKU_IDS: set[int] = _parse_ids(os.getenv("PRO_SKU_IDS", ""))
PRO_UPGRADE_URL = os.getenv("PRO_UPGRADE_URL", "").strip()
RECORD_FREE_TIER_STATS = os.getenv("RECORD_FREE_TIER_STATS", "false").strip().lower() in (
    "1", "true", "yes", "on")
DEV_GUILD_ID = os.getenv("DEV_GUILD_ID", "").strip()


# ===========================================================================
# CARTRIDGE + THEME CATALOG
# ===========================================================================
@dataclass(frozen=True)
class Cartridge:
    key: str
    name: str
    emoji: str
    module: str
    pro_only: bool
    blurb: str
    players: str


CARTRIDGES: dict[str, Cartridge] = {c.key: c for c in (
    Cartridge("chess", "Emoji Chess", "♟️", "games.chess_game", False,
              "Full legal chess — castling, en passant, promotion, clocks and every draw rule, "
              "played entirely with buttons.", "2 players"),
    Cartridge("fleet", "Fleet Command", "🚢", "games.fleet", False,
              "Hide your fleet, hunt theirs. You only ever see your own board — shots land on theirs.",
              "2 players"),
    Cartridge("gempits", "Gem Pits", "💎", "games.gempits", False,
              "Sow gems round the board, steal with captures, chain extra turns. No dice — pure strategy.",
              "2 players"),
    Cartridge("wordgrid", "Word Grid", "🔤", "games.wordgrid", True,
              "15×15 bonus-grid word battle with private tile racks.", "2–4 players"),
    Cartridge("tycoon", "Property Tycoon", "🏙️", "games.tycoon", True,
              "Buy districts, collect rent, draw event cards, trade and bankrupt your rivals.",
              "2–4 players"),
)}

DEFAULT_THEME = "classic"


@dataclass(frozen=True)
class Theme:
    key: str
    name: str
    emoji: str
    color: int
    preview: str


THEMES: dict[str, Theme] = {t.key: t for t in (
    Theme("classic", "Classic Retro", "📼", 0xF1C40F, "⬜⬛⬜⬛⬜⬛⬜⬛"),
    Theme("neon", "Neon Cyber", "🌃", 0x00E5FF, "🟦🟪🟦🟪🟦🟪🟦🟪"),
    Theme("midnight", "Midnight Dark", "🌌", 0x273248, "🟫⬛🟫⬛🟫⬛🟫⬛"),
)}


@dataclass(frozen=True)
class LaunchContext:
    """Everything a cartridge needs to know about the launch that created it."""
    game_id: str
    game_key: str
    theme: str
    pro: bool
    host_id: int
    guild_id: int
    channel_id: int


# ===========================================================================
# 💰 MONETIZATION — is_pro()
# ===========================================================================
def is_pro(interaction: discord.Interaction) -> bool:
    """True when the person who triggered `interaction` has Pro. Checks, in order:
       1. local PRO_USERS set          (the invoking user)
       2. local PRO_SERVERS set        (the server the interaction happened in)
       3. interaction.entitlements     (Discord App Subscriptions — user OR server
                                        subscriptions; Discord already scopes the
                                        list to this user + guild)."""
    user = interaction.user
    if user is not None and user.id in PRO_USERS:
        return True
    if interaction.guild_id is not None and interaction.guild_id in PRO_SERVERS:
        return True
    for ent in getattr(interaction, "entitlements", None) or []:
        try:
            if getattr(ent, "deleted", False):
                continue
            if ent.is_expired():
                continue
            if PRO_SKU_IDS and ent.sku_id not in PRO_SKU_IDS:
                continue
            return True
        except Exception:  # a malformed entitlement must never crash a command
            log.exception("Could not evaluate entitlement %r", ent)
    return False


PRO_FEATURES = (
    "🔤 **Word Grid** and 🏙️ **Property Tycoon** cartridges",
    "🎨 **Board themes** — Classic Retro, Neon Cyber, Midnight Dark",
    "📈 **Persistent ELO & leaderboards** (`/leaderboard`)",
    "♾️ **Unlimited concurrent games** in every channel",
)


def upsell_embed(feature: str) -> discord.Embed:
    embed = discord.Embed(
        title="🔒 Pro Feature",
        description=f"**{feature}** is part of **Gamebot Console Pro**.",
        color=0xF5B700,
    )
    embed.add_field(name="⭐ Pro unlocks", value="\n".join(PRO_FEATURES), inline=False)
    embed.add_field(
        name="🆓 Always free",
        value="♟️ Emoji Chess · 🚢 Fleet Command · 💎 Gem Pits\n"
              "Default theme · 1 active game per channel",
        inline=False)
    if not (PRO_SKU_IDS or PRO_UPGRADE_URL):
        embed.set_footer(text="Ask a server admin or the bot owner about enabling Pro.")
    return embed


def channel_busy_embed() -> discord.Embed:
    return discord.Embed(
        title="⏳ This channel already has a game running",
        description=(f"Free servers can run **{FREE_CHANNEL_LIMIT} active game per channel**.\n\n"
                     "Finish (or cancel) the current game, start yours in another channel, "
                     "or go **Pro** for unlimited concurrent games."),
        color=0xF5B700,
    )


def upsell_view() -> Optional[discord.ui.View]:
    """A subscribe/premium button when monetization is configured, else None."""
    view = discord.ui.View(timeout=None)
    added = False
    if PRO_SKU_IDS:
        try:
            view.add_item(discord.ui.Button(style=discord.ButtonStyle.premium,
                                            sku_id=min(PRO_SKU_IDS)))
            added = True
        except Exception:
            log.warning("This discord.py build has no premium buttons; upgrade to >= 2.4.")
    if PRO_UPGRADE_URL:
        view.add_item(discord.ui.Button(style=discord.ButtonStyle.link, label="Get Pro",
                                        url=PRO_UPGRADE_URL, emoji="⭐"))
        added = True
    return view if added else None


# ===========================================================================
# 💾 SQLITE — bot_data.db (settings, stats, ELO, match log)
# ===========================================================================
class Database:
    """Thread-safe sqlite3 wrapper. Methods are synchronous (fast, local file);
    async callers go through asyncio.to_thread so the event loop never blocks."""

    ELO_START = 1000.0
    ELO_K = 32.0
    ELO_FLOOR = 100.0

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript("""
                CREATE TABLE IF NOT EXISTS user_settings (
                    user_id INTEGER PRIMARY KEY,
                    theme   TEXT NOT NULL DEFAULT 'classic'
                );
                CREATE TABLE IF NOT EXISTS stats (
                    guild_id   INTEGER NOT NULL,
                    user_id    INTEGER NOT NULL,
                    game       TEXT    NOT NULL,
                    elo        REAL    NOT NULL DEFAULT 1000,
                    wins       INTEGER NOT NULL DEFAULT 0,
                    losses     INTEGER NOT NULL DEFAULT 0,
                    draws      INTEGER NOT NULL DEFAULT 0,
                    games      INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL    NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id, game)
                );
                CREATE INDEX IF NOT EXISTS idx_stats_board ON stats (guild_id, game, elo DESC);
                CREATE TABLE IF NOT EXISTS matches (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id    INTEGER NOT NULL,
                    channel_id  INTEGER NOT NULL,
                    game        TEXT    NOT NULL,
                    ranking     TEXT    NOT NULL,
                    finished_at REAL    NOT NULL
                );
            """)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    # ------------------------------ settings ------------------------------
    def load_themes(self) -> dict[int, str]:
        with self._lock:
            rows = self._conn.execute("SELECT user_id, theme FROM user_settings").fetchall()
        return {int(r["user_id"]): str(r["theme"]) for r in rows}

    def save_theme(self, user_id: int, theme: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO user_settings (user_id, theme) VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET theme = excluded.theme",
                (user_id, theme))

    # ----------------------------- stats / ELO -----------------------------
    def record_match(self, guild_id: int, channel_id: int, game: str,
                     ranking: list[list[int]]) -> dict[int, tuple[float, float]]:
        """Record one finished, RATED match.

        `ranking` is best -> worst, each entry a list of user IDs that tied:
            [[winner], [loser]]            2-player decisive
            [[a, b]]                       2-player draw (everyone tied)
            [[winner], [x, y, z]]          multiplayer: winner beat everyone
        ELO is applied pairwise (every pair is a mini-match) with K split across
        opponents, so 3-4 player games move ratings by a sensible amount.
        Returns {user_id: (old_elo, new_elo)}."""
        players = [uid for group in ranking for uid in group]
        if not players or len(set(players)) != len(players):
            return {}
        now = time.time()
        with self._lock, self._conn:
            cur = self._conn.cursor()
            current: dict[int, tuple[float, int, int, int, int]] = {}
            for uid in players:
                row = cur.execute(
                    "SELECT elo, wins, losses, draws, games FROM stats "
                    "WHERE guild_id=? AND user_id=? AND game=?",
                    (guild_id, uid, game)).fetchone()
                if row is None:
                    current[uid] = (self.ELO_START, 0, 0, 0, 0)
                else:
                    current[uid] = (float(row["elo"]), int(row["wins"]), int(row["losses"]),
                                    int(row["draws"]), int(row["games"]))

            rank_of = {uid: r for r, group in enumerate(ranking) for uid in group}
            deltas = {uid: 0.0 for uid in players}
            n = len(players)
            if n >= 2:
                k = self.ELO_K / (n - 1)
                for a in players:
                    for b in players:
                        if a == b:
                            continue
                        expected = 1.0 / (1.0 + 10 ** ((current[b][0] - current[a][0]) / 400.0))
                        if rank_of[a] < rank_of[b]:
                            score = 1.0
                        elif rank_of[a] == rank_of[b]:
                            score = 0.5
                        else:
                            score = 0.0
                        deltas[a] += k * (score - expected)

            changes: dict[int, tuple[float, float]] = {}
            for uid in players:
                elo, wins, losses, draws, games = current[uid]
                r = rank_of[uid]
                if len(ranking) == 1:
                    draws += 1                      # everybody tied
                elif r == 0:
                    if len(ranking[0]) == 1:
                        wins += 1
                    else:
                        draws += 1                  # tied for first
                else:
                    losses += 1
                new_elo = max(self.ELO_FLOOR, elo + deltas[uid])
                cur.execute(
                    "INSERT INTO stats (guild_id, user_id, game, elo, wins, losses, draws, "
                    "games, updated_at) VALUES (?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(guild_id, user_id, game) DO UPDATE SET "
                    "elo=excluded.elo, wins=excluded.wins, losses=excluded.losses, "
                    "draws=excluded.draws, games=excluded.games, updated_at=excluded.updated_at",
                    (guild_id, uid, game, new_elo, wins, losses, draws, games + 1, now))
                changes[uid] = (elo, new_elo)
            cur.execute(
                "INSERT INTO matches (guild_id, channel_id, game, ranking, finished_at) "
                "VALUES (?,?,?,?,?)",
                (guild_id, channel_id, game, json.dumps(ranking), now))
        return changes

    def leaderboard(self, guild_id: int, game: str, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            if game == "all":
                rows = self._conn.execute(
                    "SELECT user_id, SUM(wins) AS wins, SUM(losses) AS losses, "
                    "SUM(draws) AS draws, SUM(games) AS games, AVG(elo) AS elo "
                    "FROM stats WHERE guild_id=? GROUP BY user_id "
                    "ORDER BY wins DESC, games ASC, user_id ASC LIMIT ?",
                    (guild_id, limit)).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT user_id, elo, wins, losses, draws, games FROM stats "
                    "WHERE guild_id=? AND game=? "
                    "ORDER BY elo DESC, wins DESC, games ASC, user_id ASC LIMIT ?",
                    (guild_id, game, limit)).fetchall()
        return [dict(r) for r in rows]

    def user_rows(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT game, elo, wins, losses, draws, games FROM stats "
                "WHERE guild_id=? AND user_id=? ORDER BY game",
                (guild_id, user_id)).fetchall()
        return [dict(r) for r in rows]

    def user_rank(self, guild_id: int, user_id: int, game: str) -> Optional[int]:
        with self._lock:
            row = self._conn.execute(
                "SELECT elo FROM stats WHERE guild_id=? AND user_id=? AND game=?",
                (guild_id, user_id, game)).fetchone()
            if row is None:
                return None
            ahead = self._conn.execute(
                "SELECT COUNT(*) AS c FROM stats WHERE guild_id=? AND game=? AND elo > ?",
                (guild_id, game, float(row["elo"]))).fetchone()
        return int(ahead["c"]) + 1


# ===========================================================================
# 🕹️ CONSOLE — the service object handed to every cartridge
# ===========================================================================
class Console:
    def __init__(self, bot: "GameBot", db: Database):
        self.bot = bot
        self.db = db
        # channel_id -> {game_id: (game_key, host_id, acquired_at_monotonic)}
        self._active: dict[int, dict[str, tuple[str, int, float]]] = {}
        self._themes: dict[int, str] = {}

    async def load(self) -> None:
        self._themes = await asyncio.to_thread(self.db.load_themes)

    # ---------------------------- Pro checks -----------------------------
    @staticmethod
    def is_pro(interaction: discord.Interaction) -> bool:
        return is_pro(interaction)

    # ------------------------------ themes -------------------------------
    def theme_for(self, user_id: int, pro: bool) -> str:
        """The skin a host gets: saved choice if they are Pro, otherwise default."""
        if not pro:
            return DEFAULT_THEME
        key = self._themes.get(user_id, DEFAULT_THEME)
        return key if key in THEMES else DEFAULT_THEME

    async def set_theme(self, user_id: int, theme: str) -> None:
        self._themes[user_id] = theme
        await asyncio.to_thread(self.db.save_theme, user_id, theme)

    # ------------------------- active-game registry ----------------------
    def _purge(self, channel_id: int) -> None:
        games = self._active.get(channel_id)
        if not games:
            return
        cutoff = time.monotonic() - MAX_GAME_AGE
        for gid in [g for g, (_, _, t) in games.items() if t < cutoff]:
            games.pop(gid, None)
        if not games:
            self._active.pop(channel_id, None)

    def active_count(self, channel_id: int) -> int:
        self._purge(channel_id)
        return len(self._active.get(channel_id, {}))

    def acquire(self, channel_id: int, game_key: str, host_id: int) -> str:
        game_id = uuid.uuid4().hex[:8]
        self._active.setdefault(channel_id, {})[game_id] = (game_key, host_id, time.monotonic())
        return game_id

    def release(self, channel_id: int, game_id: str) -> None:
        games = self._active.get(channel_id)
        if not games:
            return
        games.pop(game_id, None)
        if not games:
            self._active.pop(channel_id, None)

    # ---------------------------- stats / ELO ----------------------------
    async def record_match(self, guild_id: int, channel_id: int, game: str,
                           ranking: list[list[int]], pro: bool = False
                           ) -> Optional[dict[int, tuple[float, float]]]:
        """Persist a finished rated match. Returns {user_id: (old_elo, new_elo)} or
        None when nothing was stored (free host while RECORD_FREE_TIER_STATS=false)."""
        if not (pro or RECORD_FREE_TIER_STATS):
            return None
        try:
            return await asyncio.to_thread(self.db.record_match, guild_id, channel_id,
                                           game, ranking)
        except Exception:
            log.exception("Failed to record %s match", game)
            return None

    # ------------------------------ replying -----------------------------
    async def reply(self, interaction: discord.Interaction, *, content: Optional[str] = None,
                    embed: Optional[discord.Embed] = None,
                    view: Optional[discord.ui.View] = None) -> None:
        """Answer an interaction privately, whether or not it was already deferred.
        Deferred (launch flow) -> replaces the placeholder / launcher message.
        Fresh -> sends a new ephemeral message."""
        if interaction.response.is_done():
            await interaction.edit_original_response(content=content, embed=embed, view=view)
            return
        kwargs: dict[str, Any] = {"ephemeral": True}
        if content is not None:
            kwargs["content"] = content
        if embed is not None:
            kwargs["embed"] = embed
        if view is not None:
            kwargs["view"] = view
        await interaction.response.send_message(**kwargs)


# ===========================================================================
# 🤖 BOT
# ===========================================================================
class GameBot(commands.Bot):
    def __init__(self) -> None:
        super().__init__(
            command_prefix=commands.when_mentioned,   # slash-only bot: no prefix commands
            intents=discord.Intents.default(),        # no privileged intents needed
            help_command=None,
            status=discord.Status.online,
            activity=discord.Game(name=STATUS_TEXT),
        )
        self.console: Console
        self._synced = False

    async def setup_hook(self) -> None:
        db = await asyncio.to_thread(Database, DB_PATH)
        self.console = Console(self, db)
        await self.console.load()
        log.info("SQLite ready at %s", DB_PATH)

    async def close(self) -> None:
        console = getattr(self, "console", None)
        if console is not None:
            console.db.close()
        await super().close()


bot = GameBot()


@bot.event
async def on_ready() -> None:
    await bot.change_presence(status=discord.Status.online,
                              activity=discord.Game(name=STATUS_TEXT))
    if not bot._synced:                       # on_ready fires on every reconnect: sync once
        try:
            if DEV_GUILD_ID.isdigit():
                guild = discord.Object(id=int(DEV_GUILD_ID))
                bot.tree.copy_global_to(guild=guild)
                synced = await bot.tree.sync(guild=guild)
                where = f"dev guild {DEV_GUILD_ID} (instant)"
            else:
                synced = await bot.tree.sync()
                where = "globally (can take up to an hour to appear)"
            bot._synced = True
            log.info("Synced %d slash commands %s", len(synced), where)
        except Exception:
            log.exception("Slash-command sync failed")
    print("=" * 62)
    print(f"✅  CONSOLE ONLINE as {bot.user}  ({len(bot.guilds)} servers)")
    print("➡️   In Discord, type /play or /help")
    print("⚠️   Keep this window open — closing it stops the bot.")
    print("=" * 62)


@bot.tree.error
async def on_tree_error(interaction: discord.Interaction,
                        error: app_commands.AppCommandError) -> None:
    log.exception("Slash command failed", exc_info=error)
    text = "⚠️ Something went wrong on the console. Please try again."
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except discord.HTTPException:
        pass


# ===========================================================================
# 🚀 LAUNCHER — shared by /play and every direct command
# ===========================================================================
class CartridgeMissing(Exception):
    """The cartridge's module file isn't installed (yet)."""


_loaded_cartridges: dict[str, ModuleType] = {}


def load_cartridge(cart: Cartridge) -> ModuleType:
    module = _loaded_cartridges.get(cart.key)
    if module is not None:
        return module
    try:
        module = importlib.import_module(cart.module)
    except ModuleNotFoundError as exc:
        if exc.name in (cart.module, cart.module.split(".")[0]):
            raise CartridgeMissing(cart.module) from exc
        raise                                   # a real missing dependency inside the cartridge
    if not callable(getattr(module, "start", None)):
        raise AttributeError(f"{cart.module} has no start() entry point")
    _loaded_cartridges[cart.key] = module
    return module


async def launch_game(interaction: discord.Interaction, key: str, **options: Any) -> None:
    """Gatekeeper for every cartridge: Pro lock -> free-tier channel limit ->
    load module -> reserve slot -> hand over to the cartridge."""
    console: Console = interaction.client.console      # type: ignore[attr-defined]
    cart = CARTRIDGES[key]
    if not interaction.response.is_done():
        await interaction.response.defer(ephemeral=True)

    if interaction.guild_id is None or interaction.channel_id is None or interaction.channel is None:
        await console.reply(interaction, content="🎮 Cartridges can only be played inside a server channel.")
        return

    pro = is_pro(interaction)
    if cart.pro_only and not pro:
        await console.reply(interaction, embed=upsell_embed(f"{cart.emoji} {cart.name}"),
                            view=upsell_view())
        return
    if not pro and console.active_count(interaction.channel_id) >= FREE_CHANNEL_LIMIT:
        await console.reply(interaction, embed=channel_busy_embed(), view=upsell_view())
        return

    try:
        module = load_cartridge(cart)
    except CartridgeMissing:
        await console.reply(
            interaction,
            content=f"🛠️ The {cart.emoji} **{cart.name}** cartridge isn't installed on this bot yet.")
        return
    except Exception:
        log.exception("Cartridge %s failed to load", key)
        await console.reply(
            interaction,
            content=f"⚠️ The {cart.emoji} **{cart.name}** cartridge failed to load. "
                    "Check the bot console for details.")
        return

    channel_id = interaction.channel_id
    game_id = console.acquire(channel_id, key, interaction.user.id)
    launch = LaunchContext(
        game_id=game_id, game_key=key,
        theme=console.theme_for(interaction.user.id, pro), pro=pro,
        host_id=interaction.user.id, guild_id=interaction.guild_id, channel_id=channel_id)
    kept = False
    try:
        kept = bool(await module.start(interaction, console, launch, **options))
    except Exception:
        log.exception("Cartridge %s crashed while starting", key)
        try:
            await console.reply(interaction,
                                content=f"⚠️ {cart.emoji} **{cart.name}** hit an error while starting.")
        except discord.HTTPException:
            pass
    finally:
        if not kept:
            console.release(channel_id, game_id)


# ---------------------------------------------------------------------------
# /play — the dropdown cartridge selector
# ---------------------------------------------------------------------------
def launcher_embed(pro: bool) -> discord.Embed:
    embed = discord.Embed(
        title="🎮 GAMEBOT CONSOLE",
        description="Insert a cartridge from the dropdown below.\n"
                    "Everything is played with buttons — no typing.",
        color=THEMES[DEFAULT_THEME].color)
    for cart in CARTRIDGES.values():
        tier = "⭐ Pro" if cart.pro_only else "🆓 Free"
        lock = "🔒 " if cart.pro_only and not pro else ""
        embed.add_field(name=f"{lock}{cart.emoji} {cart.name}",
                        value=f"{cart.players} · {tier}", inline=True)
    embed.set_footer(text=f"Your tier: {'⭐ Pro' if pro else '🆓 Free'}")
    return embed


class CartridgeSelect(discord.ui.Select):
    def __init__(self, pro: bool):
        options = []
        for cart in CARTRIDGES.values():
            locked = cart.pro_only and not pro
            options.append(discord.SelectOption(
                label=f"{'🔒 ' if locked else ''}{cart.name}",
                value=cart.key,
                description=f"{'PRO' if cart.pro_only else 'FREE'} · {cart.players} · {cart.blurb}"[:100],
                emoji=cart.emoji))
        super().__init__(placeholder="Choose a cartridge…", min_values=1, max_values=1,
                         options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.view is not None:
            self.view.stop()
        # Replace the dropdown straight away so it can never be tapped twice. The
        # launch result (confirmation / upsell / error) is then written into this
        # same private message by console.reply().
        await interaction.response.edit_message(content="⏳ Loading cartridge…",
                                                embed=None, view=None)
        await launch_game(interaction, self.values[0])


class PlayView(discord.ui.View):
    def __init__(self, pro: bool):
        super().__init__(timeout=180)
        self.add_item(CartridgeSelect(pro))


@bot.tree.command(name="play", description="Insert a cartridge — pick a game from the console")
@app_commands.guild_only()
async def play_cmd(interaction: discord.Interaction) -> None:
    pro = is_pro(interaction)
    await interaction.response.send_message(embed=launcher_embed(pro), view=PlayView(pro),
                                            ephemeral=True)


# ---------------------------------------------------------------------------
# Direct cartridge commands
# ---------------------------------------------------------------------------
@bot.tree.command(name="chess", description="♟️ Challenge someone to Emoji Chess (free)")
@app_commands.describe(
    minutes="Minutes per side, 1–180 (leave empty for an untimed game)",
    opponent="Challenge a specific player (leave empty for an open challenge)")
@app_commands.guild_only()
async def chess_cmd(interaction: discord.Interaction,
                    minutes: Optional[app_commands.Range[float, 1, 180]] = None,
                    opponent: Optional[discord.Member] = None) -> None:
    await launch_game(interaction, "chess", minutes=minutes, opponent=opponent)


@bot.tree.command(name="fleet", description="🚢 Fleet Command — a hidden-fleet naval duel for 2 players (free)")
@app_commands.guild_only()
async def fleet_cmd(interaction: discord.Interaction) -> None:
    await launch_game(interaction, "fleet")


@bot.tree.command(name="gempits", description="💎 Gem Pits — a mancala-style strategy game for 2 players (free)")
@app_commands.guild_only()
async def gempits_cmd(interaction: discord.Interaction) -> None:
    await launch_game(interaction, "gempits")


@bot.tree.command(name="wordgrid", description="🔤 Word Grid — 15×15 bonus-grid word battle (Pro)")
@app_commands.guild_only()
async def wordgrid_cmd(interaction: discord.Interaction) -> None:
    await launch_game(interaction, "wordgrid")


@bot.tree.command(name="tycoon", description="🏙️ Property Tycoon — buy, trade and bankrupt rivals (Pro)")
@app_commands.guild_only()
async def tycoon_cmd(interaction: discord.Interaction) -> None:
    await launch_game(interaction, "tycoon")


# ===========================================================================
# 🎨 /theme  (Pro feature — free users can browse, then see the upsell)
# ===========================================================================
def theme_embed(current: str, pro: bool) -> discord.Embed:
    embed = discord.Embed(
        title="🎨 Board Themes",
        description="Pick the skin for every board **you host**. "
                    "Themes apply to games you start after choosing.",
        color=THEMES[current].color)
    for t in THEMES.values():
        lock = "" if (t.key == DEFAULT_THEME or pro) else " 🔒 Pro"
        active = " ✅ **active**" if t.key == current else ""
        embed.add_field(name=f"{t.emoji} {t.name}{lock}{active}", value=t.preview, inline=False)
    return embed


class ThemeSelect(discord.ui.Select):
    def __init__(self, current: str, pro: bool):
        options = []
        for t in THEMES.values():
            locked = t.key != DEFAULT_THEME and not pro
            options.append(discord.SelectOption(
                label=f"{'🔒 ' if locked else ''}{t.name}", value=t.key, emoji=t.emoji,
                description="Pro skin" if t.key != DEFAULT_THEME else "Included for everyone",
                default=(t.key == current)))
        super().__init__(placeholder="Choose a theme…", min_values=1, max_values=1,
                         options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        key = self.values[0]
        theme = THEMES[key]
        pro = is_pro(interaction)
        console: Console = interaction.client.console      # type: ignore[attr-defined]
        if key != DEFAULT_THEME and not pro:
            await interaction.response.edit_message(
                embed=upsell_embed(f"🎨 {theme.emoji} {theme.name} theme"),
                view=upsell_view())
            return
        await console.set_theme(interaction.user.id, key)
        await interaction.response.edit_message(embed=theme_embed(key, pro),
                                                view=ThemeView(key, pro))


class ThemeView(discord.ui.View):
    def __init__(self, current: str, pro: bool):
        super().__init__(timeout=180)
        self.add_item(ThemeSelect(current, pro))


@bot.tree.command(name="theme", description="🎨 Choose your board skin (Classic Retro · Neon Cyber · Midnight Dark)")
async def theme_cmd(interaction: discord.Interaction) -> None:
    console: Console = interaction.client.console          # type: ignore[attr-defined]
    pro = is_pro(interaction)
    current = console.theme_for(interaction.user.id, pro)
    await interaction.response.send_message(embed=theme_embed(current, pro),
                                            view=ThemeView(current, pro), ephemeral=True)


# ===========================================================================
# 🏆 /leaderboard  (Pro feature)
# ===========================================================================
LEADERBOARD_CHOICES: list[tuple[str, str, str]] = (
    [("all", "All Games", "🏆")] + [(c.key, c.name, c.emoji) for c in CARTRIDGES.values()])


def _display_name(guild: discord.Guild, user_id: int) -> str:
    member = guild.get_member(user_id)
    return member.display_name if member else f"<@{user_id}>"


async def build_leaderboard_embed(console: Console, guild: discord.Guild, user_id: int,
                                  game_key: str) -> discord.Embed:
    label = next((f"{e} {n}" for k, n, e in LEADERBOARD_CHOICES if k == game_key), game_key)
    rows = await asyncio.to_thread(console.db.leaderboard, guild.id, game_key, 10)
    embed = discord.Embed(title=f"🏆 Leaderboard — {label}", color=0xF5B700)
    if not rows:
        embed.description = "No finished matches recorded here yet.\nPlay a rated game to claim a spot!"
    else:
        medals = ["🥇", "🥈", "🥉"]
        lines = []
        for i, r in enumerate(rows):
            prefix = medals[i] if i < 3 else f"`{i + 1}.`"
            name = _display_name(guild, int(r["user_id"]))
            record = f"{int(r['wins'])}W/{int(r['losses'])}L/{int(r['draws'])}D"
            if game_key == "all":
                lines.append(f"{prefix} **{name}** — {record} · {int(r['games'])} games")
            else:
                lines.append(f"{prefix} **{name}** — **{float(r['elo']):.0f}** ELO · {record}")
        embed.description = "\n".join(lines)

    mine = await asyncio.to_thread(console.db.user_rows, guild.id, user_id)
    if mine:
        parts = []
        for r in mine:
            cart = CARTRIDGES.get(str(r["game"]))
            icon = cart.emoji if cart else "🎮"
            parts.append(f"{icon} **{float(r['elo']):.0f}** ELO · "
                         f"{int(r['wins'])}W/{int(r['losses'])}L/{int(r['draws'])}D")
        embed.add_field(name="📋 Your record", value="\n".join(parts)[:1024], inline=False)
        if game_key != "all":
            rank = await asyncio.to_thread(console.db.user_rank, guild.id, user_id, game_key)
            if rank is not None:
                embed.add_field(name="📍 Your rank", value=f"#{rank}", inline=True)
    embed.set_footer(text=f"{guild.name} · ELO starts at 1000 · rated games only")
    return embed


class LeaderboardSelect(discord.ui.Select):
    def __init__(self, current: str):
        options = [discord.SelectOption(label=name, value=key, emoji=emoji, default=(key == current))
                   for key, name, emoji in LEADERBOARD_CHOICES]
        super().__init__(placeholder="Pick a game…", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        view: "LeaderboardView" = self.view                 # type: ignore[assignment]
        view.game_key = self.values[0]
        for opt in self.options:
            opt.default = (opt.value == view.game_key)
        embed = await build_leaderboard_embed(view.console, view.guild, view.owner_id, view.game_key)
        await interaction.response.edit_message(embed=embed, view=view)


class LeaderboardView(discord.ui.View):
    def __init__(self, console: Console, guild: discord.Guild, owner_id: int, game_key: str):
        super().__init__(timeout=180)
        self.console = console
        self.guild = guild
        self.owner_id = owner_id
        self.game_key = game_key
        self.message: Optional[discord.Message] = None
        self.add_item(LeaderboardSelect(game_key))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Run `/leaderboard` yourself to browse the boards.", ephemeral=True)
            return False
        return True

    async def on_timeout(self) -> None:
        if self.message is not None:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


@bot.tree.command(name="leaderboard", description="🏆 Server ELO leaderboards across all cartridges (Pro)")
@app_commands.guild_only()
async def leaderboard_cmd(interaction: discord.Interaction) -> None:
    console: Console = interaction.client.console          # type: ignore[attr-defined]
    if not is_pro(interaction):
        # console.reply() leaves the view out when there is none; passing view=None
        # straight to send_message() would raise inside discord.py.
        await console.reply(interaction, embed=upsell_embed("🏆 Persistent ELO & leaderboards"),
                            view=upsell_view())
        return
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("Leaderboards live inside servers.", ephemeral=True)
        return
    await interaction.response.defer()
    embed = await build_leaderboard_embed(console, guild, interaction.user.id, "all")
    view = LeaderboardView(console, guild, interaction.user.id, "all")
    view.message = await interaction.followup.send(embed=embed, view=view, wait=True)


# ===========================================================================
# 📖 /help
# ===========================================================================
@bot.tree.command(name="help", description="📖 How the console works, what's free and what Pro unlocks")
async def help_cmd(interaction: discord.Interaction) -> None:
    pro = is_pro(interaction)
    embed = discord.Embed(
        title="🎮 GAMEBOT CONSOLE — HELP",
        description=("A retro tabletop console for Discord. **Zero AI**, zero typing — every game "
                     "is driven by buttons and menus, and old controls are deleted every turn so "
                     "stale buttons can never desync a game."),
        color=THEMES[DEFAULT_THEME].color)
    for cart in CARTRIDGES.values():
        if cart.pro_only:
            tier = "⭐ Pro" if pro else "🔒 Pro"
        else:
            tier = "🆓 Free"
        embed.add_field(name=f"{cart.emoji} {cart.name} — {tier}",
                        value=f"{cart.blurb}\n`/{cart.key}` · {cart.players}", inline=False)
    embed.add_field(
        name="🧰 Console commands",
        value=("`/play` — dropdown cartridge selector\n"
               "`/theme` — board skins (Pro)\n"
               "`/leaderboard` — persistent ELO boards (Pro)\n"
               "`/help` — this menu"),
        inline=False)
    embed.add_field(
        name="⭐ Pro unlocks",
        value="\n".join(PRO_FEATURES) + f"\n*Free servers: {FREE_CHANNEL_LIMIT} active game per channel, default theme.*",
        inline=False)
    embed.set_footer(text=f"Your tier: {'⭐ Pro' if pro else '🆓 Free'} · "
                          "Idle games close automatically.")
    await interaction.response.send_message(embed=embed, ephemeral=True)


# ===========================================================================
# ENTRY POINT
# ===========================================================================
def main() -> None:
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise SystemExit(
            "DISCORD_TOKEN is not set.\n"
            "Copy .env.example to .env and paste your bot token "
            "(https://discord.com/developers/applications -> Bot -> Reset Token).")
    bot.run(token, log_handler=None)      # logging is configured above


if __name__ == "__main__":
    main()
