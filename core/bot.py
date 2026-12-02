from __future__ import annotations

import logging
import pkgutil

import discord
from discord import app_commands
from discord.ext import commands

import cogs
from core.config import DB_FILE, SETTINGS_FILE, Config
from core.db import Database
from core.storage import GuildStorage

log = logging.getLogger(__name__)

UNKNOWN_INTERACTION = 10062  # Discord-Fehlercode: Interaktion abgelaufen (> 3 s ohne Antwort)


def discover_extensions() -> list[str]:
    """Findet alle Module unter cogs/ (inkl. Unterordnern) mit setup()-Funktion."""
    return sorted(
        mod.name
        for mod in pkgutil.walk_packages(cogs.__path__, prefix="cogs.")
        if not mod.ispkg
    )


class LunasBot(commands.Bot):
    def __init__(self, config: Config):
        intents = discord.Intents.default()
        intents.message_content = True  # Chat-Antworten, Zahlenraten, Speed, Audit-Log
        intents.members = True          # Join/Leave-Events, Anti-Raid, Autorole

        super().__init__(
            command_prefix="!",
            intents=intents,
            # Standardmäßig keine @everyone/@here/Rollen-Pings durch den Bot
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name="The Angel Next Door Spoils Me Rotten",
            ),
        )
        self.config = config
        self.db = Database(DB_FILE)
        self.storage = GuildStorage(self.db)
        # Nachrichten, die der Bot selbst gelöscht hat (Automod) – das Audit-Log ignoriert sie,
        # weil sie schon im Mod-Log stehen
        self.suppressed_deletes: set[int] = set()
        self.tree.on_error = self.on_app_command_error

    async def setup_hook(self) -> None:
        await self.db.connect()
        await self.storage.load(legacy_json=SETTINGS_FILE)

        for ext in discover_extensions():
            await self.load_extension(ext)
            log.info("Extension geladen: %s", ext)

        # Sync einmal beim Start statt bei jedem on_ready (das feuert auch bei Reconnects).
        if self.config.dev_guild_id:
            guild = discord.Object(id=self.config.dev_guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            log.info("%d Slash-Commands auf Dev-Server synchronisiert", len(synced))
        else:
            synced = await self.tree.sync()
            log.info("%d Slash-Commands global synchronisiert", len(synced))

    async def close(self) -> None:
        await super().close()
        await self.db.close()

    async def modlog(self, guild: discord.Guild, embed: discord.Embed, *, content: str | None = None,
                     view: discord.ui.View | None = None) -> None:
        """Schickt ein Embed in den Mod-Log-Kanal (Fallback: Audit-Log-Kanal)."""
        channel_id = self.storage.get(guild.id, "mod_log_channel") or self.storage.get(guild.id, "audit_log_channel")
        await self._log_to(guild, channel_id, embed, content=content, view=view)

    async def auditlog(self, guild: discord.Guild, embed: discord.Embed) -> None:
        """Schickt ein Embed in den Audit-Log-Kanal (falls eingerichtet)."""
        await self._log_to(guild, self.storage.get(guild.id, "audit_log_channel"), embed)

    async def _log_to(self, guild: discord.Guild, channel_id: int | None, embed: discord.Embed, *,
                      content: str | None = None, view: discord.ui.View | None = None) -> None:
        channel = guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            return
        embed.timestamp = embed.timestamp or discord.utils.utcnow()
        kwargs = {"embed": embed, "content": content}
        if view is not None:
            kwargs["view"] = view
        try:
            await channel.send(**kwargs)
        except discord.HTTPException:
            # z.B. fehlende Rechte im Log-Kanal – nicht bei jedem Event eine Exception werfen
            log.warning("Log-Nachricht in #%s (%s) konnte nicht gesendet werden", channel, guild)

    async def on_ready(self) -> None:
        log.info("Online als %s (ID: %s)", self.user, self.user.id if self.user else "?")

    async def on_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        name = interaction.command.name if interaction.command else "?"
        original = getattr(error, "original", error)
        if isinstance(original, discord.NotFound) and original.code == UNKNOWN_INTERACTION:
            # Discord gibt einem Bot 3 Sekunden für die Antwort. Kommt der Klick verspätet an
            # (z.B. direkt nach einem Verbindungsabbruch), ist er schon abgelaufen – dann kann
            # man auch keine Fehlermeldung mehr schicken. Kein Bug im Befehl, nur eine Warnung.
            log.warning("/%s: Interaktion war schon abgelaufen (verspätet zugestellt?) – ignoriert", name)
            return

        if isinstance(error, app_commands.MissingPermissions):
            msg = "⛔ Dafür fehlen dir die Rechte."
        elif isinstance(error, app_commands.BotMissingPermissions):
            missing = ", ".join(error.missing_permissions)
            msg = f"⛔ Mir fehlen Rechte: `{missing}`"
        elif isinstance(error, app_commands.CommandOnCooldown):
            msg = f"⏳ Mach mal langsam – geht wieder in {error.retry_after:.0f}s."
        elif isinstance(error, app_commands.NoPrivateMessage):
            msg = "Das geht nur auf einem Server."
        else:
            log.exception("Fehler in /%s", name, exc_info=error)
            msg = "💥 Da ist was schiefgelaufen."

        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except discord.HTTPException:
            # Fehlermeldung ließ sich nicht zustellen – nicht noch einen zweiten Fehler werfen
            log.warning("/%s: Fehlermeldung an den User konnte nicht gesendet werden", name)
