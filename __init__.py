"""Retro Tabletop Console cartridges.

Every module in this package is a self-contained game that exposes:

    async def start(interaction, bot, slot, **options) -> None

``main.py`` handles gating (Pro checks, one-game-per-channel for free servers),
then hands the *unresponded* interaction to the cartridge, which must respond to
it exactly once (usually with the lobby / board message) and call
``slot.release()`` when the game ends so the channel is freed up.
"""
